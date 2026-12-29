"""Phase P0 hardening tests: Staging workdir, HTTP/SSRF, Media, SponsorBlock, Updater, Installer & Bridge.

All URLs, paths, handles, and payloads in this file are 100% synthetic.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import urllib.request
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from omnidl.errors import DownloadCancelledError
from omnidl.fallback_extractor import download_direct_stream
from omnidl.ffmpeg_resolver import FFmpegInfo
from omnidl.format_selector import build_format_selector, build_ytdlp_options
from omnidl.gallery_engine import download_gallery
from omnidl.http_client import _SafeRedirectHandler, build_safe_opener, validate_http_url
from omnidl.instagram_public import PublicInstagramAlbum, PublicInstagramSlide
from omnidl.js_runtime import download_windows_deno_binary
from omnidl.media_processor import ensure_whatsapp_compatible_mp4
from omnidl.models import AudioFormat, DownloadMode, DownloadRequest, VideoQuality
from omnidl.service import OmniDLService
from omnidl.staging import (
    cleanup_orphaned_staging_dirs,
    commit_staged_file,
    create_staging_dir,
    strip_staging_id_tag,
)
from omnidl.subtitle_service import is_subtitle_error
from omnidl.updater import (
    UpdateCheckResult,
    WheelArtifact,
    _download_and_verify_wheel,
    _resolve_ejs_wheel,
    _safe_extract_wheel,
    activate_engine_overlay,
    install_update,
)
from omnidl.webui.bridge import WebUIBridge
from omnidl.webui.helpers import validate_netscape_cookies_file
from omnidl.windows_installer import _ps_quote, _write_uninstaller_script
from omnidl.ytdlp_runner import run_ytdlp_download

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# 1. Staging Workdir — Data-Loss Protection, Pinterest Collision & Playlist Cancel
# ---------------------------------------------------------------------------


def test_staging_strips_id_and_deduplicates_without_clobbering(tmp_path: Path) -> None:
    assert strip_staging_id_tag("Sample Video __oid_SampleVid01__ [1080p].mp4") == "Sample Video [1080p].mp4"

    # Pre-existing file with the clean name
    existing = tmp_path / "Pinterest Image.jpg"
    existing.write_bytes(b"OLD_IMAGE_BYTES")

    staging = create_staging_dir(tmp_path)
    staged = staging / "Pinterest Image.jpg"
    staged.write_bytes(b"NEW_IMAGE_BYTES")

    committed = commit_staged_file(staged, tmp_path, staging_root=staging, overwrite=False)
    assert committed.name == "Pinterest Image (02).jpg"
    assert existing.read_bytes() == b"OLD_IMAGE_BYTES"
    assert committed.read_bytes() == b"NEW_IMAGE_BYTES"

    # Orphan cleanup removes old staging dirs
    stale = tmp_path / ".omnidl_tmp_99999_deadbeef"
    stale.mkdir()
    old_ts = 1_000_000.0
    os.utime(stale, (old_ts, old_ts))
    assert cleanup_orphaned_staging_dirs(tmp_path, max_age_seconds=60.0) >= 1
    assert not stale.exists()


def test_gallery_audio_only_never_deletes_preexisting_user_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reproduces the real-world C3 Audio-Only data-loss bug and verifies staging eliminates it."""
    # Pre-existing files in user's output folder
    old_photo = tmp_path / "Sample Post (01).jpg"
    old_video = tmp_path / "Sample Post (02).mp4"
    old_photo.write_bytes(b"USER_ORIGINAL_PHOTO")
    old_video.write_bytes(b"USER_ORIGINAL_VIDEO")

    fake_album = PublicInstagramAlbum(
        shortcode="SamplePost123",
        title="Sample Post",
        uploader="sample_creator",
        slides=[
            PublicInstagramSlide(index=1, url="https://cdn.example.com/slide1.jpg", is_video=False),
            PublicInstagramSlide(index=2, url="https://cdn.example.com/slide2.mp4", is_video=True),
        ],
    )
    monkeypatch.setattr("omnidl.gallery_engine.fetch_instagram_public_album", lambda _u, **_kw: fake_album)

    class _FakeResp:
        def __init__(self, payload: bytes, ct: str) -> None:
            self._buf = io.BytesIO(payload)
            self.headers = {"Content-Type": ct, "Content-Length": str(len(payload))}

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def geturl(self) -> str:
            return "https://cdn.example.com/media"

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: object) -> None:
            pass

    class _FakeOpener:
        def open(self, req: urllib.request.Request, timeout: float = 15.0) -> _FakeResp:
            if req.full_url.endswith(".mp4"):
                return _FakeResp(b"FRESH_VIDEO", "video/mp4")
            return _FakeResp(b"FRESH_IMAGE", "image/jpeg")

    monkeypatch.setattr("omnidl.gallery_engine._build_ssl_opener", lambda _p=None: _FakeOpener())

    def _fake_convert_audio(src: Path, _ff: Path, fmt: AudioFormat, _br: str, **_kw: object) -> Path:
        out = src.with_suffix(f".{fmt.value}")
        out.write_bytes(b"EXTRACTED_AUDIO")
        src.unlink(missing_ok=True)
        return out

    monkeypatch.setattr("omnidl.gallery_engine.convert_to_audio", _fake_convert_audio)

    fake_ff = tmp_path / "ffmpeg.exe"
    fake_ff.write_bytes(b"ff")
    ff_info = FFmpegInfo(ffmpeg_path=fake_ff, ffprobe_path=None, source="test")

    req = DownloadRequest(
        url="https://www.instagram.com/p/SamplePost123/",
        mode=DownloadMode.AUDIO,
        audio_format=AudioFormat.MP3,
        output_dir=tmp_path,
        playlist_subfolder=False,
        overwrite=False,
    )
    res = download_gallery(req, ffmpeg_info=ff_info)
    assert res.success is True
    assert res.mode == DownloadMode.AUDIO
    # Pre-existing user photo & video MUST remain completely untouched!
    assert old_photo.read_bytes() == b"USER_ORIGINAL_PHOTO"
    assert old_video.read_bytes() == b"USER_ORIGINAL_VIDEO"
    assert len(res.output_files) == 1
    assert res.output_files[0].suffix == ".mp3"
    assert res.output_files[0].parent == tmp_path


def test_ytdlp_mid_playlist_cancel_preserves_completed_items(tmp_path: Path) -> None:
    cancel_ev = threading.Event()
    ff_info = FFmpegInfo(ffmpeg_path=None, ffprobe_path=None, source="not found")

    class _FakeYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self._opts = opts

        def __enter__(self) -> _FakeYDL:
            return self

        def __exit__(self, *_a: object) -> None:
            pass

        def extract_info(self, _url: str, download: bool = True) -> dict[str, Any]:
            stage_dir = Path(self._opts["outtmpl"]).parent
            hook = self._opts["progress_hooks"][0]

            # Item 1 completes cleanly in staging and fires yt-dlp post_hook before Item 2 opens a socket
            f1 = stage_dir / "01 - First Video __oid_Vid01__.mp4"
            f1.write_bytes(b"COMPLETED_ITEM_1")
            hook({"status": "downloading", "filename": str(f1), "info_dict": {"playlist_index": 1, "n_entries": 2}})
            hook({"status": "finished", "filename": str(f1), "info_dict": {"playlist_index": 1, "n_entries": 2}})
            post_hook = self._opts["post_hooks"][0]
            post_hook(str(f1))

            # Item 2 starts (triggers commit of Item 1!), then gets cancelled mid-download
            f2 = stage_dir / "02 - Second Video __oid_Vid02__.mp4.part"
            f2.write_bytes(b"PARTIAL_ITEM_2")
            hook({"status": "downloading", "filename": str(f2), "info_dict": {"playlist_index": 2, "n_entries": 2}})
            cancel_ev.set()
            hook({"status": "downloading", "filename": str(f2), "info_dict": {"playlist_index": 2, "n_entries": 2}})
            return {}

    fake_ytdlp = MagicMock()
    fake_ytdlp.YoutubeDL = _FakeYDL

    req = DownloadRequest(
        url="https://www.youtube.com/playlist?list=PLSample123",
        output_dir=tmp_path,
        allow_playlist=True,
        playlist_subfolder=False,
    )
    out = run_ytdlp_download(
        yt_dlp=fake_ytdlp,
        url=req.url,
        request=req,
        ffmpeg_info=ff_info,
        on_progress=lambda _e: None,
        cancel_event=cancel_ev,
        impersonate_target=None,
        platform="YouTube",
        started=0.0,
    )
    assert isinstance(out, DownloadCancelledError)
    # Completed Item 1 was committed cleanly without __oid__ tag; partial Item 2 and staging dir are gone!
    assert (tmp_path / "01 - First Video.mp4").read_bytes() == b"COMPLETED_ITEM_1"
    assert not list(tmp_path.glob(".omnidl_tmp_*"))
    assert not list(tmp_path.glob("*Second Video*"))


# ---------------------------------------------------------------------------
# 2. HTTP Client SSRF / file:// Blocking & Direct Fallback Validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///C:/Windows/win.ini",
        "ftp://example.com/file.mp4",
        "data:text/plain;base64,SGVsbG8=",
        "http://127.0.0.1:8080/secret",
        "http://localhost/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://192.168.1.1/router",
        "http://2130706433/secret",
        "http://[::1]/secret",
    ],
)
def test_http_client_blocks_ssrf_and_non_http_schemes(bad_url: str) -> None:
    with pytest.raises(ValueError, match="Blocked"):
        validate_http_url(bad_url, resolve_dns=False)

    opener = build_safe_opener()
    with pytest.raises(ValueError, match="Blocked"):
        opener.open(bad_url)


def test_http_client_https_only_and_cross_origin_header_stripping() -> None:
    with pytest.raises(ValueError, match="Blocked"):
        validate_http_url("http://pypi.org/pypi/yt-dlp/json", https_only=True, resolve_dns=False)

    handler = _SafeRedirectHandler(https_only=False, allow_private=True, resolve_dns=False)
    orig_req = urllib.request.Request(
        "https://api.spotify.com/v1/playlists/1",
        headers={"Authorization": "Bearer secret_tok", "Cookie": "sid=abc", "Accept": "application/json"},
    )
    redir = handler.redirect_request(
        orig_req, None, 302, "Found", {}, "https://cdn.other-host.example/file"
    )
    assert redir is not None
    all_hdrs = {k.lower(): v for k, v in {**redir.headers, **redir.unredirected_hdrs}.items()}
    assert "authorization" not in all_hdrs
    assert "cookie" not in all_hdrs


def test_direct_stream_rejects_manifests_html_truncated_and_exe_extensions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="manifest"):
        download_direct_stream("https://example.com/live/master.m3u8", tmp_path, "Stream")

    class _MockResp:
        def __init__(self, body: bytes, ct: str, cl: str | None = None, url: str = "https://example.com/x") -> None:
            self._buf = io.BytesIO(body)
            self.headers = {"Content-Type": ct}
            if cl is not None:
                self.headers["Content-Length"] = cl
            self._url = url

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def geturl(self) -> str:
            return self._url

        def __enter__(self) -> _MockResp:
            return self

        def __exit__(self, *_a: object) -> None:
            pass

    # HTML error page rejected
    monkeypatch.setattr(
        "omnidl.fallback_extractor.build_ssl_opener",
        lambda _p=None: MagicMock(open=lambda *_a, **_kw: _MockResp(b"<html>404</html>", "text/html")),
    )
    with pytest.raises(ValueError, match="non-media"):
        download_direct_stream("https://example.com/video.mp4", tmp_path, "Video")

    # Truncated stream (Content-Length mismatch) rejected
    monkeypatch.setattr(
        "omnidl.fallback_extractor.build_ssl_opener",
        lambda _p=None: MagicMock(open=lambda *_a, **_kw: _MockResp(b"short", "video/mp4", cl="9999")),
    )
    with pytest.raises(ValueError, match="Incomplete"):
        download_direct_stream("https://example.com/video.mp4", tmp_path, "Video")

    # Malicious .exe extension sanitized to .mp4 (never saved as .exe!)
    monkeypatch.setattr(
        "omnidl.fallback_extractor.build_ssl_opener",
        lambda _p=None: MagicMock(open=lambda *_a, **_kw: _MockResp(b"REAL_VIDEO_DATA", "video/mp4", cl="15")),
    )
    saved = download_direct_stream("https://example.com/evil.exe", tmp_path, "Clip")
    assert saved.suffix == ".mp4"
    assert not (tmp_path / "Clip.exe").exists()


# ---------------------------------------------------------------------------
# 3. Media Processor (-map attached_pic, 1080p60) + SponsorBlock + Format Selector
# ---------------------------------------------------------------------------


def test_media_processor_maps_exact_video_index_past_attached_pic_and_1080p60(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vid = tmp_path / "sample.mp4"
    vid.write_bytes(b"RAW")
    ff = tmp_path / "ffmpeg.exe"
    fp = tmp_path / "ffprobe.exe"
    ff.write_bytes(b"ff")
    fp.write_bytes(b"fp")

    # Stream 0 is attached_pic (cover), Stream 1 is real VP9 1080p60 video, Stream 2 is audio, Stream 3 is PGS bitmap sub
    probe_json = json.dumps(
        {
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
                {
                    "index": 1,
                    "codec_type": "video",
                    "codec_name": "vp9",
                    "pix_fmt": "yuv420p",
                    "width": 1920,
                    "height": 1080,
                    "avg_frame_rate": "60/1",
                    "disposition": {"attached_pic": 0},
                },
                {"index": 2, "codec_type": "audio", "codec_name": "opus", "channels": 2},
                {"index": 3, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle"},
            ],
            "format": {"tags": {}},
        }
    )
    monkeypatch.setattr(
        "omnidl.media_processor.subprocess.run",
        lambda *_a, **_kw: MagicMock(stdout=probe_json),
    )

    captured_cmd: list[str] = []

    def _fake_run_ff(cmd: list[str], **_kw: object) -> int:
        captured_cmd.extend(cmd)
        Path(cmd[-1]).write_bytes(b"CONVERTED_MP4")
        return 0

    monkeypatch.setattr("omnidl.media_processor.run_cancellable_ffmpeg", _fake_run_ff)

    out = ensure_whatsapp_compatible_mp4(vid, ff, fp)
    assert out == vid
    # Must map exact video stream 0:1 and audio 0:2 (NOT 0:v:0 which would pick attached_pic!)
    assert "0:1" in captured_cmd
    assert "0:2" in captured_cmd
    assert "0:v:0" not in captured_cmd
    # Must NOT map PGS bitmap subtitle or pass -c:s mov_text
    assert "0:3" not in captured_cmd
    assert "mov_text" not in captured_cmd
    # 1080p60 uses H.264 level 4.2
    lvl_idx = captured_cmd.index("-level:v")
    assert captured_cmd[lvl_idx + 1] == "4.2"


def test_sponsorblock_order_4k_format_and_template_traversal_block(tmp_path: Path) -> None:
    ff = tmp_path / "ffmpeg.exe"
    ff.write_bytes(b"ff")
    ff_info = FFmpegInfo(ffmpeg_path=ff, ffprobe_path=None, source="test")

    # SponsorBlock mark MUST run before FFmpegMetadata even if embed_metadata=False
    req = DownloadRequest(
        url="https://example.com/SampleVid01",
        output_dir=tmp_path,
        embed_metadata=False,
        sponsorblock="mark",
        subtitles=True,
    )
    opts = build_ytdlp_options(req, ff_info)
    pp_keys = [pp["key"] for pp in opts["postprocessors"]]
    assert pp_keys.index("SponsorBlock") < pp_keys.index("ModifyChapters")
    assert pp_keys.index("ModifyChapters") < pp_keys.index("FFmpegEmbedSubtitle")
    assert pp_keys.index("ModifyChapters") < pp_keys.index("FFmpegMetadata")
    meta_pp = next(pp for pp in opts["postprocessors"] if pp["key"] == "FFmpegMetadata")
    assert meta_pp["add_chapters"] is True
    assert opts["sleep_interval_subtitles"] == 2

    # 4K / 1440p with compat_mp4=True must NOT restrict to avc1 (which caps YouTube to 1080p)
    fmt_4k = build_format_selector(
        DownloadRequest(url="https://example.com/1", quality=VideoQuality.UHD_4K, compat_mp4=True),
        has_ffmpeg=True,
    )
    assert "vcodec^=avc1" not in fmt_4k
    assert "height<=2160" in fmt_4k

    # Filename template traversal & absolute paths blocked
    for evil_tmpl in ("../escape.mp4", "sub/../../escape.mp4", "/etc/passwd", "C:\\Windows\\evil.mp4"):
        with pytest.raises(ValueError, match="Filename template"):
            build_ytdlp_options(
                DownloadRequest(url="https://example.com/1", output_dir=tmp_path, filename_template=evil_tmpl),
                ff_info,
            )

    # Generic 429 without subtitle context is NOT classified as a subtitle error
    assert is_subtitle_error("HTTP Error 429: Too Many Requests") is False
    assert is_subtitle_error("HTTP Error 429 while fetching timedtext subtitle") is True


# ---------------------------------------------------------------------------
# 4. Updater Security, Stale Overlay Protection & Deno Checksum
# ---------------------------------------------------------------------------


def test_updater_blocks_shadowing_untrusted_host_stale_overlay_and_preserves_gdl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path))

    # 1. Stdlib / app shadowing in wheel is blocked
    evil_whl = tmp_path / "shadow.whl"
    with zipfile.ZipFile(evil_whl, "w") as zf:
        zf.writestr("ssl.py", "print('pwned')")
    with pytest.raises(ValueError, match="Blocked disallowed top-level"):
        _safe_extract_wheel(evil_whl, tmp_path / "extract_out")

    # 2. Untrusted wheel host rejected
    bad_art = WheelArtifact(
        package="yt-dlp",
        version="2099.1.1",
        url="https://evil.example.com/yt_dlp.whl",
        sha256="a" * 64,
    )
    with pytest.raises(ValueError, match="untrusted host"):
        _download_and_verify_wheel(bad_art, tmp_path / "out.whl")

    # 3. Wildcard exact pin '==0.3.*' falls through to releases list instead of 404
    fake_ejs_payload = {
        "releases": {
            "0.3.2": [
                {
                    "packagetype": "bdist_wheel",
                    "filename": "yt_dlp_ejs-0.3.2-py3-none-any.whl",
                    "url": "https://files.pythonhosted.org/ejs-0.3.2.whl",
                    "digests": {"sha256": "b" * 64},
                }
            ]
        }
    }
    monkeypatch.setattr("omnidl.updater._fetch_json", lambda _u, **_kw: fake_ejs_payload)
    resolved_wild = _resolve_ejs_wheel("==0.3.*")
    assert resolved_wild is not None and resolved_wild.version == "0.3.2"

    # 4. Stale overlay (older than bundled) is ignored on activate_engine_overlay()
    overlay = tmp_path / "engine_updates"
    (overlay / "yt_dlp").mkdir(parents=True)
    (overlay / "manifest.json").write_text(json.dumps({"yt_dlp_version": "2020.01.01"}), encoding="utf-8")
    monkeypatch.setattr(
        "omnidl.updater._get_bundled_dist_version",
        lambda d, _o: "2026.12.12" if d == "yt-dlp" else "1.30.0",
    )
    assert activate_engine_overlay() is False

    # 5. Partial update preserves existing gallery_dl inside overlay
    (overlay / "gallery_dl").mkdir(parents=True, exist_ok=True)
    (overlay / "gallery_dl" / "__init__.py").write_text("# existing gdl\n", encoding="utf-8")
    (overlay / "manifest.json").write_text(
        json.dumps({"yt_dlp_version": "2026.12.12", "gallery_dl_version": "1.32.23"}),
        encoding="utf-8",
    )
    good_whl = tmp_path / "yt_dlp-2099.2.1-py3-none-any.whl"
    with zipfile.ZipFile(good_whl, "w") as zf:
        zf.writestr("yt_dlp/__init__.py", "# new ytdlp\n")
    whl_bytes = good_whl.read_bytes()
    monkeypatch.setattr("omnidl.updater._download_and_verify_wheel", lambda _a, dest, **_kw: dest.write_bytes(whl_bytes))
    chk = UpdateCheckResult(
        current_version="2026.12.12",
        latest_version="2099.2.1",
        update_available=True,
        artifacts=[
            WheelArtifact("yt-dlp", "2099.2.1", "https://files.pythonhosted.org/y.whl", hashlib.sha256(whl_bytes).hexdigest())
        ],
    )
    res = install_update(chk)
    assert res.success is True
    assert (overlay / "gallery_dl" / "__init__.py").is_file()


def test_deno_download_rejects_sha256_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("deno.exe", b"TAMPERED_BINARY")
    zip_bytes = buf.getvalue()

    class _Resp:
        def __init__(self) -> None:
            self._b = io.BytesIO(zip_bytes)

        def read(self, n: int = -1) -> bytes:
            return self._b.read(n)

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *_a: object) -> None:
            pass

    monkeypatch.setattr(
        "omnidl.js_runtime.build_ssl_opener",
        lambda *_a, **_kw: MagicMock(open=lambda *_x, **_y: _Resp()),
    )
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        download_windows_deno_binary(tmp_path, expected_sha256="0" * 64)


# ---------------------------------------------------------------------------
# 5. Installer, Licenses & WebUI Security Guards
# ---------------------------------------------------------------------------


def test_installer_licenses_and_uninstaller_quoting(tmp_path: Path) -> None:
    assert (REPO_ROOT / "THIRD_PARTY_LICENSES.txt").is_file()
    iss = (REPO_ROOT / "installer" / "omnidl.iss").read_text(encoding="utf-8")
    assert "DirExistsWarning=no" in iss
    assert "DisableDirPage=auto" in iss
    assert "THIRD_PARTY_LICENSES.txt" in iss

    # Smart Unicode quote escaping
    assert _ps_quote("O\u2019Connor") == "O\u2019\u2019Connor"

    # Uninstaller handles spaces, percent signs, CWD change, and exact CRLF (no \r\r\n)
    space_dir = tmp_path / "Sample User 100%" / "OmniDL"
    space_dir.mkdir(parents=True)
    cmd = _write_uninstaller_script(
        space_dir,
        tmp_path / "Start" / "OmniDL.lnk",
        tmp_path / "Desktop" / "OmniDL.lnk",
    )
    raw_bytes = cmd.read_bytes()
    assert b"\r\r\n" not in raw_bytes
    text = raw_bytes.decode("utf-8")
    assert 'cd /d "%TEMP%"' in text
    assert 'rmdir /s /q "!OMNIDL_DIR!"' in text
    assert "100%%" in text


def test_webui_csp_bridge_guards_and_cookie_read_cap(tmp_path: Path) -> None:
    html = (REPO_ROOT / "src" / "omnidl" / "webui" / "static" / "index.html").read_text(encoding="utf-8")
    assert "Content-Security-Policy" in html
    assert 'referrerpolicy="no-referrer"' in html

    svc = OmniDLService(config_path=tmp_path / "config.json")
    bridge = WebUIBridge(svc)

    # 1. JS cannot mutate ffmpeg_location
    upd = bridge.update_settings({"ffmpeg_location": "C:\\evil.exe"})
    assert upd["ok"] is False

    # 2. Unapproved cookies_file cannot trigger auto_delete_cookies_file
    arbitrary = tmp_path / "important.txt"
    arbitrary.write_text("precious", encoding="utf-8")
    sanitized = bridge._sanitize_bridge_cookies_delete(
        {"cookies_file": str(arbitrary), "auto_delete_cookies_file": True}
    )
    assert sanitized["auto_delete_cookies_file"] is False

    # 3. open_path(file, is_folder=True) rejects files
    f = tmp_path / "file.txt"
    f.write_text("x", encoding="utf-8")
    assert bridge.open_path(str(f), is_folder=True)["ok"] is False

    # 4. start_download and queue_start blocked while _installing_update is True
    bridge._installing_update = True
    assert bridge.start_download({"url": "https://example.com/1"})["ok"] is False
    assert bridge.queue_start()["ok"] is False
    bridge._installing_update = False

    # 5. validate_netscape_cookies_file caps read to 64 KiB cleanly
    big = tmp_path / "cookies.txt"
    big.write_bytes(b"# Netscape HTTP Cookie File\n" + (b"x" * (200 * 1024)))
    assert validate_netscape_cookies_file(big) is None
