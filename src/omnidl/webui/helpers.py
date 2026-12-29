"""OS integration, cookie validation, path safety, and Win32 titlebar helpers for OmniDL WebUI."""

from __future__ import annotations

import contextlib
import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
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
}

LIGHT_CAPTION_COLORS: dict[str, str] = {
    "indigo": "#f3f5f8",
}


_MAX_COOKIE_PREVIEW_BYTES = 64 * 1024  # Read only first 64 KiB to prevent UI freeze on huge files


def validate_netscape_cookies_file(path: Path) -> str | None:
    """Return an error message if path is not a valid Netscape cookies.txt file, else None."""
    if not path.is_file():
        return "Selected cookies file does not exist."
    try:
        with path.open("rb") as fh:
            raw = fh.read(_MAX_COOKIE_PREVIEW_BYTES)
        text = raw.decode("utf-8", errors="replace")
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


def _configure_win32_apis() -> None:
    """Explicitly configure argtypes/restype on Win32 calls to prevent 64-bit HANDLE/HWND truncation."""
    if sys.platform != "win32":
        return
    with contextlib.suppress(Exception):
        u32 = ctypes.windll.user32
        u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u32.FindWindowW.restype = wintypes.HWND
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindow.restype = wintypes.BOOL
        u32.IsIconic.argtypes = [wintypes.HWND]
        u32.IsIconic.restype = wintypes.BOOL
        u32.IsWindowVisible.argtypes = [wintypes.HWND]
        u32.IsWindowVisible.restype = wintypes.BOOL
        u32.BringWindowToTop.argtypes = [wintypes.HWND]
        u32.BringWindowToTop.restype = wintypes.BOOL
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.restype = wintypes.BOOL
        u32.RedrawWindow.argtypes = [
            wintypes.HWND,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.UINT,
        ]
        u32.RedrawWindow.restype = wintypes.BOOL
        u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int
        u32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        u32.LoadImageW.restype = wintypes.HANDLE
        u32.SendMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        u32.SendMessageW.restype = ctypes.c_ssize_t
    with contextlib.suppress(Exception):
        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long


def _find_omnidl_hwnd(window_title: str) -> int:
    """Locate an existing OmniDL window by exact title or 'OmniDL v' title prefix."""
    if sys.platform != "win32":
        return 0
    u32 = ctypes.windll.user32
    hwnd = u32.FindWindowW(None, window_title)
    if hwnd:
        return int(hwnd)

    found: list[int] = []
    enum_proc_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(cur_hwnd: int, _lparam: int) -> bool:
        if not u32.IsWindowVisible(cur_hwnd) and not u32.IsIconic(cur_hwnd):
            return True
        length = u32.GetWindowTextLengthW(cur_hwnd)
        if length <= 0 or length > 256:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        u32.GetWindowTextW(cur_hwnd, buf, length + 1)
        title_text = buf.value or ""
        if title_text.startswith("OmniDL v"):
            found.append(int(cur_hwnd))
            return False
        return True

    with contextlib.suppress(Exception):
        u32.EnumWindows(enum_proc_t(_cb), 0)
    return found[0] if found else 0


def focus_existing_window(window_title: str) -> bool:
    """Restore (only if minimized), focus, and repaint an already-running OmniDL window.

    Avoids calling SW_RESTORE on a maximized/visible Edge WebView2 window, which can leave
    DirectComposition surfaces blank until manually resized.
    """
    if sys.platform != "win32":
        return False
    try:
        _configure_win32_apis()
        u32 = ctypes.windll.user32
        hwnd = _find_omnidl_hwnd(window_title)
        if not hwnd:
            return False
        if u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd, 9)  # SW_RESTORE only when minimized
        else:
            u32.ShowWindow(hwnd, 5)  # SW_SHOW preserves maximized state cleanly
        u32.BringWindowToTop(hwnd)
        u32.SetForegroundWindow(hwnd)
        # RDW_INVALIDATE (0x0001) | RDW_ALLCHILDREN (0x0080) | RDW_UPDATENOW (0x0100)
        u32.RedrawWindow(hwnd, None, None, 0x0181)
        return True
    except Exception:
        return False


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
        _configure_win32_apis()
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
        _configure_win32_apis()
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
