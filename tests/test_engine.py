"""Tests for DownloadEngine orchestration, cancellation, fallback, and batch mode."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from omnidl.engine import DownloadEngine
from omnidl.fallback_extractor import FallbackMedia
from omnidl.models import (
    AudioFormat,
    DownloadMode,
    DownloadRequest,
    ProgressEvent,
    VideoQuality,
)


class _FakeYDL:
    """Stub replacement for yt_dlp.YoutubeDL."""

    behavior: Any = None

    def __init__(self, opts: dict[str, Any]) -> None:
        self.opts = opts

    def __enter__(self) -> _FakeYDL:
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def extract_info(self, url: str, download: bool = True) -> dict[str, Any] | None:
        return self.behavior(self.opts, url, download)


class _FakeYtDlpModule:
    YoutubeDL = _FakeYDL


def test_probe_maps_media_info(monkeypatch: pytest.MonkeyPatch) -> None:
    def _behavior(_opts: dict[str, Any], _url: str, download: bool) -> dict[str, Any]:
        assert download is False
        return {
            "title": "Sample Video",
            "uploader": "Creator",
            "duration": 125,
            "extractor_key": "Youtube",
            "formats": [
                {"format_id": "137", "ext": "mp4", "height": 1080, "fps": 60, "vcodec": "avc1", "acodec": "none"},
                {"format_id": "136", "ext": "mp4", "height": 720, "fps": 30, "vcodec": "avc1", "acodec": "none"},
                {"format_id": "140", "ext": "m4a", "vcodec": "none", "acodec": "mp4a", "abr": 128},
            ],
        }

    _FakeYDL.behavior = staticmethod(_behavior)
    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlpModule)

    info = engine.probe("https://www.youtube.com/watch?v=abc123")
    assert info.title == "Sample Video"
    assert info.platform == "YouTube"
    assert info.video_heights == [1080, 720]
    assert len(info.formats) == 3
    assert info.formats[2].is_audio_only is True


def test_download_success_and_progress(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    saved_file = tmp_path / "clip.mp3"

    def _behavior(opts: dict[str, Any], _url: str, download: bool) -> dict[str, Any]:
        assert download is True
        saved_file.write_bytes(b"ID3...")
        for hook in opts.get("progress_hooks", []):
            hook(
                {
                    "status": "downloading",
                    "downloaded_bytes": 500,
                    "total_bytes": 1000,
                    "speed": 250.0,
                    "eta": 2,
                    "filename": str(saved_file),
                }
            )
            hook({"status": "finished", "filename": str(saved_file)})
        return {
            "title": "Cool Track",
            "extractor_key": "Soundcloud",
            "requested_downloads": [{"filepath": str(saved_file)}],
        }

    _FakeYDL.behavior = staticmethod(_behavior)
    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlpModule)

    events: list[ProgressEvent] = []
    req = DownloadRequest(
        url="https://soundcloud.com/artist/track",
        mode=DownloadMode.AUDIO,
        audio_format=AudioFormat.MP3,
        output_dir=tmp_path,
    )
    res = engine.download(req, on_progress=events.append)

    assert res.success is True
    assert res.title == "Cool Track"
    assert res.output_files == [saved_file]
    assert any(e.status == "downloading" and e.percent == 50.0 for e in events)
    assert events[-1].status == "finished"


def test_download_cancellation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cancel = threading.Event()
    leftover_m4a = tmp_path / "track [123].m4a"
    leftover_mp3 = tmp_path / "track [123].mp3"
    leftover_jpg = tmp_path / "track [123].jpg"
    unrelated = tmp_path / "keep_me.mp4"
    unrelated.write_bytes(b"keep")

    def _behavior(opts: dict[str, Any], _url: str, _download: bool) -> dict[str, Any]:
        leftover_m4a.write_bytes(b"m4a")
        leftover_mp3.write_bytes(b"mp3")
        leftover_jpg.write_bytes(b"jpg")
        cancel.set()
        for hook in opts.get("progress_hooks", []):
            hook(
                {
                    "status": "downloading",
                    "downloaded_bytes": 10,
                    "total_bytes": 100,
                    "filename": str(leftover_m4a),
                }
            )
        return {"title": "Never Finishes"}

    _FakeYDL.behavior = staticmethod(_behavior)
    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlpModule)

    res = engine.download(
        DownloadRequest(url="https://youtu.be/abc", output_dir=tmp_path),
        cancel_event=cancel,
    )
    assert res.success is False
    assert res.error_category == "cancelled"
    assert not leftover_m4a.exists()
    assert not leftover_mp3.exists()
    assert not leftover_jpg.exists()
    assert unrelated.exists()


def test_download_invalid_url(tmp_path: Path) -> None:
    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    res = engine.download(DownloadRequest(url="not-a-valid-url", output_dir=tmp_path))
    assert res.success is False
    assert res.error_category == "invalid_url"


def test_download_triggers_tier2_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    saved_file = tmp_path / "embedded.mp4"

    def _behavior(_opts: dict[str, Any], url: str, _download: bool) -> dict[str, Any]:
        if url == "https://customsite.example/page":
            raise RuntimeError("Unsupported URL: https://customsite.example/page")
        saved_file.write_bytes(b"mp4data")
        return {
            "title": "Embedded Clip",
            "extractor_key": "Generic",
            "requested_downloads": [{"filepath": str(saved_file)}],
        }

    _FakeYDL.behavior = staticmethod(_behavior)
    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlpModule)
    monkeypatch.setattr(
        "omnidl.engine.fetch_and_extract_fallback",
        lambda url, proxy=None: FallbackMedia(
            page_url=url,
            title="Embedded Clip",
            candidates=["https://cdn.customsite.example/video.mp4"],
        ),
    )

    res = engine.download(
        DownloadRequest(
            url="https://customsite.example/page",
            quality=VideoQuality.HD_720,
            output_dir=tmp_path,
        )
    )
    assert res.success is True
    assert res.extractor_used == "omnidl-fallback+yt-dlp"
    assert res.output_files == [saved_file]


def test_download_batch_isolates_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    saved = tmp_path / "ok.mp4"

    def _behavior(_opts: dict[str, Any], url: str, _download: bool) -> dict[str, Any] | None:
        if "skip" in url:
            return None
        if "fail" in url:
            raise RuntimeError("Video unavailable")
        saved.write_bytes(b"ok")
        return {"title": "OK Video", "requested_downloads": [{"filepath": str(saved)}]}

    _FakeYDL.behavior = staticmethod(_behavior)
    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlpModule)

    summary = engine.download_batch(
        [
            "https://youtu.be/good",
            "https://youtu.be/skip",
            "https://youtu.be/fail",
        ],
        DownloadRequest(url="", output_dir=tmp_path, allow_fallback_extractor=False),
    )
    assert summary.total == 3
    assert summary.succeeded == 1
    assert summary.skipped == 1
    assert summary.failed == 1


def test_normalize_clipped_container_strips_ghost_chapter_stream(tmp_path: Path) -> None:
    import json
    import subprocess

    from omnidl.ffmpeg_resolver import resolve_ffmpeg

    ff = resolve_ffmpeg(auto_fetch=False)
    if not ff.available or ff.ffmpeg_path is None or ff.ffprobe_path is None:
        pytest.skip("FFmpeg/FFprobe not available")

    meta = tmp_path / "chapters.txt"
    meta.write_text(
        ";FFMETADATA1\n"
        "[CHAPTER]\nTIMEBASE=1/1\nSTART=0\nEND=1200\ntitle=Intro\n"
        "[CHAPTER]\nTIMEBASE=1/1\nSTART=1200\nEND=2981\ntitle=Part 2\n",
        encoding="utf-8",
    )
    clipped = tmp_path / "clipped.mp4"
    subprocess.run(
        [
            str(ff.ffmpeg_path),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=160x120:d=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-i",
            str(meta),
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-map_metadata",
            "2",
            "-map_chapters",
            "2",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(clipped),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )

    assert DownloadEngine._normalize_clipped_container(clipped, ff.ffmpeg_path) is True
    out = subprocess.run(
        [
            str(ff.ffprobe_path),
            "-v",
            "error",
            "-show_streams",
            "-show_chapters",
            "-of",
            "json",
            str(clipped),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    data = json.loads(out)
    assert data.get("chapters") == []
    assert all(s.get("codec_type") != "data" for s in data.get("streams", []))


def test_probe_and_download_playlist_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen_urls: list[str] = []
    f1 = tmp_path / "01 - Ep1.mp4"
    f2 = tmp_path / "02 - Ep2.mp4"

    def _behavior(opts: dict[str, Any], url: str, download: bool) -> dict[str, Any]:
        seen_urls.append(url)
        if not download:
            if opts.get("noplaylist") is True:
                return {
                    "title": "1. Intro",
                    "duration": 100,
                    "formats": [
                        {"format_id": "18", "ext": "mp4", "height": 360, "vcodec": "avc1", "acodec": "mp4a", "filesize": 5_000_000}
                    ],
                }
            assert opts["yes_playlist"] is True
            return {
                "_type": "playlist",
                "title": "Sample Course",
                "entries": [
                    {"title": "1. Intro", "duration": 100, "url": "https://youtu.be/a"},
                    {"title": "2. Basics", "duration": 200, "url": "https://youtu.be/b"},
                ],
            }
        assert opts["ignoreerrors"] == "only_download"
        f1.write_bytes(b"v1")
        f2.write_bytes(b"v2")
        return {
            "_type": "playlist",
            "title": "Sample Course",
            "entries": [
                {"title": "1. Intro", "requested_downloads": [{"filepath": str(f1)}]},
                None,  # Simulates a skipped private/deleted video in playlist
                {"title": "2. Basics", "requested_downloads": [{"filepath": str(f2)}]},
            ],
        }

    _FakeYDL.behavior = staticmethod(_behavior)
    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlpModule)

    mixed_url = "https://www.youtube.com/watch?v=SampleVid01&list=PLSampleList123"
    info = engine.probe(mixed_url, allow_playlist=True)
    assert info.is_playlist is True
    assert info.playlist_count == 2
    assert info.sample_duration_seconds == 100
    assert info.video_heights == [360]
    assert [e.title for e in info.playlist_entries] == ["1. Intro", "2. Basics"]
    assert seen_urls[0] == "https://www.youtube.com/playlist?list=PLSampleList123"

    res = engine.download(
        DownloadRequest(
            url=mixed_url,
            output_dir=tmp_path,
            allow_playlist=True,
            playlist_items="1-2",
        )
    )
    assert res.success is True
    assert res.output_files == [f1, f2]
    assert seen_urls[-1] == "https://www.youtube.com/playlist?list=PLSampleList123"


def test_ensure_whatsapp_compatible_mp4_fixes_vp9_opus_and_attached_pic(tmp_path: Path) -> None:
    import json
    import subprocess

    from omnidl.ffmpeg_resolver import resolve_ffmpeg

    ff = resolve_ffmpeg(auto_fetch=False)
    if not ff.available or ff.ffmpeg_path is None or ff.ffprobe_path is None:
        pytest.skip("FFmpeg/FFprobe not available")

    # Simulate an Instagram/Facebook vertical 9:16 Reel encoded in VP9 + Opus inside MP4
    reel = tmp_path / "reel.mp4"
    subprocess.run(
        [
            str(ff.ffmpeg_path),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=180x320:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-c:v",
            "libvpx-vp9",
            "-c:a",
            "libopus",
            str(reel),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )

    fixed = DownloadEngine._ensure_whatsapp_compatible_mp4(reel, ff.ffmpeg_path, ff.ffprobe_path)
    assert fixed == reel

    out = subprocess.run(
        [str(ff.ffprobe_path), "-v", "error", "-show_streams", "-of", "json", str(fixed)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    streams = json.loads(out)["streams"]
    v = next(s for s in streams if s["codec_type"] == "video")
    a = next(s for s in streams if s["codec_type"] == "audio")
    assert v["codec_name"] == "h264"
    assert v["pix_fmt"] == "yuv420p"
    assert v["width"] == 180 and v["height"] == 320
    assert a["codec_name"] == "aac"
    assert all(not (s.get("disposition") or {}).get("attached_pic") for s in streams)


def test_engine_organize_by_platform_and_auto_delete_cookies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_out_dirs: list[Path] = []
    cookies_file = tmp_path / "temp_cookies.txt"
    cookies_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

    class _FakeYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts
            outtmpl = opts["outtmpl"]
            if isinstance(outtmpl, dict):
                outtmpl = outtmpl["default"]
            seen_out_dirs.append(Path(outtmpl).parent)

        def __enter__(self) -> _FakeYDL:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_info(self, url: str, download: bool = True) -> dict[str, Any]:
            out_dir = seen_out_dirs[-1]
            out_dir.mkdir(parents=True, exist_ok=True)
            out_file = out_dir / "sample.mp4"
            out_file.write_bytes(b"mp4")
            return {"title": "Sample Video", "requested_downloads": [{"filepath": str(out_file)}]}

    class _FakeYtDlp:
        YoutubeDL = _FakeYDL

    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlp)

    res = engine.download(
        DownloadRequest(
            url="https://www.youtube.com/watch?v=SampleVid01",
            output_dir=tmp_path / "downloads",
            organize_by_platform=True,
            cookies_file=cookies_file,
            auto_delete_cookies_file=True,
        )
    )
    assert res.success is True
    assert res.output_files[0].parent == tmp_path / "downloads" / "YouTube"
    assert seen_out_dirs[-1].parent == tmp_path / "downloads" / "YouTube"
    assert not cookies_file.exists()


def test_engine_batch_deletes_cookies_only_after_all_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cookies_file = tmp_path / "batch_cookies.txt"
    cookies_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    cookie_existed_during_download: list[bool] = []

    class _FakeYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

        def __enter__(self) -> _FakeYDL:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_info(self, url: str, download: bool = True) -> dict[str, Any]:
            cookie_existed_during_download.append(cookies_file.exists())
            out_file = tmp_path / f"{url.rsplit('/', 1)[-1]}.mp4"
            out_file.write_bytes(b"mp4")
            return {"title": "Sample", "requested_downloads": [{"filepath": str(out_file)}]}

    class _FakeYtDlp:
        YoutubeDL = _FakeYDL

    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlp)

    summary = engine.download_batch(
        ["https://youtu.be/SampleVid01", "https://youtu.be/SampleVid02"],
        DownloadRequest(
            url="https://youtu.be/SampleVid01",
            output_dir=tmp_path,
            cookies_file=cookies_file,
            auto_delete_cookies_file=True,
        ),
    )
    assert summary.succeeded == 2
    assert cookie_existed_during_download == [True, True]
    assert not cookies_file.exists()


def test_smart_subtitles_recovers_from_arabic_auto_translation_429(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When YouTube rate-limits auto-translated 'ar' captions (429), engine retries with safe 'en' and succeeds."""
    saved_file = tmp_path / "sample_subbed.mp4"
    download_attempts: list[dict[str, Any]] = []

    def _behavior(opts: dict[str, Any], _url: str, download: bool) -> dict[str, Any]:
        if not download:
            return {
                "title": "Sample Tech Talk",
                "subtitles": {"en": [{"ext": "vtt"}]},
                "automatic_captions": {"en-orig": [{"ext": "vtt"}], "ar": [{"ext": "vtt"}]},
            }
        download_attempts.append(
            {
                "writesubtitles": opts.get("writesubtitles"),
                "writeautomaticsub": opts.get("writeautomaticsub"),
                "subtitleslangs": opts.get("subtitleslangs"),
            }
        )
        if "ar" in (opts.get("subtitleslangs") or []):
            raise RuntimeError(
                "ERROR: Unable to download video subtitles for 'ar': HTTP Error 429: Too Many Requests"
            )
        saved_file.write_bytes(b"mp4-with-en-subs")
        return {
            "title": "Sample Tech Talk",
            "extractor_key": "Youtube",
            "requested_downloads": [{"filepath": str(saved_file)}],
        }

    _FakeYDL.behavior = staticmethod(_behavior)
    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlpModule)

    req = DownloadRequest(
        url="https://www.youtube.com/watch?v=SampleVid01",
        mode=DownloadMode.VIDEO,
        subtitles=True,
        subtitle_langs=["en", "ar"],
        output_dir=tmp_path,
    )
    res = engine.download(req)

    assert res.success is True
    assert res.output_files == [saved_file]
    assert len(download_attempts) == 2
    assert download_attempts[0]["subtitleslangs"] == ["en", "ar"]
    assert download_attempts[1]["subtitleslangs"] == ["en"]
    assert download_attempts[1]["writeautomaticsub"] is False


def test_smart_subtitles_skips_when_video_has_no_subtitles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved_file = tmp_path / "sample_nosubs.mp4"
    dl_opts_seen: list[dict[str, Any]] = []

    def _behavior(opts: dict[str, Any], _url: str, download: bool) -> dict[str, Any]:
        if not download:
            return {"title": "Silent Reel", "subtitles": {}, "automatic_captions": {}}
        dl_opts_seen.append(dict(opts))
        saved_file.write_bytes(b"mp4")
        return {
            "title": "Silent Reel",
            "extractor_key": "Generic",
            "requested_downloads": [{"filepath": str(saved_file)}],
        }

    _FakeYDL.behavior = staticmethod(_behavior)
    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlpModule)

    req = DownloadRequest(
        url="https://example.com/SampleVid02",
        mode=DownloadMode.VIDEO,
        subtitles=True,
        subtitle_langs=["en", "ar"],
        output_dir=tmp_path,
    )
    res = engine.download(req)
    assert res.success is True
    assert len(dl_opts_seen) == 1
    assert not dl_opts_seen[0].get("writesubtitles")


def test_playlist_subtitles_uses_manual_only_to_prevent_429_storm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = tmp_path / "01 - Sample Lesson.mp4"
    dl_opts_seen: list[dict[str, Any]] = []

    def _behavior(opts: dict[str, Any], _url: str, _download: bool) -> dict[str, Any]:
        dl_opts_seen.append(dict(opts))
        saved.write_bytes(b"mp4")
        return {
            "_type": "playlist",
            "title": "Sample Course",
            "entries": [{"title": "Sample Lesson", "requested_downloads": [{"filepath": str(saved)}]}],
        }

    _FakeYDL.behavior = staticmethod(_behavior)
    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlpModule)

    req = DownloadRequest(
        url="https://www.youtube.com/playlist?list=PLSampleList123",
        mode=DownloadMode.VIDEO,
        allow_playlist=True,
        subtitles=True,
        subtitle_langs=["en", "ar"],
        output_dir=tmp_path,
    )
    res = engine.download(req)
    assert res.success is True
    assert len(dl_opts_seen) == 1
    assert dl_opts_seen[0]["writesubtitles"] is True
    assert dl_opts_seen[0]["writeautomaticsub"] is False
