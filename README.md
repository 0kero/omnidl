# OmniDL v3.6 — Universal Video, Audio & Image Downloader

[![CI](https://github.com/0kero/omnidl/actions/workflows/ci.yml/badge.svg)](https://github.com/0kero/omnidl/actions/workflows/ci.yml)
[![License: GPL v2](https://img.shields.io/badge/License-GPL_v2-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Platform: Windows 10/11 | Linux | macOS](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-1f2937.svg)](#download--install-windows--no-python-required)
[![Release](https://img.shields.io/github/v/release/0kero/omnidl)](https://github.com/0kero/omnidl/releases)

**OmniDL** is a modern, privacy-first media downloader available as a **native Windows 10/11 Desktop App** (powered by Edge WebView2 with zero Electron bloat), plus a cross-platform **Rich CLI** and UI-agnostic Python library (`OmniDLService`) for **Windows, Linux, and macOS** — supporting **1,800+ video/audio sites** (`yt-dlp`), **300+ image & gallery sites** (`gallery-dl`) plus direct web images, Spotify tracks/playlists, precision clipping, persistent queues, and WhatsApp-ready MP4 output.

[Download for Windows](#download--install-windows--no-python-required) &bull; [Highlights](#why-omnidl-v36) &bull; [Capabilities](#key-capabilities) &bull; [Architecture](#architecture) &bull; [CLI Quick Start](#cli-quick-start-python-310) &bull; [Security & Privacy](#privacy-disclaimer--license)

> **How Spotify Downloads Work:** OmniDL **never** decrypts or bypasses Spotify DRM. For Spotify track, album, and public playlist URLs, OmniDL reads the public metadata and automatically matches & downloads the audio from **YouTube / YouTube Music**, then writes Spotify's title, artist, album, and cover art tags via Mutagen. Because audio is matched on YouTube Music, rare tracks may occasionally differ from Spotify's studio master.

---

## Desktop Interface Overview

| Workspace Screen | Built-In Experience |
| :--- | :--- |
| **Download** | Instant `Ctrl+V` auto-inspect with rich thumbnail preview, live estimated file size, `Video` / `Audio Only` / `Image` modes, quality & format chips, smart per-video subtitle selector (including on-demand YouTube `+ Auto-Translate...`), visual Clip range sliders, searchable Playlist / Gallery picker, and `@username` Instagram Stories shorthand. |
| **Queue** | Persistent SQLite (`WAL`) queue with crash recovery, bulk multi-URL paste, `↑` / `↓` priority reordering, auth-reattach safety guard, and automatic retry for failed jobs. |
| **History** | Searchable SQLite download log with status filters (`Completed` / `Failed` / `Cancelled`), 1-click `Open File` / `Reuse` / single-record delete, and unlimited CSV (formula-safe) / JSON export. |
| **Settings & System** | Calm **Graphite Indigo** design system (Dark & Light modes synced with the native Windows 11 titlebar), SponsorBlock controls, live `omnidl doctor` health checks, and 1-click SHA-256 verified engine updates. |

---

## Why OmniDL v3.6?

- **Modern Native Windows App (Zero Electron Bloat):** Built on Windows 11's native Edge WebView2 with **Per-Monitor DPI v2** razor-sharp ClearType typography, native Windows 11 caption color syncing, single-instance window focus, keyboard-accessible focus navigation, and a unified **Graphite Indigo** design system in both Dark and Light modes.
- **Cancel-Safe Isolated Staging Architecture:** Every download runs in its own isolated `.omnidl_tmp_*` staging directory and commits atomically into your output folder on completion — cancelling mid-download can **never** corrupt or delete previously completed files, and identical titles (e.g., Pinterest pins or repeated video titles) cleanly save without overwriting each other.
- **Ready Out of the Box on Clean PCs:** Bundles **`FFmpeg`**, **`FFprobe`**, SHA-256 verified **`Deno` (JavaScript Runtime for full YouTube EJS formats)**, **`yt-dlp`**, **`gallery-dl`**, **`Pillow`**, and **`curl-cffi`** — zero manual setup required.
- **Know Before You Download:** Instant auto-inspect on `Ctrl+V` shows a rich thumbnail preview, available resolutions, available subtitle tracks (+ YouTube Auto-Translate selector), and **live estimated file size** before you click Download.
- **WhatsApp & Mobile-Ready Reels:** Automatically selects **Best** quality for short videos & Reels (`< 5 min`) without overwriting your saved default quality, and atomically converts incompatible VP9/AV1/HEVC/Opus or broken-SAR Reels into universal **`H.264 (yuv420p) + AAC + faststart`** MP4 with exact `9:16` proportions.
- **100% Local & Privacy-First:** Zero telemetry, SSRF/scheme-blocking HTTP client, zero plaintext proxy credentials in `config.json` or `queue.db`, opt-in engine auto-updates (`auto_update_engine` is **off by default**), optional permanent `cookies.txt` deletion **only after successful downloads**, CSV formula-injection protection, and traceback-safe privacy-redacted rotating logs.
- **Hardened & Battle-Tested (v3.6 Stable):** Verified across 285+ automated Python & JavaScript unit/integration tests (~87% code coverage), static type checking (`mypy`), real `yt_dlp.YoutubeDL(opts)` verification, strict Content Security Policy, and 1-click SHA-256 verified `yt-dlp` + exact-pinned `yt-dlp-ejs` + `gallery-dl` updates.

---

## Download & Install (Windows — No Python Required)

1. Open [**Releases**](https://github.com/0kero/omnidl/releases) and download either:
   - **`OmniDL-v3.6.3-Setup.exe`** *(Recommended — per-user installer into `%LOCALAPPDATA%\Programs\OmniDL`, smart version-aware upgrades with Reinstall/Repair and Downgrade prompts, registers in Windows Search, Start Menu, Desktop & Installed Apps with clean uninstall, no admin rights required)*, **or**
   - **`OmniDL-v3.6.3-Windows.zip`** *(Portable — extract anywhere and launch `OmniDL.exe`)*.
2. *(Optional)* Verify file integrity against `SHA256SUMS.txt`:
   ```powershell
   Get-FileHash .\OmniDL-v3.6.3-Setup.exe -Algorithm SHA256
   ```
3. Launch **OmniDL** from Windows Search or your Desktop — `FFmpeg`, `FFprobe`, `Deno`, `yt-dlp`, `gallery-dl`, `curl-cffi`, and the modern WebView2 desktop interface work out of the box!

> **Windows SmartScreen Note:** Because OmniDL is an independent open-source project without a paid code-signing certificate, Windows Defender SmartScreen may show *"Windows protected your PC"* on first launch. Click **More info → Run anyway** (or build locally from source with `python build_desktop.py --install`).

---

## Key Capabilities

| Area | What OmniDL Does |
| :--- | :--- |
| **Modern 5-Screen Desktop App** | Dedicated **Download**, **Queue**, **History**, **Settings**, and **System** screens with the calm **Graphite Indigo** theme (Dark & Light modes synced with Windows 11's native titlebar), single-instance focus, and 1-click `Open File` / `Open Folder` on completion |
| **1,800+ Platforms + Fallbacks** | `yt-dlp[default]` + bundled `curl-cffi` TLS impersonation + Instagram photo/carousel fallback + Tier-2 HTML5 / OpenGraph / JSON-LD / HLS direct-stream extractor |
| **WhatsApp-Ready MP4 & Reels** | Quality chips (`Best` / `4K` / `1440p` / `1080p` / `720p` / `480p` / `360p`); auto-verifies and fixes aspect ratio, codec compatibility, and `faststart` metadata for seamless WhatsApp & mobile playback |
| **Audio-Only & Spotify** | Extracts `MP3`, `M4A`, `OPUS`, `FLAC`, `WAV`, or `BEST` with bitrate chips (`320`–`128 kbps` / `Best VBR`) + cover art; Spotify Tracks, Albums & Public Playlists matched via YouTube Music with full Mutagen tagging (including Opus cover art) |
| **Universal Images & Galleries (`Image` Mode)** | Powered by **`gallery-dl`** (300+ platforms: Instagram public/private posts, carousels, stories & highlights, X/Twitter, Reddit galleries, Pinterest, TikTok slideshows, Imgur, Pixiv, DeviantArt, Flickr) + direct image / OpenGraph webpage extractor, with `Original`, `JPG`, `PNG`, and `WEBP` output |
| **Precision Clip & Playlist Tools** | Interactive Start/End sliders, `±5s` steppers, editable `MM:SS`, presets (`First 30s`, `First 1m`, `Last 30s`), accurate container duration normalization, and searchable `All` / `Range` / `Pick Videos` playlists with live size estimation |
| **Persistent Queue & History** | Thread-safe SQLite (`WAL`) Queue with crash recovery, bulk paste, and `↑`/`↓` reordering; searchable SQLite History with status filters, 1-click single-record delete (`×`), and unlimited JSON/CSV export |
| **Diagnostics & Reliability** | Built-in live `omnidl doctor` System panel, isolated staging commits, pre-flight disk-space & write checks, atomic `config.json` with corrupt-file `.bak` backup, SHA-256 verified engine updates, and privacy-redacted rotating logs |

### Desktop Keyboard Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Ctrl + V` *(anywhere on Download screen)* | Paste URL & automatically inspect metadata and file size (works on Arabic & English layouts) |
| `Enter` *(in URL bar)* | Force fresh re-inspection of the current link |
| `Esc` | Dismiss confirmation dialogs cleanly (with full Focus Trap & focus restoration) |

---

## Architecture

```mermaid
flowchart TD
    CLI["Rich CLI & Wizard (cli.py)"] --> SVC["OmniDLService Facade (service.py)"]
    GUI["Modern Desktop App v3.6 (Edge WebView2 + pywebview)"] --> SVC
    SVC --> ENG["DownloadEngine (engine.py)"]
    SVC --> QM["QueueManager + QueueStore (SQLite WAL)"]
    SVC --> HS["HistoryStore (SQLite WAL)"]
    SVC --> UPD["PyPI Multi-Engine + GitHub App Updater"]
    ENG --> T1["Tier 1: ytdlp_runner (yt-dlp + curl-cffi + Deno EJS)"]
    ENG --> SP["Spotify Metadata -> YouTube Music -> Mutagen"]
    ENG --> GAL["Image & Stories Engine (gallery_engine + instagram_public)"]
    ENG --> FB["Tier 2: HTML5 / OpenGraph / JSON-LD Fallback"]
    T1 --> STG["staging.py (Isolated Workdir + Atomic Commit)"]
    GAL --> STG
    FB --> STG
    T1 --> MP["media_processor.py (FFmpeg / FFprobe)"]
    GAL --> MP
    FB --> MP
```

<details>
<summary><strong>Module Breakdown (<code>src/omnidl/</code>)</strong></summary>

```text
src/omnidl/
├── service.py             # UI-agnostic JSON-friendly application controller & settings validator
├── engine.py              # High-level orchestrator (preflight storage, routing, retries, cookie cleanup)
├── ytdlp_runner.py        # Isolated yt-dlp download runner, staging commits & subtitle recovery
├── staging.py             # Per-download isolated staging directories, atomic commit & MAX_PATH guard
├── http_client.py         # SSRF-safe HTTP/HTTPS opener (no file:///ftp://, host allowlist, header strip)
├── gallery_engine.py      # Universal Image, Album & Stories engine (gallery-dl + direct/OpenGraph)
├── web_image_fallback.py  # Shared HTTPS opener, atomic Pillow image conversion & cancel snapshots
├── instagram_public.py    # Anonymous public Instagram post & carousel extractor (Polaris GraphQL)
├── probe_service.py       # URL probing, metadata normalization & playlist format sampling
├── subtitle_service.py    # Smart pre-download subtitle track verification & rate-limit recovery
├── spotify_pipeline.py    # Spotify track/album/playlist -> YouTube Music -> Mutagen pipeline
├── spotify_resolver.py    # Public Spotify metadata resolver, YouTube matcher & Mutagen tagger
├── fallback_extractor.py  # Tier-2 HTML5 / OpenGraph / JSON-LD / direct-stream fallback with speed/ETA
├── media_processor.py     # FFmpeg audio conversion, DASH merge, clip normalization & WhatsApp MP4
├── format_selector.py     # yt-dlp format expressions & postprocessor pipeline builder
├── ffmpeg_resolver.py     # Deterministic FFmpeg/FFprobe discovery + process PATH exposure
├── js_runtime.py          # Bundled Deno / Node JavaScript runtime discovery for YouTube EJS
├── size_estimator.py      # Live pre-download size estimator (video, audio, image, clip, playlist)
├── queue_manager.py       # Thread-safe sequential FIFO queue with reorder & isolated callbacks
├── queue_store.py         # Persistent SQLite (WAL) queue backing store with crash recovery
├── history.py             # Thread-safe SQLite (WAL) history store with single-delete & JSON/CSV export
├── updater.py             # PyPI overlay updater (yt-dlp, yt-dlp-ejs, gallery-dl) + GitHub checker
├── logging_setup.py       # Privacy-redacted rotating local log files
├── url_utils.py           # URL validation, @username story shorthand, platform & auto-mode detection
├── errors.py              # Structured error classification (StorageError, Auth, DRM, Geo, RateLimit)
├── config.py              # Atomic lock-protected JSON user configuration with corrupt-file backup
├── validation.py          # Unified settings, proxy, browser-cookie & system-root path validation
├── doctor.py              # Environment & dependency diagnostics
├── cli.py                 # Rich CLI & interactive terminal wizard
├── desktop_entry.py       # Frozen Windows GUI entry point (Edge WebView2 + HiDPI v2)
├── windows_installer.py   # Per-user atomic Windows App installer (Installed Apps + Start Menu)
└── webui/                 # Modern Edge WebView2 UI (app.py, bridge.py, helpers.py, modular static JS)
```

</details>

---

## CLI Quick Start (Python 3.10+)

```powershell
# Install from source (with Desktop GUI & dev tools)
pip install -e ".[dev,gui]"
python -m omnidl doctor --bootstrap-ffmpeg

# Launch Modern Desktop GUI or interactive CLI wizard
python -m omnidl gui
python -m omnidl

# Direct downloads
python -m omnidl "https://www.youtube.com/watch?v=SampleVid01"                   # Best compatible MP4
python -m omnidl -a "https://www.youtube.com/watch?v=SampleVid01"                # Audio only (MP3 + cover art)
python -m omnidl "https://open.spotify.com/track/SampleTrack01" -a --audio-bitrate 320
python -m omnidl "https://youtu.be/SampleVid01" -q 1080p --subs --by-platform    # 1080p + subs in YouTube/
python -m omnidl "https://youtu.be/SampleVid01" --clip 00:30-01:45               # Exact clipped section
python -m omnidl "https://youtube.com/playlist?list=PLSampleList123" --playlist --playlist-items 1-5
python -m omnidl "https://imgur.com/gallery/SampleAlbum99" -i --image-format original  # Gallery / photos
python -m omnidl "https://www.instagram.com/p/SamplePost12345/" -i               # Public Instagram photo/album
python -m omnidl "@sample_creator" --cookies cookies.txt --delete-cookies        # Instagram Stories shorthand
python -m omnidl "@sample_creator" -a --cookies cookies.txt                      # Story audio-only extraction
python -m omnidl "https://www.instagram.com/reel/SamplePost12345/" --cookies-from-browser "chrome:Profile 1"

# Utilities
python -m omnidl inspect "https://youtu.be/SampleVid01"                          # Preview formats & sizes
python -m omnidl batch links.txt -a -o D:\Music                                  # Batch download
python -m omnidl history --search "lecture"                                      # Search SQLite history
python -m omnidl history --delete 42                                             # Delete single record
python -m omnidl update                                                          # Update yt-dlp & check app release
python -m omnidl doctor                                                          # Environment diagnostics
```

---

## Development, Tests & Building

```powershell
# Lint, type-check & run automated test suite with coverage gate
python -m ruff check .
python -m mypy src/omnidl
python -m pytest --cov=omnidl --cov-report=term-missing --cov-fail-under=70 -q

# Build & install OmniDL v3.6 as a native Windows App (%LOCALAPPDATA%\Programs\OmniDL)
python build_desktop.py --install
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), [CHANGELOG.md](CHANGELOG.md), [SECURITY.md](SECURITY.md), and [THIRD_PARTY_LICENSES.txt](THIRD_PARTY_LICENSES.txt) for development rules, community guidelines, release history, security guarantees, and third-party license notices.

---

## Privacy, Disclaimer & License

- **100% Local & Privacy-First**: No telemetry, no analytics, and no third-party servers. Optional cookies and proxy credentials are never persisted in config or queue databases.
- **No DRM Bypass**: DRM-encrypted streams (Netflix, Disney+, Widevine-protected Spotify streams, etc.) are never decrypted or bypassed. Spotify URLs strictly perform public metadata lookup and match against publicly available audio on YouTube / YouTube Music.
- **Legal Disclaimer**: OmniDL is intended for **personal, educational, and archival use only** (such as downloading content you own, Creative Commons media, or content you have permission to save). Users are solely responsible for complying with applicable copyright laws and the Terms of Service of any website they access.
- **License & Trademark**: Released under the **[GNU General Public License v2.0 (GPL-2.0-only)](LICENSE)** — modified redistributions must remain open-source under GPL-2.0-only with full attribution. See [THIRD_PARTY_LICENSES.txt](THIRD_PARTY_LICENSES.txt) and `licenses/` for bundled component notices (`yt-dlp`, `gallery-dl`, `FFmpeg`, `Deno`, `pywebview`, `Pillow`, `mutagen`, `curl-cffi`, and more). The **OmniDL** name and logo remain the trademark of `0kero`; forks or unofficial redistributions must use a distinct name and icon.
