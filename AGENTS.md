# OmniDL Project Guidelines

## Privacy & Security
- **Synthetic Data Only**: Never put real user-provided URLs, usernames, handles, or media/playlist IDs into `tests/`, fixtures, examples, comments, or `README.md`. Always use 100% synthetic placeholders (e.g., `example_creator`, `SampleVid01`, `SamplePost12345`, `PLSampleList123`).
- **No Persistent Cookie Paths**: Do not save `cookies.txt` file paths in `UserConfig` across sessions; keep exported cookie selection per-session only so users are encouraged to delete `cookies.txt` after use.
- **No DRM Bypass**: Never decrypt or bypass DRM-protected streams. Spotify support strictly resolves public metadata and matches publicly available audio via YouTube / YouTube Music.

## Windows & Engineering Conventions
- **Subprocess Safety**: All `ffmpeg` / `ffprobe` subprocess calls must pass `stdin=subprocess.DEVNULL` and `creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)` so windowed `OmniDL.exe` and `pytest` never hit invalid stdio handles or flash console windows.
- **Respect Running Desktop App**: If `build_desktop.py` encounters a file lock because `OmniDL.exe` is open, ask the user to close it rather than killing their process silently.
- **Version Sync**: Keep `pyproject.toml` (`version`), `src/omnidl/__init__.py` (`__version__`), `src/omnidl/webui/static/index.html`, `installer/omnidl.iss`, and `CHANGELOG.md` in sync on every release.
- **Verification**: Always run `python -m ruff check .`, `python -m mypy src/omnidl`, and `python -m pytest -q` after edits before rebuilding `OmniDL.exe` or tagging a release.
- **Module-Aligned Tests**: Add new tests to the matching module test file (`tests/test_<module>.py`) rather than version-named grab-bag files.
