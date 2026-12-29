"""Thread-safe sequential multi-URL download queue manager."""

from __future__ import annotations

import contextlib
import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from .engine import DownloadEngine, _cleanup_cookies_file
from .models import DownloadRequest, DownloadResult, ProgressEvent
from .queue_store import (
    QueueStore,
    deserialize_download_request,
    serialize_download_request,
)
from .url_utils import detect_platform, normalize_url

_LOGGER = logging.getLogger("omnidl.queue")


@dataclass
class QueueItem:
    item_id: str
    url: str
    platform: str
    request: DownloadRequest
    title: str = ""
    status: str = "pending"  # pending | running | completed | skipped | failed | cancelled
    progress_percent: float = 0.0
    progress_message: str = "Queued"
    result: DownloadResult | None = None
    needs_auth_reattach: bool = False

    @property
    def display_title(self) -> str:
        if self.title:
            return self.title
        if self.result and self.result.title:
            return self.result.title
        return self.url


class QueueManager:
    """Manages a sequential FIFO download queue with per-item snapshots and live callbacks."""

    def __init__(
        self,
        engine: DownloadEngine,
        *,
        store: QueueStore | None = None,
        on_change: Callable[[], None] | None = None,
        on_progress: Callable[[QueueItem, ProgressEvent], None] | None = None,
        on_item_finished: Callable[[QueueItem, DownloadResult], None] | None = None,
        on_queue_idle: Callable[[], None] | None = None,
    ) -> None:
        self._engine = engine
        self._store = store
        self._on_change = on_change
        self._on_progress = on_progress
        self._on_item_finished = on_item_finished
        self._on_queue_idle = on_queue_idle

        self._lock = threading.RLock()
        self._persist_lock = threading.Lock()
        self._items: list[QueueItem] = []
        self._worker: threading.Thread | None = None
        self._active_cancel: threading.Event | None = None
        self._stop_requested = False

        if self._store is not None:
            self._load_persisted()

    def set_callbacks(
        self,
        *,
        on_change: Callable[[], None] | None = None,
        on_progress: Callable[[QueueItem, ProgressEvent], None] | None = None,
        on_item_finished: Callable[[QueueItem, DownloadResult], None] | None = None,
        on_queue_idle: Callable[[], None] | None = None,
    ) -> None:
        """Attach or update UI event callbacks without creating a duplicate QueueManager."""
        with self._lock:
            self._on_change = on_change
            self._on_progress = on_progress
            self._on_item_finished = on_item_finished
            self._on_queue_idle = on_queue_idle

    def _load_persisted(self) -> None:
        if self._store is None:
            return
        try:
            rows = self._store.load_rows()
        except Exception:
            return
        restored: list[QueueItem] = []
        for row in rows:
            try:
                req = deserialize_download_request(row["request_json"], row["url"])
                restored.append(
                    QueueItem(
                        item_id=row["item_id"],
                        url=row["url"],
                        platform=row["platform"],
                        request=req,
                        title=row["title"],
                        status=row["status"],
                        progress_percent=row["progress_percent"],
                        progress_message=row["progress_message"],
                        needs_auth_reattach=bool(row.get("needs_auth_reattach", False)),
                    )
                )
            except Exception:
                continue
        with self._lock:
            self._items = restored

    def _persist(self) -> None:
        if self._store is None:
            return
        # Serialize persistence so an older snapshot can never overwrite a newer one
        with self._persist_lock:
            with self._lock:
                rows = [
                    {
                        "item_id": it.item_id,
                        "url": it.url,
                        "platform": it.platform,
                        "title": it.title,
                        "status": it.status,
                        "progress_percent": it.progress_percent,
                        "progress_message": it.progress_message,
                        "request_json": serialize_download_request(
                            it.request,
                            preserve_auth_reattach=it.needs_auth_reattach,
                        ),
                    }
                    for it in self._items
                ]
            with contextlib.suppress(Exception):
                self._store.save_rows(rows)

    def items(self) -> list[QueueItem]:
        with self._lock:
            return list(self._items)

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._worker is not None

    @property
    def needs_auth_reattach_count(self) -> int:
        with self._lock:
            return sum(
                1 for it in self._items if it.status == "pending" and it.needs_auth_reattach
            )

    @property
    def pending_count(self) -> int:
        with self._lock:
            return sum(1 for it in self._items if it.status == "pending")

    def add(self, raw_url: str, request: DownloadRequest, *, title: str = "") -> QueueItem:
        url = normalize_url(raw_url)
        snapshot = replace(request, url=url)
        item = QueueItem(
            item_id=uuid.uuid4().hex[:8],
            url=url,
            platform=detect_platform(url),
            request=snapshot,
            title=title,
        )
        with self._lock:
            self._items.append(item)
        self._notify_change()
        return item

    def add_many(
        self,
        raw_urls: list[str],
        template_request: DownloadRequest,
    ) -> tuple[list[QueueItem], list[tuple[str, str]]]:
        added: list[QueueItem] = []
        rejected: list[tuple[str, str]] = []
        for raw in raw_urls:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            try:
                url = normalize_url(line)
                snapshot = replace(template_request, url=url)
                added.append(
                    QueueItem(
                        item_id=uuid.uuid4().hex[:8],
                        url=url,
                        platform=detect_platform(url),
                        request=snapshot,
                    )
                )
            except Exception as exc:
                rejected.append((line, str(exc)))
        if added:
            with self._lock:
                self._items.extend(added)
            self._notify_change()
        return added, rejected

    def remove(self, item_id: str) -> bool:
        removed_cookie: Path | None = None
        with self._lock:
            for idx, item in enumerate(self._items):
                if item.item_id == item_id:
                    if item.status == "running":
                        return False
                    if item.request.auto_delete_cookies_file and item.request.cookies_file:
                        removed_cookie = item.request.cookies_file
                    self._items.pop(idx)
                    break
            else:
                return False
        if removed_cookie is not None:
            self._maybe_cleanup_deferred_cookie_file(removed_cookie)
        self._notify_change()
        return True

    def has_pending_url(self, raw_url: str) -> bool:
        try:
            url = normalize_url(raw_url)
        except Exception:
            url = raw_url.strip()
        with self._lock:
            return any(it.url == url and it.status in ("pending", "running") for it in self._items)

    def move_item(self, item_id: str, delta: int) -> bool:
        """Move a non-running queue item up (delta < 0) or down (delta > 0)."""
        if delta == 0:
            return False
        with self._lock:
            idx = next((i for i, it in enumerate(self._items) if it.item_id == item_id), None)
            if idx is None or self._items[idx].status == "running":
                return False
            target = max(0, min(len(self._items) - 1, idx + delta))
            if target == idx:
                return False
            item = self._items.pop(idx)
            self._items.insert(target, item)
        self._notify_change()
        return True

    def clear_all(self) -> int:
        """Remove all non-running items from the queue."""
        with self._lock:
            before = len(self._items)
            self._items = [it for it in self._items if it.status == "running"]
            removed = before - len(self._items)
        if removed:
            self._notify_change()
        return removed

    def clear_finished(self) -> int:
        cookies_to_delete: list[Path] = []
        seen_cookies: set[str] = set()
        with self._lock:
            before = len(self._items)
            for it in self._items:
                if (
                    it.status not in ("pending", "running")
                    and it.request.auto_delete_cookies_file
                    and it.request.cookies_file is not None
                ):
                    resolved = self._safe_resolve_cookie(it.request.cookies_file)
                    if resolved is not None:
                        key = str(resolved).lower()
                        if key not in seen_cookies:
                            seen_cookies.add(key)
                            if self._can_cleanup_cookie_locked(resolved):
                                cookies_to_delete.append(resolved)
            self._items = [it for it in self._items if it.status in ("pending", "running")]
            removed = before - len(self._items)
        for ck in cookies_to_delete:
            _cleanup_cookies_file(ck)
        if removed:
            self._notify_change()
        return removed

    def retry_failed(self) -> int:
        count = 0
        with self._lock:
            for item in self._items:
                if item.status in ("failed", "cancelled"):
                    item.status = "pending"
                    item.progress_percent = 0.0
                    item.progress_message = "Queued (retry)"
                    item.result = None
                    count += 1
        if count:
            self._notify_change()
        return count

    def start(self) -> bool:
        with self._lock:
            if not any(it.status == "pending" for it in self._items):
                return False
            self._stop_requested = False
            if self._worker is not None:
                # Active worker holds the loop and will pick up newly pending items atomically
                return True
            self._worker = threading.Thread(target=self._run_loop, daemon=True)
            self._worker.start()
        self._notify_change()
        return True

    def cancel_current(self, *, stop_queue: bool = False) -> None:
        with self._lock:
            if stop_queue:
                self._stop_requested = True
            if self._active_cancel is not None:
                self._active_cancel.set()

    def wait_until_idle(self, timeout: float | None = None) -> None:
        worker = None
        with self._lock:
            worker = self._worker
        if worker is not None:
            worker.join(timeout=timeout)

    def _next_pending_locked(self) -> QueueItem | None:
        if self._stop_requested:
            return None
        for item in self._items:
            if item.status == "pending":
                return item
        return None

    @staticmethod
    def _safe_resolve_cookie(path: Path) -> Path | None:
        try:
            return Path(path).expanduser().resolve()
        except OSError:
            return None

    def _can_cleanup_cookie_locked(self, resolved_target: Path) -> bool:
        related = [
            it
            for it in self._items
            if it.request.cookies_file is not None
            and self._safe_resolve_cookie(it.request.cookies_file) == resolved_target
        ]
        if not related:
            return False
        if any(it.status in ("pending", "running", "failed", "cancelled") for it in related):
            return False
        if any(it.result is not None and bool(it.result.failed_items) for it in related):
            return False
        if not any(it.status == "completed" for it in related):
            return False
        return any(it.request.auto_delete_cookies_file for it in related)

    def _maybe_cleanup_deferred_cookie_file(self, cookie_path: Path | None) -> bool:
        """Delete a shared cookies.txt ONLY when every queue item using it succeeded with zero pending/failed."""
        if cookie_path is None:
            return False
        resolved_target = self._safe_resolve_cookie(cookie_path)
        if resolved_target is None:
            return False
        with self._lock:
            if not self._can_cleanup_cookie_locked(resolved_target):
                return False
        return _cleanup_cookies_file(resolved_target)

    def _run_loop(self) -> None:
        this_thread = threading.current_thread()
        should_emit_idle = False
        try:
            while True:
                with self._lock:
                    item = self._next_pending_locked()
                    if item is None:
                        # Atomically clear _worker under lock so start() can never race with exit
                        if self._worker is this_thread:
                            self._worker = None
                            self._active_cancel = None
                            should_emit_idle = True
                        break
                    # Never silently run a restored auth-dependent item without its cookies/proxy
                    if item.needs_auth_reattach:
                        item.status = "failed"
                        item.progress_percent = 0.0
                        item.progress_message = (
                            "Skipped: re-add with cookies.txt / proxy credentials before starting"
                        )
                        item.result = DownloadResult(
                            success=False,
                            url=item.url,
                            mode=item.request.mode,
                            platform=item.platform,
                            title=item.title or None,
                            error_category="auth_required",
                            error_message=(
                                "Item originally used cookies.txt or an authenticated proxy "
                                "(not saved on disk for security). Re-add with credentials to run."
                            ),
                        )
                        skipped_auth_item = item
                    else:
                        skipped_auth_item = None
                        cancel_ev = threading.Event()
                        self._active_cancel = cancel_ev
                        item.status = "running"
                        item.progress_percent = 0.0
                        item.progress_message = "Starting..."

                if skipped_auth_item is not None:
                    if self._on_item_finished is not None and skipped_auth_item.result is not None:
                        with contextlib.suppress(Exception):
                            self._on_item_finished(skipped_auth_item, skipped_auth_item.result)
                    self._notify_change()
                    continue

                self._notify_change()

                def _handle_progress(ev: ProgressEvent, _it: QueueItem = item) -> None:
                    if ev.percent is not None:
                        _it.progress_percent = ev.percent
                    _it.progress_message = ev.filename or ev.message or ev.status
                    if self._on_progress is not None:
                        with contextlib.suppress(Exception):
                            self._on_progress(_it, ev)

                # Never let a single queue item prematurely delete a shared cookies.txt
                per_item_req = replace(item.request, auto_delete_cookies_file=False)
                try:
                    res = self._engine.download(
                        per_item_req,
                        on_progress=_handle_progress,
                        cancel_event=cancel_ev,
                    )
                except Exception as exc:
                    _LOGGER.exception("Unexpected error processing queue item %s", item.item_id)
                    res = DownloadResult(
                        success=False,
                        url=item.url,
                        mode=item.request.mode,
                        platform=item.platform,
                        title=item.title or None,
                        error_category="unexpected_error",
                        error_message=str(exc) or exc.__class__.__name__,
                    )

                with self._lock:
                    item.result = res
                    if res.title and not item.title:
                        item.title = res.title
                    if res.success:
                        item.status = "skipped" if res.skipped else "completed"
                        item.progress_percent = 100.0
                        item.progress_message = "Skipped" if res.skipped else "Done"
                        item.needs_auth_reattach = False
                    elif res.error_category == "cancelled":
                        item.status = "cancelled"
                        item.progress_message = "Cancelled"
                    else:
                        item.status = "failed"
                        item.progress_message = res.error_message or "Failed"
                    if self._worker is this_thread:
                        self._active_cancel = None

                if item.request.auto_delete_cookies_file and item.request.cookies_file is not None:
                    self._maybe_cleanup_deferred_cookie_file(item.request.cookies_file)

                if self._on_item_finished is not None:
                    with contextlib.suppress(Exception):
                        self._on_item_finished(item, res)
                self._notify_change()
        finally:
            with self._lock:
                if self._worker is this_thread:
                    self._worker = None
                    self._active_cancel = None
                    should_emit_idle = True
            self._notify_change()
            if should_emit_idle and self._on_queue_idle is not None:
                with contextlib.suppress(Exception):
                    self._on_queue_idle()

    def _notify_change(self) -> None:
        self._persist()
        if self._on_change is not None:
            with contextlib.suppress(Exception):
                self._on_change()
