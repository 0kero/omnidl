# Changelog

All notable changes to **OmniDL** are documented in this file.

## [2.9.9] — 2026-12-26 (The Golden Core Release)
### Added
- **UI-Agnostic Application Facade (`src/omnidl/service.py`)**: `OmniDLService` provides a clean JSON-ready controller wrapping probing, downloading, queue, history, config, diagnostics, and updates — ready for the v3.0.0 modern UI era.
- **Privacy-Safe Rotating File Logger (`src/omnidl/logging_setup.py`)**: Logs diagnostics to `%LOCALAPPDATA%\omnidl\logs\omnidl.log` (2 MB × 3 files) with automatic redaction of cookies, tokens, and cookie paths.
- **Pre-Flight Storage Safety (`preflight_storage_check`)**: Verifies folder writability and minimum free disk space before starting downloads, plus dedicated `StorageError` (`disk_full` / `permission_denied`) classification.
- **History Export (`HistoryStore.export_entries`)**: Export recorded download history to JSON or UTF-8 CSV.
- **Queue Reordering & Controls**: Added `move_item`, `clear_all`, `has_pending_url`, and exception-isolated UI callbacks in `QueueManager`.
- **Opus Cover Art Support**: Embedded `metadata_block_picture` cover art for `.opus` Spotify downloads via Mutagen.
- **Open-Source Governance & Automated Releases**: Added `CHANGELOG.md`, `SECURITY.md`, `CONTRIBUTING.md`, GitHub Issue Templates, CI coverage enforcement, and automated `.github/workflows/release.yml` with `SHA256SUMS.txt`.

### Fixed
- **SQLite Concurrency**: Added `threading.Lock`, `PRAGMA journal_mode=WAL`, and `busy_timeout=10000` to `HistoryStore` and `QueueStore`.
- **Atomic Config Persistence**: `save_config()` now writes atomically via temp file + `os.replace()` under a lock to prevent corruption on concurrent writes.
- **Error Classification Precision**: Eliminated false positives on generic words (`region`, `deleted`, `does not exist`) and added dedicated `cookie_file_missing`, `disk_full`, and `permission_denied` categories.
- **Impersonation Probe Parity**: Fixed `probe_service.py` TLS impersonation retries to preserve canonical playlist URLs and first-item format sampling.
- **Fallback & Instagram Reliability**: Added non-clobbering unique filenames (`overwrite=False`), live speed/ETA tracking in `download_direct_stream`, atomic `.part` writes, transient CDN retries, and mid-album cancel cleanup in `instagram_media.py`.
- **Rate Limit Parsing**: Replaced `rstrip` character-set trimming with strict suffix regex in `parse_rate_limit`.

---

## [2.9.0] — 2026-12-26
### Added
- **SQLite Queue Persistence (`queue_store.py`)**: Persists download queue across restarts with automatic crash recovery (`running` → `pending`), while strictly excluding `cookies_file` paths.
- **GitHub Releases App Update Checker**: Checks `0kero/omnidl` releases alongside PyPI `yt-dlp` updates in both GUI and CLI.
- **Platform Subfolder Organization (`--by-platform` / `By Platform`)**: Automatically routes downloads into `YouTube/`, `Spotify/`, `Instagram/`, etc.
- **Auto-Delete `cookies.txt` Security Option (`--delete-cookies`)**: Automatically removes exported cookie files after download completes (or after the final item in batch mode).
- **Single History Record Deletion**: 1-click `✕` button in GUI History tab and `omnidl history --delete <ID>` in CLI.
- **Modular Core Refactor**: Extracted `probe_service.py` and `spotify_pipeline.py` from `engine.py`.

---

## [2.4.1] — 2026-12-26
### Fixed
- Completed runtime dependencies (`mutagen`, `pillow`, `certifi`, `packaging`) and project metadata in `pyproject.toml`.
- Added Clear History confirmation dialog, 180ms debounced history search, and safe window close guard (`WM_DELETE_WINDOW`).
- Added cross-platform GitHub Actions CI (`windows-latest` & `ubuntu-latest`, Python 3.11 & 3.12) and `.gitattributes`.

---

## [2.4.0] — 2026-12-26
### Added
- Modular Desktop GUI (`src/omnidl/gui/`) with Auto-Inspect on paste, Visual Clip Panel, Visual Playlist Panel, Live Size Estimator, Queue, History, and Weekly/Manual PyPI `yt-dlp` Overlay Updater.
- WhatsApp-compatible MP4 verification (`H.264 yuv420p + AAC + faststart`, preserving 9:16 Reels aspect ratio) and soft subtitle embedding (`en`, `ar`).
- Spotify Track/Album/Public Playlist metadata matching + Mutagen tagging, and Instagram photo/carousel fallback via `curl-cffi`.
- Standalone Windows Desktop executable (`OmniDL.exe`) with bundled FFmpeg/FFprobe and Arabic keyboard `Ctrl+A/C/V/X/Z` shortcut fix.
