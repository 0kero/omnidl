# OmniDL v2.4 — Universal Video, Audio, Spotify & Instagram Downloader

[![CI](https://github.com/0kero/omnidl/actions/workflows/ci.yml/badge.svg)](https://github.com/0kero/omnidl/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Release](https://img.shields.io/github/v/release/0kero/omnidl)](https://github.com/0kero/omnidl/releases)

OmniDL is a modular, privacy-first Python media downloader with a standalone Windows Desktop app (`OmniDL.exe`), interactive CLI wizard, and Python library API — covering **>90% of publicly accessible internet media**.

---

## Highlights (v2.4)
- **1,800+ Sites + Browser TLS Impersonation**: Built on `yt-dlp[default]` + bundled `curl-cffi` (Chrome/Firefox/Safari TLS impersonation for Dailymotion, Cloudflare, TikTok, Kick, etc.) + a Tier-2 HTML5 / OpenGraph / JSON-LD / HLS fallback extractor.
- **Universal Video & WhatsApp-Ready MP4 Mode**:
  - Caps at `best`, `2160p (4K)`, `1440p`, `1080p`, `720p`, `480p`, or `360p`.
  - Automatically verifies and converts incompatible Reels (`VP9` / `AV1` / `HEVC` / `Opus` / broken SAR) into universal **`H.264 (yuv420p) + AAC + faststart`** MP4s (zero `attached_pic`, preserving original vertical `9:16` aspect ratio for WhatsApp, iOS, and Windows).
  - Embeds soft subtitles (`en`, `en-orig`, `ar`) cleanly into MP4 (`mov_text`).
- **Audio-Only Mode + Spotify Support**:
  - Extracts `MP3`, `M4A`, `OPUS`, `FLAC`, `WAV`, or `BEST` with selectable bitrate (`320` / `256` / `192` / `128 kbps` / `Best VBR`), metadata tags, and embedded cover art.
  - **Spotify Tracks, Albums & Public Playlists**: Resolves public Spotify metadata (no API key needed), matches the official YouTube Music audio using duration + channel scoring, and writes Spotify's title, artist, album, and high-res cover art via `mutagen`.
- **Instagram Photos & Multi-Slide Albums**: Automatically falls back to Instagram's `gql_data` embed & JSON endpoints via `curl-cffi` when a post contains photos/carousels instead of video, converting WebP images to high-quality JPEG.
- **Visual Desktop GUI (`OmniDL.exe`)**:
  - **Auto-Inspect on Paste / `Ctrl+V` / Enter** + automatic Video vs. Audio-Only mode switching by platform.
  - **Live Pre-Download File Size Estimator** (updates dynamically for resolution, audio format/bitrate, clip range, and selected playlist items).
  - **Visual Clip Section Panel**: Start/End sliders, `±5s` steppers, quick presets (`First 30s`, `First 1m`, `Last 30s`, `Full`), and automatic container duration normalization.
  - **Visual Playlist Panel**: `All`, `Range (From -> To)`, and `Pick Videos` checklist (with automatic playlist subfolder & numbering, plus `ignoreerrors` so deleted videos never abort the playlist).
  - **Sequential Multi-Link Queue Tab** (bulk paste, per-item settings, Retry Failed, mutual guard against conflicting single downloads).
  - **Persistent SQLite History Tab** (search, Open File, Open Folder, Reuse Link).
  - **Weekly Automatic & 1-Click Manual Engine Updater**: Updates `yt-dlp` & `yt-dlp-ejs` from PyPI with SHA-256 verification right inside frozen `OmniDL.exe` without rebuilding.
  - **Windows Ergonomics**: Custom supersampled icon, Desktop & Start Menu shortcuts, read-only `Save To` folder picker, full `Ctrl+A/C/V/X/Z` support with Arabic keyboard layouts, and automatic partial-file cleanup on Cancel.

---

## Quick Start

### Desktop App
Double-click **OmniDL** on your Desktop or Start Menu, or launch from terminal:
```powershell
python -m omnidl gui
```

### CLI & Interactive Wizard
```powershell
# Interactive wizard
python -m omnidl

# Direct downloads
python -m omnidl "https://www.youtube.com/watch?v=..."                    # Best compatible MP4
python -m omnidl "https://www.youtube.com/watch?v=..." -a                 # Audio only (MP3 + cover art)
python -m omnidl "https://open.spotify.com/track/..." -a --audio-bitrate 320
python -m omnidl "https://youtu.be/..." -q 1080p --subs                   # 1080p + embedded subtitles
python -m omnidl "https://youtu.be/..." --clip 00:30-01:45                # Exact clipped section
python -m omnidl "https://youtube.com/playlist?list=..." --playlist --playlist-items 1-5
python -m omnidl "https://www.instagram.com/reel/..." --cookies cookies.txt

# Utilities
python -m omnidl inspect "https://youtu.be/..."                           # Preview formats & sizes
python -m omnidl batch links.txt -a -o D:\Music                           # Batch download
python -m omnidl history --search "lecture"                               # Search SQLite history
python -m omnidl update                                                   # Update yt-dlp engine
python -m omnidl doctor                                                   # Environment diagnostics
```

---

## Architecture (`src/omnidl/`)
```text
src/omnidl/
├── engine.py              # Core probe, download, retry, fallback & batch orchestrator
├── media_processor.py     # FFmpeg audio conversion, clip normalization & WhatsApp MP4 verifier
├── format_selector.py     # yt-dlp format expressions & postprocessor pipeline builder
├── ffmpeg_resolver.py     # Deterministic FFmpeg/FFprobe discovery + process PATH exposure
├── spotify_resolver.py    # Spotify metadata resolver, YouTube audio matcher & Mutagen tagger
├── instagram_media.py     # Instagram single photo & carousel/album extractor (curl-cffi)
├── fallback_extractor.py  # Tier-2 HTML5 / OpenGraph / JSON-LD / direct-stream fallback
├── size_estimator.py      # Live pre-download size estimator (single video, audio, clip, playlist)
├── queue_manager.py       # Thread-safe sequential FIFO download queue
├── history.py             # Persistent SQLite download history store
├── updater.py             # Weekly/manual PyPI wheel overlay updater with SHA-256 verification
├── url_utils.py           # URL validation, platform & auto-mode detection, playlist ranges
├── errors.py              # Structured error classification with actionable remediation tips
├── config.py              # Persistent JSON user configuration
├── doctor.py              # System & dependency diagnostics
├── cli.py                 # Rich CLI & interactive terminal wizard
├── desktop_entry.py       # Frozen Windows GUI entry point
└── gui/                   # Modular CustomTkinter desktop GUI package
    ├── app.py             # Main window, Download tab, auto-updater & concurrency guard
    ├── clip_panel.py      # Visual Clip Section sliders, steppers & presets
    ├── playlist_panel.py  # Visual Playlist Mode (All / Range / Pick Videos)
    ├── queue_tab.py       # Sequential Queue tab UI
    ├── history_tab.py     # Searchable History tab UI
    └── helpers.py         # OS file opener, formatters & Arabic keyboard Ctrl shortcut fix
```

---

## Building the Standalone Windows App & Running Tests

```powershell
# Lint & run automated test suite (95 tests)
python -m ruff check .
python -m pytest -q

# Rebuild standalone dist/OmniDL/OmniDL.exe (with bundled FFmpeg, FFprobe & curl-cffi)
python build_desktop.py
```

---

## Privacy, Disclaimer & License
- **100% Local & Privacy-First**: No telemetry, no analytics, and no third-party servers. Optional cookies are only sent directly to the target site you request (treat exported `cookies.txt` files like passwords and delete them after use).
- **No DRM Bypass**: DRM-encrypted streams (Netflix, Disney+, Widevine-protected Spotify streams, etc.) are never decrypted or bypassed. Spotify URLs strictly perform public metadata lookup and match against publicly available audio on YouTube / YouTube Music.
- **Legal Disclaimer**: OmniDL is intended for **personal, educational, and archival use only** (such as downloading content you own, Creative Commons media, or content you have permission to save). Users are solely responsible for complying with applicable copyright laws and the Terms of Service of any website they access.
- **License**: Released under the [MIT License](LICENSE). Built on open-source projects including `yt-dlp`, `FFmpeg`, `CustomTkinter`, `mutagen`, and `curl-cffi`.
