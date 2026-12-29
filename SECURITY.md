# Security & Privacy Policy

## Privacy Architecture
OmniDL is designed to run **100% locally** on your machine:
- **Zero Telemetry:** No analytics, tracking pixels, crash-reporting servers, or remote logging.
- **Direct Connections Only:** Network requests go exclusively to the media platform you request (plus PyPI and GitHub Releases when checking for updates).
- **SSRF & Protocol Defense (`http_client.py`):** All internal HTTP/HTTPS requests use a hardened `OpenerDirector` without `FileHandler`, `FTPHandler`, or `DataHandler`, blocking `localhost`, private/loopback/link-local/CGNAT/multicast IP ranges (both before request and on every HTTP redirect), and stripping `Cookie`/`Authorization` headers on cross-origin redirects.
- **Strict Cookie & Credential Hygiene:**
  - Exported `cookies.txt` file paths and proxy credentials (`user:pass@`) are **never** persisted in `config.json` or `queue.db`.
  - Restored queue items that originally required `cookies.txt` or an authenticated proxy refuse to run unauthenticated until re-attached.
  - Gallery & image extraction (`gallery-dl`) clears process-wide cookie caches before every run and scopes `MozillaCookieJar` cookies strictly by domain.
  - WebUI `open_path` is strictly restricted to the configured download directory or files recorded in `HistoryStore`, rejects files when `is_folder=True`, blocks drive roots / OS system directories in `update_settings(output_dir)`, and refuses to execute `.exe`/script file types.
  - WebUI enforces a strict Content Security Policy (`connect-src 'none'`), `referrerpolicy="no-referrer"` on remote thumbnails, blocks `ffmpeg_location` mutation from JS, and allows `auto_delete_cookies_file` only for paths explicitly chosen via the native file dialog.
  - Use the optional **Auto-delete `cookies.txt` after download** (`--delete-cookies`) setting to permanently delete exported cookie files **only after 100% successful downloads**.
  - Rotating diagnostic logs (`%LOCALAPPDATA%\omnidl\logs\omnidl.log`) run through a privacy filter and formatter that redacts tokens, JSON-quoted secrets, session IDs, proxy credentials, and Windows/POSIX/UNC `cookies.txt` paths across both log messages and exception tracebacks.
- **Verified Engine & Runtime Downloads:** Self-updates for `yt-dlp`, exact-pinned `yt-dlp-ejs`, and `gallery-dl` enforce strict host allowlists (`pypi.org`, `files.pythonhosted.org`, `api.github.com`), SHA-256 verification, wheel top-level allowlists, and a 250 MiB zip-bomb extraction cap; bundled `Deno` downloads verify a pinned release version and SHA-256 checksum.
- **No DRM Bypass:** OmniDL never decrypts or circumvents DRM-protected streams.

## Verifying Windows Release Downloads
Every automated GitHub Release includes a `SHA256SUMS.txt` file. On Windows PowerShell, verify your download with:

```powershell
Get-FileHash .\OmniDL-v3.6.3-Setup.exe -Algorithm SHA256
Get-FileHash .\OmniDL-v3.6.3-Windows.zip -Algorithm SHA256
```

## Reporting a Vulnerability
If you discover a security vulnerability (such as path traversal, command injection, or credential leakage), please open a private security advisory on GitHub Security Advisories for `0kero/omnidl` rather than posting exploit details publicly. Never attach real `cookies.txt` files or private session tokens to any issue or log.
