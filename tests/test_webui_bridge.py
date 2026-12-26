"""Headless unit tests for the OmniDL v3.0 WebUIBridge JS <-> Python controller."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from omnidl.history import HistoryStore
from omnidl.models import DownloadRequest, DownloadResult, FormatOption, MediaInfo
from omnidl.queue_store import QueueStore
from omnidl.service import OmniDLService
from omnidl.webui.bridge import WebUIBridge


class _StubEngine:
    def __init__(self, history_store: HistoryStore) -> None:
        self._history = history_store

    def probe(self, url: str, **_kw: Any) -> MediaInfo:
        return MediaInfo(
            url=url,
            title="Sample Bridge Video",
            platform="YouTube",
            duration_seconds=180.0,
            video_heights=[1080, 720],
            manual_subtitles=["en"],
            auto_subtitles=["en-orig", "ar"],
            thumbnail_url="https://example.com/sample_thumb.jpg",
            formats=[
                FormatOption(
                    format_id="137",
                    ext="mp4",
                    resolution="1920x1080",
                    height=1080,
                    vcodec="avc1",
                    acodec="none",
                    filesize_bytes=30 * 1024 * 1024,
                    filesize_is_exact=True,
                ),
                FormatOption(
                    format_id="140",
                    ext="m4a",
                    resolution="audio only",
                    vcodec="none",
                    acodec="mp4a",
                    abr=128.0,
                    filesize_bytes=3 * 1024 * 1024,
                    filesize_is_exact=True,
                ),
            ],
        )

    def download(self, request: DownloadRequest, **kw: Any) -> DownloadResult:
        out = request.output_dir / "sample_bridge.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4-content")
        res = DownloadResult(
            success=True,
            url=request.url,
            mode=request.mode,
            platform="YouTube",
            title="Sample Bridge Video",
            output_files=[out],
            elapsed_seconds=0.5,
        )
        self._history.record(request, res)
        return res


def test_webui_bridge_bootstrap_inspect_estimate_theme_and_queue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))
    history_store = HistoryStore(db_path=tmp_path / "data" / "history.db")
    queue_store = QueueStore(db_path=tmp_path / "data" / "queue.db")
    service = OmniDLService(
        app_version="3.0.0",
        config_path=tmp_path / "config.json",
        history_store=history_store,
        queue_store=queue_store,
        engine=_StubEngine(history_store),  # type: ignore[arg-type]
    )
    bridge = WebUIBridge(service, window_title="OmniDL Test")

    boot = bridge.get_bootstrap()
    assert boot["ok"] is True
    assert boot["app"]["version"] == "3.0.0"
    assert boot["settings"]["theme"] == "dark"

    # Theme & Palette switch persists
    t_res = bridge.set_theme("light")
    assert t_res["ok"] is True
    assert t_res["theme"] == "light"
    assert bridge.get_settings()["settings"]["theme"] == "light"

    p_res = bridge.set_palette("onyx")
    assert p_res["ok"] is True
    assert p_res["palette"] == "onyx"
    assert bridge.get_settings()["settings"]["palette"] == "onyx"

    # Inspect + cache hit + size estimation + smart subtitle availability
    url = "https://www.youtube.com/watch?v=SampleVid01"
    insp1 = bridge.inspect_url(url)
    assert insp1["ok"] is True
    assert insp1["from_cache"] is False
    assert insp1["info"]["title"] == "Sample Bridge Video"
    assert insp1["info"]["manual_subtitles"] == ["en"]
    assert insp1["info"]["native_auto_subtitles"] == ["en-orig"]
    assert insp1["info"]["has_subtitles"] is True
    assert boot["settings"]["default_subtitles"] is False

    insp2 = bridge.inspect_url(url)
    assert insp2["ok"] is True
    assert insp2["from_cache"] is True

    est = bridge.estimate_size(url, False, "video", "1080p")
    assert est["ok"] is True
    assert "MB" in est["label"]

    # Queue operations & reordering
    q1 = bridge.queue_add({"url": url, "output_dir": str(tmp_path / "out")})
    q2 = bridge.queue_add(
        {"url": "https://www.youtube.com/watch?v=SampleVid02", "output_dir": str(tmp_path / "out")},
        title="Second Video",
    )
    assert q1["ok"] is True and q2["ok"] is True
    assert len(q2["items"]) == 2

    moved = bridge.queue_move(q2["item"]["item_id"], -1)
    assert moved["ok"] is True
    assert moved["items"][0]["title"] == "Second Video"

    cleared = bridge.queue_clear_all()
    assert cleared["removed"] == 2

    # Start async download and wait for completion + history record
    events: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(bridge, "_emit", lambda name, data: events.append((name, data)))

    dl = bridge.start_download(
        {
            "url": url,
            "mode": "video",
            "quality": "1080p",
            "output_dir": str(tmp_path / "out"),
        }
    )
    assert dl["ok"] is True

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not any(n == "download_done" for n, _ in events):
        time.sleep(0.05)

    done_events = [d for n, d in events if n == "download_done"]
    assert len(done_events) == 1
    assert done_events[0]["result"]["success"] is True

    hist = bridge.history_list()
    assert hist["total_count"] == 1
    assert bridge.history_delete(hist["items"][0]["id"])["total_count"] == 0


def test_webui_bridge_cookies_reset_probe_cache_and_settings_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))
    history_store = HistoryStore(db_path=tmp_path / "data" / "history.db")
    queue_store = QueueStore(db_path=tmp_path / "data" / "queue.db")
    probe_calls: list[tuple[str, str | None]] = []

    class _CountingStubEngine(_StubEngine):
        def probe(self, url: str, **kw: Any) -> MediaInfo:
            probe_calls.append((url, kw.get("cookies_from_browser")))
            return super().probe(url, **kw)

    service = OmniDLService(
        app_version="3.0.0",
        config_path=tmp_path / "config.json",
        history_store=history_store,
        queue_store=queue_store,
        engine=_CountingStubEngine(history_store),  # type: ignore[arg-type]
    )
    bridge = WebUIBridge(service, window_title="OmniDL Test")
    monkeypatch.setattr(bridge, "_emit", lambda _n, _d: None)

    # Regression: enabling browser cookies then explicitly setting None must NOT stay sticky
    service.update_settings({"cookies_from_browser": "edge"})
    req_with_default = service.build_request({"url": "https://example.com/SampleVid01"})
    assert req_with_default.cookies_from_browser == "edge"

    req_explicit_none = service.build_request(
        {"url": "https://example.com/SampleVid01", "cookies_from_browser": None}
    )
    assert req_explicit_none.cookies_from_browser is None

    # Starting a download with cookies_from_browser=None clears config persistence too
    res = bridge.start_download(
        {
            "url": "https://example.com/SampleVid01",
            "cookies_from_browser": None,
            "output_dir": str(tmp_path / "out"),
        }
    )
    assert res["ok"] is True
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and bridge.has_active_work():
        time.sleep(0.02)
    assert bridge.get_settings()["settings"]["cookies_from_browser"] is None

    # Probe cache: auth-aware key + force_refresh bypass
    u = "https://www.youtube.com/watch?v=SampleVid03"
    r1 = bridge.inspect_url(u, False, None, None)
    r2 = bridge.inspect_url(u, False, None, None)
    r3 = bridge.inspect_url(u, False, "firefox", None)
    r4 = bridge.inspect_url(u, False, "firefox", None, True)
    assert r1["from_cache"] is False
    assert r2["from_cache"] is True
    assert r3["from_cache"] is False
    assert r4["from_cache"] is False
    assert len(probe_calls) == 3

    # Settings validation guards
    assert bridge.update_settings({"default_rate_limit": "not-a-rate"})["ok"] is False
    assert bridge.update_settings({"default_proxy": "ftp://example.com:21"})["ok"] is False
    assert bridge.update_settings({"concurrent_fragments": 99})["ok"] is False
    assert bridge.update_settings({"palette": "neon-rainbow"})["ok"] is False
    assert bridge.update_settings({"theme": "sepia"})["ok"] is False
    assert bridge.update_settings({"default_subtitle_langs": ["en", "bad lang!"]})["ok"] is False

    valid_upd = bridge.update_settings(
        {
            "default_rate_limit": "5M",
            "default_proxy": "socks5://127.0.0.1:1080",
            "concurrent_fragments": 6,
            "palette": "sage",
            "theme": "dark",
            "default_subtitles": True,
            "default_subtitle_langs": ["en", "ar", "fr"],
        }
    )
    assert valid_upd["ok"] is True
    assert valid_upd["settings"]["default_rate_limit"] == "5M"
    assert valid_upd["settings"]["palette"] == "sage"
    assert valid_upd["settings"]["default_subtitles"] is True
    assert valid_upd["settings"]["default_subtitle_langs"] == ["en", "ar", "fr"]

    # Bulk queue add reports rejected invalid lines cleanly
    bulk = bridge.queue_add_bulk(
        "https://example.com/SampleVid04\nnot_a_valid_url\nhttps://example.com/SampleVid05",
        {"output_dir": str(tmp_path / "out")},
    )
    assert bulk["ok"] is True
    assert bulk["added_count"] == 2
    assert len(bulk["rejected"]) == 1

    # Reset settings restores defaults cleanly (including default_subtitles=False)
    rst = bridge.reset_settings()
    assert rst["ok"] is True
    assert rst["settings"]["palette"] == "indigo"
    assert rst["settings"]["default_subtitles"] is False
    assert rst["settings"]["default_rate_limit"] is None
