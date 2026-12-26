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
