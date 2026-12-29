"""Persistent user configuration for OmniDL."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from platformdirs import user_config_dir

from .models import AudioFormat, DownloadMode, ImageFormat, VideoQuality, default_downloads_dir

_LOGGER = logging.getLogger("omnidl.config")
_CONFIG_LOCK = threading.RLock()


def proxy_has_credentials(proxy: str | None) -> bool:
    """Return True if a proxy URL embeds a username or password."""
    if not proxy or not isinstance(proxy, str):
        return False
    try:
        parsed = urlparse(proxy.strip())
        return bool(parsed.username or parsed.password)
    except ValueError:
        return "@" in proxy


def _coerce_bool(val: Any, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off", ""):
            return False
    return default


def get_config_path() -> Path:
    override = os.environ.get("OMNIDL_CONFIG_DIR")
    base = Path(override) if override else Path(user_config_dir("omnidl", appauthor=False))
    return base / "config.json"


@dataclass
class UserConfig:
    output_dir: str = ""
    theme: str = "dark"
    palette: str = "indigo"
    organize_by_platform: bool = False
    default_mode: str = DownloadMode.VIDEO.value
    default_quality: str = VideoQuality.BEST.value
    short_video_best_quality: bool = True
    default_audio_format: str = AudioFormat.MP3.value
    default_audio_bitrate: str = "192"
    default_image_format: str = ImageFormat.ORIGINAL.value
    default_subtitles: bool = False
    default_subtitle_langs: list[str] = field(default_factory=lambda: ["en", "ar"])
    sponsorblock: str | None = None
    default_rate_limit: str | None = None
    default_proxy: str | None = None
    compat_mp4: bool = True
    cookies_from_browser: str | None = None
    concurrent_fragments: int = 4
    embed_thumbnail: bool = True
    embed_metadata: bool = True
    ffmpeg_location: str | None = None
    auto_update_engine: bool = False
    last_update_check_ts: float = 0.0
    check_app_updates: bool = True
    last_app_update_check_ts: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.output_dir, str) or not self.output_dir.strip():
            self.output_dir = str(default_downloads_dir())
        theme_clean = self.theme.strip().lower() if isinstance(self.theme, str) else ""
        self.theme = theme_clean if theme_clean in ("dark", "light") else "dark"
        # Graphite Indigo is OmniDL's single signature palette; normalize any legacy saved value
        self.palette = "indigo"

        try:
            self.default_mode = DownloadMode(str(self.default_mode).strip().lower()).value
        except ValueError:
            self.default_mode = DownloadMode.VIDEO.value

        try:
            self.default_quality = VideoQuality.parse(str(self.default_quality)).value
        except ValueError:
            self.default_quality = VideoQuality.BEST.value

        try:
            self.default_audio_format = AudioFormat.parse(str(self.default_audio_format)).value
        except ValueError:
            self.default_audio_format = AudioFormat.MP3.value

        try:
            self.default_image_format = ImageFormat.parse(str(self.default_image_format)).value
        except ValueError:
            self.default_image_format = ImageFormat.ORIGINAL.value

        self.organize_by_platform = _coerce_bool(self.organize_by_platform, False)
        self.short_video_best_quality = _coerce_bool(self.short_video_best_quality, True)
        self.default_subtitles = _coerce_bool(self.default_subtitles, False)
        self.compat_mp4 = _coerce_bool(self.compat_mp4, True)
        self.embed_thumbnail = _coerce_bool(self.embed_thumbnail, True)
        self.embed_metadata = _coerce_bool(self.embed_metadata, True)
        self.auto_update_engine = _coerce_bool(self.auto_update_engine, False)
        self.check_app_updates = _coerce_bool(self.check_app_updates, True)

        if self.default_proxy and proxy_has_credentials(self.default_proxy):
            _LOGGER.warning("Stripped credentials-bearing default_proxy from config for security.")
            self.default_proxy = None

        try:
            self.concurrent_fragments = max(1, min(16, int(self.concurrent_fragments)))
        except (TypeError, ValueError):
            self.concurrent_fragments = 4

        if isinstance(self.default_subtitle_langs, str):
            parsed_langs = [x.strip().lower() for x in self.default_subtitle_langs.split(",") if x.strip()]
            self.default_subtitle_langs = parsed_langs or ["en", "ar"]
        elif isinstance(self.default_subtitle_langs, list):
            parsed_langs = [str(x).strip().lower() for x in self.default_subtitle_langs if str(x).strip()]
            self.default_subtitle_langs = parsed_langs or ["en", "ar"]
        else:
            self.default_subtitle_langs = ["en", "ar"]

    @property
    def output_path(self) -> Path:
        return Path(self.output_dir).expanduser()


def _backup_corrupt_config(cfg_path: Path, reason: str) -> None:
    bak_path = cfg_path.with_suffix(cfg_path.suffix + ".bak")
    with contextlib.suppress(OSError):
        shutil.copy2(cfg_path, bak_path)
    _LOGGER.warning("Config file %s was invalid (%s); backed up to %s and loaded defaults.", cfg_path, reason, bak_path)


def load_config(path: Path | None = None) -> UserConfig:
    cfg_path = path or get_config_path()
    if not cfg_path.exists():
        return UserConfig()
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            _backup_corrupt_config(cfg_path, "root JSON is not an object")
            return UserConfig()
        valid_fields = {k: v for k, v in raw.items() if k in UserConfig.__dataclass_fields__}
        return UserConfig(**valid_fields)
    except Exception as exc:
        _backup_corrupt_config(cfg_path, str(exc))
        return UserConfig()


def save_config(config: UserConfig, path: Path | None = None) -> Path:
    """Atomically persist UserConfig to disk (safe against concurrent threads or crashes)."""
    cfg_path = path or get_config_path()
    payload = json.dumps(asdict(config), indent=2)
    with _CONFIG_LOCK:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".config_", suffix=".tmp", dir=str(cfg_path.parent)
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            for attempt in range(4):
                try:
                    tmp_path.replace(cfg_path)
                    break
                except PermissionError:
                    if attempt == 3:
                        raise
                    time.sleep(0.025 * (attempt + 1))
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    return cfg_path


def reset_config(path: Path | None = None) -> UserConfig:
    cfg = UserConfig()
    save_config(cfg, path=path)
    return cfg
