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

    # Legacy palette callers normalize cleanly to Graphite Indigo ("indigo")
    p_res = bridge.set_palette("onyx")
    assert p_res["ok"] is True
    assert p_res["palette"] == "indigo"
    assert bridge.get_settings()["settings"]["palette"] == "indigo"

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

    # Starting a one-off download with cookies_from_browser=None runs unauthenticated without
    # overwriting the user's saved default in Settings; Settings update_settings clears it cleanly.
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
    assert bridge.get_settings()["settings"]["cookies_from_browser"] == "edge"
    assert bridge.update_settings({"cookies_from_browser": None})["ok"] is True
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
            "palette": "indigo",
            "theme": "dark",
            "default_subtitles": True,
            "default_subtitle_langs": ["en", "ar", "fr"],
        }
    )
    assert valid_upd["ok"] is True
    assert valid_upd["settings"]["default_rate_limit"] == "5M"
    assert valid_upd["settings"]["palette"] == "indigo"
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


def test_webui_helpers_validation_open_path_and_win32_wrappers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import types

    from omnidl.webui import helpers

    # 1. validate_netscape_cookies_file matrix
    assert "does not exist" in (helpers.validate_netscape_cookies_file(tmp_path / "missing.txt") or "")
    empty_f = tmp_path / "empty.txt"
    empty_f.write_text("   \n", encoding="utf-8")
    assert "empty" in (helpers.validate_netscape_cookies_file(empty_f) or "")

    bad_f = tmp_path / "notes.txt"
    bad_f.write_text("hello world\nnot cookies\n", encoding="utf-8")
    assert "not a valid Netscape" in (helpers.validate_netscape_cookies_file(bad_f) or "")

    header_f = tmp_path / "header_cookies.txt"
    header_f.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    assert helpers.validate_netscape_cookies_file(header_f) is None

    row_f = tmp_path / "row_cookies.txt"
    row_f.write_text(".example.com\tTRUE\t/\tTRUE\t0\tsid\tval123\n", encoding="utf-8")
    assert helpers.validate_netscape_cookies_file(row_f) is None

    # 2. _hex_to_colorref (BGR order + invalid fallback)
    assert helpers._hex_to_colorref("#112233") == 0x332211
    assert helpers._hex_to_colorref("bad") == 0x14100F
    assert helpers._hex_to_colorref("#zzzzzz") == 0x14100F

    # 3. open_os_path across platforms
    assert helpers.open_os_path(tmp_path / "nope.mp4", is_folder=False) is False
    sample_file = tmp_path / "clip.mp4"
    sample_file.write_bytes(b"mp4")
    opened: list[object] = []

    monkeypatch.setattr(helpers.sys, "platform", "win32")
    monkeypatch.setattr(helpers.os, "startfile", lambda p: opened.append(("win", p)), raising=False)
    assert helpers.open_os_path(sample_file) is True
    assert helpers.open_os_path(tmp_path / "new_dir", is_folder=True) is True
    assert (tmp_path / "new_dir").is_dir()

    monkeypatch.setattr(helpers.sys, "platform", "darwin")
    monkeypatch.setattr(helpers.subprocess, "Popen", lambda cmd: opened.append(("mac", cmd)))
    assert helpers.open_os_path(sample_file) is True

    monkeypatch.setattr(helpers.sys, "platform", "linux")
    monkeypatch.setattr(helpers.subprocess, "Popen", lambda cmd: opened.append(("lin", cmd)))
    assert helpers.open_os_path(sample_file) is True
    assert [tag for tag, _ in opened] == ["win", "win", "mac", "lin"]

    # 4. Win32 titlebar & icon helpers (non-win32 returns False; mocked win32 returns True)
    assert helpers.apply_windows_titlebar_theme("OmniDL", dark=True) is False
    ico = tmp_path / "app.ico"
    ico.write_bytes(b"ico")
    assert helpers.apply_windows_window_icon("OmniDL", ico) is False

    dwm_calls: list[int] = []
    send_calls: list[int] = []

    class _FakeUser32:
        def FindWindowW(self, _cls: object, title: str) -> int:
            return 12345 if title == "OmniDL" else 0

        def LoadImageW(self, *_args: object) -> int:
            return 99

        def SendMessageW(self, _hwnd: int, _msg: int, wparam: int, _lparam: int) -> int:
            send_calls.append(wparam)
            return 0

    class _FakeDwmapi:
        def DwmSetWindowAttribute(self, _hwnd: int, attr: int, *_args: object) -> int:
            dwm_calls.append(attr)
            return 0

    monkeypatch.setattr(helpers.sys, "platform", "win32")
    monkeypatch.setattr(
        helpers.ctypes,
        "windll",
        types.SimpleNamespace(user32=_FakeUser32(), dwmapi=_FakeDwmapi()),
        raising=False,
    )
    assert helpers.apply_windows_titlebar_theme("OmniDL", dark=False, palette="indigo") is True
    assert 20 in dwm_calls and 35 in dwm_calls
    assert helpers.apply_windows_window_icon("OmniDL", ico) is True
    assert send_calls == [0, 1]
    assert helpers.apply_windows_window_icon("MissingWindow", ico) is False


def test_webui_bridge_security_dialogs_queue_lifecycle_and_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    import types

    from omnidl.errors import AuthenticationRequiredError
    from omnidl.models import DownloadMode, ProgressEvent

    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))
    out_dir = tmp_path / "downloads"
    out_dir.mkdir()
    history_store = HistoryStore(db_path=tmp_path / "data" / "history.db")
    queue_store = QueueStore(db_path=tmp_path / "data" / "queue.db")

    class _RichStubEngine(_StubEngine):
        fail_cookie_once = False
        fail_download = False

        def probe(self, url: str, **kw: Any) -> MediaInfo:
            if self.fail_cookie_once and kw.get("cookies_from_browser"):
                raise AuthenticationRequiredError(
                    "Browser DB locked",
                    category="cookie_access_failed",
                    suggestion="Close browser",
                )
            if "error-url" in url:
                raise AuthenticationRequiredError(
                    "Private video", category="auth_required", suggestion="Pass cookies"
                )
            return super().probe(url, **kw)

        def download(self, request: DownloadRequest, on_progress=None, cancel_event=None) -> DownloadResult:
            if on_progress is not None:
                on_progress(ProgressEvent(status="downloading", percent=0.0, filename="sample.mp4"))
                on_progress(ProgressEvent(status="downloading", percent=50.0, filename="sample.mp4"))
                on_progress(ProgressEvent(status="downloading", percent=100.0, filename="sample.mp4"))
            if self.fail_download:
                raise RuntimeError("Simulated crash")
            return super().download(request, on_progress=on_progress, cancel_event=cancel_event)

    stub_engine = _RichStubEngine(history_store)
    service = OmniDLService(
        app_version="3.2.0",
        config_path=tmp_path / "config.json",
        history_store=history_store,
        queue_store=queue_store,
        engine=stub_engine,  # type: ignore[arg-type]
    )
    service.update_settings({"output_dir": str(out_dir)})
    bridge = WebUIBridge(service, window_title="OmniDL Test")

    # 1. Window attachment & _emit JS evaluation
    js_calls: list[str] = []

    class _FakeWindow:
        next_dialog_result: Any = None

        def evaluate_js(self, code: str) -> None:
            js_calls.append(code)

        def create_file_dialog(self, *_args: Any, **_kw: Any) -> Any:
            return self.next_dialog_result

    fake_win = _FakeWindow()
    bridge.attach_window(fake_win)
    bridge._log("hello bridge")
    assert any("window.__omnidlEvent" in c for c in js_calls)

    # 2. inspect_url edge cases: empty, invalid, bad cookies.txt warning, cookie fallback, error
    assert bridge.inspect_url("")["ok"] is False
    assert bridge.inspect_url("not_a_url")["ok"] is False

    bad_cookie_file = tmp_path / "bad_cookies.txt"
    bad_cookie_file.write_text("not netscape", encoding="utf-8")
    r_bad_c = bridge.inspect_url("https://example.com/watch?v=SampleVid01", cookies_file=str(bad_cookie_file))
    assert r_bad_c["ok"] is True
    assert r_bad_c["cookie_warning"] is not None

    stub_engine.fail_cookie_once = True
    r_fb = bridge.inspect_url(
        "https://example.com/watch?v=SampleVid02", cookies_from_browser="firefox"
    )
    assert r_fb["ok"] is True
    assert "without cookies" in (r_fb["cookie_warning"] or "")
    stub_engine.fail_cookie_once = False

    r_err = bridge.inspect_url("https://example.com/error-url")
    assert r_err["ok"] is False
    assert r_err["suggestion"] == "Pass cookies"

    # 3. estimate_size edge cases (invalid URL, uncached, opposite allow_playlist fallback)
    assert bridge.estimate_size("bad_url")["ok"] is False
    assert bridge.estimate_size("https://example.com/uncached")["ok"] is False
    assert bridge.estimate_size("https://example.com/watch?v=SampleVid01", True)["ok"] is True

    # 4. Dialogs (browse_folder, browse_cookies_file, export_history_dialog)
    import importlib.machinery

    fake_wv = types.ModuleType("webview")
    fake_wv.__spec__ = importlib.machinery.ModuleSpec("webview", None)
    fake_wv.FileDialog = types.SimpleNamespace(FOLDER=20, OPEN=10, SAVE=30)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "webview", fake_wv)

    fake_win.next_dialog_result = [str(out_dir)]
    assert bridge.browse_folder()["ok"] is True

    good_cookie = tmp_path / "good_cookies.txt"
    good_cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    fake_win.next_dialog_result = [str(good_cookie)]
    assert bridge.browse_cookies_file()["ok"] is True
    fake_win.next_dialog_result = [str(bad_cookie_file)]
    assert bridge.browse_cookies_file()["ok"] is False

    export_dest = tmp_path / "hist.csv"
    fake_win.next_dialog_result = [str(export_dest)]
    assert bridge.export_history_dialog("csv")["ok"] is True
    fake_win.next_dialog_result = None
    assert bridge.export_history_dialog("json")["cancelled"] is True

    # 5. open_path containment, open_log_file, and open_external_url hardening
    monkeypatch.setattr("omnidl.webui.bridge._open_os_path", lambda p, is_folder=False: True)
    inside_mp4 = out_dir / "inside.mp4"
    inside_mp4.write_bytes(b"ok")
    inside_exe = out_dir / "danger.exe"
    inside_exe.write_bytes(b"mz")
    outside_mp4 = tmp_path / "outside.mp4"
    outside_mp4.write_bytes(b"outside")

    assert bridge.open_path(str(inside_mp4))["ok"] is True
    assert bridge.open_path(str(inside_exe))["ok"] is False
    assert bridge.open_path(str(outside_mp4))["ok"] is False
    assert bridge.open_path("")["ok"] is False

    # Exact file recorded in History outside output_dir is allowed
    history_store.record(
        DownloadRequest(url="https://example.com/SampleVid09", output_dir=tmp_path),
        DownloadResult(
            success=True,
            url="https://example.com/SampleVid09",
            mode=DownloadMode.VIDEO,
            output_files=[outside_mp4],
        ),
    )
    assert bridge.open_path(str(outside_mp4))["ok"] is True
    assert bridge.open_path(str(outside_mp4.parent), is_folder=True)["ok"] is True
    assert bridge.open_log_file()["ok"] is True

    opened_urls: list[str] = []
    monkeypatch.setattr("omnidl.webui.bridge.webbrowser.open", lambda u: opened_urls.append(u))
    assert bridge.open_external_url("https://example.com/releases")["ok"] is True
    assert bridge.open_external_url("javascript:alert(1)")["ok"] is False
    assert bridge.open_external_url("https://")["ok"] is False
    assert bridge.open_external_url(None)["ok"] is False  # type: ignore[arg-type]
    assert opened_urls == ["https://example.com/releases"]

    # 6. queue_add validates playlist_items upfront & full queue lifecycle executes cleanly
    assert bridge.queue_add({"url": "https://example.com/v1", "playlist_items": "bad-range"})["ok"] is False
    assert bridge.queue_start()["ok"] is False  # empty queue
    qa = bridge.queue_add({"url": "https://example.com/v1", "output_dir": str(out_dir)})
    assert qa["ok"] is True
    assert bridge.queue_list()["pending_count"] == 1
    assert bridge.queue_start()["ok"] is True

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and bridge.has_active_work():
        time.sleep(0.03)
    assert bridge.queue_clear_finished()["removed"] == 1
    assert bridge.queue_retry_failed()["retried"] == 0
    assert bridge.queue_remove("nonexistent")["ok"] is False
    assert bridge.queue_stop()["ok"] is True

    # 7. cancel_download idle, start_download crash & auto_delete_cookies_file=False safety
    assert bridge.cancel_download()["ok"] is False
    assert bridge.start_download({"url": "https://example.com/v2", "playlist_items": "invalid"})["ok"] is False

    stub_engine.fail_download = True
    done_ev: list[dict[str, Any]] = []
    monkeypatch.setattr(bridge, "_emit", lambda name, data: done_ev.append(data) if name == "download_done" else None)
    missing_cookie = tmp_path / "gone_cookies.txt"
    bridge.start_download(
        {
            "url": "https://example.com/v3",
            "output_dir": str(out_dir),
            "cookies_file": str(missing_cookie),
            "auto_delete_cookies_file": False,
        }
    )
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not done_ev:
        time.sleep(0.02)
    assert len(done_ev) == 1
    assert done_ev[0]["result"]["success"] is False
    # Regression: cookies_deleted must be False when auto_delete_cookies_file was False
    assert done_ev[0]["cookies_deleted"] is False

    # 8. history_clear, diagnostics, check_updates guard, and shutdown_active_work
    assert bridge.history_clear()["total_count"] == 0
    assert bridge.get_diagnostics()["ok"] is True

    monkeypatch.setattr(
        service,
        "check_updates",
        lambda install_engine=True: {"engine": {"updated": False}, "app": {"update_available": False}},
    )
    assert bridge.check_updates(install_engine=False)["ok"] is True
    bridge._downloading = True
    assert bridge.check_updates(install_engine=True)["ok"] is False
    bridge.shutdown_active_work()
    bridge._downloading = False

    # 9. maybe_run_weekly_update emits weekly_update_result when due
    weekly_ev: list[dict[str, Any]] = []
    monkeypatch.setattr(
        bridge, "_emit", lambda name, data: weekly_ev.append(data) if name == "weekly_update_result" else None
    )
    service.update_settings({"last_update_check_ts": 0.0, "last_app_update_check_ts": 0.0})
    bridge.maybe_run_weekly_update()
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not weekly_ev:
        time.sleep(0.02)
    assert len(weekly_ev) == 1
    assert weekly_ev[0]["ok"] is True

