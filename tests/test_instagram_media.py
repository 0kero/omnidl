"""Tests for best-effort Instagram photo & carousel/album extraction."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnidl.engine import DownloadEngine
from omnidl.instagram_media import (
    InstagramAlbum,
    extract_images_from_instagram_html,
    extract_images_from_instagram_json,
    extract_instagram_shortcode,
    is_instagram_post_url,
)
from omnidl.models import DownloadMode, DownloadRequest


def test_instagram_url_and_shortcode_detection() -> None:
    url = "https://www.instagram.com/p/SamplePost12345/"
    assert is_instagram_post_url(url) is True
    assert extract_instagram_shortcode(url) == "SamplePost12345"
    assert is_instagram_post_url("https://youtu.be/abc") is False


def test_extract_images_from_graphql_carousel_json() -> None:
    payload = {
        "graphql": {
            "shortcode_media": {
                "owner": {"username": "example_creator"},
                "edge_sidecar_to_children": {
                    "edges": [
                        {"node": {"is_video": False, "display_url": "https://scontent.cdninstagram.com/v/photo1.jpg"}},
                        {"node": {"is_video": False, "display_url": "https://scontent.cdninstagram.com/v/photo2.jpg"}},
                        {"node": {"is_video": True, "display_url": "https://scontent.cdninstagram.com/v/vid_thumb.jpg"}},
                    ]
                },
            }
        }
    }
    title, imgs = extract_images_from_instagram_json(payload)
    assert title == "instagram_example_creator"
    assert imgs == [
        "https://scontent.cdninstagram.com/v/photo1.jpg",
        "https://scontent.cdninstagram.com/v/photo2.jpg",
    ]


def test_extract_images_from_instagram_html_filters_avatars() -> None:
    html = """
    <html><head>
      <meta property="og:title" content="Example Creator on Instagram" />
      <script type="application/ld+json">
        {"@type": "ImageObject", "image": [
          "https://scontent.cdninstagram.com/s150x150/avatar.jpg",
          "https://scontent.cdninstagram.com/hd/slide1.jpg",
          "https://scontent.cdninstagram.com/hd/slide2.jpg"
        ]}
      </script>
    </head><body></body></html>
    """
    album = extract_images_from_instagram_html(html, "ABC123")
    assert album.title == "Example Creator on Instagram"
    assert album.image_urls == [
        "https://scontent.cdninstagram.com/hd/slide1.jpg",
        "https://scontent.cdninstagram.com/hd/slide2.jpg",
    ]


def test_extract_images_from_double_escaped_embed_gql_data() -> None:
    import json

    gql_inner = json.dumps(
        {
            "gql_data": {
                "shortcode_media": {
                    "__typename": "GraphSidecar",
                    "owner": {"username": "sample_photographer"},
                    "edge_sidecar_to_children": {
                        "edges": [
                            {"node": {"is_video": False, "display_url": "https://cdn.fbcdn.net/v/slide1.webp"}},
                            {"node": {"is_video": False, "display_url": "https://cdn.fbcdn.net/v/slide2.webp"}},
                            {"node": {"is_video": False, "display_url": "https://cdn.fbcdn.net/v/slide3.webp"}},
                        ]
                    },
                    "edge_owner_to_timeline_media": {
                        "edges": [
                            {"node": {"is_video": False, "display_url": "https://cdn.fbcdn.net/v/other_post.webp"}}
                        ]
                    },
                }
            }
        }
    )
    js_escaped = json.dumps(gql_inner)
    html = f"<html><script>s.handle({{contextJSON: {js_escaped}}});</script></html>"

    album = extract_images_from_instagram_html(html, "SampleAlbum99")
    assert album.title == "instagram_sample_photographer"
    assert album.image_urls == [
        "https://cdn.fbcdn.net/v/slide1.webp",
        "https://cdn.fbcdn.net/v/slide2.webp",
        "https://cdn.fbcdn.net/v/slide3.webp",
    ]


def test_engine_triggers_instagram_photo_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class _FailYDL:
        def __init__(self, _opts: object) -> None:
            pass

        def __enter__(self) -> _FailYDL:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_info(self, _url: str, download: bool = True) -> None:
            raise RuntimeError("There is no video in this post")

    class _FakeYtDlp:
        YoutubeDL = _FailYDL

    saved_photo = tmp_path / "photo_01.jpg"

    def _fake_download_album(album: InstagramAlbum, out_dir: Path, **_kw: object) -> list[Path]:
        saved_photo.write_bytes(b"\xff\xd8\xff")
        return [saved_photo]

    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlp)
    monkeypatch.setattr(
        "omnidl.engine.fetch_instagram_album",
        lambda url, cookies_file=None, proxy=None: InstagramAlbum(
            shortcode="XYZ123",
            title="IG Album",
            image_urls=["https://scontent.cdninstagram.com/hd/1.jpg"],
        ),
    )
    monkeypatch.setattr("omnidl.engine.download_instagram_album", _fake_download_album)

    res = engine.download(
        DownloadRequest(url="https://www.instagram.com/p/XYZ123/", output_dir=tmp_path)
    )
    assert res.success is True
    assert res.mode == DownloadMode.IMAGE
    assert res.extractor_used == "omnidl-instagram-photo"
    assert res.output_files == [saved_photo]


def test_download_instagram_album_atomic_retry_and_cancel_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from omnidl.errors import DownloadCancelledError
    from omnidl.instagram_media import download_instagram_album

    calls = {"n": 0}

    def _flaky_get(url: str, **_kw: object) -> tuple[str, bytes]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("transient CDN hiccup")
        return "image/jpeg", b"\xff\xd8\xff\xe0sample-jpg"

    monkeypatch.setattr("omnidl.instagram_media._http_get", _flaky_get)

    album = InstagramAlbum(
        shortcode="SampleAlb01",
        title="Sample Creator",
        image_urls=[
            "https://scontent.cdninstagram.com/v/slide1.jpg",
            "https://scontent.cdninstagram.com/v/slide2.jpg",
        ],
    )
    saved = download_instagram_album(album, tmp_path)
    assert len(saved) == 2
    assert all(p.is_file() for p in saved)
    assert not list(tmp_path.glob("*.part"))

    # Cancellation mid-album removes already-saved slides cleanly
    cancel_ev = threading.Event()
    slide_count = {"n": 0}

    def _cancel_after_first(url: str, **_kw: object) -> tuple[str, bytes]:
        slide_count["n"] += 1
        if slide_count["n"] >= 2:
            cancel_ev.set()
        return "image/jpeg", b"\xff\xd8\xff\xe0slide"

    monkeypatch.setattr("omnidl.instagram_media._http_get", _cancel_after_first)
    cancel_dir = tmp_path / "cancelled"
    with pytest.raises(DownloadCancelledError):
        download_instagram_album(album, cancel_dir, cancel_event=cancel_ev)
    assert list(cancel_dir.glob("*")) == []
