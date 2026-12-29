"""Tests for SQLite persistent download history store."""

from __future__ import annotations

from pathlib import Path

from omnidl.history import HistoryStore
from omnidl.models import AudioFormat, DownloadMode, DownloadRequest, DownloadResult, VideoQuality


def test_history_record_search_delete_and_clear(tmp_path: Path) -> None:
    store = HistoryStore(db_path=tmp_path / "history.db")
    assert store.count() == 0

    vid_file = tmp_path / "demo.mp4"
    vid_file.write_bytes(b"x" * 4096)

    req1 = DownloadRequest(
        url="https://youtu.be/abc",
        mode=DownloadMode.VIDEO,
        quality=VideoQuality.FHD_1080,
    )
    res1 = DownloadResult(
        success=True,
        url="https://youtu.be/abc",
        mode=DownloadMode.VIDEO,
        platform="YouTube",
        title="Python Tutorial",
        output_files=[vid_file],
        elapsed_seconds=3.2,
    )
    id1 = store.record(req1, res1)

    req2 = DownloadRequest(
        url="https://soundcloud.com/a/b",
        mode=DownloadMode.AUDIO,
        audio_format=AudioFormat.MP3,
        audio_bitrate="320",
    )
    res2 = DownloadResult(
        success=False,
        url="https://soundcloud.com/a/b",
        mode=DownloadMode.AUDIO,
        platform="SoundCloud",
        error_category="network",
        error_message="Timed out",
    )
    store.record(req2, res2)

    assert store.count() == 2
    entries = store.list_entries()
    assert len(entries) == 2
    assert entries[0].status == "failed"
    assert entries[1].status == "completed"
    assert entries[1].total_size_bytes == 4096
    assert entries[1].format_summary == "1080p MP4"

    # Search filter
    yt_only = store.list_entries(search="Tutorial")
    assert len(yt_only) == 1
    assert yt_only[0].id == id1

    # Export JSON & CSV
    json_out = tmp_path / "history.json"
    csv_out = tmp_path / "history.csv"
    assert store.export_entries(json_out, fmt="json") == 2
    assert store.export_entries(csv_out, fmt="csv") == 2
    assert "Python Tutorial" in json_out.read_text(encoding="utf-8")
    assert "Python Tutorial" in csv_out.read_text(encoding="utf-8-sig")

    # Delete single & clear
    assert store.delete_entry(id1) is True
    assert store.delete_entry(999999) is False
    assert store.count() == 1
    assert store.clear() == 1
    assert store.count() == 0


def test_sqlite_stores_set_pragma_user_version(tmp_path: Path) -> None:
    from omnidl.queue_store import QueueStore

    hs = HistoryStore(db_path=tmp_path / "h_ver.db")
    qs = QueueStore(db_path=tmp_path / "q_ver.db")
    assert hs.schema_version() == HistoryStore.SCHEMA_VERSION == 1
    assert qs.schema_version() == QueueStore.SCHEMA_VERSION == 1

