"""Persistent SQLite storage for OmniDL's download queue."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .models import AudioFormat, ClipRange, DownloadMode, DownloadRequest, ImageFormat, VideoQuality
from .updater import get_data_dir
from .validation import proxy_has_credentials as _proxy_has_credentials


def get_queue_db_path() -> Path:
    return get_data_dir() / "queue.db"


def serialize_download_request(
    req: DownloadRequest,
    *,
    preserve_auth_reattach: bool = False,
) -> str:
    """Serialize a DownloadRequest to JSON while strictly excluding cookie paths and proxy credentials."""
    had_cookies_file = (req.cookies_file is not None) or preserve_auth_reattach
    had_auth_proxy = _proxy_has_credentials(req.proxy)
    payload: dict[str, Any] = {
        "url": req.url,
        "mode": req.mode.value,
        "quality": req.quality.value,
        "audio_format": req.audio_format.value,
        "audio_bitrate": req.audio_bitrate,
        "image_format": req.image_format.value,
        "compat_mp4": req.compat_mp4,
        "output_dir": str(req.output_dir),
        "organize_by_platform": req.organize_by_platform,
        "filename_template": req.filename_template,
        "allow_playlist": req.allow_playlist,
        "playlist_items": req.playlist_items,
        "playlist_subfolder": req.playlist_subfolder,
        "subtitles": req.subtitles,
        "subtitle_langs": list(req.subtitle_langs),
        "write_auto_subtitles": req.write_auto_subtitles,
        "embed_thumbnail": req.embed_thumbnail,
        "embed_metadata": req.embed_metadata,
        "clip": {"start": req.clip.start, "end": req.clip.end} if req.clip else None,
        "sponsorblock": req.sponsorblock,
        "cookies_from_browser": req.cookies_from_browser,
        # Security: NEVER persist cookies_file paths or proxy credentials on disk across restarts
        "cookies_file": None,
        "auto_delete_cookies_file": False,
        "had_cookies_file": had_cookies_file,
        "had_auth_proxy": had_auth_proxy,
        "proxy": None if had_auth_proxy else req.proxy,
        "rate_limit": req.rate_limit,
        "archive_file": str(req.archive_file) if req.archive_file else None,
        "concurrent_fragments": req.concurrent_fragments,
        "retries": req.retries,
        "impersonate": req.impersonate,
        "allow_fallback_extractor": req.allow_fallback_extractor,
        "ffmpeg_location": req.ffmpeg_location,
        "quiet": req.quiet,
        "overwrite": req.overwrite,
    }
    return json.dumps(payload, ensure_ascii=False)


def deserialize_download_request(raw: str, fallback_url: str) -> DownloadRequest:
    """Reconstruct a DownloadRequest from persisted JSON with safe fallbacks."""
    data = json.loads(raw)
    if not isinstance(data, dict):
        return DownloadRequest(url=fallback_url)

    clip_raw = data.get("clip")
    clip: ClipRange | None = None
    if isinstance(clip_raw, dict) and "start" in clip_raw and "end" in clip_raw:
        try:
            clip = ClipRange(start=float(clip_raw["start"]), end=float(clip_raw["end"]))
        except ValueError:
            clip = None

    try:
        mode = DownloadMode(data.get("mode", DownloadMode.VIDEO.value))
    except ValueError:
        mode = DownloadMode.VIDEO

    try:
        quality = VideoQuality(data.get("quality", VideoQuality.BEST.value))
    except ValueError:
        quality = VideoQuality.BEST

    try:
        audio_format = AudioFormat(data.get("audio_format", AudioFormat.MP3.value))
    except ValueError:
        audio_format = AudioFormat.MP3

    try:
        image_format = ImageFormat(data.get("image_format", ImageFormat.ORIGINAL.value))
    except ValueError:
        image_format = ImageFormat.ORIGINAL

    sub_langs = data.get("subtitle_langs")
    if not isinstance(sub_langs, list) or not all(isinstance(x, str) for x in sub_langs):
        sub_langs = ["en", "ar"]

    archive_raw = data.get("archive_file")
    out_raw = data.get("output_dir")
    raw_proxy = data.get("proxy")
    safe_proxy = None if _proxy_has_credentials(raw_proxy) else raw_proxy

    def _safe_int(val: Any, default: int, lo: int, hi: int) -> int:
        try:
            return max(lo, min(hi, int(val)))
        except (TypeError, ValueError):
            return default

    return DownloadRequest(
        url=str(data.get("url") or fallback_url),
        mode=mode,
        quality=quality,
        audio_format=audio_format,
        audio_bitrate=str(data.get("audio_bitrate") or "192"),
        image_format=image_format,
        compat_mp4=bool(data.get("compat_mp4", True)),
        output_dir=Path(out_raw) if out_raw else DownloadRequest(url=fallback_url).output_dir,
        organize_by_platform=bool(data.get("organize_by_platform", False)),
        filename_template=data.get("filename_template"),
        allow_playlist=bool(data.get("allow_playlist", False)),
        playlist_items=data.get("playlist_items"),
        playlist_subfolder=bool(data.get("playlist_subfolder", True)),
        subtitles=bool(data.get("subtitles", False)),
        subtitle_langs=sub_langs,
        write_auto_subtitles=bool(data.get("write_auto_subtitles", True)),
        embed_thumbnail=bool(data.get("embed_thumbnail", True)),
        embed_metadata=bool(data.get("embed_metadata", True)),
        clip=clip,
        sponsorblock=data.get("sponsorblock"),
        cookies_from_browser=data.get("cookies_from_browser"),
        cookies_file=None,
        auto_delete_cookies_file=False,
        proxy=safe_proxy,
        rate_limit=data.get("rate_limit"),
        archive_file=Path(archive_raw) if archive_raw else None,
        concurrent_fragments=_safe_int(data.get("concurrent_fragments"), 4, 1, 16),
        retries=_safe_int(data.get("retries"), 5, 0, 50),
        impersonate=bool(data.get("impersonate", True)),
        allow_fallback_extractor=bool(data.get("allow_fallback_extractor", True)),
        ffmpeg_location=data.get("ffmpeg_location"),
        quiet=bool(data.get("quiet", False)),
        overwrite=bool(data.get("overwrite", False)),
    )


class QueueStore:
    """Thread-safe SQLite backing store for persisting QueueItems across app restarts."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or get_queue_db_path()
        self._lock = threading.Lock()
        self._init_db()

    @contextlib.contextmanager
    def _connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 10000")
            if write:
                conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                if write:
                    conn.execute("COMMIT")
            except Exception:
                if write and conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    SCHEMA_VERSION = 1

    def _init_db(self) -> None:
        with self._lock, self._connect(write=False) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
        with self._lock, self._connect(write=True) as conn:
            row = conn.execute("PRAGMA user_version").fetchone()
            cur_ver = int(row[0]) if row else 0
            if cur_ver < 1:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS queue_items (
                        position INTEGER NOT NULL,
                        item_id TEXT PRIMARY KEY,
                        url TEXT NOT NULL,
                        platform TEXT NOT NULL,
                        title TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'pending',
                        progress_percent REAL NOT NULL DEFAULT 0.0,
                        progress_message TEXT NOT NULL DEFAULT 'Queued',
                        request_json TEXT NOT NULL
                    )
                    """
                )
                conn.execute(f"PRAGMA user_version = {self.SCHEMA_VERSION}")

    def schema_version(self) -> int:
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute("PRAGMA user_version").fetchone()
            return int(row[0]) if row else 0

    def save_rows(self, rows: list[dict[str, Any]]) -> None:
        """Atomically replace persisted queue snapshot."""
        with self._lock, self._connect(write=True) as conn:
            conn.execute("DELETE FROM queue_items")
            conn.executemany(
                """
                INSERT INTO queue_items (
                    position, item_id, url, platform, title,
                    status, progress_percent, progress_message, request_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        idx,
                        r["item_id"],
                        r["url"],
                        r["platform"],
                        r.get("title") or "",
                        r.get("status") or "pending",
                        float(r.get("progress_percent") or 0.0),
                        r.get("progress_message") or "Queued",
                        r["request_json"],
                    )
                    for idx, r in enumerate(rows)
                ],
            )

    def load_rows(self) -> list[dict[str, Any]]:
        """Load persisted queue rows in FIFO order, recovering crashed 'running' items."""
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT item_id, url, platform, title, status,
                       progress_percent, progress_message, request_json
                FROM queue_items
                ORDER BY position ASC
                """
            )
            out: list[dict[str, Any]] = []
            for row in cursor.fetchall():
                status = str(row["status"])
                msg = str(row["progress_message"])
                pct = float(row["progress_percent"])
                req_json = str(row["request_json"])
                needs_auth_reattach = False
                with contextlib.suppress(Exception):
                    parsed_req = json.loads(req_json)
                    if isinstance(parsed_req, dict):
                        needs_auth_reattach = bool(
                            parsed_req.get("had_cookies_file") or parsed_req.get("had_auth_proxy")
                        )
                if status == "running":
                    status = "pending"
                    pct = 0.0
                    msg = "Queued (restored)"
                if status == "pending" and needs_auth_reattach:
                    msg = "Re-select cookies.txt / auth before starting (not saved for security)"
                out.append(
                    {
                        "item_id": str(row["item_id"]),
                        "url": str(row["url"]),
                        "platform": str(row["platform"]),
                        "title": str(row["title"]),
                        "status": status,
                        "progress_percent": pct,
                        "progress_message": msg,
                        "request_json": req_json,
                        "needs_auth_reattach": needs_auth_reattach,
                    }
                )
            return out

    def clear(self) -> None:
        with self._lock, self._connect(write=True) as conn:
            conn.execute("DELETE FROM queue_items")
