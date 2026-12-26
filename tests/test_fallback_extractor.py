"""Tests for the Tier-2 HTML/OpenGraph/JSON-LD fallback media extractor."""

from __future__ import annotations

from omnidl.fallback_extractor import extract_media_from_html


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
