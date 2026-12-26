"""Unit tests for FFmpeg media post-processing (media_processor.py)."""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from omnidl.errors import DownloadCancelledError
from omnidl.media_processor import (
    convert_to_audio,
    ensure_whatsapp_compatible_mp4,
    normalize_clipped_container,
    run_cancellable_ffmpeg,
)
from omnidl.models import AudioFormat


def test_run_cancellable_ffmpeg_success(monkeypatch: pytest.MonkeyPatch) -> None:
    class _DoneProc:
        returncode = 0

        def poll(self) -> int:
            return 0

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: _DoneProc())
    assert run_cancellable_ffmpeg(["ffmpeg", "-version"]) == 0


def test_run_cancellable_ffmpeg_terminates_on_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    state = {"terminated": False}

    class _SlowProc:
        returncode = None

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            state["terminated"] = True

        def wait(self, timeout: float | None = None) -> int:
            return 0

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: _SlowProc())
    cancel_ev = threading.Event()
    cancel_ev.set()

    with pytest.raises(DownloadCancelledError):
        run_cancellable_ffmpeg(["ffmpeg", "-i", "in.mp4", "out.mp4"], cancel_event=cancel_ev)

    assert state["terminated"] is True


def test_convert_to_audio_replaces_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "sample_video.webm"
    src.write_bytes(b"webm-data")
    ffmpeg = tmp_path / "ffmpeg"
    ffmpeg.write_bytes(b"")

    captured_cmd: list[str] = []

    def _fake_run(cmd: list[str], cancel_event: threading.Event | None = None) -> int:
        captured_cmd.extend(cmd)
        Path(cmd[-1]).write_bytes(b"ID3-mp3-data")
        return 0

    monkeypatch.setattr("omnidl.media_processor.run_cancellable_ffmpeg", _fake_run)
    dest = convert_to_audio(src, ffmpeg, AudioFormat.MP3, "320")

    assert dest == tmp_path / "sample_video.mp3"
    assert dest.is_file()
    assert not src.exists()
    assert "-b:a" in captured_cmd
    assert "320k" in captured_cmd


def test_normalize_clipped_container_remuxes_mp4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip_file = tmp_path / "sample_clip.mp4"
    clip_file.write_bytes(b"old-mp4")
    ffmpeg = tmp_path / "ffmpeg"
    ffmpeg.write_bytes(b"")

    seen_cmd: list[str] = []

    def _fake_run(cmd: list[str], cancel_event: threading.Event | None = None) -> int:
        seen_cmd.extend(cmd)
        Path(cmd[-1]).write_bytes(b"normalized-mp4")
        return 0

    monkeypatch.setattr("omnidl.media_processor.run_cancellable_ffmpeg", _fake_run)
    ok = normalize_clipped_container(clip_file, ffmpeg)

    assert ok is True
    assert clip_file.read_bytes() == b"normalized-mp4"
    assert "-map_chapters" in seen_cmd
    assert "+faststart" in seen_cmd

    # Unsupported extension returns False immediately
    txt = tmp_path / "notes.txt"
    txt.write_text("hello", encoding="utf-8")
    assert normalize_clipped_container(txt, ffmpeg) is False


def test_ensure_whatsapp_compatible_mp4_fast_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mp4 = tmp_path / "already_ok.mp4"
    mp4.write_bytes(b"valid-h264-aac")
    ffmpeg = tmp_path / "ffmpeg"
    ffprobe = tmp_path / "ffprobe"
    ffmpeg.write_bytes(b"")
    ffprobe.write_bytes(b"")

    probe_payload = {
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "h264",
                "pix_fmt": "yuv420p",
                "sample_aspect_ratio": "1:1",
                "disposition": {"attached_pic": 0},
            },
            {"codec_type": "audio", "codec_name": "aac"},
        ]
    }

    class _FakeCompleted:
        stdout = json.dumps(probe_payload)

    ffmpeg_called = {"count": 0}
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: _FakeCompleted())
    monkeypatch.setattr(
        "omnidl.media_processor.run_cancellable_ffmpeg",
        lambda *a, **kw: ffmpeg_called.__setitem__("count", ffmpeg_called["count"] + 1) or 0,
    )

    out = ensure_whatsapp_compatible_mp4(mp4, ffmpeg, ffprobe)
    assert out == mp4
    assert ffmpeg_called["count"] == 0


def test_ensure_whatsapp_compatible_mp4_transcodes_incompatible_reel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reel = tmp_path / "sample_reel.webm"
    reel.write_bytes(b"vp9-opus-reel")
    ffmpeg = tmp_path / "ffmpeg"
    ffprobe = tmp_path / "ffprobe"
    ffmpeg.write_bytes(b"")
    ffprobe.write_bytes(b"")

    probe_payload = {
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "vp9",
                "pix_fmt": "yuv420p10le",
                "sample_aspect_ratio": "4:3",
                "disposition": {"attached_pic": 0},
            },
            {
                "codec_type": "video",
                "codec_name": "mjpeg",
                "disposition": {"attached_pic": 1},
            },
            {"codec_type": "audio", "codec_name": "opus"},
        ]
    }

    class _FakeCompleted:
        stdout = json.dumps(probe_payload)

    captured: list[str] = []
    statuses: list[str] = []

    def _fake_run(cmd: list[str], cancel_event: Any = None) -> int:
        captured.extend(cmd)
        Path(cmd[-1]).write_bytes(b"clean-h264-mp4")
        return 0

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: _FakeCompleted())
    monkeypatch.setattr("omnidl.media_processor.run_cancellable_ffmpeg", _fake_run)

    out = ensure_whatsapp_compatible_mp4(reel, ffmpeg, ffprobe, on_status=statuses.append)

    assert out == tmp_path / "sample_reel.mp4"
    assert out.read_bytes() == b"clean-h264-mp4"
    assert not reel.exists()
    assert "libx264" in captured
    assert "yuv420p" in captured
    assert "aac" in captured
    assert any("setsar=1" in arg for arg in captured)
    assert statuses
