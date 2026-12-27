"""Unit tests for omnidl.probe_service (100% synthetic data only)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnidl.errors import AuthenticationRequiredError, OmniDLError, UnavailableMediaError
from omnidl.fallback_extractor import FallbackMedia
from omnidl.models import MediaInfo
from omnidl.probe_service import (
    SilentYtdlpLogger,
    _resolve_playlist_sample_url,
    extract_output_paths,
    get_impersonate_target,
    has_curl_cffi,
    info_dict_to_media_info,
    probe_media,
    should_retry_with_impersonation,
    should_try_fallback_extractor,
)
from omnidl.spotify_resolver import SpotifyCollection, SpotifyTrack


def test_probe_helpers_logger_extract_paths_and_sample_url(tmp_path: Path) -> None:
    lg = SilentYtdlpLogger()
    lg.debug("d")
    lg.info("i")
    lg.warning("w1")
    lg.error("e1")
    assert lg.warnings == ["w1"]
    assert lg.errors == ["e1"]

    assert isinstance(has_curl_cffi(), bool)
    _ = get_impersonate_target()
    assert should_retry_with_impersonation(AuthenticationRequiredError("login")) is True
    assert should_try_fallback_extractor(UnavailableMediaError("missing")) is True

    # extract_output_paths deduplicates and handles nested entries
    f1 = tmp_path / "a.mp4"
    f2 = tmp_path / "b.mp4"
    f1.write_bytes(b"1")
    f2.write_bytes(b"2")
    info = {
        "requested_downloads": [{"filepath": str(f1)}, {"filepath": str(f1)}],
        "entries": [
            {"filepath": str(f2)},
            {"filepath": str(tmp_path / "nonexistent.mp4")},
            "ignored",
        ],
    }
    assert extract_output_paths(info) == [f1, f2]

    # _resolve_playlist_sample_url reconstructs bare YouTube video IDs cleanly
    assert (
        _resolve_playlist_sample_url("SampleVid01", "YouTube")
        == "https://www.youtube.com/watch?v=SampleVid01"
    )
    assert (
        _resolve_playlist_sample_url("https://example.com/v1", "YouTube")
        == "https://example.com/v1"
    )
    assert _resolve_playlist_sample_url("SampleVid01", "Vimeo") is None
    assert _resolve_playlist_sample_url(None, "YouTube") is None


def test_info_dict_to_media_info_filters_live_chat_and_builds_playlist() -> None:
    raw = {
        "_type": "playlist",
        "title": "Sample Course",
        "channel": "Sample Channel",
        "entries": [
            {"title": "Lesson 1", "duration": 120, "url": "SampleVid01"},
            {"title": "Lesson 2", "duration": 180, "webpage_url": "https://www.youtube.com/watch?v=SampleVid02"},
            "ignored",
        ],
        "subtitles": {"en": [], "live_chat": []},
        "automatic_captions": {"ar": [], "live_chat": []},
    }
    media = info_dict_to_media_info("https://www.youtube.com/playlist?list=PLSample123", raw)
    assert media.is_playlist is True
    assert media.playlist_count == 2
    assert media.duration_seconds == 300.0
    assert media.manual_subtitles == ["en"]
    assert media.auto_subtitles == ["ar"]


def test_probe_media_spotify_playlist_sampling_impersonation_and_fallbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Spotify collection probe (with warning_note & duration sum)
    sp_col = SpotifyCollection(
        kind="playlist",
        spotify_id="PLSample1",
        title="Sample Playlist",
        creator="Sample User",
        cover_url="https://example.com/cover.jpg",
        tracks=[
            SpotifyTrack(title="Song 1", artists=["Artist A"], duration_seconds=180.0),
            SpotifyTrack(title="Song 2", artists=["Artist B"], duration_seconds=200.0),
        ],
        truncated_limit_note="100 limit",
    )
    sp_info = probe_media(
        "https://open.spotify.com/playlist/PLSample1",
        import_ytdlp_fn=lambda: (_ for _ in ()).throw(AssertionError("should not import yt-dlp")),
        fetch_spotify_fn=lambda url, proxy=None: sp_col,
    )
    assert sp_info.platform == "Spotify"
    assert sp_info.is_playlist is True
    assert sp_info.duration_seconds == 380.0
    assert sp_info.warning_note == "100 limit"

    # Spotify probe error classifies cleanly
    with pytest.raises(OmniDLError):
        probe_media(
            "https://open.spotify.com/track/SampleBad",
            import_ytdlp_fn=lambda: None,
            fetch_spotify_fn=lambda url, proxy=None: (_ for _ in ()).throw(ValueError("not public")),
        )

    # 2. Playlist probe with bare 11-char YouTube ID triggers _maybe_sample_playlist cleanly
    sample_calls: list[str] = []

    class _PlaylistYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

        def __enter__(self) -> _PlaylistYDL:
            return self

        def __exit__(self, *a: object) -> None:
            pass

        def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
            sample_calls.append(url)
            if "playlist?list=" in url:
                return {
                    "_type": "playlist",
                    "title": "Sample List",
                    "entries": [{"title": "Ep 1", "duration": 90, "url": "SampleVid01"}],
                }
            return {
                "title": "Ep 1",
                "duration": 90,
                "formats": [
                    {"format_id": "137", "ext": "mp4", "height": 1080, "vcodec": "avc1", "acodec": "none"}
                ],
                "subtitles": {"en": []},
            }

    class _FakeYtDlp:
        YoutubeDL = _PlaylistYDL

    pl_media = probe_media(
        "https://www.youtube.com/playlist?list=PLSample123",
        import_ytdlp_fn=lambda: _FakeYtDlp,
        allow_playlist=True,
    )
    assert pl_media.is_playlist is True
    assert pl_media.video_heights == [1080]
    assert pl_media.sample_duration_seconds == 90
    assert "https://www.youtube.com/watch?v=SampleVid01" in sample_calls

    # 3. Impersonation retry succeeds after initial network failure
    attempts = {"n": 0}

    class _RetryYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

        def __enter__(self) -> _RetryYDL:
            return self

        def __exit__(self, *a: object) -> None:
            pass

        def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("HTTP Error 429: Too Many Requests")
            return {"title": "Recovered Video", "duration": 45}

    monkeypatch.setattr("omnidl.probe_service.get_impersonate_target", lambda: "chrome")
    rec_media = probe_media(
        "https://example.com/watch?v=SampleVid02",
        import_ytdlp_fn=lambda: type("M", (), {"YoutubeDL": _RetryYDL}),
    )
    assert rec_media.title == "Recovered Video"
    assert attempts["n"] == 2

    # 4. Early image-first probe returning None does NOT call probe_gallery_fn a second time in Tier-2a
    gal_calls = {"count": 0}

    def _null_gallery(url: str, **kw: Any) -> MediaInfo | None:
        gal_calls["count"] += 1
        return None

    class _AlwaysFailYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            pass

        def __enter__(self) -> _AlwaysFailYDL:
            return self

        def __exit__(self, *a: object) -> None:
            pass

        def extract_info(self, url: str, download: bool = False) -> None:
            return None

    monkeypatch.setattr("omnidl.probe_service.get_impersonate_target", lambda: None)
    fb_media = probe_media(
        "https://imgur.com/gallery/SampleAlbum99",
        import_ytdlp_fn=lambda: type("M", (), {"YoutubeDL": _AlwaysFailYDL}),
        probe_gallery_fn=_null_gallery,
        fetch_fallback_fn=lambda url, proxy=None: FallbackMedia(
            page_url=url,
            title="Fallback Page",
            thumbnail_url="https://example.com/thumb.jpg",
            candidates=["https://example.com/v.mp4"],
        ),
    )
    assert gal_calls["count"] == 1
    assert fb_media.extractor == "omnidl-fallback"

    # 5. Tier-2a gallery auth_required error propagates cleanly
    with pytest.raises(AuthenticationRequiredError, match="Stories login"):
        probe_media(
            "https://example.com/private/post",
            import_ytdlp_fn=lambda: type("M", (), {"YoutubeDL": _AlwaysFailYDL}),
            probe_gallery_fn=lambda url, **kw: (_ for _ in ()).throw(
                AuthenticationRequiredError("Stories login", category="auth_required")
            ),
        )
