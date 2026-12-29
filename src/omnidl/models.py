"""Data models for OmniDL."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class DownloadMode(str, Enum):
    VIDEO = "video"
    AUDIO = "audio"
    IMAGE = "image"


class VideoQuality(str, Enum):
    BEST = "best"
    UHD_4K = "2160p"
    QHD_1440 = "1440p"
    FHD_1080 = "1080p"
    HD_720 = "720p"
    SD_480 = "480p"
    LOW_360 = "360p"

    @property
    def max_height(self) -> int | None:
        mapping = {
            VideoQuality.BEST: None,
            VideoQuality.UHD_4K: 2160,
            VideoQuality.QHD_1440: 1440,
            VideoQuality.FHD_1080: 1080,
            VideoQuality.HD_720: 720,
            VideoQuality.SD_480: 480,
            VideoQuality.LOW_360: 360,
        }
        return mapping[self]

    @classmethod
    def parse(cls, value: str) -> VideoQuality:
        cleaned = value.strip().lower()
        aliases = {
            "best": cls.BEST,
            "max": cls.BEST,
            "highest": cls.BEST,
            "4k": cls.UHD_4K,
            "2160": cls.UHD_4K,
            "2160p": cls.UHD_4K,
            "2k": cls.QHD_1440,
            "1440": cls.QHD_1440,
            "1440p": cls.QHD_1440,
            "1080": cls.FHD_1080,
            "1080p": cls.FHD_1080,
            "fhd": cls.FHD_1080,
            "720": cls.HD_720,
            "720p": cls.HD_720,
            "hd": cls.HD_720,
            "480": cls.SD_480,
            "480p": cls.SD_480,
            "sd": cls.SD_480,
            "360": cls.LOW_360,
            "360p": cls.LOW_360,
        }
        if cleaned not in aliases:
            valid = ", ".join(q.value for q in cls)
            raise ValueError(f"Unsupported video quality '{value}'. Choose from: {valid}")
        return aliases[cleaned]


class AudioFormat(str, Enum):
    MP3 = "mp3"
    M4A = "m4a"
    OPUS = "opus"
    FLAC = "flac"
    WAV = "wav"
    BEST = "best"

    @classmethod
    def parse(cls, value: str) -> AudioFormat:
        cleaned = value.strip().lower().lstrip(".")
        for item in cls:
            if item.value == cleaned:
                return item
        valid = ", ".join(f.value for f in cls)
        raise ValueError(f"Unsupported audio format '{value}'. Choose from: {valid}")


class ImageFormat(str, Enum):
    ORIGINAL = "original"
    JPG = "jpg"
    PNG = "png"
    WEBP = "webp"

    @classmethod
    def parse(cls, value: str) -> ImageFormat:
        cleaned = value.strip().lower().lstrip(".")
        aliases = {
            "original": cls.ORIGINAL,
            "orig": cls.ORIGINAL,
            "raw": cls.ORIGINAL,
            "best": cls.ORIGINAL,
            "jpg": cls.JPG,
            "jpeg": cls.JPG,
            "png": cls.PNG,
            "webp": cls.WEBP,
        }
        if cleaned not in aliases:
            valid = ", ".join(f.value for f in cls)
            raise ValueError(f"Unsupported image format '{value}'. Choose from: {valid}")
        return aliases[cleaned]


def parse_timestamp_to_seconds(token: str) -> float:
    token = token.strip()
    if not token:
        raise ValueError("Empty timestamp")
    if re.fullmatch(r"\d+(?:\.\d+)?", token):
        val = float(token)
        if not math.isfinite(val) or val < 0:
            raise ValueError(f"Invalid timestamp: '{token}'.")
        return val
    parts = token.split(":")
    if len(parts) == 2:
        minutes, seconds = parts
        if not (re.fullmatch(r"\d+", minutes) and re.fullmatch(r"\d+(?:\.\d+)?", seconds)):
            raise ValueError(f"Invalid timestamp format: '{token}'. Use SS, MM:SS, or HH:MM:SS.")
        sec_val = float(seconds)
        if not math.isfinite(sec_val) or sec_val >= 60:
            raise ValueError(f"Invalid seconds in timestamp '{token}': must be < 60.")
        return int(minutes) * 60 + sec_val
    if len(parts) == 3:
        hours, minutes, seconds = parts
        if not (
            re.fullmatch(r"\d+", hours)
            and re.fullmatch(r"\d+", minutes)
            and re.fullmatch(r"\d+(?:\.\d+)?", seconds)
        ):
            raise ValueError(f"Invalid timestamp format: '{token}'. Use SS, MM:SS, or HH:MM:SS.")
        min_val = int(minutes)
        sec_val = float(seconds)
        if min_val >= 60 or not math.isfinite(sec_val) or sec_val >= 60:
            raise ValueError(f"Invalid minutes/seconds in timestamp '{token}': must be < 60.")
        return int(hours) * 3600 + min_val * 60 + sec_val
    raise ValueError(f"Invalid timestamp format: '{token}'. Use SS, MM:SS, or HH:MM:SS.")


@dataclass(frozen=True)
class ClipRange:
    start: float
    end: float

    def __post_init__(self) -> None:
        if (
            not (math.isfinite(self.start) and math.isfinite(self.end))
            or self.start < 0
            or self.end <= self.start
        ):
            raise ValueError(
                f"Invalid clip range ({self.start}s to {self.end}s): end must be greater than start >= 0."
            )

    @classmethod
    def parse(cls, spec: str) -> ClipRange:
        if "-" not in spec:
            raise ValueError(
                f"Invalid clip range '{spec}'. Expected START-END such as '00:30-01:45' or '10-45'."
            )
        start_raw, end_raw = spec.split("-", 1)
        return cls(
            start=parse_timestamp_to_seconds(start_raw),
            end=parse_timestamp_to_seconds(end_raw),
        )


def default_downloads_dir() -> Path:
    downloads = Path.home() / "Downloads" / "OmniDL"
    return downloads


@dataclass
class DownloadRequest:
    url: str
    mode: DownloadMode = DownloadMode.VIDEO
    quality: VideoQuality = VideoQuality.BEST
    audio_format: AudioFormat = AudioFormat.MP3
    audio_bitrate: str = "192"
    image_format: ImageFormat = ImageFormat.ORIGINAL
    compat_mp4: bool = True
    output_dir: Path = field(default_factory=default_downloads_dir)
    organize_by_platform: bool = False
    filename_template: str | None = None
    allow_playlist: bool = False
    playlist_items: str | None = None
    playlist_subfolder: bool = True
    subtitles: bool = False
    subtitle_langs: list[str] = field(default_factory=lambda: ["en", "ar"])
    write_auto_subtitles: bool = True
    embed_thumbnail: bool = True
    embed_metadata: bool = True
    clip: ClipRange | None = None
    sponsorblock: str | None = None  # None | "mark" | "remove"
    cookies_from_browser: str | None = None
    cookies_file: Path | None = None
    auto_delete_cookies_file: bool = False
    proxy: str | None = None
    rate_limit: str | None = None
    archive_file: Path | None = None
    concurrent_fragments: int = 4
    retries: int = 5
    impersonate: bool = True
    allow_fallback_extractor: bool = True
    ffmpeg_location: str | None = None
    quiet: bool = False
    overwrite: bool = False


@dataclass
class FormatOption:
    format_id: str
    ext: str
    resolution: str
    height: int | None = None
    fps: float | None = None
    vcodec: str | None = None
    acodec: str | None = None
    abr: float | None = None
    vbr: float | None = None
    tbr: float | None = None
    filesize_bytes: int | None = None
    filesize_is_exact: bool = False
    protocol: str | None = None
    note: str = ""

    @property
    def is_audio_only(self) -> bool:
        return (self.vcodec in (None, "none")) and (self.acodec not in (None, "none"))

    @property
    def is_video(self) -> bool:
        return self.vcodec not in (None, "none")

    @property
    def is_video_only(self) -> bool:
        return self.is_video and (self.acodec in (None, "none"))


@dataclass
class PlaylistEntry:
    index: int
    title: str
    duration_seconds: float | None = None
    url: str | None = None


@dataclass
class MediaInfo:
    url: str
    title: str
    uploader: str | None = None
    platform: str = "Web"
    duration_seconds: float | None = None
    is_playlist: bool = False
    playlist_count: int | None = None
    playlist_entries: list[PlaylistEntry] = field(default_factory=list)
    sample_duration_seconds: float | None = None
    thumbnail_url: str | None = None
    webpage_url: str | None = None
    video_heights: list[int] = field(default_factory=list)
    formats: list[FormatOption] = field(default_factory=list)
    manual_subtitles: list[str] = field(default_factory=list)
    auto_subtitles: list[str] = field(default_factory=list)
    warning_note: str | None = None
    media_kind: str = "video"  # video | audio | image
    is_live: bool = False
    extractor: str = "unknown"


@dataclass
class ProgressEvent:
    status: str  # probing | downloading | postprocessing | finished | retrying | fallback | error
    percent: float | None = None
    downloaded_bytes: int | None = None
    total_bytes: int | None = None
    speed_bytes_per_sec: float | None = None
    eta_seconds: float | None = None
    filename: str | None = None
    message: str = ""
    item_index: int | None = None
    item_total: int | None = None


@dataclass
class DownloadResult:
    success: bool
    url: str
    mode: DownloadMode
    platform: str = "Web"
    title: str | None = None
    output_files: list[Path] = field(default_factory=list)
    extractor_used: str = "yt-dlp"
    elapsed_seconds: float = 0.0
    error_category: str | None = None
    error_message: str | None = None
    warning_message: str | None = None
    failed_items: list[str] = field(default_factory=list)
    suggestion: str | None = None
    skipped: bool = False


@dataclass
class BatchSummary:
    results: list[DownloadResult] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def succeeded(self) -> int:
        return sum(1 for r in self.results if r.success and not r.skipped)

    @property
    def skipped(self) -> int:
        return sum(1 for r in self.results if r.success and r.skipped)

    @property
    def failed(self) -> int:
        return sum(1 for r in self.results if not r.success)
