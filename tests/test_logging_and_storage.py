"""Tests for privacy-redacted rotating logging, preflight storage checks, and atomic config."""

from __future__ import annotations

import logging
import shutil
from collections import namedtuple
from pathlib import Path

import pytest

from omnidl.config import UserConfig, load_config, save_config
from omnidl.engine import preflight_storage_check
from omnidl.errors import StorageError
from omnidl.logging_setup import configure_logging


def test_logging_redacts_tokens_and_cookie_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path))
    log_path = configure_logging(level=logging.INFO, force=True)

    logger = logging.getLogger("omnidl.test")
    logger.info("Using sessionid=SuperSecret123 and file C:\\Temp\\my_cookies.txt for request")

    for h in logging.getLogger("omnidl").handlers:
        h.flush()

    text = log_path.read_text(encoding="utf-8")
    assert "SuperSecret123" not in text
    assert "my_cookies.txt" not in text
    assert "[REDACTED]" in text


def test_preflight_storage_check_passes_and_detects_low_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_dir = tmp_path / "downloads"
    preflight_storage_check(out_dir, min_free_bytes=1024)
    assert out_dir.is_dir()

    Usage = namedtuple("Usage", ["total", "used", "free"])
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: Usage(1000, 999, 1))
    with pytest.raises(StorageError) as exc_info:
        preflight_storage_check(out_dir, min_free_bytes=50 * 1024 * 1024)
    assert exc_info.value.category == "disk_full"


def test_save_config_is_atomic_and_leaves_no_tmp_files(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg = UserConfig(output_dir=str(tmp_path / "media"), organize_by_platform=True)
    save_config(cfg, cfg_file)

    reloaded = load_config(cfg_file)
    assert reloaded.organize_by_platform is True
    tmp_leftovers = list(tmp_path.glob(".config_*.tmp"))
    assert tmp_leftovers == []
