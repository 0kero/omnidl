"""Build standalone Windows Desktop bundle (dist/OmniDL/OmniDL.exe) and Desktop shortcut."""

from __future__ import annotations

import argparse
import base64
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
ASSETS = ROOT / "assets"
DIST_APP = ROOT / "dist" / "OmniDL"


def _ensure_icons() -> Path:
    sys.path.insert(0, str(ROOT / "scripts"))
    from generate_icon import generate_icons

    ico_path, _png_path = generate_icons(ASSETS)
    return ico_path


_MIN_REAL_FFMPEG_BYTES = 1_000_000  # Real static ffmpeg/ffprobe binaries are >10 MB; shims are ~5-50 KB
_SHIM_PATH_MARKERS = ("chocolatey\\bin", "scoop\\shims", "windowsapps")


def _is_shim_binary(path: Path | None) -> bool:
    """Detect Chocolatey/Scoop/WindowsApps shim stubs that break when copied standalone."""
    if path is None or not path.is_file():
        return True
    norm = str(path).lower().replace("/", "\\")
    if any(marker in norm for marker in _SHIM_PATH_MARKERS):
        return True
    try:
        return path.stat().st_size < _MIN_REAL_FFMPEG_BYTES
    except OSError:
        return True


def _ensure_ffmpeg_binaries() -> tuple[Path, Path | None]:
    sys.path.insert(0, str(SRC))
    from omnidl.ffmpeg_resolver import resolve_ffmpeg

    info = resolve_ffmpeg(auto_fetch=True)
    if (
        info.available
        and info.ffmpeg_path is not None
        and info.ffprobe_path is not None
        and not _is_shim_binary(info.ffmpeg_path)
        and not _is_shim_binary(info.ffprobe_path)
    ):
        return info.ffmpeg_path, info.ffprobe_path

    # System PATH contained a package-manager shim (e.g. Chocolatey/Scoop); fetch real static binaries
    from static_ffmpeg import run as static_run  # type: ignore[import-untyped]

    ffmpeg_str, ffprobe_str = static_run.get_or_fetch_platform_executables_else_raise()
    ff_path = Path(ffmpeg_str)
    fp_path = Path(ffprobe_str) if ffprobe_str else None
    if _is_shim_binary(ff_path):
        raise RuntimeError(f"Resolved FFmpeg binary appears to be an invalid shim: {ff_path}")
    return ff_path, fp_path


def _run_pyinstaller(ico_path: Path) -> Path:
    entry = SRC / "omnidl" / "desktop_entry.py"
    webui_static = SRC / "omnidl" / "webui" / "static"
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onedir",
        "--name",
        "OmniDL",
        "--icon",
        str(ico_path),
        "--paths",
        str(SRC),
        "--add-data",
        f"{ASSETS}{os.pathsep}assets",
        "--add-data",
        f"{webui_static}{os.pathsep}omnidl/webui/static",
        "--collect-all",
        "webview",
        "--collect-all",
        "pythonnet",
        "--collect-all",
        "clr_loader",
        "--collect-data",
        "certifi",
        "--collect-data",
        "yt_dlp_ejs",
        "--collect-all",
        "curl_cffi",
        "--collect-submodules",
        "yt_dlp",
        "--copy-metadata",
        "yt-dlp",
        "--collect-submodules",
        "gallery_dl",
        "--copy-metadata",
        "gallery-dl",
        "--collect-submodules",
        "omnidl",
        "--hidden-import",
        "requests",
        "--hidden-import",
        "bottle",
        "--hidden-import",
        "proxy_tools",
        "--collect-submodules",
        "mutagen",
        "--hidden-import",
        "bs4",
        "--hidden-import",
        "platformdirs",
        "--hidden-import",
        "packaging",
        "--hidden-import",
        "packaging.version",
        "--hidden-import",
        "sqlite3",
        "--exclude-module",
        "tkinter",
        "--exclude-module",
        "customtkinter",
        "--exclude-module",
        "webview.platforms.cocoa",
        "--exclude-module",
        "webview.platforms.gtk",
        "--exclude-module",
        "webview.platforms.qt",
        "--exclude-module",
        "webview.platforms.android",
        "--exclude-module",
        "rich",
        "--exclude-module",
        "pygments",
        "--exclude-module",
        "unittest",
        "--exclude-module",
        "pydoc",
        "--exclude-module",
        "doctest",
        "--exclude-module",
        "matplotlib",
        "--exclude-module",
        "numpy",
        "--exclude-module",
        "pandas",
        "--exclude-module",
        "cv2",
        "--exclude-module",
        "scipy",
        "--exclude-module",
        "IPython",
        "--exclude-module",
        "jupyter",
        "--exclude-module",
        "pytest",
        str(entry),
    ]
    print("Running PyInstaller build...")
    subprocess.run(cmd, cwd=ROOT, check=True)
    exe_path = DIST_APP / "OmniDL.exe"
    if not exe_path.is_file():
        raise FileNotFoundError(f"Expected executable not found: {exe_path}")
    return exe_path


def _bundle_ffmpeg(ffmpeg_path: Path, ffprobe_path: Path | None) -> None:
    bin_dir = DIST_APP / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ffmpeg_path, bin_dir / "ffmpeg.exe")
    print(f"Bundled ffmpeg.exe -> {bin_dir / 'ffmpeg.exe'}")
    if ffprobe_path and ffprobe_path.is_file():
        shutil.copy2(ffprobe_path, bin_dir / "ffprobe.exe")
        print(f"Bundled ffprobe.exe -> {bin_dir / 'ffprobe.exe'}")


def _bundle_deno() -> Path | None:
    """Bundle pinned, SHA-256 verified deno.exe into dist/OmniDL/bin/ for YouTube EJS support."""
    sys.path.insert(0, str(SRC))
    from omnidl.js_runtime import download_windows_deno_binary, resolve_js_runtime

    bin_dir = DIST_APP / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    dest = bin_dir / "deno.exe"

    # Prefer pinned, SHA-256 verified official Deno binary first (never copy unverified PATH shims)
    try:
        cached = download_windows_deno_binary(ROOT / "build" / "deno_cache")
        if not _is_shim_binary(cached):
            shutil.copy2(cached, dest)
            print(f"Bundled pinned deno.exe (SHA-256 verified) -> {dest}")
            return dest
    except Exception as exc:
        print(f"Note: Pinned Deno download/cache unavailable ({exc}); checking local non-shim Deno...")

    existing = resolve_js_runtime()
    if (
        existing.available
        and existing.name == "deno"
        and existing.path is not None
        and not _is_shim_binary(existing.path)
    ):
        shutil.copy2(existing.path, dest)
        print(f"Bundled deno.exe ({existing.source}) -> {dest}")
        return dest

    raise RuntimeError("Could not bundle a verified non-shim deno.exe binary.")


def _bundle_licenses() -> None:
    """Copy LICENSE, THIRD_PARTY_LICENSES.txt, and licenses/ into dist/OmniDL for full GPL compliance."""
    for fname in ("LICENSE", "THIRD_PARTY_LICENSES.txt"):
        src = ROOT / fname
        if src.is_file():
            shutil.copy2(src, DIST_APP / fname)
    licenses_src = ROOT / "licenses"
    if licenses_src.is_dir():
        licenses_dst = DIST_APP / "licenses"
        licenses_dst.mkdir(parents=True, exist_ok=True)
        for lic_file in licenses_src.iterdir():
            if lic_file.is_file():
                shutil.copy2(lic_file, licenses_dst / lic_file.name)


def _ps_quote(value: Path | str) -> str:
    """Escape single quotes (ASCII & Unicode smart quotes) for safe PowerShell literals."""
    s = str(value)
    for ch in ("'", "\u2018", "\u2019", "\u201a", "\u201b"):
        s = s.replace(ch, ch + ch)
    return s


def _encode_ps_command(script: str) -> str:
    return base64.b64encode(script.encode("utf-16le")).decode("ascii")


def _create_windows_shortcut(
    *,
    shortcut_path: Path,
    target_exe: Path,
    icon_path: Path,
    description: str,
) -> None:
    shortcut_path.parent.mkdir(parents=True, exist_ok=True)
    ps_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$sc = $ws.CreateShortcut($env:OMNIDL_SC_PATH); "
        "$sc.TargetPath = $env:OMNIDL_SC_TARGET; "
        "$sc.WorkingDirectory = $env:OMNIDL_SC_WORKDIR; "
        "$sc.IconLocation = ($env:OMNIDL_SC_ICON + ',0'); "
        "$sc.Description = $env:OMNIDL_SC_DESC; "
        "$sc.Save()"
    )
    env = {
        **os.environ,
        "OMNIDL_SC_PATH": str(shortcut_path),
        "OMNIDL_SC_TARGET": str(target_exe),
        "OMNIDL_SC_WORKDIR": str(target_exe.parent),
        "OMNIDL_SC_ICON": str(icon_path),
        "OMNIDL_SC_DESC": str(description),
    }
    subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            _encode_ps_command(ps_script),
        ],
        env=env,
        check=True,
    )
    print(f"Created shortcut -> {shortcut_path}")


def create_shortcuts(exe_path: Path, *, include_start_menu: bool = True) -> list[Path]:
    icon_in_bundle = DIST_APP / "_internal" / "assets" / "omnidl.ico"
    icon_for_shortcut = icon_in_bundle if icon_in_bundle.is_file() else exe_path
    created: list[Path] = []

    # Resolve real Windows Desktop path (UTF-8 safe for Arabic/Unicode usernames & OneDrive Desktops)
    desktop_dir = Path(
        subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; [Environment]::GetFolderPath('Desktop')",
            ],
            text=True,
            encoding="utf-8",
        ).strip()
    )
    desktop_lnk = desktop_dir / "OmniDL.lnk"
    _create_windows_shortcut(
        shortcut_path=desktop_lnk,
        target_exe=exe_path,
        icon_path=icon_for_shortcut,
        description="OmniDL — Universal Video, Audio & Image Downloader",
    )
    created.append(desktop_lnk)

    if include_start_menu:
        start_dir = Path(
            subprocess.check_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; [Environment]::GetFolderPath('Programs')",
                ],
                text=True,
                encoding="utf-8",
            ).strip()
        )
        start_lnk = start_dir / "OmniDL.lnk"
        _create_windows_shortcut(
            shortcut_path=start_lnk,
            target_exe=exe_path,
            icon_path=icon_for_shortcut,
            description="OmniDL — Universal Video, Audio & Image Downloader",
        )
        created.append(start_lnk)

    return created


def main() -> int:
    parser = argparse.ArgumentParser(description="Build OmniDL Windows Desktop Application.")
    parser.add_argument(
        "--skip-shortcuts",
        action="store_true",
        help="Build dist/OmniDL/OmniDL.exe without creating Desktop/Start Menu shortcuts.",
    )
    parser.add_argument(
        "--shortcuts-only",
        action="store_true",
        help="Only (re)create Desktop & Start Menu shortcuts for an existing build.",
    )
    parser.add_argument(
        "--install",
        action="store_true",
        help="Install OmniDL into %%LOCALAPPDATA%%\\Programs\\OmniDL and register as a native Windows App.",
    )
    parser.add_argument(
        "--install-only",
        action="store_true",
        help="Install an already-built dist/OmniDL bundle as a native Windows App without rebuilding.",
    )
    parser.add_argument(
        "--skip-deno",
        action="store_true",
        help="Skip bundling deno.exe into dist/OmniDL/bin/.",
    )
    args = parser.parse_args()

    if args.install_only:
        sys.path.insert(0, str(SRC))
        from omnidl.windows_installer import install_windows_app

        installed = install_windows_app(DIST_APP)
        print(f"\nInstalled OmniDL Windows App -> {installed}")
        return 0

    if args.shortcuts_only:
        exe_path = DIST_APP / "OmniDL.exe"
        if not exe_path.is_file():
            raise FileNotFoundError(f"No built executable at {exe_path}. Run without --shortcuts-only first.")
        create_shortcuts(exe_path)
        return 0

    ico_path = _ensure_icons()
    ffmpeg_path, ffprobe_path = _ensure_ffmpeg_binaries()
    exe_path = _run_pyinstaller(ico_path)
    _bundle_ffmpeg(ffmpeg_path, ffprobe_path)
    if not args.skip_deno:
        _bundle_deno()
    _bundle_licenses()

    if args.install:
        sys.path.insert(0, str(SRC))
        from omnidl.windows_installer import install_windows_app

        installed = install_windows_app(DIST_APP)
        print(f"\nInstalled OmniDL Windows App -> {installed}")
        return 0

    if not args.skip_shortcuts:
        create_shortcuts(exe_path)

    print(f"\nBuild complete! Launch anytime via: {exe_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
