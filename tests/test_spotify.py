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
    track_url = "https://open.spotify.com/track/SampleTrack0000000001?si=123"
    intl_pl = "https://open.spotify.com/intl-ar/playlist/SamplePlaylist00000001"
    assert is_spotify_url(track_url) is True
    assert detect_platform(track_url) == "Spotify"
    assert parse_spotify_url(track_url) == ("track", "SampleTrack0000000001")
    assert parse_spotify_url(intl_pl) == ("playlist", "SamplePlaylist00000001")
    assert has_playlist_context(intl_pl) == (True, False)


def test_parse_spotify_embed_html_track_and_playlist() -> None:
    track_payload = {
        "props": {
            "pageProps": {
                "state": {
                    "data": {
                        "entity": {
                            "name": "Midnight Horizon",
                            "duration": 200040,
                            "artists": [{"name": "Sample Artist"}],
                            "albumOfTrack": {"name": "Sample Album"},
                            "visualIdentity": {
                                "image": [
                                    {"url": "https://cdn.example.com/small.jpg", "maxWidth": 64},
                                    {"url": "https://cdn.example.com/large.jpg", "maxWidth": 640},
                                ]
                            },
                        }
                    }
                }
            }
        }
    }
    html = f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(track_payload)}</script></html>'
    col = parse_spotify_embed_html(html, "track", "SampleTrack0000000002")
    assert col is not None
    assert col.is_collection is False
    assert len(col.tracks) == 1
    assert col.tracks[0].title == "Midnight Horizon"
    assert col.tracks[0].artist_display == "Sample Artist"
    assert col.tracks[0].cover_url == "https://cdn.example.com/large.jpg"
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
    track = SpotifyTrack(title="Midnight Horizon", artists=["Sample Artist"], duration_seconds=200.0)
    candidates = [
        {
            "id": "bad1",
            "title": "Midnight Horizon 1 Hour Loop Slowed Reverb",
            "channel": "Random Loops",
            "duration": 3600,
        },
        {
            "id": "bad2",
            "title": "Vocal Coach Reaction to Midnight Horizon",
            "channel": "React Guy",
            "duration": 620,
        },
        {
            "id": "good1",
            "title": "Midnight Horizon",
            "channel": "Sample Artist - Topic",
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


def test_spotify_resolver_pagination_bearer_guard_oembed_and_scoring(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnidl.spotify_resolver import (
        _download_cover_bytes,
        _fetch_spotify_json_with_token,
        _paginate_spotify_playlist,
        _pick_largest_image,
        fetch_spotify_metadata,
        score_youtube_candidate,
    )

    # 1. Track helper properties & image picker edge cases
    no_artist = SpotifyTrack(title="Solo Piece")
    assert no_artist.artist_display == "Unknown Artist"
    assert no_artist.search_query == "Solo Piece official audio"
    assert no_artist.display_name == "Solo Piece"
    assert _pick_largest_image("not-a-list") is None
    assert _pick_largest_image([{"url": ""}, "bad", {"url": "https://example.com/c.jpg", "width": 300}]) == (
        "https://example.com/c.jpg"
    )
    assert parse_spotify_embed_html("<html>no next data</html>", "track", "ID1") is None
    assert (
        parse_spotify_embed_html('<script id="__NEXT_DATA__">{invalid json</script>', "track", "ID1")
        is None
    )

    # 2. Bearer token host guard blocks non-Spotify API URLs
    with pytest.raises(ValueError, match="Refusing to send Spotify Bearer token"):
        _fetch_spotify_json_with_token("https://evil.example.com/steal", "secret_tok")

    # 3. Exact 100-track playlist (total_track_count == 100) skips pagination & has NO false warning
    exact_100 = SpotifyCollection(
        kind="playlist",
        spotify_id="PLExact100",
        title="Exact 100",
        tracks=[SpotifyTrack(title=f"Track {i}") for i in range(1, 101)],
        total_track_count=100,
    )
    _paginate_spotify_playlist(exact_100, access_token=None)
    assert exact_100.truncated_limit_note is None

    # 4. Missing token on >100 playlist sets 100-track note cleanly
    big_no_tok = SpotifyCollection(
        kind="playlist",
        spotify_id="PLBig1",
        title="Big Mix",
        tracks=[SpotifyTrack(title=f"Track {i}") for i in range(1, 101)],
        total_track_count=150,
    )
    monkeypatch.setattr(
        "omnidl.spotify_resolver._http_get_text",
        lambda url, proxy=None, timeout=15.0: (_ for _ in ()).throw(OSError("offline")),
    )
    _paginate_spotify_playlist(big_no_tok, access_token=None)
    assert big_no_tok.truncated_limit_note is not None
    assert "first 100 tracks" in big_no_tok.truncated_limit_note

    # 5. Pagination: token fetch -> /items fails -> /tracks succeeds -> rejects untrusted next URL
    big_ok = SpotifyCollection(
        kind="playlist",
        spotify_id="PLBig2",
        title="Big Mix 2",
        cover_url="https://example.com/pl.jpg",
        tracks=[SpotifyTrack(title=f"Track {i}") for i in range(1, 101)],
        total_track_count=102,
    )
    monkeypatch.setattr(
        "omnidl.spotify_resolver._http_get_text",
        lambda url, proxy=None, timeout=15.0: (url, json.dumps({"accessToken": "tok_sample"})),
    )

    api_calls: list[str] = []

    def _fake_api(url: str, token: str, proxy=None, timeout=15.0) -> dict[str, Any]:
        api_calls.append(url)
        if "/items?" in url:
            raise OSError("404 legacy")
        return {
            "total": 102,
            "items": [
                {
                    "track": {
                        "id": "t101",
                        "name": "Track 101",
                        "artists": [{"name": "Sample Artist"}],
                        "album": {
                            "name": "Sample Album",
                            "images": [{"url": "https://example.com/a101.jpg", "width": 640}],
                        },
                        "duration_ms": 200000,
                    }
                },
                {"track": None},
            ],
            "next": "https://evil.example.com/should-be-ignored",
        }

    monkeypatch.setattr("omnidl.spotify_resolver._fetch_spotify_json_with_token", _fake_api)
    _paginate_spotify_playlist(big_ok, access_token=None)
    assert len(api_calls) == 2
    assert len(big_ok.tracks) == 101
    assert big_ok.tracks[-1].title == "Track 101"
    assert big_ok.truncated_limit_note == "Loaded 101 of 102 Spotify tracks."

    # 6. fetch_spotify_metadata: spotify.link redirect + oEmbed fallback + unsupported error
    def _fake_get(url: str, proxy=None, timeout=15.0) -> tuple[str, str]:
        if "spotify.link" in url:
            return "https://open.spotify.com/track/SampleTrack99", ""
        if "/embed/" in url:
            return url, "<html>no next data</html>"
        if "/oembed" in url:
            return url, json.dumps(
                {"title": "Sample Track Title", "thumbnail_url": "https://example.com/t.jpg"}
            )
        return "https://example.com/not-spotify", ""

    monkeypatch.setattr("omnidl.spotify_resolver._http_get_text", _fake_get)
    col = fetch_spotify_metadata("https://spotify.link/SampleShort")
    assert col.kind == "track"
    assert col.title == "Sample Track Title"
    assert col.tracks[0].cover_url == "https://example.com/t.jpg"

    with pytest.raises(ValueError, match="Unsupported Spotify URL"):
        fetch_spotify_metadata("https://example.com/not-spotify")

    # 7. Scoring edge cases & cover download helper
    tr = SpotifyTrack(title="Desert Wind Melody", artists=["Sample Artist"], duration_seconds=200.0)
    s_good = score_youtube_candidate(
        tr, {"title": "Desert Wind Official Audio", "channel": "Sample Artist VEVO", "duration": 210}
    )
    s_mid = score_youtube_candidate(
        tr, {"title": "Wind Melody Live", "channel": "Random", "duration": 250}
    )
    assert s_good > s_mid
    assert select_best_youtube_url(tr, []) is None
    assert select_best_youtube_url(tr, [{"webpage_url": "https://www.youtube.com/watch?v=Sample0"}]) is None
    assert select_best_youtube_url(
        tr,
        [{"title": "Desert Wind Melody", "webpage_url": "https://www.youtube.com/watch?v=Sample1"}],
    ) == ("https://www.youtube.com/watch?v=Sample1")

    assert _download_cover_bytes(None) is None

    class _FakeResp:
        def read(self, n: int = -1) -> bytes:
            return b"\x89PNG-sample"

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *a: object) -> None:
            pass

    class _FakeOpener:
        def open(self, req: Any, timeout: float = 15.0) -> _FakeResp:
            return _FakeResp()

    monkeypatch.setattr("omnidl.spotify_resolver.build_ssl_opener", lambda proxy=None: _FakeOpener())
    assert _download_cover_bytes("https://example.com/c.png") == b"\x89PNG-sample"


def test_apply_spotify_tags_all_four_audio_formats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    import types

    from omnidl.spotify_resolver import apply_spotify_tags

    track = SpotifyTrack(
        title="Sample Song",
        artists=["Artist One", "Artist Two"],
        album="Sample Album",
        track_number=3,
    )

    # Missing file & unsupported extension return False cleanly
    assert apply_spotify_tags(tmp_path / "missing.mp3", track) is False
    wav_file = tmp_path / "sample.wav"
    wav_file.write_bytes(b"RIFF")
    assert apply_spotify_tags(wav_file, track) is False

    # Fake mutagen submodules to test MP3, M4A, FLAC, and OPUS tag & cover art paths cleanly
    saved_records: dict[str, Any] = {}

    class _FakeID3Error(Exception):
        pass

    class _FakeID3:
        def __init__(self, path: str | None = None) -> None:
            self.frames: dict[str, Any] = {}
            if path is not None:
                raise _FakeID3Error("no header yet")

        def setall(self, key: str, vals: list[Any]) -> None:
            self.frames[key] = vals

        def save(self, path: str) -> None:
            saved_records["mp3"] = dict(self.frames)

    class _FakeFrame:
        def __init__(self, **kw: Any) -> None:
            self.kw = kw

    fake_id3_mod = types.SimpleNamespace(
        ID3=_FakeID3,
        error=_FakeID3Error,
        TIT2=_FakeFrame,
        TPE1=_FakeFrame,
        TALB=_FakeFrame,
        TRCK=_FakeFrame,
        APIC=_FakeFrame,
    )

    class _FakeMP4(dict):
        def __init__(self, path: str) -> None:
            super().__init__()

        def save(self) -> None:
            saved_records["m4a"] = dict(self)

    class _FakeMP4Cover:
        FORMAT_PNG = 14
        FORMAT_JPEG = 13

        def __init__(self, data: bytes, imageformat: int) -> None:
            self.data = data
            self.imageformat = imageformat

    fake_mp4_mod = types.SimpleNamespace(MP4=_FakeMP4, MP4Cover=_FakeMP4Cover)

    class _FakePicture:
        type = 0
        mime = ""
        data = b""

        def write(self) -> bytes:
            return b"PIC:" + self.data

    class _FakeFLAC(dict):
        def __init__(self, path: str) -> None:
            super().__init__()
            self.pictures: list[Any] = []

        def clear_pictures(self) -> None:
            self.pictures.clear()

        def add_picture(self, pic: Any) -> None:
            self.pictures.append(pic)

        def save(self) -> None:
            saved_records["flac"] = (dict(self), list(self.pictures))

    fake_flac_mod = types.SimpleNamespace(FLAC=_FakeFLAC, Picture=_FakePicture)

    class _FakeOggOpus(dict):
        def __init__(self, path: str) -> None:
            super().__init__()

        def save(self) -> None:
            saved_records["opus"] = dict(self)

    fake_opus_mod = types.SimpleNamespace(OggOpus=_FakeOggOpus)

    monkeypatch.setitem(sys.modules, "mutagen.id3", fake_id3_mod)  # type: ignore[arg-type]
    monkeypatch.setitem(sys.modules, "mutagen.mp4", fake_mp4_mod)  # type: ignore[arg-type]
    monkeypatch.setitem(sys.modules, "mutagen.flac", fake_flac_mod)  # type: ignore[arg-type]
    monkeypatch.setitem(sys.modules, "mutagen.oggopus", fake_opus_mod)  # type: ignore[arg-type]

    for ext, cover in (
        (".mp3", b"\x89PNG-cover"),
        (".m4a", b"\xff\xd8\xff-jpg"),
        (".flac", b"\x89PNG-cover"),
        (".opus", b"\xff\xd8\xff-jpg"),
    ):
        f = tmp_path / f"sample{ext}"
        f.write_bytes(b"audio-bytes")
        assert apply_spotify_tags(f, track, cover_bytes=cover) is True

    assert "APIC" in saved_records["mp3"]
    assert saved_records["m4a"]["\xa9nam"] == ["Sample Song"]
    assert len(saved_records["flac"][1]) == 1
    assert "metadata_block_picture" in saved_records["opus"]

    # write_metadata=False writes ONLY cover art without overwriting text tags
    saved_records.clear()
    mp3_cover_only = tmp_path / "cover_only.mp3"
    mp3_cover_only.write_bytes(b"audio-bytes")
    assert apply_spotify_tags(
        mp3_cover_only, track, cover_bytes=b"\x89PNG-cover", write_metadata=False
    ) is True
    assert "APIC" in saved_records["mp3"]
    assert "TIT2" not in saved_records["mp3"]


def test_spotify_matching_title_gate_radio_edit_and_truncated_warning(tmp_path: Path) -> None:
    from omnidl.models import DownloadMode, DownloadRequest, DownloadResult
    from omnidl.spotify_pipeline import run_spotify_download
    from omnidl.spotify_resolver import SpotifyCollection, SpotifyTrack, select_best_youtube_url

    track = SpotifyTrack(
        title="Midnight Echo (Radio Edit)",
        artists=["Sample Artist"],
        duration_seconds=200.0,
    )

    # 1. Unrelated video with exact same duration & different song by same artist on Topic channel MUST be rejected
    bad_entries = [
        {
            "id": "WrongVid001",
            "title": "Cooking Pasta in Three Minutes",
            "channel": "Random Channel",
            "duration": 200,
        },
        {
            "id": "WrongSong02",
            "title": "Sample Artist - Totally Different Track",
            "channel": "Sample Artist - Topic",
            "duration": 201,
        },
    ]
    assert select_best_youtube_url(track, bad_entries) is None

    # 2. Exact 'Radio Edit' version beats generic version when both exist
    mixed_entries = [
        {
            "id": "GenericVer1",
            "title": "Sample Artist - Midnight Echo (Official Audio)",
            "channel": "Sample Artist - Topic",
            "duration": 235,
        },
        {
            "id": "RadioEdit01",
            "title": "Sample Artist - Midnight Echo (Radio Edit)",
            "channel": "Sample Artist - Topic",
            "duration": 200,
        },
    ]
    assert select_best_youtube_url(track, mixed_entries) == "https://www.youtube.com/watch?v=RadioEdit01"

    # 3. Fallback still accepts generic title when Spotify has extra '(Remastered 2020)' suffix
    remaster_track = SpotifyTrack(
        title="Midnight Echo (Remastered 2020)",
        artists=["Sample Artist"],
        duration_seconds=235.0,
    )
    assert (
        select_best_youtube_url(remaster_track, [mixed_entries[0]])
        == "https://www.youtube.com/watch?v=GenericVer1"
    )

    # 4. Cross-script Arabic title transliterated to Latin on YouTube is accepted when artist & duration match
    ar_track = SpotifyTrack(
        title="أغنية تجريبية",
        artists=["Sample Singer"],
        duration_seconds=210.0,
    )
    latin_cand = [
        {
            "id": "ArTranslit1",
            "title": "Sample Singer - Oghneya Tagrebeya (Official Audio)",
            "channel": "Sample Singer - Topic",
            "duration": 212,
        }
    ]
    assert select_best_youtube_url(ar_track, latin_cand) == "https://www.youtube.com/watch?v=ArTranslit1"

    # 5. Truncated playlist note propagates into DownloadResult.warning_message
    coll = SpotifyCollection(
        kind="playlist",
        spotify_id="SamplePl123",
        title="Big Sample Playlist",
        tracks=[remaster_track],
        total_track_count=150,
        truncated_limit_note="Only the first 100 tracks were extracted.",
    )
    saved_mp3 = tmp_path / "Sample Artist - Midnight Echo.mp3"
    saved_mp3.write_bytes(b"mp3")

    class _FakeYdl:
        def __init__(self, _opts: object) -> None:
            pass

        def __enter__(self) -> _FakeYdl:
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def extract_info(self, _q: str, download: bool = False) -> dict[str, object]:
            return {"entries": [mixed_entries[0]]}

    fake_ytdlp = type("_Mod", (), {"YoutubeDL": _FakeYdl})
    res = run_spotify_download(
        yt_dlp=fake_ytdlp,
        url="https://open.spotify.com/playlist/SamplePl123",
        request=DownloadRequest(
            url="https://open.spotify.com/playlist/SamplePl123",
            mode=DownloadMode.AUDIO,
            output_dir=tmp_path,
            embed_metadata=False,
            embed_thumbnail=False,
        ),
        ffmpeg_info=None,  # type: ignore[arg-type]
        on_progress=lambda _ev: None,
        cancel_event=None,
        started=0.0,
        fetch_metadata_fn=lambda _u, proxy=None: coll,
        run_ytdlp_fn=lambda **kw: DownloadResult(
            success=True,
            url=kw["url"],
            mode=DownloadMode.AUDIO,
            output_files=[saved_mp3],
        ),
        failure_result_fn=lambda *a: DownloadResult(success=False, url="", mode=DownloadMode.AUDIO),
    )
    assert res.success is True
    assert res.warning_message is not None
    assert "first 100 tracks" in res.warning_message


def test_spotify_real_mutagen_mp3_id3v23_cover_art_and_stopword_gate(tmp_path: Path) -> None:
    import io

    from mutagen.id3 import ID3
    from PIL import Image

    from omnidl.spotify_resolver import (
        SpotifyTrack,
        _normalize_cover_image,
        apply_spotify_tags,
        select_best_youtube_url,
    )

    # 1. Real Mutagen MP3 round-trip: ID3v2.3 + empty APIC desc + WebP->JPEG conversion
    mp3_path = tmp_path / "real_sample.mp3"
    # Minimal valid MPEG1 Layer 3 128kbps 44.1kHz frames so mutagen writes real ID3 header
    mp3_frame = b"\xff\xfb\x90\x00" + (b"\x00" * 413)
    mp3_path.write_bytes(mp3_frame * 4)

    webp_buf = io.BytesIO()
    Image.new("RGB", (64, 64), (40, 90, 200)).save(webp_buf, format="WEBP")
    webp_bytes = webp_buf.getvalue()

    real_track = SpotifyTrack(
        title="أغنية تجريبية - Sample Track",
        artists=["Sample Artist"],
        album="Sample Album",
        track_number=3,
    )
    assert apply_spotify_tags(mp3_path, real_track, cover_bytes=webp_bytes) is True

    tags = ID3(str(mp3_path))
    assert tags.version == (2, 3, 0)
    assert tags["TIT2"].text == ["أغنية تجريبية - Sample Track"]
    assert tags["TPE1"].text == ["Sample Artist"]
    assert tags["TALB"].text == ["Sample Album"]
    assert tags["TRCK"].text == ["3"]
    apics = tags.getall("APIC")
    assert len(apics) == 1
    assert apics[0].type == 3
    assert apics[0].desc == ""
    assert apics[0].mime == "image/jpeg"
    assert apics[0].data.startswith(b"\xff\xd8\xff")

    # Invalid HTML bytes must NOT be written as fake JPEG cover art
    assert _normalize_cover_image(b"<html>403 Forbidden</html>") is None

    # 2. Stopword & substring collisions by same artist + same duration MUST be rejected
    sw_track = SpotifyTrack(
        title="The Night Sky",
        artists=["Sample Artist"],
        duration_seconds=210.0,
    )
    wrong_same_stopword = [
        {
            "id": "WrongSw0001",
            "title": "Sample Artist - The Ocean Breeze (Official Audio)",
            "channel": "Sample Artist - Topic",
            "duration": 210,
        }
    ]
    assert select_best_youtube_url(sw_track, wrong_same_stopword) is None

    you_track = SpotifyTrack(
        title="Wait for You",
        artists=["Sample Artist"],
        duration_seconds=195.0,
    )
    wrong_you = [
        {
            "id": "WrongYou001",
            "title": "Sample Artist - Dance with You (Official Audio)",
            "channel": "Sample Artist - Topic",
            "duration": 195,
        }
    ]
    assert select_best_youtube_url(you_track, wrong_you) is None

    # Substring false match ("Art" inside "Party") must be rejected
    art_track = SpotifyTrack(title="Art", artists=["Sample Artist"], duration_seconds=180.0)
    assert (
        select_best_youtube_url(
            art_track,
            [
                {
                    "id": "Party000001",
                    "title": "Sample Artist - Party Time",
                    "channel": "Sample Artist - Topic",
                    "duration": 180,
                }
            ],
        )
        is None
    )

    # All-stopword song title ("You and Me") matches itself but rejects unrelated "Wait for You"
    all_sw = SpotifyTrack(title="You and Me", artists=["Sample Artist"], duration_seconds=200.0)
    assert select_best_youtube_url(all_sw, wrong_you) is None
    assert (
        select_best_youtube_url(
            all_sw,
            [
                {
                    "id": "YouAndMe001",
                    "title": "Sample Artist - You and Me (Official Audio)",
                    "channel": "Sample Artist - Topic",
                    "duration": 200,
                }
            ],
        )
        == "https://www.youtube.com/watch?v=YouAndMe001"
    )



