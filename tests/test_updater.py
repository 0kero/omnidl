"""Tests for the self-updating yt-dlp engine overlay and weekly check scheduler."""

from __future__ import annotations

import hashlib
import sys
import zipfile
from pathlib import Path

import pytest

from omnidl.updater import (
    WEEK_SECONDS,
    UpdateCheckResult,
    WheelArtifact,
    _safe_extract_wheel,
    activate_engine_overlay,
    check_for_app_update,
    get_active_ytdlp_version,
    install_update,
    is_newer_version,
    is_using_overlay,
    reset_engine_overlay,
    should_run_weekly_check,
)


def test_version_comparison_and_weekly_schedule() -> None:
    assert is_newer_version("2026.12.25", "2026.12.12") is True
    assert is_newer_version("2026.12.12", "2026.12.12") is False
    assert is_newer_version("2026.11.01", "2026.12.12") is False

    now = 1_800_000_000.0
    assert should_run_weekly_check(0.0, now=now) is True
    assert should_run_weekly_check(now - (3 * 86400), now=now) is False
    assert should_run_weekly_check(now - WEEK_SECONDS - 1, now=now) is True


def test_safe_extract_wheel_blocks_zip_slip(tmp_path: Path) -> None:
    bad_whl = tmp_path / "evil.whl"
    with zipfile.ZipFile(bad_whl, "w") as zf:
        zf.writestr("../../escaped.txt", "boom")

    with pytest.raises(ValueError, match="Unsafe path"):
        _safe_extract_wheel(bad_whl, tmp_path / "out")


def test_install_update_and_reset_overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path))

    # Build a valid mock pure-Python yt-dlp wheel
    fake_whl = tmp_path / "yt_dlp-2099.1.1-py3-none-any.whl"
    with zipfile.ZipFile(fake_whl, "w") as zf:
        zf.writestr("yt_dlp/__init__.py", "# mock overlay\n")
        zf.writestr("yt_dlp/version.py", '__version__ = "2099.1.1"\n')
    whl_bytes = fake_whl.read_bytes()
    sha256 = hashlib.sha256(whl_bytes).hexdigest()

    artifact = WheelArtifact(
        package="yt-dlp",
        version="2099.1.1",
        url="https://files.pythonhosted.org/mock.whl",
        sha256=sha256,
    )
    check = UpdateCheckResult(
        current_version="2026.12.12",
        latest_version="2099.1.1",
        update_available=True,
        artifacts=[artifact],
    )

    def _fake_download(_art: WheelArtifact, dest: Path, **_kw: object) -> None:
        dest.write_bytes(whl_bytes)

    monkeypatch.setattr("omnidl.updater._download_and_verify_wheel", _fake_download)

    res = install_update(check)
    assert res.success is True
    assert res.updated is True
    assert res.new_version == "2099.1.1"
    assert is_using_overlay() is True
    assert activate_engine_overlay() is True
    assert get_active_ytdlp_version() == "2099.1.1"
    assert str(tmp_path / "engine_updates") == sys.path[0]

    # Already up to date check returns updated=False
    up_to_date = UpdateCheckResult(
        current_version="2099.1.1",
        latest_version="2099.1.1",
        update_available=False,
        artifacts=[artifact],
    )
    res2 = install_update(up_to_date)
    assert res2.success is True
    assert res2.updated is False
    assert "Already up to date" in res2.message

    # Clean reset removes overlay from disk & sys.path
    reset_engine_overlay()
    assert is_using_overlay() is False
    assert str(tmp_path / "engine_updates") not in sys.path


def test_check_for_app_update_detects_newer_github_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "tag_name": "v3.0.0",
        "name": "OmniDL v3.0.0",
        "html_url": "https://github.com/example/omnidl/releases/tag/v3.0.0",
        "published_at": "2026-12-30T00:00:00Z",
        "assets": [
            {
                "name": "OmniDL-v3.0.0-Windows.zip",
                "browser_download_url": "https://github.com/example/omnidl/releases/download/v3.0.0/OmniDL-v3.0.0-Windows.zip",
            }
        ],
    }
    monkeypatch.setattr("omnidl.updater._fetch_json", lambda url, timeout=10.0: payload)

    res = check_for_app_update("2.9.0", repo="example/omnidl")
    assert res.error is None
    assert res.update_available is True
    assert res.latest_version == "3.0.0"
    assert res.release_url.endswith("/v3.0.0")
    assert res.download_url.endswith(".zip")

    up_to_date = check_for_app_update("3.0.0", repo="example/omnidl")
    assert up_to_date.update_available is False


def test_check_for_app_update_handles_network_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(_url: str, timeout: float = 10.0) -> dict[str, object]:
        raise OSError("network unreachable")

    monkeypatch.setattr("omnidl.updater._fetch_json", _boom)
    res = check_for_app_update("2.9.0", repo="example/omnidl")
    assert res.update_available is False
    assert res.error is not None
    assert "unreachable" in res.error


def test_per_engine_overlay_staleness_prunes_only_stale_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import sys

    from omnidl.updater import get_overlay_dir

    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))
    overlay = get_overlay_dir()
    (overlay / "yt_dlp").mkdir(parents=True)
    (overlay / "yt_dlp" / "__init__.py").write_text("", encoding="utf-8")
    (overlay / "gallery_dl").mkdir(parents=True)
    (overlay / "gallery_dl" / "__init__.py").write_text("", encoding="utf-8")
    (overlay / "manifest.json").write_text(
        json.dumps({"yt_dlp_version": "2025.01.01", "gallery_dl_version": "1.99.0"}),
        encoding="utf-8",
    )

    # Bundled yt-dlp is newer than overlay, while bundled gallery-dl is older than overlay
    def _fake_bundled(dist_name: str, _overlay_str: str) -> str | None:
        return "2026.12.12" if dist_name == "yt-dlp" else "1.30.0"

    monkeypatch.setattr("omnidl.updater._get_bundled_dist_version", _fake_bundled)
    try:
        assert activate_engine_overlay() is True
        assert not (overlay / "yt_dlp").exists()
        assert (overlay / "gallery_dl").is_dir()
        manifest = json.loads((overlay / "manifest.json").read_text(encoding="utf-8"))
        assert "yt_dlp_version" not in manifest
        assert manifest["gallery_dl_version"] == "1.99.0"
    finally:
        while str(overlay) in sys.path:
            sys.path.remove(str(overlay))

