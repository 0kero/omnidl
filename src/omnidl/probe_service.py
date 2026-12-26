"""Media probing, metadata normalization, and yt-dlp helper utilities for OmniDL."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from .errors import OmniDLError, UnsupportedSiteError, classify_error
from .fallback_extractor import fetch_and_extract_fallback
from .instagram_media import (
    fetch_instagram_album,
    fetch_instagram_stories,
    is_instagram_post_url,
    is_instagram_story_url,
)
from .models import FormatOption, MediaInfo, PlaylistEntry
from .spotify_resolver import fetch_spotify_metadata, is_spotify_url
from .url_utils import detect_platform, normalize_url, to_canonical_playlist_url


class SilentYtdlpLogger:
    """Captures yt-dlp log lines without polluting stdout/stderr."""

    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.errors: list[str] = []

    def debug(self, msg: str) -> None:
        pass

    def info(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        self.warnings.append(msg)

    def error(self, msg: str) -> None:
        self.errors.append(msg)


def has_curl_cffi() -> bool:
    try:
        import curl_cffi  # noqa: F401

        return True
    except ImportError:
        return False


def get_impersonate_target() -> Any | None:
    if not has_curl_cffi():
        return None
    try:
        from yt_dlp.networking.impersonate import ImpersonateTarget

        return ImpersonateTarget.from_str("chrome")
    except Exception:
        return None


def should_retry_with_impersonation(err: OmniDLError) -> bool:
    return err.category in ("auth_required", "rate_limited", "network", "download_failed")


def should_try_fallback_extractor(err: OmniDLError) -> bool:
    return err.category in ("unsupported_site", "unavailable", "download_failed")


def extract_output_paths(info: Any) -> list[Path]:
    """Collect concrete output file paths from yt-dlp's info dictionary."""
    paths: list[Path] = []
    seen: set[str] = set()

    def _add(val: Any) -> None:
        if isinstance(val, str) and val:
            p = Path(val)
            key = str(p)
            if key not in seen and p.exists():
                seen.add(key)
                paths.append(p)

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        for dl in node.get("requested_downloads") or []:
            if isinstance(dl, dict):
                _add(dl.get("filepath") or dl.get("_filename"))
        _add(node.get("filepath") or node.get("_filename"))
        for entry in node.get("entries") or []:
            _walk(entry)

    _walk(info)
    return paths


def info_dict_to_media_info(url: str, info: dict[str, Any]) -> MediaInfo:
    platform = detect_platform(url)
    is_playlist = info.get("_type") in ("playlist", "multi_video") or "entries" in info
    entries = list(info.get("entries") or []) if is_playlist else []

    formats_out: list[FormatOption] = []
    heights: set[int] = set()

    for fmt in info.get("formats") or []:
        if not isinstance(fmt, dict):
            continue
        height = fmt.get("height")
        if isinstance(height, int) and height > 0 and fmt.get("vcodec") not in (None, "none"):
            heights.add(height)
        res = fmt.get("resolution") or (f"{height}p" if height else "audio only")
        exact_size = fmt.get("filesize")
        approx_size = fmt.get("filesize_approx")
        filesize = exact_size or approx_size
        formats_out.append(
            FormatOption(
                format_id=str(fmt.get("format_id", "")),
                ext=str(fmt.get("ext", "")),
                resolution=str(res),
                height=height if isinstance(height, int) else None,
                fps=fmt.get("fps"),
                vcodec=fmt.get("vcodec"),
                acodec=fmt.get("acodec"),
                abr=fmt.get("abr"),
                vbr=fmt.get("vbr"),
                tbr=fmt.get("tbr"),
                filesize_bytes=int(filesize) if isinstance(filesize, (int, float)) else None,
                filesize_is_exact=isinstance(exact_size, (int, float)) and exact_size > 0,
                note=str(fmt.get("format_note") or ""),
            )
        )

    playlist_entries: list[PlaylistEntry] = []
    if is_playlist:
        for idx, entry in enumerate(entries, start=1):
            if not isinstance(entry, dict):
                continue
            e_title = str(entry.get("title") or f"Item #{idx}").strip()
            e_dur = entry.get("duration")
            e_url = entry.get("webpage_url") or entry.get("url")
            playlist_entries.append(
                PlaylistEntry(
                    index=idx,
                    title=e_title,
                    duration_seconds=float(e_dur)
                    if isinstance(e_dur, (int, float)) and e_dur > 0
                    else None,
                    url=str(e_url) if isinstance(e_url, str) else None,
                )
            )

    total_pl_dur = (
        sum(e.duration_seconds for e in playlist_entries if e.duration_seconds)
        if is_playlist and playlist_entries
        else None
    )

    raw_manual_subs = info.get("subtitles") or {}
    manual_subs = sorted(
        str(k)
        for k in (raw_manual_subs.keys() if isinstance(raw_manual_subs, dict) else [])
        if str(k).lower() != "live_chat"
    )
    raw_auto_subs = info.get("automatic_captions") or {}
    auto_subs = sorted(
        str(k)
        for k in (raw_auto_subs.keys() if isinstance(raw_auto_subs, dict) else [])
        if str(k).lower() != "live_chat"
    )

    return MediaInfo(
        url=url,
        title=str(info.get("title") or "Untitled"),
        uploader=info.get("uploader") or info.get("channel") or info.get("creator"),
        platform=platform,
        duration_seconds=info.get("duration") or (total_pl_dur or None),
        is_playlist=is_playlist,
        playlist_count=len(playlist_entries) if is_playlist else None,
        playlist_entries=playlist_entries,
        thumbnail_url=info.get("thumbnail"),
        webpage_url=info.get("webpage_url") or url,
        video_heights=sorted(heights, reverse=True),
        formats=formats_out,
        manual_subtitles=manual_subs,
        auto_subtitles=auto_subs,
        is_live=bool(info.get("is_live")),
        extractor=str(info.get("extractor_key") or info.get("extractor") or "yt-dlp"),
    )


def probe_media(
    raw_url: str,
    *,
    import_ytdlp_fn: Callable[[], Any],
    cookies_from_browser: str | None = None,
    cookies_file: Path | None = None,
    proxy: str | None = None,
    allow_playlist: bool = False,
    allow_fallback: bool = True,
    fetch_spotify_fn: Callable[..., Any] = fetch_spotify_metadata,
    fetch_instagram_fn: Callable[..., Any] = fetch_instagram_album,
    fetch_fallback_fn: Callable[..., Any] = fetch_and_extract_fallback,
) -> MediaInfo:
    """Inspect a URL and return metadata & available formats without downloading."""
    url = normalize_url(raw_url)
    if is_spotify_url(url):
        try:
            collection = fetch_spotify_fn(url, proxy=proxy)
            dur = (
                collection.tracks[0].duration_seconds
                if len(collection.tracks) == 1
                else sum(t.duration_seconds or 0.0 for t in collection.tracks) or None
            )
            pl_entries = [
                PlaylistEntry(
                    index=idx,
                    title=t.display_name,
                    duration_seconds=t.duration_seconds,
                )
                for idx, t in enumerate(collection.tracks, start=1)
            ]
            return MediaInfo(
                url=url,
                title=collection.title,
                uploader=collection.creator,
                platform="Spotify",
                duration_seconds=dur,
                is_playlist=collection.is_collection,
                playlist_count=len(collection.tracks) if collection.is_collection else None,
                playlist_entries=pl_entries if collection.is_collection else [],
                thumbnail_url=collection.cover_url,
                webpage_url=url,
                warning_note=collection.truncated_limit_note,
                extractor="omnidl-spotify",
            )
        except Exception as exc:
            raise classify_error(exc) from exc

    probe_url = to_canonical_playlist_url(url) if allow_playlist else url
    yt_dlp = import_ytdlp_fn()
    logger = SilentYtdlpLogger()

    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": not allow_playlist,
        "yes_playlist": bool(allow_playlist),
        "extract_flat": "in_playlist",
        "ignoreerrors": "only_download" if allow_playlist else False,
        "socket_timeout": 25,
        "logger": logger,
    }
    if cookies_from_browser:
        opts["cookiesfrombrowser"] = (cookies_from_browser.strip().lower(),)
    elif cookies_file:
        opts["cookiefile"] = str(Path(cookies_file).expanduser())
    if proxy:
        opts["proxy"] = proxy

    def _maybe_sample_playlist(media: MediaInfo, active_opts: dict[str, Any]) -> MediaInfo:
        if media.is_playlist and media.playlist_entries and not media.formats:
            first_url = next((e.url for e in media.playlist_entries if e.url), None)
            if first_url:
                sample_opts = {
                    **active_opts,
                    "noplaylist": True,
                    "yes_playlist": False,
                    "extract_flat": False,
                    "socket_timeout": 12,
                }
                try:
                    with yt_dlp.YoutubeDL(sample_opts) as sydl:
                        sample_info = sydl.extract_info(first_url, download=False)
                    if isinstance(sample_info, dict):
                        sample_media = info_dict_to_media_info(first_url, sample_info)
                        media.formats = sample_media.formats
                        media.video_heights = sample_media.video_heights
                        media.sample_duration_seconds = sample_media.duration_seconds
                        media.manual_subtitles = sample_media.manual_subtitles
                        media.auto_subtitles = sample_media.auto_subtitles
                except Exception:
                    pass
        return media

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(probe_url, download=False)
        if not info:
            raise UnsupportedSiteError("No media metadata returned for this URL.")
        return _maybe_sample_playlist(info_dict_to_media_info(url, info), opts)
    except Exception as exc:
        classified = classify_error(exc)

        # Retry with browser TLS impersonation if helpful (preserving canonical playlist URL + sampling)
        impersonate_target = get_impersonate_target()
        if impersonate_target is not None and should_retry_with_impersonation(classified):
            try:
                opts["impersonate"] = impersonate_target
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(probe_url, download=False)
                if info:
                    return _maybe_sample_playlist(info_dict_to_media_info(url, info), opts)
            except Exception:
                pass

        # Tier-2a Instagram Stories fallback (supports both video and photo stories via web API)
        if allow_fallback and is_instagram_story_url(url):
            story_col = fetch_instagram_stories(
                url,
                cookies_file=cookies_file,
                cookies_from_browser=cookies_from_browser,
                proxy=proxy,
            )
            if story_col and story_col.items:
                count = len(story_col.items)
                entries = [
                    PlaylistEntry(
                        index=idx,
                        title=f"{story_col.title} #{idx} ({'Video' if it.is_video else 'Photo'})",
                        duration_seconds=it.duration_seconds,
                    )
                    for idx, it in enumerate(story_col.items, start=1)
                ]
                total_dur = sum(it.duration_seconds or 0.0 for it in story_col.items) or None
                return MediaInfo(
                    url=url,
                    title=story_col.title,
                    uploader=story_col.username,
                    platform="Instagram",
                    duration_seconds=total_dur,
                    is_playlist=count > 1,
                    playlist_count=count if count > 1 else None,
                    playlist_entries=entries if count > 1 else [],
                    thumbnail_url=story_col.cover_url,
                    webpage_url=url,
                    extractor="omnidl-instagram-story",
                )

        # Tier-2b Instagram photo/album probe fallback
        if allow_fallback and is_instagram_post_url(url):
            try:
                ig_kwargs: dict[str, Any] = {"cookies_file": cookies_file, "proxy": proxy}
                if cookies_from_browser:
                    ig_kwargs["cookies_from_browser"] = cookies_from_browser
                album = fetch_instagram_fn(url, **ig_kwargs)
                if album and album.image_urls:
                    count = len(album.image_urls)
                    entries = [
                        PlaylistEntry(index=i, title=f"{album.title} — Photo #{i}")
                        for i in range(1, count + 1)
                    ]
                    return MediaInfo(
                        url=url,
                        title=album.title,
                        platform="Instagram",
                        is_playlist=count > 1,
                        playlist_count=count if count > 1 else None,
                        playlist_entries=entries if count > 1 else [],
                        thumbnail_url=album.image_urls[0],
                        webpage_url=url,
                        extractor="omnidl-instagram-photo",
                    )
            except Exception:
                pass

        # Tier-2b generic HTML fallback probe
        if allow_fallback and should_try_fallback_extractor(classified):
            try:
                fb = fetch_fallback_fn(url, proxy=proxy)
                if fb.candidates:
                    return MediaInfo(
                        url=url,
                        title=fb.title,
                        platform=detect_platform(url),
                        thumbnail_url=fb.thumbnail_url,
                        webpage_url=url,
                        extractor="omnidl-fallback",
                    )
            except Exception:
                pass

        raise classified from exc
