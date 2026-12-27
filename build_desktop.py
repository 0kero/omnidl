"""Build standalone Windows Desktop bundle (dist/OmniDL/OmniDL.exe) and Desktop shortcut."""

from __future__ import annotations

import argparse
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


def _ensure_ffmpeg_binaries() -> tuple[Path, Path | None]:
    sys.path.insert(0, str(SRC))
    from omnidl.ffmpeg_resolver import resolve_ffmpeg

    info = resolve_ffmpeg(auto_fetch=True)
    if not info.available or info.ffmpeg_path is None:
        raise RuntimeError(
            "FFmpeg could not be resolved. Run 'python -m omnidl doctor --bootstrap-ffmpeg' first."
        )
    return info.ffmpeg_path, info.ffprobe_path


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
        "--collect-submodules",
        "gallery_dl",
        "--collect-submodules",
        "omnidl",
        "--hidden-import",
        "requests",
        "--hidden-import",
        "bottle",
        "--hidden-import",
        "proxy_tools",
        "--hidden-import",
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
    """Bundle deno.exe into dist/OmniDL/bin/ for full YouTube EJS support on clean Windows PCs."""
    sys.path.insert(0, str(SRC))
    from omnidl.js_runtime import download_windows_deno_binary, resolve_js_runtime

    bin_dir = DIST_APP / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)

    existing = resolve_js_runtime()
    if existing.available and existing.name == "deno" and existing.path is not None:
        dest = bin_dir / "deno.exe"
        shutil.copy2(existing.path, dest)
        print(f"Bundled deno.exe ({existing.source}) -> {dest}")
        return dest

    try:
        cached = download_windows_deno_binary(ROOT / "build" / "deno_cache")
        dest = bin_dir / "deno.exe"
        shutil.copy2(cached, dest)
        print(f"Bundled deno.exe (downloaded official release) -> {dest}")
        return dest
    except Exception as exc:
        print(f"Warning: Could not bundle deno.exe ({exc}). YouTube EJS will rely on system Deno/Node.")
        return None


def _ps_quote(value: Path | str) -> str:
    """Escape single quotes for safe PowerShell single-quoted string literals."""
    return str(value).replace("'", "''")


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
        f"$sc = $ws.CreateShortcut('{_ps_quote(shortcut_path)}'); "
        f"$sc.TargetPath = '{_ps_quote(target_exe)}'; "
        f"$sc.WorkingDirectory = '{_ps_quote(target_exe.parent)}'; "
        f"$sc.IconLocation = '{_ps_quote(icon_path)},0'; "
        f"$sc.Description = '{_ps_quote(description)}'; "
        "$sc.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        check=True,
    )
    print(f"Created shortcut -> {shortcut_path}")


def create_shortcuts(exe_path: Path, *, include_start_menu: bool = True) -> list[Path]:
    icon_in_bundle = DIST_APP / "_internal" / "assets" / "omnidl.ico"
    icon_for_shortcut = icon_in_bundle if icon_in_bundle.is_file() else exe_path
    created: list[Path] = []

    # Resolve real Windows Desktop path (handles OneDrive redirected Desktops cleanly!)
    desktop_dir = Path(
        subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "[Environment]::GetFolderPath('Desktop')",
            ],
            text=True,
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
                    "[Environment]::GetFolderPath('Programs')",
                ],
                text=True,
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
