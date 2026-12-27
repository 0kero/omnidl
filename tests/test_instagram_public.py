"""Dedicated unit tests for omnidl.instagram_public (100% synthetic data only)."""

from __future__ import annotations

import json
import sys
import types
from typing import Any

import pytest

from omnidl.instagram_public import (
    _fetch_embed_captioned_fallback,
    _fetch_polaris_logged_out_graphql,
    extract_instagram_post_shortcode,
    fetch_instagram_public_album,
    is_instagram_story_url,
    parse_instagram_polaris_media,
    shortcode_to_media_id,
)


def test_url_detectors_and_shortcode_conversion() -> None:
    assert extract_instagram_post_shortcode("https://www.instagram.com/p/SamplePost12/") == "SamplePost12"
    assert extract_instagram_post_shortcode("https://instagram.com/tv/SampleTV999/") == "SampleTV999"
    assert extract_instagram_post_shortcode("https://instagr.am/p/SamplePost12") == "SamplePost12"
    assert extract_instagram_post_shortcode("https://www.instagram.com/reel/SampleReel1/") is None
    assert extract_instagram_post_shortcode("https://example.com/p/SamplePost12/") is None

    assert is_instagram_story_url("https://www.instagram.com/stories/sample_creator/") is True
    assert is_instagram_story_url("https://instagram.com/stories/sample_creator/1234567890/") is True
    assert is_instagram_story_url("https://www.instagram.com/stories/highlights/987654321/") is True
    assert is_instagram_story_url("https://www.instagram.com/p/SamplePost12/") is False
    assert is_instagram_story_url("https://example.com/stories/sample_creator/") is False

    assert shortcode_to_media_id("B") == "1"
    assert shortcode_to_media_id("B" + "A" * 28) == "1"
    assert shortcode_to_media_id("") is None
    assert shortcode_to_media_id("bad!char") is None


def test_parse_instagram_polaris_media_variants() -> None:
    # 1. Sidecar GraphQL format with video + photo + edge_media_to_caption
    sidecar_payload = {
        "data": {
            "xdt_shortcode_media": {
                "owner": {"username": "sample_artist"},
                "edge_media_to_caption": {
                    "edges": [{"node": {"text": "Studio Session #music #live\nSecond line"}}]
                },
                "edge_sidecar_to_children": {
                    "edges": [
                        {
                            "node": {
                                "is_video": True,
                                "video_url": "https://example.com/clip1.mp4",
                                "dimensions": {"width": 1080, "height": 1920},
                            }
                        },
                        {
                            "node": {
                                "is_video": False,
                                "display_url": "https://example.com/still2.jpg",
                                "dimensions": {"width": 1080, "height": 1350},
                            }
                        },
                    ]
                },
            }
        }
    }
    album = parse_instagram_polaris_media(sidecar_payload, shortcode="SampleSide1")
    assert album is not None
    assert album.title == "sample_artist - Studio Session"
    assert album.uploader == "sample_artist"
    assert len(album.slides) == 2
    assert album.slides[0].is_video is True
    assert album.slides[0].url == "https://example.com/clip1.mp4"
    assert (album.slides[0].width, album.slides[0].height) == (1080, 1920)
    assert album.slides[1].is_video is False
    assert album.slides[1].url == "https://example.com/still2.jpg"

    # 2. Single video using video_versions candidate picker (largest area wins)
    video_versions_payload = {
        "media_type": 2,
        "video_versions": [
            {"url": "https://example.com/v_low.mp4", "width": 480, "height": 640},
            {"url": "https://example.com/v_hd.mp4", "width": 1080, "height": 1920},
            {"url": "not-http", "width": 9999, "height": 9999},
            "ignored-non-dict",
        ],
    }
    vid_album = parse_instagram_polaris_media(video_versions_payload, shortcode="SampleVid2")
    assert vid_album is not None
    assert vid_album.title == "Instagram Post"
    assert vid_album.slides[0].url == "https://example.com/v_hd.mp4"
    assert vid_album.slides[0].is_video is True

    # 3. Caption-only and username-only title fallbacks
    cap_only = parse_instagram_polaris_media(
        {"caption": {"text": "#onlyhashtag"}, "display_url": "https://example.com/p.jpg"}
    )
    assert cap_only is not None and cap_only.title == "#onlyhashtag"

    user_only = parse_instagram_polaris_media(
        {"owner": {"username": "sample_user"}, "display_url": "https://example.com/p.jpg"}
    )
    assert user_only is not None and user_only.title == "sample_user — Instagram Post"

    # 4. Malformed / empty payloads return None
    assert parse_instagram_polaris_media({"data": {"shortcode_media": "invalid"}}) is None
    assert parse_instagram_polaris_media({"owner": {"username": "empty_post"}}) is None


def test_fetch_polaris_logged_out_graphql_closes_session_and_handles_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: dict[str, Any] = {"entered": False, "exited": False, "csrf_sent": None}

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
            self.status_code = status_code
            self.content = json.dumps(payload).encode("utf-8")

    class _FakeSession:
        def __init__(self, impersonate: str = "chrome") -> None:
            self.cookies = {"csrftoken": "sample_csrf_token"}

        def __enter__(self) -> _FakeSession:
            events["entered"] = True
            return self

        def __exit__(self, *args: object) -> None:
            events["exited"] = True

        def get(self, url: str, **kw: Any) -> _FakeResp:
            return _FakeResp(200, {})

        def post(self, url: str, headers: dict[str, str], **kw: Any) -> _FakeResp:
            events["csrf_sent"] = headers.get("X-CSRFToken")
            return _FakeResp(events.get("status", 200), {"data": {"ok": True}})

    fake_requests = types.SimpleNamespace(Session=_FakeSession)
    fake_curl_cffi = types.SimpleNamespace(requests=fake_requests)
    monkeypatch.setitem(sys.modules, "curl_cffi", fake_curl_cffi)
    monkeypatch.setitem(sys.modules, "curl_cffi.requests", fake_requests)

    parsed = _fetch_polaris_logged_out_graphql("SamplePost12", "123456")
    assert parsed == {"data": {"ok": True}}
    assert events["entered"] is True
    assert events["exited"] is True
    assert events["csrf_sent"] == "sample_csrf_token"

    # Non-200 status returns None cleanly
    events["status"] = 429
    assert _fetch_polaris_logged_out_graphql("SamplePost12", "123456") is None


def test_fetch_embed_captioned_fallback_and_end_to_end_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    embedded_obj = {
        "gql_data": {
            "shortcode_media": {
                "owner": {"username": "sample_embed_user"},
                "display_url": "https://example.com/embed_photo.jpg",
                "dimensions": {"width": 1080, "height": 1080},
            }
        }
    }
    js_escaped = json.dumps(json.dumps(embedded_obj))
    html_bytes = f"<html><script>window.__data = {js_escaped};</script></html>".encode()

    class _FakeResp:
        def read(self, n: int = -1) -> bytes:
            return html_bytes

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            pass

    calls: list[str] = []

    class _FakeOpener:
        def open(self, req: Any, timeout: float = 15.0) -> _FakeResp:
            calls.append(req.full_url)
            if "captioned" in req.full_url:
                raise OSError("temporary error")
            return _FakeResp()

    monkeypatch.setattr("omnidl.instagram_public.build_ssl_opener", lambda proxy=None: _FakeOpener())

    album = _fetch_embed_captioned_fallback("SamplePost12")
    assert album is not None
    assert album.uploader == "sample_embed_user"
    assert album.slides[0].url == "https://example.com/embed_photo.jpg"
    assert len(calls) == 2

    # fetch_instagram_public_album falls back to embed when GraphQL returns None
    monkeypatch.setattr(
        "omnidl.instagram_public._fetch_polaris_logged_out_graphql",
        lambda *a, **kw: None,
    )
    res_album = fetch_instagram_public_album("https://www.instagram.com/p/SamplePost12/")
    assert res_album is not None
    assert res_album.slides[0].url == "https://example.com/embed_photo.jpg"

    # Private (>20 char) shortcode is skipped cleanly for anonymous fetch
    assert fetch_instagram_public_album(f"https://www.instagram.com/p/{'A' * 35}/") is None
