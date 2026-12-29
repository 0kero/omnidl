"""Tests for pre-download file size estimation across video, audio, and clip modes."""

from __future__ import annotations

from omnidl.models import (
    AudioFormat,
    ClipRange,
    DownloadMode,
    FormatOption,
    MediaInfo,
    VideoQuality,
)
from omnidl.size_estimator import estimate_download_size, format_size_bytes


def _sample_media() -> MediaInfo:
    return MediaInfo(
        url="https://youtu.be/demo",
        title="Demo Video",
        platform="YouTube",
        duration_seconds=120.0,
        video_heights=[1080, 720, 480],
        formats=[
            FormatOption(
                format_id="137",
                ext="mp4",
                resolution="1080p",
                height=1080,
                vcodec="avc1.640028",
                acodec="none",
                filesize_bytes=30_000_000,
                filesize_is_exact=True,
            ),
            FormatOption(
                format_id="248",
                ext="webm",
                resolution="1080p",
                height=1080,
                vcodec="vp9",
                acodec="none",
                filesize_bytes=20_000_000,
                filesize_is_exact=True,
            ),
            FormatOption(
                format_id="136",
                ext="mp4",
                resolution="720p",
                height=720,
                vcodec="avc1.4d401f",
                acodec="none",
                vbr=1500.0,  # ~22.5 MB for 120s
            ),
            FormatOption(
                format_id="140",
                ext="m4a",
                resolution="audio only",
                vcodec="none",
                acodec="mp4a.40.2",
                abr=128.0,
                filesize_bytes=2_000_000,
                filesize_is_exact=True,
            ),
        ],
    )


def test_video_size_estimate_exact_and_resolution_cap() -> None:
    info = _sample_media()

    est_1080 = estimate_download_size(
        info, mode=DownloadMode.VIDEO, quality=VideoQuality.FHD_1080, compat_mp4=True
    )
    assert est_1080.bytes_estimate is not None
    assert 31_500_000 <= est_1080.bytes_estimate <= 33_000_000
    assert est_1080.is_exact is True
    assert "1080p" in est_1080.detail

    # Bitrate-derived 720p estimate
    est_720 = estimate_download_size(
        info, mode=DownloadMode.VIDEO, quality=VideoQuality.HD_720, compat_mp4=True
    )
    assert est_720.bytes_estimate is not None
    assert est_720.is_exact is False
    assert "720p" in est_720.detail


def test_audio_size_estimates_vary_by_format_and_bitrate() -> None:
    info = _sample_media()

    est_128 = estimate_download_size(
        info, mode=DownloadMode.AUDIO, audio_format=AudioFormat.MP3, audio_bitrate="128"
    )
    est_320 = estimate_download_size(
        info, mode=DownloadMode.AUDIO, audio_format=AudioFormat.MP3, audio_bitrate="320"
    )
    est_wav = estimate_download_size(info, mode=DownloadMode.AUDIO, audio_format=AudioFormat.WAV)

    assert est_128.bytes_estimate and est_320.bytes_estimate and est_wav.bytes_estimate
    assert est_128.bytes_estimate < est_320.bytes_estimate < est_wav.bytes_estimate


def test_clip_range_scales_estimated_size() -> None:
    info = _sample_media()
    full = estimate_download_size(info, mode=DownloadMode.VIDEO, quality=VideoQuality.FHD_1080)
    half = estimate_download_size(
        info,
        mode=DownloadMode.VIDEO,
        quality=VideoQuality.FHD_1080,
        clip=ClipRange.parse("00:00-01:00"),
    )
    assert full.bytes_estimate and half.bytes_estimate
    assert abs(half.bytes_estimate - full.bytes_estimate / 2) < 50_000


def test_format_size_bytes() -> None:
    assert format_size_bytes(None) == "Unknown"
    assert format_size_bytes(5 * 1024 * 1024, exact=True) == "5.0 MB"
    assert format_size_bytes(5 * 1024 * 1024, exact=False) == "~5.0 MB"


def test_playlist_size_estimate_respects_selected_range() -> None:
    from omnidl.models import PlaylistEntry

    pl = MediaInfo(
        url="https://youtube.com/playlist?list=PL1",
        title="Course",
        platform="YouTube",
        is_playlist=True,
        playlist_count=4,
        sample_duration_seconds=100.0,
        formats=[
            FormatOption(
                format_id="18",
                ext="mp4",
                resolution="360p",
                height=360,
                vcodec="avc1",
                acodec="mp4a",
                filesize_bytes=10_000_000,  # 100 KB/s
                filesize_is_exact=True,
            )
        ],
        playlist_entries=[
            PlaylistEntry(index=1, title="L1", duration_seconds=100.0),
            PlaylistEntry(index=2, title="L2", duration_seconds=200.0),
            PlaylistEntry(index=3, title="L3", duration_seconds=300.0),
            PlaylistEntry(index=4, title="L4", duration_seconds=400.0),
        ],
    )
    est_all = estimate_download_size(pl, mode=DownloadMode.VIDEO, quality=VideoQuality.LOW_360)
    assert est_all.bytes_estimate == 100_000_000  # 1000s * 100 KB/s
    assert "4 items" in est_all.detail

    est_range = estimate_download_size(
        pl, mode=DownloadMode.VIDEO, quality=VideoQuality.LOW_360, playlist_items="1-2"
    )
    assert est_range.bytes_estimate == 30_000_000  # 300s * 100 KB/s
    assert "2 of 4 items" in est_range.detail

    est_audio = estimate_download_size(
        pl,
        mode=DownloadMode.AUDIO,
        audio_format=AudioFormat.MP3,
        audio_bitrate="192",
        playlist_items="1, 3",
    )
    assert est_audio.bytes_estimate is not None
    assert "2 of 4 items" in est_audio.detail
    assert "MP3 192k" in est_audio.detail


def test_size_estimator_prefers_exact_dash_filesize_over_inflated_hls_bitrate() -> None:
    info = MediaInfo(
        url="https://example.com/watch?v=SampleDash01",
        title="Sample Lecture",
        platform="YouTube",
        duration_seconds=3600.0,
        formats=[
            # Inflated HLS peak bitrate stream (no real filesize)
            FormatOption(
                format_id="hls-360",
                ext="mp4",
                resolution="360p",
                vcodec="avc1.42001e",
                acodec="none",
                height=360,
                fps=30.0,
                tbr=600.0,
                filesize_bytes=None,
                filesize_is_exact=False,
            ),
            # Exact DASH stream with true filesize (120 MB)
            FormatOption(
                format_id="dash-360",
                ext="mp4",
                resolution="360p",
                vcodec="avc1.42001e",
                acodec="none",
                height=360,
                fps=30.0,
                tbr=270.0,
                filesize_bytes=120 * 1024 * 1024,
                filesize_is_exact=True,
            ),
            FormatOption(
                format_id="dash-audio",
                ext="m4a",
                resolution="audio only",
                vcodec="none",
                acodec="mp4a.40.2",
                abr=128.0,
                filesize_bytes=17 * 1024 * 1024,
                filesize_is_exact=True,
            ),
        ],
    )
    est = estimate_download_size(info, mode=DownloadMode.VIDEO, quality=VideoQuality.LOW_360)
    # 120 MB video + 17 MB audio + 1.5% MP4 muxing overhead (~139.1 MB), NOT ~280 MB inflated HLS bitrate
    assert est.bytes_estimate is not None
    assert 137 * 1024 * 1024 <= est.bytes_estimate <= 141 * 1024 * 1024
    assert est.is_exact is True

