# Changelog

All notable changes to **OmniDL** are documented in this file.

## [3.6.3] — 2026-12-29 (Windows Spotify Cover Art Fix, DASH/AV1 Size Accuracy, 4K WhatsApp MP4 Notice & Stopword Matching Gate)
### Fixed
- **Spotify MP3 Cover Art on Windows 11 (`spotify_resolver.py`, `build_desktop.py`)**:
  - Switched MP3 tag persistence to **ID3v2.3** (`v2_version=3`) with UTF-16 (`encoding=1`) text frames and standard `APIC(encoding=0, type=3, desc="")` so album art renders natively in Windows 11 File Explorer and Media Player.
  - Added `_normalize_cover_image()` to reject invalid/HTML bytes and automatically transcode WebP covers to JPEG via Pillow, added Spotify `oEmbed` `thumbnail_url` fallback when Embed JSON omits `cover_url`, logged cover/tag failures instead of swallowing them silently, and switched PyInstaller packaging from `--hidden-import mutagen` to `--collect-submodules mutagen`.
- **File-Size Estimator Accuracy Across All Resolutions (`models.py`, `probe_service.py`, `size_estimator.py`)**:
  - Recorded `protocol` and `is_video_only` on `FormatOption` and aligned `_pick_best_video()` / `_pick_best_audio()` with `yt-dlp`'s `FormatSorter` priority: direct HTTP/DASH and exact `filesize_bytes` outrank HLS `m3u8` manifests regardless of `60.0` vs `59.94` FPS rounding, and codec preference (`av01 > vp9 > avc1`) matches `yt-dlp` when `compat_mp4=False` or `>1080p`.
  - Aligned `compat_mp4=True` filtering with `format_selector.py` so `1440p`/`4K`/`Best` streams on high-res videos are no longer falsely capped to `1080p` in the estimator and are labeled `MP4 (re-encode)` when re-encoding applies.
- **Spotify Title Matching Stopword & Whole-Word Gate (`spotify_resolver.py`)**:
  - Replaced substring title matching with whole-word token matching and boundary-checked phrases, filtered common English/Arabic stopwords (`the`, `you`, `and`, `for`, `في`, `من`, etc.), and required meaningful-word overlap (`>= 50%`, or `>= 60%` for all-stopword titles) so alternate songs by the same artist cannot pass on shared connector words.
- **Security, Memory & Carousel Consistency (`webui/bridge.py`, `gallery_engine.py`, `validation.py`)**:
  - Applied `validate_output_dir(..., block_system_roots=True)` inside `_sanitize_bridge_payload()` covering `start_download()`, `queue_add()`, and `queue_add_bulk()`.
  - Bounded `active_responses` inside `gallery_engine.py` with `deque(maxlen=4)` to prevent memory growth on large galleries, added per-item commits for public Instagram video carousels, and required `text.isascii()` before `isdigit()` in audio bitrate validation.

### Improved
- **Session-Isolated Download Controls & Instant Auto-Save Settings (`webui/bridge.py`, `index.html`, `tabs_ui.js`, `app.js`)**:
  - Decoupled one-off Download tab tweaks (quality, `WhatsApp MP4`, mode, audio/image format, `By Platform`, cookies, and `Browse` folder) from `config.json` so single downloads never overwrite your saved defaults.
  - Replaced the manual **Save Settings** button with instant auto-save across every Settings control (dropdowns, toggles, subtitle language chips, folder picker, and debounced text inputs) with a live `Auto-Saved` / `Saved` status indicator, and added a **Default Browser Cookies** selector in Settings.
- **Inline `4K / 1440p` + `WhatsApp MP4` Notice Banner (`index.html`, `app.js`)**: Added a contextual notice banner whenever `WhatsApp MP4` is enabled alongside `1440p`, `4K`, or `Best` on `>1080p` videos, with a one-click **Turn Off for Native 4K** toggle.
- **Real Mutagen MP3 Verification (`tests/test_spotify.py`, `tests/test_size_estimator.py`, `tests/test_validation.py`)**: Added real Mutagen ID3v2.3 WebP→JPEG round-trip tests, 1080p60/4K DASH vs HLS accuracy tests, stopword/substring gate tests, and bridge payload guard tests (`287 passed`).

---

## [3.6.2] — 2026-12-29 (Gallery Instant Cancel & Per-Item Commit, Spotify Title Gate, DASH Size Accuracy, Smart Installer & Structural Hardening)
### Fixed (Reliability & Correctness)
- **Instant Cancellation, Wikimedia Policy & Per-Item Image Commits (`gallery_engine.py`, `staging.py`, `app.js`)**:
  - Hooked `gallery-dl`'s HTTP downloader, retry/429 waits, and extractor sleeps for instant `< 0.5s` cancellation mid-sleep or mid-stream, live byte-level progress (`%`, speed, ETA), and visible rate-limit countdowns.
  - Added policy-compliant Wikimedia/Wikipedia `User-Agent` and polite `0.45s` download spacing, reduced default `sleep-429` from `60s` to `4s`, and committed completed images per-item so cancelling mid-gallery preserves every finished photo while discarding only partial files.
  - Prevented mid-carousel unexpected exceptions from duplicating already-committed photos via fallback tiers, and returned partial-success warnings with saved paths.
  - Accelerated dead-PID `.omnidl_tmp_<pid>_*` orphan cleanup on next startup to `5s` (instead of waiting 1 hour) while never touching active processes, with explicit 64-bit `ctypes.WinDLL("kernel32")` HANDLE signatures.
- **Spotify Matching Title Gate, Truncation Warnings & Cover-Only Tagging (`spotify_resolver.py`, `spotify_pipeline.py`)**:
  - Enforced a title-overlap gate in `score_youtube_candidate()` so unrelated videos with similar duration or different tracks by the same artist can no longer pass acceptance, while keeping exact full-title matches (`Radio Edit`, `Remix`, etc.) top-ranked, cleaning common parenthetical suffixes (`(Remastered)`, `(feat. ...)`) for fallback matching, and supporting cross-script non-Latin→Latin transliterations when artist and duration (`<= 10s`) match.
  - Propagated `truncated_limit_note` (100-track embed cap) into `DownloadResult.warning_message` for CLI/Queue/GUI visibility, and respected `embed_metadata=False` when `embed_thumbnail=True` in `apply_spotify_tags()`.
- **Video Fallback Guard & Public Instagram Video Validation (`engine.py`, `gallery_engine.py`)**:
  - Added `allow_web_image_fallback=False` when calling `download_gallery()` as a Video fallback so failed video downloads can never silently succeed by saving a webpage's `og:image` cover.
  - Validated `Content-Type`, non-zero size, `Content-Length` completeness, and a 500 MiB cap on anonymous public Instagram video downloads so expired HTML error pages are never saved as corrupt `.mp4` files.
- **Per-Engine Overlay Pruning, Queue Cookie Cleanup & Security Hardening (`updater.py`, `queue_manager.py`, `http_client.py`, `webui/helpers.py`, `webui/bridge.py`, `errors.py`, `cli.py`)**:
  - Pruned stale overlay engines independently (`yt_dlp` vs `gallery_dl`) so a newer bundled `yt-dlp` never downgrades a newer `gallery-dl` overlay (and bundled `.dist-info` metadata via `--copy-metadata` in `build_desktop.py`).
  - Fixed `QueueManager.clear_finished()` to evaluate deferred `cookies.txt` cleanup before removing completed items, blocked multicast IPs in `http_client.py`, restricted `focus_existing_window()` prefix to `"OmniDL v"`, blocked OS drive-root/system directories in WebUI `update_settings(output_dir)`, broadened HTTP `403` remediation hints, and honored `cfg.default_mode` in CLI when no mode flag is passed.

### Improved & Refactored
- **Exact DASH File Size Estimation (`size_estimator.py`)**: Preferred DASH formats with exact `filesize_bytes` over inflated HLS peak-bitrate estimates at the same resolution/FPS.
- **Version-Aware Windows Installer (`installer/omnidl.iss`)**: Added `InitializeSetup()` Registry version comparison — silently upgrades newer releases, prompts *Reinstall / Repair* when the same version is already installed, and warns before downgrading.
- **Shared Validation, SQLite Schema Versioning & Static Type Checking (`validation.py`, `history.py`, `queue_store.py`, `pyproject.toml`, `.github/workflows/ci.yml`, `.github/workflows/release.yml`)**:
  - Extracted unified `validation.py` shared across `config.py`, `service.py`, `cli.py`, and `webui/bridge.py`.
  - Added `PRAGMA user_version` (`SCHEMA_VERSION = 1`) migration scaffolding to `HistoryStore` and `QueueStore`.
  - Added `mypy` static type checking (`0` errors across all 39 source files) to `pyproject.toml`, `ci.yml`, `release.yml`, and PR/contributing docs, aligned `download-artifact@v7`, and added automatic prerelease detection in `release.yml`.

---

## [3.6.1] — 2026-12-29 (Critical WebView2 CSP & Single-Instance Repaint Fix, Staging/GIF/Proxy Hardening)
### Fixed (Critical & High)
- **Edge WebView2 CSP Compatibility (`index.html`, `webui/bridge.py`)**: Added `'unsafe-eval'` to `script-src` so `pywebview 6.2.1` (`new Function` API binding and `evaluate_js`) operates cleanly on all Edge WebView2 builds, and logged `_emit()` failures at debug level.
- **Single-Instance Blank Window Fix (`webui/helpers.py`, `webui/app.py`)**: Updated `focus_existing_window()` to check `IsIconic` before calling `SW_RESTORE` (preventing maximized Edge WebView2 windows from going blank until manually resized), match by `"OmniDL"` title prefix, force `RedrawWindow`, clean orphaned staging directories on `omnidl gui` startup, and catch Edge WebView2 Runtime errors in the fallback branch.
- **Staging & Playlist Hardening (`staging.py`, `ytdlp_runner.py`, `probe_service.py`, `format_selector.py`)**:
  - Fixed `_STAGING_ID_RE` to strip YouTube IDs starting with `_` or containing `__`, and stripped `__oid_...__` from live progress filenames.
  - Moved per-playlist-item commit from `_progress_hook` into yt-dlp `post_hooks` so MP4 transcoding never blocks open HTTP sockets for the next playlist item.
  - Collected `requested_subtitles` sidecar `.vtt`/`.srt` files in `extract_output_paths`, avoided misclassifying `--archive`-skipped playlist entries as failures, shortened staging template byte caps for `MAX_PATH` safety, and checked live PIDs before cleaning orphaned staging dirs (including platform subfolders).
- **Animated GIF→WebP, HDR, SponsorBlock & Auto-Translate UX (`web_image_fallback.py`, `media_processor.py`, `format_selector.py`, `subtitle_service.py`, `app.js`, `tabs_ui.js`)**:
  - Skipped `ImageOps.exif_transpose()` for multi-frame animations so GIF→WebP preserves all animation frames.
  - Added `bt709` color metadata on HDR→SDR transcodes, aligned `SponsorBlock="remove"` subtitle embedding before cutting segments, relaxed `compat_mp4` >1080p format selector for VP9/AV1 4K, and tightened `is_subtitle_error` (`\bsubtitles?\b`).
  - Preserved user-picked Auto-Translate subtitles across same-URL cookie re-inspects, stopped slicing off selected subtitle chips at 18, added amber `Cookies Tip` banner for anonymous Auto-Translate subtitles, and fixed `gallery-dl` update labels & install toasts.
- **Security, Privacy, HTTP Proxy & Packaging (`http_client.py`, `windows_installer.py`, `webui/bridge.py`, `engine.py`, `instagram_public.py`, `errors.py`, `history.py`, `logging_setup.py`, `desktop_entry.py`, `config.py`, `service.py`, `queue_manager.py`, `updater.py`, `build_desktop.py`, `installer/omnidl.iss`, `THIRD_PARTY_LICENSES.txt`)**:
  - Restored default OS/environment proxy support (`ProxyHandler()`) when `proxy=None` and blocked CGNAT/non-global IPs (`not ip.is_global`) in `http_client.py`.
  - Hardened `uninstall_omnidl.cmd` delayed expansion (`cmd /v:on` + `!OMNIDL_DIR!`) for paths with `&`/`|`/`^`/spaces.
  - Stripped `ffmpeg_location` from `start_download`/`queue_add`/`queue_add_bulk`, validated fallback URLs before `yt-dlp`, added `allow_redirects=False` + 4 MiB cap on `curl_cffi` Instagram calls, redacted secrets in `errors.py`/`history.py`/`desktop_entry.py`/single-quoted logs, locked `service.update_settings()` Read-Modify-Write + `_coerce_bool`, prevented `QueueManager` from deleting `cookies.txt` on partial failures, added `_UPDATE_LOCK` + file-count cap + `gallery-dl` staleness check + `default_proxy` in `updater.py`, enforced pinned SHA-256 `deno.exe` + `ffprobe.exe` shim checks and UTF-8 shortcut resolution in `build_desktop.py`, and added `[InstallDelete]` for `{app}\_internal` in `omnidl.iss`.

---

## [3.6.0] — 2026-12-29 (Staging Workdir Architecture, Deep Security & Concurrency Hardening, GPL-2.0-only)
### Architecture & Data-Safety
- **Per-Download Isolated Staging Workdir (`staging.py`, `ytdlp_runner.py`, `gallery_engine.py`, `engine.py`)**: Every download executes inside `<output_dir>/.omnidl_tmp_<pid>_<nonce>/` with unique internal ID tags and atomically commits completed files to `output_dir` with clean, non-clobbering filenames (`Title.ext`, `Title (02).ext`) and Windows `MAX_PATH` length clamping. Cancelling mid-download or mid-playlist discards only uncommitted partial files while preserving all pre-existing user files and already-completed playlist items; stale staging folders are automatically cleaned up on startup.
- **Fixed SponsorBlock `Mark as Chapters` Ordering & Audio-Cover MP4 Mapping (`format_selector.py`, `media_processor.py`)**: Reordered `SponsorBlock` + `ModifyChapters` ahead of `FFmpegMetadata` so SponsorBlock chapters are actually written into MP4/MKV files; fixed `-map 0:v:0` in `ensure_whatsapp_compatible_mp4` so MP4 files with embedded `attached_pic` cover streams never fail transcoding.
- **YouTube Auto-Translate Subtitle Dropdown (`webui/static/index.html`, `app.js`, `subtitle_service.py`)**: Added an on-demand `+ Auto-Translate...` selector in the per-video subtitles bar so users can pick any YouTube auto-translated caption track (e.g., Arabic) explicitly, while keeping 2-stage HTTP 429 recovery intact and narrowing `is_subtitle_error` so generic video 429s aren't misclassified as subtitle failures.

### Security, Privacy & Licensing
- **SSRF-Safe HTTP Client (`http_client.py`, `fallback_extractor.py`, `web_image_fallback.py`, `updater.py`, `js_runtime.py`)**: Replaced default `urllib` openers with a hardened `OpenerDirector` removing `FileHandler`/`FTPHandler`/`DataHandler`, blocking private/loopback/link-local/IPv6 SSRF targets across initial requests and redirects, stripping `Cookie`/`Authorization` on cross-origin redirects, validating direct-stream `Content-Type`/non-zero size/extension allowlists, and rejecting `.m3u8`/`.mpd` raw-text saves.
- **Hardened Updater, Deno Pinning & WebUI Guards (`updater.py`, `js_runtime.py`, `webui/bridge.py`, `webui/helpers.py`, `index.html`)**: Added host allowlists, wheel top-level allowlists, 250 MiB zip-bomb cap, and overlay downgrade protection in `updater.py`; pinned `Deno v2.9.10` with SHA-256 verification; added strict WebUI CSP + `referrerpolicy="no-referrer"`, blocked `ffmpeg_location` edits from JS, restricted `auto_delete_cookies_file` to dialog-approved files, capped cookie validation reads at 64 KiB, and rejected plaintext proxy credentials in `config.json` and `cli config`.
- **License & Compliance (`LICENSE`, `THIRD_PARTY_LICENSES.txt`, `licenses/`, `installer/omnidl.iss`, `build_desktop.py`)**: Switched OmniDL's main license to **`GPL-2.0-only`** for strong copyleft protection and full legal alignment with bundled `gallery-dl` (GPL-2.0-only) and `mutagen` (GPL-2.0-or-later); bundled verbatim `licenses/GPL-2.0.txt` and `licenses/GPL-3.0.txt` alongside `THIRD_PARTY_LICENSES.txt` in portable ZIP and Inno Setup releases; fixed Inno Setup `"Folder Exists"` upgrade prompt (`DirExistsWarning=no`, `UsePreviousAppDir=yes`, `DisableDirPage=auto`) and Windows installer `uninstall_omnidl.cmd` / `-EncodedCommand` quoting.

### Concurrency, Engine, WebUI UX, CLI & CI/CD
- **Single-Instance Desktop Focus & Unified Queue (`webui/app.py`, `webui/bridge.py`, `queue_manager.py`, `queue_store.py`, `history.py`)**: Enforced Win32 single-instance Mutex (`ERROR_ALREADY_EXISTS == 183`) bringing the existing OmniDL window to front with explicit 64-bit `ctypes` signatures; unified on a single `QueueManager` owned by `OmniDLService`; enforced `BEGIN IMMEDIATE` write transactions in SQLite; refused to silently run restored `needs_auth_reattach` queue items unauthenticated; and sanitized leading whitespace in CSV formula defense.
- **Spotify, Instagram, URLs, Errors & CLI (`spotify_resolver.py`, `spotify_pipeline.py`, `instagram_public.py`, `url_utils.py`, `errors.py`, `cli.py`, `doctor.py`)**: Added minimum match score (`>= 15`) and whole-word `\b` penalties in Spotify matching plus album >100 pagination & deduplication; replaced ReDoS embed regex in `instagram_public.py` with linear scanning; added unified `browser:Profile Name` cookie specs; fixed `404` vs `drm` and `\blog\s+in\b` error classification; added `omnidl -a <URL>` shorthand, Rich markup escaping, signal-safe `SIGINT` handling in `batch`, and `ffmpeg_location` / `rich` checks in `doctor.py`.
- **WebUI Polish & Hardened CI/Release (`app.js`, `tabs_ui.js`, `state.js`, `utils.js`, `ci.yml`, `release.yml`, `build_desktop.py`)**: Separated `Check Updates` from `Install Engine Update`, decoupled Bulk Queue template from single-video clip/playlist state, added modal Focus Trap, `<bdi>` RTL title isolation, `Opera`/`Vivaldi`/`Chromium` cookie options, and `embed_thumbnail` sync; split `release.yml` into least-privilege `build-windows` (`contents: read`) + `publish-release` (`contents: write`) with real bundled `ffmpeg`/`ffprobe`/`deno` smoke tests, hard-fail on missing `ISCC.exe`, FFmpeg shim detection in `build_desktop.py`, and `tests/conftest.py` full test isolation + real `yt_dlp.YoutubeDL(opts)` integration tests (260+ tests, ~88% coverage).

---

## [3.5.0] — 2026-12-27 (Full-Codebase Engineering Audit, Security Hardening & Stable Release)
### Security & Privacy Hardening
- **Traceback-Safe Privacy Log Redaction (`logging_setup.py`)**: Added `_PrivacyRedactingFormatter` so secrets, proxy credentials, session tokens (`ds_user_id`, `client_secret`, `api_key`, `Cookie:`), and Windows/POSIX `cookies.txt` paths (including paths with spaces or forward slashes) are redacted across both log messages **and** formatted exception tracebacks.
- **Strict Host & Redirect Guards (`web_image_fallback.py`, `spotify_resolver.py`, `url_utils.py`, `utils.js`, `webui/bridge.py`)**:
  - Unified `build_ssl_opener()` with `_HttpOnlyRedirectHandler` (blocking non-HTTP/HTTPS redirect schemes) and 100 MiB direct image cap across gallery fallback, Instagram public extraction, Spotify metadata, and Deno runtime downloads.
  - Enforced strict `https://api.spotify.com` host verification before attaching Spotify Bearer tokens.
  - Replaced substring domain checks with strict domain suffix matching (`_host_matches` / `hostMatches`) across Python and JS to block lookalike domains (`notyoutube.com`, `myinstagram.com`, etc.).
  - Hardened `open_external_url` (`urlparse` scheme + netloc validation), updater wheel downloads (HTTPS-only + 50 MiB cap + atomic `.part`), and legacy `queue.db` proxy credential stripping on deserialize.

### Reliability & Bug Fixes
- **Atomic File-Replace Safety (`media_processor.py`, `web_image_fallback.py`, `history.py`, `updater.py`)**:
  - Fixed merge and WhatsApp MP4 replacement ordering so atomic replace completes **before** deleting source files, and made `convert_to_audio` and `convert_image_file` fully atomic with size validation and non-clobbering unique filenames.
  - Made `HistoryStore.export_entries()` atomic (temp file + replace), added malformed-JSON row resilience, and escaped SQL `LIKE` wildcards (`%`, `_`, `\`) for literal history searches.
  - Added `time.time_ns()` staging directories in `updater.py` and fixed `is_using_overlay()` to detect `gallery_dl`-only overlays.
- **Error Classification & Validation Parity (`errors.py`, `format_selector.py`, `models.py`, `utils.js`, `service.py`, `config.py`, `cli.py`)**:
  - Eliminated false-positive error classifications on bare `"429"` (19-digit Instagram media IDs), `"drm"`, and `"ssl"`, and added `gallery-dl` `404 Not Found` / `410 Gone` mapping to `UnavailableMediaError`.
  - Fixed `parse_rate_limit("0" / "0M")` rejecting `<= 0` with `ValueError` instead of throttling to `1 B/s`.
  - Hardened `parse_timestamp_to_seconds` (Python), `parseTimestamp` (JS), and `ClipRange` against negative components, `>= 60` minutes/seconds, and `NaN`/`Infinity`.
  - Added full validation parity across `service.update_settings()` and `cli.py _cmd_config`, plus self-healing normalization in `UserConfig.__post_init__`.
- **Queue, Gallery, Spotify & Engine Polish (`queue_manager.py`, `gallery_engine.py`, `spotify_pipeline.py`, `probe_service.py`, `ffmpeg_resolver.py`, `doctor.py`)**:
  - Batched `QueueManager.add_many()` into a single SQLite persistence transaction (instead of `N` full table rewrites) and guarded `Path.resolve()` against `OSError`.
  - Extracted `_download_instagram_public_album` (fixing cancel cleanup and `Audio Only` `IndexError`), guaranteed `gdl.config.clear()` in `finally`, and fixed DASH `.m4a` `playlist_items` indexing.
  - Prevented archive-skipped Spotify tracks from being misreported as failed, avoided false 100-track warnings on exact-100 playlists, and prevented duplicate probes on failed image-first URLs.
  - Added thread-safe `PATH` lock + `.is_file()` checks in `ffmpeg_resolver.py` and added **Pillow (`PIL`)** diagnostics to `omnidl doctor`.

### UI, UX & Packaging Polish
- **Unified Graphite Indigo Design System (`styles.css`, `index.html`, `app.js`, `tabs_ui.js`, `state.js`)**:
  - Streamlined the Desktop WebUI to **Graphite Indigo** (Dark & Light) as OmniDL's single signature theme (removing ~250 lines of dead CSS and auto-migrating legacy saved palettes cleanly), added `:focus-visible` keyboard focus rings, thin scrollbars, ARIA labels/live regions, and explicit `type="button"` on all static and dynamic buttons.
  - Preserved saved `default_quality` when short-video Auto-Best triggers, fixed URL-clear state reset (`lastInspectUrl` & `autoBestApplied`), and preserved active inspected media when saving Settings.
  - Hardened PowerShell single-quote escaping in `build_desktop.py`, added UTF-8 `chcp 65001` in `uninstall_omnidl.cmd`, and expanded CI & automated test coverage to **220+ tests (~89% total coverage)** with zero warnings and strict Ruff lint enforcement.

---

## [3.2.0] — 2026-12-26 (Universal Image & Gallery Engine, 3rd Image Mode & Full Codebase Cleanup)
### Added
- **Universal Image & Gallery Engine (`gallery_engine.py`, powered by `gallery-dl` + Direct/OpenGraph Fallback)**:
  - Integrates **`gallery-dl`** natively (300+ image/gallery/story platforms: Instagram public & private posts/albums/stories/highlights, X/Twitter photos, Reddit galleries, Pinterest, TikTok photo slideshows, Imgur, Pixiv, DeviantArt, Flickr, ArtStation, Tumblr, etc.) with thread-safe isolated configuration, instant cancellation, pre-existing-file cancel protection, clean filenames, and `All / Range / Pick` selection.
  - Adds a Tier-2 direct image URL (`.jpg`/`.png`/`.webp`/`.gif`/`.avif`) and OpenGraph `og:image` / high-res thumbnail fallback so `Image` mode works on virtually any webpage across the internet.
  - Adds **`@username` Instagram Stories shorthand** right in the URL bar and CLI (`@example_creator` or `ig:example_creator` expands automatically to Instagram Stories), **`Audio Only`** extraction for video stories, and anonymous **Polaris GraphQL** support (`instagram_public.py`) for public Instagram photo posts & carousels without cookies.
  - Adds **`ImageFormat`** (`Original`, `JPG`, `PNG`, `WEBP`) with Pillow conversion (automatic alpha flattening for JPG) and persistent `default_image_format` setting.
- **Hardened WhatsApp MP4 Compatibility (`media_processor.py`)**:
  - Forces explicit UTF-8 decoding (`encoding="utf-8"`) on `ffprobe` metadata output on Windows so emoji/Unicode titles in Facebook/Instagram Reels never break AV1/VP9/HEVC → H.264 transcoding, enforces AAC-LC + `mp42` + `+faststart` + H.264 Level 4.1 for `<=1080p` Reels/Stories, and automatically merges separated DASH video+audio tracks.
- **3rd Desktop UI Mode (`Video | Audio Only | Image`) & CLI `-i / --image`**:
  - Adds `Image` right alongside `Video` and `Audio Only` in the Desktop WebUI with `Original / JPG / PNG / WEBP` format chips, smart auto-switching for image-first sites & photo albums, `Gallery` / `Pick Photos` controls, and `gallery-dl` version display in the sidebar and System diagnostics.
  - Adds `-i / --image` and `--image-format` flags to the CLI and interactive wizard, plus `default_image_format` in `omnidl config`.
- **Multi-Engine Self-Updating Overlay (`updater.py`, `doctor.py`, `build_desktop.py`)**:
  - Extends OmniDL's SHA-256 verified PyPI update overlay to cover **`yt-dlp`**, exact-pinned **`yt-dlp-ejs`**, and **`gallery-dl`** together in one click, and adds `gallery-dl` bundling & diagnostics.

### Refactored & Cleaned Up
- **Retired 1,100+ lines of hand-rolled Instagram scraping (`instagram_media.py`)** in favor of `gallery_engine.py` backed by `gallery-dl`.
- **Modularized core & WebUI codebase**:
  - Extracted `src/omnidl/ytdlp_runner.py` from `engine.py` (cutting `engine.py` in half to a crisp high-level orchestrator).
  - Extracted `src/omnidl/webui/helpers.py` from `webui/bridge.py`.
  - Split `src/omnidl/webui/static/app.js` (1,750 lines) into focused zero-build modules: `utils.js`, `state.js`, `playlist_ui.js`, `tabs_ui.js`, and `app.js`.
  - Purged stale `__pycache__` artifacts and expanded unit test coverage for `gallery_engine`, Image mode, CLI, and Bridge.

---

## [3.1.1] — 2026-12-26 (Safety, Cookie Isolation, Atomic Installer, SponsorBlock & UX Polish)
### Added
- **SponsorBlock Setting in Desktop UI (`config.py`, `service.py`, `webui/`)**: Exposes OmniDL's built-in YouTube SponsorBlock integration in Settings (`Off` / `Mark as Chapters` / `Auto-Remove`) and honors it across both Desktop UI and CLI.
- **Authenticated Instagram Stories & Highlights Extractor (`instagram_media.py`, `probe_service.py`, `engine.py`)**: Native web API fallback supporting both **video** and **photo** Instagram Stories & Highlights with strict `instagram.com` cookie scoping and explicit `sessionid` login validation.
- **Persistent Spotify 100-Track Notice Banner (`index.html`, `app.js`, `styles.css`)**: Displays a crisp single-line amber banner directly beneath the Preview Card whenever a Spotify playlist hits the 100-track public embed limit.
- **Spotify Partial Failure Reporting (`spotify_pipeline.py`, `models.py`, `cli.py`, `app.js`)**: Reports exact succeeded/total counts (`Downloaded X of Y Spotify tracks`) and lists every missing track name across WebUI, Activity Log, History, and CLI instead of silently hiding missing tracks.

### Security & Fixed
- **Clean Filenames Without Media IDs (`format_selector.py`, `instagram_media.py`)**: Removed `[%(id)s]` and Instagram `[shortcode]` suffixes from default saved filenames while keeping `[1080p]` quality tags on video files and automatic `(2)` deduplication on photos.
- **Pick Mode Defaults to None (`app.js`)**: Playlist `Pick Tracks` / `Pick Videos` now starts with `0` items selected so you can immediately pick only the specific items you want without clicking `None` first.
- **Cancel Cleanup Data-Loss Fix (`engine.py`)**: Snapshots pre-existing files in the output directory before starting a download so cancelling a re-download of the same media ID NEVER deletes previously completed files (only newly created partial/temp files are removed).
- **Strict Instagram Cookie Domain Scoping (`instagram_media.py`)**: Filters `cookies.txt` strictly to `instagram.com` domains before sending HTTP requests and never forwards session cookies to third-party CDN image hosts.
- **`open_path` Containment & Executable Guard (`bridge.py`)**: Restricts `open_path` strictly to paths inside the configured download directory or previously recorded in `HistoryStore`, and refuses to launch executable/script extensions (`.exe`, `.bat`, `.ps1`, `.cmd`, `.lnk`, etc.).
- **Atomic Staging Swap in Windows Installer (`windows_installer.py`)**: Stages the new bundle before swapping directories (with automatic rollback on lock error) so a locked subprocess/DLL can never leave a half-deleted installation.
- **CLI Config & Flag Fixes (`cli.py`)**: Fixed `bool_fields` parsing for `default_subtitles` and `short_video_best_quality`, added `--no-subs`, made `inspect` honor `default_proxy`, and validated `sponsorblock` / `concurrent_fragments`.
- **Resolution Tag in Video Filenames (`format_selector.py`)**: Appends conditional `%(height& [{}p]|)s` to default Video filename templates so downloading the same video at `360p` and later at `1080p` produces distinct files instead of silently skipping.
- **Queue Worker Exception Isolation (`queue_manager.py`)**: Wraps `engine.download()` in `_run_loop()` with exception handling so an unexpected error marks that item `failed` and continues processing remaining queued items instead of wedging the queue worker.
- **4K Transcode H.264 Level Fix (`media_processor.py`)**: Removed hardcoded `-level 4.1` during WhatsApp-compatible MP4 transcoding so FFmpeg/libx264 automatically selects the compliant H.264 level for 1440p and 4K videos.
- **Bundled FFmpeg & Deno PATH Priority (`ffmpeg_resolver.py`, `js_runtime.py`)**: Always prefers OmniDL's bundled `bin/` binaries at position 0 of process `PATH` ahead of stale system binaries.
- **Windows Atomic Config Save Retry (`config.py`)**: Retries transient `PermissionError` during atomic `config.json` replacement on Windows.
- **WebUI UX Polish (`app.js`)**: Blocks global `Ctrl+V` behind open Confirm Modals, extends `warn`/`err` toasts to 6 seconds (click-to-dismiss), and displays `tracks` instead of `videos` for audio/Spotify playlists.

### Removed
- Removed dead cookie-authenticated Spotify pagination code (blocked by Spotify's 2026 TOTP/anti-bot check) to keep `spotify_resolver.py` lean and honest.

---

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

[3.6.3]: https://github.com/0kero/omnidl/compare/v3.6.2...v3.6.3
[3.6.2]: https://github.com/0kero/omnidl/compare/v3.6.1...v3.6.2
[3.6.1]: https://github.com/0kero/omnidl/compare/v3.6.0...v3.6.1
[3.6.0]: https://github.com/0kero/omnidl/compare/v3.5.0...v3.6.0
[3.5.0]: https://github.com/0kero/omnidl/compare/v3.2.0...v3.5.0
[3.2.0]: https://github.com/0kero/omnidl/compare/v3.1.0...v3.2.0
[3.1.1]: https://github.com/0kero/omnidl/commit/9ae9ca9
[3.1.0]: https://github.com/0kero/omnidl/compare/v3.0.1...v3.1.0
[3.0.1]: https://github.com/0kero/omnidl/compare/v3.0.0...v3.0.1
[3.0.0]: https://github.com/0kero/omnidl/compare/v2.9.9...v3.0.0
[2.9.9]: https://github.com/0kero/omnidl/compare/v2.9.0...v2.9.9
[2.9.0]: https://github.com/0kero/omnidl/compare/v2.4.1...v2.9.0
[2.4.1]: https://github.com/0kero/omnidl/compare/v2.4.0...v2.4.1
[2.4.0]: https://github.com/0kero/omnidl/releases/tag/v2.4.0
