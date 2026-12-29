"""Tests for sequential multi-URL QueueManager."""

from __future__ import annotations

from pathlib import Path

from omnidl.models import AudioFormat, DownloadMode, DownloadRequest, DownloadResult, VideoQuality
from omnidl.queue_manager import QueueManager


class _StubEngine:
    def __init__(self) -> None:
        self.calls: list[tuple[str, DownloadMode, VideoQuality]] = []

    def download(self, request: DownloadRequest, **_kwargs: object) -> DownloadResult:
        self.calls.append((request.url, request.mode, request.quality))
        if "fail" in request.url:
            return DownloadResult(
                success=False,
                url=request.url,
                mode=request.mode,
                platform="YouTube",
                error_category="unavailable",
                error_message="Video unavailable",
            )
        return DownloadResult(
            success=True,
            url=request.url,
            mode=request.mode,
            platform="YouTube",
            title=f"Title for {request.url}",
        )


def test_queue_sequential_execution_and_retry(tmp_path: Path) -> None:
    stub = _StubEngine()
    qm = QueueManager(stub)  # type: ignore[arg-type]

    item1 = qm.add(
        "https://youtu.be/one",
        DownloadRequest(url="", mode=DownloadMode.VIDEO, quality=VideoQuality.FHD_1080, output_dir=tmp_path),
    )
    item2 = qm.add(
        "https://youtu.be/fail",
        DownloadRequest(url="", mode=DownloadMode.AUDIO, audio_format=AudioFormat.MP3, output_dir=tmp_path),
    )
    item3 = qm.add(
        "https://youtu.be/three",
        DownloadRequest(url="", mode=DownloadMode.VIDEO, quality=VideoQuality.HD_720, output_dir=tmp_path),
    )

    assert qm.pending_count == 3
    assert qm.start() is True
    qm.wait_until_idle(timeout=5.0)

    assert [c[0] for c in stub.calls] == [
        "https://youtu.be/one",
        "https://youtu.be/fail",
        "https://youtu.be/three",
    ]
    assert stub.calls[0][1] == DownloadMode.VIDEO
    assert stub.calls[1][1] == DownloadMode.AUDIO
    assert item1.status == "completed"
    assert item2.status == "failed"
    assert item3.status == "completed"

    # Retry failed only re-queues item2
    assert qm.retry_failed() == 1
    assert item2.status == "pending"

    # Clear finished removes item1 & item3, keeping pending item2
    assert qm.clear_finished() == 2
    assert [it.item_id for it in qm.items()] == [item2.item_id]


def test_queue_add_many_validates_urls(tmp_path: Path) -> None:
    qm = QueueManager(_StubEngine())  # type: ignore[arg-type]
    added, rejected = qm.add_many(
        ["# comment", "https://youtu.be/a", "not a url", "tiktok.com/@u/video/1"],
        DownloadRequest(url="", output_dir=tmp_path),
    )
    assert len(added) == 2
    assert len(rejected) == 1


def test_clear_finished_deletes_deferred_cookies_file(tmp_path: Path) -> None:
    from omnidl.models import DownloadMode, DownloadRequest, DownloadResult
    from omnidl.queue_store import QueueStore

    ck = tmp_path / "sample_session_cookies.txt"
    ck.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

    qm = QueueManager(
        engine=type("_Eng", (), {})(),  # type: ignore[arg-type]
        store=QueueStore(tmp_path / "q.db"),
    )
    req = DownloadRequest(
        url="https://example.com/v1",
        mode=DownloadMode.VIDEO,
        output_dir=tmp_path,
        cookies_file=ck,
        auto_delete_cookies_file=True,
    )
    item = qm.add(req.url, req)
    item.status = "completed"
    item.result = DownloadResult(success=True, url=req.url, mode=DownloadMode.VIDEO)

    removed = qm.clear_finished()
    assert removed == 1
    assert not ck.exists()

