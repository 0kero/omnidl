"""Unified configuration & input validation helpers shared across Config, Service, CLI, and WebUI."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

VALID_THEMES = frozenset({"dark", "light"})
VALID_PALETTES = frozenset({"indigo"})
VALID_BROWSERS = frozenset(
    {"chrome", "edge", "firefox", "brave", "opera", "vivaldi", "chromium", "safari"}
)
VALID_PROXY_SCHEMES = (
    "http://",
    "https://",
    "socks4://",
    "socks4a://",
    "socks5://",
    "socks5h://",
)

_BLOCKED_POSIX_ROOTS = frozenset(
    {"/", "/etc", "/usr", "/bin", "/sbin", "/boot", "/dev", "/proc", "/sys", "/system"}
)


def coerce_bool(val: Any, default: bool) -> bool:
    """Coerce booleans, integers, or string flags ('true'/'false'/'on'/'off') cleanly."""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off", ""):
            return False
    return default


def proxy_has_credentials(proxy: str | None) -> bool:
    """Return True if a proxy URL embeds a username or password."""
    if not proxy or not isinstance(proxy, str):
        return False
    try:
        parsed = urlparse(proxy.strip())
        return bool(parsed.username or parsed.password or "@" in (parsed.netloc or ""))
    except ValueError:
        return "@" in proxy


def validate_proxy_url(raw: Any, *, allow_credentials: bool = False) -> str | None:
    """Validate and normalize an optional proxy URL."""
    text = str(raw).strip() if raw is not None else ""
    if not text:
        return None
    if not text.lower().startswith(VALID_PROXY_SCHEMES):
        raise ValueError(
            "Proxy URL must start with http://, https://, socks4://, or socks5://."
        )
    if not allow_credentials and proxy_has_credentials(text):
        raise ValueError(
            "Proxy credentials (user:pass@) cannot be saved in config.json for security. "
            "Use a local/unauthenticated proxy or pass --proxy per session."
        )
    return text


def validate_browser_cookies(raw: Any) -> str | None:
    """Validate and normalize a browser cookies specification (e.g. 'firefox' or 'chrome:Profile 1')."""
    text = str(raw).strip() if raw is not None else ""
    low = text.lower()
    if low in ("", "none", "off"):
        return None
    if ":" in text:
        base_browser, prof = text.split(":", 1)
        base_browser = base_browser.strip().lower()
        prof = prof.strip()
        normalized = f"{base_browser}:{prof}" if prof else base_browser
    else:
        base_browser = low
        normalized = base_browser
    if base_browser not in VALID_BROWSERS:
        allowed = ", ".join(sorted(VALID_BROWSERS))
        raise ValueError(f"Unsupported browser '{raw}'. Choose from: {allowed}.")
    return normalized


def validate_audio_bitrate(raw: Any) -> str:
    """Validate audio bitrate ('0'/'vbr' or integer 32–512 kbps)."""
    text = str(raw or "").strip().lower().rstrip("k")
    if text in ("0", "vbr"):
        return "0"
    if text.isascii() and text.isdigit() and 32 <= int(text) <= 512:
        return text
    raise ValueError(f"Invalid audio bitrate '{raw}'. Choose '0' (VBR) or 32–512 kbps.")


def validate_sponsorblock(raw: Any) -> str | None:
    """Validate SponsorBlock mode ('off'/'none'/'' -> None, 'mark', or 'remove')."""
    text = str(raw).strip().lower() if raw is not None else ""
    if text in ("", "none", "off"):
        return None
    if text in ("mark", "remove"):
        return text
    raise ValueError("SponsorBlock mode must be 'off', 'mark', or 'remove'.")


def validate_concurrent_fragments(raw: Any) -> int:
    """Validate concurrent HLS/DASH fragments count (1–16)."""
    try:
        n_frag = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Concurrent fragments must be an integer between 1 and 16.") from exc
    if not (1 <= n_frag <= 16):
        raise ValueError("Concurrent fragments must be between 1 and 16.")
    return n_frag


def is_dangerous_system_dir(raw_dir: str) -> bool:
    """Return True if raw_dir points to a drive root or critical OS system directory."""
    try:
        resolved = Path(raw_dir).expanduser().resolve()
    except OSError:
        return False

    # Drive root (e.g. C:\ or /)
    if resolved == resolved.parent:
        return True

    norm = os.path.normcase(str(resolved)).rstrip("\\/")
    if os.name == "nt":
        win_roots: set[str] = set()
        for env_var in ("WINDIR", "SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
            val = os.environ.get(env_var)
            if val:
                win_roots.add(os.path.normcase(str(Path(val).resolve())).rstrip("\\/"))
        win_roots.update({"c:\\windows", "c:\\program files", "c:\\program files (x86)"})
        return any(norm == blocked or norm.startswith(blocked + "\\") for blocked in win_roots)

    return norm in _BLOCKED_POSIX_ROOTS or any(
        norm.startswith(root + "/") for root in _BLOCKED_POSIX_ROOTS if root != "/"
    )


def validate_output_dir(raw: Any, *, block_system_roots: bool = False) -> str:
    """Validate an output directory string, optionally rejecting OS system/root paths."""
    clean_dir = str(raw or "").strip()
    if not clean_dir:
        raise ValueError("Output directory cannot be empty.")
    if block_system_roots and is_dangerous_system_dir(clean_dir):
        raise ValueError(
            "System and drive-root directories cannot be used as the download folder for security."
        )
    return clean_dir
