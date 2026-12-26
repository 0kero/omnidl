"""JS <-> Python bridge connecting the OmniDL v3.0 WebUI to OmniDLService."""

from __future__ import annotations

import contextlib
import ctypes
import json
import logging
import os
import subprocess
import sys
import threading
import time
import webbrowser
from collections import OrderedDict
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .. import __version__
from ..config import reset_config
from ..logging_setup import get_log_file_path
from ..models import DownloadResult, MediaInfo, ProgressEvent
from ..queue_manager import QueueItem, QueueManager
from ..queue_store import QueueStore
from ..service import (
    OmniDLService,
    download_result_to_dict,
    media_info_to_dict,
    queue_item_to_dict,
)
from ..updater import should_run_weekly_check
from ..url_utils import detect_platform, normalize_url, parse_playlist_items

_LOGGER = logging.getLogger("omnidl.webui")

_BLOCKED_OPEN_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".exe",
        ".bat",
        ".cmd",
        ".ps1",
        ".vbs",
        ".vbe",
        ".js",
        ".jse",
        ".wsf",
        ".wsh",
        ".msi",
        ".msp",
        ".com",
        ".scr",
        ".hta",
        ".cpl",
        ".msc",
        ".reg",
        ".lnk",
        ".pif",
        ".inf",
    }
)


def validate_netscape_cookies_file(path: Path) -> str | None:
    """Return an error message if path is not a valid Netscape cookies.txt file, else None."""
    if not path.is_file():
        return "Selected cookies file does not exist."
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"Cannot read cookies file: {exc}"
    if not text.strip():
        return "Selected cookies file is empty. Export cookies in Netscape format."
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    has_header = any(
        ln.startswith(("# Netscape HTTP Cookie File", "# HTTP Cookie File"))
        for ln in lines[:5]
    )
    has_cookie_row = any(
        not ln.startswith("#") and len(ln.split("\t")) >= 7
        for ln in lines[:100]
    )
    if not has_header and not has_cookie_row:
        return (
            f"'{path.name}' is not a valid Netscape cookies.txt file. "
            "Use the 'Get cookies.txt LOCALLY' browser extension to export it."
        )
    return None


def _open_os_path(path: Path, *, is_folder: bool = False) -> bool:
    if is_folder:
        path.mkdir(parents=True, exist_ok=True)
    elif not path.exists():
        return False
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return True
    except Exception:
        return False


_DARK_CAPTION_COLORS: dict[str, str] = {
    "indigo": "#0f1014",
    "nordic": "#101216",
    "sage": "#111312",
    "onyx": "#0f0f0f",
}

_LIGHT_CAPTION_COLORS: dict[str, str] = {
    "indigo": "#f3f5f8",
    "nordic": "#f3f6fa",
    "sage": "#f3f7f5",
    "onyx": "#f5f5f5",
}


def _hex_to_colorref(hex_color: str) -> int:
    cleaned = hex_color.lstrip("#")
    r = int(cleaned[0:2], 16)
    g = int(cleaned[2:4], 16)
    b = int(cleaned[4:6], 16)
    return (b << 16) | (g << 8) | r


def apply_windows_titlebar_theme(
    window_title: str,
    *,
    dark: bool,
    palette: str = "indigo",
) -> bool:
    """Sync Windows 10/11 native titlebar mode & exact caption color with OmniDL's theme."""
    if sys.platform != "win32":
        return False
    try:
        hwnd = ctypes.windll.user32.FindWindowW(None, window_title)
        if not hwnd:
            return False
        val = ctypes.c_int(1 if dark else 0)
        ok = False
        # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE (Win11 / Win10 20H1+), 19 = legacy Win10
        for attr in (20, 19):
            res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)
            )
            if res == 0:
                ok = True
                break
        # 35 = DWMWA_CAPTION_COLOR (Win11 22H2+): seamlessly match the active palette surface
        color_hex = (
            _DARK_CAPTION_COLORS.get(palette, "#0f1014")
            if dark
            else _LIGHT_CAPTION_COLORS.get(palette, "#f6f7f9")
        )
        colorref = ctypes.c_uint32(_hex_to_colorref(color_hex))
        with contextlib.suppress(Exception):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 35, ctypes.byref(colorref), ctypes.sizeof(colorref)
            )
        return ok
    except Exception:
        pass
    return False


def apply_windows_window_icon(window_title: str, ico_path: Path) -> bool:
    """Apply the custom OmniDL .ico to the native Win32 window titlebar and taskbar."""
    if sys.platform != "win32" or not ico_path.is_file():
        return False
    try:
        hwnd = ctypes.windll.user32.FindWindowW(None, window_title)
        if not hwnd:
            return False
        image_icon = 1
        lr_loadfromfile = 0x0010
        wm_seticon = 0x0080
        hicon_small = ctypes.windll.user32.LoadImageW(
            0, str(ico_path), image_icon, 16, 16, lr_loadfromfile
        )
        hicon_big = ctypes.windll.user32.LoadImageW(
            0, str(ico_path), image_icon, 32, 32, lr_loadfromfile
        )
        if hicon_small:
            ctypes.windll.user32.SendMessageW(hwnd, wm_seticon, 0, hicon_small)
        if hicon_big:
            ctypes.windll.user32.SendMessageW(hwnd, wm_seticon, 1, hicon_big)
        return bool(hicon_small or hicon_big)
    except Exception:
        return False


class WebUIBridge:
    """Public JS-callable API exposed on window.pywebview.api."""

    def __init__(
        self,
        service: OmniDLService | None = None,
        *,
        window_title: str = f"OmniDL v{__version__}",
    ) -> None:
        self._service = service or OmniDLService(
            app_version=__version__,
            auto_fetch_ffmpeg=True,
        )
        self._window_title = window_title
        self._window: Any = None
        self._probe_cache: OrderedDict[tuple[str, bool, str, str], MediaInfo] = OrderedDict()
        self._latest_probe: dict[tuple[str, bool], MediaInfo] = {}
        self._max_probe_cache = 64
        self._lock = threading.RLock()
        self._downloading = False
        self._cancel_event: threading.Event | None = None
        self._updating = False
        self._last_queue_progress_ts: float = 0.0

        # Re-bind QueueManager with live WebUI event callbacks sharing the same SQLite store
        self._queue = QueueManager(
            self._service.engine,
            store=QueueStore(db_path=self._service._queue_store.db_path),
            on_change=self._on_queue_change,
            on_progress=self._on_queue_progress,
            on_item_finished=self._on_queue_item_finished,
            on_queue_idle=self._on_queue_idle,
        )

    def attach_window(self, window: Any) -> None:
        self._window = window

    def _emit(self, event_name: str, data: dict[str, Any]) -> None:
        win = self._window
        if win is None:
            return
        try:
            js = f"window.__omnidlEvent && window.__omnidlEvent({json.dumps(event_name)}, {json.dumps(data, ensure_ascii=False)})"
            win.evaluate_js(js)
        except Exception:
            pass

    def _log(self, message: str, level: str = "info") -> None:
        self._emit("log", {"message": message, "level": level})

    # ------------------------------------------------------------------
    # Lifecycle & Concurrency Helpers
    # ------------------------------------------------------------------
    def has_active_work(self) -> bool:
        with self._lock:
            return self._downloading or self._queue.is_running

    def shutdown_active_work(self) -> None:
        with self._lock:
            if self._cancel_event is not None:
                self._cancel_event.set()
            if self._queue.is_running:
                self._queue.cancel_current(stop_queue=True)

    # ------------------------------------------------------------------
    # Bootstrap & App Info
    # ------------------------------------------------------------------
    def get_bootstrap(self) -> dict[str, Any]:
        """Return initial state for all views in one round-trip."""
        app_info = self._service.get_app_info()
        settings = self._service.get_settings()
        queue_items = [queue_item_to_dict(it) for it in self._queue.items()]
        history_items = self._service.history_list(limit=80)
        return {
            "ok": True,
            "app": app_info,
            "settings": settings,
            "queue": {
                "items": queue_items,
                "running": self._queue.is_running,
                "pending_count": self._queue.pending_count,
                "needs_auth_reattach_count": self._queue.needs_auth_reattach_count,
            },
            "history": history_items,
            "history_count": self._service.history.count(),
            "downloading": self._downloading,
        }

    def set_theme(self, theme: str) -> dict[str, Any]:
        clean = "light" if str(theme).strip().lower() == "light" else "dark"
        updated = self._service.update_settings({"theme": clean})
        apply_windows_titlebar_theme(
            self._window_title,
            dark=(clean == "dark"),
            palette=str(updated.get("palette") or "indigo"),
        )
        return {"ok": True, "theme": clean, "settings": updated}

    def set_palette(self, palette: str) -> dict[str, Any]:
        clean = str(palette).strip().lower()
        if clean not in ("indigo", "nordic", "sage", "onyx"):
            clean = "indigo"
        updated = self._service.update_settings({"palette": clean})
        apply_windows_titlebar_theme(
            self._window_title,
            dark=(str(updated.get("theme") or "dark") != "light"),
            palette=clean,
        )
        return {"ok": True, "palette": clean, "settings": updated}

    # ------------------------------------------------------------------
    # Inspect & Live Size Estimation
    # ------------------------------------------------------------------
    def inspect_url(
        self,
        url: str,
        allow_playlist: bool = False,
        cookies_from_browser: str | None = None,
        cookies_file: str | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        raw = (url or "").strip()
        if not raw:
            return {"ok": False, "error": "URL cannot be empty."}
        try:
            normalized = normalize_url(raw)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        detected_platform = detect_platform(normalized)
        browser_key = str(cookies_from_browser or "").strip().lower()
        file_key = str(cookies_file or "").strip()
        cookie_warning: str | None = None

        if file_key:
            file_err = validate_netscape_cookies_file(Path(file_key))
            if file_err:
                cookie_warning = f"{file_err} Inspected without cookies."
                file_key = ""

        key = (normalized, bool(allow_playlist), browser_key, file_key)
        if not force_refresh:
            with self._lock:
                cached = self._probe_cache.get(key)
                if cached is not None:
                    self._probe_cache.move_to_end(key)
                    self._latest_probe[(normalized, bool(allow_playlist))] = cached
                    return {
                        "ok": True,
                        "info": media_info_to_dict(cached),
                        "from_cache": True,
                        "cookie_warning": cookie_warning,
                    }

        def _store_probe(probed: MediaInfo, store_key: tuple[str, bool, str, str]) -> None:
            with self._lock:
                self._probe_cache[store_key] = probed
                self._probe_cache.move_to_end(store_key)
                while len(self._probe_cache) > self._max_probe_cache:
                    evicted_key, _ = self._probe_cache.popitem(last=False)
                    base_k = (evicted_key[0], evicted_key[1])
                    if not any((k[0], k[1]) == base_k for k in self._probe_cache):
                        self._latest_probe.pop(base_k, None)
                self._latest_probe[(normalized, bool(allow_playlist))] = probed

        proxy_val = self._service.get_settings().get("default_proxy")
        try:
            info = self._service.engine.probe(
                normalized,
                allow_playlist=bool(allow_playlist),
                cookies_from_browser=browser_key or None,
                cookies_file=Path(file_key) if file_key else None,
                proxy=proxy_val,
            )
            _store_probe(info, key)
            return {
                "ok": True,
                "info": media_info_to_dict(info),
                "from_cache": False,
                "cookie_warning": cookie_warning,
            }
        except Exception as exc:
            err_cat = getattr(exc, "category", "")
            # Graceful fallback: if browser/file cookies failed to read, retry publicly without cookies
            if (browser_key or file_key) and err_cat in (
                "cookie_access_failed",
                "invalid_cookies_file",
                "cookie_file_missing",
            ):
                try:
                    fallback_info = self._service.engine.probe(
                        normalized,
                        allow_playlist=bool(allow_playlist),
                        cookies_from_browser=None,
                        cookies_file=None,
                        proxy=proxy_val,
                    )
                    _store_probe(fallback_info, (normalized, bool(allow_playlist), "", ""))
                    warn_msg = (
                        f"Cookies could not be read ({exc}); inspected publicly without cookies."
                    )
                    self._log(f"[Cookies Warning] {warn_msg}", level="warn")
                    return {
                        "ok": True,
                        "info": media_info_to_dict(fallback_info),
                        "from_cache": False,
                        "cookie_warning": warn_msg,
                    }
                except Exception:
                    pass

            _LOGGER.warning("Inspect failed for URL: %s", exc)
            return {
                "ok": False,
                "platform": detected_platform,
                "error": str(exc),
                "suggestion": getattr(exc, "suggestion", None),
            }

    def estimate_size(
        self,
        url: str,
        allow_playlist: bool = False,
        mode: str = "video",
        quality: str = "best",
        audio_format: str = "mp3",
        audio_bitrate: str = "192",
        compat_mp4: bool = True,
        clip_spec: str | None = None,
        playlist_items: str | None = None,
    ) -> dict[str, Any]:
        try:
            normalized = normalize_url(url)
        except Exception:
            return {"ok": False, "label": "—", "detail": ""}

        with self._lock:
            info = self._latest_probe.get((normalized, bool(allow_playlist)))
            if info is None:
                info = self._latest_probe.get((normalized, not bool(allow_playlist)))
        if info is None:
            return {"ok": False, "label": "—", "detail": ""}

        try:
            est = self._service.estimate_size_dict(
                info,
                mode=mode,
                quality=quality,
                audio_format=audio_format,
                audio_bitrate=audio_bitrate,
                compat_mp4=bool(compat_mp4),
                clip_spec=clip_spec or None,
                allow_playlist=bool(allow_playlist),
                playlist_items=playlist_items or None,
            )
            return {"ok": True, **est}
        except Exception as exc:
            return {"ok": False, "label": "—", "detail": str(exc)}

    # ------------------------------------------------------------------
    # Single Download
    # ------------------------------------------------------------------
    def start_download(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._downloading:
                return {"ok": False, "error": "A download is already running."}
            if self._queue.is_running:
                return {
                    "ok": False,
                    "error": "Queue is currently running. Click '+ Add to Queue' or stop the queue first.",
                }
            try:
                if payload.get("playlist_items"):
                    parse_playlist_items(str(payload["playlist_items"]))
                req = self._service.build_request(payload)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

            # Persist non-sensitive UI defaults (never cookies_file!)
            with contextlib.suppress(Exception):
                patch: dict[str, Any] = {
                    "output_dir": str(req.output_dir),
                    "organize_by_platform": req.organize_by_platform,
                    "default_mode": req.mode.value,
                    "default_quality": req.quality.value,
                    "default_audio_format": req.audio_format.value,
                    "default_audio_bitrate": req.audio_bitrate,
                    "compat_mp4": req.compat_mp4,
                    "cookies_from_browser": req.cookies_from_browser,
                }
                self._service.update_settings(patch)

            self._downloading = True
            self._cancel_event = threading.Event()
            cancel_ev = self._cancel_event

        cookies_were_used = req.cookies_file
        self._log(f"[Start] ({req.mode.value}) {req.url}")

        last_progress_emit = 0.0
        last_progress_status = ""

        def _on_progress(ev: ProgressEvent) -> None:
            nonlocal last_progress_emit, last_progress_status
            now = time.monotonic()
            pct = round(ev.percent, 1) if ev.percent is not None else None
            is_boundary = (
                ev.status != last_progress_status
                or pct in (0.0, 100.0)
                or ev.status != "downloading"
            )
            if not is_boundary and (now - last_progress_emit) < 0.08:
                return
            last_progress_emit = now
            last_progress_status = ev.status
            self._emit(
                "download_progress",
                {
                    "status": ev.status,
                    "percent": pct,
                    "speed_bytes_per_sec": ev.speed_bytes_per_sec,
                    "eta_seconds": ev.eta_seconds,
                    "filename": ev.filename,
                    "message": ev.message,
                    "item_index": ev.item_index,
                    "item_total": ev.item_total,
                },
            )

        def _worker() -> None:
            try:
                res = self._service.engine.download(
                    req,
                    on_progress=_on_progress,
                    cancel_event=cancel_ev,
                )
            except Exception as exc:
                res = DownloadResult(
                    success=False,
                    url=req.url,
                    mode=req.mode,
                    error_category="error",
                    error_message=str(exc),
                )
            finally:
                with self._lock:
                    self._downloading = False
                    self._cancel_event = None

            cookies_deleted = bool(cookies_were_used is not None and not cookies_were_used.exists())
            if cookies_deleted:
                self._log("[Security] Exported cookies.txt was automatically deleted after download.")

            self._emit(
                "download_done",
                {
                    "result": download_result_to_dict(res),
                    "cookies_deleted": cookies_deleted,
                    "history": self._service.history_list(limit=80),
                    "history_count": self._service.history.count(),
                    "app": self._service.get_app_info(),
                },
            )

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "started": True}

    def cancel_download(self) -> dict[str, Any]:
        with self._lock:
            if self._cancel_event is not None:
                self._cancel_event.set()
                self._log("[Cancel] Stopping active download...")
                return {"ok": True}
        return {"ok": False, "error": "No active download."}

    # ------------------------------------------------------------------
    # Native OS File / Folder Dialogs & Openers
    # ------------------------------------------------------------------
    def browse_folder(self, initial_dir: str | None = None) -> dict[str, Any]:
        if self._window is None:
            return {"ok": False, "path": None}
        try:
            import webview

            dialog_type = getattr(getattr(webview, "FileDialog", webview), "FOLDER", getattr(webview, "FOLDER_DIALOG", 20))
            res = self._window.create_file_dialog(
                dialog_type,
                directory=initial_dir or self._service.get_settings().get("output_dir") or "",
            )
            if res and len(res) > 0:
                chosen = str(res[0])
                self._service.update_settings({"output_dir": chosen})
                return {"ok": True, "path": chosen}
            return {"ok": False, "path": None}
        except Exception as exc:
            return {"ok": False, "path": None, "error": str(exc)}

    def browse_cookies_file(self) -> dict[str, Any]:
        if self._window is None:
            return {"ok": False, "path": None}
        try:
            import webview

            dialog_type = getattr(getattr(webview, "FileDialog", webview), "OPEN", getattr(webview, "OPEN_DIALOG", 10))
            res = self._window.create_file_dialog(
                dialog_type,
                allow_multiple=False,
                file_types=("Cookies text file (*.txt)", "All files (*.*)"),
            )
            if res and len(res) > 0:
                chosen = Path(str(res[0]))
                warning = validate_netscape_cookies_file(chosen)
                return {
                    "ok": warning is None,
                    "path": str(chosen) if warning is None else None,
                    "warning": warning,
                }
            return {"ok": False, "path": None}
        except Exception as exc:
            return {"ok": False, "path": None, "error": str(exc)}

    def export_history_dialog(self, fmt: str = "json") -> dict[str, Any]:
        ext = "csv" if str(fmt).lower() == "csv" else "json"
        if self._window is None:
            return {"ok": False, "error": "Window not attached."}
        try:
            import webview

            dialog_type = getattr(getattr(webview, "FileDialog", webview), "SAVE", getattr(webview, "SAVE_DIALOG", 30))
            res = self._window.create_file_dialog(
                dialog_type,
                save_filename=f"omnidl_history.{ext}",
                file_types=(f"{ext.upper()} Files (*.{ext})",),
            )
            target = res[0] if isinstance(res, (list, tuple)) and res else (res if isinstance(res, str) else None)
            if not target:
                return {"ok": False, "cancelled": True}
            count = self._service.history_export(str(target), fmt=ext)
            return {"ok": True, "count": count, "path": str(target)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _validate_open_path(
        self, raw_path: str, *, is_folder: bool
    ) -> tuple[Path | None, bool, str | None]:
        """Allow opening only paths inside the configured output_dir or recorded in history."""
        cleaned = (raw_path or "").strip()
        if not cleaned:
            return None, False, "Path cannot be empty."
        try:
            resolved = Path(cleaned).expanduser().resolve()
        except OSError as exc:
            return None, False, f"Invalid path: {exc}"

        if not is_folder and resolved.suffix.lower() in _BLOCKED_OPEN_EXTENSIONS:
            return None, False, "Refusing to open executable file types."

        out_dir_raw = str(self._service.get_settings().get("output_dir") or "").strip()
        if out_dir_raw:
            try:
                allowed_root = Path(out_dir_raw).expanduser().resolve()
                if resolved.is_relative_to(allowed_root):
                    return resolved, is_folder, None
            except OSError:
                pass

        # Also allow opening exact files (or their parent folders) previously recorded in History
        try:
            for entry in self._service.history.list_entries(limit=500):
                for fp in entry.file_paths:
                    try:
                        rec_path = fp.expanduser().resolve()
                    except OSError:
                        continue
                    if not is_folder and resolved == rec_path:
                        return resolved, False, None
                    if is_folder and resolved == rec_path.parent:
                        return resolved, False, None
        except Exception:
            pass

        return (
            None,
            False,
            "Opening paths outside the download folder is blocked for security.",
        )

    def open_path(self, path_str: str, is_folder: bool = False) -> dict[str, Any]:
        target, allow_mkdir, err = self._validate_open_path(path_str, is_folder=bool(is_folder))
        if err or target is None:
            return {"ok": False, "error": err or "Path is not allowed."}
        if is_folder and not allow_mkdir and not target.is_dir():
            return {"ok": False, "error": "Folder does not exist."}
        ok = _open_os_path(target, is_folder=allow_mkdir)
        return {"ok": ok}

    def open_log_file(self) -> dict[str, Any]:
        log_path = get_log_file_path()
        if log_path.exists():
            return {"ok": _open_os_path(log_path, is_folder=False), "path": str(log_path)}
        return {"ok": _open_os_path(log_path.parent, is_folder=True), "path": str(log_path.parent)}

    def open_external_url(self, url: str) -> dict[str, Any]:
        if url.startswith(("https://", "http://")):
            webbrowser.open(url)
            return {"ok": True}
        return {"ok": False}

    # ------------------------------------------------------------------
    # Queue API
    # ------------------------------------------------------------------
    def _queue_snapshot(self) -> dict[str, Any]:
        return {
            "items": [queue_item_to_dict(it) for it in self._queue.items()],
            "running": self._queue.is_running,
            "pending_count": self._queue.pending_count,
            "needs_auth_reattach_count": self._queue.needs_auth_reattach_count,
        }

    def _on_queue_change(self) -> None:
        self._emit("queue_changed", self._queue_snapshot())

    def _on_queue_progress(self, item: QueueItem, ev: ProgressEvent) -> None:
        now = time.monotonic()
        pct = round(ev.percent, 1) if ev.percent is not None else None
        if ev.status == "downloading" and pct not in (0.0, 100.0) and (now - self._last_queue_progress_ts) < 0.08:
            return
        self._last_queue_progress_ts = now
        self._emit(
            "queue_progress",
            {
                "item_id": item.item_id,
                "percent": pct,
                "message": ev.filename or ev.message or ev.status,
            },
        )

    def _on_queue_item_finished(self, item: QueueItem, res: DownloadResult) -> None:
        self._emit(
            "queue_item_finished",
            {
                "item": queue_item_to_dict(item),
                "result": download_result_to_dict(res),
                "history": self._service.history_list(limit=80),
                "history_count": self._service.history.count(),
            },
        )

    def _on_queue_idle(self) -> None:
        self._emit("queue_idle", self._queue_snapshot())

    def queue_list(self) -> dict[str, Any]:
        return {"ok": True, **self._queue_snapshot()}

    def queue_add(self, payload: dict[str, Any], title: str = "") -> dict[str, Any]:
        try:
            req = self._service.build_request(payload)
            with self._lock:
                cached = self._latest_probe.get((req.url, bool(req.allow_playlist)))
            effective_title = title or (cached.title if cached else "")
            item = self._queue.add(req.url, req, title=effective_title)
            return {"ok": True, "item": queue_item_to_dict(item), **self._queue_snapshot()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def queue_add_bulk(self, raw_text: str, template_payload: dict[str, Any]) -> dict[str, Any]:
        lines = [ln.strip() for ln in (raw_text or "").splitlines() if ln.strip()]
        if not lines:
            return {"ok": False, "error": "Paste at least one URL."}
        try:
            base_payload = {**template_payload, "url": "https://example.com"}
            template_req = self._service.build_request(base_payload)
            added, rejected = self._queue.add_many(lines, template_req)
            return {
                "ok": True,
                "added_count": len(added),
                "rejected": [{"url": u, "error": err} for u, err in rejected],
                **self._queue_snapshot(),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def queue_start(self) -> dict[str, Any]:
        with self._lock:
            if self._downloading:
                return {
                    "ok": False,
                    "error": "A single download is currently running. Wait for it to finish or cancel it first.",
                }
        started = self._queue.start()
        if not started:
            return {"ok": False, "error": "No pending items in the queue."}
        return {"ok": True, **self._queue_snapshot()}

    def queue_stop(self) -> dict[str, Any]:
        self._queue.cancel_current(stop_queue=True)
        return {"ok": True, **self._queue_snapshot()}

    def queue_remove(self, item_id: str) -> dict[str, Any]:
        ok = self._queue.remove(item_id)
        return {"ok": ok, **self._queue_snapshot()}

    def queue_move(self, item_id: str, delta: int) -> dict[str, Any]:
        ok = self._queue.move_item(item_id, int(delta))
        return {"ok": ok, **self._queue_snapshot()}

    def queue_retry_failed(self) -> dict[str, Any]:
        count = self._queue.retry_failed()
        return {"ok": True, "retried": count, **self._queue_snapshot()}

    def queue_clear_finished(self) -> dict[str, Any]:
        removed = self._queue.clear_finished()
        return {"ok": True, "removed": removed, **self._queue_snapshot()}

    def queue_clear_all(self) -> dict[str, Any]:
        removed = self._queue.clear_all()
        return {"ok": True, "removed": removed, **self._queue_snapshot()}

    # ------------------------------------------------------------------
    # History API
    # ------------------------------------------------------------------
    def history_list(
        self,
        limit: int = 80,
        search: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        items = self._service.history_list(
            limit=max(1, int(limit)),
            search=search or None,
            status=status or None,
        )
        return {
            "ok": True,
            "items": items,
            "total_count": self._service.history.count(),
        }

    def history_delete(self, entry_id: int) -> dict[str, Any]:
        ok = self._service.history_delete(int(entry_id))
        return {"ok": ok, "total_count": self._service.history.count()}

    def history_clear(self) -> dict[str, Any]:
        removed = self._service.history_clear()
        return {"ok": True, "removed": removed, "total_count": 0}

    # ------------------------------------------------------------------
    # Settings, Diagnostics & Updates API
    # ------------------------------------------------------------------
    def get_settings(self) -> dict[str, Any]:
        return {"ok": True, "settings": self._service.get_settings()}

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        try:
            updated = self._service.update_settings(patch)
            if "theme" in patch or "palette" in patch:
                apply_windows_titlebar_theme(
                    self._window_title,
                    dark=(str(updated.get("theme")) != "light"),
                    palette=str(updated.get("palette") or "indigo"),
                )
            return {"ok": True, "settings": updated}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def reset_settings(self) -> dict[str, Any]:
        cfg = reset_config(self._service._config_path)
        self._service._config = cfg
        apply_windows_titlebar_theme(
            self._window_title,
            dark=(cfg.theme != "light"),
            palette=cfg.palette,
        )
        return {"ok": True, "settings": asdict(cfg)}

    def get_diagnostics(self, bootstrap_ffmpeg: bool = False) -> dict[str, Any]:
        diag = self._service.get_diagnostics(bootstrap_ffmpeg=bool(bootstrap_ffmpeg))
        return {"ok": True, "diagnostics": diag, "app": self._service.get_app_info()}

    def check_updates(self, install_engine: bool = True) -> dict[str, Any]:
        with self._lock:
            if install_engine and self.has_active_work():
                return {
                    "ok": False,
                    "error": "Cannot install engine updates while a download or queue is active. Wait until downloads finish.",
                }
            if self._updating:
                return {"ok": False, "error": "Update check already in progress."}
            self._updating = True
        try:
            res = self._service.check_updates(install_engine=bool(install_engine))
            now_ts = time.time()
            with contextlib.suppress(Exception):
                self._service.update_settings(
                    {"last_update_check_ts": now_ts, "last_app_update_check_ts": now_ts}
                )
            return {"ok": True, **res, "app_info": self._service.get_app_info()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            with self._lock:
                self._updating = False

    def maybe_run_weekly_update(self) -> None:
        settings = self._service.get_settings()
        auto_install = bool(settings.get("auto_update_engine", False))
        check_releases = bool(settings.get("check_app_updates", True))
        if not auto_install and not check_releases:
            return
        last_ts = float(
            settings.get("last_update_check_ts")
            or settings.get("last_app_update_check_ts")
            or 0.0
        )
        if not should_run_weekly_check(last_ts):
            return

        def _bg() -> None:
            if auto_install and self.has_active_work():
                return
            # Privacy-first: only auto-install if user explicitly opted into auto_update_engine
            res = self.check_updates(install_engine=auto_install)
            if res.get("ok"):
                self._emit("weekly_update_result", res)

        threading.Thread(target=_bg, daemon=True).start()
