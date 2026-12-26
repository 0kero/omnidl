"""Native Edge WebView2 desktop window launcher for OmniDL v3.0."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import sys
import time
from pathlib import Path

from .. import __version__
from ..config import load_config
from ..ffmpeg_resolver import resolve_and_expose_ffmpeg
from ..js_runtime import resolve_and_expose_js_runtime
from ..logging_setup import configure_logging
from ..service import OmniDLService
from .bridge import WebUIBridge, apply_windows_titlebar_theme, apply_windows_window_icon

_LOGGER = logging.getLogger("omnidl.webui.app")
_WIN_MUTEX_HANDLE: object = None


def _resolve_webui_static_dir() -> Path:
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            cand = Path(meipass) / "omnidl" / "webui" / "static"
            if cand.is_dir():
                return cand
            cand2 = Path(meipass) / "webui" / "static"
            if cand2.is_dir():
                return cand2
        exe_cand = Path(sys.executable).resolve().parent / "webui" / "static"
        if exe_cand.is_dir():
            return exe_cand
    return Path(__file__).resolve().parent / "static"


def _resolve_icon_path() -> Path:
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            cand = Path(meipass) / "assets" / "omnidl.ico"
            if cand.is_file():
                return cand
        exe_cand = Path(sys.executable).resolve().parent / "_internal" / "assets" / "omnidl.ico"
        if exe_cand.is_file():
            return exe_cand
    return Path(__file__).resolve().parents[3] / "assets" / "omnidl.ico"


def launch_modern_gui() -> None:
    """Launch OmniDL v3.0 in a native Edge WebView2 desktop window."""
    configure_logging()
    try:
        import webview
    except ImportError as exc:
        _LOGGER.error("pywebview is not installed: %s", exc)
        raise RuntimeError(
            "pywebview is required for the OmniDL v3.0 Desktop GUI. Install it with: pip install pywebview"
        ) from exc

    global _WIN_MUTEX_HANDLE
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        with contextlib.suppress(Exception):
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        with contextlib.suppress(Exception):
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OmniDL.Desktop.App.3")
        with contextlib.suppress(Exception):
            # Named mutex lets Inno Setup (AppMutex) detect a running instance cleanly on upgrade
            _WIN_MUTEX_HANDLE = ctypes.windll.kernel32.CreateMutexW(
                None, False, "OmniDL_SingleInstance_Mutex_v3"
            )

    cfg = load_config()
    resolve_and_expose_ffmpeg(cfg.ffmpeg_location, auto_fetch=False)
    resolve_and_expose_js_runtime()

    static_dir = _resolve_webui_static_dir()
    index_html = static_dir / "index.html"
    if not index_html.is_file():
        raise FileNotFoundError(f"OmniDL WebUI assets missing: {index_html}")

    title = f"OmniDL v{__version__} — Universal Media Downloader"
    service = OmniDLService(app_version=__version__, auto_fetch_ffmpeg=True)
    bridge = WebUIBridge(service, window_title=title)

    dark_bg_map = {
        "indigo": "#0f1014",
        "nordic": "#101216",
        "sage": "#111312",
        "onyx": "#0f0f0f",
    }
    bg_color = (
        dark_bg_map.get(cfg.palette, "#0f1014")
        if cfg.theme != "light"
        else "#f3f5f8"
    )

    window = webview.create_window(
        title=title,
        url=str(index_html),
        js_api=bridge,
        width=1120,
        height=790,
        min_size=(880, 670),
        background_color=bg_color,
        text_select=True,
    )
    bridge.attach_window(window)

    def _on_shown() -> None:
        apply_windows_titlebar_theme(
            title,
            dark=(cfg.theme != "light"),
            palette=cfg.palette,
        )
        apply_windows_window_icon(title, _resolve_icon_path())
        bridge.maybe_run_weekly_update()

    def _on_closing() -> bool:
        if bridge.has_active_work():
            if sys.platform == "win32":
                # MB_YESNO (0x04) | MB_ICONWARNING (0x30) -> IDYES = 6
                choice = ctypes.windll.user32.MessageBoxW(
                    0,
                    "A download is currently running.\n\n"
                    "Stop the active download, clean up partial files, and exit OmniDL?",
                    "OmniDL — Download in Progress",
                    0x04 | 0x30,
                )
                if choice != 6:
                    return False
            bridge.shutdown_active_work()
            time.sleep(0.35)
        return True

    window.events.shown += _on_shown
    window.events.closing += _on_closing

    ico = _resolve_icon_path()
    start_kwargs: dict[str, object] = {"debug": False}
    if sys.platform == "win32":
        start_kwargs["gui"] = "edgechromium"
    if ico.is_file():
        start_kwargs["icon"] = str(ico)

    try:
        webview.start(**start_kwargs)  # type: ignore[arg-type]
    except TypeError:
        # Older pywebview versions do not accept icon= on Windows
        start_kwargs.pop("icon", None)
        webview.start(**start_kwargs)  # type: ignore[arg-type]
