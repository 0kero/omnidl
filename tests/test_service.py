"""Black-box unit tests for the UI-agnostic OmniDLService facade."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnidl.history import HistoryStore
from omnidl.models import DownloadMode, DownloadRequest, DownloadResult, MediaInfo
from omnidl.queue_store import QueueStore
from omnidl.service import OmniDLService
from omnidl.updater import AppUpdateCheckResult, UpdateCheckResult


class _StubEngine:
    def __init__(self, history_store: HistoryStore) -> None:
        self._history = history_store

    def probe(self, url: str, **_kw: Any) -> MediaInfo:
        return MediaInfo(
            url=url,
            title="Sample Service Media",
            platform="YouTube",
            duration_seconds=120.0,
            video_heights=[1080, 720],
            thumbnail_url="https://example.com/thumb.jpg",
        )

    def download(self, request: DownloadRequest, **_kw: Any) -> DownloadResult:
        out = request.output_dir / "sample.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4-bytes")
        res = DownloadResult(
            success=True,
            url=request.url,
            mode=request.mode,
            platform="YouTube",
            title="Sample Service Media",
            output_files=[out],
            elapsed_seconds=1.1,
        )
        self._history.record(request, res)
        return res


def test_service_settings_inspect_download_history_and_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))
    history_store = HistoryStore(db_path=tmp_path / "data" / "history.db")
    queue_store = QueueStore(db_path=tmp_path / "data" / "queue.db")
    cfg_path = tmp_path / "config.json"

    svc = OmniDLService(
        app_version="2.9.9",
        config_path=cfg_path,
        history_store=history_store,
        queue_store=queue_store,
        engine=_StubEngine(history_store),  # type: ignore[arg-type]
    )

    # Settings read & update
    updated = svc.update_settings(
        {
            "output_dir": str(tmp_path / "out"),
            "organize_by_platform": True,
            "default_subtitle_langs": "en, ar",
        }
    )
    assert updated["organize_by_platform"] is True
    assert updated["default_subtitle_langs"] == ["en", "ar"]
    with pytest.raises(ValueError, match="Unknown setting"):
        svc.update_settings({"nonexistent_key": 123})

    # Inspect
    info = svc.inspect_url("https://www.youtube.com/watch?v=SampleVid01")
    assert info["title"] == "Sample Service Media"
    assert info["suggested_mode"] == "video"
    assert info["thumbnail_url"] == "https://example.com/thumb.jpg"

    # Download & History + Export
    res = svc.download_sync(
        {
            "url": "https://www.youtube.com/watch?v=SampleVid01",
            "mode": "video",
            "quality": "1080p",
            "output_dir": str(tmp_path / "out"),
        }
    )
    assert res["success"] is True
    assert len(res["output_files"]) == 1

    entries = svc.history_list()
    assert len(entries) == 1
    assert entries[0]["title"] == "Sample Service Media"

    json_export = tmp_path / "exports" / "history.json"
    csv_export = tmp_path / "exports" / "history.csv"
    assert svc.history_export(str(json_export), fmt="json") == 1
    assert svc.history_export(str(csv_export), fmt="csv") == 1
    parsed = json.loads(json_export.read_text(encoding="utf-8"))
    assert parsed[0]["title"] == "Sample Service Media"
    assert "Sample Service Media" in csv_export.read_text(encoding="utf-8-sig")

    assert svc.history_delete(entries[0]["id"]) is True
    assert svc.history_list() == []


def test_service_queue_reorder_and_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))
    history_store = HistoryStore(db_path=tmp_path / "data" / "history.db")
    queue_store = QueueStore(db_path=tmp_path / "data" / "queue.db")
    svc = OmniDLService(
        app_version="2.9.9",
        config_path=tmp_path / "config.json",
        history_store=history_store,
        queue_store=queue_store,
        engine=_StubEngine(history_store),  # type: ignore[arg-type]
    )

    it1 = svc.queue_add({"url": "https://example.com/v/SampleVid01"}, title="First")
    it2 = svc.queue_add({"url": "https://example.com/v/SampleVid02"}, title="Second")
    assert [i["title"] for i in svc.queue_list()] == ["First", "Second"]

    assert svc.queue_move(it2["item_id"], -1) is True
    assert [i["title"] for i in svc.queue_list()] == ["Second", "First"]
    assert svc.queue.has_pending_url("https://example.com/v/SampleVid01") is True

    assert svc.queue_clear_all() == 2
    assert svc.queue_list() == []
    assert it1["item_id"] != it2["item_id"]

    # Updates check
    monkeypatch.setattr(
        "omnidl.service.check_for_updates",
        lambda: UpdateCheckResult("2026.12.12", "2026.12.12", False, []),
    )
    monkeypatch.setattr(
        "omnidl.service.check_for_app_update",
        lambda ver: AppUpdateCheckResult(ver, "3.0.0", True, "https://example.com/releases/v3.0.0"),
    )
    upd = svc.check_updates(install_engine=False)
    assert upd["engine"]["update_available"] is False
    assert upd["app"]["update_available"] is True
    assert upd["app"]["latest_version"] == "3.0.0"

    # Storage check & app info
    storage = svc.check_storage(str(tmp_path / "writable"))
    assert storage["ok"] is True
    app_info = svc.get_app_info()
    assert app_info["version"] == "2.9.9"
    assert DownloadMode.VIDEO.value == "video"
