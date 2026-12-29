"""Smart yt-dlp format selector and options pipeline builder."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .ffmpeg_resolver import FFmpegInfo
from .models import AudioFormat, DownloadMode, DownloadRequest
from .url_utils import parse_browser_cookie_spec

# Formats that cleanly support cover art embedding via FFmpeg/Mutagen
_THUMBNAIL_CAPABLE_AUDIO = frozenset(
    {AudioFormat.MP3, AudioFormat.M4A, AudioFormat.OPUS, AudioFormat.FLAC}
)

_SUBTITLE_LANG_RE = re.compile(r"^[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})*$")


@dataclass(frozen=True)
class SubtitlePlan:
    """Resolved subtitle selection matched against tracks actually available on a video."""

    selected_langs: list[str]
    safe_langs: list[str]  # Manual + native original auto-captions (no risky auto-translations)
    manual_only_langs: list[str]
    needs_auto_captions: bool
    skipped_langs: list[str]


def normalize_subtitle_langs(langs: Sequence[str] | str | None) -> list[str]:
    """Validate and deduplicate ISO subtitle language codes."""
    if langs is None:
        return ["en"]
    raw_items = [x.strip() for x in langs.split(",")] if isinstance(langs, str) else [str(x).strip() for x in langs]
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        if not item:
            continue
        if not _SUBTITLE_LANG_RE.fullmatch(item):
            raise ValueError(
                f"Invalid subtitle language code '{item}'. Use ISO codes like 'en', 'ar', 'fr', or 'pt-BR'."
            )
        norm = item.lower()
        if norm not in seen:
            seen.add(norm)
            cleaned.append(norm)
    return cleaned or ["en"]


def _match_lang_in_pool(
    requested: str, pool: Sequence[str], *, prefer_orig: bool = False
) -> str | None:
    req = requested.strip().lower()
    if not req or not pool:
        return None
    lower_map = {code.lower(): code for code in pool if code.lower() != "live_chat"}
    if prefer_orig and "-" not in req:
        orig = f"{req}-orig"
        if orig in lower_map:
            return lower_map[orig]
    if req in lower_map:
        return lower_map[req]
    # Base language (e.g. 'en', 'ar'): prefer '-orig' then shortest regional variant ('en-US', 'ar-EG')
    if "-" not in req:
        orig = f"{req}-orig"
        if orig in lower_map:
            return lower_map[orig]
        prefixed = sorted(
            (k for k in lower_map if k.startswith(f"{req}-")),
            key=lambda s: (len(s), s),
        )
        if prefixed:
            return lower_map[prefixed[0]]
    else:
        base = req.split("-", 1)[0]
        if base in lower_map:
            return lower_map[base]
    return None


def resolve_smart_subtitles(
    requested_langs: Sequence[str],
    manual_subtitles: Sequence[str],
    auto_subtitles: Sequence[str],
    *,
    allow_auto: bool = True,
) -> SubtitlePlan:
    """Match requested subtitle languages against tracks actually available on the media.

    Priority per requested language:
      1. Manual (human-authored) subtitles — highest quality, never rate-limited as translations.
      2. Original-language automatic captions (e.g. 'en-orig' or its base language).
      3. Auto-translated captions (marked separately so the engine can drop them if HTTP 429 occurs).
    """
    manual_pool = [c for c in manual_subtitles if str(c).lower() != "live_chat"]
    auto_pool = [c for c in auto_subtitles if str(c).lower() != "live_chat"]

    orig_bases: set[str] = set()
    for code in auto_pool:
        low = code.lower()
        if low.endswith("-orig"):
            orig_bases.add(low[:-5])
    # If YouTube lists -orig tracks, native auto-captions are those bases; otherwise treat all auto as native
    native_auto_pool = (
        [
            c
            for c in auto_pool
            if c.lower().endswith("-orig") or c.lower().split("-", 1)[0] in orig_bases
        ]
        if orig_bases
        else list(auto_pool)
    )

    manual_matched: list[str] = []
    native_auto_matched: list[str] = []
    translated_auto_matched: list[str] = []
    skipped: list[str] = []

    def _add_unique(target: list[str], code: str, seen_all: set[str]) -> None:
        key = code.lower()
        if key not in seen_all:
            seen_all.add(key)
            target.append(code)

    seen_codes: set[str] = set()
    for raw_req in requested_langs:
        req = str(raw_req).strip().lower()
        if not req:
            continue
        m_hit = _match_lang_in_pool(req, manual_pool)
        if m_hit is not None:
            _add_unique(manual_matched, m_hit, seen_codes)
            continue
        if allow_auto:
            nat_hit = _match_lang_in_pool(req, native_auto_pool, prefer_orig=True)
            if nat_hit is not None:
                _add_unique(native_auto_matched, nat_hit, seen_codes)
                continue
            tr_hit = _match_lang_in_pool(req, auto_pool)
            if tr_hit is not None:
                _add_unique(translated_auto_matched, tr_hit, seen_codes)
                continue
        skipped.append(req)

    safe_langs = manual_matched + native_auto_matched
    selected_langs = safe_langs + translated_auto_matched
    needs_auto = bool(native_auto_matched or translated_auto_matched)
    return SubtitlePlan(
        selected_langs=selected_langs,
        safe_langs=safe_langs,
        manual_only_langs=manual_matched,
        needs_auto_captions=needs_auto,
        skipped_langs=skipped,
    )


def parse_rate_limit(spec: str | None) -> int | None:
    """Convert a rate-limit string like '5M', '500K', or '1048576' to bytes/sec."""
    if not spec:
        return None
    cleaned = re.sub(r"(?:B/S|/S|B)$", "", spec.strip().upper())
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([KMG]?)", cleaned)
    if not match:
        raise ValueError(f"Invalid rate limit '{spec}'. Examples: '500K', '2M', '5.5M'.")
    amount = float(match.group(1))
    if amount <= 0:
        raise ValueError(f"Rate limit '{spec}' must be greater than 0. Examples: '500K', '2M'.")
    unit = match.group(2)
    multipliers = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3}
    return max(1, int(amount * multipliers[unit]))


def build_format_selector(request: DownloadRequest, *, has_ffmpeg: bool) -> str:
    """Build an optimal yt-dlp format expression for the request and environment."""
    if request.mode == DownloadMode.AUDIO:
        if request.audio_format == AudioFormat.M4A:
            return "bestaudio[ext=m4a]/bestaudio/best"
        if request.audio_format == AudioFormat.OPUS:
            return "bestaudio[acodec=opus]/bestaudio/best"
        return "bestaudio/best"

    max_h = request.quality.max_height

    if not has_ffmpeg:
        # Progressive single-file streams (video+audio already muxed)
        if max_h is None:
            return "best[ext=mp4]/best" if request.compat_mp4 else "best"
        if request.compat_mp4:
            return f"best[height<={max_h}][ext=mp4]/best[height<={max_h}]/best"
        return f"best[height<={max_h}]/best"

    # Full DASH/HLS separation + FFmpeg merge
    if max_h is None:
        if request.compat_mp4:
            # Allow >1080p (4K/1440p) streams on Best instead of silently capping to 1080p avc1,
            # while still preferring native H.264+AAC at <=1080p for fast WhatsApp compatibility.
            return (
                "bestvideo[height>1080]+bestaudio/"
                "bestvideo[vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
                "bestvideo[vcodec=h264]+bestaudio[acodec=aac]/"
                "best[vcodec^=avc1][acodec^=mp4a]/"
                "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
                "bestvideo+bestaudio/best"
            )
        return "bestvideo+bestaudio/best"

    if request.compat_mp4:
        if max_h > 1080:
            # YouTube has no H.264/avc1 above 1080p; do not cap 1440p/4K VP9/AV1 streams down to 1080p
            return (
                f"bestvideo[height<={max_h}]+bestaudio/"
                f"best[height<={max_h}]/best"
            )
        return (
            f"bestvideo[height<={max_h}][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
            f"bestvideo[height<={max_h}][vcodec=h264]+bestaudio[acodec=aac]/"
            f"best[height<={max_h}][vcodec^=avc1][acodec^=mp4a]/"
            f"bestvideo[height<={max_h}][ext=mp4]+bestaudio[ext=m4a]/"
            f"bestvideo[height<={max_h}]+bestaudio/"
            f"best[height<={max_h}]/best"
        )
    return f"bestvideo[height<={max_h}]+bestaudio/best[height<={max_h}]/best"


def _validate_filename_template(template: str) -> str:
    """Block path traversal ('..') and absolute paths in user-provided filename templates."""
    cleaned = template.strip()
    if not cleaned:
        raise ValueError("Filename template cannot be empty.")
    if (
        cleaned.startswith(("/", "\\"))
        or re.match(r"^[A-Za-z]:", cleaned)
        or Path(cleaned).is_absolute()
    ):
        raise ValueError("Filename template must be a relative path inside the output folder.")
    parts = Path(cleaned.replace("\\", "/")).parts
    if any(part == ".." for part in parts):
        raise ValueError("Filename template cannot contain parent directory traversal ('..').")
    return cleaned


def _clip_filename_tag(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}h{mins:02d}m{secs:02d}s"
    return f"{mins:02d}m{secs:02d}s"


def build_ytdlp_options(
    request: DownloadRequest,
    ffmpeg_info: FFmpegInfo,
    *,
    progress_hooks: list[Any] | None = None,
    postprocessor_hooks: list[Any] | None = None,
    post_hooks: list[Any] | None = None,
    logger: Any | None = None,
    impersonate_target: Any | None = None,
    staging_dir: Path | None = None,
) -> dict[str, Any]:
    """Construct a complete yt-dlp options dictionary."""
    has_ffmpeg = ffmpeg_info.available
    output_dir = Path(staging_dir) if staging_dir is not None else Path(request.output_dir).expanduser()
    output_dir.mkdir(parents=True, exist_ok=True)

    id_tag = " __oid_%(id)s__" if staging_dir is not None else ""
    quality_tag = "%(height& [{}p]|)s" if request.mode == DownloadMode.VIDEO else ""
    if request.filename_template:
        template = _validate_filename_template(request.filename_template)
    elif request.allow_playlist and request.playlist_subfolder:
        template = (
            f"%(playlist_title,playlist_id|Playlist).60B/"
            f"%(playlist_index,autonumber)02d - %(title).90B{id_tag}{quality_tag}.%(ext)s"
        )
    elif request.allow_playlist:
        template = f"%(playlist_index,autonumber)02d - %(title).95B{id_tag}{quality_tag}.%(ext)s"
    elif request.clip is not None:
        s_tag = _clip_filename_tag(request.clip.start)
        e_tag = _clip_filename_tag(request.clip.end)
        template = f"%(title).95B{id_tag}{quality_tag} ({s_tag}-{e_tag}).%(ext)s"
    else:
        template = f"%(title).110B{id_tag}{quality_tag}.%(ext)s"
    outtmpl = str(output_dir / template)

    opts: dict[str, Any] = {
        "format": build_format_selector(request, has_ffmpeg=has_ffmpeg),
        "outtmpl": outtmpl,
        "noplaylist": not request.allow_playlist,
        "yes_playlist": bool(request.allow_playlist),
        "continuedl": True,
        "retries": request.retries,
        "fragment_retries": request.retries,
        "concurrent_fragment_downloads": max(1, min(16, int(request.concurrent_fragments))),
        "windowsfilenames": True,
        "overwrites": True if staging_dir is not None else request.overwrite,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        # In playlists, skip deleted/private/unavailable entries instead of aborting the whole playlist
        "ignoreerrors": "only_download" if request.allow_playlist else False,
        "socket_timeout": 30,
    }

    if request.playlist_items:
        opts["playlist_items"] = request.playlist_items

    if ffmpeg_info.ytdlp_location:
        opts["ffmpeg_location"] = ffmpeg_info.ytdlp_location

    if request.cookies_from_browser:
        spec = parse_browser_cookie_spec(request.cookies_from_browser)
        if spec:
            opts["cookiesfrombrowser"] = spec
    elif request.cookies_file:
        opts["cookiefile"] = str(Path(request.cookies_file).expanduser())

    if request.proxy:
        opts["proxy"] = request.proxy

    rate = parse_rate_limit(request.rate_limit)
    if rate is not None:
        opts["ratelimit"] = rate

    if request.archive_file:
        archive_path = Path(request.archive_file).expanduser()
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        opts["download_archive"] = str(archive_path)

    if impersonate_target is not None:
        opts["impersonate"] = impersonate_target

    postprocessors: list[dict[str, Any]] = []

    if request.mode == DownloadMode.VIDEO:
        if has_ffmpeg and request.compat_mp4:
            opts["merge_output_format"] = "mp4"
        if request.subtitles:
            opts["writesubtitles"] = True
            opts["writeautomaticsub"] = bool(request.write_auto_subtitles)
            opts["subtitleslangs"] = request.subtitle_langs or ["en"]
            opts["subtitlesformat"] = "vtt/srt/ttml/best"
            opts["sleep_interval_subtitles"] = 2
    else:
        # Audio-only extraction runs before SponsorBlock / metadata / cover art
        if has_ffmpeg:
            codec = request.audio_format.value
            postprocessors.append(
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": codec,
                    "preferredquality": request.audio_bitrate,
                }
            )

    # In SponsorBlock 'remove' mode, embed subtitles BEFORE cutting sponsor segments so subtitle
    # timing stays aligned; in 'mark' mode, run SponsorBlock/ModifyChapters BEFORE FFmpegMetadata
    # so SponsorBlock chapter markers are written into the MP4/MKV file.
    if request.mode == DownloadMode.VIDEO and has_ffmpeg and request.subtitles and request.sponsorblock == "remove":
        postprocessors.append({"key": "FFmpegEmbedSubtitle"})

    if has_ffmpeg and request.sponsorblock in ("mark", "remove"):
        categories = ["sponsor", "selfpromo", "interaction", "intro", "outro"]
        postprocessors.append({"key": "SponsorBlock", "categories": categories})
        postprocessors.append(
            {
                "key": "ModifyChapters",
                "remove_sponsor_segments": set(categories)
                if request.sponsorblock == "remove"
                else set(),
            }
        )

    if request.mode == DownloadMode.VIDEO:
        if has_ffmpeg and request.subtitles and request.sponsorblock != "remove":
            postprocessors.append({"key": "FFmpegEmbedSubtitle"})
        if has_ffmpeg and (request.embed_metadata or request.sponsorblock == "mark"):
            postprocessors.append(
                {
                    "key": "FFmpegMetadata",
                    "add_metadata": bool(request.embed_metadata),
                    # Full-video chapters span the original duration and break clipped MP4 duration!
                    "add_chapters": (request.clip is None)
                    and (bool(request.embed_metadata) or request.sponsorblock == "mark"),
                }
            )
        # Note: intentionally do NOT run EmbedThumbnail on MP4 video files.
        # Adding an attached_pic MJPEG/PNG stream to MP4 breaks WhatsApp ("Unsupported")
        # and corrupts vertical Reel aspect ratios in Windows Media Player.
    else:
        if has_ffmpeg and (request.embed_metadata or request.sponsorblock == "mark"):
            postprocessors.append(
                {
                    "key": "FFmpegMetadata",
                    "add_metadata": bool(request.embed_metadata),
                    "add_chapters": (request.clip is None)
                    and (bool(request.embed_metadata) or request.sponsorblock == "mark"),
                }
            )
        if has_ffmpeg and request.embed_thumbnail and request.audio_format in _THUMBNAIL_CAPABLE_AUDIO:
            opts["writethumbnail"] = True
            postprocessors.append({"key": "EmbedThumbnail"})

    # Clipping / section download (applies to single media items, not multi-item playlists)
    if request.clip is not None and not request.allow_playlist:
        try:
            from yt_dlp.utils import download_range_func

            opts["download_ranges"] = download_range_func(
                None, [(request.clip.start, request.clip.end)]
            )
            if has_ffmpeg:
                opts["force_keyframes_at_cuts"] = True
        except ImportError:
            pass

    if postprocessors:
        opts["postprocessors"] = postprocessors
    if progress_hooks:
        opts["progress_hooks"] = progress_hooks
    if postprocessor_hooks:
        opts["postprocessor_hooks"] = postprocessor_hooks
    if post_hooks:
        opts["post_hooks"] = post_hooks
    if logger is not None:
        opts["logger"] = logger

    return opts
