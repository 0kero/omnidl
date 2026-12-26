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
    """Assign an explicit AppUserModelID so Windows Taskbar displays the OmniDL icon."""
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OmniDL.Desktop.App.1")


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
        from omnidl.ffmpeg_resolver import resolve_and_expose_ffmpeg
        from omnidl.updater import activate_engine_overlay

        activate_engine_overlay()
        resolve_and_expose_ffmpeg(auto_fetch=False)
        from omnidl.gui import launch_gui

        launch_gui()
        return 0
    except Exception:
        _show_fatal_dialog(f"OmniDL failed to start:\n\n{traceback.format_exc()}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
