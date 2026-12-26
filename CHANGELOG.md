# Changelog

All notable changes to **OmniDL** are documented in this file.

## [3.1.0] — 2026-12-26 (Security Hardening, Deno JS Runtime, Short-Video Auto-Best & Spotify Pagination)
### Added
- **Bundled Deno JavaScript Runtime (`js_runtime.py`, `doctor.py`, `build_desktop.py`, `release.yml`)**: Detects and exposes bundled `deno.exe` (or system `deno`/`node`/`bun`/`qjs`) on `PATH` for full YouTube EJS format extraction on clean Windows PCs, with a dedicated `omnidl doctor` health check.
- **Auto-Best Quality for Short Videos & Reels (`< 5 min`)**: Added `UserConfig.short_video_best_quality` (enabled by default, configurable in Settings) to automatically select **Best** quality for short social videos/Reels and restore your default quality for longer videos.
- **Spotify Playlist Pagination (>100 Tracks)**: Automatically attempts public Spotify Web API pagination beyond the 100-track embed page cap and surfaces a transparent notice if Spotify restricts anonymous pagination.
- **Auto Re-Inspect on Cookie Change + Netscape Format Validation**: Selecting or changing cookies automatically re-inspects the current URL, validates Netscape `cookies.txt` format upfront, and gracefully falls back to public inspection when browser cookies are locked or invalid.
- **Queue Restart Auth Warning**: Safely flags restored queue items that originally used `cookies.txt` or an authenticated proxy (without persisting paths or credentials) so the user knows to re-select cookies if needed.

### Security & Fixed
- **Cookie Auto-Delete Data-Loss Fix (`engine.py`, `queue_manager.py`)**: Permanently deletes `cookies.txt` **only after genuinely successful downloads** (never on failure or cancellation); in Queue mode, defers deletion until every queue item sharing that file finishes successfully.
- **CSV Formula Injection Protection (`history.py`)**: Prefixes exported CSV cells beginning with `=`, `+`, `-`, `@`, `\t`, or `\r` with `'` to prevent spreadsheet formula execution.
- **Zero Plaintext Proxy Credentials in `queue.db` (`queue_store.py`)**: Strips proxy URLs containing `username:password@` before writing to SQLite.
- **Privacy-First Opt-In Engine Auto-Updates (`config.py`, `bridge.py`)**: Changed `auto_update_engine` default to `False` (weekly checks notify without downloading/executing code unless the user opts in), and blocked `install_engine` while any download or queue is active.
- **Exact `yt-dlp-ejs` Version Pinning (`updater.py`)**: Parses `yt-dlp`'s `requires_dist` metadata from PyPI to download the exact required `yt-dlp-ejs` release instead of blindly pulling an incompatible latest version.
- **`QueueManager.start()` Worker-Exit Race Fix (`queue_manager.py`)**: Atomically clears `_worker` under `_lock` after checking for pending items so newly queued links can never be stranded in `pending`.
- **Instagram Stories Error Clarity & Platform Pill**: Shows detected platform badge (`Instagram`) on inspection failures and displays clear GUI guidance for login-gated Instagram Stories.

### Refactored
- Extracted smart subtitle verification into `src/omnidl/subtitle_service.py` and pure UI helpers into `src/omnidl/webui/static/utils.js`.

---

## [3.0.1] — 2026-12-26 (Smart Subtitles & Playlist UX Polish)
### Added
- **Smart Pre-Download Subtitles Engine (`format_selector.py`, `probe_service.py`, `engine.py`)**:
  - Automatically inspects available manual and native auto-caption (`-orig`) tracks before downloading, skips unavailable languages cleanly, and sets `subtitlesformat = "vtt/srt/best"` for clean MP4 embedding.
  - Crash-proof 2-stage subtitle recovery: if YouTube returns `HTTP 429` on auto-translated captions (such as Arabic `tlang=ar`), OmniDL automatically drops the rate-limited translation and embeds native/manual tracks (or downloads the video cleanly) instead of aborting the video download.
  - Multi-item playlists automatically prefer manual subtitles only to prevent YouTube HTTP 429 rate-limit storms.
- **Visual Subtitle Language Picker & Per-Video Subtitle Chips (`webui/`)**:
  - Replaced raw comma-separated language text in Settings with an interactive removable chip tray, quick-add language selector, and validated custom ISO code input.
  - Added **`Embed Subtitles by Default`** setting (`UserConfig.default_subtitles = False`, off by default).
  - Download screen now displays clickable subtitle tracks actually available on the inspected video (`Manual` / `Auto` / `Auto-Trans`), pre-selected from your Settings preferences.
- **Playlist UX Upgrades**:
  - Prominent **`All` mode summary banner** showing live video count, total duration badge, and 1-click `Choose Range` / `Pick Videos` shortcuts.
  - 1-click **`Load Full Playlist`** button on Preview when pasting a single video inside a playlist.
  - Live selection counter (`X / Y`) and clear empty-search feedback (`No videos match "..."` + `Clear search`) inside `Pick Videos`.

### Fixed
- **Playlist Auto-Detect & Panel Reset**: Pasting a pure playlist/album URL now activates Playlist mode automatically on first inspect; pasting any new single-video link automatically resets and closes Clip & Playlist panels.
- **Temporary Playlist Search**: Filter queries in `Pick Videos` now clear automatically on mode switch, panel close, new link paste, `Load Videos`, download start, or `Esc` (plus an inline `×` clear button).
- **Range Bounds Auto-Sync**: Increasing `From` above `To` automatically raises `To`, decreasing `To` below `From` syncs `From`, both clamp to the playlist item count, and `0 selected` in `Pick Videos` warns instead of downloading the entire playlist.
- **Clip Guard on Playlists & Live Streams**: Automatically disables the `Clip` toggle button whenever Playlist mode or a live stream is active, and prevents accidentally closing Playlist mode on pure playlist URLs.

---

## [3.0.0] — 2026-12-26 (The Modern Desktop UI & Native Windows App Era)
### Added
- **Modern Edge WebView2 Desktop UI (`src/omnidl/webui/`)**: Complete redesign powered by `pywebview` (Windows 11 Edge WebView2) over `OmniDLService` with zero Electron bloat:
  - **5 Dedicated Screens**: **Download**, **Queue**, **History**, **Settings**, and **System & Updates**.
  - **4 Calm Color Palettes** selectable live in Settings (**Graphite Indigo**, **Carbon Nordic**, **Obsidian Sage**, and **Classic Dark**) across Dark & Light modes, synced seamlessly with the native Windows 11 titlebar (`DWMWA_USE_IMMERSIVE_DARK_MODE` + `DWMWA_CAPTION_COLOR`).
  - **Razor-Sharp Windows 11 Typography**: Enabled Per-Monitor DPI Awareness v2 (`SetProcessDpiAwarenessContext(-4)`) and native Windows ClearType rendering (`Segoe UI Variable Text`).
  - **Smart Empty State & Rich Thumbnail Preview Card** with live estimated file size badge and 1-click Quality / Audio Format / Bitrate chips.
  - **Global `Ctrl+V` Auto-Inspect** (native Arabic & English keyboard support), instant `Open File` / `Open Folder` quick buttons on completion, and collapsible Activity Log drawer with Copy.
  - **Precision Clip Panel** (`-5s` / editable `MM:SS` / `+5s` + sliders + presets) & **Searchable Playlist Panel** (`All` / `Range` / `Pick Videos`).
  - **Queue Reordering (`↑` / `↓`)** with bulk-add rejected-URL reporting, **History Status Filters + JSON/CSV Export + 1-Click Single Delete**, **Full Validated Graphical Settings**, and **Live `omnidl doctor` Diagnostics + Log Viewer**.
  - Custom in-app Confirm Modals (`Esc` & backdrop dismissible) and Toast notifications.
- **Native Per-User Windows App Installation (`windows_installer.py` & `build_desktop.py --install`)**:
  - Installs into `%LOCALAPPDATA%\Programs\OmniDL\` (no admin rights required) with pre-delete file-lock detection, PowerShell single-quote escaping, and registration in **Windows Search**, **Start Menu**, **Desktop**, **`Win+R` App Paths**, and **Windows Settings → Installed Apps** with clean uninstall.
- **Automated Windows Setup Installer (`installer/omnidl.iss`)**: GitHub Releases now enforce coverage & bundle integrity verification and publish **`OmniDL-vX.Y.Z-Setup.exe`** (Inno Setup 6 with `AppMutex` + `CloseApplications=yes` + legacy Uninstall key cleanup) alongside portable `OmniDL-vX.Y.Z-Windows.zip` and `SHA256SUMS.txt`.

### Fixed
- **Packaging (`pyproject.toml`)**: Added `[tool.setuptools.package-data]` for `omnidl.webui/static/*` so non-editable wheel installations (`pip install .`) always include all WebUI assets.
- **WebUI & Service Reliability**: Fixed sticky `cookies_from_browser` persistence when resetting back to `None`, added monotonic `inspectSeq` race-condition protection, prevented duplicate `init()` listener registration, fixed Clip End slider clamping on videos longer than 10 minutes, added auth-aware bounded (64-entry) probe caching with `force_refresh`, added 80ms IPC progress throttling, and added strict input validation in `OmniDLService.update_settings()`.

### Removed
- Removed legacy `CustomTkinter` / `Tkinter` GUI (`src/omnidl/gui/`) and excluded `tkinter` from PyInstaller bundles (reducing bundle size by ~15–20 MB; preserved in Git tag `v2.9.9`).

---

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
