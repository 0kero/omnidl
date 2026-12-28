"""Tests for the Tier-2 HTML/OpenGraph/JSON-LD fallback media extractor."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from omnidl.fallback_extractor import download_direct_stream, extract_media_from_html
from omnidl.models import ProgressEvent


def test_extract_media_from_html_discovers_and_ranks_sources() -> None:
    html = """
    <!doctype html>
    <html>
      <head>
        <title>Fallback Demo Video</title>
        <meta property="og:title" content="Amazing Demo Clip" />
        <meta property="og:image" content="/assets/poster.jpg" />
        <meta property="og:video" content="https://cdn.example.com/preview_small.mp4" />
        <script type="application/ld+json">
          {
            "@context": "https://schema.org",
            "@type": "VideoObject",
            "name": "Amazing Demo Clip",
            "contentUrl": "https://cdn.example.com/hd/1080p_video.mp4"
          }
        </script>
      </head>
      <body>
        <video controls>
          <source src="/media/fallback.webm" type="video/webm" />
        </video>
        <script>
          window.__PLAYER__ = {
            "stream": "https:\\/\\/cdn.example.com\\/hls\\/master.m3u8?token=abc"
          };
        </script>
      </body>
    </html>
    """
    media = extract_media_from_html(html, "https://videos.example.com/watch/42")

    assert media.title == "Amazing Demo Clip"
    assert media.thumbnail_url == "https://videos.example.com/assets/poster.jpg"
    assert "https://cdn.example.com/hls/master.m3u8?token=abc" in media.candidates
    assert "https://cdn.example.com/hd/1080p_video.mp4" in media.candidates
    assert "https://videos.example.com/media/fallback.webm" in media.candidates
    # Master HLS stream should be ranked above preview clip
    assert media.candidates.index("https://cdn.example.com/hls/master.m3u8?token=abc") < media.candidates.index(
        "https://cdn.example.com/preview_small.mp4"
    )


def test_extract_media_ignores_blob_and_data_urls() -> None:
    html = '<video src="blob:https://example.com/1234"></video><audio src="data:audio/mp3;base64,AAA"></audio>'
    media = extract_media_from_html(html, "https://example.com/")
    assert media.candidates == []


def test_download_direct_stream_deduplicates_and_reports_speed_eta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"0123456789" * 1024

    class _FakeResp:
        headers = {"Content-Length": str(len(payload)), "Content-Type": "video/mp4"}

        def __init__(self) -> None:
            self._buf = io.BytesIO(payload)

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def geturl(self) -> str:
            return "https://cdn.example.com/video/clip.mp4"

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            pass

    class _FakeOpener:
        def open(self, _req: Any, timeout: float = 30.0) -> _FakeResp:
            return _FakeResp()

    monkeypatch.setattr("omnidl.fallback_extractor.build_ssl_opener", lambda *a, **kw: _FakeOpener())

    existing = tmp_path / "Sample Clip.mp4"
    existing.write_bytes(b"existing-file")

    events: list[ProgressEvent] = []
    saved = download_direct_stream(
        "https://cdn.example.com/video/clip.mp4",
        tmp_path,
        "Sample Clip",
        overwrite=False,
        on_progress=events.append,
    )
    assert saved == tmp_path / "Sample Clip (2).mp4"
    assert existing.read_bytes() == b"existing-file"
    assert saved.read_bytes() == payload
    assert events and events[-1].speed_bytes_per_sec is not None
    assert events[-1].percent == 100.0
