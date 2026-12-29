"""Self-updating yt-dlp engine overlay (works in both source Python and frozen OmniDL.exe)."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version
from platformdirs import user_data_dir

from . import __version__
from .web_image_fallback import build_ssl_opener

WEEK_SECONDS = 7 * 24 * 60 * 60
MAX_WHEEL_BYTES = 50 * 1024 * 1024  # 50 MiB safety cap per PyPI wheel
MAX_EXTRACTED_WHEEL_BYTES = 250 * 1024 * 1024  # 250 MiB uncompressed zip-bomb cap
MAX_EXTRACTED_WHEEL_FILES = 5_000  # File-count cap against zip-bombs
_UPDATE_LOCK = threading.Lock()
PYPI_URL_TEMPLATE = "https://pypi.org/pypi/{package}/json"
PYPI_VERSION_URL_TEMPLATE = "https://pypi.org/pypi/{package}/{version}/json"
GITHUB_REPO = "0kero/omnidl"
GITHUB_LATEST_RELEASE_URL = "https://api.github.com/repos/{repo}/releases/latest"
UPDATER_USER_AGENT = f"OmniDL-Updater/{__version__}"
OVERLAY_PACKAGES = ("yt-dlp", "yt-dlp-ejs", "gallery-dl")
_PYPI_HOSTS = ("pypi.org",)
_WHEEL_HOSTS = ("files.pythonhosted.org",)
_GITHUB_API_HOSTS = ("api.github.com",)
_ALLOWED_WHEEL_TOP_LEVEL = frozenset({"yt_dlp", "yt_dlp_ejs", "gallery_dl"})


def get_data_dir() -> Path:
    override = os.environ.get("OMNIDL_DATA_DIR")
    return Path(override) if override else Path(user_data_dir("omnidl", appauthor=False))


def get_overlay_dir() -> Path:
    return get_data_dir() / "engine_updates"


def get_manifest_path() -> Path:
    return get_overlay_dir() / "manifest.json"


def _load_manifest() -> dict[str, Any]:
    path = get_manifest_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_manifest(data: dict[str, Any]) -> None:
    path = get_manifest_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _get_bundled_dist_version(dist_name: str, overlay_str: str) -> str | None:
    """Read the bundled package version ignoring the overlay directory on sys.path."""
    search_paths = [p for p in sys.path if p != overlay_str]
    try:
        for dist in importlib.metadata.distributions(path=search_paths):
            raw_name = getattr(dist, "name", None) or dist.metadata["Name"] or ""
            name = str(raw_name).lower().replace("_", "-")
            if name == dist_name.lower().replace("_", "-"):
                return str(dist.version)
    except Exception:
        pass
    return None


def _remove_overlay_package(overlay: Path, top_dirs: tuple[str, ...], dist_prefixes: tuple[str, ...]) -> None:
    for dname in top_dirs:
        target = overlay / dname
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
    with contextlib.suppress(OSError):
        for entry in overlay.iterdir():
            low = entry.name.lower()
            if entry.is_dir() and low.endswith(".dist-info") and any(
                low.startswith(p) for p in dist_prefixes
            ):
                shutil.rmtree(entry, ignore_errors=True)


def _prune_stale_overlay_packages(overlay: Path) -> None:
    """Remove only individual overlay engines that are strictly older than the bundled version.

    Unlike disabling the entire overlay directory, pruning per-engine ensures a newer bundled
    yt-dlp never downgrades a freshly updated gallery-dl overlay (and vice versa).
    """
    manifest = _load_manifest()
    changed = False

    overlay_ytdlp = manifest.get("yt_dlp_version")
    if overlay_ytdlp and (overlay / "yt_dlp").is_dir():
        bundled_ytdlp = _get_bundled_dist_version("yt-dlp", str(overlay))
        if bundled_ytdlp and is_newer_version(bundled_ytdlp, str(overlay_ytdlp)):
            _remove_overlay_package(
                overlay,
                ("yt_dlp", "yt_dlp_ejs"),
                ("yt_dlp-", "yt-dlp-", "yt_dlp_ejs-", "yt-dlp-ejs-"),
            )
            manifest.pop("yt_dlp_version", None)
            manifest.pop("yt_dlp_ejs_version", None)
            changed = True

    overlay_gdl = manifest.get("gallery_dl_version")
    if overlay_gdl and (overlay / "gallery_dl").is_dir():
        bundled_gdl = _get_bundled_dist_version("gallery-dl", str(overlay))
        if bundled_gdl and is_newer_version(bundled_gdl, str(overlay_gdl)):
            _remove_overlay_package(
                overlay,
                ("gallery_dl",),
                ("gallery_dl-", "gallery-dl-"),
            )
            manifest.pop("gallery_dl_version", None)
            changed = True

    if changed:
        with contextlib.suppress(OSError):
            _save_manifest(manifest)


def _overlay_is_stale(overlay: Path) -> bool:
    """Prune stale per-engine overlay packages and return True if no live overlay engines remain."""
    _prune_stale_overlay_packages(overlay)
    return not ((overlay / "yt_dlp").is_dir() or (overlay / "gallery_dl").is_dir())


def activate_engine_overlay() -> bool:
    """Prepend the engine_updates overlay directory to sys.path while pruning any stale engines."""
    overlay = get_overlay_dir()
    overlay_str = str(overlay)
    if (overlay / "yt_dlp").is_dir() or (overlay / "gallery_dl").is_dir():
        if _overlay_is_stale(overlay):
            while overlay_str in sys.path:
                sys.path.remove(overlay_str)
            return False
        if overlay_str not in sys.path:
            sys.path.insert(0, overlay_str)
        elif sys.path[0] != overlay_str:
            sys.path.remove(overlay_str)
            sys.path.insert(0, overlay_str)
        return True
    return False


def get_active_ytdlp_version() -> str:
    """Return the version of the currently active yt-dlp (overlay if installed & current, else bundled)."""
    overlay_active = activate_engine_overlay()
    manifest = _load_manifest()
    if overlay_active and (get_overlay_dir() / "yt_dlp").is_dir() and manifest.get("yt_dlp_version"):
        return str(manifest["yt_dlp_version"])
    try:
        import yt_dlp.version as ytdlp_ver  # type: ignore[import-untyped]

        ver = getattr(ytdlp_ver, "__version__", None)
        if ver:
            return str(ver)
    except Exception:
        pass
    try:
        return importlib.metadata.version("yt-dlp")
    except Exception:
        return "unknown"


def get_active_gallery_dl_version() -> str:
    """Return the version of the currently active gallery-dl (overlay if installed & current, else bundled)."""
    overlay_active = activate_engine_overlay()
    manifest = _load_manifest()
    if overlay_active and (get_overlay_dir() / "gallery_dl").is_dir() and manifest.get("gallery_dl_version"):
        return str(manifest["gallery_dl_version"])
    try:
        import gallery_dl.version as gdl_ver  # type: ignore[import-untyped]

        ver = getattr(gdl_ver, "__version__", None)
        if ver:
            return str(ver)
    except Exception:
        pass
    try:
        return importlib.metadata.version("gallery-dl")
    except Exception:
        return "unknown"


def is_using_overlay() -> bool:
    overlay = get_overlay_dir()
    if _overlay_is_stale(overlay):
        return False
    return (overlay / "yt_dlp").is_dir() or (overlay / "gallery_dl").is_dir()


def should_run_weekly_check(last_check_ts: float, *, now: float | None = None) -> bool:
    """Return True if at least 7 days have elapsed since the last engine update check."""
    current = time.time() if now is None else now
    if last_check_ts <= 0:
        return True
    return (current - last_check_ts) >= WEEK_SECONDS


@dataclass
class WheelArtifact:
    package: str
    version: str
    url: str
    sha256: str


@dataclass
class UpdateCheckResult:
    current_version: str
    latest_version: str
    update_available: bool
    artifacts: list[WheelArtifact]
    error: str | None = None
    gallery_dl_current: str = "unknown"
    gallery_dl_latest: str = "unknown"


@dataclass
class UpdateInstallResult:
    success: bool
    previous_version: str
    new_version: str
    updated: bool
    message: str


@dataclass
class AppUpdateCheckResult:
    current_version: str
    latest_version: str
    update_available: bool
    release_url: str = ""
    release_name: str = ""
    download_url: str = ""
    published_at: str = ""
    error: str | None = None


def _parse_version_safe(raw: str) -> Version | None:
    try:
        return Version(raw.strip())
    except InvalidVersion:
        return None


def is_newer_version(latest: str, current: str) -> bool:
    v_latest = _parse_version_safe(latest)
    v_current = _parse_version_safe(current)
    if v_latest is not None and v_current is not None:
        return v_latest > v_current
    return latest.strip() != current.strip()


def _build_updater_opener(allowed_hosts: tuple[str, ...] | None = None) -> Any:
    proxy: str | None = None
    try:
        from .config import load_config

        proxy = load_config().default_proxy
    except Exception:
        proxy = None
    try:
        return build_ssl_opener(proxy=proxy, https_only=True, allowed_hosts=allowed_hosts)
    except TypeError:
        return build_ssl_opener()


def _fetch_json(
    url: str,
    *,
    timeout: float = 12.0,
    allowed_hosts: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    opener = _build_updater_opener(allowed_hosts=allowed_hosts)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UPDATER_USER_AGENT,
            "Accept": "application/json",
        },
    )
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Unexpected PyPI response format")
    return data


def _select_wheel_from_entries(
    package: str,
    version: str,
    entries: list[Any],
) -> WheelArtifact | None:
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("packagetype") != "bdist_wheel":
            continue
        if entry.get("yanked"):
            continue
        filename = str(entry.get("filename") or "")
        if filename.endswith("none-any.whl"):
            sha = str((entry.get("digests") or {}).get("sha256") or "")
            dl_url = str(entry.get("url") or "")
            if dl_url and sha:
                return WheelArtifact(package=package, version=version, url=dl_url, sha256=sha)
    return None


def _select_pure_python_wheel(package: str, payload: dict[str, Any]) -> WheelArtifact | None:
    version = str((payload.get("info") or {}).get("version") or "").strip()
    if not version:
        return None
    urls = payload.get("urls") or []
    return _select_wheel_from_entries(package, version, urls)


def extract_ejs_specifier(ytdlp_payload: dict[str, Any]) -> str | None:
    """Extract the exact/compatible yt-dlp-ejs version specifier from yt-dlp's requires_dist."""
    requires_dist = (ytdlp_payload.get("info") or {}).get("requires_dist") or []
    if not isinstance(requires_dist, list):
        return None
    for raw_req in requires_dist:
        if not isinstance(raw_req, str):
            continue
        try:
            req = Requirement(raw_req)
        except InvalidRequirement:
            continue
        norm_name = req.name.lower().replace("_", "-")
        if norm_name == "yt-dlp-ejs":
            spec = str(req.specifier).strip()
            return spec or None
    return None


def _resolve_ejs_wheel(
    spec_str: str | None,
    *,
    timeout: float = 12.0,
) -> WheelArtifact | None:
    """Fetch the exact yt-dlp-ejs wheel version required by yt-dlp (never blindly mismatched)."""
    if spec_str:
        spec_set = SpecifierSet(spec_str)
        # Fast path: exact pin such as '==0.9.0' (exclude wildcard pins like '==0.3.*')
        exact_pins = [s.version for s in spec_set if s.operator in ("==", "===")]
        if len(exact_pins) == 1 and len(list(spec_set)) == 1 and "*" not in exact_pins[0]:
            pinned_ver = exact_pins[0]
            pinned_payload = _fetch_json(
                PYPI_VERSION_URL_TEMPLATE.format(package="yt-dlp-ejs", version=pinned_ver),
                timeout=timeout,
                allowed_hosts=_PYPI_HOSTS,
            )
            return _select_pure_python_wheel("yt-dlp-ejs", pinned_payload)

        # Range specifier (e.g. '>=0.8.0,<0.10.0' or '==0.3.*'): pick highest matching non-yanked release
        ejs_payload = _fetch_json(
            PYPI_URL_TEMPLATE.format(package="yt-dlp-ejs"),
            timeout=timeout,
            allowed_hosts=_PYPI_HOSTS,
        )
        releases = ejs_payload.get("releases") or {}
        matching: list[tuple[Version, str, list[Any]]] = []
        if isinstance(releases, dict):
            for ver_str, files in releases.items():
                if not isinstance(files, list) or not files:
                    continue
                parsed = _parse_version_safe(ver_str)
                if parsed is not None and parsed in spec_set:
                    matching.append((parsed, ver_str, files))
        matching.sort(key=lambda item: item[0], reverse=True)
        for _ver_obj, ver_str, files in matching:
            art = _select_wheel_from_entries("yt-dlp-ejs", ver_str, files)
            if art is not None:
                return art
        return None

    # No pin declared: fall back to latest pure-Python wheel
    ejs_payload = _fetch_json(
        PYPI_URL_TEMPLATE.format(package="yt-dlp-ejs"),
        timeout=timeout,
        allowed_hosts=_PYPI_HOSTS,
    )
    return _select_pure_python_wheel("yt-dlp-ejs", ejs_payload)


def check_for_updates(*, timeout: float = 12.0) -> UpdateCheckResult:
    """Query PyPI for the latest yt-dlp and its exact compatible yt-dlp-ejs wheel release."""
    current = get_active_ytdlp_version()
    try:
        main_payload = _fetch_json(
            PYPI_URL_TEMPLATE.format(package="yt-dlp"),
            timeout=timeout,
            allowed_hosts=_PYPI_HOSTS,
        )
        main_wheel = _select_pure_python_wheel("yt-dlp", main_payload)
        if main_wheel is None:
            return UpdateCheckResult(
                current_version=current,
                latest_version=current,
                update_available=False,
                artifacts=[],
                error="Could not find a pure-Python yt-dlp wheel on PyPI.",
            )

        artifacts = [main_wheel]
        ejs_spec = extract_ejs_specifier(main_payload)
        try:
            ejs_wheel = _resolve_ejs_wheel(ejs_spec, timeout=timeout)
            if ejs_wheel is not None:
                artifacts.append(ejs_wheel)
        except Exception:
            pass

        gdl_current = get_active_gallery_dl_version()
        gdl_latest = gdl_current
        gdl_available = False
        try:
            gdl_payload = _fetch_json(
                PYPI_URL_TEMPLATE.format(package="gallery-dl"),
                timeout=timeout,
                allowed_hosts=_PYPI_HOSTS,
            )
            gdl_wheel = _select_pure_python_wheel("gallery-dl", gdl_payload)
            if gdl_wheel is not None:
                artifacts.append(gdl_wheel)
                gdl_latest = gdl_wheel.version
                if gdl_current != "unknown" and is_newer_version(gdl_wheel.version, gdl_current):
                    gdl_available = True
        except Exception:
            pass

        available = is_newer_version(main_wheel.version, current) or gdl_available
        return UpdateCheckResult(
            current_version=current,
            latest_version=main_wheel.version,
            update_available=available,
            artifacts=artifacts,
            gallery_dl_current=gdl_current,
            gallery_dl_latest=gdl_latest,
        )
    except Exception as exc:
        return UpdateCheckResult(
            current_version=current,
            latest_version=current,
            update_available=False,
            artifacts=[],
            error=str(exc),
        )


def _download_and_verify_wheel(
    artifact: WheelArtifact,
    dest_file: Path,
    *,
    timeout: float = 45.0,
    max_bytes: int = MAX_WHEEL_BYTES,
) -> None:
    from urllib.parse import urlparse

    parsed = urlparse(artifact.url)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Refusing to download wheel from non-HTTPS URL: {artifact.url}")
    host = (parsed.hostname or "").lower()
    if host not in _WHEEL_HOSTS and not any(host.endswith(f".{h}") for h in _WHEEL_HOSTS):
        raise ValueError(f"Refusing to download wheel from untrusted host '{host}'.")

    opener = _build_updater_opener(allowed_hosts=_WHEEL_HOSTS)
    req = urllib.request.Request(artifact.url, headers={"User-Agent": UPDATER_USER_AGENT})
    tmp_file = dest_file.with_suffix(dest_file.suffix + ".part")
    hasher = hashlib.sha256()
    written = 0
    try:
        with opener.open(req, timeout=timeout) as resp, tmp_file.open("wb") as fh:
            while True:
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if max_bytes > 0 and written > max_bytes:
                    raise ValueError(
                        f"Wheel archive for {artifact.package} exceeds maximum allowed size ({max_bytes} bytes)."
                    )
                fh.write(chunk)
                hasher.update(chunk)
        actual_sha = hasher.hexdigest().lower()
        if actual_sha != artifact.sha256.lower():
            raise ValueError(
                f"SHA-256 checksum mismatch for {artifact.package} "
                f"(expected {artifact.sha256[:12]}..., got {actual_sha[:12]}...)."
            )
        tmp_file.replace(dest_file)
    finally:
        tmp_file.unlink(missing_ok=True)


def _is_allowed_wheel_top_level(top_name: str) -> bool:
    if top_name in _ALLOWED_WHEEL_TOP_LEVEL:
        return True
    if top_name.endswith((".dist-info", ".data")):
        base = top_name.rsplit(".", 1)[0].lower()
        return any(base.startswith(prefix) for prefix in ("yt_dlp", "gallery_dl"))
    return False


def _safe_extract_wheel(
    wheel_path: Path,
    target_dir: Path,
    *,
    max_extracted_bytes: int = MAX_EXTRACTED_WHEEL_BYTES,
) -> None:
    """Safely extract wheel contents blocking zip-slip, zip-bombs, and stdlib/app shadowing."""
    target_dir.mkdir(parents=True, exist_ok=True)
    resolved_root = target_dir.resolve()
    total_extracted = 0
    with zipfile.ZipFile(wheel_path, "r") as zf:
        members = zf.infolist()
        if len(members) > MAX_EXTRACTED_WHEEL_FILES:
            raise ValueError(
                f"Wheel archive exceeds maximum file count ({MAX_EXTRACTED_WHEEL_FILES})."
            )
        for member in members:
            member_path = (target_dir / member.filename).resolve()
            if not member_path.is_relative_to(resolved_root):
                raise ValueError(f"Unsafe path in wheel archive: {member.filename}")
            rel_parts = member_path.relative_to(resolved_root).parts
            if not rel_parts:
                continue
            top = rel_parts[0]
            if not _is_allowed_wheel_top_level(top):
                raise ValueError(
                    f"Blocked disallowed top-level entry '{top}' in wheel archive: {member.filename}"
                )
            if member.is_dir():
                member_path.mkdir(parents=True, exist_ok=True)
                continue
            member_path.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member, "r") as src, member_path.open("wb") as dst:
                while True:
                    chunk = src.read(64 * 1024)
                    if not chunk:
                        break
                    total_extracted += len(chunk)
                    if max_extracted_bytes > 0 and total_extracted > max_extracted_bytes:
                        raise ValueError(
                            f"Wheel archive exceeds maximum extracted size ({max_extracted_bytes} bytes)."
                        )
                    dst.write(chunk)


def _evict_ytdlp_modules() -> None:
    """Unload cached yt_dlp / yt_dlp_ejs / gallery_dl modules so the new overlay loads on next use."""
    for name in list(sys.modules.keys()):
        if (
            name == "yt_dlp"
            or name.startswith("yt_dlp.")
            or name == "yt_dlp_ejs"
            or name.startswith("yt_dlp_ejs.")
            or name == "gallery_dl"
            or name.startswith("gallery_dl.")
        ):
            sys.modules.pop(name, None)


def install_update(
    check_result: UpdateCheckResult | None = None,
    *,
    force: bool = False,
    on_status: Callable[[str], None] | None = None,
) -> UpdateInstallResult:
    """Check (if needed), download, SHA-256 verify, and install the latest yt-dlp overlay."""
    with _UPDATE_LOCK:
        return _install_update_locked(check_result=check_result, force=force, on_status=on_status)


def _install_update_locked(
    check_result: UpdateCheckResult | None = None,
    *,
    force: bool = False,
    on_status: Callable[[str], None] | None = None,
) -> UpdateInstallResult:
    def _status(msg: str) -> None:
        if on_status is not None:
            on_status(msg)

    _status("Checking PyPI for latest yt-dlp release...")
    check = check_result or check_for_updates()
    if check.error:
        return UpdateInstallResult(
            success=False,
            previous_version=check.current_version,
            new_version=check.current_version,
            updated=False,
            message=f"Update check failed: {check.error}",
        )

    if not check.update_available and not force:
        gdl_note = (
            f", gallery-dl v{check.gallery_dl_current}"
            if check.gallery_dl_current and check.gallery_dl_current != "unknown"
            else ""
        )
        return UpdateInstallResult(
            success=True,
            previous_version=check.current_version,
            new_version=check.current_version,
            updated=False,
            message=f"Already up to date (yt-dlp v{check.current_version}{gdl_note}).",
        )

    data_dir = get_data_dir()
    overlay_dir = get_overlay_dir()
    stamp = time.time_ns()
    staging_dir = data_dir / f".engine_staging_{stamp}"
    backup_dir = data_dir / f".engine_backup_{stamp}"
    wheels_dir = data_dir / f".wheels_tmp_{stamp}"

    try:
        staging_dir.mkdir(parents=True, exist_ok=True)
        wheels_dir.mkdir(parents=True, exist_ok=True)

        for art in check.artifacts:
            _status(f"Downloading {art.package} v{art.version}...")
            safe_pkg = re.sub(r"[^A-Za-z0-9._+-]", "_", art.package)
            safe_ver = re.sub(r"[^A-Za-z0-9._+-]", "_", art.version)
            whl_file = wheels_dir / f"{safe_pkg}-{safe_ver}.whl"
            _download_and_verify_wheel(art, whl_file)
            _status(f"Verifying & installing {art.package} v{art.version}...")
            _safe_extract_wheel(whl_file, staging_dir)

        if not (staging_dir / "yt_dlp").is_dir():
            raise RuntimeError("Extracted wheel did not contain yt_dlp package.")

        # Preserve any previously updated overlay packages (gallery_dl / yt_dlp_ejs) if omitted due to transient PyPI errors
        prev_manifest = _load_manifest()
        pkg_versions = {a.package: a.version for a in check.artifacts}
        for pkg_key, dir_name in (("yt-dlp-ejs", "yt_dlp_ejs"), ("gallery-dl", "gallery_dl")):
            if not (staging_dir / dir_name).is_dir() and (overlay_dir / dir_name).is_dir():
                shutil.copytree(overlay_dir / dir_name, staging_dir / dir_name)
                if pkg_key not in pkg_versions:
                    prev_pkgs = prev_manifest.get("packages") or {}
                    if isinstance(prev_pkgs, dict) and prev_pkgs.get(pkg_key):
                        pkg_versions[pkg_key] = str(prev_pkgs[pkg_key])
                    elif pkg_key == "gallery-dl" and prev_manifest.get("gallery_dl_version"):
                        pkg_versions[pkg_key] = str(prev_manifest["gallery_dl_version"])

        manifest = {
            "yt_dlp_version": check.latest_version,
            "gallery_dl_version": pkg_versions.get("gallery-dl"),
            "packages": pkg_versions,
            "updated_at": time.time(),
        }
        (staging_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        # Atomic-style swap with brief retry (guards against transient Windows Defender folder locks)
        def _rename_with_retry(src: Path, dst: Path) -> None:
            for attempt in range(5):
                try:
                    src.rename(dst)
                    return
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.15)

        if overlay_dir.exists():
            _rename_with_retry(overlay_dir, backup_dir)
        try:
            _rename_with_retry(staging_dir, overlay_dir)
        except Exception:
            if backup_dir.exists() and not overlay_dir.exists():
                _rename_with_retry(backup_dir, overlay_dir)
            raise
        else:
            # Only remove backup_dir after the new overlay swap has succeeded cleanly
            if backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)

        activate_engine_overlay()
        _evict_ytdlp_modules()

        ytdlp_changed = is_newer_version(check.latest_version, check.current_version)
        gdl_new = pkg_versions.get("gallery-dl") or check.gallery_dl_latest
        gdl_changed = bool(
            gdl_new
            and gdl_new != "unknown"
            and check.gallery_dl_current != "unknown"
            and is_newer_version(gdl_new, check.gallery_dl_current)
        )
        if ytdlp_changed and gdl_changed:
            msg = (
                f"Updated yt-dlp (v{check.current_version} -> v{check.latest_version}) "
                f"and gallery-dl (v{check.gallery_dl_current} -> v{gdl_new})."
            )
        elif gdl_changed:
            msg = (
                f"Updated gallery-dl from v{check.gallery_dl_current} to v{gdl_new} "
                f"(yt-dlp v{check.latest_version})."
            )
        else:
            msg = f"Updated yt-dlp from v{check.current_version} to v{check.latest_version}."

        return UpdateInstallResult(
            success=True,
            previous_version=check.current_version,
            new_version=check.latest_version,
            updated=True,
            message=msg,
        )
    except Exception as exc:
        return UpdateInstallResult(
            success=False,
            previous_version=check.current_version,
            new_version=check.current_version,
            updated=False,
            message=f"Failed to install update: {exc}",
        )
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)
        shutil.rmtree(wheels_dir, ignore_errors=True)


def reset_engine_overlay() -> str:
    """Remove any downloaded overlay and revert cleanly to the bundled yt-dlp."""
    overlay = get_overlay_dir()
    overlay_str = str(overlay)
    while overlay_str in sys.path:
        sys.path.remove(overlay_str)
    if overlay.exists():
        shutil.rmtree(overlay, ignore_errors=True)
    _evict_ytdlp_modules()
    return get_active_ytdlp_version()


def check_for_app_update(
    current_version: str,
    *,
    repo: str = GITHUB_REPO,
    timeout: float = 10.0,
) -> AppUpdateCheckResult:
    """Query GitHub Releases API to detect newer OmniDL desktop releases."""
    clean_current = current_version.strip().lstrip("vV")
    url = GITHUB_LATEST_RELEASE_URL.format(repo=repo)
    try:
        try:
            payload = _fetch_json(url, timeout=timeout, allowed_hosts=_GITHUB_API_HOSTS)
        except TypeError:
            payload = _fetch_json(url, timeout=timeout)
        tag = str(payload.get("tag_name") or "").strip()
        latest = tag.lstrip("vV")
        if not latest:
            return AppUpdateCheckResult(
                current_version=clean_current,
                latest_version=clean_current,
                update_available=False,
                error="Latest GitHub release had no tag_name.",
            )

        release_url = str(payload.get("html_url") or f"https://github.com/{repo}/releases")
        release_name = str(payload.get("name") or f"OmniDL v{latest}")
        published_at = str(payload.get("published_at") or "")

        download_url = ""
        best_rank = -1
        for asset in payload.get("assets") or []:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "").lower()
            dl = str(asset.get("browser_download_url") or "")
            if not dl:
                continue
            rank = -1
            if "setup" in name and name.endswith(".exe"):
                rank = 3
            elif name.endswith(".exe"):
                rank = 2
            elif "windows" in name and name.endswith(".zip"):
                rank = 1
            elif name.endswith(".zip"):
                rank = 0
            if rank > best_rank:
                best_rank = rank
                download_url = dl

        return AppUpdateCheckResult(
            current_version=clean_current,
            latest_version=latest,
            update_available=is_newer_version(latest, clean_current),
            release_url=release_url,
            release_name=release_name,
            download_url=download_url,
            published_at=published_at,
        )
    except Exception as exc:
        return AppUpdateCheckResult(
            current_version=clean_current,
            latest_version=clean_current,
            update_available=False,
            error=str(exc),
        )
