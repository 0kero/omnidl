"""Group 1 core hardening & coverage tests (100% synthetic data only).

Covers media_processor, updater, fallback_extractor, engine, ytdlp_runner,
spotify_pipeline, size_estimator, and subtitle_service.
"""

from __future__ import annotations

import hashlib
import io
import json
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest

from omnidl.errors import DownloadCancelledError, StorageError, UnavailableMediaError
from omnidl.fallback_extractor import (
    FallbackMedia,
    download_direct_stream,
    extract_media_from_html,
    fetch_and_extract_fallback,
)
from omnidl.ffmpeg_resolver import FFmpegInfo
from omnidl.media_processor import (
    convert_to_audio,
    ensure_whatsapp_compatible_mp4,
    merge_video_and_audio,
    normalize_clipped_container,
    run_cancellable_ffmpeg,
)
from omnidl.models import (
    AudioFormat,
    ClipRange,
    DownloadMode,
    DownloadRequest,
    DownloadResult,
    FormatOption,
    ImageFormat,
    MediaInfo,
    PlaylistEntry,
    ProgressEvent,
    VideoQuality,
)
from omnidl.size_estimator import estimate_download_size, format_size_bytes
from omnidl.spotify_pipeline import run_spotify_download
from omnidl.spotify_resolver import SpotifyCollection, SpotifyTrack
from omnidl.subtitle_service import is_subtitle_error, prepare_smart_subtitles
from omnidl.updater import (
    UpdateCheckResult,
    WheelArtifact,
    _download_and_verify_wheel,
    _fetch_json,
    _resolve_ejs_wheel,
    check_for_app_update,
    install_update,
    is_using_overlay,
    reset_engine_overlay,
)
from omnidl.ytdlp_runner import run_ytdlp_download


# ------------------------------------------------------------------
# 1. media_processor.py
# ------------------------------------------------------------------
def test_media_processor_atomic_audio_and_safe_replace_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ff = tmp_path / "ffmpeg.exe"
    fp = tmp_path / "ffprobe.exe"
    ff.write_bytes(b"ff")
    fp.write_bytes(b"fp")

    # 1. convert_to_audio: zero-byte output preserves source & removes temp file
    src_mp4 = tmp_path / "sample.mp4"
    src_mp4.write_bytes(b"original-video")

    def _empty_ff(cmd: list[str], cancel_event: Any = None) -> int:
        Path(cmd[-1]).write_bytes(b"")
        return 0

    monkeypatch.setattr("omnidl.media_processor.run_cancellable_ffmpeg", _empty_ff)
    out_empty = convert_to_audio(src_mp4, ff, AudioFormat.MP3, "320")
    assert out_empty == src_mp4
    assert src_mp4.is_file()
    assert not (tmp_path / "sample.omnidl_audio.mp3").exists()

    # 2. convert_to_audio: valid output atomically replaces dest and removes source
    def _good_ff(cmd: list[str], cancel_event: Any = None) -> int:
        Path(cmd[-1]).write_bytes(b"ID3-audio-bytes")
        return 0

    monkeypatch.setattr("omnidl.media_processor.run_cancellable_ffmpeg", _good_ff)
    out_mp3 = convert_to_audio(src_mp4, ff, AudioFormat.MP3, "320")
    assert out_mp3 == tmp_path / "sample.mp3"
    assert out_mp3.read_bytes() == b"ID3-audio-bytes"
    assert not src_mp4.exists()
    assert not (tmp_path / "sample.omnidl_audio.mp3").exists()

    # 3. merge_video_and_audio: PermissionError in _atomic_replace MUST preserve original .webm & .m4a!
    vid_webm = tmp_path / "clip.webm"
    aud_m4a = tmp_path / "clip.m4a"
    vid_webm.write_bytes(b"webm-video")
    aud_m4a.write_bytes(b"m4a-audio")
    monkeypatch.setattr(
        "omnidl.media_processor._atomic_replace",
        lambda src, dst: (_ for _ in ()).throw(PermissionError("locked")),
    )
    res_merge_fail = merge_video_and_audio(vid_webm, aud_m4a, ff)
    assert res_merge_fail == vid_webm
    assert vid_webm.is_file() and aud_m4a.is_file()
    assert not (tmp_path / "clip.omnidl_merged.mp4").exists()

    # 4. ensure_whatsapp_compatible_mp4: PermissionError in _atomic_replace MUST preserve original .webm!
    probe_json = json.dumps(
        {
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "vp9",
                    "pix_fmt": "yuv420p",
                    "width": 1081,
                    "height": 1920,
                    "sample_aspect_ratio": "4:3",
                },
                {"codec_type": "audio", "codec_name": "opus", "channels": 2},
                {"codec_type": "subtitle", "codec_name": "webvtt"},
            ],
            "format": {"tags": {"major_brand": "isom"}},
        }
    )

    class _FakeProbe:
        stdout = probe_json

    monkeypatch.setattr("omnidl.media_processor.subprocess.run", lambda *a, **kw: _FakeProbe())
    res_compat_fail = ensure_whatsapp_compatible_mp4(vid_webm, ff, fp)
    assert res_compat_fail == vid_webm
    assert vid_webm.is_file()
    assert not (tmp_path / "clip.omnidl_compat.mp4").exists()

    # 5. normalize_clipped_container skips unsupported ext & succeeds on valid mp4
    txt = tmp_path / "note.txt"
    txt.write_text("hi", encoding="utf-8")
    assert normalize_clipped_container(txt, ff) is False
    monkeypatch.undo()
    monkeypatch.setattr("omnidl.media_processor.run_cancellable_ffmpeg", _good_ff)
    clip_mp4 = tmp_path / "trimmed.mp4"
    clip_mp4.write_bytes(b"old-clip")
    assert normalize_clipped_container(clip_mp4, ff) is True
    assert clip_mp4.read_bytes() == b"ID3-audio-bytes"

    # 6. run_cancellable_ffmpeg terminates process on cancel_event
    ev = threading.Event()
    ev.set()
    terminated = {"yes": False}

    class _FakeProc:
        returncode = 0

        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            terminated["yes"] = True

        def wait(self, timeout: float = 1.0) -> int:
            return 0

    monkeypatch.setattr("omnidl.media_processor.subprocess.Popen", lambda *a, **kw: _FakeProc())
    with pytest.raises(DownloadCancelledError):
        run_cancellable_ffmpeg(["ffmpeg"], cancel_event=ev)
    assert terminated["yes"] is True


# ------------------------------------------------------------------
# 2. updater.py
# ------------------------------------------------------------------
def test_updater_https_size_cap_ejs_ranges_and_setup_preference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))

    # 1. is_using_overlay recognizes gallery_dl-only overlay
    gdl_overlay = tmp_path / "data" / "engine_updates" / "gallery_dl"
    gdl_overlay.mkdir(parents=True)
    assert is_using_overlay() is True
    reset_engine_overlay()
    assert is_using_overlay() is False

    # 2. _download_and_verify_wheel: blocks http://, enforces max_bytes, verifies SHA-256
    http_art = WheelArtifact("yt-dlp", "1.0", "http://example.com/a.whl", "0" * 64)
    with pytest.raises(ValueError, match="non-HTTPS"):
        _download_and_verify_wheel(http_art, tmp_path / "a.whl")

    whl_bytes = b"sample-wheel-payload"
    good_sha = hashlib.sha256(whl_bytes).hexdigest()

    class _FakeResp:
        def __init__(self, data: bytes) -> None:
            self._buf = io.BytesIO(data)

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *a: object) -> None:
            pass

    class _FakeOpener:
        body = whl_bytes

        def open(self, req: Any, timeout: float = 15.0) -> _FakeResp:
            return _FakeResp(self.body)

    monkeypatch.setattr("omnidl.updater.build_ssl_opener", lambda proxy=None: _FakeOpener())

    https_art = WheelArtifact("yt-dlp", "1.0", "https://files.pythonhosted.org/a.whl", good_sha)
    with pytest.raises(ValueError, match="maximum allowed size"):
        _download_and_verify_wheel(https_art, tmp_path / "big.whl", max_bytes=5)
    assert not (tmp_path / "big.whl").exists()
    assert not (tmp_path / "big.whl.part").exists()

    bad_sha_art = WheelArtifact("yt-dlp", "1.0", "https://files.pythonhosted.org/a.whl", "f" * 64)
    with pytest.raises(ValueError, match="SHA-256 checksum mismatch"):
        _download_and_verify_wheel(bad_sha_art, tmp_path / "bad.whl")
    assert not (tmp_path / "bad.whl").exists()

    ok_dest = tmp_path / "ok.whl"
    _download_and_verify_wheel(https_art, ok_dest)
    assert ok_dest.read_bytes() == whl_bytes

    # 3. _fetch_json & _resolve_ejs_wheel (exact pin + range + unpinned)
    _FakeOpener.body = json.dumps(
        {
            "info": {"version": "0.9.0"},
            "urls": [
                {
                    "packagetype": "bdist_wheel",
                    "filename": "yt_dlp_ejs-0.9.0-py3-none-any.whl",
                    "url": "https://files.pythonhosted.org/ejs-0.9.0.whl",
                    "digests": {"sha256": "a" * 64},
                }
            ],
            "releases": {
                "0.8.5": [
                    {
                        "packagetype": "bdist_wheel",
                        "filename": "yt_dlp_ejs-0.8.5-py3-none-any.whl",
                        "url": "https://files.pythonhosted.org/ejs-0.8.5.whl",
                        "digests": {"sha256": "b" * 64},
                    }
                ],
                "0.10.0": [
                    {
                        "packagetype": "bdist_wheel",
                        "filename": "yt_dlp_ejs-0.10.0-py3-none-any.whl",
                        "url": "https://files.pythonhosted.org/ejs-0.10.0.whl",
                        "digests": {"sha256": "c" * 64},
                    }
                ],
            },
        }
    ).encode("utf-8")
    assert _fetch_json("https://pypi.org/pypi/yt-dlp-ejs/json")["info"]["version"] == "0.9.0"
    exact_art = _resolve_ejs_wheel("==0.9.0")
    assert exact_art is not None and exact_art.version == "0.9.0"
    range_art = _resolve_ejs_wheel(">=0.8.0,<0.10.0")
    assert range_art is not None and range_art.version == "0.8.5"
    unpinned_art = _resolve_ejs_wheel(None)
    assert unpinned_art is not None and unpinned_art.version == "0.9.0"

    # 4. check_for_app_update prefers Setup.exe even when ZIP appears first in assets
    _FakeOpener.body = json.dumps(
        {
            "tag_name": "v3.3.0",
            "html_url": "https://example.com/releases/tag/v3.3.0",
            "name": "OmniDL v3.3.0",
            "assets": [
                {
                    "name": "OmniDL-v3.3.0-Windows.zip",
                    "browser_download_url": "https://example.com/OmniDL-v3.3.0-Windows.zip",
                },
                {
                    "name": "OmniDL-v3.3.0-Setup.exe",
                    "browser_download_url": "https://example.com/OmniDL-v3.3.0-Setup.exe",
                },
            ],
        }
    ).encode("utf-8")
    app_chk = check_for_app_update("3.2.0")
    assert app_chk.update_available is True
    assert app_chk.download_url.endswith("Setup.exe")

    # 5. install_update up-to-date message includes gallery-dl version
    up_to_date = install_update(
        UpdateCheckResult(
            current_version="2026.12.12",
            latest_version="2026.12.12",
            update_available=False,
            artifacts=[],
            gallery_dl_current="1.32.23",
            gallery_dl_latest="1.32.23",
        )
    )
    assert up_to_date.success is True and up_to_date.updated is False
    assert "gallery-dl v1.32.23" in up_to_date.message


# ------------------------------------------------------------------
# 3. fallback_extractor.py
# ------------------------------------------------------------------
def test_fallback_extractor_html_ranking_precancel_and_streaming(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. HTML extraction ranks HLS/MP4 ahead of preview/thumb
    html = """
    <html><head>
      <meta property="og:title" content="Sample Page" />
      <meta property="og:image" content="/poster.jpg" />
      <script type="application/ld+json">
        [{"@type": "VideoObject", "contentUrl": "https://example.com/video_preview.mp4"}]
      </script>
    </head><body>
      <video><source src="https://example.com/master_1080.m3u8" /></video>
    </body></html>
    """
    fb = extract_media_from_html(html, "https://example.com/watch")
    assert fb.title == "Sample Page"
    assert fb.candidates[0].endswith("master_1080.m3u8")
    assert fb.thumbnail_url == "https://example.com/poster.jpg"

    # 2. Direct media URL fast-path
    direct_fb = fetch_and_extract_fallback("https://example.com/files/sample.mp4")
    assert direct_fb.candidates == ["https://example.com/files/sample.mp4"]

    # 3. Pre-cancelled download_direct_stream raises BEFORE touching network
    cancel_ev = threading.Event()
    cancel_ev.set()
    monkeypatch.setattr(
        "omnidl.fallback_extractor.build_ssl_opener",
        lambda proxy=None: (_ for _ in ()).throw(AssertionError("must not open network")),
    )
    with pytest.raises(DownloadCancelledError):
        download_direct_stream(
            "https://example.com/v.mp4", tmp_path, "Sample", cancel_event=cancel_ev
        )

    # 4. Streaming download reports progress & deduplicates existing filename
    class _StreamResp:
        headers = {"Content-Type": "video/mp4", "Content-Length": "10"}

        def __init__(self) -> None:
            self._buf = io.BytesIO(b"0123456789")

        def geturl(self) -> str:
            return "https://example.com/stream.mp4"

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self) -> _StreamResp:
            return self

        def __exit__(self, *a: object) -> None:
            pass

    class _StreamOpener:
        def open(self, req: Any, timeout: float = 20.0) -> _StreamResp:
            return _StreamResp()

    monkeypatch.setattr("omnidl.fallback_extractor.build_ssl_opener", lambda proxy=None: _StreamOpener())
    vid_fb = fetch_and_extract_fallback("https://example.com/embed")
    assert vid_fb.candidates == ["https://example.com/stream.mp4"]

    (tmp_path / "Sample.mp4").write_bytes(b"existing")
    events: list[ProgressEvent] = []
    out_p = download_direct_stream(
        "https://example.com/stream.mp4",
        tmp_path,
        "Sample",
        overwrite=False,
        on_progress=events.append,
    )
    assert out_p.name == "Sample (2).mp4"
    assert out_p.read_bytes() == b"0123456789"
    assert any(ev.percent == 100.0 for ev in events)


# ------------------------------------------------------------------
# 4. engine.py & ytdlp_runner.py
# ------------------------------------------------------------------
def test_engine_and_ytdlp_runner_fallback_compat_and_cancel_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnidl.engine import DownloadEngine, preflight_storage_check

    # 1. preflight_storage_check detects low disk space
    monkeypatch.setattr(
        "omnidl.engine.shutil.disk_usage",
        lambda _p: type("U", (), {"free": 1024})(),
    )
    with pytest.raises(StorageError, match="Low disk space"):
        preflight_storage_check(tmp_path, min_free_bytes=50 * 1024 * 1024)
    monkeypatch.undo()

    # 2. _run_fallback_download runs WhatsApp MP4 check on Tier-2 direct stream video
    saved_webm = tmp_path / "fallback.webm"
    saved_webm.write_bytes(b"webm")
    compat_called: list[Path] = []
    monkeypatch.setattr(
        "omnidl.engine.fetch_and_extract_fallback",
        lambda url, proxy=None: FallbackMedia(url, "Fallback Clip", ["https://example.com/v.webm"]),
    )
    monkeypatch.setattr("omnidl.engine.download_direct_stream", lambda *a, **kw: saved_webm)

    ff = tmp_path / "ffmpeg.exe"
    fp = tmp_path / "ffprobe.exe"
    ff.write_bytes(b"ff")
    fp.write_bytes(b"fp")
    ff_info = FFmpegInfo(ffmpeg_path=ff, ffprobe_path=fp, source="bundled")

    eng = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(
        eng,
        "_run_ytdlp_download",
        lambda **kw: UnavailableMediaError("unsupported"),
    )
    monkeypatch.setattr(
        eng,
        "_ensure_whatsapp_compatible_mp4",
        lambda p, *a, **kw: compat_called.append(p) or p,
    )
    fb_res = eng._run_fallback_download(
        yt_dlp=None,
        url="https://example.com/page",
        request=DownloadRequest(url="https://example.com/page", output_dir=tmp_path, compat_mp4=True),
        ffmpeg_info=ff_info,
        on_progress=lambda ev: None,
        cancel_event=None,
        platform="Web",
        started=0.0,
    )
    assert fb_res is not None and fb_res.success is True
    assert compat_called == [saved_webm]

    # 3. ytdlp_runner: archive skip (info=None) & cancel during compat_mp4 cleans up newly created file
    out_dir = tmp_path / "runner_out"
    out_dir.mkdir()
    keep_file = out_dir / "old_completed.mp4"
    keep_file.write_bytes(b"keep")
    new_file = out_dir / "fresh_video.mp4"

    class _SkipYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

        def __enter__(self) -> _SkipYDL:
            return self

        def __exit__(self, *a: object) -> None:
            pass

        def extract_info(self, url: str, download: bool = True) -> None:
            return None

    skip_res = run_ytdlp_download(
        yt_dlp=type("M", (), {"YoutubeDL": _SkipYDL}),
        url="https://example.com/v1",
        request=DownloadRequest(url="https://example.com/v1", output_dir=out_dir),
        ffmpeg_info=ff_info,
        on_progress=lambda ev: None,
        cancel_event=None,
        impersonate_target=None,
        platform="Web",
        started=0.0,
    )
    assert isinstance(skip_res, DownloadResult) and skip_res.skipped is True

    cancel_ev = threading.Event()

    class _ProduceThenCancelYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

        def __enter__(self) -> _ProduceThenCancelYDL:
            return self

        def __exit__(self, *a: object) -> None:
            pass

        def extract_info(self, url: str, download: bool = True) -> dict[str, Any]:
            new_file.write_bytes(b"newly-downloaded")
            for hook in self.opts.get("progress_hooks") or []:
                hook(
                    {
                        "status": "downloading",
                        "filename": str(new_file),
                        "downloaded_bytes": 10,
                        "total_bytes": 10,
                    }
                )
                hook({"status": "finished", "filename": str(new_file)})
            cancel_ev.set()
            return {"title": "Fresh", "filepath": str(new_file)}

    cancelled_out = run_ytdlp_download(
        yt_dlp=type("M", (), {"YoutubeDL": _ProduceThenCancelYDL}),
        url="https://example.com/v2",
        request=DownloadRequest(url="https://example.com/v2", output_dir=out_dir, compat_mp4=True),
        ffmpeg_info=ff_info,
        on_progress=lambda ev: None,
        cancel_event=cancel_ev,
        impersonate_target=None,
        platform="Web",
        started=0.0,
    )
    assert isinstance(cancelled_out, DownloadCancelledError)
    assert keep_file.is_file()
    assert not new_file.exists()


# ------------------------------------------------------------------
# 5. spotify_pipeline.py, size_estimator.py, subtitle_service.py
# ------------------------------------------------------------------
def test_spotify_pipeline_archive_skip_size_estimator_and_subtitles(
    tmp_path: Path,
) -> None:
    # 1. Spotify pipeline treats archived skipped tracks as skipped=True (NOT failed!)
    class _SearchYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            pass

        def __enter__(self) -> _SearchYDL:
            return self

        def __exit__(self, *a: object) -> None:
            pass

        def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
            return {"entries": [{"id": "SampleVid01", "title": "Song A", "duration": 180}]}

    col = SpotifyCollection(
        kind="playlist",
        spotify_id="PLSkip1",
        title="Archive Mix",
        tracks=[SpotifyTrack(title="Song A", artists=["Artist"], duration_seconds=180.0)],
    )
    ff_info = FFmpegInfo(ffmpeg_path=None, ffprobe_path=None, source="missing")

    sp_skip_res = run_spotify_download(
        yt_dlp=type("M", (), {"YoutubeDL": _SearchYDL}),
        url="https://open.spotify.com/playlist/PLSkip1",
        request=DownloadRequest(
            url="https://open.spotify.com/playlist/PLSkip1",
            mode=DownloadMode.AUDIO,
            output_dir=tmp_path,
        ),
        ffmpeg_info=ff_info,
        on_progress=lambda ev: None,
        cancel_event=None,
        started=0.0,
        run_ytdlp_fn=lambda **kw: DownloadResult(
            success=True, url=kw["url"], mode=DownloadMode.AUDIO, skipped=True
        ),
        failure_result_fn=lambda u, r, p, s, e: DownloadResult(
            success=False, url=u, mode=r.mode, error_category=e.category, error_message=str(e)
        ),
        fetch_metadata_fn=lambda url, proxy=None: col,
    )
    assert sp_skip_res.success is True
    assert sp_skip_res.skipped is True
    assert sp_skip_res.failed_items == []

    # Invalid range returns invalid_range cleanly
    sp_bad_range = run_spotify_download(
        yt_dlp=type("M", (), {"YoutubeDL": _SearchYDL}),
        url="https://open.spotify.com/playlist/PLSkip1",
        request=DownloadRequest(
            url="https://open.spotify.com/playlist/PLSkip1",
            mode=DownloadMode.AUDIO,
            output_dir=tmp_path,
            playlist_items="bad-range",
        ),
        ffmpeg_info=ff_info,
        on_progress=lambda ev: None,
        cancel_event=None,
        started=0.0,
        run_ytdlp_fn=lambda **kw: None,
        failure_result_fn=lambda u, r, p, s, e: DownloadResult(success=False, url=u, mode=r.mode),
        fetch_metadata_fn=lambda url, proxy=None: col,
    )
    assert sp_bad_range.error_category == "invalid_range"

    # 2. size_estimator edge cases: WAV, FLAC, VBR, live, clip, playlist fallback, TB formatting
    assert format_size_bytes(512, exact=True) == "512 B"
    assert "TB" in format_size_bytes(2 * 1024**4, exact=False)

    live_info = MediaInfo(url="https://example.com/live", title="Live", is_live=True)
    assert estimate_download_size(live_info, mode=DownloadMode.VIDEO).label == "Live stream"

    single_vid = MediaInfo(
        url="https://example.com/v1",
        title="Sample",
        duration_seconds=100.0,
        formats=[
            FormatOption(
                format_id="137",
                ext="mp4",
                resolution="1920x1080",
                height=1080,
                vcodec="avc1",
                acodec="none",
                vbr=4000.0,
            ),
            FormatOption(
                format_id="140",
                ext="m4a",
                resolution="audio only",
                vcodec="none",
                acodec="mp4a",
                abr=128.0,
            ),
        ],
    )
    assert "WAV" in estimate_download_size(
        single_vid, mode=DownloadMode.AUDIO, audio_format=AudioFormat.WAV, clip=ClipRange(10, 40)
    ).detail
    assert "FLAC" in estimate_download_size(
        single_vid, mode=DownloadMode.AUDIO, audio_format=AudioFormat.FLAC
    ).detail
    assert "Best VBR" in estimate_download_size(
        single_vid, mode=DownloadMode.AUDIO, audio_format=AudioFormat.MP3, audio_bitrate="0"
    ).detail
    assert "MP4" in estimate_download_size(
        single_vid, mode=DownloadMode.VIDEO, quality=VideoQuality.FHD_1080
    ).detail
    assert estimate_download_size(single_vid, mode=DownloadMode.IMAGE, image_format=ImageFormat.PNG).label == "1 photo"

    pl_info = MediaInfo(
        url="https://example.com/pl",
        title="Sample PL",
        is_playlist=True,
        playlist_count=3,
        playlist_entries=[
            PlaylistEntry(index=1, title="A", duration_seconds=60.0),
            PlaylistEntry(index=2, title="B", duration_seconds=None),
            PlaylistEntry(index=3, title="C", duration_seconds=60.0),
        ],
    )
    pl_vid_est = estimate_download_size(
        pl_info, mode=DownloadMode.VIDEO, quality=VideoQuality.HD_720, playlist_items="1-2"
    )
    assert pl_vid_est.bytes_estimate is not None and "2 of 3 items" in pl_vid_est.detail
    pl_aud_est = estimate_download_size(
        pl_info, mode=DownloadMode.AUDIO, audio_format=AudioFormat.FLAC
    )
    assert pl_aud_est.bytes_estimate is not None and "FLAC" in pl_aud_est.detail

    # 3. subtitle_service: cookies, proxy, impersonate, skipped langs, and exception fallback
    assert is_subtitle_error("HTTP Error 429: Too Many Requests") is False
    assert is_subtitle_error("HTTP Error 429: Too Many Requests (timedtext)") is True
    assert is_subtitle_error("generic failure") is False

    seen_probe_opts: dict[str, Any] = {}

    class _SubProbeYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            seen_probe_opts.update(opts)

        def __enter__(self) -> _SubProbeYDL:
            return self

        def __exit__(self, *a: object) -> None:
            pass

        def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
            return {"subtitles": {"en": []}, "automatic_captions": {}}

    msgs: list[str] = []
    req_sub = DownloadRequest(
        url="https://example.com/v1",
        mode=DownloadMode.VIDEO,
        output_dir=tmp_path,
        subtitles=True,
        subtitle_langs=["en", "ar"],
        cookies_from_browser="firefox",
        proxy="http://127.0.0.1:8080",
    )
    updated_req, plan = prepare_smart_subtitles(
        yt_dlp=type("M", (), {"YoutubeDL": _SubProbeYDL}),
        effective_url=req_sub.url,
        effective_request=req_sub,
        effective_allow_playlist=False,
        impersonate_target="chrome",
        on_progress=lambda ev: msgs.append(ev.message),
    )
    assert seen_probe_opts["cookiesfrombrowser"] == ("firefox",)
    assert seen_probe_opts["proxy"] == "http://127.0.0.1:8080"
    assert seen_probe_opts["impersonate"] == "chrome"
    assert updated_req.subtitle_langs == ["en"]
    assert plan is not None and "ar" in plan.skipped_langs
    assert any("not available: ar" in m for m in msgs)

    # Playlist mode drops write_auto_subtitles cleanly
    pl_req_out, _ = prepare_smart_subtitles(
        yt_dlp=type("M", (), {"YoutubeDL": _SubProbeYDL}),
        effective_url=req_sub.url,
        effective_request=req_sub,
        effective_allow_playlist=True,
        impersonate_target=None,
        on_progress=lambda ev: None,
    )
    assert pl_req_out.write_auto_subtitles is False

    # Keep zipfile import exercised for wheel sanity
    assert zipfile.ZIP_DEFLATED > 0
