"""Tests for CLI parsing, shorthand routing, and subcommands."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnidl.cli import _preprocess_argv, build_parser, main
from omnidl.models import AudioFormat, ClipRange, VideoQuality


def test_preprocess_argv_shorthand() -> None:
    assert _preprocess_argv(["https://youtu.be/abc", "-a"]) == ["download", "https://youtu.be/abc", "-a"]
    assert _preprocess_argv(["inspect", "https://youtu.be/abc"]) == ["inspect", "https://youtu.be/abc"]
    assert _preprocess_argv(["doctor"]) == ["doctor"]
    assert _preprocess_argv(["--help"]) == ["--help"]


def test_parser_download_flags() -> None:
    parser = build_parser()
    args = parser.parse_args(
        _preprocess_argv(
            [
                "https://www.tiktok.com/@user/video/123",
                "-a",
                "--audio-format",
                "flac",
                "--clip",
                "00:05-00:30",
                "--cookies-from-browser",
                "chrome",
            ]
        )
    )
    assert args.command == "download"
    assert args.audio is True
    assert args.audio_format == "flac"
    assert args.clip == "00:05-00:30"
    assert args.cookies_from_browser == "chrome"


def test_model_parsers() -> None:
    assert VideoQuality.parse("4k") == VideoQuality.UHD_4K
    assert VideoQuality.parse("1080") == VideoQuality.FHD_1080
    assert AudioFormat.parse(".MP3") == AudioFormat.MP3
    clip = ClipRange.parse("1:05-2:10")
    assert clip.start == 65.0
    assert clip.end == 130.0
    with pytest.raises(ValueError):
        ClipRange.parse("2:00-1:00")


def test_cli_config_set_and_reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMNIDL_CONFIG_DIR", str(tmp_path))
    assert main(["config", "--set", "default_quality=1080p", "--set", "compat_mp4=false"]) == 0
    assert main(["config", "--show"]) == 0
    assert main(["config", "--reset"]) == 0


def test_cli_history_delete_single_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from omnidl.history import HistoryStore
    from omnidl.models import DownloadMode, DownloadRequest, DownloadResult

    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path))
    store = HistoryStore()
    entry_id = store.record(
        DownloadRequest(url="https://example.com/watch?v=SampleVid01", output_dir=tmp_path),
        DownloadResult(
            success=True,
            url="https://example.com/watch?v=SampleVid01",
            mode=DownloadMode.VIDEO,
            title="Sample History Item",
        ),
    )

    assert main(["history", "--delete", str(entry_id)]) == 0
    assert store.count() == 0
    assert main(["history", "--delete", str(entry_id)]) == 1


def test_cli_formatters_and_request_validation(tmp_path: Path) -> None:
    from omnidl.cli import _format_bytes, _format_duration, _request_from_args
    from omnidl.config import UserConfig

    assert _format_duration(None) == "Unknown"
    assert _format_duration(-5) == "Unknown"
    assert _format_duration(125) == "2:05"
    assert _format_duration(3661) == "1:01:01"

    assert _format_bytes(None) == "-"
    assert _format_bytes(500) == "500.0 B"
    assert _format_bytes(2048) == "2.0 KB"
    assert _format_bytes(3 * 1024**2) == "3.0 MB"
    assert _format_bytes(2 * 1024**4) == "2.0 TB"

    cfg = UserConfig(output_dir=str(tmp_path), organize_by_platform=True)
    parser = build_parser(cfg)

    # --no-by-platform overrides persistent organize_by_platform=True
    args = parser.parse_args(["download", "https://example.com/SampleVid01", "--no-by-platform"])
    req = _request_from_args(args, cfg, url=args.url)
    assert req.organize_by_platform is False

    # Combining -a and -i raises ValueError
    args_conflict = parser.parse_args(["download", "https://example.com/SampleVid01", "-a", "-i"])
    with pytest.raises(ValueError, match="Cannot combine"):
        _request_from_args(args_conflict, cfg, url=args_conflict.url)

    # Invalid --fragments and --rate-limit rejected upfront
    args_frag = parser.parse_args(["download", "https://example.com/SampleVid01", "--fragments", "99"])
    with pytest.raises(ValueError, match="between 1 and 16"):
        _request_from_args(args_frag, cfg, url=args_frag.url)

    args_rl = parser.parse_args(["download", "https://example.com/SampleVid01", "--rate-limit", "bad!"])
    with pytest.raises(ValueError):
        _request_from_args(args_rl, cfg, url=args_rl.url)


def test_cli_config_strict_validation_matrix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnidl.config import load_config

    monkeypatch.setenv("OMNIDL_CONFIG_DIR", str(tmp_path))

    # Valid updates across every field type
    rc = main(
        [
            "config",
            "--set",
            "default_mode=audio",
            "--set",
            "default_quality=720p",
            "--set",
            "default_audio_format=opus",
            "--set",
            "default_image_format=webp",
            "--set",
            "default_rate_limit=5M",
            "--set",
            "default_proxy=socks5://127.0.0.1:1080",
            "--set",
            "default_subtitle_langs=en,ar",
            "--set",
            "theme=light",
            "--set",
            "palette=indigo",
            "--set",
            "cookies_from_browser=firefox",
            "--set",
            "sponsorblock=mark",
            "--set",
            "concurrent_fragments=6",
            "--set",
            "last_update_check_ts=123.5",
        ]
    )
    assert rc == 0
    cfg = load_config()
    assert cfg.default_mode == "audio"
    assert cfg.default_quality == "720p"
    assert cfg.default_audio_format == "opus"
    assert cfg.default_image_format == "webp"
    assert cfg.default_rate_limit == "5M"
    assert cfg.default_proxy == "socks5://127.0.0.1:1080"
    assert cfg.default_subtitle_langs == ["en", "ar"]
    assert cfg.theme == "light"
    assert cfg.palette == "indigo"
    assert cfg.cookies_from_browser == "firefox"
    assert cfg.sponsorblock == "mark"
    assert cfg.concurrent_fragments == 6

    # Clearing nullable fields works
    assert (
        main(
            [
                "config",
                "--set",
                "default_proxy=none",
                "--set",
                "default_rate_limit=null",
                "--set",
                "cookies_from_browser=none",
                "--set",
                "sponsorblock=off",
            ]
        )
        == 0
    )
    cfg2 = load_config()
    assert cfg2.default_proxy is None
    assert cfg2.default_rate_limit is None
    assert cfg2.cookies_from_browser is None
    assert cfg2.sponsorblock is None

    # Invalid inputs return exit code 2 without uncaught tracebacks
    bad_pairs = [
        "missing_equals",
        "unknown_key=1",
        "compat_mp4=maybe",
        "concurrent_fragments=abc",
        "concurrent_fragments=99",
        "last_update_check_ts=not_float",
        "default_mode=invalid",
        "default_quality=banana",
        "default_audio_format=xyz",
        "default_image_format=bmp_bad",
        "default_rate_limit=not-a-rate",
        "default_proxy=ftp://example.com:21",
        "default_subtitle_langs=bad lang!",
        "theme=purple",
        "palette=rainbow",
        "cookies_from_browser=netscape",
        "sponsorblock=delete_all",
    ]
    for bad in bad_pairs:
        assert main(["config", "--set", bad]) == 2, f"Expected exit 2 for {bad}"


def test_cli_subcommands_doctor_update_history_inspect_batch_download_gui(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    import types

    from omnidl.doctor import CheckItem, DoctorReport
    from omnidl.errors import UnavailableMediaError
    from omnidl.history import HistoryStore
    from omnidl.models import (
        BatchSummary,
        DownloadMode,
        DownloadRequest,
        DownloadResult,
        FormatOption,
        MediaInfo,
        ProgressEvent,
    )
    from omnidl.updater import AppUpdateCheckResult, UpdateCheckResult, UpdateInstallResult

    monkeypatch.setenv("OMNIDL_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))

    # 1. doctor (healthy & unhealthy)
    monkeypatch.setattr(
        "omnidl.cli.run_doctor",
        lambda auto_fetch_ffmpeg=False: DoctorReport(
            checks=[CheckItem("yt-dlp", "ok", "2026.12.12")]
        ),
    )
    assert main(["doctor"]) == 0
    monkeypatch.setattr(
        "omnidl.cli.run_doctor",
        lambda auto_fetch_ffmpeg=False: DoctorReport(
            checks=[CheckItem("FFmpeg", "missing", "Not found", "Install FFmpeg")]
        ),
    )
    assert main(["doctor", "--bootstrap-ffmpeg"]) == 1

    # 2. update (--reset, --check with updates & error, install success & fail)
    monkeypatch.setattr("omnidl.cli.reset_engine_overlay", lambda: "2026.12.12")
    assert main(["update", "--reset"]) == 0

    monkeypatch.setattr(
        "omnidl.cli.check_for_updates",
        lambda: UpdateCheckResult(
            current_version="2026.12.12",
            latest_version="2026.12.20",
            update_available=True,
            artifacts=[],
            gallery_dl_current="1.32.23",
            gallery_dl_latest="1.33.0",
        ),
    )
    monkeypatch.setattr(
        "omnidl.cli.check_for_app_update",
        lambda v: AppUpdateCheckResult(
            current_version=v,
            latest_version="3.3.0",
            update_available=True,
            release_url="https://example.com/releases/v3.3.0",
        ),
    )
    assert main(["update", "--check"]) == 0

    monkeypatch.setattr(
        "omnidl.cli.check_for_updates",
        lambda: UpdateCheckResult(
            current_version="2026.12.12",
            latest_version="2026.12.12",
            update_available=False,
            artifacts=[],
        ),
    )
    monkeypatch.setattr(
        "omnidl.cli.check_for_app_update",
        lambda v: AppUpdateCheckResult(current_version=v, latest_version=v, update_available=False),
    )
    assert main(["update", "--check"]) == 0

    monkeypatch.setattr(
        "omnidl.cli.check_for_updates",
        lambda: UpdateCheckResult(
            current_version="2026.12.12",
            latest_version=None,
            update_available=False,
            artifacts=[],
            error="offline",
        ),
    )
    assert main(["update", "--check"]) == 1

    monkeypatch.setattr(
        "omnidl.cli.install_update",
        lambda force=False: UpdateInstallResult(
            success=True,
            previous_version="2026.12.12",
            new_version="2026.12.20",
            updated=True,
            message="Updated ok",
        ),
    )
    assert main(["update"]) == 0
    monkeypatch.setattr(
        "omnidl.cli.install_update",
        lambda force=False: UpdateInstallResult(
            success=False,
            previous_version="2026.12.12",
            new_version="2026.12.12",
            updated=False,
            message="Network error",
        ),
    )
    assert main(["update", "--force"]) == 1

    # 3. history (empty, list with search, clear)
    assert main(["history"]) == 0
    store = HistoryStore()
    store.record(
        DownloadRequest(url="https://example.com/watch?v=SampleVid01", output_dir=tmp_path),
        DownloadResult(
            success=True,
            url="https://example.com/watch?v=SampleVid01",
            mode=DownloadMode.VIDEO,
            platform="YouTube",
            title="A" * 70,
            output_files=[],
        ),
    )
    assert main(["history", "--limit", "5", "--search", "AAA"]) == 0
    assert main(["history", "--clear"]) == 0
    assert store.count() == 0

    # 4. inspect (video with formats, image gallery, and OmniDLError)
    sample_video_info = MediaInfo(
        url="https://example.com/watch?v=SampleVid01",
        title="Sample Video",
        uploader="sample_creator",
        platform="YouTube",
        duration_seconds=120.0,
        video_heights=[1080, 720],
        formats=[
            FormatOption(
                format_id="137",
                ext="mp4",
                resolution="1920x1080",
                height=1080,
                fps=60.0,
                vcodec="avc1",
                acodec="none",
                filesize_bytes=12_000_000,
            ),
            FormatOption(
                format_id="140",
                ext="m4a",
                resolution="audio only",
                vcodec="none",
                acodec="mp4a",
                abr=128.0,
                filesize_bytes=2_000_000,
            ),
        ],
    )
    sample_image_info = MediaInfo(
        url="https://example.com/gallery/SampleAlbum99",
        title="Sample Gallery",
        platform="Imgur",
        is_playlist=True,
        playlist_count=4,
        media_kind="image",
        extractor="gallery-dl:imgur",
    )

    class _StubEngine:
        next_info: MediaInfo | Exception = sample_video_info
        next_result: DownloadResult | None = None

        def __init__(self, **_kw: object) -> None:
            pass

        def probe(self, url: str, **_kw: object) -> MediaInfo:
            if isinstance(self.next_info, Exception):
                raise self.next_info
            return self.next_info

        def download(self, req: DownloadRequest, on_progress=None, cancel_event=None) -> DownloadResult:
            if on_progress is not None:
                on_progress(
                    ProgressEvent(
                        status="downloading",
                        downloaded_bytes=50,
                        total_bytes=100,
                        filename="X" * 60 + ".mp4",
                    )
                )
                on_progress(ProgressEvent(status="downloading", percent=75.0, message="Working"))
                on_progress(ProgressEvent(status="postprocessing", message="Merging..."))
            assert self.next_result is not None
            return self.next_result

        def download_batch(self, urls, template_req, on_item_complete=None, cancel_event=None) -> BatchSummary:
            results = [
                DownloadResult(
                    success=True, url=urls[0], mode=template_req.mode, title="Item 1"
                ),
                DownloadResult(
                    success=False,
                    url=urls[-1],
                    mode=template_req.mode,
                    error_message="Boom",
                ),
            ]
            if on_item_complete:
                for i, r in enumerate(results, start=1):
                    on_item_complete(i, len(results), r)
            return BatchSummary(results=results)

    monkeypatch.setattr("omnidl.cli.DownloadEngine", _StubEngine)
    assert main(["inspect", "https://example.com/watch?v=SampleVid01"]) == 0

    _StubEngine.next_info = sample_image_info
    assert main(["inspect", "https://example.com/gallery/SampleAlbum99"]) == 0

    _StubEngine.next_info = UnavailableMediaError("Gone", suggestion="Check URL")
    assert main(["inspect", "https://example.com/watch?v=Missing01"]) == 1

    # 5. download (success, skipped, partial warning with >15 failed items, fail, invalid flag)
    _StubEngine.next_result = DownloadResult(
        success=True,
        url="https://example.com/watch?v=SampleVid01",
        mode=DownloadMode.VIDEO,
        platform="YouTube",
        title="Sample Video",
        output_files=[tmp_path / "video.mp4"],
    )
    assert main(["https://example.com/watch?v=SampleVid01"]) == 0

    _StubEngine.next_result = DownloadResult(
        success=True, url="https://example.com/watch?v=SampleVid01", mode=DownloadMode.VIDEO, skipped=True
    )
    assert main(["download", "https://example.com/watch?v=SampleVid01"]) == 0

    _StubEngine.next_result = DownloadResult(
        success=True,
        url="https://open.spotify.com/playlist/SamplePL1",
        mode=DownloadMode.AUDIO,
        platform="Spotify",
        title="Sample Mix",
        warning_message="Downloaded 5 of 22 tracks",
        failed_items=[f"Missing Track {i}" for i in range(17)],
        output_files=[tmp_path / "t1.mp3"],
    )
    assert main(["download", "https://open.spotify.com/playlist/SamplePL1", "-a"]) == 0

    _StubEngine.next_result = DownloadResult(
        success=False,
        url="https://example.com/watch?v=Bad01",
        mode=DownloadMode.VIDEO,
        error_category="unavailable",
        error_message="Video removed",
        suggestion="Try another link",
    )
    assert main(["download", "https://example.com/watch?v=Bad01"]) == 1
    assert main(["download", "https://example.com/watch?v=SampleVid01", "-q", "bad_q"]) == 2

    # 6. batch (from .txt file + empty file error)
    links_file = tmp_path / "links.txt"
    links_file.write_text(
        "https://example.com/watch?v=SampleVid01\nhttps://example.com/watch?v=SampleVid02\n",
        encoding="utf-8",
    )
    assert main(["batch", str(links_file)]) == 1
    empty_file = tmp_path / "empty.txt"
    empty_file.write_text("# comment only\n", encoding="utf-8")
    assert main(["batch", str(empty_file)]) == 1

    # 7. gui (mocked launch_modern_gui)
    called_gui = {"ok": False}
    fake_webui = types.ModuleType("omnidl.webui")
    fake_webui.launch_modern_gui = lambda: called_gui.__setitem__("ok", True)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "omnidl.webui", fake_webui)
    assert main(["gui"]) == 0
    assert called_gui["ok"] is True


def test_cli_interactive_wizard_passes_cfg_settings_and_handles_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnidl.cli import _run_interactive_wizard
    from omnidl.config import UserConfig
    from omnidl.models import DownloadMode, DownloadRequest, DownloadResult, MediaInfo

    captured: list[DownloadRequest] = []

    class _WizardEngine:
        def __init__(self, **_kw: object) -> None:
            pass

        def probe(self, url: str, **_kw: object) -> MediaInfo:
            return MediaInfo(url=url, title="Wizard Item", platform="YouTube", duration_seconds=60.0)

        def download(self, req: DownloadRequest, **_kw: object) -> DownloadResult:
            captured.append(req)
            return DownloadResult(success=True, url=req.url, mode=req.mode, title="Wizard Item")

    monkeypatch.setattr("omnidl.cli.DownloadEngine", _WizardEngine)

    # Run 2 iterations: bad URL -> audio download -> image download -> quit
    prompts = iter(
        [
            "not a url",
            "https://example.com/watch?v=SampleVid01",
            "audio",
            "mp3",
            "320",
            str(tmp_path),
            "https://example.com/gallery/SampleAlbum99",
            "image",
            "webp",
            str(tmp_path),
        ]
    )
    confirms = iter([True, False])
    monkeypatch.setattr("omnidl.cli.Prompt.ask", lambda *a, **kw: next(prompts))
    monkeypatch.setattr("omnidl.cli.Confirm.ask", lambda *a, **kw: next(confirms))

    cfg = UserConfig(
        output_dir=str(tmp_path),
        organize_by_platform=True,
        default_proxy="http://127.0.0.1:8080",
        default_rate_limit="4M",
        sponsorblock="mark",
        default_subtitle_langs=["en", "ar"],
    )
    assert _run_interactive_wizard(cfg) == 0
    assert len(captured) == 2
    assert captured[0].mode == DownloadMode.AUDIO
    assert captured[0].audio_bitrate == "320"
    assert captured[0].proxy == "http://127.0.0.1:8080"
    assert captured[0].rate_limit == "4M"
    assert captured[0].organize_by_platform is True
    assert captured[0].sponsorblock == "mark"
    assert captured[0].subtitle_langs == ["en", "ar"]
    assert captured[1].mode == DownloadMode.IMAGE
    assert captured[1].image_format.value == "webp"


def test_cli_config_bitrate_output_dir_and_gallery_only_update_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnidl.config import load_config

    monkeypatch.setenv("OMNIDL_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))

    # Strict validation parity with OmniDLService.update_settings
    assert main(["config", "--set", "output_dir=none"]) == 2
    assert main(["config", "--set", "default_audio_bitrate=abc"]) == 2
    assert main(["config", "--set", "default_audio_bitrate=16"]) == 2
    assert main(["config", "--set", "default_audio_bitrate=320k"]) == 0
    assert load_config().default_audio_bitrate == "320"
    assert main(["config", "--set", "default_audio_bitrate=vbr"]) == 0
    assert load_config().default_audio_bitrate == "0"

    # update --check when only gallery-dl is outdated must not print identical yt-dlp vX -> vX
    from omnidl.updater import AppUpdateCheckResult, UpdateCheckResult

    printed: list[str] = []

    class _CapConsole:
        def status(self, _msg: str):
            import contextlib

            return contextlib.nullcontext()

        def print(self, *args: object, **_kw: object) -> None:
            printed.append(" ".join(str(a) for a in args))

    monkeypatch.setattr("omnidl.cli._get_console", lambda: _CapConsole())
    monkeypatch.setattr(
        "omnidl.cli.check_for_updates",
        lambda: UpdateCheckResult(
            current_version="2026.12.12",
            latest_version="2026.12.12",
            update_available=True,
            artifacts=[],
            gallery_dl_current="1.32.23",
            gallery_dl_latest="1.33.0",
        ),
    )
    monkeypatch.setattr(
        "omnidl.cli.check_for_app_update",
        lambda v: AppUpdateCheckResult(current_version=v, latest_version=v, update_available=False),
    )
    assert main(["update", "--check"]) == 0
    joined = "\n".join(printed)
    assert "gallery-dl v1.32.23 -> v1.33.0" in joined
    assert "yt-dlp v2026.12.12 -> v2026.12.12" not in joined

