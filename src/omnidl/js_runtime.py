"""JavaScript runtime (Deno / Node / Bun / QuickJS) discovery for full YouTube yt-dlp-ejs support."""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .ffmpeg_resolver import _PATH_LOCK
from .web_image_fallback import build_ssl_opener

DENO_PINNED_VERSION = "2.9.10"
DENO_WIN64_EXE_SHA256 = "428008ea031e5de664a50d321e1f628bde45d6d40d333e861868b1af412340b2"
MAX_DENO_ZIP_BYTES = 120 * 1024 * 1024  # 120 MiB cap for official Deno archive
MAX_DENO_EXE_BYTES = 200 * 1024 * 1024  # 200 MiB uncompressed cap
DENO_WIN64_ZIP_URL = (
    f"https://github.com/denoland/deno/releases/download/v{DENO_PINNED_VERSION}/"
    "deno-x86_64-pc-windows-msvc.zip"
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(128 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


@dataclass(frozen=True)
class JSRuntimeInfo:
    name: str | None
    path: Path | None
    source: str  # "bundled" | "system PATH" | "missing"

    @property
    def available(self) -> bool:
        return self.path is not None and self.path.is_file()


def _candidate_bundled_bin_dirs() -> list[Path]:
    dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        dirs.append(exe_dir / "bin")
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            dirs.append(Path(meipass) / "bin")
    else:
        # Check local dist/OmniDL/bin or build cache if present during dev
        repo_root = Path(__file__).resolve().parents[2]
        dirs.append(repo_root / "bin")
    return dirs


def resolve_js_runtime() -> JSRuntimeInfo:
    """Locate a JavaScript runtime supported by yt-dlp-ejs (prefers bundled or system Deno)."""
    exe_suffix = ".exe" if os.name == "nt" else ""

    # 1. Bundled deno alongside OmniDL.exe
    for bin_dir in _candidate_bundled_bin_dirs():
        cand = bin_dir / f"deno{exe_suffix}"
        if cand.is_file():
            return JSRuntimeInfo(name="deno", path=cand.resolve(), source="bundled")

    # 2. System PATH (yt-dlp priority order: deno -> node -> bun -> qjs)
    for rt_name in ("deno", "node", "bun", "qjs"):
        found = shutil.which(rt_name)
        if found:
            return JSRuntimeInfo(name=rt_name, path=Path(found).resolve(), source="system PATH")

    return JSRuntimeInfo(name=None, path=None, source="missing")


def ensure_js_runtime_on_path(info: JSRuntimeInfo) -> None:
    """Prepend the resolved JS runtime directory to position 0 of process PATH so bundled Deno wins."""
    if not info.available or info.path is None:
        return
    rt_dir = str(info.path.parent)
    with _PATH_LOCK:
        current = os.environ.get("PATH", "")
        parts = [p for p in current.split(os.pathsep) if p]
        norm = os.path.normcase(rt_dir)
        if not parts or os.path.normcase(parts[0]) != norm:
            filtered = [p for p in parts if os.path.normcase(p) != norm]
            os.environ["PATH"] = os.pathsep.join([rt_dir, *filtered])


def resolve_and_expose_js_runtime() -> JSRuntimeInfo:
    info = resolve_js_runtime()
    ensure_js_runtime_on_path(info)
    return info


def download_windows_deno_binary(
    cache_dir: Path,
    *,
    timeout: float = 90.0,
    expected_sha256: str | None = DENO_WIN64_EXE_SHA256,
) -> Path:
    """Download pinned Windows x64 deno.exe with HTTPS-only + SHA-256 verification."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached_exe = cache_dir / "deno.exe"
    if cached_exe.is_file() and cached_exe.stat().st_size > 1_000_000:
        if not expected_sha256 or _sha256_file(cached_exe) == expected_sha256.lower():
            return cached_exe
        cached_exe.unlink(missing_ok=True)

    from . import __version__

    zip_path = cache_dir / "deno-win64.zip"
    tmp_exe = cache_dir / "deno.exe.part"
    try:
        opener = build_ssl_opener(
            https_only=True,
            allowed_hosts=("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"),
        )
    except TypeError:
        opener = build_ssl_opener()
    req = urllib.request.Request(
        DENO_WIN64_ZIP_URL,
        headers={"User-Agent": f"OmniDL-Builder/{__version__}"},
    )
    try:
        written = 0
        with opener.open(req, timeout=timeout) as resp, zip_path.open("wb") as fh:
            while True:
                chunk = resp.read(128 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_DENO_ZIP_BYTES:
                    raise ValueError(
                        f"Deno archive exceeds maximum allowed size ({MAX_DENO_ZIP_BYTES} bytes)."
                    )
                fh.write(chunk)

        with zipfile.ZipFile(zip_path, "r") as zf:
            target_member = next(
                (m for m in zf.infolist() if Path(m.filename).name.lower() == "deno.exe"),
                None,
            )
            if target_member is None:
                raise RuntimeError("Downloaded Deno archive did not contain deno.exe.")
            if target_member.file_size > MAX_DENO_EXE_BYTES:
                raise ValueError("Extracted deno.exe exceeds maximum allowed size.")
            hasher = hashlib.sha256()
            extracted_bytes = 0
            with zf.open(target_member, "r") as src, tmp_exe.open("wb") as dst:
                while True:
                    chunk = src.read(128 * 1024)
                    if not chunk:
                        break
                    extracted_bytes += len(chunk)
                    if extracted_bytes > MAX_DENO_EXE_BYTES:
                        raise ValueError("Extracted deno.exe exceeds maximum allowed size.")
                    hasher.update(chunk)
                    dst.write(chunk)
            if expected_sha256:
                actual = hasher.hexdigest().lower()
                if actual != expected_sha256.lower():
                    raise ValueError(
                        f"SHA-256 mismatch for deno.exe (expected {expected_sha256[:12]}..., got {actual[:12]}...)."
                    )
            tmp_exe.replace(cached_exe)
        return cached_exe
    finally:
        zip_path.unlink(missing_ok=True)
        tmp_exe.unlink(missing_ok=True)
