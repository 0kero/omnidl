"""Shared GUI utility helpers and Windows Arabic/non-Latin Ctrl shortcut handler."""

from __future__ import annotations

import os
import subprocess
import sys
import tkinter as tk
from pathlib import Path

_VK_SHORTCUT_EVENTS: dict[int, str] = {
    67: "<<Copy>>",   # C
    86: "<<Paste>>",  # V
    88: "<<Cut>>",    # X
    90: "<<Undo>>",   # Z
}
_LATIN_SHORTCUT_KEYSYMS = frozenset({"a", "c", "v", "x", "z"})


def handle_non_latin_ctrl_shortcut(event: object) -> str | None:
    """Fix Ctrl+A/C/V/X/Z in Tkinter/CustomTkinter on Windows when Arabic/non-Latin keyboard is active."""
    keysym = str(getattr(event, "keysym", "") or "").lower()
    if keysym in _LATIN_SHORTCUT_KEYSYMS:
        return None

    keycode = getattr(event, "keycode", None)
    widget = getattr(event, "widget", None)
    if widget is None or not isinstance(keycode, int):
        return None

    is_entry = isinstance(widget, tk.Entry)
    is_text = isinstance(widget, tk.Text)
    if not (is_entry or is_text):
        return None

    if keycode == 65:
        if is_entry:
            widget.select_range(0, "end")
            widget.icursor("end")
        else:
            widget.tag_add("sel", "1.0", "end-1c")
            widget.mark_set("insert", "end")
        return "break"

    virtual_event = _VK_SHORTCUT_EVENTS.get(keycode)
    if virtual_event is not None:
        widget.event_generate(virtual_event)
        return "break"

    return None


def open_path(path: Path, *, is_folder: bool = False) -> None:
    if is_folder:
        path.mkdir(parents=True, exist_ok=True)
    elif not path.exists():
        return
    if sys.platform == "win32":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "Unknown"
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_speed(bps: float | None) -> str:
    if not bps or bps <= 0:
        return ""
    val = bps
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if val < 1024:
            return f"{val:.1f} {unit}"
        val /= 1024
    return f"{val:.1f} TB/s"


def resource_path(relative: str) -> Path:
    """Resolve bundled assets in both PyInstaller frozen builds and source checkouts."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            cand = Path(meipass) / relative
            if cand.exists():
                return cand
        exe_cand = Path(sys.executable).resolve().parent / relative
        if exe_cand.exists():
            return exe_cand
    return Path(__file__).resolve().parents[3] / relative
