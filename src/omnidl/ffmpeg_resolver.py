"""Deterministic FFmpeg and FFprobe discovery across system PATH and bundled packages."""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

_PATH_LOCK = threading.Lock()
_LAST_EXPOSED_BIN_DIR: str | None = None


@dataclass(frozen=True)
class FFmpegInfo:
    ffmpeg_path: Path | None
    ffprobe_path: Path | None
    source: str

    @property
    def available(self) -> bool:
        return self.ffmpeg_path is not None and self.ffmpeg_path.is_file()

    @property
    def has_ffprobe(self) -> bool:
        return self.ffprobe_path is not None and self.ffprobe_path.is_file()

    @property
    def ytdlp_location(self) -> str | None:
        """Return the optimal ffmpeg_location value for yt-dlp."""
        if not self.available or self.ffmpeg_path is None:
            return None
        if (
            self.has_ffprobe
            and self.ffprobe_path is not None
            and self.ffmpeg_path.parent == self.ffprobe_path.parent
        ):
            return str(self.ffmpeg_path.parent)
        return str(self.ffmpeg_path)


def _exe_names(base: str) -> tuple[str, ...]:
    if os.name == "nt":
        return (f"{base}.exe", base)
    return (base,)


def _check_location(location: Path, source: str) -> FFmpegInfo | None:
    if location.is_file():
        parent = location.parent
        ffprobe = None
        for name in _exe_names("ffprobe"):
            candidate = parent / name
            if candidate.is_file():
                ffprobe = candidate
                break
        return FFmpegInfo(ffmpeg_path=location, ffprobe_path=ffprobe, source=source)

    if location.is_dir():
        ffmpeg = None
        ffprobe = None
        for name in _exe_names("ffmpeg"):
            candidate = location / name
            if candidate.is_file():
                ffmpeg = candidate
                break
        for name in _exe_names("ffprobe"):
            candidate = location / name
            if candidate.is_file():
                ffprobe = candidate
                break
        if ffmpeg is not None:
            return FFmpegInfo(ffmpeg_path=ffmpeg, ffprobe_path=ffprobe, source=source)
    return None


def ensure_ffmpeg_on_path(info: FFmpegInfo) -> bool:
    """Prepend resolved FFmpeg directory to process PATH so yt-dlp FFmpegFD (clipping) finds it.

    yt-dlp's FFmpegFD.available() checks PATH rather than opts['ffmpeg_location'] and caches
    FFmpegPostProcessor._versions at class level. Prepending to process PATH and clearing
    any stale cache guarantees --clip / download_ranges works without system PATH edits.
    """
    if not info.available or info.ffmpeg_path is None:
        return False

    global _LAST_EXPOSED_BIN_DIR
    bin_dir = str(info.ffmpeg_path.parent)
    norm_bin = os.path.normcase(bin_dir)
    with _PATH_LOCK:
        current_path = os.environ.get("PATH", "")
        parts = [p for p in current_path.split(os.pathsep) if p]
        if not parts or os.path.normcase(parts[0]) != norm_bin:
            filtered = [p for p in parts if os.path.normcase(p) != norm_bin]
            os.environ["PATH"] = os.pathsep.join([bin_dir, *filtered])
        bin_dir_changed = norm_bin != _LAST_EXPOSED_BIN_DIR
        _LAST_EXPOSED_BIN_DIR = norm_bin

        # Clear cached FFmpeg version probe in yt-dlp only when resolved FFmpeg directory actually changed
        ff_mod = sys.modules.get("yt_dlp.postprocessor.ffmpeg")
        if ff_mod is not None:
            ff_cls = getattr(ff_mod, "FFmpegPostProcessor", None)
            if ff_cls is not None:
                if bin_dir_changed:
                    if hasattr(ff_cls, "_version_cache") and isinstance(ff_cls._version_cache, dict):
                        ff_cls._version_cache.clear()
                        ff_cls._version_cache[None] = None
                    if hasattr(ff_cls, "_features_cache") and isinstance(ff_cls._features_cache, dict):
                        ff_cls._features_cache.clear()
                ctx_var = getattr(ff_cls, "_ffmpeg_location", None)
                if ctx_var is not None and info.ytdlp_location:
                    with contextlib.suppress(Exception):
                        ctx_var.set(info.ytdlp_location)

    return True


def resolve_ffmpeg(
    custom_location: str | Path | None = None,
    *,
    auto_fetch: bool = False,
) -> FFmpegInfo:
    """Resolve FFmpeg/FFprobe in deterministic priority order.

    1. Explicit custom_location argument
    2. OMNIDL_FFMPEG environment variable
    3. Bundled app bin/ (PyInstaller frozen executable or project-local ./bin)
    4. System PATH (shutil.which)
    5. static-ffmpeg package (auto-fetched on demand when auto_fetch=True, or already cached)
    6. imageio-ffmpeg package (if installed)
    """
    # 1. Explicit custom location
    if custom_location:
        found = _check_location(Path(custom_location).expanduser(), "custom")
        if found:
            return found

    # 2. Environment variable
    env_loc = os.environ.get("OMNIDL_FFMPEG")
    if env_loc:
        found = _check_location(Path(env_loc).expanduser(), "env:OMNIDL_FFMPEG")
        if found:
            return found

    # 3. Bundled app bin/ (preferred over system PATH to avoid stale system FFmpeg builds)
    candidate_dirs: list[tuple[Path, str]] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidate_dirs.append((exe_dir / "bin", "bundled bin/"))
        candidate_dirs.append((exe_dir, "bundled exe dir"))
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidate_dirs.append((Path(meipass) / "bin", "bundled _MEIPASS/bin"))
    candidate_dirs.append((Path(__file__).resolve().parents[2] / "bin", "local bin/"))

    for cand_dir, label in candidate_dirs:
        found_local = _check_location(cand_dir, label)
        if found_local:
            return found_local

    # 4. System PATH
    which_ffmpeg = shutil.which("ffmpeg")
    if which_ffmpeg:
        which_ffprobe = shutil.which("ffprobe")
        return FFmpegInfo(
            ffmpeg_path=Path(which_ffmpeg),
            ffprobe_path=Path(which_ffprobe) if which_ffprobe else None,
            source="system PATH",
        )

    # 5. static-ffmpeg
    try:
        from static_ffmpeg import run as static_run  # type: ignore[import-untyped]

        # Check already-downloaded binary directory without network if auto_fetch=False
        bin_dir = Path(static_run.get_platform_dir())
        found_cached = _check_location(bin_dir, "static-ffmpeg (cached)")
        if found_cached:
            return found_cached

        if auto_fetch:
            ffmpeg_str, ffprobe_str = static_run.get_or_fetch_platform_executables_else_raise()
            return FFmpegInfo(
                ffmpeg_path=Path(ffmpeg_str),
                ffprobe_path=Path(ffprobe_str) if ffprobe_str else None,
                source="static-ffmpeg",
            )
    except Exception:
        pass

    # 6. imageio-ffmpeg fallback
    try:
        import imageio_ffmpeg  # type: ignore[import-untyped]

        exe = Path(imageio_ffmpeg.get_ffmpeg_exe())
        if exe.is_file():
            return FFmpegInfo(ffmpeg_path=exe, ffprobe_path=None, source="imageio-ffmpeg")
    except Exception:
        pass

    return FFmpegInfo(ffmpeg_path=None, ffprobe_path=None, source="not found")


def resolve_and_expose_ffmpeg(
    custom_location: str | Path | None = None,
    *,
    auto_fetch: bool = False,
) -> FFmpegInfo:
    """Resolve FFmpeg/FFprobe and expose its directory on process PATH."""
    info = resolve_ffmpeg(custom_location, auto_fetch=auto_fetch)
    if info.available:
        ensure_ffmpeg_on_path(info)
    return info
