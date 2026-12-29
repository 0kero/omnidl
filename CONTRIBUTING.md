# Contributing to OmniDL

Thank you for your interest in contributing to **OmniDL**!

## Local Development Setup

```powershell
git clone https://github.com/0kero/omnidl.git
cd omnidl
python -m pip install -e ".[dev,gui,build]"
python -m omnidl doctor --bootstrap-ffmpeg
```

## Quality Checks (Required Before Submitting a PR)

```powershell
# 1. Lint with Ruff (must exit with 0 warnings/errors)
python -m ruff check .

# 2. Static type check with mypy (must exit with 0 errors)
python -m mypy src/omnidl

# 3. Run automated tests with coverage
python -m pytest --cov=omnidl --cov-report=term-missing -q
```

## Engineering Guidelines
1. **Synthetic Test Data Only & Module-Aligned Tests:** Never commit real personal URLs, account handles, usernames, or post/video/playlist IDs in tests, fixtures, comments, or documentation. Always use synthetic placeholders (`example_creator`, `SampleVid01`, `SamplePost12345`, `PLSampleList123`, `https://example.com/...`), and place new unit tests in the matching module test file (`tests/test_<module>.py`).
2. **Never Persist Secrets:** Do not store `cookies.txt` paths or credentials in `UserConfig`, SQLite databases, or log output.
3. **Subprocess Hygiene (Windows):** Every `ffmpeg` / `ffprobe` subprocess call must pass `stdin=subprocess.DEVNULL` and `creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)`.
4. **Keep Core UI-Agnostic:** Business logic belongs in `src/omnidl/` (and exposed via `OmniDLService`), never coupled directly to Edge WebView2 or any specific GUI toolkit.
5. **Respect DRM:** Pull requests attempting to decrypt or bypass DRM-protected streams will not be accepted.
