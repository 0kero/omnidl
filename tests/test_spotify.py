"""Tests for Spotify metadata resolution, YouTube audio matching, and playlist range selection."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnidl.engine import DownloadEngine
from omnidl.models import AudioFormat, DownloadMode, DownloadRequest
from omnidl.spotify_resolver import (
    SpotifyCollection,
    SpotifyTrack,
    is_spotify_url,
    parse_spotify_embed_html,
    parse_spotify_url,
    select_best_youtube_url,
)
from omnidl.url_utils import detect_platform, has_playlist_context, parse_playlist_items


def test_spotify_url_parsing_and_platform_detection() -> None:
    track_url = "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT?si=123"
    intl_pl = "https://open.spotify.com/intl-ar/playlist/37i9dQZF1DXcBWIGoYBM5M"
    assert is_spotify_url(track_url) is True
    assert detect_platform(track_url) == "Spotify"
    assert parse_spotify_url(track_url) == ("track", "4cOdK2wGLETKBW3PvgPWqT")
    assert parse_spotify_url(intl_pl) == ("playlist", "37i9dQZF1DXcBWIGoYBM5M")
    assert has_playlist_context(intl_pl) == (True, False)


def test_parse_spotify_embed_html_track_and_playlist() -> None:
    track_payload = {
        "props": {
            "pageProps": {
                "state": {
                    "data": {
                        "entity": {
                            "name": "Blinding Lights",
                            "duration": 200040,
                            "artists": [{"name": "The Weeknd"}],
                            "albumOfTrack": {"name": "After Hours"},
                            "visualIdentity": {
                                "image": [
                                    {"url": "https://i.scdn.co/small.jpg", "maxWidth": 64},
                                    {"url": "https://i.scdn.co/large.jpg", "maxWidth": 640},
                                ]
                            },
                        }
                    }
                }
            }
        }
    }
    html = f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(track_payload)}</script></html>'
    col = parse_spotify_embed_html(html, "track", "0VjIjW4GlUZAMYd2vXMi3b")
    assert col is not None
    assert col.is_collection is False
    assert len(col.tracks) == 1
    assert col.tracks[0].title == "Blinding Lights"
    assert col.tracks[0].artist_display == "The Weeknd"
    assert col.tracks[0].cover_url == "https://i.scdn.co/large.jpg"
    assert col.tracks[0].duration_seconds == pytest.approx(200.04)

    pl_payload = {
        "props": {
            "pageProps": {
                "state": {
                    "data": {
                        "entity": {
                            "name": "Workout Hits",
                            "subtitle": "Spotify",
                            "trackList": [
                                {"title": "Song A", "subtitle": "Artist 1", "duration": 180000, "uri": "spotify:track:a"},
                                {"title": "Song B", "subtitle": "Artist 2", "duration": 210000, "uri": "spotify:track:b"},
                                {"title": "Song C", "subtitle": "Artist 3", "duration": 195000, "uri": "spotify:track:c"},
                            ],
                        }
                    }
                }
            }
        }
    }
    pl_html = f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(pl_payload)}</script></html>'
    pl = parse_spotify_embed_html(pl_html, "playlist", "PL123")
    assert pl is not None
    assert pl.is_collection is True
    assert len(pl.tracks) == 3
    assert pl.tracks[1].title == "Song B"


def test_youtube_matcher_prefers_official_duration_match() -> None:
    track = SpotifyTrack(title="Blinding Lights", artists=["The Weeknd"], duration_seconds=200.0)
    candidates = [
        {
            "id": "bad1",
            "title": "Blinding Lights 1 Hour Loop Slowed Reverb",
            "channel": "Random Loops",
            "duration": 3600,
        },
        {
            "id": "bad2",
            "title": "Vocal Coach Reaction to Blinding Lights",
            "channel": "React Guy",
            "duration": 620,
        },
        {
            "id": "good1",
            "title": "Blinding Lights",
            "channel": "The Weeknd - Topic",
            "duration": 201,
        },
    ]
    assert select_best_youtube_url(track, candidates) == "https://www.youtube.com/watch?v=good1"


def test_parse_playlist_items_ranges_and_validation() -> None:
    assert parse_playlist_items("1-3, 5, 7-8") == [1, 2, 3, 5, 7, 8]
    assert parse_playlist_items("1-10", max_items=4) == [1, 2, 3, 4]
    assert parse_playlist_items("") == []
    with pytest.raises(ValueError):
        parse_playlist_items("5-2")
    with pytest.raises(ValueError):
        parse_playlist_items("abc")


def test_engine_spotify_playlist_range_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    downloaded_urls: list[str] = []

    class _FakeYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

        def __enter__(self) -> _FakeYDL:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_info(self, url: str, download: bool = True) -> dict[str, Any]:
            if not download and url.startswith("ytsearch5:"):
                return {
                    "entries": [
                        {
                            "id": "yt_match_" + url.split()[-3],
                            "title": url,
                            "channel": "Official - Topic",
                            "duration": 180,
                        }
                    ]
                }
            downloaded_urls.append(url)
            out_file = tmp_path / f"track_{len(downloaded_urls)}.mp3"
            out_file.write_bytes(b"ID3...")
            return {"title": "Matched Track", "requested_downloads": [{"filepath": str(out_file)}]}

    class _FakeYtDlp:
        YoutubeDL = _FakeYDL

    collection = SpotifyCollection(
        kind="playlist",
        spotify_id="PL999",
        title="My Mix",
        tracks=[
            SpotifyTrack(title="First", artists=["A"], duration_seconds=180),
            SpotifyTrack(title="Second", artists=["B"], duration_seconds=180),
            SpotifyTrack(title="Third", artists=["C"], duration_seconds=180),
        ],
    )

    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlp)
    monkeypatch.setattr("omnidl.engine.fetch_spotify_metadata", lambda url, proxy=None: collection)
    monkeypatch.setattr("omnidl.engine.apply_spotify_tags", lambda *a, **kw: True)

    res = engine.download(
        DownloadRequest(
            url="https://open.spotify.com/playlist/PL999",
            mode=DownloadMode.AUDIO,
            audio_format=AudioFormat.MP3,
            output_dir=tmp_path,
            allow_playlist=True,
            playlist_items="2-3",
        )
    )
    assert res.success is True
    assert res.platform == "Spotify"
    assert res.extractor_used == "omnidl-spotify+youtube"
    assert len(res.output_files) == 2
    assert len(downloaded_urls) == 2


def test_engine_spotify_preserves_real_download_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _MatchThenFailYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

        def __enter__(self) -> _MatchThenFailYDL:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_info(self, url: str, download: bool = True) -> dict[str, Any]:
            if not download and url.startswith("ytsearch5:"):
                return {"entries": [{"id": "abc", "title": "Song", "duration": 180}]}
            raise RuntimeError("HTTP Error 429: Too Many Requests")

    class _FakeYtDlp:
        YoutubeDL = _MatchThenFailYDL

    collection = SpotifyCollection(
        kind="track",
        spotify_id="TRK1",
        title="Artist - Song",
        tracks=[SpotifyTrack(title="Song", artists=["Artist"], duration_seconds=180)],
    )
    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlp)
    monkeypatch.setattr("omnidl.engine.fetch_spotify_metadata", lambda url, proxy=None: collection)

    res = engine.download(
        DownloadRequest(url="https://open.spotify.com/track/TRK1", output_dir=tmp_path)
    )
    assert res.success is False
    assert res.error_category == "rate_limited"
    assert "429" in (res.error_message or "")
