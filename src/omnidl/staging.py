"""Per-download isolated staging directories for cancel-safe, non-clobbering file commits.

Every download runs inside `<output_dir>/.omnidl_tmp_<pid>_<nonce>/` using unique IDs so
cancelled runs or post-processing can NEVER mutate or delete pre-existing user files, and
identical titles (e.g. multiple "Pinterest Image" pins or same-title videos) cleanly commit
with human-readable names (`Title.ext`, `Title (02).ext`) via instant same-filesystem rename.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import re
import shutil
import sys
import time
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Any

STAGING_DIR_PREFIX = ".omnidl_tmp_"
_STAGING_ID_RE = re.compile(r"\s*__oid_[^/\\]+__")
_STAGING_PID_RE = re.compile(r"^\.omnidl_tmp_(\d+)_")


_WIN32_K32: Any | None = None


def _get_win32_kernel32() -> Any:
    if sys.platform != "win32":
        return None
    global _WIN32_K32
    if _WIN32_K32 is None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        _WIN32_K32 = k32
    return _WIN32_K32


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        try:
            k32 = _get_win32_kernel32()
            process_query_limited = 0x1000
            handle = k32.OpenProcess(process_query_limited, False, pid)
            if not handle:
                return False
            try:
                exit_code = wintypes.DWORD(0)
                if k32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return int(exit_code.value) == 259  # STILL_ACTIVE
                return False
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def create_staging_dir(output_dir: Path) -> Path:
    """Create a fresh isolated staging directory inside output_dir (same filesystem for O(1) commit)."""
    base = Path(output_dir).expanduser()
    base.mkdir(parents=True, exist_ok=True)
    staging = base / f"{STAGING_DIR_PREFIX}{os.getpid()}_{uuid.uuid4().hex[:8]}"
    staging.mkdir(parents=True, exist_ok=True)
    return staging


def cleanup_staging_dir(staging_dir: Path) -> None:
    """Best-effort removal of a staging directory (brief retry for transient Windows AV locks)."""
    if not staging_dir.exists():
        return
    for attempt in range(3):
        try:
            shutil.rmtree(staging_dir)
            return
        except OSError:
            if attempt == 2:
                shutil.rmtree(staging_dir, ignore_errors=True)
                return
            time.sleep(0.08 * (attempt + 1))


def cleanup_orphaned_staging_dirs(
    root_dir: Path,
    *,
    max_age_seconds: float = 3600.0,
    dead_pid_min_age_seconds: float = 5.0,
) -> int:
    """Remove stale `.omnidl_tmp_*` directories from root_dir and 1-level platform subfolders.

    Skips staging directories whose owning PID is still alive so long-running downloads are never touched.
    Directories whose owning PID is confirmed dead are cleaned after `dead_pid_min_age_seconds` (5s)
    instead of waiting a full hour.
    """
    root = Path(root_dir).expanduser()
    if not root.is_dir():
        return 0
    now = time.time()
    removed = 0
    scan_dirs: list[Path] = [root]
    try:
        for child in root.iterdir():
            if child.is_dir() and not child.name.startswith(STAGING_DIR_PREFIX):
                scan_dirs.append(child)
    except OSError:
        pass

    for parent in scan_dirs:
        try:
            entries = list(parent.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir() or not entry.name.startswith(STAGING_DIR_PREFIX):
                continue
            m = _STAGING_PID_RE.match(entry.name)
            threshold = max_age_seconds
            if m:
                if _is_pid_alive(int(m.group(1))):
                    continue
                threshold = min(max_age_seconds, dead_pid_min_age_seconds)
            try:
                age = now - entry.stat().st_mtime
                if age >= threshold:
                    shutil.rmtree(entry, ignore_errors=True)
                    if not entry.exists():
                        removed += 1
            except OSError:
                continue
    return removed


def strip_staging_id_tag(filename: str) -> str:
    """Remove OmniDL's internal `__oid_<id>__` disambiguator from a staged filename."""
    cleaned = _STAGING_ID_RE.sub("", filename)
    # Collapse any accidental double spaces before extension
    stem, ext = os.path.splitext(cleaned)
    stem = re.sub(r"\s{2,}", " ", stem).strip(" .")
    return f"{stem or 'media'}{ext}"


_MAX_SAFE_PATH_LEN = 240


def _clamp_path_length(dest: Path, *, max_path_len: int = _MAX_SAFE_PATH_LEN) -> Path:
    """Shorten filename stem when full path approaches Windows MAX_PATH (260 chars)."""
    full_str = str(dest)
    if len(full_str) <= max_path_len:
        return dest
    parent_len = len(str(dest.parent)) + 1
    ext = dest.suffix
    # Reserve room for extension and potential ' (999)' suffix
    avail_stem = max(12, max_path_len - parent_len - len(ext) - 7)
    trimmed_stem = dest.stem[:avail_stem].rstrip(" .") or "media"
    return dest.parent / f"{trimmed_stem}{ext}"


def unique_destination_path(dest: Path, *, overwrite: bool = False) -> Path:
    """Return dest if overwrite=True or unused; otherwise append ` (02)`, ` (03)`, ..."""
    dest = _clamp_path_length(dest)
    if overwrite or not dest.exists():
        return dest
    stem = dest.stem
    ext = dest.suffix
    parent = dest.parent
    for counter in range(2, 10000):
        cand = parent / f"{stem} ({counter:02d}){ext}"
        if not cand.exists():
            return cand
    return parent / f"{stem} ({uuid.uuid4().hex[:6]}){ext}"


def _replace_with_retry(src: Path, dst: Path) -> None:
    for attempt in range(4):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 3:
                raise
            time.sleep(0.04 * (attempt + 1))
        except OSError:
            # Cross-filesystem fallback
            shutil.move(str(src), str(dst))
            return


def commit_staged_file(
    staged_file: Path,
    dest_dir: Path,
    *,
    staging_root: Path | None = None,
    final_name: str | None = None,
    overwrite: bool = False,
) -> Path:
    """Atomically move a completed file out of staging_root into dest_dir with a clean filename.

    If staging_root is provided and staged_file is NOT inside staging_root (e.g. a mocked external
    file or already-committed path), returns staged_file untouched.
    """
    if not staged_file.is_file():
        return staged_file

    if staging_root is not None:
        try:
            resolved_file = staged_file.resolve()
            resolved_root = staging_root.resolve()
            if not resolved_file.is_relative_to(resolved_root):
                return staged_file
            rel = resolved_file.relative_to(resolved_root)
            rel_parent = rel.parent
        except OSError:
            return staged_file
    else:
        rel_parent = Path(".")

    target_dir = (dest_dir / rel_parent) if str(rel_parent) not in ("", ".") else dest_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    clean_name = strip_staging_id_tag(final_name or staged_file.name)
    target = unique_destination_path(target_dir / clean_name, overwrite=overwrite)
    _replace_with_retry(staged_file, target)

    # Prune empty staging subdirectory if applicable
    with contextlib.suppress(OSError):
        if staging_root is not None and staged_file.parent != staging_root:
            staged_file.parent.rmdir()

    return target
