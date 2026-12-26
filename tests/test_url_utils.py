"""Tests for URL normalization, platform detection, and filename sanitization."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnidl.errors import InvalidURLError
from omnidl.models import DownloadMode
from omnidl.url_utils import (
    detect_platform,
    format_seconds_timestamp,
    has_playlist_context,
    indices_to_playlist_items,
    is_direct_media_url,
    load_urls_from_file,
    normalize_url,
    sanitize_filename,
    suggest_download_mode,
    to_canonical_playlist_url,
)


def test_normalize_url_valid_and_schemeless() -> None:
    assert normalize_url("  https://youtu.be/dQw4w9WgXcQ  ") == "https://youtu.be/dQw4w9WgXcQ"
    assert normalize_url('"youtube.com/watch?v=abc"') == "https://youtube.com/watch?v=abc"
    assert normalize_url("www.tiktok.com/@user/video/123") == "https://www.tiktok.com/@user/video/123"


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "file:///C:/Windows/System32/cmd.exe",
        "javascript:alert(1)",
        "ftp://example.com/video.mp4",
        "not a url at all",
        "https://nodot",
    ],
)
def test_normalize_url_rejects_invalid(bad_url: str) -> None:
    with pytest.raises(InvalidURLError):
        normalize_url(bad_url)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.youtube.com/watch?v=abc", "YouTube"),
        ("https://youtu.be/abc", "YouTube"),
        ("https://vm.tiktok.com/ZM8abc/", "TikTok"),
        ("https://fb.watch/abc123/", "Facebook"),
        ("https://www.instagram.com/reel/xyz/", "Instagram"),
        ("https://x.com/user/status/123", "X / Twitter"),
        ("https://www.reddit.com/r/videos/comments/abc/", "Reddit"),
        ("https://soundcloud.com/artist/track", "SoundCloud"),
        ("https://cdn.example.org/videos/clip.mp4?token=1", "Direct Media"),
        ("https://obscure-blog.example.org/post/1", "obscure-blog.example.org"),
    ],
)
def test_detect_platform(url: str, expected: str) -> None:
    assert detect_platform(url) == expected


def test_is_direct_media_url() -> None:
    assert is_direct_media_url("https://example.com/video.mp4?sig=1")
    assert is_direct_media_url("https://example.com/stream/master.m3u8")
    assert not is_direct_media_url("https://example.com/watch?v=123")


def test_has_playlist_context() -> None:
    assert has_playlist_context("https://www.youtube.com/playlist?list=PL123") == (True, False)
    assert has_playlist_context("https://www.youtube.com/watch?v=abc&list=PL123") == (False, True)
    assert has_playlist_context("https://www.youtube.com/watch?v=abc") == (False, False)
    assert has_playlist_context("https://soundcloud.com/artist/sets/album") == (True, False)


def test_sanitize_filename_windows_safe() -> None:
    assert sanitize_filename('My <Video>: "Test"? | 1/2\\3*') == "My _Video__ _Test__ _ 1_2_3_"
    assert sanitize_filename("CON") == "_CON"
    assert sanitize_filename("nul.mp4") == "_nul.mp4"
    assert sanitize_filename("   ...   ") == "media"
    assert len(sanitize_filename("a" * 300, max_length=80)) <= 80


def test_load_urls_from_file(tmp_path: Path) -> None:
    batch_file = tmp_path / "links.txt"
    batch_file.write_text(
        "# Comment line\n"
        "\n"
        "https://youtu.be/aaa\n"
        "youtube.com/watch?v=bbb\n"
        "https://youtu.be/aaa\n",
        encoding="utf-8",
    )
    urls = load_urls_from_file(batch_file)
    assert urls == ["https://youtu.be/aaa", "https://youtube.com/watch?v=bbb"]


@pytest.mark.parametrize(
    ("url", "expected_mode"),
    [
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", DownloadMode.VIDEO),
        ("https://www.tiktok.com/@user/video/123", DownloadMode.VIDEO),
        ("https://www.dailymotion.com/video/x123456", DownloadMode.VIDEO),
        ("https://www.instagram.com/reel/xyz/", DownloadMode.VIDEO),
        ("https://music.youtube.com/watch?v=abc", DownloadMode.AUDIO),
        ("https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT", DownloadMode.AUDIO),
        ("https://soundcloud.com/artist/track", DownloadMode.AUDIO),
        ("https://artist.bandcamp.com/track/demo", DownloadMode.AUDIO),
        ("https://play.anghami.com/song/12345", DownloadMode.AUDIO),
        ("https://cdn.example.com/audio/podcast.mp3", DownloadMode.AUDIO),
    ],
)
def test_suggest_download_mode(url: str, expected_mode: DownloadMode) -> None:
    assert suggest_download_mode(url) == expected_mode


def test_format_seconds_timestamp() -> None:
    assert format_seconds_timestamp(0) == "00:00"
    assert format_seconds_timestamp(75) == "01:15"
    assert format_seconds_timestamp(3665) == "1:01:05"


def test_canonical_playlist_url_and_index_compression() -> None:
    assert (
        to_canonical_playlist_url("https://www.youtube.com/watch?v=SampleVid01&list=PLSampleList123")
        == "https://www.youtube.com/playlist?list=PLSampleList123"
    )
    # Radio/Mix playlists (RD...) should remain untouched
    mix_url = "https://www.youtube.com/watch?v=abc&list=RDabc123"
    assert to_canonical_playlist_url(mix_url) == mix_url
    assert indices_to_playlist_items([1, 2, 3, 5, 7, 8, 10]) == "1-3,5,7-8,10"
    assert indices_to_playlist_items([]) == ""
