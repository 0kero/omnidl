"""Tests for SQLite QueueStore persistence and crash recovery."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from omnidl.models import (
    AudioFormat,
    ClipRange,
    DownloadMode,
    DownloadRequest,
    DownloadResult,
    VideoQuality,
)
from omnidl.queue_manager import QueueManager
from omnidl.queue_store import QueueStore, serialize_download_request


class _StubEngine:
    def download(self, request: DownloadRequest, **_kw: Any) -> DownloadResult:
        return DownloadResult(
            success=True,
            url=request.url,
            mode=request.mode,
            title="Sample Completed Item",
        )


def test_queue_persists_across_restarts_and_never_stores_cookies_file(tmp_path: Path) -> None:
    db_path = tmp_path / "queue.db"
    store = QueueStore(db_path=db_path)

    secret_cookies = tmp_path / "cookies.txt"
    secret_cookies.write_text("# secret session cookie", encoding="utf-8")

    qm1 = QueueManager(_StubEngine(), store=store)  # type: ignore[arg-type]
    qm1.add(
        "https://example.com/watch?v=SampleVid01",
        DownloadRequest(
            url="https://example.com/watch?v=SampleVid01",
            mode=DownloadMode.AUDIO,
            quality=VideoQuality.FHD_1080,
            audio_format=AudioFormat.FLAC,
            output_dir=tmp_path / "out",
            organize_by_platform=True,
            clip=ClipRange(start=10.0, end=45.0),
            cookies_file=secret_cookies,
            auto_delete_cookies_file=True,
        ),
        title="Sample Track",
    )

    # Verify cookies_file path is NOT persisted in raw SQLite JSON
    raw_rows = store.load_rows()
    assert len(raw_rows) == 1
    assert "cookies.txt" not in raw_rows[0]["request_json"]

    # Simulate app restart with a fresh QueueManager reading the same SQLite store
    qm2 = QueueManager(_StubEngine(), store=store)  # type: ignore[arg-type]
    restored = qm2.items()
    assert len(restored) == 1
    item = restored[0]
    assert item.title == "Sample Track"
    assert item.status == "pending"
    assert item.request.mode == DownloadMode.AUDIO
    assert item.request.audio_format == AudioFormat.FLAC
    assert item.request.organize_by_platform is True
    assert item.request.clip == ClipRange(start=10.0, end=45.0)
    assert item.request.cookies_file is None
    assert item.request.auto_delete_cookies_file is False


def test_queue_store_recovers_crashed_running_item_to_pending(tmp_path: Path) -> None:
    store = QueueStore(db_path=tmp_path / "queue.db")
    req = DownloadRequest(url="https://example.com/video/SampleVid02", output_dir=tmp_path)
    store.save_rows(
        [
            {
                "item_id": "abc12345",
                "url": req.url,
                "platform": "example.com",
                "title": "Interrupted Download",
                "status": "running",
                "progress_percent": 42.5,
                "progress_message": "Downloading...",
                "request_json": serialize_download_request(req),
            }
        ]
    )

    qm = QueueManager(_StubEngine(), store=store)  # type: ignore[arg-type]
    items = qm.items()
    assert len(items) == 1
    assert items[0].status == "pending"
    assert items[0].progress_percent == 0.0
    assert "restored" in items[0].progress_message.lower()


def test_queue_persistence_clear_finished_syncs_to_sqlite(tmp_path: Path) -> None:
    store = QueueStore(db_path=tmp_path / "queue.db")
    qm = QueueManager(_StubEngine(), store=store)  # type: ignore[arg-type]
    qm.add(
        "https://example.com/video/SampleVid03",
        DownloadRequest(url="https://example.com/video/SampleVid03", output_dir=tmp_path),
    )
    assert qm.start() is True
    qm.wait_until_idle(timeout=5.0)

    assert qm.items()[0].status == "completed"
    assert qm.clear_finished() == 1
    assert store.load_rows() == []
