"""Core OmniDL download engine — decoupled from CLI and GUI."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from .errors import (
    DownloadCancelledError,
    MissingDependencyError,
    OmniDLError,
    UnsupportedSiteError,
    classify_error,
)
from .fallback_extractor import download_direct_stream, fetch_and_extract_fallback
from .ffmpeg_resolver import FFmpegInfo, ensure_ffmpeg_on_path, resolve_ffmpeg
from .format_selector import build_ytdlp_options
from .history import HistoryStore
from .instagram_media import (
    download_instagram_album,
    fetch_instagram_album,
    is_instagram_post_url,
)
from .media_processor import (
    convert_to_audio,
    ensure_whatsapp_compatible_mp4,
    normalize_clipped_container,
    run_cancellable_ffmpeg,
)
from .models import (
    AudioFormat,
    BatchSummary,
    DownloadMode,
    DownloadRequest,
    DownloadResult,
    FormatOption,
    MediaInfo,
    PlaylistEntry,
    ProgressEvent,
)
from .spotify_resolver import (
    _download_cover_bytes,
    apply_spotify_tags,
    fetch_spotify_metadata,
    is_spotify_url,
    select_best_youtube_url,
)
from .updater import activate_engine_overlay
from .url_utils import (
    detect_platform,
    has_playlist_context,
    normalize_url,
    parse_playlist_items,
    sanitize_filename,
    to_canonical_playlist_url,
)


class _SilentYtdlpLogger:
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


def _has_curl_cffi() -> bool:
    try:
        import curl_cffi  # noqa: F401

        return True
    except ImportError:
        return False


def _get_impersonate_target() -> Any | None:
    if not _has_curl_cffi():
        return None
    try:
        from yt_dlp.networking.impersonate import ImpersonateTarget

        return ImpersonateTarget.from_str("chrome")
    except Exception:
        return None


def _should_retry_with_impersonation(err: OmniDLError) -> bool:
    return err.category in ("auth_required", "rate_limited", "network", "download_failed")


def _should_try_fallback_extractor(err: OmniDLError) -> bool:
    return err.category in ("unsupported_site", "unavailable", "download_failed")


def _extract_output_paths(info: Any) -> list[Path]:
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


def _info_dict_to_media_info(url: str, info: dict[str, Any]) -> MediaInfo:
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
                    duration_seconds=float(e_dur) if isinstance(e_dur, (int, float)) and e_dur > 0 else None,
                    url=str(e_url) if isinstance(e_url, str) else None,
                )
            )

    total_pl_dur = (
        sum(e.duration_seconds for e in playlist_entries if e.duration_seconds)
        if is_playlist and playlist_entries
        else None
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
        is_live=bool(info.get("is_live")),
        extractor=str(info.get("extractor_key") or info.get("extractor") or "yt-dlp"),
    )


class DownloadEngine:
    """Universal media probe and download orchestrator."""

    def __init__(
        self,
        *,
        ffmpeg_location: str | Path | None = None,
        auto_fetch_ffmpeg: bool = True,
        history_store: HistoryStore | None = None,
        record_history: bool = True,
    ) -> None:
        self._custom_ffmpeg = ffmpeg_location
        self._auto_fetch_ffmpeg = auto_fetch_ffmpeg
        self._cached_ffmpeg: FFmpegInfo | None = None
        self._record_history = record_history
        self._history_store = history_store

    def _save_history(self, request: DownloadRequest, result: DownloadResult) -> None:
        if not self._record_history:
            return
        try:
            if self._history_store is None:
                self._history_store = HistoryStore()
            self._history_store.record(request, result)
        except Exception:
            pass

    def get_ffmpeg_info(
        self,
        override: str | Path | None = None,
        *,
        auto_fetch: bool | None = None,
    ) -> FFmpegInfo:
        if override:
            info = resolve_ffmpeg(override, auto_fetch=False)
            ensure_ffmpeg_on_path(info)
            return info
        if self._cached_ffmpeg is None or (auto_fetch and not self._cached_ffmpeg.available):
            should_fetch = self._auto_fetch_ffmpeg if auto_fetch is None else auto_fetch
            self._cached_ffmpeg = resolve_ffmpeg(self._custom_ffmpeg, auto_fetch=should_fetch)
        ensure_ffmpeg_on_path(self._cached_ffmpeg)
        return self._cached_ffmpeg

    def probe(
        self,
        raw_url: str,
        *,
        cookies_from_browser: str | None = None,
        cookies_file: Path | None = None,
        proxy: str | None = None,
        allow_playlist: bool = False,
        allow_fallback: bool = True,
    ) -> MediaInfo:
        """Inspect a URL and return metadata & available formats without downloading."""
        url = normalize_url(raw_url)
        if is_spotify_url(url):
            try:
                collection = fetch_spotify_metadata(url, proxy=proxy)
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
                    extractor="omnidl-spotify",
                )
            except Exception as exc:
                raise classify_error(exc) from exc

        probe_url = to_canonical_playlist_url(url) if allow_playlist else url
        yt_dlp = self._import_ytdlp()
        logger = _SilentYtdlpLogger()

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

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(probe_url, download=False)
            if not info:
                raise UnsupportedSiteError("No media metadata returned for this URL.")
            media = _info_dict_to_media_info(url, info)
            # For playlists, sample the first entry's formats so GUI shows real resolutions & accurate total size
            if media.is_playlist and media.playlist_entries and not media.formats:
                first_url = next((e.url for e in media.playlist_entries if e.url), None)
                if first_url:
                    sample_opts = {
                        **opts,
                        "noplaylist": True,
                        "yes_playlist": False,
                        "extract_flat": False,
                        "socket_timeout": 12,
                    }
                    try:
                        with yt_dlp.YoutubeDL(sample_opts) as sydl:
                            sample_info = sydl.extract_info(first_url, download=False)
                        if isinstance(sample_info, dict):
                            sample_media = _info_dict_to_media_info(first_url, sample_info)
                            media.formats = sample_media.formats
                            media.video_heights = sample_media.video_heights
                            media.sample_duration_seconds = sample_media.duration_seconds
                    except Exception:
                        pass
            return media
        except Exception as exc:
            classified = classify_error(exc)

            # Retry with browser TLS impersonation if helpful
            impersonate_target = _get_impersonate_target()
            if impersonate_target is not None and _should_retry_with_impersonation(classified):
                try:
                    opts["impersonate"] = impersonate_target
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        info = ydl.extract_info(url, download=False)
                    if info:
                        return _info_dict_to_media_info(url, info)
                except Exception:
                    pass

            # Tier-2a Instagram photo/album probe fallback
            if allow_fallback and is_instagram_post_url(url):
                try:
                    album = fetch_instagram_album(url, cookies_file=cookies_file, proxy=proxy)
                    if album and album.image_urls:
                        count = len(album.image_urls)
                        return MediaInfo(
                            url=url,
                            title=album.title,
                            platform="Instagram",
                            is_playlist=count > 1,
                            playlist_count=count if count > 1 else None,
                            thumbnail_url=album.image_urls[0],
                            webpage_url=url,
                            extractor="omnidl-instagram-photo",
                        )
                except Exception:
                    pass

            # Tier-2b generic HTML fallback probe
            if allow_fallback and _should_try_fallback_extractor(classified):
                try:
                    fb = fetch_and_extract_fallback(url, proxy=proxy)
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

    def download(
        self,
        request: DownloadRequest,
        *,
        on_progress: Callable[[ProgressEvent], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> DownloadResult:
        """Download video or extract audio for a single URL with resilient fallbacks."""
        started = time.monotonic()

        def _emit(event: ProgressEvent) -> None:
            if on_progress is not None:
                on_progress(event)

        try:
            url = normalize_url(request.url)
        except OmniDLError as exc:
            return DownloadResult(
                success=False,
                url=request.url,
                mode=request.mode,
                elapsed_seconds=time.monotonic() - started,
                error_category=exc.category,
                error_message=str(exc),
                suggestion=exc.suggestion,
            )

        platform = detect_platform(url)

        if cancel_event is not None and cancel_event.is_set():
            return DownloadResult(
                success=False,
                url=url,
                mode=request.mode,
                platform=platform,
                elapsed_seconds=time.monotonic() - started,
                error_category="cancelled",
                error_message="Download cancelled before starting.",
            )

        try:
            yt_dlp = self._import_ytdlp()
        except MissingDependencyError as exc:
            return DownloadResult(
                success=False,
                url=url,
                mode=request.mode,
                platform=platform,
                elapsed_seconds=time.monotonic() - started,
                error_category=exc.category,
                error_message=str(exc),
                suggestion=exc.suggestion,
            )

        ffmpeg_info = self.get_ffmpeg_info(request.ffmpeg_location)

        if (
            request.mode == DownloadMode.AUDIO
            and not ffmpeg_info.available
            and request.audio_format != AudioFormat.BEST
        ):
            _emit(
                ProgressEvent(
                    status="retrying",
                    message="FFmpeg not found; attempting to download native audio stream.",
                )
            )

        _emit(ProgressEvent(status="probing", message=f"Analyzing {platform} link..."))

        def _finish(res: DownloadResult) -> DownloadResult:
            self._save_history(request, res)
            return res

        # Dedicated Spotify Track/Album/Playlist pipeline (metadata -> YouTube Audio -> Mutagen tags)
        if is_spotify_url(url):
            sp_res = self._run_spotify_download(
                yt_dlp=yt_dlp,
                url=url,
                request=request,
                ffmpeg_info=ffmpeg_info,
                on_progress=_emit,
                cancel_event=cancel_event,
                started=started,
            )
            return _finish(sp_res)

        # Tier-1 attempt: standard yt-dlp
        result_or_error = self._run_ytdlp_download(
            yt_dlp=yt_dlp,
            url=url,
            request=request,
            ffmpeg_info=ffmpeg_info,
            on_progress=_emit,
            cancel_event=cancel_event,
            impersonate_target=None,
            platform=platform,
            started=started,
        )
        if isinstance(result_or_error, DownloadResult):
            return _finish(result_or_error)

        primary_error = result_or_error
        if isinstance(primary_error, DownloadCancelledError):
            return _finish(self._failure_result(url, request, platform, started, primary_error))

        # Tier-1b retry: browser TLS impersonation (curl_cffi)
        if request.impersonate and _should_retry_with_impersonation(primary_error):
            target = _get_impersonate_target()
            if target is not None:
                _emit(
                    ProgressEvent(
                        status="retrying",
                        message="Retrying with browser TLS impersonation...",
                    )
                )
                retry_out = self._run_ytdlp_download(
                    yt_dlp=yt_dlp,
                    url=url,
                    request=request,
                    ffmpeg_info=ffmpeg_info,
                    on_progress=_emit,
                    cancel_event=cancel_event,
                    impersonate_target=target,
                    platform=platform,
                    started=started,
                )
                if isinstance(retry_out, DownloadResult):
                    return _finish(retry_out)
                if isinstance(retry_out, DownloadCancelledError):
                    return _finish(self._failure_result(url, request, platform, started, retry_out))
                primary_error = retry_out

        # Tier-2a fallback: Instagram photo / album extractor
        if (
            request.allow_fallback_extractor
            and request.mode != DownloadMode.AUDIO
            and is_instagram_post_url(url)
            and primary_error.category
            in ("unavailable", "unsupported_site", "download_failed", "auth_required")
        ):
            _emit(
                ProgressEvent(
                    status="fallback",
                    message="No video stream found; checking Instagram post for photos/album...",
                )
            )
            ig_result = self._run_instagram_photo_fallback(
                url=url,
                request=request,
                on_progress=_emit,
                cancel_event=cancel_event,
                platform=platform,
                started=started,
            )
            if ig_result is not None:
                return _finish(ig_result)

        # Tier-2b fallback: HTML5 / OpenGraph / JSON-LD / Direct stream extraction
        if request.allow_fallback_extractor and _should_try_fallback_extractor(primary_error):
            _emit(
                ProgressEvent(
                    status="fallback",
                    message="Primary extractor unsupported; scanning webpage for embedded media...",
                )
            )
            fallback_result = self._run_fallback_download(
                yt_dlp=yt_dlp,
                url=url,
                request=request,
                ffmpeg_info=ffmpeg_info,
                on_progress=_emit,
                cancel_event=cancel_event,
                platform=platform,
                started=started,
            )
            if fallback_result is not None:
                return _finish(fallback_result)

        _emit(ProgressEvent(status="error", message=str(primary_error)))
        return _finish(self._failure_result(url, request, platform, started, primary_error))

    def download_batch(
        self,
        urls: Sequence[str],
        template_request: DownloadRequest,
        *,
        on_progress: Callable[[ProgressEvent], None] | None = None,
        on_item_complete: Callable[[int, int, DownloadResult], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> BatchSummary:
        """Download multiple URLs sequentially with isolated error handling."""
        summary = BatchSummary()
        total = len(urls)

        for idx, raw_url in enumerate(urls, start=1):
            if cancel_event is not None and cancel_event.is_set():
                break

            item_req = replace(template_request, url=raw_url)

            def _wrapped_progress(
                ev: ProgressEvent,
                _idx: int = idx,
                _total: int = total,
            ) -> None:
                ev.item_index = _idx
                ev.item_total = _total
                if on_progress is not None:
                    on_progress(ev)

            res = self.download(
                item_req,
                on_progress=_wrapped_progress,
                cancel_event=cancel_event,
            )
            summary.results.append(res)
            if on_item_complete is not None:
                on_item_complete(idx, total, res)

        return summary

    def _import_ytdlp(self) -> Any:
        activate_engine_overlay()
        try:
            import yt_dlp

            return yt_dlp
        except ImportError as exc:
            raise MissingDependencyError(
                "yt-dlp is not installed.",
                suggestion="Install it with: pip install 'yt-dlp[default]'",
                original_error=exc,
            ) from exc

    def _run_instagram_photo_fallback(
        self,
        *,
        url: str,
        request: DownloadRequest,
        on_progress: Callable[[ProgressEvent], None],
        cancel_event: threading.Event | None,
        platform: str,
        started: float,
    ) -> DownloadResult | None:
        try:
            album = fetch_instagram_album(
                url,
                cookies_file=request.cookies_file,
                proxy=request.proxy,
            )
            if not album or not album.image_urls:
                return None
            saved = download_instagram_album(
                album,
                Path(request.output_dir).expanduser(),
                cookies_file=request.cookies_file,
                proxy=request.proxy,
                on_progress=on_progress,
                cancel_event=cancel_event,
            )
            if not saved:
                return None
            on_progress(
                ProgressEvent(
                    status="finished",
                    percent=100.0,
                    filename=saved[0].name,
                    message=f"Saved {len(saved)} Instagram photo(s).",
                )
            )
            return DownloadResult(
                success=True,
                url=url,
                mode=DownloadMode.IMAGE,
                platform=platform,
                title=album.title,
                output_files=saved,
                extractor_used="omnidl-instagram-photo",
                elapsed_seconds=time.monotonic() - started,
            )
        except DownloadCancelledError as exc:
            return self._failure_result(url, request, platform, started, exc)
        except Exception:
            return None

    def _run_spotify_download(
        self,
        *,
        yt_dlp: Any,
        url: str,
        request: DownloadRequest,
        ffmpeg_info: FFmpegInfo,
        on_progress: Callable[[ProgressEvent], None],
        cancel_event: threading.Event | None,
        started: float,
    ) -> DownloadResult:
        try:
            on_progress(ProgressEvent(status="probing", message="Reading Spotify metadata..."))
            collection = fetch_spotify_metadata(url, proxy=request.proxy)
        except Exception as exc:
            err = classify_error(exc)
            return self._failure_result(url, request, "Spotify", started, err)

        tracks = list(collection.tracks)
        if collection.is_collection and request.playlist_items:
            try:
                selected_idx = parse_playlist_items(request.playlist_items, max_items=len(tracks))
                tracks = [tracks[i - 1] for i in selected_idx if 1 <= i <= len(tracks)]
            except ValueError as exc:
                return DownloadResult(
                    success=False,
                    url=url,
                    mode=DownloadMode.AUDIO,
                    platform="Spotify",
                    elapsed_seconds=time.monotonic() - started,
                    error_category="invalid_range",
                    error_message=str(exc),
                )

        if not tracks:
            return DownloadResult(
                success=False,
                url=url,
                mode=DownloadMode.AUDIO,
                platform="Spotify",
                elapsed_seconds=time.monotonic() - started,
                error_category="unavailable",
                error_message="No Spotify tracks matched the selected range.",
            )

        base_out = Path(request.output_dir).expanduser()
        target_dir = (
            base_out / sanitize_filename(collection.title, max_length=100)
            if collection.is_collection and request.playlist_subfolder and len(tracks) > 1
            else base_out
        )
        target_dir.mkdir(parents=True, exist_ok=True)

        cover_cache: dict[str, bytes | None] = {}
        saved_files: list[Path] = []
        last_download_error: OmniDLError | None = None
        total_tracks = len(tracks)

        search_opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": "in_playlist",
            "socket_timeout": 20,
            "logger": _SilentYtdlpLogger(),
        }
        if request.proxy:
            search_opts["proxy"] = request.proxy

        for idx, track in enumerate(tracks, start=1):
            if cancel_event is not None and cancel_event.is_set():
                return self._failure_result(
                    url,
                    request,
                    "Spotify",
                    started,
                    DownloadCancelledError("Download cancelled by user."),
                )

            prefix = f"[{idx}/{total_tracks}] " if total_tracks > 1 else ""
            on_progress(
                ProgressEvent(
                    status="probing",
                    percent=((idx - 1) / total_tracks) * 100.0,
                    message=f"{prefix}Matching on YouTube: {track.display_name}",
                )
            )

            try:
                with yt_dlp.YoutubeDL(search_opts) as ydl:
                    search_info = ydl.extract_info(f"ytsearch5:{track.search_query}", download=False)
                entries = list((search_info or {}).get("entries") or [])
                yt_url = select_best_youtube_url(track, entries)
            except Exception:
                yt_url = None

            if not yt_url:
                continue

            safe_stem = sanitize_filename(track.display_name, max_length=140)
            track_req = replace(
                request,
                url=yt_url,
                mode=DownloadMode.AUDIO,
                output_dir=target_dir,
                filename_template=f"{safe_stem}.%(ext)s",
                allow_playlist=False,
                playlist_items=None,
                embed_thumbnail=False,  # We embed Spotify's official cover art via Mutagen below
                allow_fallback_extractor=False,
            )

            def _track_progress(
                ev: ProgressEvent,
                _idx: int = idx,
                _total: int = total_tracks,
                _name: str = track.display_name,
            ) -> None:
                if _total > 1 and ev.percent is not None:
                    overall = ((_idx - 1) + ev.percent / 100.0) / _total * 100.0
                    ev.percent = overall
                ev.message = f"[{_idx}/{_total}] {_name}" if _total > 1 else ev.message
                on_progress(ev)

            out = self._run_ytdlp_download(
                yt_dlp=yt_dlp,
                url=yt_url,
                request=track_req,
                ffmpeg_info=ffmpeg_info,
                on_progress=_track_progress,
                cancel_event=cancel_event,
                impersonate_target=None,
                platform="Spotify",
                started=started,
            )
            if isinstance(out, DownloadCancelledError):
                return self._failure_result(url, request, "Spotify", started, out)
            if isinstance(out, OmniDLError):
                last_download_error = out
                continue
            if isinstance(out, DownloadResult) and out.success and out.output_files:
                cover_bytes = None
                if request.embed_thumbnail and track.cover_url:
                    if track.cover_url not in cover_cache:
                        cover_cache[track.cover_url] = _download_cover_bytes(
                            track.cover_url, proxy=request.proxy
                        )
                    cover_bytes = cover_cache[track.cover_url]
                for file_path in out.output_files:
                    if request.embed_metadata or request.embed_thumbnail:
                        apply_spotify_tags(
                            file_path,
                            track,
                            cover_bytes=cover_bytes if request.embed_thumbnail else None,
                        )
                    saved_files.append(file_path)

        if not saved_files:
            if last_download_error is not None:
                return self._failure_result(url, request, "Spotify", started, last_download_error)
            return DownloadResult(
                success=False,
                url=url,
                mode=DownloadMode.AUDIO,
                platform="Spotify",
                title=collection.title,
                elapsed_seconds=time.monotonic() - started,
                error_category="unavailable",
                error_message="Could not find matching audio on YouTube for this Spotify link.",
                suggestion="Verify the link is public and your internet connection can reach YouTube.",
            )

        on_progress(
            ProgressEvent(
                status="finished",
                percent=100.0,
                filename=saved_files[0].name,
                message=f"Saved {len(saved_files)} Spotify track(s).",
            )
        )
        return DownloadResult(
            success=True,
            url=url,
            mode=DownloadMode.AUDIO,
            platform="Spotify",
            title=collection.title,
            output_files=saved_files,
            extractor_used="omnidl-spotify+youtube",
            elapsed_seconds=time.monotonic() - started,
        )

    def _run_ytdlp_download(
        self,
        *,
        yt_dlp: Any,
        url: str,
        request: DownloadRequest,
        ffmpeg_info: FFmpegInfo,
        on_progress: Callable[[ProgressEvent], None],
        cancel_event: threading.Event | None,
        impersonate_target: Any | None,
        platform: str,
        started: float,
    ) -> DownloadResult | OmniDLError:
        captured_files: list[Path] = []
        tracked_stems: set[tuple[Path, str]] = set()
        tracked_paths: set[Path] = set()
        logger = _SilentYtdlpLogger()
        is_pure_pl, _ = has_playlist_context(url)
        effective_allow_playlist = request.allow_playlist or is_pure_pl
        effective_request = (
            replace(request, allow_playlist=True)
            if effective_allow_playlist and not request.allow_playlist
            else request
        )
        effective_url = to_canonical_playlist_url(url) if effective_allow_playlist else url

        def _track_file(path_str: Any) -> None:
            if not isinstance(path_str, str) or not path_str:
                return
            p = Path(path_str)
            tracked_paths.add(p)
            # Strip chained extensions like .f140.m4a.part or .mp3.part to capture sibling thumbnails/temps
            name = p.name
            for suffix in (".part", ".ytdl", ".temp"):
                if name.endswith(suffix):
                    name = name[: -len(suffix)]
            stem = Path(name).stem
            if stem:
                tracked_stems.add((p.parent, stem))

        def _cleanup_cancelled_files() -> None:
            # Remove explicitly tracked files and matching sibling artifacts (.m4a, .mp3, .jpg, .webp, .part, etc.)
            candidates: set[Path] = set(tracked_paths)
            for p in list(tracked_paths):
                candidates.add(Path(f"{p}.part"))
                candidates.add(Path(f"{p}.ytdl"))
            for parent, stem in tracked_stems:
                if parent.is_dir():
                    try:
                        for child in parent.iterdir():
                            if child.is_file() and (
                                child.name == stem
                                or child.name.startswith(f"{stem}.")
                            ):
                                candidates.add(child)
                    except OSError:
                        pass
            for cand in candidates:
                try:
                    if cand.is_file():
                        cand.unlink(missing_ok=True)
                except OSError:
                    pass

        def _progress_hook(d: dict[str, Any]) -> None:
            filename = d.get("filename")
            tmpfilename = d.get("tmpfilename")
            _track_file(filename)
            _track_file(tmpfilename)
            info_dict = d.get("info_dict") or {}
            _track_file(info_dict.get("filepath"))
            _track_file(info_dict.get("_filename"))

            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user.")

            status = d.get("status", "")
            pl_idx = info_dict.get("playlist_index")
            pl_total = info_dict.get("n_entries") or info_dict.get("playlist_count")
            item_prefix = (
                f"[{pl_idx}/{pl_total}] "
                if isinstance(pl_idx, int) and isinstance(pl_total, int) and pl_total > 1
                else ""
            )

            if status == "downloading":
                downloaded = d.get("downloaded_bytes")
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                pct: float | None = None
                if isinstance(downloaded, (int, float)) and isinstance(total, (int, float)) and total > 0:
                    pct = min(100.0, (downloaded / total) * 100.0)
                fname = Path(filename).name if filename else None
                on_progress(
                    ProgressEvent(
                        status="downloading",
                        percent=pct,
                        downloaded_bytes=int(downloaded) if isinstance(downloaded, (int, float)) else None,
                        total_bytes=int(total) if isinstance(total, (int, float)) else None,
                        speed_bytes_per_sec=d.get("speed"),
                        eta_seconds=d.get("eta"),
                        filename=f"{item_prefix}{fname}" if fname else None,
                        message=f"{item_prefix}Downloading stream...",
                        item_index=pl_idx if isinstance(pl_idx, int) else None,
                        item_total=pl_total if isinstance(pl_total, int) else None,
                    )
                )
            elif status == "finished":
                if filename:
                    p = Path(filename)
                    if p.exists() and p not in captured_files:
                        captured_files.append(p)
                fname = Path(filename).name if filename else None
                on_progress(
                    ProgressEvent(
                        status="postprocessing",
                        percent=100.0,
                        filename=f"{item_prefix}{fname}" if fname else None,
                        message=f"{item_prefix}Finalizing & processing media...",
                        item_index=pl_idx if isinstance(pl_idx, int) else None,
                        item_total=pl_total if isinstance(pl_total, int) else None,
                    )
                )

        def _postprocessor_hook(d: dict[str, Any]) -> None:
            info_dict = d.get("info_dict") or {}
            filepath = info_dict.get("filepath")
            _track_file(filepath)
            _track_file(info_dict.get("_filename"))
            for thumb in info_dict.get("thumbnails") or []:
                if isinstance(thumb, dict):
                    _track_file(thumb.get("filepath"))

            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user.")
            status = d.get("status")
            if status == "finished" and filepath:
                p = Path(filepath)
                if p.exists():
                    captured_files.append(p)
            elif status == "started":
                pp_name = d.get("postprocessor") or "Postprocessor"
                on_progress(
                    ProgressEvent(
                        status="postprocessing",
                        percent=100.0,
                        message=f"Running {pp_name}...",
                    )
                )

        opts = build_ytdlp_options(
            effective_request,
            ffmpeg_info,
            progress_hooks=[_progress_hook],
            postprocessor_hooks=[_postprocessor_hook],
            logger=logger,
            impersonate_target=impersonate_target,
        )

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(effective_url, download=True)

            if info is None:
                # Typically happens when skipped by download_archive
                on_progress(
                    ProgressEvent(status="finished", percent=100.0, message="Already in archive (skipped).")
                )
                return DownloadResult(
                    success=True,
                    url=url,
                    mode=request.mode,
                    platform=platform,
                    extractor_used="yt-dlp",
                    elapsed_seconds=time.monotonic() - started,
                    skipped=True,
                )

            files = _extract_output_paths(info)
            if not files:
                # Deduplicate captured_files keeping existing final files
                dedup: list[Path] = []
                for p in reversed(captured_files):
                    if p.exists() and p not in dedup:
                        dedup.append(p)
                files = list(reversed(dedup))

            if effective_allow_playlist and not files and logger.errors:
                return classify_error(logger.errors[-1])

            if effective_request.clip is not None and not effective_allow_playlist and ffmpeg_info.available and ffmpeg_info.ffmpeg_path:
                on_progress(
                    ProgressEvent(
                        status="postprocessing",
                        percent=100.0,
                        message="Normalizing clip duration & timestamps...",
                    )
                )
                for fpath in files:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelledError("Download cancelled by user.")
                    self._normalize_clipped_container(
                        fpath, ffmpeg_info.ffmpeg_path, cancel_event=cancel_event
                    )

            if (
                effective_request.mode == DownloadMode.VIDEO
                and effective_request.compat_mp4
                and ffmpeg_info.available
                and ffmpeg_info.ffmpeg_path
            ):
                for idx, fpath in enumerate(files):
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelledError("Download cancelled by user.")
                    updated_path = self._ensure_whatsapp_compatible_mp4(
                        fpath,
                        ffmpeg_info.ffmpeg_path,
                        ffmpeg_info.ffprobe_path,
                        cancel_event=cancel_event,
                        on_status=lambda msg: on_progress(
                            ProgressEvent(status="postprocessing", percent=100.0, message=msg)
                        ),
                    )
                    files[idx] = updated_path

            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user.")

            extractor_name = str(info.get("extractor_key") or info.get("extractor") or "yt-dlp")
            if impersonate_target is not None:
                extractor_name = f"{extractor_name}+impersonate"

            on_progress(
                ProgressEvent(
                    status="finished",
                    percent=100.0,
                    filename=files[0].name if files else None,
                    message="Download complete.",
                )
            )
            return DownloadResult(
                success=True,
                url=url,
                mode=request.mode,
                platform=platform,
                title=str(info.get("title") or "") or None,
                output_files=files,
                extractor_used=extractor_name,
                elapsed_seconds=time.monotonic() - started,
            )
        except DownloadCancelledError as exc:
            _cleanup_cancelled_files()
            return exc
        except Exception as exc:
            err_msg = logger.errors[-1] if logger.errors else str(exc)
            return classify_error(err_msg or exc)

    def _run_fallback_download(
        self,
        *,
        yt_dlp: Any,
        url: str,
        request: DownloadRequest,
        ffmpeg_info: FFmpegInfo,
        on_progress: Callable[[ProgressEvent], None],
        cancel_event: threading.Event | None,
        platform: str,
        started: float,
    ) -> DownloadResult | None:
        try:
            fb = fetch_and_extract_fallback(url, proxy=request.proxy)
        except Exception:
            return None

        if not fb.candidates:
            return None

        # Try top 3 discovered media URLs via yt-dlp first (handles HLS/DASH/audio conversion)
        for candidate in fb.candidates[:3]:
            if cancel_event is not None and cancel_event.is_set():
                return self._failure_result(
                    url,
                    request,
                    platform,
                    started,
                    DownloadCancelledError("Download cancelled by user."),
                )
            sub_req = replace(request, url=candidate, allow_fallback_extractor=False)
            out = self._run_ytdlp_download(
                yt_dlp=yt_dlp,
                url=candidate,
                request=sub_req,
                ffmpeg_info=ffmpeg_info,
                on_progress=on_progress,
                cancel_event=cancel_event,
                impersonate_target=None,
                platform=platform,
                started=started,
            )
            if isinstance(out, DownloadResult) and out.success:
                out.url = url
                out.title = out.title or fb.title
                out.extractor_used = "omnidl-fallback+yt-dlp"
                return out

        # Last-resort direct HTTP stream download + optional FFmpeg audio extraction
        for candidate in fb.candidates[:2]:
            try:
                saved = download_direct_stream(
                    candidate,
                    Path(request.output_dir).expanduser(),
                    fb.title,
                    referer=url,
                    proxy=request.proxy,
                    on_progress=on_progress,
                    cancel_event=cancel_event,
                )
                final_file = saved
                if request.mode == DownloadMode.AUDIO and ffmpeg_info.available and ffmpeg_info.ffmpeg_path:
                    final_file = self._convert_to_audio(
                        saved,
                        ffmpeg_info.ffmpeg_path,
                        request.audio_format,
                        request.audio_bitrate,
                    )
                on_progress(
                    ProgressEvent(
                        status="finished",
                        percent=100.0,
                        filename=final_file.name,
                        message="Download complete (fallback extractor).",
                    )
                )
                return DownloadResult(
                    success=True,
                    url=url,
                    mode=request.mode,
                    platform=platform,
                    title=fb.title,
                    output_files=[final_file],
                    extractor_used="omnidl-fallback-direct",
                    elapsed_seconds=time.monotonic() - started,
                )
            except DownloadCancelledError as exc:
                return self._failure_result(url, request, platform, started, exc)
            except Exception:
                continue

        return None

    _convert_to_audio = staticmethod(convert_to_audio)
    _run_cancellable_ffmpeg = staticmethod(run_cancellable_ffmpeg)
    _normalize_clipped_container = staticmethod(normalize_clipped_container)
    _ensure_whatsapp_compatible_mp4 = staticmethod(ensure_whatsapp_compatible_mp4)

    @staticmethod
    def _failure_result(
        url: str,
        request: DownloadRequest,
        platform: str,
        started: float,
        err: OmniDLError,
    ) -> DownloadResult:
        return DownloadResult(
            success=False,
            url=url,
            mode=request.mode,
            platform=platform,
            elapsed_seconds=time.monotonic() - started,
            error_category=err.category,
            error_message=str(err),
            suggestion=err.suggestion,
        )
