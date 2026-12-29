## Summary
<!-- Briefly describe what this PR changes and why. -->

## Checklist
- [ ] `python -m ruff check .` passes with zero errors
- [ ] `python -m mypy src/omnidl` passes with zero errors
- [ ] `python -m pytest --cov=omnidl --cov-fail-under=70 -q` passes
- [ ] New tests are placed in their corresponding module test file (`tests/test_<module>.py`) and use **100% synthetic placeholder data** (no real personal URLs, handles, or IDs)
- [ ] No `cookies.txt` paths, tokens, or proxy credentials are persisted or logged
- [ ] Updated `CHANGELOG.md` / `README.md` if user-facing behavior changed
