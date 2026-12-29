"""Core OmniDL download engine — high-level orchestrator decoupled from CLI and GUI."""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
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
    StorageError,
)
from .fallback_extractor import download_direct_stream, fetch_and_extract_fallback
from .ffmpeg_resolver import FFmpegInfo, ensure_ffmpeg_on_path, resolve_ffmpeg
from .format_selector import SubtitlePlan
from .gallery_engine import download_gallery, has_gallery_dl_extractor, probe_gallery
from .history import HistoryStore
from .http_client import _origin_tuple, validate_http_url
from .instagram_public import is_instagram_story_url
from .js_runtime import resolve_and_expose_js_runtime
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
    MediaInfo,
    ProgressEvent,
)
from .probe_service import (
    SilentYtdlpLogger as _SilentYtdlpLogger,  # noqa: F401
)
from .probe_service import (
    extract_output_paths as _extract_output_paths,  # noqa: F401
)
from .probe_service import (
    get_impersonate_target as _get_impersonate_target,
)
from .probe_service import (
    info_dict_to_media_info as _info_dict_to_media_info,  # noqa: F401
)
from .probe_service import (
    probe_media,
)
from .probe_service import (
    should_retry_with_impersonation as _should_retry_with_impersonation,
)
from .probe_service import (
    should_try_fallback_extractor as _should_try_fallback_extractor,
)
from .spotify_pipeline import run_spotify_download
from .spotify_resolver import (
    _download_cover_bytes,
    apply_spotify_tags,
    fetch_spotify_metadata,
    is_spotify_url,
)
from .staging import cleanup_staging_dir, commit_staged_file, create_staging_dir
from .updater import activate_engine_overlay
from .url_utils import detect_platform, is_image_first_url, normalize_url, sanitize_filename
from .ytdlp_runner import run_ytdlp_download

_LOGGER = logging.getLogger("omnidl.engine")


def preflight_storage_check(
    output_dir: Path,
    *,
    min_free_bytes: int = 50 * 1024 * 1024,
) -> None:
    """Verify output directory is creatable/writable and has reasonable free disk space."""
    target = Path(output_dir).expanduser()
    probe_file = target / f".omnidl_write_probe_{os.getpid()}_{threading.get_ident()}"
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe_file.write_bytes(b"")
    except OSError as exc:
        raise StorageError(
            f"Output folder is not writable: {target} ({exc})",
            category="permission_denied",
            suggestion="Choose a writable Save To folder (e.g. Downloads\\OmniDL).",
            original_error=exc,
        ) from exc
    finally:
        with contextlib.suppress(OSError):
            probe_file.unlink(missing_ok=True)

    try:
        usage = shutil.disk_usage(target)
        if usage.free < min_free_bytes:
            free_mb = usage.free / (1024 * 1024)
            raise StorageError(
                f"Low disk space in {target} ({free_mb:.1f} MB free).",
                category="disk_full",
                suggestion="Free up disk space or pick another drive before downloading.",
            )
    except StorageError:
        raise
    except OSError:
        pass


def _cleanup_cookies_file(path: Path | None) -> bool:
    """Safely delete an exported cookies.txt file from disk when auto-delete is requested."""
    if path is None:
        return False
    try:
        expanded = Path(path).expanduser()
        if expanded.is_file():
            expanded.unlink(missing_ok=True)
            return True
    except OSError:
        pass
    return False


class DownloadEngine:
    """Universal media probe and download orchestrator (Video, Audio & Image)."""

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
        should_fetch = self._auto_fetch_ffmpeg if auto_fetch is None else auto_fetch
        if self._cached_ffmpeg is None or (should_fetch and not self._cached_ffmpeg.available):
            resolved = resolve_ffmpeg(self._custom_ffmpeg, auto_fetch=should_fetch)
            if resolved.available or should_fetch:
                self._cached_ffmpeg = resolved
            else:
                return resolved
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
        prefer_image: bool = False,
    ) -> MediaInfo:
        """Inspect a URL and return metadata & available formats without downloading."""
        return probe_media(
            raw_url,
            import_ytdlp_fn=self._import_ytdlp,
            cookies_from_browser=cookies_from_browser,
            cookies_file=cookies_file,
            proxy=proxy,
            allow_playlist=allow_playlist,
            allow_fallback=allow_fallback,
            prefer_image=prefer_image,
            fetch_spotify_fn=fetch_spotify_metadata,
            probe_gallery_fn=probe_gallery,
            fetch_fallback_fn=fetch_and_extract_fallback,
        )

    def download(
        self,
        request: DownloadRequest,
        *,
        on_progress: Callable[[ProgressEvent], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> DownloadResult:
        """Download video, extract audio, or fetch images/galleries with resilient fallbacks."""
        started = time.monotonic()

        def _emit(event: ProgressEvent) -> None:
            if on_progress is not None:
                on_progress(event)

        res = self._execute_download(
            request=request,
            started=started,
            emit=_emit,
            cancel_event=cancel_event,
        )
        # Only permanently delete cookies.txt after a 100% successful download (never on fail/partial/cancel)
        if (
            request.auto_delete_cookies_file
            and request.cookies_file is not None
            and res.success
            and not res.skipped
            and not res.failed_items
        ):
            _cleanup_cookies_file(request.cookies_file)
        return res

    def _execute_download(
        self,
        *,
        request: DownloadRequest,
        started: float,
        emit: Callable[[ProgressEvent], None],
        cancel_event: threading.Event | None,
    ) -> DownloadResult:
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

        effective_request = request
        if request.organize_by_platform:
            platform_folder = sanitize_filename(platform, max_length=60)
            base_dir = Path(request.output_dir).expanduser()
            if base_dir.name.lower() != platform_folder.lower():
                effective_request = replace(request, output_dir=base_dir / platform_folder)

        try:
            preflight_storage_check(effective_request.output_dir)
        except StorageError as exc:
            _LOGGER.warning("Preflight storage check failed: %s", exc)
            return self._failure_result(url, effective_request, platform, started, exc)

        def _finish(res: DownloadResult) -> DownloadResult:
            self._save_history(effective_request, res)
            return res

        # Dedicated Universal Image / Gallery / Instagram Stories pipeline
        is_explicit_gallery = (
            effective_request.mode == DownloadMode.IMAGE
            or is_instagram_story_url(url)
        )
        if is_explicit_gallery or (
            effective_request.mode != DownloadMode.AUDIO and is_image_first_url(url)
        ):
            emit(ProgressEvent(status="probing", message=f"Fetching media from {platform}..."))
            ffmpeg_info = self.get_ffmpeg_info(effective_request.ffmpeg_location)
            gal_res = download_gallery(
                replace(effective_request, url=url),
                ffmpeg_info=ffmpeg_info,
                on_progress=emit,
                cancel_event=cancel_event,
                started=started,
            )
            # For image-first sites (Pinterest/Imgur) requested in VIDEO mode, fall through to yt-dlp if gallery fails
            if is_explicit_gallery or gal_res.success or gal_res.error_category == "cancelled":
                return _finish(gal_res)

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

        ffmpeg_info = self.get_ffmpeg_info(effective_request.ffmpeg_location)

        if (
            effective_request.mode == DownloadMode.AUDIO
            and not ffmpeg_info.available
            and effective_request.audio_format != AudioFormat.BEST
        ):
            emit(
                ProgressEvent(
                    status="retrying",
                    message="FFmpeg not found; attempting to download native audio stream.",
                )
            )

        emit(ProgressEvent(status="probing", message=f"Analyzing {platform} link..."))

        # Dedicated Spotify Track/Album/Playlist pipeline (metadata -> YouTube Audio -> Mutagen tags)
        if is_spotify_url(url):
            sp_res = run_spotify_download(
                yt_dlp=yt_dlp,
                url=url,
                request=effective_request,
                ffmpeg_info=ffmpeg_info,
                on_progress=emit,
                cancel_event=cancel_event,
                started=started,
                run_ytdlp_fn=self._run_ytdlp_download,
                failure_result_fn=self._failure_result,
                fetch_metadata_fn=fetch_spotify_metadata,
                apply_tags_fn=apply_spotify_tags,
                download_cover_fn=_download_cover_bytes,
            )
            return _finish(sp_res)

        # Tier-1 attempt: standard yt-dlp
        result_or_error = self._run_ytdlp_download(
            yt_dlp=yt_dlp,
            url=url,
            request=effective_request,
            ffmpeg_info=ffmpeg_info,
            on_progress=emit,
            cancel_event=cancel_event,
            impersonate_target=None,
            platform=platform,
            started=started,
        )
        if isinstance(result_or_error, DownloadResult):
            return _finish(result_or_error)

        primary_error = result_or_error
        if isinstance(primary_error, DownloadCancelledError):
            return _finish(
                self._failure_result(url, effective_request, platform, started, primary_error)
            )

        # Tier-1b retry: browser TLS impersonation (curl_cffi)
        if effective_request.impersonate and _should_retry_with_impersonation(primary_error):
            target = _get_impersonate_target()
            if target is not None:
                emit(
                    ProgressEvent(
                        status="retrying",
                        message="Retrying with browser TLS impersonation...",
                    )
                )
                retry_out = self._run_ytdlp_download(
                    yt_dlp=yt_dlp,
                    url=url,
                    request=effective_request,
                    ffmpeg_info=ffmpeg_info,
                    on_progress=emit,
                    cancel_event=cancel_event,
                    impersonate_target=target,
                    platform=platform,
                    started=started,
                )
                if isinstance(retry_out, DownloadResult):
                    return _finish(retry_out)
                if isinstance(retry_out, DownloadCancelledError):
                    return _finish(
                        self._failure_result(url, effective_request, platform, started, retry_out)
                    )
                primary_error = retry_out

        # Tier-2a fallback: Universal gallery-dl engine ONLY for supported gallery platforms
        # (Instagram albums/stories/private posts, Reddit galleries, X photos, TikTok slideshows, etc.)
        # Never fall back to generic webpage og:image scraping when a VIDEO download fails!
        non_recoverable_categories = (
            "disk_full",
            "permission_denied",
            "drm_protected",
            "geo_restricted",
            "rate_limited",
        )
        if (
            effective_request.allow_fallback_extractor
            and effective_request.mode != DownloadMode.AUDIO
            and primary_error.category not in non_recoverable_categories
            and has_gallery_dl_extractor(url)
        ):
            emit(
                ProgressEvent(
                    status="fallback",
                    message=f"No video stream found; checking {platform} via gallery-dl...",
                )
            )
            gal_result = download_gallery(
                replace(effective_request, url=url, mode=DownloadMode.IMAGE),
                ffmpeg_info=ffmpeg_info,
                on_progress=emit,
                cancel_event=cancel_event,
                started=started,
                allow_web_image_fallback=False,
            )
            if gal_result.success or gal_result.error_category == "cancelled":
                return _finish(gal_result)

        # Tier-2b fallback: HTML5 / OpenGraph / JSON-LD / Direct stream extraction
        if effective_request.allow_fallback_extractor and _should_try_fallback_extractor(
            primary_error
        ):
            emit(
                ProgressEvent(
                    status="fallback",
                    message="Primary extractor unsupported; scanning webpage for embedded media...",
                )
            )
            fallback_result = self._run_fallback_download(
                yt_dlp=yt_dlp,
                url=url,
                request=effective_request,
                ffmpeg_info=ffmpeg_info,
                on_progress=emit,
                cancel_event=cancel_event,
                platform=platform,
                started=started,
            )
            if fallback_result is not None:
                return _finish(fallback_result)

        emit(ProgressEvent(status="error", message=str(primary_error)))
        return _finish(
            self._failure_result(url, effective_request, platform, started, primary_error)
        )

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

        try:
            for idx, raw_url in enumerate(urls, start=1):
                if cancel_event is not None and cancel_event.is_set():
                    break

                item_req = replace(
                    template_request,
                    url=raw_url,
                    auto_delete_cookies_file=False,
                )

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
        finally:
            if (
                template_request.auto_delete_cookies_file
                and template_request.cookies_file is not None
                and summary.failed == 0
                and summary.succeeded > 0
                and not any(r.failed_items for r in summary.results)
                and not (cancel_event is not None and cancel_event.is_set())
            ):
                _cleanup_cookies_file(template_request.cookies_file)

        return summary

    def _import_ytdlp(self) -> Any:
        activate_engine_overlay()
        with contextlib.suppress(Exception):
            resolve_and_expose_js_runtime()
        try:
            import yt_dlp

            return yt_dlp
        except ImportError as exc:
            raise MissingDependencyError(
                "yt-dlp is not installed.",
                suggestion="Install it with: pip install 'yt-dlp[default]'",
                original_error=exc,
            ) from exc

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
        _subtitle_retry_stage: int = 0,
        _subtitle_plan: SubtitlePlan | None = None,
    ) -> DownloadResult | OmniDLError:
        return run_ytdlp_download(
            yt_dlp=yt_dlp,
            url=url,
            request=request,
            ffmpeg_info=ffmpeg_info,
            on_progress=on_progress,
            cancel_event=cancel_event,
            impersonate_target=impersonate_target,
            platform=platform,
            started=started,
            normalize_clip_fn=self._normalize_clipped_container,
            compat_mp4_fn=self._ensure_whatsapp_compatible_mp4,
            _subtitle_retry_stage=_subtitle_retry_stage,
            _subtitle_plan=_subtitle_plan,
        )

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

        page_origin = _origin_tuple(url)
        for candidate in fb.candidates[:3]:
            if cancel_event is not None and cancel_event.is_set():
                return self._failure_result(
                    url,
                    request,
                    platform,
                    started,
                    DownloadCancelledError("Download cancelled by user."),
                )
            try:
                validate_http_url(candidate, resolve_dns=not bool(request.proxy))
            except ValueError:
                continue
            cand_origin = _origin_tuple(candidate)
            same_origin = cand_origin == page_origin
            sub_req = replace(
                request,
                url=candidate,
                allow_fallback_extractor=False,
                # Never forward user cookies to third-party origins extracted from arbitrary webpages
                cookies_file=request.cookies_file if same_origin else None,
                cookies_from_browser=request.cookies_from_browser if same_origin else None,
            )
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

        out_dir = Path(request.output_dir).expanduser()
        for candidate in fb.candidates[:2]:
            staging_dir = create_staging_dir(out_dir)
            try:
                saved = download_direct_stream(
                    candidate,
                    staging_dir,
                    fb.title,
                    referer=url,
                    proxy=request.proxy,
                    overwrite=True,
                    on_progress=on_progress,
                    cancel_event=cancel_event,
                )
                final_staged = saved
                if (
                    request.mode == DownloadMode.AUDIO
                    and ffmpeg_info.available
                    and ffmpeg_info.ffmpeg_path
                ):
                    final_staged = self._convert_to_audio(
                        saved,
                        ffmpeg_info.ffmpeg_path,
                        request.audio_format,
                        request.audio_bitrate,
                        cancel_event=cancel_event,
                    )
                elif (
                    request.mode == DownloadMode.VIDEO
                    and request.compat_mp4
                    and ffmpeg_info.available
                    and ffmpeg_info.ffmpeg_path
                ):
                    final_staged = self._ensure_whatsapp_compatible_mp4(
                        saved,
                        ffmpeg_info.ffmpeg_path,
                        ffmpeg_info.ffprobe_path,
                        cancel_event=cancel_event,
                        on_status=lambda msg: on_progress(
                            ProgressEvent(status="postprocessing", percent=100.0, message=msg)
                        ),
                    )
                final_file = commit_staged_file(
                    final_staged,
                    out_dir,
                    staging_root=staging_dir,
                    overwrite=request.overwrite,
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
            finally:
                cleanup_staging_dir(staging_dir)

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
