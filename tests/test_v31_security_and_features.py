"""Comprehensive regression tests for OmniDL v3.1.0 security, reliability, and features."""

from __future__ import annotations

import csv
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from omnidl import cli
from omnidl.config import UserConfig
from omnidl.doctor import run_doctor
from omnidl.engine import DownloadEngine
from omnidl.errors import AuthenticationRequiredError, classify_error
from omnidl.history import HistoryStore
from omnidl.js_runtime import resolve_js_runtime
from omnidl.models import (
    DownloadMode,
    DownloadRequest,
    DownloadResult,
    MediaInfo,
)
from omnidl.queue_manager import QueueManager
from omnidl.queue_store import QueueStore, serialize_download_request
from omnidl.service import OmniDLService
from omnidl.spotify_resolver import (
    SpotifyCollection,
    SpotifyTrack,
    _paginate_spotify_playlist,
)
from omnidl.updater import check_for_updates, extract_ejs_specifier
from omnidl.webui.bridge import WebUIBridge, validate_netscape_cookies_file


# ---------------------------------------------------------------------------
# 1. Cookie auto-delete safety (single download + queue)
# ---------------------------------------------------------------------------
def test_single_download_keeps_cookies_on_failure_and_deletes_on_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cookie_file = tmp_path / "session_cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

    class _FailThenSucceedYDL:
        calls = 0

        def __init__(self, _opts: dict[str, Any]) -> None:
            pass

        def __enter__(self) -> _FailThenSucceedYDL:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_info(self, _url: str, download: bool = True) -> dict[str, Any]:
            type(self).calls += 1
            if type(self).calls == 1:
                raise RuntimeError("ERROR: Network connection reset")
            out = tmp_path / "sample_ok.mp4"
            out.write_bytes(b"mp4")
            return {"title": "Sample Video", "requested_downloads": [{"filepath": str(out)}]}

    class _Mod:
        YoutubeDL = _FailThenSucceedYDL

    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _Mod)

    req = DownloadRequest(
        url="https://example.com/SampleVid01",
        output_dir=tmp_path,
        cookies_file=cookie_file,
        auto_delete_cookies_file=True,
        impersonate=False,
        allow_fallback_extractor=False,
    )

    # First attempt fails -> cookies.txt MUST remain intact!
    res1 = engine.download(req)
    assert res1.success is False
    assert cookie_file.exists() is True

    # Second attempt succeeds -> cookies.txt is permanently deleted!
    res2 = engine.download(req)
    assert res2.success is True
    assert cookie_file.exists() is False


def test_queue_defers_cookie_delete_until_all_items_succeed(tmp_path: Path) -> None:
    cookie_file = tmp_path / "queue_cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

    class _StubQueueEngine:
        def __init__(self) -> None:
            self.fail_second = True
            self.seen_cookie_exists: list[bool] = []

        def download(self, request: DownloadRequest, **_kw: Any) -> DownloadResult:
            self.seen_cookie_exists.append(
                bool(request.cookies_file and request.cookies_file.exists())
            )
            if "SampleVid02" in request.url and self.fail_second:
                return DownloadResult(
                    success=False,
                    url=request.url,
                    mode=DownloadMode.VIDEO,
                    error_category="network",
                    error_message="Temporary error",
                )
            return DownloadResult(
                success=True,
                url=request.url,
                mode=DownloadMode.VIDEO,
                title="Sample",
            )

    eng = _StubQueueEngine()
    qm = QueueManager(eng)  # type: ignore[arg-type]
    base_req = DownloadRequest(
        url="https://example.com/SampleVid01",
        output_dir=tmp_path,
        cookies_file=cookie_file,
        auto_delete_cookies_file=True,
    )
    qm.add("https://example.com/SampleVid01", base_req)
    qm.add("https://example.com/SampleVid02", base_req)
    qm.add("https://example.com/SampleVid03", base_req)

    qm.start()
    qm.wait_until_idle(timeout=5.0)
    # Item 2 failed -> cookies.txt MUST still exist for all 3 items and afterwards!
    assert eng.seen_cookie_exists == [True, True, True]
    assert cookie_file.exists() is True

    # Now retry failed item 2 -> succeeds -> ALL items using cookies.txt succeeded -> deleted!
    eng.fail_second = False
    assert qm.retry_failed() == 1
    qm.start()
    qm.wait_until_idle(timeout=5.0)
    assert cookie_file.exists() is False


# ---------------------------------------------------------------------------
# 2. CSV Formula Injection Protection
# ---------------------------------------------------------------------------
def test_history_csv_export_neutralizes_formula_injection(tmp_path: Path) -> None:
    store = HistoryStore(db_path=tmp_path / "hist.db")
    req = DownloadRequest(url="https://example.com/SampleVid01", output_dir=tmp_path)
    res = DownloadResult(
        success=True,
        url="https://example.com/SampleVid01",
        mode=DownloadMode.VIDEO,
        platform="+Platform",
        title="=HYPERLINK(\"https://example.com\",\"Click\")",
        error_message="-1+1",
    )
    store.record(req, res)
    csv_path = tmp_path / "export.csv"
    assert store.export_entries(csv_path, fmt="csv") == 1

    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1
    assert rows[0]["title"].startswith("'=")
    assert rows[0]["platform"].startswith("'+")
    assert rows[0]["error_message"].startswith("'-")


# ---------------------------------------------------------------------------
# 3. Proxy Credentials Never Persisted in queue.db + Restart Reattach Warning
# ---------------------------------------------------------------------------
def test_queue_store_strips_auth_proxy_and_flags_reattach_warning(tmp_path: Path) -> None:
    auth_req = DownloadRequest(
        url="https://example.com/SampleVid01",
        output_dir=tmp_path,
        cookies_file=tmp_path / "secret_cookies.txt",
        proxy="http://sampleuser:supersecret@proxy.example.com:8080",
    )
    raw = serialize_download_request(auth_req)
    assert "supersecret" not in raw
    assert "secret_cookies.txt" not in raw
    data = json.loads(raw)
    assert data["proxy"] is None
    assert data["had_cookies_file"] is True
    assert data["had_auth_proxy"] is True

    plain_req = DownloadRequest(
        url="https://example.com/SampleVid02",
        output_dir=tmp_path,
        proxy="socks5://127.0.0.1:1080",
    )
    plain_data = json.loads(serialize_download_request(plain_req))
    assert plain_data["proxy"] == "socks5://127.0.0.1:1080"
    assert plain_data["had_auth_proxy"] is False

    store = QueueStore(db_path=tmp_path / "queue.db")
    store.save_rows(
        [
            {
                "item_id": "aaa111",
                "url": auth_req.url,
                "platform": "Web",
                "title": "Private Sample",
                "status": "pending",
                "progress_percent": 0.0,
                "progress_message": "Queued",
                "request_json": raw,
            }
        ]
    )
    loaded = store.load_rows()
    assert loaded[0]["needs_auth_reattach"] is True
    assert "Re-select cookies.txt" in loaded[0]["progress_message"]


# ---------------------------------------------------------------------------
# 4. QueueManager.start() Race Condition Guard
# ---------------------------------------------------------------------------
def test_queue_manager_no_stranded_pending_items_on_rapid_start(tmp_path: Path) -> None:
    class _FastEngine:
        def download(self, request: DownloadRequest, **_kw: Any) -> DownloadResult:
            time.sleep(0.01)
            return DownloadResult(success=True, url=request.url, mode=DownloadMode.VIDEO)

    qm = QueueManager(_FastEngine())  # type: ignore[arg-type]
    req = DownloadRequest(url="https://example.com/SampleVid01", output_dir=tmp_path)
    for idx in range(8):
        qm.add(f"https://example.com/SampleVid{idx:02d}", req)
        qm.start()
        time.sleep(0.005)
    qm.wait_until_idle(timeout=5.0)
    assert qm.pending_count == 0
    assert all(it.status == "completed" for it in qm.items())


# ---------------------------------------------------------------------------
# 5. Updater: Exact yt-dlp-ejs Pinning + Privacy-First Default + Active Guard
# ---------------------------------------------------------------------------
def test_updater_pins_exact_ejs_version_from_requires_dist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))
    assert UserConfig().auto_update_engine is False

    main_payload = {
        "info": {
            "version": "2026.12.20",
            "requires_dist": [
                "certifi",
                'yt-dlp-ejs==0.9.0; extra == "default"',
            ],
        },
        "urls": [
            {
                "packagetype": "bdist_wheel",
                "filename": "yt_dlp-2026.12.20-py3-none-any.whl",
                "url": "https://example.com/yt_dlp-2026.12.20-py3-none-any.whl",
                "digests": {"sha256": "a" * 64},
            }
        ],
    }
    assert extract_ejs_specifier(main_payload) == "==0.9.0"

    fetched_urls: list[str] = []

    def _fake_fetch_json(url: str, **_kw: Any) -> dict[str, Any]:
        fetched_urls.append(url)
        if "/yt-dlp/json" in url:
            return main_payload
        if "/yt-dlp-ejs/0.9.0/json" in url:
            return {
                "info": {"version": "0.9.0"},
                "urls": [
                    {
                        "packagetype": "bdist_wheel",
                        "filename": "yt_dlp_ejs-0.9.0-py3-none-any.whl",
                        "url": "https://example.com/yt_dlp_ejs-0.9.0-py3-none-any.whl",
                        "digests": {"sha256": "b" * 64},
                    }
                ],
            }
        raise AssertionError(f"Unexpected PyPI URL fetched: {url}")

    monkeypatch.setattr("omnidl.updater._fetch_json", _fake_fetch_json)
    monkeypatch.setattr("omnidl.updater.get_active_ytdlp_version", lambda: "2026.12.12")

    chk = check_for_updates()
    assert chk.update_available is True
    assert [(a.package, a.version) for a in chk.artifacts] == [
        ("yt-dlp", "2026.12.20"),
        ("yt-dlp-ejs", "0.9.0"),
    ]
    assert any("/yt-dlp-ejs/0.9.0/json" in u for u in fetched_urls)


def test_bridge_blocks_engine_update_during_active_download_and_validates_cookies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))
    bad_txt = tmp_path / "New Text Document.txt"
    bad_txt.write_text("hello world not cookies\n", encoding="utf-8")
    assert validate_netscape_cookies_file(bad_txt) is not None

    good_txt = tmp_path / "cookies.txt"
    good_txt.write_text(
        "# Netscape HTTP Cookie File\n.example.com\tTRUE\t/\tTRUE\t0\tsid\t12345\n",
        encoding="utf-8",
    )
    assert validate_netscape_cookies_file(good_txt) is None

    release_download = threading.Event()
    download_started = threading.Event()

    class _FallbackProbeEngine:
        def probe(self, url: str, **kw: Any) -> MediaInfo:
            if kw.get("cookies_from_browser") == "edge":
                raise classify_error("ERROR: Could not copy Chrome cookie database.")
            if "instagram.com/stories/" in url:
                raise classify_error(
                    "ERROR: [instagram:story] You need to log in to access this content."
                )
            return MediaInfo(
                url=url,
                title="Short Reel",
                platform="YouTube",
                duration_seconds=45.0,
                video_heights=[1080],
            )

        def download(self, request: DownloadRequest, **_kw: Any) -> DownloadResult:
            download_started.set()
            release_download.wait(timeout=3.0)
            return DownloadResult(success=True, url=request.url, mode=request.mode)

    service = OmniDLService(
        app_version="3.1.0",
        config_path=tmp_path / "config.json",
        history_store=HistoryStore(db_path=tmp_path / "data" / "history.db"),
        queue_store=QueueStore(db_path=tmp_path / "data" / "queue.db"),
        engine=_FallbackProbeEngine(),  # type: ignore[arg-type]
    )
    bridge = WebUIBridge(service, window_title="OmniDL Test")
    monkeypatch.setattr(bridge, "_emit", lambda _n, _d: None)

    # Edge cookie DB locked -> graceful public fallback returns ok=True + cookie_warning!
    insp = bridge.inspect_url("https://www.youtube.com/watch?v=SampleVid01", False, "edge", None)
    assert insp["ok"] is True
    assert insp["cookie_warning"] is not None
    assert insp["info"]["is_short_video"] is True

    # Instagram Story error reports platform="Instagram" & clean GUI guidance
    ig_err = bridge.inspect_url("https://www.instagram.com/stories/example_creator/", False, None, None)
    assert ig_err["ok"] is False
    assert ig_err["platform"] == "Instagram"
    assert "Instagram Stories require" in ig_err["error"]

    # Active download blocks install_engine=True update
    bridge.start_download({"url": "https://example.com/SampleVid01", "output_dir": str(tmp_path / "out")})
    assert download_started.wait(timeout=2.0)
    upd = bridge.check_updates(install_engine=True)
    assert upd["ok"] is False
    assert "active" in upd["error"].lower()
    release_download.set()


# ---------------------------------------------------------------------------
# 6. Spotify > 100 Track Pagination + Deno Doctor + CLI Coverage
# ---------------------------------------------------------------------------
def test_spotify_playlist_pagination_fetches_beyond_100_tracks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial_tracks = [
        SpotifyTrack(title=f"Track {i}", artists=["Sample Artist"], track_number=i)
        for i in range(1, 101)
    ]
    col = SpotifyCollection(
        kind="playlist",
        spotify_id="SamplePlaylist99",
        title="Mega Mix",
        tracks=initial_tracks,
        total_track_count=125,
    )

    def _fake_api(_url: str, _token: str, **_kw: Any) -> dict[str, Any]:
        return {
            "total": 125,
            "next": None,
            "items": [
                {
                    "track": {
                        "id": f"trk{i}",
                        "name": f"Track {i}",
                        "duration_ms": 180000,
                        "artists": [{"name": "Sample Artist"}],
                        "album": {"name": "Sample Album", "images": []},
                    }
                }
                for i in range(101, 126)
            ],
        }

    monkeypatch.setattr("omnidl.spotify_resolver._fetch_spotify_json_with_token", _fake_api)
    _paginate_spotify_playlist(col, "fake_anon_token")
    assert len(col.tracks) == 125
    assert col.truncated_limit_note is None


def test_js_runtime_and_doctor_and_cli_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIDL_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))

    # Doctor includes JS Runtime check
    report = run_doctor(auto_fetch_ffmpeg=False)
    names = [c.name for c in report.checks]
    assert any("JavaScript Runtime" in n for n in names)
    assert resolve_js_runtime().source in ("bundled", "system PATH", "missing")

    # Classify Netscape format error cleanly
    err = classify_error("ERROR: 'doc.txt' does not look like a Netscape format cookies file")
    assert isinstance(err, AuthenticationRequiredError)
    assert err.category == "invalid_cookies_file"

    # CLI commands execute cleanly
    assert cli.main(["doctor"]) in (0, 1)
    assert cli.main(["config", "--show"]) == 0
    assert cli.main(["config", "--set", "default_quality=1080p"]) == 0
    assert cli.main(["history"]) == 0


# ---------------------------------------------------------------------------
# 10. Cancel Cleanup Preserves Pre-Existing Completed Files
# ---------------------------------------------------------------------------
def test_cancel_preserves_preexisting_completed_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    existing_mp4 = tmp_path / "Sample Song [SampleId01].mp4"
    existing_mp3 = tmp_path / "Sample Song [SampleId01].mp3"
    existing_mp4.write_bytes(b"finished-video-bytes")
    existing_mp3.write_bytes(b"finished-audio-bytes")

    cancel_ev = threading.Event()
    new_part = tmp_path / "Sample Song [SampleId01].mp4.part"

    class _CancelYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

        def __enter__(self) -> _CancelYDL:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_info(self, url: str, download: bool = True) -> dict[str, Any]:
            new_part.write_bytes(b"partial-chunk")
            cancel_ev.set()
            for hook in self.opts.get("progress_hooks", []):
                hook(
                    {
                        "status": "downloading",
                        "filename": str(existing_mp4),
                        "tmpfilename": str(new_part),
                    }
                )
            return {}

    class _FakeYtDlp:
        YoutubeDL = _CancelYDL

    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlp)

    res = engine.download(
        DownloadRequest(
            url="https://example.com/watch?v=SampleId01",
            output_dir=tmp_path,
            organize_by_platform=False,
            impersonate=False,
        ),
        cancel_event=cancel_ev,
    )
    assert res.success is False
    assert res.error_category == "cancelled"
    # Pre-existing completed files MUST survive cancellation!
    assert existing_mp4.exists()
    assert existing_mp3.exists()
    # Newly created partial file MUST be cleaned up!
    assert not new_part.exists()


# ---------------------------------------------------------------------------
# 11. Quality Tag in Video Template, Queue Worker Exception Safety, 4K H.264,
#     Bundled FFmpeg Priority, open_path Containment, Spotify Partial + Cookies
# ---------------------------------------------------------------------------
def test_video_template_includes_conditional_height_and_audio_omits_it(tmp_path: Path) -> None:
    from omnidl.ffmpeg_resolver import FFmpegInfo
    from omnidl.format_selector import build_ytdlp_options

    ff = FFmpegInfo(ffmpeg_path=None, ffprobe_path=None, source="none")
    vid_opts = build_ytdlp_options(
        DownloadRequest(url="https://example.com/v1", mode=DownloadMode.VIDEO, output_dir=tmp_path),
        ff,
    )
    aud_opts = build_ytdlp_options(
        DownloadRequest(url="https://example.com/v1", mode=DownloadMode.AUDIO, output_dir=tmp_path),
        ff,
    )
    assert "%(height& [{}p]|)s" in vid_opts["outtmpl"]
    assert "%(height& [{}p]|)s" not in aud_opts["outtmpl"]


def test_queue_worker_survives_unexpected_engine_exception(tmp_path: Path) -> None:
    calls: list[str] = []

    class _FlakyEngine:
        def download(self, req: DownloadRequest, **kwargs: Any) -> DownloadResult:
            calls.append(req.url)
            if "explode" in req.url:
                raise RuntimeError("Unexpected disk failure")
            return DownloadResult(success=True, url=req.url, mode=req.mode, title="Recovered")

    qm = QueueManager(_FlakyEngine(), store=QueueStore(db_path=tmp_path / "q.db"))  # type: ignore[arg-type]
    qm.add(
        "https://example.com/explode",
        DownloadRequest(url="https://example.com/explode", output_dir=tmp_path),
    )
    qm.add(
        "https://example.com/ok",
        DownloadRequest(url="https://example.com/ok", output_dir=tmp_path),
    )
    assert qm.start() is True
    qm.wait_until_idle(timeout=5.0)

    items = qm.items()
    assert len(calls) == 2
    assert items[0].status == "failed"
    assert "Unexpected disk failure" in items[0].progress_message
    assert items[1].status == "completed"


def test_spotify_partial_failure_reports_counts_and_missing_tracks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnidl.spotify_resolver import SpotifyCollection, SpotifyTrack

    class _PartialYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

        def __enter__(self) -> _PartialYDL:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_info(self, url: str, download: bool = True) -> dict[str, Any]:
            if not download and url.startswith("ytsearch5:"):
                if "Missing Track" in url:
                    return {"entries": []}
                return {
                    "entries": [
                        {
                            "id": "yt_ok",
                            "title": url,
                            "channel": "Sample Artist - Topic",
                            "duration": 180,
                        }
                    ]
                }
            out_file = tmp_path / "sample_track.mp3"
            out_file.write_bytes(b"ID3")
            return {"title": "Track", "requested_downloads": [{"filepath": str(out_file)}]}

    class _FakeYtDlp:
        YoutubeDL = _PartialYDL

    col = SpotifyCollection(
        kind="playlist",
        spotify_id="SamplePLPartial",
        title="Sample Partial Playlist",
        tracks=[
            SpotifyTrack(title="Good Track 1", artists=["Sample Artist"], duration_seconds=180),
            SpotifyTrack(title="Missing Track", artists=["Sample Artist"], duration_seconds=180),
            SpotifyTrack(title="Good Track 2", artists=["Sample Artist"], duration_seconds=180),
        ],
    )
    engine = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(engine, "_import_ytdlp", lambda: _FakeYtDlp)
    monkeypatch.setattr("omnidl.engine.fetch_spotify_metadata", lambda url, proxy=None: col)
    monkeypatch.setattr("omnidl.engine.apply_spotify_tags", lambda *a, **kw: True)

    res = engine.download(
        DownloadRequest(
            url="https://open.spotify.com/playlist/SamplePLPartial",
            mode=DownloadMode.AUDIO,
            output_dir=tmp_path,
            allow_playlist=True,
        )
    )
    assert res.success is True
    assert res.warning_message is not None
    assert "2 of 3" in res.warning_message
    assert len(res.failed_items) == 1
    assert "Missing Track" in res.failed_items[0]


def test_whatsapp_transcode_omits_fixed_level_4_1_for_4k(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json as _json
    import subprocess as _sp

    from omnidl.media_processor import ensure_whatsapp_compatible_mp4

    vid = tmp_path / "sample_4k.webm"
    vid.write_bytes(b"fake-4k")
    ff = tmp_path / "ffmpeg.exe"
    fp = tmp_path / "ffprobe.exe"
    ff.write_bytes(b"x")
    fp.write_bytes(b"x")

    fake_probe = _json.dumps(
        {
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "vp9",
                    "pix_fmt": "yuv420p",
                    "width": 3840,
                    "height": 2160,
                    "sample_aspect_ratio": "1:1",
                },
                {"codec_type": "audio", "codec_name": "opus"},
            ]
        }
    )
    monkeypatch.setattr(
        _sp,
        "run",
        lambda *a, **kw: _sp.CompletedProcess(args=[], returncode=0, stdout=fake_probe, stderr=""),
    )

    captured_cmd: list[str] = []

    def _fake_run_ffmpeg(cmd: list[str], cancel_event: Any = None) -> int:
        captured_cmd.extend(cmd)
        Path(cmd[-1]).write_bytes(b"encoded-4k")
        return 0

    monkeypatch.setattr("omnidl.media_processor.run_cancellable_ffmpeg", _fake_run_ffmpeg)

    out = ensure_whatsapp_compatible_mp4(vid, ff, fp)
    assert out.suffix == ".mp4"
    assert "libx264" in captured_cmd
    assert "-level" not in captured_cmd


def test_ffmpeg_resolver_prefers_bundled_bin_over_system_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os as _os
    import sys as _sys

    from omnidl.ffmpeg_resolver import resolve_ffmpeg

    suffix = ".exe" if _os.name == "nt" else ""
    bundled_dir = tmp_path / "app" / "bin"
    bundled_dir.mkdir(parents=True)
    bundled_ff = bundled_dir / f"ffmpeg{suffix}"
    bundled_fp = bundled_dir / f"ffprobe{suffix}"
    bundled_ff.write_bytes(b"bundled")
    bundled_fp.write_bytes(b"bundled")

    sys_dir = tmp_path / "sys_path"
    sys_dir.mkdir()
    sys_ff = sys_dir / f"ffmpeg{suffix}"
    sys_ff.write_bytes(b"old-system")

    monkeypatch.delenv("OMNIDL_FFMPEG", raising=False)
    monkeypatch.setattr(_sys, "frozen", True, raising=False)
    monkeypatch.setattr(_sys, "executable", str(tmp_path / "app" / "OmniDL.exe"), raising=False)
    monkeypatch.setattr("omnidl.ffmpeg_resolver.shutil.which", lambda name: str(sys_ff) if name == "ffmpeg" else None)

    info = resolve_ffmpeg(auto_fetch=False)
    assert info.available is True
    assert info.ffmpeg_path == bundled_ff
    assert info.source == "bundled bin/"


def test_bridge_open_path_restricts_to_downloads_and_blocks_executables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads_dir = tmp_path / "downloads"
    downloads_dir.mkdir()
    good_video = downloads_dir / "sample.mp4"
    good_video.write_bytes(b"mp4")
    bad_exe_inside = downloads_dir / "sneaky.exe"
    bad_exe_inside.write_bytes(b"mz")
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("secret", encoding="utf-8")

    cfg_path = tmp_path / "config.json"
    svc = OmniDLService(
        config_path=cfg_path,
        history_store=HistoryStore(db_path=tmp_path / "h.db"),
        queue_store=QueueStore(db_path=tmp_path / "q.db"),
    )
    svc.update_settings({"output_dir": str(downloads_dir)})
    bridge = WebUIBridge(service=svc)

    opened: list[Path] = []
    monkeypatch.setattr(
        "omnidl.webui.bridge._open_os_path",
        lambda path, is_folder=False: opened.append(path) or True,
    )

    # Outside file blocked
    r_out = bridge.open_path(str(outside_file), is_folder=False)
    assert r_out["ok"] is False
    # Executable inside download folder blocked
    r_exe = bridge.open_path(str(bad_exe_inside), is_folder=False)
    assert r_exe["ok"] is False
    # Normal media inside download folder allowed
    r_ok = bridge.open_path(str(good_video), is_folder=False)
    assert r_ok["ok"] is True
    assert opened[-1] == good_video.resolve()


def test_instagram_cookies_strictly_scoped_to_instagram_domain(tmp_path: Path) -> None:
    from omnidl.instagram_media import _load_cookies_dict

    cookies_txt = tmp_path / "cookies.txt"
    cookies_txt.write_text(
        "# Netscape HTTP Cookie File\n"
        ".google.com\tTRUE\t/\tTRUE\t1999999999\tSAPISID\tgoogle_secret\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1999999999\tSID\tyoutube_secret\n"
        ".instagram.com\tTRUE\t/\tTRUE\t1999999999\tsessionid\tig_session_val\n",
        encoding="utf-8",
    )

    ig_cookies = _load_cookies_dict(
        cookies_txt, target_url="https://www.instagram.com/p/SamplePost12345/"
    )
    assert ig_cookies == {"sessionid": "ig_session_val"}
    assert "SAPISID" not in ig_cookies
    assert "SID" not in ig_cookies

    # Third-party CDN image host must NEVER receive Instagram session cookies
    cdn_cookies = _load_cookies_dict(
        cookies_txt, target_url="https://scontent.cdninstagram.com/v/sample.jpg"
    )
    assert cdn_cookies == {}


def test_cli_config_bool_fields_and_sponsorblock_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnidl import cli
    from omnidl.config import load_config

    monkeypatch.setenv("OMNIDL_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))

    assert (
        cli.main(
            [
                "config",
                "--set",
                "default_subtitles=false",
                "--set",
                "short_video_best_quality=false",
                "--set",
                "sponsorblock=remove",
            ]
        )
        == 0
    )
    cfg = load_config()
    assert cfg.default_subtitles is False
    assert cfg.short_video_best_quality is False
    assert cfg.sponsorblock == "remove"

    svc = OmniDLService(
        config_path=tmp_path / "cfg" / "config.json",
        history_store=HistoryStore(db_path=tmp_path / "data" / "h.db"),
        queue_store=QueueStore(db_path=tmp_path / "data" / "q.db"),
    )
    req = svc.build_request({"url": "https://example.com/SampleVid01"})
    assert req.sponsorblock == "remove"

    updated = svc.update_settings({"sponsorblock": "off"})
    assert updated["sponsorblock"] is None
    with pytest.raises(ValueError):
        svc.update_settings({"sponsorblock": "invalid_mode"})


def test_js_runtime_ensure_path_prepends_to_front(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os as _os

    from omnidl.js_runtime import JSRuntimeInfo, ensure_js_runtime_on_path

    bundled_dir = tmp_path / "bundled_bin"
    bundled_dir.mkdir()
    deno_exe = bundled_dir / "deno.exe"
    deno_exe.write_bytes(b"deno")

    old_dir = tmp_path / "old_system"
    old_dir.mkdir()
    monkeypatch.setenv("PATH", f"{old_dir}{_os.pathsep}{bundled_dir}")

    ensure_js_runtime_on_path(JSRuntimeInfo(name="deno", path=deno_exe, source="bundled"))
    parts = _os.environ["PATH"].split(_os.pathsep)
    assert _os.path.normcase(parts[0]) == _os.path.normcase(str(bundled_dir))
    assert len(parts) == 2


def test_windows_installer_atomic_swap_preserves_install_on_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys as _sys

    from omnidl.windows_installer import install_windows_app

    dist_dir = tmp_path / "dist_app"
    dist_dir.mkdir()
    (dist_dir / "OmniDL.exe").write_bytes(b"new-exe")

    install_dir = tmp_path / "installed_app"
    install_dir.mkdir()
    (install_dir / "OmniDL.exe").write_bytes(b"old-exe")
    (install_dir / "keep_me.dll").write_bytes(b"old-dll")

    monkeypatch.setattr(_sys, "platform", "win32")

    orig_rename = Path.rename

    def _fail_rename_on_target(self: Path, target: Path) -> Path:
        if self == install_dir:
            raise PermissionError("DLL in use")
        return orig_rename(self, target)

    monkeypatch.setattr(Path, "rename", _fail_rename_on_target)

    with pytest.raises(RuntimeError, match="currently in use"):
        install_windows_app(dist_dir, install_dir=install_dir, create_desktop_shortcut=False)

    # Original installation MUST remain 100% intact and staging dir cleaned up
    assert (install_dir / "OmniDL.exe").read_bytes() == b"old-exe"
    assert (install_dir / "keep_me.dll").read_bytes() == b"old-dll"
    assert not (tmp_path / "installed_app.staging").exists()


def test_clean_filenames_omit_media_id_and_instagram_stories_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnidl.errors import AuthenticationRequiredError
    from omnidl.ffmpeg_resolver import FFmpegInfo
    from omnidl.format_selector import build_ytdlp_options
    from omnidl.instagram_media import (
        download_instagram_stories,
        fetch_instagram_stories,
        is_instagram_story_url,
        parse_instagram_story_url,
    )
    from omnidl.url_utils import has_playlist_context

    # 1. Clean filenames omit [%(id)s]
    ff = FFmpegInfo(ffmpeg_path=None, ffprobe_path=None, source="none")
    opts = build_ytdlp_options(
        DownloadRequest(url="https://example.com/SampleVid01", output_dir=tmp_path), ff
    )
    assert "[%(id)s]" not in opts["outtmpl"]
    assert "%(height& [{}p]|)s" in opts["outtmpl"]

    # 2. Instagram Story URL detection & playlist context
    user_stories_url = "https://www.instagram.com/stories/sample_creator/"
    single_story_url = "https://www.instagram.com/stories/sample_creator/9876543210/"
    assert is_instagram_story_url(user_stories_url) is True
    assert parse_instagram_story_url(single_story_url) == ("sample_creator", "9876543210")
    assert has_playlist_context(user_stories_url) == (True, False)
    assert has_playlist_context(single_story_url) == (False, False)

    # 3. Missing Instagram sessionid cookie gives a clear diagnostic error
    no_ig_cookies = tmp_path / "other_cookies.txt"
    no_ig_cookies.write_text(
        "# Netscape HTTP Cookie File\n"
        ".example.com\tTRUE\t/\tTRUE\t1999999999\tsid\tabc\n",
        encoding="utf-8",
    )
    with pytest.raises(AuthenticationRequiredError, match="sessionid"):
        fetch_instagram_stories(user_stories_url, cookies_file=no_ig_cookies)

    # 4. Authenticated Instagram Story fetch + download (video + photo)
    ig_cookies = tmp_path / "ig_cookies.txt"
    ig_cookies.write_text(
        "# Netscape HTTP Cookie File\n"
        ".instagram.com\tTRUE\t/\tTRUE\t1999999999\tsessionid\tsample_ig_session\n"
        ".instagram.com\tTRUE\t/\tTRUE\t1999999999\tcsrftoken\tsample_csrf\n",
        encoding="utf-8",
    )

    def _fake_ig_api(url: str, **_kw: Any) -> dict[str, Any]:
        if "web_profile_info" in url:
            return {"data": {"user": {"id": "424242", "username": "sample_creator"}}}
        return {
            "reels": {
                "424242": {
                    "items": [
                        {
                            "pk": "111",
                            "video_duration": 12.5,
                            "video_versions": [
                                {"url": "https://scontent.cdninstagram.com/v/story1.mp4", "width": 1080, "height": 1920}
                            ],
                            "image_versions2": {
                                "candidates": [
                                    {"url": "https://scontent.cdninstagram.com/v/thumb1.jpg", "width": 1080, "height": 1920}
                                ]
                            },
                        },
                        {
                            "pk": "222",
                            "image_versions2": {
                                "candidates": [
                                    {"url": "https://scontent.cdninstagram.com/v/story2.jpg", "width": 1080, "height": 1920}
                                ]
                            },
                        },
                    ]
                }
            }
        }

    monkeypatch.setattr("omnidl.instagram_media._http_get", lambda *a, **kw: ("text/html", b""))
    monkeypatch.setattr("omnidl.instagram_media._http_get_ig_api", _fake_ig_api)
    col = fetch_instagram_stories(user_stories_url, cookies_file=ig_cookies)
    assert col is not None
    assert len(col.items) == 2
    assert col.items[0].is_video is True
    assert col.items[1].is_video is False

    seen_cookie_files: list[Any] = []

    def _fake_cdn_get(url: str, **kw: Any) -> tuple[str, bytes]:
        seen_cookie_files.append(kw.get("cookies_file"))
        return ("video/mp4", b"mp4-bytes") if url.endswith(".mp4") else ("image/jpeg", b"jpg-bytes")

    monkeypatch.setattr("omnidl.instagram_media._http_get", _fake_cdn_get)
    saved = download_instagram_stories(col, tmp_path / "stories_out")
    assert len(saved) == 2
    assert saved[0].suffix == ".mp4"
    assert saved[1].suffix == ".jpg"
    assert all("[" not in p.name for p in saved)
    assert seen_cookie_files == [None, None]

    # 5. Profile HTML fallback extracts target account ID (never logged-in viewer's user_id)
    from omnidl.instagram_media import (
        _extract_story_items_from_sjs_html,
        _extract_user_id_from_profile_html,
    )

    assert _extract_user_id_from_profile_html('<html>"profilePage_99887766"</html>') == "99887766"
    assert _extract_user_id_from_profile_html('<html>{"profile_id":"55443322"}</html>') == "55443322"
    assert _extract_user_id_from_profile_html('<html>{"user_id":"11111111"}</html>') is None

    sjs_html = (
        '<html><script type="application/json" data-sjs>'
        '{"xdt_api__v1__feed__reels_media":{"reels_media":[{"items":[{"pk":"777","image_versions2":'
        '{"candidates":[{"url":"https://scontent.cdninstagram.com/s777.jpg","width":1080,"height":1920}]}}]}]}}'
        "</script></html>"
    )
    sjs_items = _extract_story_items_from_sjs_html(sjs_html)
    assert len(sjs_items) == 1
    assert sjs_items[0]["pk"] == "777"

    # 6. Playlist error returning info=None with logger.errors MUST NOT falsely report skipped=True
    class _PlaylistErrorNoneYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

        def __enter__(self) -> _PlaylistErrorNoneYDL:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_info(self, url: str, download: bool = True) -> None:
            logger = self.opts.get("logger")
            if logger is not None:
                logger.error("ERROR: [instagram:story] You need to log in to access this content")
            return None

    class _FakeErrYtDlp:
        YoutubeDL = _PlaylistErrorNoneYDL

    eng = DownloadEngine(auto_fetch_ffmpeg=False, record_history=False)
    monkeypatch.setattr(eng, "_import_ytdlp", lambda: _FakeErrYtDlp)
    res_err = eng.download(
        DownloadRequest(
            url="https://www.instagram.com/stories/sample_creator/",
            output_dir=tmp_path,
            allow_playlist=True,
            allow_fallback_extractor=False,
            impersonate=False,
        )
    )
    assert res_err.success is False
    assert res_err.skipped is False
    assert res_err.error_category == "auth_required"

    # 7. Instagram Polaris GraphQL carousel selects highest-res uncropped slides & descriptive title
    from omnidl.instagram_media import extract_images_from_instagram_json, shortcode_to_media_id

    assert shortcode_to_media_id("B") == "1"
    # Private Instagram posts append a 28-character suffix to the real shortcode
    private_39_char_code = "B" + ("A" * 28)
    assert shortcode_to_media_id(private_39_char_code) == "1"
    polaris_carousel = {
        "user": {"username": "sample_news"},
        "caption": {"text": "Sample headline caption\nSecond line #tag"},
        "carousel_media": [
            {
                "media_type": 1,
                "image_versions2": {
                    "candidates": [
                        {"url": "https://scontent.cdninstagram.com/small1.jpg", "width": 320, "height": 320},
                        {"url": "https://scontent.cdninstagram.com/full1.jpg", "width": 1080, "height": 1350},
                    ]
                },
            },
            {
                "media_type": 1,
                "image_versions2": {
                    "candidates": [
                        {"url": "https://scontent.cdninstagram.com/full2.jpg", "width": 1080, "height": 1350},
                    ]
                },
            },
        ],
    }
    ig_title, ig_imgs = extract_images_from_instagram_json(polaris_carousel)
    assert ig_title == "sample_news - Sample headline caption"
    assert ig_imgs == [
        "https://scontent.cdninstagram.com/full1.jpg",
        "https://scontent.cdninstagram.com/full2.jpg",
    ]

    # Regression: Polaris GraphQL candidates often omit width/height (index 0 = full HD, last = tiny thumb)
    polaris_no_dims = {
        "user": {"username": "sample_gallery"},
        "caption": {"text": "Uncropped album test"},
        "carousel_media": [
            {
                "media_type": 1,
                "image_versions2": {
                    "candidates": [
                        {"url": "https://scontent.cdninstagram.com/v/hd_uncropped_1.jpg?stp=dst-jpg_e35_tt6"},
                        {"url": "https://scontent.cdninstagram.com/v/cropped_small_1.jpg?stp=dst-jpg_s150x150"},
                    ]
                },
            },
            {
                "media_type": 1,
                "image_versions2": {
                    "candidates": [
                        {"url": "https://scontent.cdninstagram.com/v/hd_uncropped_2.jpg?stp=dst-jpg_e35_tt6"},
                        {"url": "https://scontent.cdninstagram.com/v/cropped_small_2.jpg?stp=dst-jpg_s150x150"},
                    ]
                },
            },
        ],
    }
    t2, imgs2 = extract_images_from_instagram_json(polaris_no_dims)
    assert t2 == "sample_gallery - Uncropped album test"
    assert imgs2 == [
        "https://scontent.cdninstagram.com/v/hd_uncropped_1.jpg?stp=dst-jpg_e35_tt6",
        "https://scontent.cdninstagram.com/v/hd_uncropped_2.jpg?stp=dst-jpg_e35_tt6",
    ]
