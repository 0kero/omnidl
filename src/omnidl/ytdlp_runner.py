"""Isolated yt-dlp download execution, cancel-safe cleanup, and smart subtitle recovery."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from .errors import DownloadCancelledError, OmniDLError, classify_error
from .ffmpeg_resolver import FFmpegInfo
from .format_selector import SubtitlePlan, build_ytdlp_options
from .media_processor import ensure_whatsapp_compatible_mp4, normalize_clipped_container
from .models import DownloadMode, DownloadRequest, DownloadResult, ProgressEvent
from .probe_service import SilentYtdlpLogger, extract_output_paths
from .subtitle_service import is_subtitle_error, prepare_smart_subtitles
from .url_utils import has_playlist_context, to_canonical_playlist_url


def run_ytdlp_download(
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
    normalize_clip_fn: Callable[..., Any] = normalize_clipped_container,
    compat_mp4_fn: Callable[..., Path] = ensure_whatsapp_compatible_mp4,
    _subtitle_retry_stage: int = 0,
    _subtitle_plan: SubtitlePlan | None = None,
) -> DownloadResult | OmniDLError:
    """Execute a single yt-dlp download with pre-download file snapshotting and fail-safe retries."""
    captured_files: list[Path] = []
    tracked_stems: set[tuple[Path, str]] = set()
    tracked_paths: set[Path] = set()
    logger = SilentYtdlpLogger()
    is_pure_pl, _ = has_playlist_context(url)
    effective_allow_playlist = request.allow_playlist or is_pure_pl
    effective_request = (
        replace(request, allow_playlist=True)
        if effective_allow_playlist and not request.allow_playlist
        else request
    )
    effective_url = to_canonical_playlist_url(url) if effective_allow_playlist else url
    subtitle_plan = _subtitle_plan

    if _subtitle_retry_stage == 0:
        effective_request, subtitle_plan = prepare_smart_subtitles(
            yt_dlp=yt_dlp,
            effective_url=effective_url,
            effective_request=effective_request,
            effective_allow_playlist=effective_allow_playlist,
            impersonate_target=impersonate_target,
            on_progress=on_progress,
        )

    def _track_file(path_str: Any) -> None:
        if not isinstance(path_str, str) or not path_str:
            return
        p = Path(path_str)
        tracked_paths.add(p)
        name = p.name
        for suffix in (".part", ".ytdl", ".temp"):
            if name.endswith(suffix):
                name = name[: -len(suffix)]
        stem = Path(name).stem
        if stem:
            tracked_stems.add((p.parent, stem))

    # Snapshot pre-existing files so cancellation NEVER deletes previously completed downloads
    out_dir = Path(effective_request.output_dir).expanduser()
    existing_files: set[str] = set()
    if out_dir.is_dir():
        try:
            existing_files = {
                os.path.normcase(str(p.resolve()))
                for p in out_dir.rglob("*")
                if p.is_file()
            }
        except OSError:
            existing_files = set()

    def _cleanup_cancelled_files() -> None:
        candidates: set[Path] = set(tracked_paths)
        for p in list(tracked_paths):
            candidates.add(Path(f"{p}.part"))
            candidates.add(Path(f"{p}.ytdl"))
        for parent, stem in tracked_stems:
            if parent.is_dir():
                try:
                    for child in parent.iterdir():
                        if child.is_file() and (
                            child.name == stem or child.name.startswith(f"{stem}.")
                        ):
                            candidates.add(child)
                except OSError:
                    pass
        for cand in candidates:
            try:
                if os.path.normcase(str(cand.resolve())) in existing_files:
                    continue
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
            if (
                isinstance(downloaded, (int, float))
                and isinstance(total, (int, float))
                and total > 0
            ):
                pct = min(100.0, (downloaded / total) * 100.0)
            fname = Path(filename).name if filename else None
            on_progress(
                ProgressEvent(
                    status="downloading",
                    percent=pct,
                    downloaded_bytes=int(downloaded)
                    if isinstance(downloaded, (int, float))
                    else None,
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
            if logger.errors:
                return classify_error(logger.errors[-1])
            on_progress(
                ProgressEvent(
                    status="finished", percent=100.0, message="Already in archive (skipped)."
                )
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

        files = extract_output_paths(info)
        if not files:
            dedup: list[Path] = []
            for p in reversed(captured_files):
                if p.exists() and p not in dedup:
                    dedup.append(p)
            files = list(reversed(dedup))

        if effective_allow_playlist and not files and logger.errors:
            last_err = logger.errors[-1]
            if (
                effective_request.mode == DownloadMode.VIDEO
                and effective_request.subtitles
                and _subtitle_retry_stage < 2
                and is_subtitle_error(last_err)
            ):
                on_progress(
                    ProgressEvent(
                        status="retrying",
                        message="Playlist subtitles unavailable or rate-limited; retrying playlist without subtitles...",
                    )
                )
                return run_ytdlp_download(
                    yt_dlp=yt_dlp,
                    url=url,
                    request=replace(effective_request, subtitles=False),
                    ffmpeg_info=ffmpeg_info,
                    on_progress=on_progress,
                    cancel_event=cancel_event,
                    impersonate_target=impersonate_target,
                    platform=platform,
                    started=started,
                    normalize_clip_fn=normalize_clip_fn,
                    compat_mp4_fn=compat_mp4_fn,
                    _subtitle_retry_stage=2,
                    _subtitle_plan=subtitle_plan,
                )
            return classify_error(last_err)

        if (
            effective_request.clip is not None
            and not effective_allow_playlist
            and ffmpeg_info.available
            and ffmpeg_info.ffmpeg_path
        ):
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
                normalize_clip_fn(fpath, ffmpeg_info.ffmpeg_path, cancel_event=cancel_event)

        if (
            effective_request.mode == DownloadMode.VIDEO
            and effective_request.compat_mp4
            and ffmpeg_info.available
            and ffmpeg_info.ffmpeg_path
        ):
            for idx, fpath in enumerate(files):
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelledError("Download cancelled by user.")
                updated_path = compat_mp4_fn(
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
        if (
            effective_request.mode == DownloadMode.VIDEO
            and effective_request.subtitles
            and is_subtitle_error(err_msg)
        ):
            if (
                _subtitle_retry_stage == 0
                and subtitle_plan is not None
                and subtitle_plan.safe_langs
                and subtitle_plan.safe_langs != effective_request.subtitle_langs
            ):
                safe_str = ", ".join(subtitle_plan.safe_langs)
                on_progress(
                    ProgressEvent(
                        status="retrying",
                        message=f"Auto-translated subtitle unavailable/rate-limited; retrying with native subtitles ({safe_str})...",
                    )
                )
                return run_ytdlp_download(
                    yt_dlp=yt_dlp,
                    url=url,
                    request=replace(
                        effective_request,
                        subtitle_langs=subtitle_plan.safe_langs,
                        write_auto_subtitles=not bool(subtitle_plan.manual_only_langs),
                    ),
                    ffmpeg_info=ffmpeg_info,
                    on_progress=on_progress,
                    cancel_event=cancel_event,
                    impersonate_target=impersonate_target,
                    platform=platform,
                    started=started,
                    normalize_clip_fn=normalize_clip_fn,
                    compat_mp4_fn=compat_mp4_fn,
                    _subtitle_retry_stage=1,
                    _subtitle_plan=subtitle_plan,
                )
            if _subtitle_retry_stage < 2:
                on_progress(
                    ProgressEvent(
                        status="retrying",
                        message="Subtitles unavailable or rate-limited; downloading video without subtitles...",
                    )
                )
                return run_ytdlp_download(
                    yt_dlp=yt_dlp,
                    url=url,
                    request=replace(effective_request, subtitles=False),
                    ffmpeg_info=ffmpeg_info,
                    on_progress=on_progress,
                    cancel_event=cancel_event,
                    impersonate_target=impersonate_target,
                    platform=platform,
                    started=started,
                    normalize_clip_fn=normalize_clip_fn,
                    compat_mp4_fn=compat_mp4_fn,
                    _subtitle_retry_stage=2,
                    _subtitle_plan=subtitle_plan,
                )
        return classify_error(err_msg or exc)
