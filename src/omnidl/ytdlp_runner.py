"""Isolated yt-dlp download execution, staging workdir commits, and smart subtitle recovery."""

from __future__ import annotations

import contextlib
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
from .staging import (
    cleanup_staging_dir,
    commit_staged_file,
    create_staging_dir,
    strip_staging_id_tag,
)
from .subtitle_service import is_subtitle_error, prepare_smart_subtitles
from .url_utils import has_playlist_context, to_canonical_playlist_url
from .web_image_fallback import snapshot_existing_files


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
    _subtitle_warning: str | None = None,
) -> DownloadResult | OmniDLError:
    """Execute a single yt-dlp download inside an isolated staging directory with atomic commits."""
    captured_files: list[Path] = []
    committed_files: list[Path] = []
    committed_sources: set[str] = set()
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

    out_dir = Path(effective_request.output_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    # Snapshot pre-existing files as a secondary safety belt (primary isolation is staging_dir)
    existing_files = snapshot_existing_files(out_dir)
    staging_dir = create_staging_dir(out_dir)

    def _finalize_and_commit_item(staged_paths: list[Path]) -> list[Path]:
        """Run optional clip/compat postprocessing on staged files and move them to out_dir."""
        result_paths: list[Path] = []
        for fpath in staged_paths:
            if not fpath.is_file():
                continue
            try:
                norm_key = os.path.normcase(str(fpath.resolve()))
            except OSError:
                continue
            if norm_key in committed_sources:
                continue

            cur = fpath
            if (
                effective_request.clip is not None
                and not effective_allow_playlist
                and ffmpeg_info.available
                and ffmpeg_info.ffmpeg_path
            ):
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelledError("Download cancelled by user.")
                normalize_clip_fn(cur, ffmpeg_info.ffmpeg_path, cancel_event=cancel_event)

            if (
                effective_request.mode == DownloadMode.VIDEO
                and effective_request.compat_mp4
                and ffmpeg_info.available
                and ffmpeg_info.ffmpeg_path
            ):
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelledError("Download cancelled by user.")
                cur = compat_mp4_fn(
                    cur,
                    ffmpeg_info.ffmpeg_path,
                    ffmpeg_info.ffprobe_path,
                    cancel_event=cancel_event,
                    on_status=lambda msg: on_progress(
                        ProgressEvent(status="postprocessing", percent=100.0, message=msg)
                    ),
                )

            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user.")

            committed = commit_staged_file(
                cur,
                out_dir,
                staging_root=staging_dir,
                overwrite=effective_request.overwrite,
            )
            committed_sources.add(norm_key)
            with contextlib.suppress(OSError):
                committed_sources.add(os.path.normcase(str(cur.resolve())))
            if committed not in committed_files:
                committed_files.append(committed)
            result_paths.append(committed)
        return result_paths

    def _cleanup_cancelled_files() -> None:
        # Primary isolation: discard uncommitted partial work inside staging_dir ONLY.
        # Any already-committed playlist items in out_dir and all pre-existing user files are preserved!
        cleanup_staging_dir(staging_dir)
        # Secondary cleanup for mocked/non-staged paths outside staging_dir (never deletes pre-existing or committed files)
        committed_norm = set()
        for cp in committed_files:
            with contextlib.suppress(OSError):
                committed_norm.add(os.path.normcase(str(cp.resolve())))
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
                norm_cand = os.path.normcase(str(cand.resolve()))
                if norm_cand in existing_files or norm_cand in committed_norm:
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
            fname = strip_staging_id_tag(Path(filename).name) if filename else None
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
            fname = strip_staging_id_tag(Path(filename).name) if filename else None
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

    def _post_hook(filepath: str) -> None:
        """Runs AFTER all postprocessors for playlist item N complete and BEFORE item N+1 opens a socket."""
        if not effective_allow_playlist or not filepath:
            return
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError("Download cancelled by user.")
        p = Path(filepath)
        _track_file(filepath)
        if p.is_file():
            _finalize_and_commit_item([p])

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
            if p.exists() and p not in captured_files:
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

    try:
        opts = build_ytdlp_options(
            effective_request,
            ffmpeg_info,
            progress_hooks=[_progress_hook],
            postprocessor_hooks=[_postprocessor_hook],
            post_hooks=[_post_hook],
            logger=logger,
            impersonate_target=impersonate_target,
            staging_dir=staging_dir,
        )
    except Exception as exc:
        cleanup_staging_dir(staging_dir)
        return classify_error(exc)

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

        raw_files = extract_output_paths(info)
        if not raw_files:
            dedup: list[Path] = []
            for p in reversed(captured_files):
                if p.exists() and p not in dedup:
                    dedup.append(p)
            raw_files = list(reversed(dedup))
        for fpath in raw_files:
            _track_file(str(fpath))

        if effective_allow_playlist and not raw_files and not committed_files and logger.errors:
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
                cleanup_staging_dir(staging_dir)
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
                    _subtitle_warning="Subtitles were skipped due to server rate limits.",
                )
            return classify_error(last_err)

        if (
            effective_request.clip is not None
            and not effective_allow_playlist
            and ffmpeg_info.available
            and ffmpeg_info.ffmpeg_path
            and raw_files
        ):
            on_progress(
                ProgressEvent(
                    status="postprocessing",
                    percent=100.0,
                    message="Normalizing clip duration & timestamps...",
                )
            )

        _finalize_and_commit_item(raw_files)
        files = list(committed_files)

        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError("Download cancelled by user.")

        # Detect partial playlist failures without misclassifying download_archive-skipped entries as failures
        failed_items: list[str] = []
        warning_message: str | None = _subtitle_warning
        all_archived_skipped = False
        if effective_allow_playlist and isinstance(info, dict):
            entries = info.get("entries")
            if isinstance(entries, list):
                missing_count = sum(1 for e in entries if e is None)
                if missing_count > 0:
                    if effective_request.archive_file is not None and not logger.errors:
                        if not files and missing_count == len(entries):
                            all_archived_skipped = True
                    else:
                        failed_items = [
                            f"Playlist item #{i} (unavailable/failed)"
                            for i, e in enumerate(entries, start=1)
                            if e is None
                        ]
                        pl_warn = (
                            f"Downloaded {len(files)} of {len(entries)} playlist items "
                            f"({missing_count} failed or unavailable)."
                        )
                        warning_message = f"{pl_warn} {warning_message}".strip() if warning_message else pl_warn
            elif logger.errors and files:
                failed_items = list(logger.errors[:10])
                pl_warn = f"Playlist completed with {len(logger.errors)} item error(s)."
                warning_message = f"{pl_warn} {warning_message}".strip() if warning_message else pl_warn

        if all_archived_skipped:
            on_progress(
                ProgressEvent(
                    status="finished", percent=100.0, message="All playlist items already in archive (skipped)."
                )
            )
            return DownloadResult(
                success=True,
                url=url,
                mode=request.mode,
                platform=platform,
                title=str(info.get("title") or "") or None,
                extractor_used="yt-dlp",
                elapsed_seconds=time.monotonic() - started,
                skipped=True,
            )

        extractor_name = str(info.get("extractor_key") or info.get("extractor") or "yt-dlp")
        if impersonate_target is not None:
            extractor_name = f"{extractor_name}+impersonate"

        on_progress(
            ProgressEvent(
                status="finished",
                percent=100.0,
                filename=files[0].name if files else None,
                message=warning_message or "Download complete.",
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
            warning_message=warning_message,
            failed_items=failed_items,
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
                manual_lower = {m.lower() for m in subtitle_plan.manual_only_langs}
                safe_needs_auto = any(
                    lang.lower() not in manual_lower for lang in subtitle_plan.safe_langs
                )
                on_progress(
                    ProgressEvent(
                        status="retrying",
                        message=f"Auto-translated subtitle unavailable/rate-limited; retrying with native subtitles ({safe_str})...",
                    )
                )
                cleanup_staging_dir(staging_dir)
                return run_ytdlp_download(
                    yt_dlp=yt_dlp,
                    url=url,
                    request=replace(
                        effective_request,
                        subtitle_langs=subtitle_plan.safe_langs,
                        write_auto_subtitles=safe_needs_auto,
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
                    _subtitle_warning=(
                        f"YouTube rate-limited auto-translated subtitles; embedded native subtitles ({safe_str}) instead."
                    ),
                )
            if _subtitle_retry_stage < 2:
                on_progress(
                    ProgressEvent(
                        status="retrying",
                        message="Subtitles unavailable or rate-limited; downloading video without subtitles...",
                    )
                )
                cleanup_staging_dir(staging_dir)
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
                    _subtitle_warning="Subtitles could not be embedded (rate-limited or unavailable on server); saved video without subtitles.",
                )
        return classify_error(err_msg or exc)
    finally:
        cleanup_staging_dir(staging_dir)
