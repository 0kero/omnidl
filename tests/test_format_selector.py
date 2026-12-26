"""Tests for format selector strings and yt-dlp option pipeline builder."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnidl.ffmpeg_resolver import FFmpegInfo
from omnidl.format_selector import (
    build_format_selector,
    build_ytdlp_options,
    normalize_subtitle_langs,
    parse_rate_limit,
    resolve_smart_subtitles,
)
from omnidl.models import AudioFormat, ClipRange, DownloadMode, DownloadRequest, VideoQuality


def test_parse_rate_limit() -> None:
    assert parse_rate_limit(None) is None
    assert parse_rate_limit("500K") == 500 * 1024
    assert parse_rate_limit("2M") == 2 * 1024 * 1024
    assert parse_rate_limit("1.5M/s") == int(1.5 * 1024 * 1024)
    with pytest.raises(ValueError):
        parse_rate_limit("fast")


def test_video_format_selector_with_and_without_ffmpeg() -> None:
    req_best = DownloadRequest(url="https://youtu.be/1", quality=VideoQuality.BEST, compat_mp4=True)
    fmt_ff = build_format_selector(req_best, has_ffmpeg=True)
    assert "bestvideo[vcodec^=avc1]+bestaudio" in fmt_ff

    fmt_no_ff = build_format_selector(req_best, has_ffmpeg=False)
    assert fmt_no_ff == "best[ext=mp4]/best"

    req_1080_raw = DownloadRequest(
        url="https://youtu.be/1",
        quality=VideoQuality.FHD_1080,
        compat_mp4=False,
    )
    assert build_format_selector(req_1080_raw, has_ffmpeg=True).startswith(
        "bestvideo[height<=1080]+bestaudio"
    )


def test_audio_format_selector() -> None:
    req_mp3 = DownloadRequest(
        url="https://youtu.be/1",
        mode=DownloadMode.AUDIO,
        audio_format=AudioFormat.MP3,
    )
    assert build_format_selector(req_mp3, has_ffmpeg=True) == "bestaudio/best"

    req_m4a = DownloadRequest(
        url="https://youtu.be/1",
        mode=DownloadMode.AUDIO,
        audio_format=AudioFormat.M4A,
    )
    assert "ext=m4a" in build_format_selector(req_m4a, has_ffmpeg=True)


def test_build_ytdlp_options_audio_mp3_vs_wav(tmp_path: Path) -> None:
    ff_bin = tmp_path / "ffmpeg.exe"
    fp_bin = tmp_path / "ffprobe.exe"
    ff_bin.write_bytes(b"")
    fp_bin.write_bytes(b"")
    ff_info = FFmpegInfo(ffmpeg_path=ff_bin, ffprobe_path=fp_bin, source="test")

    req_mp3 = DownloadRequest(
        url="https://youtu.be/1",
        mode=DownloadMode.AUDIO,
        audio_format=AudioFormat.MP3,
        audio_bitrate="320",
        output_dir=tmp_path / "out",
        cookies_from_browser="chrome",
        rate_limit="3M",
        archive_file=tmp_path / "archive.txt",
    )
    opts = build_ytdlp_options(req_mp3, ff_info)
    pp_keys = [pp["key"] for pp in opts["postprocessors"]]
    assert "FFmpegExtractAudio" in pp_keys
    assert "FFmpegMetadata" in pp_keys
    assert "EmbedThumbnail" in pp_keys
    assert opts["writethumbnail"] is True
    assert opts["cookiesfrombrowser"] == ("chrome",)
    assert opts["ratelimit"] == 3 * 1024 * 1024
    assert opts["noplaylist"] is True
    assert opts["ffmpeg_location"] == str(tmp_path)

    # WAV should NOT request EmbedThumbnail (unsupported container)
    req_wav = DownloadRequest(
        url="https://youtu.be/1",
        mode=DownloadMode.AUDIO,
        audio_format=AudioFormat.WAV,
        output_dir=tmp_path / "out",
    )
    wav_opts = build_ytdlp_options(req_wav, ff_info)
    wav_keys = [pp["key"] for pp in wav_opts["postprocessors"]]
    assert "FFmpegExtractAudio" in wav_keys
    assert "EmbedThumbnail" not in wav_keys


def test_build_ytdlp_options_video_subs_sponsorblock_clip(tmp_path: Path) -> None:
    ff_bin = tmp_path / "ffmpeg.exe"
    ff_bin.write_bytes(b"")
    ff_info = FFmpegInfo(ffmpeg_path=ff_bin, ffprobe_path=None, source="test")

    req = DownloadRequest(
        url="https://youtu.be/1",
        mode=DownloadMode.VIDEO,
        quality=VideoQuality.HD_720,
        output_dir=tmp_path / "out",
        subtitles=True,
        subtitle_langs=["en", "ar"],
        sponsorblock="remove",
        clip=ClipRange.parse("00:15-01:00"),
        allow_playlist=True,
        playlist_items="1-3",
    )
    opts = build_ytdlp_options(req, ff_info)
    pp_keys = [pp["key"] for pp in opts["postprocessors"]]
    assert opts["merge_output_format"] == "mp4"
    assert opts["writesubtitles"] is True
    assert opts["subtitleslangs"] == ["en", "ar"]
    assert opts["noplaylist"] is False
    assert opts["yes_playlist"] is True
    assert opts["ignoreerrors"] == "only_download"
    assert opts["playlist_items"] == "1-3"
    assert "%(playlist_title" in opts["outtmpl"]
    assert "download_ranges" not in opts
    assert "FFmpegEmbedSubtitle" in pp_keys
    assert "SponsorBlock" in pp_keys
    assert "ModifyChapters" in pp_keys
    assert "EmbedThumbnail" not in pp_keys
    # Single-video clip check
    clip_req = DownloadRequest(
        url="https://youtu.be/1",
        mode=DownloadMode.VIDEO,
        output_dir=tmp_path / "out",
        clip=ClipRange.parse("00:15-01:00"),
    )
    clip_opts = build_ytdlp_options(clip_req, ff_info)
    meta_pp = next(pp for pp in clip_opts["postprocessors"] if pp["key"] == "FFmpegMetadata")
    assert meta_pp["add_chapters"] is False
    assert "(00m15s-01m00s)" in clip_opts["outtmpl"]


def test_normalize_subtitle_langs_validation() -> None:
    assert normalize_subtitle_langs("EN, ar, en, pt-BR") == ["en", "ar", "pt-br"]
    assert normalize_subtitle_langs(["fr", "FR", "de"]) == ["fr", "de"]
    assert normalize_subtitle_langs("") == ["en"]
    with pytest.raises(ValueError, match="Invalid subtitle language code"):
        normalize_subtitle_langs(["en", "not valid!"])


def test_resolve_smart_subtitles_priority_and_safety() -> None:
    # 1. Both manual: no auto captions needed at all
    plan_manual = resolve_smart_subtitles(
        ["en", "ar"],
        manual_subtitles=["en-US", "ar", "live_chat"],
        auto_subtitles=["en-orig", "ar", "fr"],
    )
    assert plan_manual.selected_langs == ["en-US", "ar"]
    assert plan_manual.safe_langs == ["en-US", "ar"]
    assert plan_manual.needs_auto_captions is False
    assert plan_manual.skipped_langs == []

    # 2. English manual + Arabic only auto-translated: safe_langs isolates English from risky auto-translation
    plan_mixed = resolve_smart_subtitles(
        ["en", "ar"],
        manual_subtitles=["en"],
        auto_subtitles=["en-orig", "en", "ar", "fr", "de"],
    )
    assert plan_mixed.selected_langs == ["en", "ar"]
    assert plan_mixed.safe_langs == ["en"]
    assert plan_mixed.manual_only_langs == ["en"]
    assert plan_mixed.needs_auto_captions is True

    # 3. English native auto (-orig) + Arabic auto-translated: safe_langs keeps en-orig
    plan_auto = resolve_smart_subtitles(
        ["en", "ar"],
        manual_subtitles=[],
        auto_subtitles=["en-orig", "en", "ar", "es"],
    )
    assert plan_auto.selected_langs == ["en-orig", "ar"]
    assert plan_auto.safe_langs == ["en-orig"]
    assert plan_auto.needs_auto_captions is True

    # 4. No subtitles at all on video
    plan_none = resolve_smart_subtitles(["en", "ar"], manual_subtitles=[], auto_subtitles=["live_chat"])
    assert plan_none.selected_langs == []
    assert plan_none.skipped_langs == ["en", "ar"]
