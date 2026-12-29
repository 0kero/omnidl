"""Native Edge WebView2 desktop window launcher for OmniDL."""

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
from ..staging import cleanup_orphaned_staging_dirs
from .bridge import WebUIBridge, apply_windows_titlebar_theme, apply_windows_window_icon
from .helpers import DARK_CAPTION_COLORS, LIGHT_CAPTION_COLORS, focus_existing_window

_LOGGER = logging.getLogger("omnidl.webui.app")
_WIN_MUTEX_HANDLE: object = None
_ERROR_ALREADY_EXISTS = 183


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
    repo_ico = Path(__file__).resolve().parents[3] / "assets" / "omnidl.ico"
    if repo_ico.is_file():
        return repo_ico
    return Path(__file__).resolve().parent / "static" / "omnidl.ico"


def launch_modern_gui() -> None:
    """Launch OmniDL in a native Edge WebView2 desktop window."""
    configure_logging()
    try:
        import webview
    except ImportError as exc:
        _LOGGER.error("pywebview is not installed: %s", exc)
        raise RuntimeError(
            "pywebview is required for the OmniDL Desktop GUI. Install it with: pip install pywebview"
        ) from exc

    title = f"OmniDL v{__version__} — Universal Media Downloader"
    global _WIN_MUTEX_HANDLE
    if sys.platform == "win32":
        from ctypes import wintypes

        with contextlib.suppress(Exception):
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        with contextlib.suppress(Exception):
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        with contextlib.suppress(Exception):
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OmniDL.Desktop.App.3")
        with contextlib.suppress(Exception):
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
            k32.CreateMutexW.restype = wintypes.HANDLE
            # Named mutex enforces true single-instance & lets Inno Setup (AppMutex) detect running app
            _WIN_MUTEX_HANDLE = k32.CreateMutexW(
                None, False, "OmniDL_SingleInstance_Mutex_v3"
            )
            if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
                _LOGGER.info("Another OmniDL instance is already running; focusing existing window.")
                focus_existing_window(title)
                return

    cfg = load_config()
    resolve_and_expose_ffmpeg(cfg.ffmpeg_location, auto_fetch=False)
    resolve_and_expose_js_runtime()
    with contextlib.suppress(Exception):
        cleanup_orphaned_staging_dirs(cfg.output_path)

    static_dir = _resolve_webui_static_dir()
    index_html = static_dir / "index.html"
    if not index_html.is_file():
        raise FileNotFoundError(f"OmniDL WebUI assets missing: {index_html}")

    service = OmniDLService(app_version=__version__, auto_fetch_ffmpeg=True)
    bridge = WebUIBridge(service, window_title=title)

    bg_color = (
        DARK_CAPTION_COLORS.get(cfg.palette, "#0f1014")
        if cfg.theme != "light"
        else LIGHT_CAPTION_COLORS.get(cfg.palette, "#f3f5f8")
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
    if window is None:
        raise RuntimeError("pywebview failed to create the OmniDL desktop window.")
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
                from ctypes import wintypes

                u32 = ctypes.windll.user32
                u32.MessageBoxW.argtypes = [
                    wintypes.HWND,
                    wintypes.LPCWSTR,
                    wintypes.LPCWSTR,
                    wintypes.UINT,
                ]
                u32.MessageBoxW.restype = ctypes.c_int
                # MB_YESNO (0x04) | MB_ICONWARNING (0x30) -> IDYES = 6
                choice = u32.MessageBoxW(
                    0,
                    "A download is currently running.\n\n"
                    "Stop the active download, clean up partial files, and exit OmniDL?",
                    "OmniDL — Download in Progress",
                    0x04 | 0x30,
                )
                if choice != 6:
                    return False
            bridge.shutdown_active_work()
            deadline = time.monotonic() + 1.8
            while time.monotonic() < deadline and bridge.has_active_work():
                time.sleep(0.05)
        return True

    window.events.shown += _on_shown
    window.events.closing += _on_closing

    ico = _resolve_icon_path()
    start_kwargs: dict[str, object] = {"debug": False}
    if sys.platform == "win32":
        start_kwargs["gui"] = "edgechromium"
    if ico.is_file():
        start_kwargs["icon"] = str(ico)

    def _run_start() -> None:
        try:
            webview.start(**start_kwargs)  # type: ignore[arg-type]
        except TypeError:
            # Older pywebview versions do not accept icon= on Windows
            start_kwargs.pop("icon", None)
            webview.start(**start_kwargs)  # type: ignore[arg-type]

    try:
        _run_start()
    except Exception as exc:
        if sys.platform == "win32" and "webview2" in str(exc).lower():
            raise RuntimeError(
                "Microsoft Edge WebView2 Runtime is required to run OmniDL Desktop.\n"
                "Install it from https://developer.microsoft.com/en-us/microsoft-edge/webview2/ "
                "and relaunch OmniDL."
            ) from exc
        raise
