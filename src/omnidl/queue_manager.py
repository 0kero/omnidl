"""Thread-safe sequential multi-URL download queue manager."""

from __future__ import annotations

import contextlib
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace

from .engine import DownloadEngine
from .models import DownloadRequest, DownloadResult, ProgressEvent
from .queue_store import (
    QueueStore,
    deserialize_download_request,
    serialize_download_request,
)
from .url_utils import detect_platform, normalize_url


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
        self._items: list[QueueItem] = []
        self._worker: threading.Thread | None = None
        self._active_cancel: threading.Event | None = None
        self._stop_requested = False

        if self._store is not None:
            self._load_persisted()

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
                    )
                )
            except Exception:
                continue
        with self._lock:
            self._items = restored

    def _persist(self) -> None:
        if self._store is None:
            return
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
                    "request_json": serialize_download_request(it.request),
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
            return self._worker is not None and self._worker.is_alive()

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
                added.append(self.add(line, template_request))
            except Exception as exc:
                rejected.append((line, str(exc)))
        return added, rejected

    def remove(self, item_id: str) -> bool:
        with self._lock:
            for idx, item in enumerate(self._items):
                if item.item_id == item_id:
                    if item.status == "running":
                        return False
                    self._items.pop(idx)
                    break
            else:
                return False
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
        with self._lock:
            before = len(self._items)
            self._items = [it for it in self._items if it.status in ("pending", "running")]
            removed = before - len(self._items)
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
            if self._worker is not None and self._worker.is_alive():
                return False
            if not any(it.status == "pending" for it in self._items):
                return False
            self._stop_requested = False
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

    def _next_pending(self) -> QueueItem | None:
        with self._lock:
            if self._stop_requested:
                return None
            for item in self._items:
                if item.status == "pending":
                    return item
            return None

    def _run_loop(self) -> None:
        try:
            while True:
                item = self._next_pending()
                if item is None:
                    break

                cancel_ev = threading.Event()
                with self._lock:
                    self._active_cancel = cancel_ev
                    item.status = "running"
                    item.progress_percent = 0.0
                    item.progress_message = "Starting..."
                self._notify_change()

                def _handle_progress(ev: ProgressEvent, _it: QueueItem = item) -> None:
                    if ev.percent is not None:
                        _it.progress_percent = ev.percent
                    _it.progress_message = ev.filename or ev.message or ev.status
                    if self._on_progress is not None:
                        with contextlib.suppress(Exception):
                            self._on_progress(_it, ev)

                res = self._engine.download(
                    item.request,
                    on_progress=_handle_progress,
                    cancel_event=cancel_ev,
                )

                with self._lock:
                    item.result = res
                    if res.title and not item.title:
                        item.title = res.title
                    if res.success:
                        item.status = "skipped" if res.skipped else "completed"
                        item.progress_percent = 100.0
                        item.progress_message = "Skipped" if res.skipped else "Done"
                    elif res.error_category == "cancelled":
                        item.status = "cancelled"
                        item.progress_message = "Cancelled"
                    else:
                        item.status = "failed"
                        item.progress_message = res.error_message or "Failed"
                    self._active_cancel = None

                if self._on_item_finished is not None:
                    with contextlib.suppress(Exception):
                        self._on_item_finished(item, res)
                self._notify_change()
        finally:
            with self._lock:
                self._worker = None
                self._active_cancel = None
            self._notify_change()
            if self._on_queue_idle is not None:
                with contextlib.suppress(Exception):
                    self._on_queue_idle()

    def _notify_change(self) -> None:
        self._persist()
        if self._on_change is not None:
            with contextlib.suppress(Exception):
                self._on_change()
