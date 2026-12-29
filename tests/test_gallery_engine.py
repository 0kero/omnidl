"""Unit tests for OmniDL v3.2.0 Universal Image/Gallery engine, Image mode, and CLI/WebUI wiring.

All URLs, handles, and IDs in this file are 100% synthetic placeholders.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from omnidl import cli
from omnidl.config import load_config
from omnidl.doctor import run_doctor
from omnidl.engine import DownloadEngine
from omnidl.gallery_engine import (
    _build_clean_item_stem,
    convert_image_file,
    download_gallery,
    probe_gallery,
)
from omnidl.history import HistoryStore
from omnidl.models import (
    DownloadMode,
    DownloadRequest,
    DownloadResult,
    ImageFormat,
    MediaInfo,
    PlaylistEntry,
)
from omnidl.queue_store import QueueStore, deserialize_download_request, serialize_download_request
from omnidl.service import OmniDLService, media_info_to_dict
from omnidl.size_estimator import estimate_download_size
from omnidl.url_utils import (
    detect_platform,
    is_direct_image_url,
    is_image_first_url,
    suggest_download_mode,
)
from omnidl.webui.bridge import WebUIBridge


def test_image_format_parse_and_url_detection() -> None:
    assert ImageFormat.parse("original") == ImageFormat.ORIGINAL
    assert ImageFormat.parse("jpeg") == ImageFormat.JPG
    assert ImageFormat.parse(".PNG") == ImageFormat.PNG
    assert ImageFormat.parse("webp") == ImageFormat.WEBP
    with pytest.raises(ValueError):
        ImageFormat.parse("bmp_invalid")

    assert is_direct_image_url("https://example.com/photos/sample_01.jpg") is True
    assert is_direct_image_url("https://example.com/photos/sample_02.webp?w=1080") is True
    assert is_direct_image_url("https://example.com/videos/sample_01.mp4") is False

    assert is_image_first_url("https://www.pinterest.com/pin/1234567890/") is True
    assert is_image_first_url("https://imgur.com/gallery/SampleAlbum99") is True
    assert is_image_first_url("https://www.pixiv.net/en/artworks/123456") is True
    assert suggest_download_mode("https://www.pinterest.com/pin/1234567890/") == DownloadMode.IMAGE
    assert suggest_download_mode("https://example.com/pic.png") == DownloadMode.IMAGE
    assert suggest_download_mode("https://open.spotify.com/track/SampleTrack01") == DownloadMode.AUDIO
    assert suggest_download_mode("https://youtu.be/SampleVid01") == DownloadMode.VIDEO
    assert detect_platform("https://example.com/pic.png") == "Direct Image"
    assert detect_platform("https://imgur.com/a/SampleAlbum99") == "Imgur"


def test_convert_image_file_pillow_formats(tmp_path: Path) -> None:
    src_png = tmp_path / "sample_art.png"
    img = Image.new("RGBA", (32, 32), (10, 120, 220, 180))
    img.save(src_png, format="PNG")

    # ORIGINAL is a no-op
    assert convert_image_file(src_png, ImageFormat.ORIGINAL) == src_png

    # RGBA PNG -> JPG flattens alpha and removes old PNG
    jpg_out = convert_image_file(src_png, ImageFormat.JPG)
    assert jpg_out.suffix == ".jpg"
    assert jpg_out.is_file()
    assert not src_png.exists()
    with Image.open(jpg_out) as converted:
        assert converted.mode == "RGB"
        assert converted.size == (32, 32)

    # JPG -> WEBP
    webp_out = convert_image_file(jpg_out, ImageFormat.WEBP)
    assert webp_out.suffix == ".webp"
    assert webp_out.is_file()
    assert not jpg_out.exists()


def test_clean_item_stem_deduplicates_names() -> None:
    used: set[str] = set()
    kw = {"username": "sample_creator", "title": "Desert Sunset / Raw*Shot"}
    s1 = _build_clean_item_stem(kw, platform="Instagram", item_index=1, used_stems=used)
    s2 = _build_clean_item_stem(kw, platform="Instagram", item_index=2, used_stems=used)
    assert s1 == "sample_creator - Desert Sunset _ Raw_Shot"
    assert s2 == "sample_creator - Desert Sunset _ Raw_Shot (02)"


def test_direct_image_probe_and_download_with_conversion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample_png_path = tmp_path / "_src.png"
    Image.new("RGB", (24, 24), (200, 50, 80)).save(sample_png_path, format="PNG")
    png_bytes = sample_png_path.read_bytes()

    class _FakeResp:
        def __init__(self, body: bytes, content_type: str, final_url: str) -> None:
            self._body = body
            self._pos = 0
            self.headers = {"Content-Type": content_type}
            self._url = final_url

        def geturl(self) -> str:
            return self._url

        def read(self, n: int = -1) -> bytes:
            if n < 0:
                chunk = self._body[self._pos :]
                self._pos = len(self._body)
                return chunk
            chunk = self._body[self._pos : self._pos + n]
            self._pos += len(chunk)
            return chunk

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            pass

    class _FakeOpener:
        def open(self, req: Any, timeout: float = 15.0) -> _FakeResp:
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url.endswith(".png"):
                return _FakeResp(png_bytes, "image/png", url)
            html = (
                b'<html><head><title>Sample Gallery</title>'
                b'<meta property="og:image" content="https://example.com/media/hero.png" />'
                b"</head><body></body></html>"
            )
            return _FakeResp(html, "text/html", url)

    monkeypatch.setattr("omnidl.gallery_engine._build_ssl_opener", lambda proxy=None: _FakeOpener())

    # 1. Direct PNG probe: gallery-dl natively recognizes directlink images
    info = probe_gallery("https://example.com/media/sample_photo.png")
    assert info is not None
    assert info.media_kind == "image"
    assert info.extractor in ("gallery-dl:directlink", "omnidl-direct-image")
    assert media_info_to_dict(info)["suggested_mode"] == "image"

    # 2. Webpage OpenGraph probe (Tier-2 fallback when gallery-dl has no site extractor)
    og_info = probe_gallery("https://example.com/article/sample-post")
    assert og_info is not None
    assert og_info.title == "Sample Gallery"
    assert og_info.thumbnail_url == "https://example.com/media/hero.png"
    assert og_info.extractor == "omnidl-web-image"

    # 3. Direct image download via Tier-2 with Pillow JPG conversion
    monkeypatch.setattr("gallery_dl.extractor.find", lambda url: None)
    out_dir = tmp_path / "img_out"
    res = download_gallery(
        DownloadRequest(
            url="https://example.com/media/sample_photo.png",
            mode=DownloadMode.IMAGE,
            image_format=ImageFormat.JPG,
            output_dir=out_dir,
        )
    )
    assert res.success is True
    assert res.mode == DownloadMode.IMAGE
    assert res.extractor_used == "omnidl-direct-image"
    assert len(res.output_files) == 1
    assert res.output_files[0].suffix == ".jpg"
    assert res.output_files[0].is_file()


def test_download_gallery_cancel_preserves_preexisting_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_dir = tmp_path / "cancel_safe"
    out_dir.mkdir()
    existing_photo = out_dir / "already_saved.jpg"
    existing_photo.write_bytes(b"keep-me")

    cancel_ev = threading.Event()
    calls = {"count": 0}

    monkeypatch.setattr(
        "omnidl.gallery_engine._extract_web_page_images",
        lambda url, proxy=None: (
            "Sample Set",
            ["https://example.com/1.jpg", "https://example.com/2.jpg"],
        ),
    )

    def _fake_dl(img_url: str, dest_dir: Path, stem: str, **kw: Any) -> Path:
        calls["count"] += 1
        p = dest_dir / f"{stem}.jpg"
        dest_dir.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"new-img")
        cancel_ev.set()
        return p

    monkeypatch.setattr("omnidl.gallery_engine._download_single_direct_image", _fake_dl)
    res = download_gallery(
        DownloadRequest(
            url="https://example.com/set/sample",
            mode=DownloadMode.IMAGE,
            output_dir=out_dir,
            playlist_subfolder=False,
        ),
        cancel_event=cancel_ev,
    )
    assert res.success is False
    assert res.error_category == "cancelled"
    assert existing_photo.is_file()
    assert existing_photo.read_bytes() == b"keep-me"
    assert not (out_dir / "Sample Set (01).jpg").exists()


def test_engine_routes_image_mode_and_size_estimator_and_queue_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved_file = tmp_path / "sample_pic.jpg"
    saved_file.write_bytes(b"fake-jpg")

    monkeypatch.setattr(
        "omnidl.engine.download_gallery",
        lambda req, **kw: DownloadResult(
            success=True,
            url=req.url,
            mode=DownloadMode.IMAGE,
            platform="Imgur",
            title="Sample Photo Album",
            output_files=[saved_file],
            extractor_used="gallery-dl:imgur",
        ),
    )

    eng = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    res = eng.download(
        DownloadRequest(
            url="https://imgur.com/gallery/SampleAlbum99",
            mode=DownloadMode.IMAGE,
            image_format=ImageFormat.PNG,
            output_dir=tmp_path,
        )
    )
    assert res.success is True
    assert res.mode == DownloadMode.IMAGE
    assert res.extractor_used == "gallery-dl:imgur"

    # Size estimator handles Image mode cleanly (single & gallery with range)
    gal_info = MediaInfo(
        url="https://imgur.com/gallery/SampleAlbum99",
        title="Sample Album",
        platform="Imgur",
        is_playlist=True,
        playlist_count=8,
        playlist_entries=[PlaylistEntry(index=i, title=f"Photo #{i}") for i in range(1, 9)],
        media_kind="image",
        extractor="gallery-dl:imgur",
    )
    est_all = estimate_download_size(
        gal_info, mode=DownloadMode.IMAGE, image_format=ImageFormat.ORIGINAL
    )
    assert est_all.label == "8 photos"
    assert "Original quality" in est_all.detail

    est_pick = estimate_download_size(
        gal_info,
        mode=DownloadMode.IMAGE,
        image_format=ImageFormat.PNG,
        playlist_items="1-3",
    )
    assert est_pick.label == "3 of 8 photos"
    assert "PNG" in est_pick.detail

    # QueueStore round-trips image_format cleanly
    req_in = DownloadRequest(
        url="https://imgur.com/gallery/SampleAlbum99",
        mode=DownloadMode.IMAGE,
        image_format=ImageFormat.WEBP,
        output_dir=tmp_path,
    )
    raw_json = serialize_download_request(req_in)
    req_out = deserialize_download_request(raw_json, req_in.url)
    assert req_out.mode == DownloadMode.IMAGE
    assert req_out.image_format == ImageFormat.WEBP


def test_cli_image_flags_config_doctor_and_bridge_image_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIDL_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))

    # CLI config supports default_image_format
    assert cli.main(["config", "--set", "default_image_format=png"]) == 0
    assert load_config().default_image_format == "png"
    assert cli.main(["config", "--set", "default_image_format=not_a_format"]) == 2

    # CLI -i / --image-format parses cleanly into DownloadRequest
    parser = cli.build_parser(load_config())
    parsed = parser.parse_args(
        ["download", "https://example.com/gallery/sample", "-i", "--image-format", "webp"]
    )
    req = cli._request_from_args(parsed, load_config(), url=parsed.url)
    assert req.mode == DownloadMode.IMAGE
    assert req.image_format == ImageFormat.WEBP

    # Doctor reports gallery-dl check
    report = run_doctor(auto_fetch_ffmpeg=False)
    names = [c.name for c in report.checks]
    assert any("gallery-dl" in n for n in names)

    # Service & Bridge expose gallery_dl_version and default_image_format
    svc = OmniDLService(
        config_path=tmp_path / "cfg" / "config.json",
        history_store=HistoryStore(db_path=tmp_path / "data" / "h.db"),
        queue_store=QueueStore(db_path=tmp_path / "data" / "q.db"),
    )
    info = svc.get_app_info()
    assert "gallery_dl_version" in info
    bridge = WebUIBridge(service=svc)
    boot = bridge.get_bootstrap()
    assert boot["ok"] is True
    assert boot["settings"]["default_image_format"] == "png"


def test_gallery_dl_tier1_job_playlist_items_and_subfolder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import re

    import gallery_dl
    from gallery_dl.extractor.common import Extractor
    from gallery_dl.extractor.message import Message

    class _FakeExtractor(Extractor):
        category = "sample_site"
        subcategory = "post"
        pattern = re.compile(r"https://example\.com/album/(\w+)")

        def items(self):
            yield (Message.Directory, "", {"username": "sample_creator", "title": "Mountain Trip"})
            yield (
                Message.Url,
                "https://example.com/img1.jpg",
                {"username": "sample_creator", "title": "Mountain Trip", "extension": "jpg", "filename": "1"},
            )
            yield (
                Message.Url,
                "https://example.com/img2.jpg",
                {"username": "sample_creator", "title": "Mountain Trip", "extension": "jpg", "filename": "2"},
            )
            yield (
                Message.Url,
                "https://example.com/img3.jpg",
                {"username": "sample_creator", "title": "Mountain Trip", "extension": "jpg", "filename": "3"},
            )

    class _FakeDownloader:
        def download(self, url: str, pathfmt: Any) -> bool:
            pathfmt.build_path()
            Path(pathfmt.realdirectory).mkdir(parents=True, exist_ok=True)
            Path(pathfmt.temppath).write_bytes(f"img:{url}".encode())
            return True

    fake_ext = _FakeExtractor.from_url("https://example.com/album/SampleAlbum99")
    assert fake_ext is not None
    monkeypatch.setattr(gallery_dl.extractor, "find", lambda url: fake_ext)
    monkeypatch.setattr(
        gallery_dl.job.DownloadJob,
        "get_downloader",
        lambda self, scheme: _FakeDownloader(),
    )

    out_dir = tmp_path / "gdl_out"
    res = download_gallery(
        DownloadRequest(
            url="https://example.com/album/SampleAlbum99",
            mode=DownloadMode.IMAGE,
            output_dir=out_dir,
            allow_playlist=True,
            playlist_items="1,3",
            playlist_subfolder=True,
        )
    )
    assert res.success is True
    assert res.extractor_used == "gallery-dl:sample_site"
    assert len(res.output_files) == 2
    assert res.output_files[0].parent.name == "Mountain Trip"
    assert res.output_files[0].read_bytes() == b"img:https://example.com/img1.jpg"
    assert res.output_files[1].read_bytes() == b"img:https://example.com/img3.jpg"


def test_probe_gallery_does_not_hijack_video_reels_and_postprocess_merges_dash_and_whatsapp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import re

    import gallery_dl
    from gallery_dl.extractor.common import Extractor
    from gallery_dl.extractor.message import Message

    from omnidl.ffmpeg_resolver import FFmpegInfo
    from omnidl.gallery_engine import _postprocess_gallery_files

    # 1. A Facebook-style Reel extractor yielding separate .mp4 + .m4a DASH streams
    class _FakeReelExtractor(Extractor):
        category = "facebook"
        subcategory = "video"
        pattern = re.compile(r"https://www\.facebook\.com/reel/(\d+)")

        def items(self):
            yield (Message.Directory, "", {"username": "sample_creator", "title": "Sample Reel"})
            yield (
                Message.Url,
                "https://example.com/reel_vid.mp4",
                {"username": "sample_creator", "extension": "mp4", "filename": "v"},
            )
            yield (
                Message.Url,
                "https://example.com/reel_aud.m4a",
                {"username": "sample_creator", "extension": "m4a", "filename": "a"},
            )

    fake_reel = _FakeReelExtractor.from_url("https://www.facebook.com/reel/123456789")
    assert fake_reel is not None
    monkeypatch.setattr(gallery_dl.extractor, "find", lambda url: fake_reel)
    # probe_gallery must return None (NOT a fake 2-item image gallery!)
    assert probe_gallery("https://www.facebook.com/reel/123456789") is None

    # 2. _postprocess_gallery_files merges a separated .mp4 + .m4a pair and runs WhatsApp MP4 check
    vid_file = tmp_path / "Sample Reel.mp4"
    aud_file = tmp_path / "Sample Reel (02).m4a"
    vid_file.write_bytes(b"video-only")
    aud_file.write_bytes(b"audio-only")
    fake_ffmpeg = tmp_path / "ffmpeg.exe"
    fake_ffprobe = tmp_path / "ffprobe.exe"
    fake_ffmpeg.write_bytes(b"ff")
    fake_ffprobe.write_bytes(b"fp")
    ff_info = FFmpegInfo(ffmpeg_path=fake_ffmpeg, ffprobe_path=fake_ffprobe, source="bundled")

    merged_called: list[tuple[Path, Path]] = []
    compat_called: list[Path] = []

    def _fake_merge(v: Path, a: Path, ff: Path, **kw: Any) -> Path:
        merged_called.append((v, a))
        a.unlink(missing_ok=True)
        return v

    def _fake_compat(p: Path, ff: Path, fp: Path, **kw: Any) -> Path:
        compat_called.append(p)
        return p

    monkeypatch.setattr("omnidl.gallery_engine.merge_video_and_audio", _fake_merge)
    monkeypatch.setattr("omnidl.gallery_engine.ensure_whatsapp_compatible_mp4", _fake_compat)

    out = _postprocess_gallery_files(
        [vid_file, aud_file],
        compat_mp4=True,
        ffmpeg_info=ff_info,
        on_progress=lambda ev: None,
        cancel_event=None,
    )
    assert merged_called == [(vid_file, aud_file)]
    assert compat_called == [vid_file]
    assert out == [vid_file]
    assert not aud_file.exists()


def test_public_instagram_carousel_anonymous_probe_download_and_401_classification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gallery_dl

    from omnidl.errors import AuthenticationRequiredError, classify_error
    from omnidl.gallery_engine import _configure_gallery_dl
    from omnidl.instagram_public import (
        parse_instagram_polaris_media,
        shortcode_to_media_id,
    )

    # 1. gallery-dl 401 Unauthorized classifies cleanly as auth_required
    err = classify_error("HttpError: '401 Unauthorized' for 'https://www.instagram.com/api/v1/media/123/info/'")
    assert err.category == "auth_required"

    # 2. Shortcode to numeric media_id conversion (public & private 39-char)
    assert shortcode_to_media_id("B") == "1"
    assert shortcode_to_media_id("B" + ("A" * 28)) == "1"

    # 3. _configure_gallery_dl uses list for browser cookies & str for cookies.txt
    _configure_gallery_dl(
        gallery_dl, output_dir=tmp_path, cookies_from_browser="Firefox"
    )
    assert gallery_dl.config.get(("extractor",), "cookies") == ["firefox"]

    cookies_file = tmp_path / "cookies.txt"
    cookies_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    _configure_gallery_dl(gallery_dl, output_dir=tmp_path, cookies_file=cookies_file)
    assert gallery_dl.config.get(("extractor",), "cookies") == str(cookies_file)

    # 4. Instagram Stories without cookies raise clear AuthenticationRequiredError
    with pytest.raises(AuthenticationRequiredError, match="Stories require"):
        probe_gallery("https://www.instagram.com/stories/sample_creator/")

    # 5. Polaris LoggedOut GraphQL carousel parsing keeps full-res uncropped slides & title
    polaris_payload = {
        "data": {
            "xig_polaris_media": {
                "if_not_gated_logged_out": {
                    "user": {"username": "sample_photographer"},
                    "caption": {"text": "Cairo Sunset Series #photo\nLine two"},
                    "carousel_media": [
                        {
                            "media_type": 1,
                            "image_versions2": {
                                "candidates": [
                                    {"url": "https://example.com/slide1_hd.jpg"},
                                    {"url": "https://example.com/slide1_small.jpg"},
                                ]
                            },
                        },
                        {
                            "media_type": 1,
                            "display_resources": [
                                {"src": "https://example.com/slide2_640.jpg", "config_width": 640, "config_height": 800},
                                {"src": "https://example.com/slide2_1080.jpg", "config_width": 1080, "config_height": 1350},
                            ],
                        },
                    ],
                }
            }
        }
    }
    album = parse_instagram_polaris_media(polaris_payload, shortcode="SamplePost123")
    assert album is not None
    assert album.title == "sample_photographer - Cairo Sunset Series"
    assert album.uploader == "sample_photographer"
    assert [s.url for s in album.slides] == [
        "https://example.com/slide1_hd.jpg",
        "https://example.com/slide2_1080.jpg",
    ]

    # 6. Anonymous probe_gallery returns multi-photo MediaInfo with playlist_entries (opens Pick Photos!)
    monkeypatch.setattr(
        "omnidl.gallery_engine.fetch_instagram_public_album",
        lambda url, proxy=None: album,
    )
    info = probe_gallery("https://www.instagram.com/p/SamplePost123/")
    assert info is not None
    assert info.media_kind == "image"
    assert info.is_playlist is True
    assert info.playlist_count == 2
    assert len(info.playlist_entries) == 2
    assert info.extractor == "omnidl-instagram-public"

    # 7. Anonymous download_gallery honors playlist_items="2" cleanly
    def _fake_save(img_url: str, dest_dir: Path, stem: str, **kw: Any) -> Path:
        dest_dir.mkdir(parents=True, exist_ok=True)
        p = dest_dir / f"{stem}.jpg"
        p.write_bytes(f"saved:{img_url}".encode())
        return p

    monkeypatch.setattr("omnidl.gallery_engine._download_single_direct_image", _fake_save)
    res = download_gallery(
        DownloadRequest(
            url="https://www.instagram.com/p/SamplePost123/",
            mode=DownloadMode.IMAGE,
            output_dir=tmp_path / "ig_out",
            playlist_items="2",
        )
    )
    assert res.success is True
    assert res.extractor_used == "omnidl-instagram-public"
    assert len(res.output_files) == 1
    assert res.output_files[0].read_bytes() == b"saved:https://example.com/slide2_1080.jpg"


def test_instagram_username_shorthand_and_audio_only_story_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnidl.ffmpeg_resolver import FFmpegInfo
    from omnidl.gallery_engine import _postprocess_gallery_files
    from omnidl.models import AudioFormat
    from omnidl.url_utils import normalize_url

    # 1. @username / ig:username / story:username shorthands expand cleanly to Instagram Stories URL
    assert normalize_url("@sample_creator") == "https://www.instagram.com/stories/sample_creator/"
    assert normalize_url("ig:sample.creator_99") == "https://www.instagram.com/stories/sample.creator_99/"
    assert normalize_url("story:@sample_creator") == "https://www.instagram.com/stories/sample_creator/"

    # 2. Audio Only mode extracts MP3 from video stories and discards photo-only story slides
    vid_story = tmp_path / "story_1.mp4"
    pic_story = tmp_path / "story_2.jpg"
    vid_story.write_bytes(b"video-story")
    pic_story.write_bytes(b"photo-story")
    fake_ffmpeg = tmp_path / "ffmpeg.exe"
    fake_ffprobe = tmp_path / "ffprobe.exe"
    fake_ffmpeg.write_bytes(b"ff")
    fake_ffprobe.write_bytes(b"fp")
    ff_info = FFmpegInfo(ffmpeg_path=fake_ffmpeg, ffprobe_path=fake_ffprobe, source="bundled")

    def _fake_convert_audio(
        src: Path, ff: Path, fmt: AudioFormat, br: str, **kw: Any
    ) -> Path:
        dest = src.with_suffix(f".{fmt.value}")
        dest.write_bytes(f"audio:{fmt.value}:{br}".encode())
        src.unlink(missing_ok=True)
        return dest

    monkeypatch.setattr("omnidl.gallery_engine.convert_to_audio", _fake_convert_audio)
    out = _postprocess_gallery_files(
        [vid_story, pic_story],
        mode=DownloadMode.AUDIO,
        audio_format=AudioFormat.MP3,
        audio_bitrate="320",
        compat_mp4=True,
        ffmpeg_info=ff_info,
        on_progress=lambda ev: None,
        cancel_event=None,
    )
    assert len(out) == 1
    assert out[0].suffix == ".mp3"
    assert out[0].read_bytes() == b"audio:mp3:320"
    assert not pic_story.exists()


def test_pre_release_security_privacy_concurrency_and_utf8_regressions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import logging
    import zipfile

    from omnidl.gallery_engine import _GALLERY_LOCK, has_gallery_dl_extractor
    from omnidl.logging_setup import _PrivacyRedactingFilter
    from omnidl.media_processor import ensure_whatsapp_compatible_mp4
    from omnidl.updater import (
        UpdateCheckResult,
        WheelArtifact,
        _safe_extract_wheel,
        install_update,
    )

    # 1. Privacy filter redacts embedded proxy credentials and Authorization headers
    filt = _PrivacyRedactingFilter()
    rec = logging.LogRecord(
        name="omnidl.test",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="Proxy failed: socks5://sample_user:TopSecret123@proxy.example.com:1080 Authorization: Bearer tok_abc123",
        args=(),
        exc_info=None,
    )
    assert filt.filter(rec) is True
    rendered = rec.getMessage()
    assert "TopSecret123" not in rendered
    assert "tok_abc123" not in rendered
    assert "socks5://[REDACTED]@proxy.example.com:1080" in rendered
    assert "Authorization: Bearer [REDACTED]" in rendered

    # 2. Zip-slip guard blocks sibling-prefix path traversal (is_relative_to)
    target = tmp_path / "staging"
    target.mkdir()
    evil_whl = tmp_path / "evil.whl"
    with zipfile.ZipFile(evil_whl, "w") as zf:
        zf.writestr("../staging_evil/pwn.py", "print('pwn')")
    with pytest.raises(ValueError, match="Unsafe path"):
        _safe_extract_wheel(evil_whl, target)

    # 3. Updater accurately reports gallery-dl-only update when yt-dlp is unchanged
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "upd_data"))
    chk = UpdateCheckResult(
        current_version="2026.12.12",
        latest_version="2026.12.12",
        update_available=True,
        artifacts=[
            WheelArtifact("yt-dlp", "2026.12.12", "https://example.com/yt.whl", "0" * 64),
            WheelArtifact("gallery-dl", "1.33.0", "https://example.com/gdl.whl", "1" * 64),
        ],
        gallery_dl_current="1.32.23",
        gallery_dl_latest="1.33.0",
    )

    def _fake_dl_wheel(art: WheelArtifact, dest: Path, **kw: Any) -> None:
        with zipfile.ZipFile(dest, "w") as zf:
            pkg_dir = "yt_dlp" if art.package == "yt-dlp" else "gallery_dl"
            zf.writestr(f"{pkg_dir}/__init__.py", "__version__ = '1.0'\n")

    monkeypatch.setattr("omnidl.updater._download_and_verify_wheel", _fake_dl_wheel)
    monkeypatch.setattr("omnidl.updater._evict_ytdlp_modules", lambda: None)
    upd_res = install_update(chk)
    assert upd_res.success is True
    assert upd_res.updated is True
    assert "gallery-dl" in upd_res.message
    assert "1.33.0" in upd_res.message

    # 4. has_gallery_dl_extractor is lock-free (does not block if another thread holds _GALLERY_LOCK)
    acquired = threading.Event()
    release = threading.Event()

    def _hold_lock() -> None:
        with _GALLERY_LOCK:
            acquired.set()
            release.wait(timeout=3.0)

    holder = threading.Thread(target=_hold_lock, daemon=True)
    holder.start()
    assert acquired.wait(timeout=2.0)
    try:
        assert has_gallery_dl_extractor("https://imgur.com/gallery/SampleAlbum99") is True
    finally:
        release.set()
        holder.join(timeout=2.0)

    # 5. ensure_whatsapp_compatible_mp4 uses UTF-8 on ffprobe and transcodes AV1 + HE-AAC
    vid = tmp_path / "sample_reel.mp4"
    vid.write_bytes(b"av1-bytes")
    fake_ff = tmp_path / "ffmpeg.exe"
    fake_fp = tmp_path / "ffprobe.exe"
    fake_ff.write_bytes(b"ff")
    fake_fp.write_bytes(b"fp")

    seen_probe_kwargs: dict[str, Any] = {}
    seen_ffmpeg_cmd: list[str] = []

    class _FakeCompleted:
        stdout = json.dumps(
            {
                "streams": [
                    {
                        "codec_type": "video",
                        "codec_name": "av1",
                        "pix_fmt": "yuv420p",
                        "width": 1080,
                        "height": 1920,
                        "sample_aspect_ratio": "1:1",
                        "codec_tag_string": "av01",
                        "profile": "Main",
                        "level": 8,
                    },
                    {
                        "codec_type": "audio",
                        "codec_name": "aac",
                        "profile": "HE-AAC",
                        "channels": 2,
                    },
                ],
                "format": {
                    "tags": {
                        "major_brand": "isom",
                        "title": "Sample Reel ❤️\u200d🔥 تجربة",
                    }
                },
            }
        )

    def _fake_subproc_run(cmd: list[str], **kw: Any) -> _FakeCompleted:
        seen_probe_kwargs.update(kw)
        return _FakeCompleted()

    def _fake_run_ff(cmd: list[str], cancel_event: Any = None) -> int:
        seen_ffmpeg_cmd.extend(cmd)
        Path(cmd[-1]).write_bytes(b"h264-mp42-bytes")
        return 0

    monkeypatch.setattr("omnidl.media_processor.subprocess.run", _fake_subproc_run)
    monkeypatch.setattr("omnidl.media_processor.run_cancellable_ffmpeg", _fake_run_ff)
    compat_out = ensure_whatsapp_compatible_mp4(vid, fake_ff, fake_fp)
    assert seen_probe_kwargs.get("encoding") == "utf-8"
    assert "libx264" in seen_ffmpeg_cmd
    assert "4.1" in seen_ffmpeg_cmd
    assert "aac" in seen_ffmpeg_cmd
    assert "mp42" in seen_ffmpeg_cmd
    assert compat_out.read_bytes() == b"h264-mp42-bytes"


def test_phase2_web_image_fallback_safety_and_login_wall_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import urllib.request

    from omnidl.web_image_fallback import (
        _HttpOnlyRedirectHandler,
        download_single_direct_image,
        extract_web_page_images,
    )

    # 1. convert_image_file with overwrite=False never clobbers an existing .jpg
    existing_jpg = tmp_path / "sample.jpg"
    existing_jpg.write_bytes(b"original-user-jpg")
    new_png = tmp_path / "sample.png"
    Image.new("RGB", (16, 16), (40, 80, 120)).save(new_png, format="PNG")
    converted = convert_image_file(new_png, ImageFormat.JPG, overwrite=False)
    assert existing_jpg.read_bytes() == b"original-user-jpg"
    assert converted.name == "sample (02).jpg"
    assert converted.is_file()
    assert not new_png.exists()

    # 2. _HttpOnlyRedirectHandler blocks ftp:// redirects
    handler = _HttpOnlyRedirectHandler()
    req = urllib.request.Request("https://example.com/pic")
    with pytest.raises(ValueError, match="unsupported scheme"):
        handler.redirect_request(req, None, 302, "Found", {}, "ftp://example.com/secret")

    # 3. extract_web_page_images blocks Instagram login-wall redirects & filters small/svg <img> tags
    class _FakeResp:
        def __init__(self, body: bytes, content_type: str, final_url: str) -> None:
            self._body = body
            self._pos = 0
            self.headers = {"Content-Type": content_type}
            self._url = final_url

        def geturl(self) -> str:
            return self._url

        def read(self, n: int = -1) -> bytes:
            if n < 0:
                chunk = self._body[self._pos :]
                self._pos = len(self._body)
                return chunk
            chunk = self._body[self._pos : self._pos + n]
            self._pos += len(chunk)
            return chunk

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            pass

    def _opener_for(resp: _FakeResp) -> Any:
        class _Op:
            def open(self, r: Any, timeout: float = 15.0) -> _FakeResp:
                return resp

        return lambda proxy=None: _Op()

    # Login wall returns empty list instead of scraping icon
    t_login, imgs_login = extract_web_page_images(
        "https://www.instagram.com/p/SamplePrivate1/",
        opener_factory=_opener_for(
            _FakeResp(
                b'<meta property="og:image" content="https://example.com/ig_logo.png">',
                "text/html",
                "https://www.instagram.com/accounts/login/?next=/p/SamplePrivate1/",
            )
        ),
    )
    assert t_login == ""
    assert imgs_login == []

    # <img> tag fallback filters < 120px icons, data:, and .svg
    html_imgs = (
        b"<html><head><title>Article Photos</title></head><body>"
        b'<img src="data:image/png;base64,AAA" />'
        b'<img src="/icon.svg" width="300" height="300" />'
        b'<img src="/tiny.png" width="48" height="48" />'
        b'<img data-src="/gallery/hero_full.webp" width="800" height="600" />'
        b"</body></html>"
    )
    t_art, imgs_art = extract_web_page_images(
        "https://example.com/post/1",
        opener_factory=_opener_for(_FakeResp(html_imgs, "text/html", "https://example.com/post/1")),
    )
    assert t_art == "Article Photos"
    assert imgs_art == ["https://example.com/gallery/hero_full.webp"]

    # 4. download_single_direct_image preserves existing file untouched & saves non-clobbering copy when overwrite=False
    keep_png = tmp_path / "existing_shot.png"
    keep_png.write_bytes(b"do-not-mutate")
    saved = download_single_direct_image(
        "https://example.com/existing_shot.png",
        tmp_path,
        "existing_shot",
        overwrite=False,
        image_format=ImageFormat.JPG,
        opener_factory=_opener_for(
            _FakeResp(b"new-img-bytes", "image/png", "https://example.com/existing_shot.png")
        ),
    )
    assert saved.name == "existing_shot (02).png"
    assert keep_png.read_bytes() == b"do-not-mutate"

    # 5. download_single_direct_image enforces max_bytes and removes .part file
    with pytest.raises(ValueError, match="maximum allowed size"):
        download_single_direct_image(
            "https://example.com/huge.png",
            tmp_path,
            "huge",
            max_bytes=10,
            opener_factory=_opener_for(
                _FakeResp(b"X" * 100, "image/png", "https://example.com/huge.png")
            ),
        )
    assert not (tmp_path / "huge.png").exists()
    assert not (tmp_path / "huge.png.part").exists()


def test_phase2_public_ig_cancel_cleanup_audio_only_guard_and_config_clearing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import re

    import gallery_dl
    from gallery_dl.extractor.common import Extractor
    from gallery_dl.extractor.message import Message

    from omnidl.ffmpeg_resolver import FFmpegInfo
    from omnidl.gallery_engine import _extract_kw_author, _extract_kw_title
    from omnidl.instagram_public import PublicInstagramAlbum, PublicInstagramSlide

    # 1. Metadata helpers handle nested user dicts and long captions
    assert _extract_kw_author({"user": {"display_name": "Sample Creator"}}) == "Sample Creator"
    long_title = _extract_kw_title({"caption": "A" * 120 + "\nLine 2"}, fallback="fb")
    assert long_title.endswith("...")
    assert len(long_title) == 85

    # 2. Public Instagram carousel cancel cleans up already-downloaded slides (local_saved fix!)
    out_dir = tmp_path / "ig_cancel"
    out_dir.mkdir()
    preexisting = out_dir / "keep_old.jpg"
    preexisting.write_bytes(b"old-data")

    album = PublicInstagramAlbum(
        shortcode="SampleCancel1",
        title="Sample Album",
        uploader="sample_creator",
        slides=[
            PublicInstagramSlide(index=1, url="https://example.com/s1.jpg", is_video=False),
            PublicInstagramSlide(index=2, url="https://example.com/s2.jpg", is_video=False),
        ],
    )
    monkeypatch.setattr("omnidl.gallery_engine.fetch_instagram_public_album", lambda url, proxy=None: album)
    cancel_ev = threading.Event()

    def _fake_slide_save(img_url: str, dest_dir: Path, stem: str, **kw: Any) -> Path:
        dest_dir.mkdir(parents=True, exist_ok=True)
        p = dest_dir / f"{stem}.jpg"
        p.write_bytes(b"new-slide")
        cancel_ev.set()
        return p

    monkeypatch.setattr("omnidl.gallery_engine._download_single_direct_image", _fake_slide_save)
    res_cancel = download_gallery(
        DownloadRequest(
            url="https://www.instagram.com/p/SampleCancel1/",
            mode=DownloadMode.IMAGE,
            output_dir=out_dir,
            playlist_subfolder=False,
        ),
        cancel_event=cancel_ev,
    )
    assert res_cancel.success is False
    assert res_cancel.error_category == "cancelled"
    assert preexisting.is_file()
    assert not (out_dir / "Sample Album (01).jpg").exists()

    # 3. Public Instagram photo-only post in Audio Only mode returns clean unavailable error (no IndexError!)
    fake_ff = tmp_path / "ffmpeg.exe"
    fake_ff.write_bytes(b"ff")
    ff_info = FFmpegInfo(ffmpeg_path=fake_ff, ffprobe_path=None, source="bundled")
    monkeypatch.setattr(
        "omnidl.gallery_engine._download_single_direct_image",
        lambda img_url, dest_dir, stem, **kw: (
            dest_dir.mkdir(parents=True, exist_ok=True)
            or (dest_dir / f"{stem}.jpg").write_bytes(b"photo")
            and (dest_dir / f"{stem}.jpg")
        ),
    )
    res_audio_photo = download_gallery(
        DownloadRequest(
            url="https://www.instagram.com/p/SampleCancel1/",
            mode=DownloadMode.AUDIO,
            output_dir=tmp_path / "ig_audio_photo",
            playlist_subfolder=False,
        ),
        ffmpeg_info=ff_info,
    )
    assert res_audio_photo.success is False
    assert res_audio_photo.mode == DownloadMode.AUDIO
    assert res_audio_photo.error_category == "unavailable"

    # 4. DASH companion audio stream does NOT corrupt playlist_items indexing, and config clears after run!
    class _FakeMixedDashExtractor(Extractor):
        category = "sample_dash"
        subcategory = "post"
        pattern = re.compile(r"https://example\.com/dash/(\w+)")

        def items(self):
            yield (Message.Directory, "", {"username": "sample_creator", "title": "Mixed Post"})
            yield (
                Message.Url,
                "https://example.com/item1_video.mp4",
                {"username": "sample_creator", "extension": "mp4", "filename": "1v"},
            )
            yield (
                Message.Url,
                "https://example.com/item1_audio.m4a",
                {"username": "sample_creator", "extension": "m4a", "filename": "1a"},
            )
            yield (
                Message.Url,
                "https://example.com/item2_photo.jpg",
                {"username": "sample_creator", "extension": "jpg", "filename": "2p"},
            )

    class _FakeDownloader:
        def download(self, url: str, pathfmt: Any) -> bool:
            pathfmt.build_path()
            Path(pathfmt.realdirectory).mkdir(parents=True, exist_ok=True)
            Path(pathfmt.temppath).write_bytes(f"dl:{url}".encode())
            return True

    monkeypatch.setattr(
        gallery_dl.extractor, "find", lambda url: _FakeMixedDashExtractor.from_url(url)
    )
    monkeypatch.setattr(gallery_dl.job.DownloadJob, "get_downloader", lambda self, s: _FakeDownloader())

    # Picking item #2 must download item2_photo.jpg (NOT item1_audio.m4a!)
    res_pick2 = download_gallery(
        DownloadRequest(
            url="https://example.com/dash/SampleMix1",
            mode=DownloadMode.IMAGE,
            output_dir=tmp_path / "dash_pick2",
            playlist_items="2",
            proxy="http://proxy.example.com:8080",
        )
    )
    assert res_pick2.success is True
    assert len(res_pick2.output_files) == 1
    assert res_pick2.output_files[0].read_bytes() == b"dl:https://example.com/item2_photo.jpg"
    # gallery_dl global config must be cleared after execution (no leaked proxy/cookies!)
    assert gallery_dl.config.get(("extractor",), "proxy") is None
    assert gallery_dl.config.get(("extractor",), "cookies") is None

    # 5. Probe Tier-1 gallery-dl succeeds with multi-item gallery and clears config afterwards
    info_dash = probe_gallery(
        "https://example.com/dash/SampleMix1",
        proxy="http://proxy.example.com:8080",
    )
    assert info_dash is not None
    assert info_dash.is_playlist is True
    assert info_dash.playlist_count == 2
    assert gallery_dl.config.get(("extractor",), "proxy") is None

    # 6. Pre-cancelled Audio Only story preserves mode=DownloadMode.AUDIO
    pre_cancel = threading.Event()
    pre_cancel.set()
    res_pre = download_gallery(
        DownloadRequest(
            url="https://www.instagram.com/stories/sample_creator/",
            mode=DownloadMode.AUDIO,
            output_dir=tmp_path / "story_cancel",
        ),
        cancel_event=pre_cancel,
    )
    assert res_pre.success is False
    assert res_pre.error_category == "cancelled"
    assert res_pre.mode == DownloadMode.AUDIO

    # 7. Empty Instagram Stories probe with cookies raises UnavailableMediaError
    from omnidl.errors import UnavailableMediaError

    class _EmptyStoryExtractor(Extractor):
        category = "instagram"
        subcategory = "stories"
        pattern = re.compile(r"https://www\.instagram\.com/stories/([^/]+)/")

        def items(self):
            return iter(())

    monkeypatch.setattr(
        gallery_dl.extractor, "find", lambda url: _EmptyStoryExtractor.from_url(url)
    )
    with pytest.raises(UnavailableMediaError, match="No active Instagram Stories"):
        probe_gallery(
            "https://www.instagram.com/stories/sample_creator/",
            cookies_from_browser="firefox",
        )
    assert gallery_dl.config.get(("extractor",), "cookies") is None


def test_gallery_dl_wikimedia_ua_cancellable_sleep_stream_progress_and_dead_pid_gc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import re
    import time

    import gallery_dl
    from gallery_dl.downloader.http import HttpDownloader
    from gallery_dl.extractor.common import Extractor
    from gallery_dl.extractor.message import Message

    from omnidl.gallery_engine import _apply_extractor_overrides
    from omnidl.staging import cleanup_orphaned_staging_dirs

    # 1. Wikimedia extractor gets a policy-compliant OmniDL User-Agent & polite download sleep
    gallery_dl.config.clear()
    try:
        wiki_ext = gallery_dl.extractor.find("https://en.wikipedia.org/wiki/Sample_Test_Article")
        assert wiki_ext is not None
        _apply_extractor_overrides(gallery_dl, wiki_ext, is_download=True)
        assert "OmniDL/" in wiki_ext.useragent
        assert gallery_dl.config.get(("extractor", wiki_ext.category), "sleep") == 0.45
    finally:
        gallery_dl.config.clear()

    # 2. Mid-sleep (simulated 60s 429 rate-limit wait) cancels in < 1.0s and cleans staging dir
    class _SlowSleepExtractor(Extractor):
        category = "sample_slow"
        subcategory = "post"
        pattern = re.compile(r"https://example\.com/slow/(\w+)")

        def items(self):
            yield (Message.Directory, "", {"username": "sample_user", "title": "Slow Gallery"})
            self.sleep(60.0, "429 Too Many Requests")
            yield (
                Message.Url,
                "https://example.com/slow1.jpg",
                {"username": "sample_user", "extension": "jpg", "filename": "s1"},
            )

    monkeypatch.setattr(
        gallery_dl.extractor, "find", lambda url: _SlowSleepExtractor.from_url(url)
    )
    cancel_sleep = threading.Event()
    wait_events: list[str] = []

    def _on_prog(ev: Any) -> None:
        if ev.message:
            wait_events.append(ev.message)
        if "Waiting" in (ev.message or ""):
            cancel_sleep.set()

    out_sleep = tmp_path / "cancel_sleep"
    t0 = time.monotonic()
    res_sleep = download_gallery(
        DownloadRequest(
            url="https://example.com/slow/SampleSlow1",
            mode=DownloadMode.IMAGE,
            output_dir=out_sleep,
        ),
        on_progress=_on_prog,
        cancel_event=cancel_sleep,
    )
    elapsed_sleep = time.monotonic() - t0
    assert res_sleep.success is False
    assert res_sleep.error_category == "cancelled"
    assert elapsed_sleep < 2.0
    assert any("Waiting" in m for m in wait_events)
    assert not list(out_sleep.glob(".omnidl_tmp_*"))

    # 3. Real HttpDownloader receive hook emits live byte progress and aborts mid-stream on Cancel
    class _StreamExtractor(Extractor):
        category = "sample_stream"
        subcategory = "post"
        pattern = re.compile(r"https://example\.com/stream/(\w+)")

        def items(self):
            yield (Message.Directory, "", {"username": "sample_user", "title": "Stream Gallery"})
            yield (
                Message.Url,
                "https://example.com/big_photo.jpg",
                {"username": "sample_user", "extension": "jpg", "filename": "big"},
            )

    class _FakeResp:
        status_code = 200
        reason = "OK"
        headers = {"Content-Length": str(512 * 1024)}

        class raw:  # noqa: N801
            chunked = False

            @staticmethod
            def close() -> None:
                return None

        def iter_content(self, chunk_size: int = 32768):
            for idx in range(16):
                time.sleep(0.05)
                yield b"A" * 32768
                if idx == 4:
                    cancel_stream.set()

        def close(self) -> None:
            return None

    class _FakeHttpDownloader(HttpDownloader):
        def __init__(self, job: Any) -> None:
            super().__init__(job)
            self.session.request = lambda *a, **kw: _FakeResp()  # type: ignore[method-assign]

    cancel_stream = threading.Event()
    stream_events: list[Any] = []
    monkeypatch.setattr(
        gallery_dl.extractor, "find", lambda url: _StreamExtractor.from_url(url)
    )
    monkeypatch.setattr(
        gallery_dl.job.DownloadJob,
        "get_downloader",
        lambda self, scheme: _FakeHttpDownloader(self),
    )

    out_stream = tmp_path / "cancel_stream"
    res_stream = download_gallery(
        DownloadRequest(
            url="https://example.com/stream/SampleStream1",
            mode=DownloadMode.IMAGE,
            output_dir=out_stream,
        ),
        on_progress=stream_events.append,
        cancel_event=cancel_stream,
    )
    assert res_stream.success is False
    assert res_stream.error_category == "cancelled"
    assert any(
        ev.percent is not None and 0.0 < ev.percent < 100.0 and ev.speed_bytes_per_sec
        for ev in stream_events
    )
    assert not list(out_stream.glob(".omnidl_tmp_*"))

    # 4. Dead-PID staging dir inside 1-level platform subfolder cleans after 5s (not 3600s)
    plat_dir = tmp_path / "en.example.org"
    dead_staging = plat_dir / ".omnidl_tmp_99999999_deadbeef"
    live_staging = plat_dir / f".omnidl_tmp_{os.getpid()}_alive123"
    dead_staging.mkdir(parents=True)
    live_staging.mkdir(parents=True)
    (dead_staging / "partial.jpg.part").write_bytes(b"partial")
    old_ts = time.time() - 15.0
    os.utime(dead_staging, (old_ts, old_ts))
    os.utime(live_staging, (old_ts, old_ts))

    removed = cleanup_orphaned_staging_dirs(tmp_path, max_age_seconds=3600.0)
    assert removed == 1
    assert not dead_staging.exists()
    assert live_staging.exists()


def test_gallery_per_item_commit_keeps_completed_photos_on_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import re

    import gallery_dl
    from gallery_dl.extractor.common import Extractor
    from gallery_dl.extractor.message import Message

    class _ThreePhotoExtractor(Extractor):
        category = "sample_multi"
        subcategory = "post"
        pattern = re.compile(r"https://example\.com/multi/(\w+)")

        def items(self):
            yield (Message.Directory, "", {"username": "sample_user", "title": "Multi Gallery"})
            for i in range(1, 4):
                yield (
                    Message.Url,
                    f"https://example.com/photo_{i}.jpg",
                    {
                        "username": "sample_user",
                        "title": "Multi Gallery",
                        "extension": "jpg",
                        "filename": f"p{i}",
                    },
                )

    cancel_ev = threading.Event()
    calls = 0

    class _CancelOnSecondDownloader:
        def download(self, url: str, pathfmt: Any) -> bool:
            nonlocal calls
            calls += 1
            pathfmt.build_path()
            Path(pathfmt.realdirectory).mkdir(parents=True, exist_ok=True)
            if calls == 2:
                Path(pathfmt.temppath).write_bytes(b"partial-photo-2")
                cancel_ev.set()
                return False
            Path(pathfmt.temppath).write_bytes(f"complete:{url}".encode())
            return True

    monkeypatch.setattr(
        gallery_dl.extractor, "find", lambda url: _ThreePhotoExtractor.from_url(url)
    )
    monkeypatch.setattr(
        gallery_dl.job.DownloadJob,
        "get_downloader",
        lambda self, scheme: _CancelOnSecondDownloader(),
    )

    out_dir = tmp_path / "keep_completed"
    res = download_gallery(
        DownloadRequest(
            url="https://example.com/multi/SampleMulti1",
            mode=DownloadMode.IMAGE,
            output_dir=out_dir,
            allow_playlist=True,
            playlist_subfolder=True,
        ),
        cancel_event=cancel_ev,
    )
    assert res.success is False
    assert res.error_category == "cancelled"
    # Photo #1 completed cleanly -> MUST be preserved in out_dir/Multi Gallery/
    assert len(res.output_files) == 1
    assert res.output_files[0].is_file()
    assert res.output_files[0].parent.name == "Multi Gallery"
    assert res.output_files[0].read_bytes() == b"complete:https://example.com/photo_1.jpg"
    # Photo #2 (partial) and staging dir MUST be discarded
    saved_in_album = list((out_dir / "Multi Gallery").iterdir())
    assert len(saved_in_album) == 1
    assert not list(out_dir.glob(".omnidl_tmp_*"))


def test_gallery_video_fallback_blocks_og_image_ig_video_validation_and_mid_carousel_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import re

    import gallery_dl
    from gallery_dl.extractor.common import Extractor
    from gallery_dl.extractor.message import Message

    from omnidl.instagram_public import PublicInstagramAlbum, PublicInstagramSlide

    # 1. allow_web_image_fallback=False must NOT silently download webpage og:image as video fallback
    monkeypatch.setattr(gallery_dl.extractor, "find", lambda url: None)
    monkeypatch.setattr(
        "omnidl.gallery_engine._extract_web_page_images",
        lambda url, proxy=None: ("Cover Title", ["https://example.com/cover.jpg"]),
    )
    res_no_fb = download_gallery(
        DownloadRequest(
            url="https://example.com/video/SampleVid99",
            mode=DownloadMode.IMAGE,
            output_dir=tmp_path / "no_og",
        ),
        allow_web_image_fallback=False,
    )
    assert res_no_fb.success is False
    assert not list((tmp_path / "no_og").glob("*.jpg"))

    # 2. Public Instagram video stream rejects HTML error pages instead of saving corrupt .mp4
    album_vid = PublicInstagramAlbum(
        shortcode="SampleBadVid1",
        title="Sample Video Post",
        uploader="sample_creator",
        slides=[
            PublicInstagramSlide(index=1, url="https://example.com/expired_vid.mp4", is_video=True)
        ],
    )
    monkeypatch.setattr(
        "omnidl.gallery_engine.fetch_instagram_public_album",
        lambda url, proxy=None: album_vid,
    )

    class _HtmlErrorResp:
        headers = {"Content-Type": "text/html; charset=utf-8", "Content-Length": "42"}

        def __enter__(self) -> _HtmlErrorResp:
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def read(self, _n: int = -1) -> bytes:
            return b"<html>403 expired</html>"

    class _BadOpener:
        def open(self, _req: object, timeout: float = 30.0) -> _HtmlErrorResp:
            return _HtmlErrorResp()

    monkeypatch.setattr("omnidl.gallery_engine._build_ssl_opener", lambda proxy=None: _BadOpener())
    out_ig_bad = tmp_path / "ig_bad_vid"
    res_bad_vid = download_gallery(
        DownloadRequest(
            url="https://www.instagram.com/p/SampleBadVid1/",
            mode=DownloadMode.IMAGE,
            output_dir=out_ig_bad,
        ),
        allow_web_image_fallback=False,
    )
    assert res_bad_vid.success is False
    assert not list(out_ig_bad.rglob("*.mp4"))

    # 3. Mid-carousel unexpected exception returns committed photos with warning (no Tier 2 duplication)
    class _CrashOnSecondExtractor(Extractor):
        category = "sample_crash"
        subcategory = "post"
        pattern = re.compile(r"https://example\.com/crash/(\w+)")

        def items(self):
            yield (Message.Directory, "", {"username": "sample_user", "title": "Crash Album"})
            yield (
                Message.Url,
                "https://example.com/ok1.jpg",
                {"username": "sample_user", "title": "Crash Album", "extension": "jpg", "filename": "1"},
            )
            raise RuntimeError("simulated network reset on photo 2")

    class _OkDownloader:
        def download(self, url: str, pathfmt: Any) -> bool:
            pathfmt.build_path()
            Path(pathfmt.realdirectory).mkdir(parents=True, exist_ok=True)
            Path(pathfmt.temppath).write_bytes(b"valid-photo-1")
            return True

    monkeypatch.setattr(
        gallery_dl.extractor, "find", lambda url: _CrashOnSecondExtractor.from_url(url)
    )
    monkeypatch.setattr(
        gallery_dl.job.DownloadJob, "get_downloader", lambda self, s: _OkDownloader()
    )
    out_crash = tmp_path / "crash_album"
    res_partial = download_gallery(
        DownloadRequest(
            url="https://example.com/crash/SampleCrash1",
            mode=DownloadMode.IMAGE,
            output_dir=out_crash,
        )
    )
    assert res_partial.success is True
    assert len(res_partial.output_files) == 1
    assert res_partial.output_files[0].is_file()
    assert res_partial.warning_message is not None
    assert "1 item(s) could not be downloaded" in res_partial.warning_message
    assert any("simulated network reset" in item for item in res_partial.failed_items)









