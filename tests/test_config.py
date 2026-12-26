"""Tests for persistent configuration management."""

from __future__ import annotations

from pathlib import Path

from omnidl.config import UserConfig, load_config, reset_config, save_config


def test_config_save_load_and_reset(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"

    default_cfg = load_config(cfg_file)
    assert default_cfg.default_mode == "video"
    assert default_cfg.compat_mp4 is True

    custom = UserConfig(
        output_dir=str(tmp_path / "my_media"),
        default_mode="audio",
        default_quality="1080p",
        default_audio_format="flac",
        cookies_from_browser="edge",
    )
    save_config(custom, cfg_file)

    reloaded = load_config(cfg_file)
    assert reloaded.default_mode == "audio"
    assert reloaded.default_quality == "1080p"
    assert reloaded.default_audio_format == "flac"
    assert reloaded.cookies_from_browser == "edge"

    reset = reset_config(cfg_file)
    assert reset.default_mode == "video"
    assert reset.cookies_from_browser is None


def test_config_recovers_from_corrupt_json(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text("{corrupt json", encoding="utf-8")
    cfg = load_config(cfg_file)
    assert cfg.default_mode == "video"
