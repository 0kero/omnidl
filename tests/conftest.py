"""Shared Pytest isolation fixtures for OmniDL.

Prevents tests from touching the developer's real user config/data directories,
leaking sys.path overlay entries, or leaving global gallery-dl config/cookies behind.
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_omnidl_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Isolate config dir, data dir, sys.path, and gallery-dl global state per test."""
    monkeypatch.setenv("OMNIDL_CONFIG_DIR", str(tmp_path / "_omnidl_cfg"))
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "_omnidl_data"))
    saved_sys_path = list(sys.path)
    try:
        yield
    finally:
        # Remove any temporary engine_updates overlays pushed during tests
        sys.path[:] = saved_sys_path
        gdl = sys.modules.get("gallery_dl")
        if gdl is not None:
            with contextlib.suppress(Exception):
                gdl.config.clear()
            with contextlib.suppress(Exception):
                cache = getattr(getattr(gdl.extractor, "common", None), "CACHE_COOKIES", None)
                if isinstance(cache, dict):
                    cache.clear()
