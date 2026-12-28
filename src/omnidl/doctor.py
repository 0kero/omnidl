"""Environment and dependency health diagnostics for OmniDL."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import platform
import sys
from dataclasses import dataclass, field

from .config import load_config
from .ffmpeg_resolver import resolve_ffmpeg
from .js_runtime import resolve_js_runtime


@dataclass
class CheckItem:
    name: str
    status: str  # "ok" | "warn" | "missing"
    detail: str
    fix_hint: str | None = None


@dataclass
class DoctorReport:
    checks: list[CheckItem] = field(default_factory=list)

    @property
    def healthy(self) -> bool:
        return all(c.status != "missing" for c in self.checks)


def _pkg_version(import_name: str, dist_name: str | None = None) -> str | None:
    if importlib.util.find_spec(import_name) is None:
        return None
    try:
        return importlib.metadata.version(dist_name or import_name)
    except Exception:
        try:
            mod = importlib.import_module(import_name)
            ver = getattr(mod, "__version__", None) or getattr(mod, "version_string", None)
            if isinstance(ver, str) and ver.strip():
                return ver.strip()
        except Exception:
            pass
        return "installed"


def _fmt_ver(ver: str | None) -> str:
    if not ver:
        return "Not installed"
    if ver.lower() == "installed":
        return "Installed"
    return f"v{ver}"


def run_doctor(*, auto_fetch_ffmpeg: bool = False) -> DoctorReport:
    checks: list[CheckItem] = []

    # 1. Python version
    py_ver = platform.python_version()
    checks.append(
        CheckItem(
            name="Python",
            status="ok" if sys.version_info >= (3, 10) else "missing",
            detail=f"{py_ver} ({platform.system()} {platform.machine()})",
            fix_hint=None if sys.version_info >= (3, 10) else "Python 3.10+ is required.",
        )
    )

    # 2. yt-dlp
    ytdlp_ver = _pkg_version("yt_dlp", "yt-dlp")
    checks.append(
        CheckItem(
            name="yt-dlp (1,800+ video/audio sites)",
            status="ok" if ytdlp_ver else "missing",
            detail=_fmt_ver(ytdlp_ver),
            fix_hint=None if ytdlp_ver else 'pip install -U "yt-dlp[default]"',
        )
    )

    # 3. gallery-dl (300+ image/gallery/story sites)
    gdl_ver = _pkg_version("gallery_dl", "gallery-dl")
    checks.append(
        CheckItem(
            name="gallery-dl (300+ image & gallery sites)",
            status="ok" if gdl_ver else "warn",
            detail=_fmt_ver(gdl_ver) if gdl_ver else "Not installed (Image mode falls back to direct/OpenGraph only)",
            fix_hint=None if gdl_ver else 'pip install -U "gallery-dl>=1.28.0"',
        )
    )

    # 4. Pillow (Image format conversion for Image mode)
    pil_ver = _pkg_version("PIL", "Pillow")
    checks.append(
        CheckItem(
            name="Pillow (Image format conversion)",
            status="ok" if pil_ver else "warn",
            detail=_fmt_ver(pil_ver) if pil_ver else "Not installed (Image mode keeps original format only)",
            fix_hint=None if pil_ver else "pip install Pillow",
        )
    )

    # 5. FFmpeg / FFprobe
    cfg_ffmpeg = load_config().ffmpeg_location
    ff = (
        resolve_ffmpeg(cfg_ffmpeg, auto_fetch=auto_fetch_ffmpeg)
        if cfg_ffmpeg
        else resolve_ffmpeg(auto_fetch=auto_fetch_ffmpeg)
    )
    if ff.available:
        probe_note = " + ffprobe" if ff.has_ffprobe else " (ffprobe missing)"
        checks.append(
            CheckItem(
                name="FFmpeg / FFprobe",
                status="ok" if ff.has_ffprobe else "warn",
                detail=f"Found via {ff.source}{probe_note} ({ff.ffmpeg_path})",
                fix_hint=None if ff.has_ffprobe else "Install static-ffmpeg or full FFmpeg for ffprobe support.",
            )
        )
    else:
        static_ver = _pkg_version("static_ffmpeg", "static-ffmpeg")
        if static_ver:
            checks.append(
                CheckItem(
                    name="FFmpeg / FFprobe",
                    status="warn",
                    detail=f"static-ffmpeg v{static_ver} installed (binaries will auto-download on first run)",
                    fix_hint="Run 'omnidl doctor --bootstrap-ffmpeg' to pre-download FFmpeg now.",
                )
            )
        else:
            checks.append(
                CheckItem(
                    name="FFmpeg / FFprobe",
                    status="missing",
                    detail="Not found on PATH or bundled packages",
                    fix_hint="pip install static-ffmpeg   (or install system FFmpeg)",
                )
            )

    # 6. JavaScript Runtime (Deno / Node — required by yt-dlp-ejs for full YouTube formats)
    js_rt = resolve_js_runtime()
    checks.append(
        CheckItem(
            name="JavaScript Runtime (YouTube EJS)",
            status="ok" if js_rt.available else "warn",
            detail=f"{js_rt.name} via {js_rt.source} ({js_rt.path})"
            if js_rt.available
            else "No JS runtime (Deno/Node) found — some YouTube qualities may be missing",
            fix_hint=None
            if js_rt.available
            else "Install Deno: winget install DenoLand.Deno  (or Node.js)",
        )
    )

    # 7. curl_cffi (TLS impersonation for Cloudflare/TikTok/anti-bot sites)
    cffi_ver = _pkg_version("curl_cffi", "curl-cffi")
    checks.append(
        CheckItem(
            name="curl_cffi (TLS impersonation)",
            status="ok" if cffi_ver else "warn",
            detail=_fmt_ver(cffi_ver) if cffi_ver else "Not installed (optional, improves anti-bot site coverage)",
            fix_hint=None if cffi_ver else "pip install curl-cffi",
        )
    )

    # 8. Mutagen (audio metadata + embedded cover art)
    mutagen_ver = _pkg_version("mutagen")
    checks.append(
        CheckItem(
            name="mutagen (Audio tags & cover art)",
            status="ok" if mutagen_ver else "warn",
            detail=_fmt_ver(mutagen_ver) if mutagen_ver else "Not installed (optional)",
            fix_hint=None if mutagen_ver else "pip install mutagen",
        )
    )

    # 9. Rich (Terminal UI — CLI only; intentionally excluded from frozen Desktop GUI bundle)
    if not getattr(sys, "frozen", False):
        rich_ver = _pkg_version("rich")
        checks.append(
            CheckItem(
                name="rich (Terminal UI)",
                status="ok" if rich_ver else "missing",
                detail=_fmt_ver(rich_ver) if rich_ver else "Not installed (required by CLI)",
                fix_hint=None if rich_ver else "pip install rich",
            )
        )

    # 10. pywebview (Modern Desktop GUI)
    wv_ver = _pkg_version("webview", "pywebview")
    checks.append(
        CheckItem(
            name="pywebview (Modern Desktop GUI)",
            status="ok" if wv_ver else "warn",
            detail=_fmt_ver(wv_ver) if wv_ver else "Not installed (CLI works; install for 'omnidl gui')",
            fix_hint=None if wv_ver else "pip install pywebview",
        )
    )

    return DoctorReport(checks=checks)
