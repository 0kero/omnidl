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
