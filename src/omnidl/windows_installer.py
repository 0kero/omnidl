"""Per-user native Windows App installer & registry registration for OmniDL."""

from __future__ import annotations

import base64
import contextlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__


def get_default_install_dir() -> Path:
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app) / "Programs" / "OmniDL"


def _dir_size_kb(root: Path) -> int:
    total = 0
    for item in root.rglob("*"):
        if item.is_file():
            with contextlib.suppress(OSError):
                total += item.stat().st_size
    return max(1, total // 1024)


def _ps_quote(value: Path | str) -> str:
    """Escape ASCII and Unicode smart single quotes for safe PowerShell literals."""
    s = str(value)
    for ch in ("'", "\u2018", "\u2019", "\u201a", "\u201b"):
        s = s.replace(ch, ch + ch)
    return s


def _encode_ps_command(script: str) -> str:
    return base64.b64encode(script.encode("utf-16le")).decode("ascii")


def _create_shortcut(shortcut_path: Path, target_exe: Path, icon_path: Path, desc: str) -> None:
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
        "OMNIDL_SC_DESC": str(desc),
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


def _get_windows_special_folder(name: str) -> Path:
    ps = (
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
        f"[Environment]::GetFolderPath('{_ps_quote(name)}')"
    )
    out = subprocess.check_output(
        ["powershell", "-NoProfile", "-EncodedCommand", _encode_ps_command(ps)],
        text=True,
        encoding="utf-8",
    ).strip()
    return Path(out)


def _escape_batch_var_value(value: str) -> str:
    """Escape percent signs so batch `set "VAR=..."` never expands `%VAR%` inside paths."""
    return value.replace("%", "%%")


def _write_uninstaller_script(install_dir: Path, start_lnk: Path, desktop_lnk: Path) -> Path:
    script_path = install_dir / "uninstall_omnidl.cmd"
    safe_install = _escape_batch_var_value(str(install_dir))
    safe_start = _escape_batch_var_value(str(start_lnk))
    safe_desktop = _escape_batch_var_value(str(desktop_lnk))
    content = (
        "@echo off\r\n"
        "setlocal EnableExtensions\r\n"
        "chcp 65001 >nul\r\n"
        f'set "OMNIDL_DIR={safe_install}"\r\n'
        f'set "OMNIDL_START={safe_start}"\r\n'
        f'set "OMNIDL_DESKTOP={safe_desktop}"\r\n'
        "echo Uninstalling OmniDL...\r\n"
        'if exist "%OMNIDL_START%" del /f /q "%OMNIDL_START%"\r\n'
        'if exist "%OMNIDL_DESKTOP%" del /f /q "%OMNIDL_DESKTOP%"\r\n'
        'reg delete "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\OmniDL" /f >nul 2>&1\r\n'
        'reg delete "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\OmniDL.exe" /f >nul 2>&1\r\n'
        "echo Removed shortcuts and Windows app registration.\r\n"
        'cd /d "%TEMP%"\r\n'
        'start "" /min cmd /v:on /c timeout /t 2 /nobreak ^>nul ^& rmdir /s /q "!OMNIDL_DIR!"\r\n'
        "exit /b 0\r\n"
    )
    with script_path.open("w", encoding="utf-8", newline="") as fh:
        fh.write(content)
    return script_path


def _register_windows_app(
    *,
    install_dir: Path,
    exe_path: Path,
    icon_path: Path,
    uninstaller_path: Path,
    version: str,
) -> None:
    if sys.platform != "win32":
        return
    import winreg

    # 1. App Paths (enables Win+R -> "OmniDL" and Windows Search resolution)
    app_paths_key = r"Software\Microsoft\Windows\CurrentVersion\App Paths\OmniDL.exe"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, app_paths_key) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(exe_path))
        winreg.SetValueEx(key, "Path", 0, winreg.REG_SZ, str(install_dir))

    # 2. Installed Apps entry (Settings -> Apps -> Installed Apps)
    uninstall_key = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\OmniDL"
    size_kb = _dir_size_kb(install_dir)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, uninstall_key) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "OmniDL")
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, version)
        winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, "0kero")
        winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(install_dir))
        winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, f"{icon_path},0")
        winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, f'"{uninstaller_path}"')
        winreg.SetValueEx(
            key, "URLInfoAbout", 0, winreg.REG_SZ, "https://github.com/0kero/omnidl"
        )
        winreg.SetValueEx(key, "EstimatedSize", 0, winreg.REG_DWORD, size_kb)
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)


def _assert_not_locked(exe_path: Path) -> None:
    """Fail fast before deleting anything if an existing OmniDL.exe is currently running."""
    if not exe_path.is_file():
        return
    try:
        with exe_path.open("r+b"):
            pass
    except PermissionError as exc:
        raise RuntimeError(
            f"Cannot update OmniDL because '{exe_path}' is currently running. "
            "Please close OmniDL and run the installer again."
        ) from exc


def install_windows_app(
    dist_app_dir: Path,
    *,
    install_dir: Path | None = None,
    version: str = __version__,
    create_desktop_shortcut: bool = True,
) -> Path:
    """Install built OmniDL bundle into %LOCALAPPDATA%\\Programs\\OmniDL and register in Windows."""
    if sys.platform != "win32":
        raise RuntimeError("Windows app installation is only supported on Windows.")

    src_exe = dist_app_dir / "OmniDL.exe"
    if not src_exe.is_file():
        raise FileNotFoundError(f"Built OmniDL.exe not found at {src_exe}")

    target_dir = (install_dir or get_default_install_dir()).resolve()
    _assert_not_locked(target_dir / "OmniDL.exe")
    target_dir.parent.mkdir(parents=True, exist_ok=True)

    staging_dir = target_dir.with_name(f"{target_dir.name}.staging")
    backup_dir = target_dir.with_name(f"{target_dir.name}.backup")
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)
    if backup_dir.exists():
        shutil.rmtree(backup_dir, ignore_errors=True)

    # Stage full bundle first, then atomically swap so a locked DLL/subprocess can never half-delete OmniDL
    shutil.copytree(dist_app_dir, staging_dir)
    moved_old = False
    try:
        if target_dir.exists():
            try:
                target_dir.rename(backup_dir)
                moved_old = True
            except PermissionError as exc:
                raise RuntimeError(
                    f"Cannot update OmniDL because a file inside '{target_dir}' is currently in use. "
                    "Please close OmniDL (and any active FFmpeg/Deno process) and try again."
                ) from exc
        staging_dir.rename(target_dir)
    except Exception:
        if moved_old and backup_dir.exists() and not target_dir.exists():
            with contextlib.suppress(OSError):
                backup_dir.rename(target_dir)
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise
    else:
        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)

    installed_exe = target_dir / "OmniDL.exe"
    icon_for_app = installed_exe

    start_dir = _get_windows_special_folder("Programs")
    desktop_dir = _get_windows_special_folder("Desktop")
    start_lnk = start_dir / "OmniDL.lnk"
    desktop_lnk = desktop_dir / "OmniDL.lnk"

    desc = "OmniDL — Universal Video, Audio & Image Downloader"
    _create_shortcut(start_lnk, installed_exe, icon_for_app, desc)
    if create_desktop_shortcut:
        _create_shortcut(desktop_lnk, installed_exe, icon_for_app, desc)

    uninstaller = _write_uninstaller_script(target_dir, start_lnk, desktop_lnk)
    _register_windows_app(
        install_dir=target_dir,
        exe_path=installed_exe,
        icon_path=icon_for_app,
        uninstaller_path=uninstaller,
        version=version,
    )
    return installed_exe
