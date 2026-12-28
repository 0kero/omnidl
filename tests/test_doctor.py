"""Unit tests for OmniDL environment diagnostics (doctor.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnidl.doctor import run_doctor
from omnidl.ffmpeg_resolver import FFmpegInfo
from omnidl.js_runtime import JSRuntimeInfo


def test_run_doctor_healthy_with_ffmpeg_and_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ff = tmp_path / "ffmpeg"
    fp = tmp_path / "ffprobe"
    ff.write_bytes(b"")
    fp.write_bytes(b"")

    monkeypatch.setattr(
        "omnidl.doctor.resolve_ffmpeg",
        lambda custom_location=None, auto_fetch=False: FFmpegInfo(ffmpeg_path=ff, ffprobe_path=fp, source="test"),
    )
    monkeypatch.setattr(
        "omnidl.doctor.resolve_js_runtime",
        lambda: JSRuntimeInfo(name="deno", path=ff, source="bundled"),
    )
    monkeypatch.setattr(
        "omnidl.doctor._pkg_version",
        lambda import_name, dist_name=None: "1.2.3",
    )

    report = run_doctor()
    assert report.healthy is True
    names = {c.name for c in report.checks}
    assert "Python" in names
    assert "FFmpeg / FFprobe" in names
    assert all(c.status == "ok" for c in report.checks)


def test_run_doctor_unhealthy_when_ffmpeg_and_static_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "omnidl.doctor.resolve_ffmpeg",
        lambda custom_location=None, auto_fetch=False: FFmpegInfo(ffmpeg_path=None, ffprobe_path=None, source="not found"),
    )
    monkeypatch.setattr(
        "omnidl.doctor._pkg_version",
        lambda import_name, dist_name=None: None if import_name == "static_ffmpeg" else "1.0.0",
    )

    report = run_doctor()
    assert report.healthy is False
    ff_check = next(c for c in report.checks if c.name == "FFmpeg / FFprobe")
    assert ff_check.status == "missing"


def test_run_doctor_warns_when_static_ffmpeg_not_yet_bootstrapped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "omnidl.doctor.resolve_ffmpeg",
        lambda custom_location=None, auto_fetch=False: FFmpegInfo(ffmpeg_path=None, ffprobe_path=None, source="not found"),
    )
    monkeypatch.setattr(
        "omnidl.doctor._pkg_version",
        lambda import_name, dist_name=None: "3.0" if import_name == "static_ffmpeg" else "1.0.0",
    )

    report = run_doctor()
    assert report.healthy is True
    ff_check = next(c for c in report.checks if c.name == "FFmpeg / FFprobe")
    assert ff_check.status == "warn"
    assert "--bootstrap-ffmpeg" in (ff_check.fix_hint or "")


def test_run_doctor_frozen_gui_omits_cli_rich_and_formats_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ff = tmp_path / "ffmpeg"
    fp = tmp_path / "ffprobe"
    ff.write_bytes(b"")
    fp.write_bytes(b"")

    monkeypatch.setattr("omnidl.doctor.sys.frozen", True, raising=False)
    monkeypatch.setattr(
        "omnidl.doctor.resolve_ffmpeg",
        lambda custom_location=None, auto_fetch=False: FFmpegInfo(ffmpeg_path=ff, ffprobe_path=fp, source="bundled"),
    )
    monkeypatch.setattr(
        "omnidl.doctor.resolve_js_runtime",
        lambda: JSRuntimeInfo(name="deno", path=ff, source="bundled"),
    )
    monkeypatch.setattr(
        "omnidl.doctor._pkg_version",
        lambda import_name, dist_name=None: None if import_name == "rich" else "installed",
    )

    report = run_doctor()
    assert report.healthy is True
    assert not any(c.name.startswith("rich") for c in report.checks)
    pil_check = next(c for c in report.checks if c.name.startswith("Pillow"))
    assert pil_check.detail == "Installed"
