"""Persistent SQLite download history store for OmniDL."""

from __future__ import annotations

import contextlib
import csv
import json
import os
import sqlite3
import tempfile
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .logging_setup import redact_sensitive_text
from .models import DownloadMode, DownloadRequest, DownloadResult
from .updater import get_data_dir

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_cell(value: object) -> str:
    """Prevent spreadsheet formula injection (CSV injection) in Excel/LibreOffice."""
    text = "" if value is None else str(value)
    stripped = text.lstrip(" \t\r\n")
    if stripped and stripped[0] in _CSV_FORMULA_PREFIXES:
        return f"'{text}"
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return f"'{text}"
    return text


def get_history_db_path() -> Path:
    return get_data_dir() / "history.db"


@dataclass
class HistoryEntry:
    id: int
    created_at: str
    url: str
    title: str
    platform: str
    mode: str
    format_summary: str
    status: str  # completed | failed | skipped | cancelled
    file_paths: list[Path]
    total_size_bytes: int
    elapsed_seconds: float
    extractor_used: str
    error_message: str | None = None


def _summarize_format(request: DownloadRequest, result: DownloadResult) -> str:
    if result.mode == DownloadMode.IMAGE:
        count = len(result.output_files)
        return f"{count} photo{'s' if count != 1 else ''}"
    if result.mode == DownloadMode.AUDIO:
        br = "VBR" if request.audio_bitrate == "0" else f"{request.audio_bitrate}k"
        return f"{request.audio_format.value.upper()} ({br})"
    container = "MP4" if request.compat_mp4 else "Raw"
    return f"{request.quality.value} {container}"


def _calc_files_size(paths: list[Path]) -> int:
    total = 0
    for p in paths:
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total


class HistoryStore:
    """Thread-safe SQLite store (WAL mode + Lock) for completed and failed download records."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or get_history_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextlib.contextmanager
    def _connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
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

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
        with self._lock, self._connect(write=True) as conn:
            row = conn.execute("PRAGMA user_version").fetchone()
            cur_ver = int(row[0]) if row else 0
            if cur_ver < 1:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS downloads (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at TEXT NOT NULL,
                        url TEXT NOT NULL,
                        title TEXT NOT NULL,
                        platform TEXT NOT NULL,
                        mode TEXT NOT NULL,
                        format_summary TEXT NOT NULL,
                        status TEXT NOT NULL,
                        file_paths_json TEXT NOT NULL,
                        total_size_bytes INTEGER NOT NULL DEFAULT 0,
                        elapsed_seconds REAL NOT NULL DEFAULT 0.0,
                        extractor_used TEXT NOT NULL DEFAULT '',
                        error_message TEXT
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_downloads_created ON downloads(created_at DESC)"
                )
                conn.execute(f"PRAGMA user_version = {self.SCHEMA_VERSION}")

    def schema_version(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("PRAGMA user_version").fetchone()
            return int(row[0]) if row else 0

    def record(self, request: DownloadRequest, result: DownloadResult) -> int:
        if result.success:
            status = "skipped" if result.skipped else "completed"
        elif result.error_category == "cancelled":
            status = "cancelled"
        else:
            status = "failed"

        now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        paths_json = json.dumps([str(p) for p in result.output_files])
        size_bytes = _calc_files_size(result.output_files)
        fmt_summary = _summarize_format(request, result)
        safe_url = redact_sensitive_text(result.url)
        raw_err = result.error_message or result.warning_message
        safe_err = redact_sensitive_text(raw_err) if raw_err else None
        title = redact_sensitive_text(result.title or safe_url)

        with self._lock, self._connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO downloads (
                    created_at, url, title, platform, mode, format_summary,
                    status, file_paths_json, total_size_bytes, elapsed_seconds,
                    extractor_used, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now_iso,
                    safe_url,
                    title,
                    result.platform,
                    result.mode.value,
                    fmt_summary,
                    status,
                    paths_json,
                    size_bytes,
                    round(result.elapsed_seconds, 2),
                    result.extractor_used,
                    safe_err,
                ),
            )
            return int(cur.lastrowid or 0)

    def list_entries(
        self,
        *,
        limit: int | None = 100,
        search: str | None = None,
        status: str | None = None,
    ) -> list[HistoryEntry]:
        clauses: list[str] = []
        params: list[object] = []
        if search and search.strip():
            escaped = (
                search.strip()
                .replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            like = f"%{escaped}%"
            clauses.append(
                "(title LIKE ? ESCAPE '\\' OR url LIKE ? ESCAPE '\\' OR platform LIKE ? ESCAPE '\\')"
            )
            params.extend([like, like, like])
        if status and status.strip():
            clauses.append("status = ?")
            params.append(status.strip())

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        if limit is None:
            sql = f"SELECT * FROM downloads {where} ORDER BY id DESC"
        else:
            sql = f"SELECT * FROM downloads {where} ORDER BY id DESC LIMIT ?"
            params.append(max(1, limit))

        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        entries: list[HistoryEntry] = []
        for row in rows:
            try:
                raw_paths = json.loads(row["file_paths_json"] or "[]")
            except (json.JSONDecodeError, TypeError):
                raw_paths = []
            if not isinstance(raw_paths, list):
                raw_paths = []
            entries.append(
                HistoryEntry(
                    id=int(row["id"]),
                    created_at=str(row["created_at"]),
                    url=str(row["url"]),
                    title=str(row["title"]),
                    platform=str(row["platform"]),
                    mode=str(row["mode"]),
                    format_summary=str(row["format_summary"]),
                    status=str(row["status"]),
                    file_paths=[Path(p) for p in raw_paths if isinstance(p, str)],
                    total_size_bytes=int(row["total_size_bytes"] or 0),
                    elapsed_seconds=float(row["elapsed_seconds"] or 0.0),
                    extractor_used=str(row["extractor_used"] or ""),
                    error_message=row["error_message"],
                )
            )
        return entries

    def delete_entry(self, entry_id: int) -> bool:
        with self._lock, self._connect(write=True) as conn:
            cur = conn.execute("DELETE FROM downloads WHERE id = ?", (entry_id,))
            return bool(cur.rowcount and cur.rowcount > 0)

    def clear(self) -> int:
        with self._lock, self._connect(write=True) as conn:
            cur = conn.execute("DELETE FROM downloads")
            return int(cur.rowcount or 0)

    def count(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM downloads").fetchone()
            return int(row[0]) if row else 0

    def export_entries(self, dest_path: Path, *, fmt: str = "json", limit: int | None = None) -> int:
        """Atomically export recorded history entries to a JSON or CSV file."""
        normalized_fmt = fmt.strip().lower()
        if normalized_fmt not in ("json", "csv"):
            raise ValueError(f"Unsupported export format '{fmt}'. Choose 'json' or 'csv'.")

        entries = self.list_entries(limit=limit)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".history_export_", suffix=f".{normalized_fmt}.tmp", dir=str(dest_path.parent)
        )
        tmp_path = Path(tmp_name)
        fd_closed = False

        try:
            if normalized_fmt == "json":
                payload = [
                    {
                        "id": e.id,
                        "created_at": e.created_at,
                        "url": e.url,
                        "title": e.title,
                        "platform": e.platform,
                        "mode": e.mode,
                        "format_summary": e.format_summary,
                        "status": e.status,
                        "file_paths": [str(p) for p in e.file_paths],
                        "total_size_bytes": e.total_size_bytes,
                        "elapsed_seconds": e.elapsed_seconds,
                        "extractor_used": e.extractor_used,
                        "error_message": e.error_message,
                    }
                    for e in entries
                ]
                fd_closed = True
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps(payload, indent=2, ensure_ascii=False))
            else:
                fieldnames = [
                    "id",
                    "created_at",
                    "status",
                    "platform",
                    "mode",
                    "format_summary",
                    "title",
                    "url",
                    "total_size_bytes",
                    "elapsed_seconds",
                    "extractor_used",
                    "file_paths",
                    "error_message",
                ]
                fd_closed = True
                with os.fdopen(fd, "w", newline="", encoding="utf-8-sig") as fh:
                    writer = csv.DictWriter(fh, fieldnames=fieldnames)
                    writer.writeheader()
                    for e in entries:
                        writer.writerow(
                            {
                                "id": e.id,
                                "created_at": e.created_at,
                                "status": _sanitize_csv_cell(e.status),
                                "platform": _sanitize_csv_cell(e.platform),
                                "mode": _sanitize_csv_cell(e.mode),
                                "format_summary": _sanitize_csv_cell(e.format_summary),
                                "title": _sanitize_csv_cell(e.title),
                                "url": _sanitize_csv_cell(e.url),
                                "total_size_bytes": e.total_size_bytes,
                                "elapsed_seconds": e.elapsed_seconds,
                                "extractor_used": _sanitize_csv_cell(e.extractor_used),
                                "file_paths": _sanitize_csv_cell("; ".join(str(p) for p in e.file_paths)),
                                "error_message": _sanitize_csv_cell(e.error_message or ""),
                            }
                        )
            tmp_path.replace(dest_path)
            return len(entries)
        except Exception:
            if not fd_closed:
                with contextlib.suppress(OSError):
                    os.close(fd)
            tmp_path.unlink(missing_ok=True)
            raise
