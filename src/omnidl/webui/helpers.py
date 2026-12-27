"""OS integration, cookie validation, path safety, and Win32 titlebar helpers for OmniDL WebUI."""

from __future__ import annotations

import contextlib
import ctypes
import os
import subprocess
import sys
from pathlib import Path

BLOCKED_OPEN_EXTENSIONS: frozenset[str] = frozenset(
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

DARK_CAPTION_COLORS: dict[str, str] = {
    "indigo": "#0f1014",
    "nordic": "#101216",
    "sage": "#111312",
    "onyx": "#0f0f0f",
}

LIGHT_CAPTION_COLORS: dict[str, str] = {
    "indigo": "#f3f5f8",
    "nordic": "#f3f6fa",
    "sage": "#f3f7f5",
    "onyx": "#f5f5f5",
}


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


def open_os_path(path: Path, *, is_folder: bool = False) -> bool:
    """Open a local file or directory in the operating system's default handler."""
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


def _hex_to_colorref(hex_color: str) -> int:
    cleaned = str(hex_color or "").strip().lstrip("#")
    if len(cleaned) != 6:
        cleaned = "0f1014"
    try:
        r = int(cleaned[0:2], 16)
        g = int(cleaned[2:4], 16)
        b = int(cleaned[4:6], 16)
    except ValueError:
        r, g, b = 0x0F, 0x10, 0x14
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
        for attr in (20, 19):
            res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)
            )
            if res == 0:
                ok = True
                break
        color_hex = (
            DARK_CAPTION_COLORS.get(palette, "#0f1014")
            if dark
            else LIGHT_CAPTION_COLORS.get(palette, "#f3f5f8")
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
