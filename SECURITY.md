# Security & Privacy Policy

## Privacy Architecture
OmniDL is designed to run **100% locally** on your machine:
- **Zero Telemetry:** No analytics, tracking pixels, crash-reporting servers, or remote logging.
- **Direct Connections Only:** Network requests go exclusively to the media platform you request (plus PyPI and GitHub Releases when checking for updates).
- **Strict Cookie Hygiene:**
  - Exported `cookies.txt` file paths are **never** saved in `config.json` or `queue.db`.
  - Gallery & image extraction (`gallery-dl`) uses domain-scoped `MozillaCookieJar` matching and never forwards session cookies to unrelated domains.
  - WebUI `open_path` is strictly restricted to the configured download directory or files recorded in `HistoryStore`, and refuses to execute `.exe`/script file types.
  - Use the optional **Auto-delete `cookies.txt` after download** (`--delete-cookies`) setting to permanently delete exported cookie files **only after successful downloads**.
  - Rotating diagnostic logs (`%LOCALAPPDATA%\omnidl\logs\omnidl.log`) run through a privacy filter and formatter that redacts tokens, session IDs, proxy credentials, and cookie file paths across both log messages and exception tracebacks.
- **Verified Engine Updates:** Self-updates for `yt-dlp`, `yt-dlp-ejs`, and `gallery-dl` verify SHA-256 checksums against PyPI metadata and block zip-slip archive paths before extraction.
- **No DRM Bypass:** OmniDL never decrypts or circumvents DRM-protected streams.

## Verifying Windows Release Downloads
Every automated GitHub Release includes a `SHA256SUMS.txt` file. On Windows PowerShell, verify your download with:

```powershell
Get-FileHash .\OmniDL-v3.5.0-Setup.exe -Algorithm SHA256
Get-FileHash .\OmniDL-v3.5.0-Windows.zip -Algorithm SHA256
```

## Reporting a Vulnerability
If you discover a security vulnerability (such as path traversal, command injection, or credential leakage), please open a private security advisory on GitHub Security Advisories for `0kero/omnidl` rather than posting exploit details publicly. Never attach real `cookies.txt` files or private session tokens to any issue or log.
