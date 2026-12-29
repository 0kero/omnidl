"""Windows Desktop entry point for frozen PyInstaller builds and direct GUI launch."""

from __future__ import annotations

import contextlib
import ctypes
import multiprocessing
import os
import sys
import traceback


def _ensure_std_streams() -> None:
    """Guard against None stdout/stderr in PyInstaller --windowed builds."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115


def _set_windows_app_id() -> None:
    """Assign AppUserModelID and Per-Monitor DPI Awareness v2 for razor-sharp fonts on Win11."""
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        with contextlib.suppress(Exception):
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        with contextlib.suppress(Exception):
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OmniDL.Desktop.App.3")


def _show_fatal_dialog(message: str) -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.MessageBoxW(0, message, "OmniDL — Startup Error", 0x10)
            return
        except Exception:
            pass
    print(message, file=sys.stderr)


def main() -> int:
    multiprocessing.freeze_support()
    _ensure_std_streams()
    _set_windows_app_id()
    try:
        import logging

        from omnidl import __version__
        from omnidl.config import load_config
        from omnidl.ffmpeg_resolver import resolve_and_expose_ffmpeg
        from omnidl.js_runtime import resolve_and_expose_js_runtime
        from omnidl.logging_setup import configure_logging
        from omnidl.staging import cleanup_orphaned_staging_dirs
        from omnidl.updater import activate_engine_overlay

        configure_logging()
        logging.getLogger("omnidl").info("Launching OmniDL v%s desktop application.", __version__)
        activate_engine_overlay()
        cfg = load_config()
        resolve_and_expose_ffmpeg(cfg.ffmpeg_location, auto_fetch=False)
        resolve_and_expose_js_runtime()
        with contextlib.suppress(Exception):
            cleanup_orphaned_staging_dirs(cfg.output_path)

        from omnidl.webui import launch_modern_gui

        launch_modern_gui()
        return 0
    except Exception:
        tb = traceback.format_exc()
        safe_tb = tb
        with contextlib.suppress(Exception):
            import logging

            from omnidl.logging_setup import redact_sensitive_text

            safe_tb = redact_sensitive_text(tb)
            logging.getLogger("omnidl").critical("Fatal startup error:\n%s", safe_tb)
        _show_fatal_dialog(f"OmniDL failed to start:\n\n{safe_tb}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
