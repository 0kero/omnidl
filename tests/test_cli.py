"""Tests for CLI parsing, shorthand routing, and subcommands."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnidl.cli import _preprocess_argv, build_parser, main
from omnidl.models import AudioFormat, ClipRange, VideoQuality


def test_preprocess_argv_shorthand() -> None:
    assert _preprocess_argv(["https://youtu.be/abc", "-a"]) == ["download", "https://youtu.be/abc", "-a"]
    assert _preprocess_argv(["inspect", "https://youtu.be/abc"]) == ["inspect", "https://youtu.be/abc"]
    assert _preprocess_argv(["doctor"]) == ["doctor"]
    assert _preprocess_argv(["--help"]) == ["--help"]


def test_parser_download_flags() -> None:
    parser = build_parser()
    args = parser.parse_args(
        _preprocess_argv(
            [
                "https://www.tiktok.com/@user/video/123",
                "-a",
                "--audio-format",
                "flac",
                "--clip",
                "00:05-00:30",
                "--cookies-from-browser",
                "chrome",
            ]
        )
    )
    assert args.command == "download"
    assert args.audio is True
    assert args.audio_format == "flac"
    assert args.clip == "00:05-00:30"
    assert args.cookies_from_browser == "chrome"


def test_model_parsers() -> None:
    assert VideoQuality.parse("4k") == VideoQuality.UHD_4K
    assert VideoQuality.parse("1080") == VideoQuality.FHD_1080
    assert AudioFormat.parse(".MP3") == AudioFormat.MP3
    clip = ClipRange.parse("1:05-2:10")
    assert clip.start == 65.0
    assert clip.end == 130.0
    with pytest.raises(ValueError):
        ClipRange.parse("2:00-1:00")


def test_cli_config_set_and_reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMNIDL_CONFIG_DIR", str(tmp_path))
    assert main(["config", "--set", "default_quality=1080p", "--set", "compat_mp4=false"]) == 0
    assert main(["config", "--show"]) == 0
    assert main(["config", "--reset"]) == 0


def test_cli_history_delete_single_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from omnidl.history import HistoryStore
    from omnidl.models import DownloadMode, DownloadRequest, DownloadResult

    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path))
    store = HistoryStore()
    entry_id = store.record(
        DownloadRequest(url="https://example.com/watch?v=SampleVid01", output_dir=tmp_path),
        DownloadResult(
            success=True,
            url="https://example.com/watch?v=SampleVid01",
            mode=DownloadMode.VIDEO,
            title="Sample History Item",
        ),
    )

    assert main(["history", "--delete", str(entry_id)]) == 0
    assert store.count() == 0
    assert main(["history", "--delete", str(entry_id)]) == 1
