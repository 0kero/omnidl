"""Core OmniDL download engine — decoupled from CLI and GUI."""

from __future__ import annotations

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
    classify_error,
)
from .fallback_extractor import download_direct_stream, fetch_and_extract_fallback
from .ffmpeg_resolver import FFmpegInfo, ensure_ffmpeg_on_path, resolve_ffmpeg
from .format_selector import SubtitlePlan, build_ytdlp_options
from .history import HistoryStore
from .instagram_media import (
    download_instagram_album,
    download_instagram_stories,
    fetch_instagram_album,
    fetch_instagram_stories,
    is_instagram_post_url,
    is_instagram_story_url,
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
    MediaInfo,
    ProgressEvent,
)
from .probe_service import (
    SilentYtdlpLogger as _SilentYtdlpLogger,
)
from .probe_service import (
    extract_output_paths as _extract_output_paths,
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
from .subtitle_service import is_subtitle_error as _is_subtitle_error
from .subtitle_service import prepare_smart_subtitles
from .updater import activate_engine_overlay
from .url_utils import (
    detect_platform,
    has_playlist_context,
    normalize_url,
    sanitize_filename,
    to_canonical_playlist_url,
)

_LOGGER = logging.getLogger("omnidl.engine")


def preflight_storage_check(
    output_dir: Path,
    *,
    min_free_bytes: int = 50 * 1024 * 1024,
) -> None:
    """Verify output directory is creatable/writable and has reasonable free disk space."""
    target = Path(output_dir).expanduser()
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe_file = target / ".omnidl_write_probe"
        probe_file.write_bytes(b"")
        probe_file.unlink(missing_ok=True)
    except OSError as exc:
        raise StorageError(
            f"Output folder is not writable: {target} ({exc})",
            category="permission_denied",
            suggestion="Choose a writable Save To folder (e.g. Downloads\\OmniDL).",
            original_error=exc,
        ) from exc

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
        return probe_media(
            raw_url,
            import_ytdlp_fn=self._import_ytdlp,
            cookies_from_browser=cookies_from_browser,
            cookies_file=cookies_file,
            proxy=proxy,
            allow_playlist=allow_playlist,
            allow_fallback=allow_fallback,
            fetch_spotify_fn=fetch_spotify_metadata,
            fetch_instagram_fn=fetch_instagram_album,
            fetch_fallback_fn=fetch_and_extract_fallback,
        )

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

        res = self._execute_download(
            request=request,
            started=started,
            emit=_emit,
            cancel_event=cancel_event,
        )
        # Only permanently delete cookies.txt after a genuinely successful download (never on fail/cancel!)
        if (
            request.auto_delete_cookies_file
            and request.cookies_file is not None
            and res.success
            and not res.skipped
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

        def _finish(res: DownloadResult) -> DownloadResult:
            self._save_history(effective_request, res)
            return res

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

        # Tier-2a fallback: Instagram Stories (videos & photos via authenticated web API)
        if (
            effective_request.allow_fallback_extractor
            and is_instagram_story_url(url)
            and primary_error.category
            in ("unavailable", "unsupported_site", "download_failed", "auth_required")
        ):
            emit(
                ProgressEvent(
                    status="fallback",
                    message="Checking Instagram Stories via authenticated API...",
                )
            )
            story_result = self._run_instagram_story_fallback(
                url=url,
                request=effective_request,
                ffmpeg_info=ffmpeg_info,
                on_progress=emit,
                cancel_event=cancel_event,
                platform=platform,
                started=started,
            )
            if story_result is not None:
                return _finish(story_result)

        # Tier-2b fallback: Instagram photo / album extractor
        if (
            effective_request.allow_fallback_extractor
            and effective_request.mode != DownloadMode.AUDIO
            and is_instagram_post_url(url)
            and primary_error.category
            in ("unavailable", "unsupported_site", "download_failed", "auth_required")
        ):
            emit(
                ProgressEvent(
                    status="fallback",
                    message="No video stream found; checking Instagram post for photos/album...",
                )
            )
            ig_result = self._run_instagram_photo_fallback(
                url=url,
                request=effective_request,
                on_progress=emit,
                cancel_event=cancel_event,
                platform=platform,
                started=started,
            )
            if ig_result is not None:
                return _finish(ig_result)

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

                # Defer auto-deletion of cookies_file until the entire batch finishes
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
                and not (cancel_event is not None and cancel_event.is_set())
            ):
                _cleanup_cookies_file(template_request.cookies_file)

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
            ig_kwargs: dict[str, Any] = {
                "cookies_file": request.cookies_file,
                "proxy": request.proxy,
            }
            if request.cookies_from_browser:
                ig_kwargs["cookies_from_browser"] = request.cookies_from_browser
            album = fetch_instagram_album(url, **ig_kwargs)
            if not album or not album.image_urls:
                return None
            saved = download_instagram_album(
                album,
                Path(request.output_dir).expanduser(),
                cookies_file=request.cookies_file,
                proxy=request.proxy,
                overwrite=request.overwrite,
                playlist_items=request.playlist_items,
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

    def _run_instagram_story_fallback(
        self,
        *,
        url: str,
        request: DownloadRequest,
        ffmpeg_info: FFmpegInfo,
        on_progress: Callable[[ProgressEvent], None],
        cancel_event: threading.Event | None,
        platform: str,
        started: float,
    ) -> DownloadResult | None:
        try:
            story_col = fetch_instagram_stories(
                url,
                cookies_file=request.cookies_file,
                cookies_from_browser=request.cookies_from_browser,
                proxy=request.proxy,
            )
            if not story_col or not story_col.items:
                return None
            saved = download_instagram_stories(
                story_col,
                Path(request.output_dir).expanduser(),
                proxy=request.proxy,
                overwrite=request.overwrite,
                playlist_items=request.playlist_items,
                on_progress=on_progress,
                cancel_event=cancel_event,
            )
            if not saved:
                return None

            if (
                request.mode == DownloadMode.VIDEO
                and request.compat_mp4
                and ffmpeg_info.available
                and ffmpeg_info.ffmpeg_path
            ):
                normalized: list[Path] = []
                for fpath in saved:
                    if fpath.suffix.lower() == ".mp4":
                        normalized.append(
                            ensure_whatsapp_compatible_mp4(
                                fpath,
                                ffmpeg_info.ffmpeg_path,
                                ffmpeg_info.ffprobe_path,
                                cancel_event=cancel_event,
                            )
                        )
                    else:
                        normalized.append(fpath)
                saved = normalized

            on_progress(
                ProgressEvent(
                    status="finished",
                    percent=100.0,
                    filename=saved[0].name,
                    message=f"Saved {len(saved)} Instagram story item(s).",
                )
            )
            return DownloadResult(
                success=True,
                url=url,
                mode=request.mode,
                platform=platform,
                title=story_col.title,
                output_files=saved,
                extractor_used="omnidl-instagram-story",
                elapsed_seconds=time.monotonic() - started,
            )
        except (DownloadCancelledError, OmniDLError) as exc:
            return self._failure_result(url, request, platform, started, exc)
        except Exception:
            return None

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

            files = _extract_output_paths(info)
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
                    and _is_subtitle_error(last_err)
                ):
                    on_progress(
                        ProgressEvent(
                            status="retrying",
                            message="Playlist subtitles unavailable or rate-limited; retrying playlist without subtitles...",
                        )
                    )
                    return self._run_ytdlp_download(
                        yt_dlp=yt_dlp,
                        url=url,
                        request=replace(effective_request, subtitles=False),
                        ffmpeg_info=ffmpeg_info,
                        on_progress=on_progress,
                        cancel_event=cancel_event,
                        impersonate_target=impersonate_target,
                        platform=platform,
                        started=started,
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
            # Fail-safe subtitle recovery: never abort the whole video because of a rate-limited/broken caption track
            if (
                effective_request.mode == DownloadMode.VIDEO
                and effective_request.subtitles
                and _is_subtitle_error(err_msg)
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
                    return self._run_ytdlp_download(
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
                    return self._run_ytdlp_download(
                        yt_dlp=yt_dlp,
                        url=url,
                        request=replace(effective_request, subtitles=False),
                        ffmpeg_info=ffmpeg_info,
                        on_progress=on_progress,
                        cancel_event=cancel_event,
                        impersonate_target=impersonate_target,
                        platform=platform,
                        started=started,
                        _subtitle_retry_stage=2,
                        _subtitle_plan=subtitle_plan,
                    )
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

        for candidate in fb.candidates[:2]:
            try:
                saved = download_direct_stream(
                    candidate,
                    Path(request.output_dir).expanduser(),
                    fb.title,
                    referer=url,
                    proxy=request.proxy,
                    overwrite=request.overwrite,
                    on_progress=on_progress,
                    cancel_event=cancel_event,
                )
                final_file = saved
                if (
                    request.mode == DownloadMode.AUDIO
                    and ffmpeg_info.available
                    and ffmpeg_info.ffmpeg_path
                ):
                    final_file = self._convert_to_audio(
                        saved,
                        ffmpeg_info.ffmpeg_path,
                        request.audio_format,
                        request.audio_bitrate,
                        cancel_event=cancel_event,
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
