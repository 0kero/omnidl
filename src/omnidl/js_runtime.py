"""JavaScript runtime (Deno / Node / Bun / QuickJS) discovery for full YouTube yt-dlp-ejs support."""

from __future__ import annotations

import os
import shutil
import ssl
import sys
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

import certifi

DENO_WIN64_ZIP_URL = (
    "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip"
)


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


def download_windows_deno_binary(cache_dir: Path, *, timeout: float = 90.0) -> Path:
    """Download official Windows x64 deno.exe into cache_dir for PyInstaller bundling."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached_exe = cache_dir / "deno.exe"
    if cached_exe.is_file() and cached_exe.stat().st_size > 1_000_000:
        return cached_exe

    from . import __version__

    zip_path = cache_dir / "deno-win64.zip"
    ssl_ctx = ssl.create_default_context(cafile=certifi.where())
    req = urllib.request.Request(
        DENO_WIN64_ZIP_URL,
        headers={"User-Agent": f"OmniDL-Builder/{__version__}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx) as resp, zip_path.open("wb") as fh:
            while True:
                chunk = resp.read(128 * 1024)
                if not chunk:
                    break
                fh.write(chunk)

        with zipfile.ZipFile(zip_path, "r") as zf:
            target_member = next(
                (m for m in zf.infolist() if Path(m.filename).name.lower() == "deno.exe"),
                None,
            )
            if target_member is None:
                raise RuntimeError("Downloaded Deno archive did not contain deno.exe.")
            tmp_exe = cache_dir / "deno.exe.part"
            with zf.open(target_member, "r") as src, tmp_exe.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            tmp_exe.replace(cached_exe)
        return cached_exe
    finally:
        zip_path.unlink(missing_ok=True)
