"""Tests for deterministic FFmpeg/FFprobe discovery."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnidl.ffmpeg_resolver import ensure_ffmpeg_on_path, resolve_ffmpeg


def test_resolve_ffmpeg_from_custom_directory(tmp_path: Path) -> None:
    ffmpeg_bin = tmp_path / "ffmpeg.exe"
    ffprobe_bin = tmp_path / "ffprobe.exe"
    ffmpeg_bin.write_bytes(b"fake")
    ffprobe_bin.write_bytes(b"fake")

    info = resolve_ffmpeg(tmp_path, auto_fetch=False)
    assert info.available is True
    assert info.has_ffprobe is True
    assert info.source == "custom"
    assert info.ytdlp_location == str(tmp_path)


def test_resolve_ffmpeg_from_custom_file_without_ffprobe(tmp_path: Path) -> None:
    ffmpeg_bin = tmp_path / "ffmpeg-custom.exe"
    ffmpeg_bin.write_bytes(b"fake")

    info = resolve_ffmpeg(ffmpeg_bin, auto_fetch=False)
    assert info.available is True
    assert info.has_ffprobe is False
    assert info.ytdlp_location == str(ffmpeg_bin)


def test_resolve_ffmpeg_from_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ffmpeg_bin = tmp_path / "ffmpeg.exe"
    ffmpeg_bin.write_bytes(b"fake")
    monkeypatch.setenv("OMNIDL_FFMPEG", str(tmp_path))

    info = resolve_ffmpeg(auto_fetch=False)
    assert info.available is True
    assert info.source == "env:OMNIDL_FFMPEG"


def test_ensure_ffmpeg_on_path_exposes_dir_and_resets_ytdlp_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor

    ffmpeg_bin = tmp_path / "ffmpeg.exe"
    ffmpeg_bin.write_bytes(b"fake")
    info = resolve_ffmpeg(tmp_path, auto_fetch=False)

    monkeypatch.setenv("PATH", "")
    FFmpegPostProcessor._version_cache["ffmpeg"] = False

    assert ensure_ffmpeg_on_path(info) is True
    assert str(tmp_path) in os.environ["PATH"].split(os.pathsep)
    assert "ffmpeg" not in FFmpegPostProcessor._version_cache
