"""Spotify track/album/playlist download pipeline (public metadata -> YouTube Music -> Mutagen tags)."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from .errors import DownloadCancelledError, OmniDLError, classify_error
from .ffmpeg_resolver import FFmpegInfo
from .models import DownloadMode, DownloadRequest, DownloadResult, ProgressEvent
from .probe_service import SilentYtdlpLogger
from .spotify_resolver import (
    _download_cover_bytes,
    apply_spotify_tags,
    fetch_spotify_metadata,
    select_best_youtube_url,
)
from .url_utils import parse_playlist_items, sanitize_filename


def run_spotify_download(
    *,
    yt_dlp: Any,
    url: str,
    request: DownloadRequest,
    ffmpeg_info: FFmpegInfo,
    on_progress: Callable[[ProgressEvent], None],
    cancel_event: threading.Event | None,
    started: float,
    run_ytdlp_fn: Callable[..., DownloadResult | OmniDLError],
    failure_result_fn: Callable[[str, DownloadRequest, str, float, OmniDLError], DownloadResult],
    fetch_metadata_fn: Callable[..., Any] = fetch_spotify_metadata,
    apply_tags_fn: Callable[..., bool] = apply_spotify_tags,
    download_cover_fn: Callable[..., bytes | None] = _download_cover_bytes,
) -> DownloadResult:
    """Resolve Spotify metadata, match audio on YouTube, download, and write ID3/MP4/FLAC tags."""
    try:
        on_progress(ProgressEvent(status="probing", message="Reading Spotify metadata..."))
        collection = fetch_metadata_fn(url, proxy=request.proxy)
    except Exception as exc:
        err = classify_error(exc)
        return failure_result_fn(url, request, "Spotify", started, err)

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

    cover_cache: OrderedDict[str, bytes | None] = OrderedDict()
    max_cover_cache = 128
    saved_files: list[Path] = []
    failed_tracks: list[str] = []
    skipped_tracks = 0
    last_download_error: OmniDLError | None = None
    total_tracks = len(tracks)

    search_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "socket_timeout": 20,
        "logger": SilentYtdlpLogger(),
    }
    if request.proxy:
        search_opts["proxy"] = request.proxy

    for idx, track in enumerate(tracks, start=1):
        if cancel_event is not None and cancel_event.is_set():
            return failure_result_fn(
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
            failed_tracks.append(f"{track.display_name} (no YouTube match)")
            continue

        safe_stem = sanitize_filename(track.display_name, max_length=140)
        track_req = replace(
            request,
            url=yt_url,
            mode=DownloadMode.AUDIO,
            output_dir=target_dir,
            organize_by_platform=False,
            filename_template=f"{safe_stem}.%(ext)s",
            allow_playlist=False,
            playlist_items=None,
            embed_thumbnail=False,  # We embed Spotify's official cover art via Mutagen below
            allow_fallback_extractor=False,
            auto_delete_cookies_file=False,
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

        out = run_ytdlp_fn(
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
            return failure_result_fn(url, request, "Spotify", started, out)
        if isinstance(out, OmniDLError):
            last_download_error = out
            failed_tracks.append(f"{track.display_name} ({out.category})")
            continue
        if isinstance(out, DownloadResult) and out.success and out.output_files:
            cover_bytes = None
            if request.embed_thumbnail and track.cover_url:
                if track.cover_url in cover_cache:
                    cover_cache.move_to_end(track.cover_url)
                else:
                    cover_cache[track.cover_url] = download_cover_fn(
                        track.cover_url, proxy=request.proxy
                    )
                    while len(cover_cache) > max_cover_cache:
                        cover_cache.popitem(last=False)
                cover_bytes = cover_cache[track.cover_url]
            for file_path in out.output_files:
                if request.embed_metadata or request.embed_thumbnail:
                    tag_cover = cover_bytes if request.embed_thumbnail else None
                    if request.embed_metadata:
                        apply_tags_fn(file_path, track, cover_bytes=tag_cover)
                    else:
                        try:
                            apply_tags_fn(
                                file_path,
                                track,
                                cover_bytes=tag_cover,
                                write_metadata=False,
                            )
                        except TypeError:
                            apply_tags_fn(file_path, track, cover_bytes=tag_cover)
                saved_files.append(file_path)
        elif isinstance(out, DownloadResult) and out.success and out.skipped:
            skipped_tracks += 1
        else:
            failed_tracks.append(f"{track.display_name} (download failed)")

    if not saved_files:
        if skipped_tracks > 0 and not failed_tracks:
            on_progress(
                ProgressEvent(
                    status="finished",
                    percent=100.0,
                    message=f"All {skipped_tracks} Spotify track(s) already in archive (skipped).",
                )
            )
            return DownloadResult(
                success=True,
                url=url,
                mode=DownloadMode.AUDIO,
                platform="Spotify",
                title=collection.title,
                extractor_used="omnidl-spotify+youtube",
                elapsed_seconds=time.monotonic() - started,
                skipped=True,
                warning_message=collection.truncated_limit_note,
            )
        if last_download_error is not None:
            return failure_result_fn(url, request, "Spotify", started, last_download_error)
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

    succeeded_tracks = max(0, total_tracks - len(failed_tracks))
    warning_parts: list[str] = []
    if failed_tracks:
        preview = ", ".join(failed_tracks[:5])
        more = f" (+{len(failed_tracks) - 5} more)" if len(failed_tracks) > 5 else ""
        warning_parts.append(
            f"Downloaded {succeeded_tracks} of {total_tracks} Spotify tracks "
            f"({len(failed_tracks)} failed): {preview}{more}"
        )
    if collection.truncated_limit_note:
        warning_parts.append(collection.truncated_limit_note)
    warning_msg: str | None = " — ".join(warning_parts) if warning_parts else None

    on_progress(
        ProgressEvent(
            status="finished",
            percent=100.0,
            filename=saved_files[0].name,
            message=warning_msg or f"Saved {len(saved_files)} Spotify track(s).",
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
        warning_message=warning_msg,
        failed_items=failed_tracks,
    )
