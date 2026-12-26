# OmniDL v2.9.9 — Universal Video, Audio, Spotify & Instagram Downloader

[![CI](https://github.com/0kero/omnidl/actions/workflows/ci.yml/badge.svg)](https://github.com/0kero/omnidl/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Release](https://img.shields.io/github/v/release/0kero/omnidl)](https://github.com/0kero/omnidl/releases)

**OmniDL** is a modular, privacy-first Python media downloader shipped as a standalone Windows Desktop app (`OmniDL.exe`), interactive Rich CLI, and UI-agnostic Python service (`OmniDLService`) — covering **>90% of publicly accessible internet media** across **1,800+ platforms**.

---

## Download & Run (Windows — No Python Required)

1. Go to [**Releases**](https://github.com/0kero/omnidl/releases) and download the latest `OmniDL-vX.Y.Z-Windows.zip`.
2. *(Optional)* Verify integrity against `SHA256SUMS.txt` (`Get-FileHash .\OmniDL-*.zip -Algorithm SHA256`).
3. Extract anywhere and launch **`OmniDL.exe`** — `FFmpeg`, `FFprobe`, `yt-dlp`, and `curl-cffi` are already bundled.

> **Windows SmartScreen Note:** Because OmniDL is an independent open-source project without a commercial code-signing certificate, Windows Defender SmartScreen may display *"Windows protected your PC"* on first launch. Click **More info → Run anyway** (or build from source yourself with `python build_desktop.py`).

---

## Key Capabilities

| Area | What OmniDL Does |
| :--- | :--- |
| **1,800+ Platforms + Fallbacks** | `yt-dlp[default]` + bundled `curl-cffi` Chrome TLS impersonation + Instagram photo/carousel fallback + Tier-2 HTML5 / OpenGraph / JSON-LD / HLS extractor |
| **WhatsApp-Ready MP4 & Reels** | Caps at `best` / `4K` / `1440p` / `1080p` / `720p` / `480p` / `360p`; auto-verifies and converts VP9/AV1/HEVC/Opus/broken-SAR Reels to **`H.264 (yuv420p) + AAC + faststart`** with zero `attached_pic` and exact `9:16` aspect ratio |
| **Audio-Only & Spotify** | Extracts `MP3`, `M4A`, `OPUS`, `FLAC`, `WAV`, or `BEST` with selectable bitrate + cover art; Spotify Tracks, Albums & Public Playlists matched via YouTube Music with full Mutagen tagging (including Opus cover art) |
| **Instagram Photos & Albums** | Automatically detects photo & multi-slide carousel posts via `curl-cffi`, downloads atomically with retry, and converts WebP to high-quality JPEG |
| **Visual Clip & Playlist Tools** | Interactive Start/End sliders, `±5s` steppers, quick presets, exact container PTS/duration normalization, and `All` / `Range` / `Pick Videos` playlists with live pre-download size estimation |
| **Persistent Queue & History** | Thread-safe SQLite (`WAL`) Queue with crash recovery + reorder, searchable SQLite History with 1-click single-record delete (`✕`) & JSON/CSV export |
| **Self-Updating & Reliable Core** | Weekly/manual SHA-256 verified PyPI `yt-dlp` overlay updates inside frozen `OmniDL.exe`, GitHub Releases app update checker, pre-flight disk-space check, atomic `config.json`, and privacy-redacted rotating logs |
| **Privacy & Ergonomics** | 100% local, zero telemetry, optional **By Platform** folder sorting, optional **Auto-delete `cookies.txt`**, and full `Ctrl+A/C/V/X/Z` support on Arabic keyboard layouts |

---

## Architecture

```mermaid
flowchart TD
    CLI["Rich CLI & Wizard (cli.py)"] --> SVC["OmniDLService Facade (service.py)"]
    GUI["Desktop GUI (gui/)"] --> SVC
    SVC --> ENG["DownloadEngine (engine.py)"]
    SVC --> QM["QueueManager + QueueStore (SQLite WAL)"]
    SVC --> HS["HistoryStore (SQLite WAL)"]
    SVC --> UPD["PyPI Engine + GitHub App Updater"]
    ENG --> T1["Tier 1: yt-dlp + curl-cffi TLS Impersonation"]
    ENG --> SP["Spotify Metadata -> YouTube Music -> Mutagen"]
    ENG --> IG["Tier 2a: Instagram Photo / Album Extractor"]
    ENG --> FB["Tier 2b: HTML5 / OpenGraph / JSON-LD Fallback"]
    T1 --> MP["media_processor.py (FFmpeg / FFprobe)"]
    FB --> MP
```

<details>
<summary><strong>Module Breakdown (<code>src/omnidl/</code>)</strong></summary>

```text
src/omnidl/
├── service.py             # UI-agnostic JSON-friendly application controller (v3.0 ready)
├── engine.py              # Core orchestrator (preflight storage, retries, fallbacks, cookie cleanup)
├── probe_service.py       # URL probing, metadata normalization & playlist format sampling
├── spotify_pipeline.py    # Spotify track/album/playlist -> YouTube Music -> Mutagen pipeline
├── spotify_resolver.py    # Public Spotify metadata resolver, YouTube matcher & Mutagen tagger
├── instagram_media.py     # Instagram single photo & carousel/album extractor (curl-cffi + atomic writes)
├── fallback_extractor.py  # Tier-2 HTML5 / OpenGraph / JSON-LD / direct-stream fallback with speed/ETA
├── media_processor.py     # FFmpeg audio conversion, clip normalization & WhatsApp MP4 verifier
├── format_selector.py     # yt-dlp format expressions & postprocessor pipeline builder
├── ffmpeg_resolver.py     # Deterministic FFmpeg/FFprobe discovery + process PATH exposure
├── size_estimator.py      # Live pre-download size estimator (video, audio, clip, playlist)
├── queue_manager.py       # Thread-safe sequential FIFO queue with reorder & isolated callbacks
├── queue_store.py         # Persistent SQLite (WAL) queue backing store with crash recovery
├── history.py             # Thread-safe SQLite (WAL) history store with single-delete & JSON/CSV export
├── updater.py             # PyPI yt-dlp overlay updater (SHA-256) + GitHub Releases app checker
├── logging_setup.py       # Privacy-redacted rotating local log files
├── url_utils.py           # URL validation, platform & auto-mode detection, playlist ranges
├── errors.py              # Structured error classification (StorageError, Auth, DRM, Geo, RateLimit)
├── config.py              # Atomic lock-protected JSON user configuration
├── doctor.py              # Environment & dependency diagnostics
├── cli.py                 # Rich CLI & interactive terminal wizard
├── desktop_entry.py       # Frozen Windows GUI entry point
└── gui/                   # Modular CustomTkinter desktop GUI package
```

</details>

---

## CLI Quick Start (Python 3.10+)

```powershell
# Install from source (with GUI & dev tools)
pip install -e ".[dev,gui]"
python -m omnidl doctor --bootstrap-ffmpeg

# Launch Desktop GUI or interactive wizard
python -m omnidl gui
python -m omnidl

# Direct downloads
python -m omnidl "https://www.youtube.com/watch?v=..."                    # Best compatible MP4
python -m omnidl "https://www.youtube.com/watch?v=..." -a                 # Audio only (MP3 + cover art)
python -m omnidl "https://open.spotify.com/track/..." -a --audio-bitrate 320
python -m omnidl "https://youtu.be/..." -q 1080p --subs --by-platform     # 1080p + subs in YouTube/
python -m omnidl "https://youtu.be/..." --clip 00:30-01:45                # Exact clipped section
python -m omnidl "https://youtube.com/playlist?list=..." --playlist --playlist-items 1-5
python -m omnidl "https://www.instagram.com/reel/..." --cookies cookies.txt --delete-cookies

# Utilities
python -m omnidl inspect "https://youtu.be/..."                           # Preview formats & sizes
python -m omnidl batch links.txt -a -o D:\Music                           # Batch download
python -m omnidl history --search "lecture"                               # Search SQLite history
python -m omnidl history --delete 42                                      # Delete single record
python -m omnidl update                                                   # Update yt-dlp & check app release
python -m omnidl doctor                                                   # Environment diagnostics
```

---

## Development, Tests & Building

```powershell
# Lint & run automated test suite with coverage
python -m ruff check .
python -m pytest --cov=omnidl --cov-report=term-missing -q

# Build standalone dist/OmniDL/OmniDL.exe (with bundled FFmpeg, FFprobe & curl-cffi)
python build_desktop.py
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [CHANGELOG.md](CHANGELOG.md), and [SECURITY.md](SECURITY.md) for development rules, release history, and security guarantees.

---

## Privacy, Disclaimer & License
- **100% Local & Privacy-First**: No telemetry, no analytics, and no third-party servers. Optional cookies are only sent directly to the target site you request and are never persisted in config or queue databases.
- **No DRM Bypass**: DRM-encrypted streams (Netflix, Disney+, Widevine-protected Spotify streams, etc.) are never decrypted or bypassed. Spotify URLs strictly perform public metadata lookup and match against publicly available audio on YouTube / YouTube Music.
- **Legal Disclaimer**: OmniDL is intended for **personal, educational, and archival use only** (such as downloading content you own, Creative Commons media, or content you have permission to save). Users are solely responsible for complying with applicable copyright laws and the Terms of Service of any website they access.
- **License**: Released under the [MIT License](LICENSE). Built on open-source projects including `yt-dlp`, `FFmpeg`, `CustomTkinter`, `mutagen`, and `curl-cffi`.
