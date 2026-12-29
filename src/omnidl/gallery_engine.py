"""Universal Image, Album & Gallery download engine powered by gallery-dl + direct web fallback.

Supports 300+ image/gallery platforms (Instagram public & private posts/albums/stories/highlights,
X/Twitter photos, Reddit galleries, Pinterest, TikTok photo slideshows, Imgur, Pixiv, DeviantArt,
Flickr, ArtStation, Tumblr, etc.), plus anonymous public Instagram carousels, direct image URLs,
and generic OpenGraph webpage images.
"""

from __future__ import annotations

import contextlib
import logging
import re
import threading
import time
import urllib.request
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import __version__
from .errors import (
    AuthenticationRequiredError,
    DownloadCancelledError,
    MissingDependencyError,
    OmniDLError,
    UnavailableMediaError,
    classify_error,
)
from .ffmpeg_resolver import FFmpegInfo
from .instagram_public import (
    PublicInstagramAlbum,
    extract_instagram_post_shortcode,
    fetch_instagram_public_album,
    is_instagram_story_url,
)
from .media_processor import (
    convert_to_audio,
    ensure_whatsapp_compatible_mp4,
    merge_video_and_audio,
)
from .models import (
    AudioFormat,
    DownloadMode,
    DownloadRequest,
    DownloadResult,
    ImageFormat,
    MediaInfo,
    PlaylistEntry,
    ProgressEvent,
)
from .staging import cleanup_staging_dir, commit_staged_file, create_staging_dir
from .updater import activate_engine_overlay
from .url_utils import (
    IMAGE_EXTENSIONS,
    detect_platform,
    is_direct_image_url,
    normalize_url,
    parse_browser_cookie_spec,
    parse_playlist_items,
    sanitize_filename,
)
from .web_image_fallback import (
    BROWSER_UA as _BROWSER_UA,
)
from .web_image_fallback import (
    build_ssl_opener as _build_ssl_opener,
)
from .web_image_fallback import (
    cleanup_new_files as _cleanup_new_files,
)
from .web_image_fallback import (
    convert_image_file,
    download_single_direct_image,
    extract_web_page_images,
)
from .web_image_fallback import (
    snapshot_existing_files as _snapshot_existing_files,
)

_LOGGER = logging.getLogger("omnidl.gallery")
_GALLERY_LOCK = threading.RLock()

_PROBE_MAX_ITEMS = 200
_MAX_PUBLIC_VIDEO_BYTES = 500 * 1024 * 1024
_VIDEO_EXTS = frozenset({"mp4", "webm", "mov", "mkv", "m4v"})
_AUDIO_EXTS = frozenset({"m4a", "mp3", "opus", "aac", "ogg", "wav", "flac"})


@dataclass(frozen=True)
class GalleryItemMeta:
    index: int
    url: str
    title: str
    ext: str = ""
    width: int | None = None
    height: int | None = None
    is_video: bool = False
    is_audio: bool = False
    thumb_url: str | None = None


class _GalleryLogCapture(logging.Handler):
    """Captures gallery-dl warnings/errors so failures surface clean actionable messages."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.warnings: list[str] = []
        self.errors: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage().strip()
        if not msg:
            return
        if record.levelno >= logging.ERROR:
            self.errors.append(msg)
        elif record.levelno >= logging.WARNING:
            self.warnings.append(msg)


def _extract_web_page_images(
    url: str,
    *,
    proxy: str | None = None,
    timeout: float = 15.0,
) -> tuple[str, list[str]]:
    return extract_web_page_images(
        url,
        proxy=proxy,
        timeout=timeout,
        opener_factory=_build_ssl_opener,
    )


def _download_single_direct_image(
    img_url: str,
    dest_dir: Path,
    stem: str,
    *,
    referer: str | None = None,
    proxy: str | None = None,
    overwrite: bool = False,
    image_format: ImageFormat = ImageFormat.ORIGINAL,
    cancel_event: threading.Event | None = None,
) -> Path:
    return download_single_direct_image(
        img_url,
        dest_dir,
        stem,
        referer=referer,
        proxy=proxy,
        overwrite=overwrite,
        image_format=image_format,
        cancel_event=cancel_event,
        opener_factory=_build_ssl_opener,
    )


def _import_gallery_dl() -> Any:
    activate_engine_overlay()
    try:
        import gallery_dl

        return gallery_dl
    except ImportError as exc:
        raise MissingDependencyError(
            "gallery-dl is not installed.",
            suggestion="Install it with: pip install 'gallery-dl>=1.28.0'",
            original_error=exc,
        ) from exc


def has_gallery_dl_extractor(url: str) -> bool:
    """Return True if gallery-dl has a built-in site extractor matching this URL (lock-free)."""
    try:
        gdl = _import_gallery_dl()
        list_classes = getattr(gdl.extractor, "_list_classes", None)
        if callable(list_classes):
            return any(bool(cls.pattern.match(url)) for cls in list_classes())
        with _GALLERY_LOCK:
            return gdl.extractor.find(url) is not None
    except Exception:
        return False


def _configure_gallery_dl(
    gdl: Any,
    *,
    output_dir: Path,
    cookies_file: Path | None = None,
    cookies_from_browser: str | None = None,
    proxy: str | None = None,
    rate_limit: str | None = None,
    overwrite: bool = False,
    use_subfolder: bool = False,
) -> None:
    """Reset and apply isolated gallery-dl config BEFORE extractor.find() is called.

    gallery-dl reads `("extractor",), "cookies"` inside Extractor.__init__():
      - `str` path  -> Netscape cookies.txt
      - `list[str]` -> browser cookie extraction (e.g. ["firefox"], ["chrome"], ["edge"])
    """
    cfg = gdl.config
    cfg.clear()
    cfg.set(("output",), "mode", "null")
    cfg.set(("extractor",), "base-directory", str(output_dir))
    cfg.set(("extractor",), "directory", ["{_omnidl_dir}"] if use_subfolder else [])
    cfg.set(("extractor",), "filename", "{_omnidl_stem}.{extension}")
    cfg.set(("extractor",), "skip", not overwrite)
    cfg.set(("extractor",), "retries", 2)
    cfg.set(("extractor",), "timeout", 20.0)
    cfg.set(("extractor",), "sleep-429", 4.0)
    cfg.set(("downloader",), "retries", 2)
    cfg.set(("downloader",), "timeout", 20.0)
    cfg.set(("downloader",), "sleep-429", 4.0)
    cfg.set(("downloader",), "progress", 0.25)
    cfg.set(("extractor", "instagram"), "include", "posts,reels,stories,highlights")

    # Always clear gallery-dl's process-wide browser cookie cache so cookies never leak to unauthenticated runs
    cache = getattr(getattr(gdl.extractor, "common", None), "CACHE_COOKIES", None)
    if isinstance(cache, dict):
        cache.clear()

    if cookies_from_browser:
        spec = parse_browser_cookie_spec(cookies_from_browser)
        if spec:
            cfg.set(("extractor",), "cookies", list(spec))
    elif cookies_file:
        cfg.set(("extractor",), "cookies", str(Path(cookies_file).expanduser()))

    if proxy:
        cfg.set(("extractor",), "proxy", proxy)

    if rate_limit:
        cfg.set(("downloader",), "rate", rate_limit)


def _apply_extractor_overrides(gdl: Any, ext_obj: Any, *, is_download: bool = False) -> None:
    """Apply site-specific policy defaults (e.g. Wikimedia compliant UA & polite download spacing)."""
    basecat = str(getattr(ext_obj, "basecategory", "") or "").lower()
    cat = str(getattr(ext_obj, "category", "") or "").lower()
    if basecat == "wikimedia" or cat in {"wikimedia", "wikipedia"}:
        ext_obj.useragent = f"OmniDL/{__version__} (https://github.com/0kero/omnidl) gallery-dl"
        if is_download and cat:
            gdl.config.set(("extractor", cat), "sleep", 0.45)


def _cancellable_wait_seconds(
    seconds: float,
    reason: str,
    *,
    gdl: Any,
    cancel_event: threading.Event | None,
    emit: Callable[[ProgressEvent], None],
    item_label: list[str],
    item_idx: list[int],
    item_total: int | None,
) -> None:
    """Sleep in short interruptible slices while reporting live countdown status to the UI."""
    if seconds <= 0:
        return
    if cancel_event is not None and cancel_event.is_set():
        raise gdl.exception.TerminateExtraction()
    end = time.monotonic() + float(seconds)
    last_report = 0.0
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise gdl.exception.TerminateExtraction()
        rem = end - time.monotonic()
        if rem <= 0:
            return
        now = time.monotonic()
        if seconds >= 1.5 and (now - last_report) >= 1.0:
            last_report = now
            emit(
                ProgressEvent(
                    status="downloading",
                    filename=item_label[0] or None,
                    message=f"Waiting {max(1, int(round(rem)))}s ({reason})...",
                    item_index=item_idx[0] or None,
                    item_total=item_total,
                )
            )
        slice_sec = min(0.12, rem)
        if cancel_event is not None:
            if cancel_event.wait(slice_sec):
                raise gdl.exception.TerminateExtraction()
        else:
            time.sleep(slice_sec)


def _extract_kw_author(kwdict: dict[str, Any]) -> str | None:
    for key in ("username", "uploader", "author", "user", "owner", "artist", "account"):
        val = kwdict.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            for sub in ("username", "name", "nick", "display_name", "login"):
                sval = val.get(sub)
                if isinstance(sval, str) and sval.strip():
                    return sval.strip()
    return None


def _extract_kw_title(kwdict: dict[str, Any], *, fallback: str) -> str:
    for key in ("title", "description", "caption", "content", "summary", "text", "board_name"):
        val = kwdict.get(key)
        if isinstance(val, str) and val.strip():
            first_line = val.strip().splitlines()[0].strip()
            clean = re.sub(r"\s+", " ", first_line)
            if len(clean) > 85:
                clean = clean[:82].rstrip() + "..."
            if clean:
                return clean
    return fallback


def _build_clean_item_stem(
    kwdict: dict[str, Any],
    *,
    platform: str,
    item_index: int,
    used_stems: set[str],
) -> str:
    author = _extract_kw_author(kwdict)
    raw_title = _extract_kw_title(kwdict, fallback="")
    category = str(kwdict.get("subcategory") or kwdict.get("category") or platform).strip()

    if author and raw_title and author.lower() not in raw_title.lower():
        base = f"{author} - {raw_title}"
    elif raw_title:
        base = raw_title
    elif author:
        base = f"{author} - {category.title()}"
    else:
        base = f"{platform} Image"

    stem = sanitize_filename(base, max_length=110)
    candidate = (
        stem
        if item_index == 1 and stem.lower() not in used_stems
        else f"{stem} ({item_index:02d})"
    )
    suffix_counter = item_index
    while candidate.lower() in used_stems:
        suffix_counter += 1
        candidate = f"{stem} ({suffix_counter:02d})"
    used_stems.add(candidate.lower())
    return candidate


def _resolve_result_mode(requested_mode: DownloadMode, files: list[Path]) -> DownloadMode:
    if requested_mode == DownloadMode.AUDIO:
        return DownloadMode.AUDIO
    has_video = any(p.suffix.lower().lstrip(".") in _VIDEO_EXTS for p in files)
    has_image = any(p.suffix.lower() in IMAGE_EXTENSIONS for p in files)
    if has_video and not has_image:
        return DownloadMode.VIDEO
    return DownloadMode.IMAGE


def _public_ig_album_to_media_info(url: str, album: PublicInstagramAlbum) -> MediaInfo | None:
    if not album.slides or not any(not s.is_video for s in album.slides):
        return None
    count = len(album.slides)
    entries = [
        PlaylistEntry(
            index=s.index,
            title=f"{'Video' if s.is_video else 'Photo'} #{s.index}"
            + (f" ({s.width}x{s.height})" if s.width and s.height else ""),
            url=s.url,
        )
        for s in album.slides
    ]
    first_thumb = next((s.url for s in album.slides if not s.is_video), album.slides[0].url)
    return MediaInfo(
        url=url,
        title=album.title,
        uploader=album.uploader,
        platform="Instagram",
        is_playlist=count > 1,
        playlist_count=count if count > 1 else None,
        playlist_entries=entries if count > 1 else [],
        thumbnail_url=first_thumb,
        webpage_url=url,
        media_kind="image",
        extractor="omnidl-instagram-public",
    )


def _postprocess_gallery_files(
    files: list[Path],
    *,
    mode: DownloadMode = DownloadMode.IMAGE,
    audio_format: AudioFormat = AudioFormat.MP3,
    audio_bitrate: str = "192",
    compat_mp4: bool,
    ffmpeg_info: FFmpegInfo | None,
    on_progress: Callable[[ProgressEvent], None],
    cancel_event: threading.Event | None,
) -> list[Path]:
    """Merge any separated DASH video+audio pair, extract audio if Audio Only, or ensure WhatsApp MP4."""
    if not files or ffmpeg_info is None or not ffmpeg_info.available or not ffmpeg_info.ffmpeg_path:
        return files

    out = list(files)

    videos = [p for p in out if p.is_file() and p.suffix.lower().lstrip(".") in _VIDEO_EXTS]
    audios = [p for p in out if p.is_file() and p.suffix.lower().lstrip(".") in _AUDIO_EXTS]
    if len(videos) == 1 and len(audios) == 1 and len(out) == 2:
        on_progress(
            ProgressEvent(
                status="postprocessing",
                percent=100.0,
                message="Merging separated video & audio tracks...",
            )
        )
        merged = merge_video_and_audio(
            videos[0],
            audios[0],
            ffmpeg_info.ffmpeg_path,
            cancel_event=cancel_event,
        )
        out = [merged]

    if mode == DownloadMode.AUDIO:
        audio_out: list[Path] = []
        for fpath in out:
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user.")
            ext_no_dot = fpath.suffix.lower().lstrip(".")
            if fpath.is_file() and ext_no_dot in (_VIDEO_EXTS | _AUDIO_EXTS):
                on_progress(
                    ProgressEvent(
                        status="postprocessing",
                        percent=100.0,
                        filename=fpath.name,
                        message=f"Extracting {audio_format.value.upper()} audio...",
                    )
                )
                converted = convert_to_audio(
                    fpath,
                    ffmpeg_info.ffmpeg_path,
                    audio_format,
                    audio_bitrate,
                    cancel_event=cancel_event,
                )
                audio_out.append(converted)
            elif fpath.is_file() and fpath.suffix.lower() in IMAGE_EXTENSIONS:
                fpath.unlink(missing_ok=True)
        return audio_out

    if compat_mp4 and ffmpeg_info.ffprobe_path:
        final_files: list[Path] = []
        for fpath in out:
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user.")
            if fpath.is_file() and fpath.suffix.lower().lstrip(".") in _VIDEO_EXTS:
                compat = ensure_whatsapp_compatible_mp4(
                    fpath,
                    ffmpeg_info.ffmpeg_path,
                    ffmpeg_info.ffprobe_path,
                    cancel_event=cancel_event,
                    on_status=lambda msg: on_progress(
                        ProgressEvent(status="postprocessing", percent=100.0, message=msg)
                    ),
                )
                final_files.append(compat)
            else:
                final_files.append(fpath)
        out = final_files

    return out


def _finalize_downloaded_files(
    files: list[Path],
    *,
    request: DownloadRequest,
    url: str,
    platform: str,
    title: str,
    extractor_used: str,
    t0: float,
    ffmpeg_info: FFmpegInfo | None,
    emit: Callable[[ProgressEvent], None],
    cancel_event: threading.Event | None,
    finished_msg: str,
    dest_dir: Path | None = None,
    staging_root: Path | None = None,
    already_committed: set[Path] | None = None,
) -> DownloadResult:
    """Shared postprocessing, staging commit, and DownloadResult builder."""
    if request.mode == DownloadMode.AUDIO and (
        ffmpeg_info is None or not ffmpeg_info.available or not ffmpeg_info.ffmpeg_path
    ):
        return DownloadResult(
            success=False,
            url=url,
            mode=DownloadMode.AUDIO,
            platform=platform,
            extractor_used=extractor_used,
            elapsed_seconds=time.monotonic() - t0,
            error_category="missing_dependency",
            error_message="FFmpeg is required to extract audio from media.",
            suggestion="Run 'omnidl doctor --bootstrap-ffmpeg' or install FFmpeg.",
        )

    pre_done = already_committed or set()
    to_process = [p for p in files if p not in pre_done]
    newly_processed = (
        _postprocess_gallery_files(
            to_process,
            mode=request.mode,
            audio_format=request.audio_format,
            audio_bitrate=request.audio_bitrate,
            compat_mp4=request.compat_mp4,
            ffmpeg_info=ffmpeg_info,
            on_progress=emit,
            cancel_event=cancel_event,
        )
        if to_process
        else []
    )
    processed: list[Path] = []
    if pre_done:
        for p in files:
            if p in pre_done:
                processed.append(p)
        processed.extend(newly_processed)
    else:
        processed = newly_processed
    if not processed and request.mode == DownloadMode.AUDIO:
        return DownloadResult(
            success=False,
            url=url,
            mode=DownloadMode.AUDIO,
            platform=platform,
            extractor_used=extractor_used,
            elapsed_seconds=time.monotonic() - t0,
            error_category="unavailable",
            error_message="No video/audio item found to extract audio from (selected items are photos only).",
            suggestion="Switch to Image or Video mode to download photo items.",
        )

    if dest_dir is not None and staging_root is not None:
        committed: list[Path] = []
        for fpath in processed:
            committed.append(
                commit_staged_file(
                    fpath,
                    dest_dir,
                    staging_root=staging_root,
                    overwrite=request.overwrite,
                )
            )
        processed = committed

    result_mode = _resolve_result_mode(request.mode, processed)
    emit(
        ProgressEvent(
            status="finished",
            percent=100.0,
            filename=processed[0].name,
            message=finished_msg.format(count=len(processed)),
        )
    )
    return DownloadResult(
        success=True,
        url=url,
        mode=result_mode,
        platform=platform,
        title=title,
        output_files=processed,
        extractor_used=extractor_used,
        elapsed_seconds=time.monotonic() - t0,
    )


def _download_instagram_public_album(
    *,
    url: str,
    request: DownloadRequest,
    out_dir: Path,
    staging_dir: Path,
    selected_indices: set[int] | None,
    existing_snapshot: set[str],
    ffmpeg_info: FFmpegInfo | None,
    emit: Callable[[ProgressEvent], None],
    cancel_event: threading.Event | None,
    t0: float,
) -> DownloadResult | None:
    """Download public Instagram /p/ or /tv/ slides anonymously inside isolated staging_dir."""
    pub_album = fetch_instagram_public_album(url, proxy=request.proxy)
    if pub_album is None:
        return None
    filtered_slides = (
        [s for s in pub_album.slides if s.index in selected_indices]
        if selected_indices is not None
        else pub_album.slides
    )
    if not filtered_slides:
        return None

    total = len(filtered_slides)
    staged_target_dir = (
        staging_dir / sanitize_filename(pub_album.title, max_length=90)
        if (total > 1 and request.playlist_subfolder)
        else staging_dir
    )
    local_saved: list[Path] = []
    committed_local: list[Path] = []
    try:
        for pos, slide in enumerate(filtered_slides, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user.")
            stem = pub_album.title if total == 1 else f"{pub_album.title} ({slide.index:02d})"
            emit(
                ProgressEvent(
                    status="downloading",
                    percent=(pos - 1) / max(1, total) * 100.0,
                    filename=stem,
                    message=f"[{pos}/{total}] Downloading {'video' if slide.is_video else 'photo'}...",
                    item_index=pos,
                    item_total=total,
                )
            )
            if slide.is_video:
                opener = _build_ssl_opener(request.proxy)
                req_v = urllib.request.Request(slide.url, headers={"User-Agent": _BROWSER_UA})
                staged_target_dir.mkdir(parents=True, exist_ok=True)
                out_v = staged_target_dir / f"{sanitize_filename(stem, max_length=120)}.mp4"
                tmp_v = out_v.with_suffix(".mp4.part")
                try:
                    with opener.open(req_v, timeout=30.0) as resp:
                        ctype = (resp.headers.get("Content-Type") or "").lower()
                        if ctype and any(
                            ctype.startswith(bad)
                            for bad in ("text/", "application/json", "application/xml", "image/")
                        ):
                            raise ValueError(
                                f"Unexpected Content-Type '{ctype}' for Instagram video stream."
                            )
                        expected_len = 0
                        raw_cl = resp.headers.get("Content-Length")
                        if raw_cl:
                            try:
                                expected_len = int(raw_cl)
                            except ValueError:
                                expected_len = 0
                            if expected_len <= 0:
                                raise ValueError("Instagram video response has empty Content-Length.")
                            if expected_len > _MAX_PUBLIC_VIDEO_BYTES:
                                raise ValueError(
                                    f"Instagram video exceeds size cap ({expected_len} bytes)."
                                )
                        bytes_written = 0
                        with tmp_v.open("wb") as fh:
                            while True:
                                if cancel_event is not None and cancel_event.is_set():
                                    raise DownloadCancelledError("Download cancelled by user.")
                                chunk = resp.read(64 * 1024)
                                if not chunk:
                                    break
                                bytes_written += len(chunk)
                                if bytes_written > _MAX_PUBLIC_VIDEO_BYTES:
                                    raise ValueError("Instagram video stream exceeded size cap.")
                                fh.write(chunk)
                        if bytes_written <= 0:
                            raise ValueError("Instagram video stream returned 0 bytes.")
                        if expected_len > 0 and bytes_written < expected_len:
                            raise ValueError(
                                f"Truncated Instagram video ({bytes_written} < {expected_len} bytes)."
                            )
                    tmp_v.replace(out_v)
                except Exception:
                    tmp_v.unlink(missing_ok=True)
                    raise
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelledError("Download cancelled by user.")
                if request.mode != DownloadMode.AUDIO:
                    if (
                        request.compat_mp4
                        and ffmpeg_info is not None
                        and ffmpeg_info.available
                        and ffmpeg_info.ffmpeg_path is not None
                    ):
                        out_v = ensure_whatsapp_compatible_mp4(
                            out_v,
                            ffmpeg_info.ffmpeg_path,
                            ffmpeg_info.ffprobe_path,
                            cancel_event=cancel_event,
                            on_status=lambda msg: emit(
                                ProgressEvent(status="postprocessing", percent=100.0, message=msg)
                            ),
                        )
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelledError("Download cancelled by user.")
                    out_v = commit_staged_file(
                        out_v,
                        out_dir,
                        staging_root=staging_dir,
                        overwrite=request.overwrite,
                    )
                    committed_local.append(out_v)
                local_saved.append(out_v)
            else:
                saved_photo = _download_single_direct_image(
                    slide.url,
                    staged_target_dir,
                    stem,
                    referer=None,
                    proxy=request.proxy,
                    overwrite=True,
                    image_format=request.image_format,
                    cancel_event=cancel_event,
                )
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelledError("Download cancelled by user.")
                if request.mode == DownloadMode.IMAGE:
                    saved_photo = commit_staged_file(
                        saved_photo,
                        out_dir,
                        staging_root=staging_dir,
                        overwrite=request.overwrite,
                    )
                    committed_local.append(saved_photo)
                local_saved.append(saved_photo)
        if not local_saved:
            return None
        return _finalize_downloaded_files(
            local_saved,
            request=request,
            url=url,
            platform="Instagram",
            title=pub_album.title,
            extractor_used="omnidl-instagram-public",
            t0=t0,
            ffmpeg_info=ffmpeg_info,
            emit=emit,
            cancel_event=cancel_event,
            finished_msg="Saved {count} Instagram item(s).",
            dest_dir=out_dir,
            staging_root=staging_dir,
            already_committed=set(committed_local),
        )
    except DownloadCancelledError:
        uncommitted = [p for p in local_saved if p not in committed_local]
        _cleanup_new_files(uncommitted, existing_snapshot)
        raise
    except Exception as exc:
        if committed_local:
            uncommitted = [p for p in local_saved if p not in committed_local]
            _cleanup_new_files(uncommitted, existing_snapshot)
            warn = (
                f"Saved {len(committed_local)} of {total} Instagram item(s) before an error occurred: "
                f"{exc}"
            )
            emit(
                ProgressEvent(
                    status="finished",
                    percent=100.0,
                    filename=committed_local[0].name,
                    message=warn,
                )
            )
            return DownloadResult(
                success=True,
                url=url,
                mode=_resolve_result_mode(request.mode, committed_local),
                platform="Instagram",
                title=pub_album.title,
                output_files=list(committed_local),
                extractor_used="omnidl-instagram-public",
                elapsed_seconds=time.monotonic() - t0,
                warning_message=warn,
                failed_items=[str(exc)],
            )
        raise


def _cancelled_result(
    url: str,
    mode: DownloadMode,
    platform: str,
    extractor_used: str,
    t0: float,
    output_files: list[Path] | None = None,
) -> DownloadResult:
    return DownloadResult(
        success=False,
        url=url,
        mode=mode,
        platform=platform,
        output_files=list(output_files) if output_files else [],
        extractor_used=extractor_used,
        elapsed_seconds=time.monotonic() - t0,
        error_category="cancelled",
        error_message="Download cancelled by user.",
    )


def probe_gallery(
    raw_url: str,
    *,
    cookies_file: Path | None = None,
    cookies_from_browser: str | None = None,
    proxy: str | None = None,
    max_items: int = _PROBE_MAX_ITEMS,
) -> MediaInfo | None:
    """Inspect a URL via gallery-dl (or anonymous public Instagram / direct image fallback)."""
    url = normalize_url(raw_url)
    platform = detect_platform(url)
    has_cookies = bool(cookies_file or cookies_from_browser)
    is_story_url = is_instagram_story_url(url)
    ig_shortcode = extract_instagram_post_shortcode(url)

    if is_story_url and not has_cookies:
        raise AuthenticationRequiredError(
            "Instagram Stories require a logged-in Instagram session.",
            category="auth_required",
            suggestion=(
                "Select 'Cookies: Firefox' or export a Netscape cookies.txt while logged into "
                "instagram.com, then Inspect again."
            ),
        )

    # Fast-path for public Instagram /p/ photo posts when no cookies are configured
    if not has_cookies and ig_shortcode is not None:
        pub_album = fetch_instagram_public_album(url, proxy=proxy)
        if pub_album is not None:
            info = _public_ig_album_to_media_info(url, pub_album)
            if info is not None:
                return info

    # Tier 1: gallery-dl native extractor probe (configure BEFORE extractor.find()!)
    try:
        gdl = _import_gallery_dl()
        items: list[GalleryItemMeta] = []
        title = ""
        uploader: str | None = None
        extractor_name = "gallery-dl"
        log_cap = _GalleryLogCapture()

        with _GALLERY_LOCK:
            try:
                _configure_gallery_dl(
                    gdl,
                    output_dir=Path.cwd(),
                    cookies_file=cookies_file,
                    cookies_from_browser=cookies_from_browser,
                    proxy=proxy,
                )
                ext_obj = gdl.extractor.find(url)
                if ext_obj is not None:
                    _apply_extractor_overrides(gdl, ext_obj, is_download=False)
                    ext_cat = str(getattr(ext_obj, "category", "") or "")
                    probe_loggers = [
                        logging.getLogger(n) for n in {ext_cat, "download", "gallery-dl"} if n
                    ]
                    for lg in probe_loggers:
                        lg.addHandler(log_cap)
                    try:
                        _base_probe_job: Any = gdl.job.Job

                        class _ProbeJob(_base_probe_job):
                            def handle_directory(self, kwdict: dict[str, Any]) -> None:
                                nonlocal title, uploader
                                if not uploader:
                                    uploader = _extract_kw_author(kwdict)
                                if not title:
                                    title = _extract_kw_title(kwdict, fallback="")

                            def handle_url(self, item_url: str, kwdict: dict[str, Any]) -> None:
                                nonlocal title, uploader
                                if not uploader:
                                    uploader = _extract_kw_author(kwdict)
                                if not title:
                                    title = _extract_kw_title(kwdict, fallback="")
                                ext = str(kwdict.get("extension") or "").lower()
                                is_vid = ext in _VIDEO_EXTS
                                if ext in _AUDIO_EXTS:
                                    return
                                idx = len(items) + 1
                                item_label = _extract_kw_title(
                                    kwdict,
                                    fallback=f"{'Video' if is_vid else 'Photo'} #{idx}",
                                )
                                w = kwdict.get("width")
                                h = kwdict.get("height")
                                thumb_cand: str | None = None
                                if not is_vid:
                                    thumb_cand = item_url
                                else:
                                    for tk in ("display_url", "thumbnail", "preview_url", "poster"):
                                        tv = kwdict.get(tk)
                                        if isinstance(tv, str) and tv.startswith(
                                            ("http://", "https://")
                                        ):
                                            thumb_cand = tv
                                            break
                                items.append(
                                    GalleryItemMeta(
                                        index=idx,
                                        url=item_url,
                                        title=f"{item_label} (#{idx})"
                                        if idx > 1 and item_label == title
                                        else item_label,
                                        ext=ext,
                                        width=int(w) if isinstance(w, int) else None,
                                        height=int(h) if isinstance(h, int) else None,
                                        is_video=is_vid,
                                        thumb_url=thumb_cand,
                                    )
                                )
                                if len(items) >= max_items:
                                    raise gdl.exception.StopExtraction()

                            def handle_queue(self, q_url: str, kwdict: dict[str, Any]) -> None:
                                if len(items) >= max_items:
                                    raise gdl.exception.StopExtraction()
                                sub = gdl.extractor.find(q_url)
                                if sub is not None:
                                    sub_job = _ProbeJob(sub, parent=self)
                                    sub_job.run()

                        pj = _ProbeJob(ext_obj)
                        extractor_name = f"gallery-dl:{ext_cat or 'web'}"
                        pj.run()
                    finally:
                        for lg in probe_loggers:
                            lg.removeHandler(log_cap)
            finally:
                gdl.config.clear()

        if items:
            has_photos = any(not it.is_video for it in items)
            if not has_photos and not is_story_url:
                return None
            count = len(items)
            final_title = title or (
                f"{uploader} ({platform})" if uploader else f"{platform} Gallery"
            )
            entries = [
                PlaylistEntry(
                    index=it.index,
                    title=f"{'Video' if it.is_video else 'Photo'} #{it.index}"
                    + (f" ({it.width}x{it.height})" if it.width and it.height else ""),
                    url=it.url,
                )
                for it in items
            ]
            first_thumb = next((it.thumb_url for it in items if it.thumb_url), None)
            return MediaInfo(
                url=url,
                title=final_title,
                uploader=uploader,
                platform=platform,
                is_playlist=count > 1,
                playlist_count=count if count > 1 else None,
                playlist_entries=entries if count > 1 else [],
                thumbnail_url=first_thumb,
                webpage_url=url,
                media_kind="image" if has_photos else "video",
                extractor=extractor_name,
            )

        # Fallback to anonymous public Instagram album even if authenticated gallery-dl failed/returned 0
        if ig_shortcode is not None and has_cookies:
            pub_album = fetch_instagram_public_album(url, proxy=proxy)
            if pub_album is not None:
                info = _public_ig_album_to_media_info(url, pub_album)
                if info is not None:
                    return info

        if log_cap.errors:
            raise classify_error(log_cap.errors[-1])

        if is_story_url:
            raise UnavailableMediaError(
                "No active Instagram Stories found (or session cookies expired).",
                suggestion=(
                    "Confirm the account has an active story in your browser and "
                    "re-export fresh instagram.com cookies.txt."
                ),
            )
    except OmniDLError:
        raise
    except Exception as exc:
        _LOGGER.debug("gallery-dl probe failed for %s: %s", url, exc)

    # Tier 2: Direct image URL or webpage OpenGraph image probe
    try:
        page_title, img_urls = _extract_web_page_images(url, proxy=proxy)
        if img_urls:
            count = len(img_urls)
            entries = [
                PlaylistEntry(index=i, title=f"Image #{i}", url=u)
                for i, u in enumerate(img_urls, start=1)
            ]
            return MediaInfo(
                url=url,
                title=page_title,
                platform=platform,
                is_playlist=count > 1,
                playlist_count=count if count > 1 else None,
                playlist_entries=entries if count > 1 else [],
                thumbnail_url=img_urls[0],
                webpage_url=url,
                media_kind="image",
                extractor="omnidl-direct-image" if is_direct_image_url(url) else "omnidl-web-image",
            )
    except Exception as exc:
        _LOGGER.debug("Direct/web image probe failed for %s: %s", url, exc)

    return None


def download_gallery(
    request: DownloadRequest,
    *,
    ffmpeg_info: FFmpegInfo | None = None,
    on_progress: Callable[[ProgressEvent], None] | None = None,
    cancel_event: threading.Event | None = None,
    started: float | None = None,
    allow_web_image_fallback: bool = True,
) -> DownloadResult:
    """Download images/albums/stories via gallery-dl + public Instagram & direct-image fallback."""
    t0 = time.monotonic() if started is None else started
    url = normalize_url(request.url)
    platform = detect_platform(url)
    out_dir = Path(request.output_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    existing_snapshot = _snapshot_existing_files(out_dir)
    has_cookies = bool(request.cookies_file or request.cookies_from_browser)
    ig_shortcode = extract_instagram_post_shortcode(url)

    def _emit(ev: ProgressEvent) -> None:
        if on_progress is not None:
            on_progress(ev)

    if cancel_event is not None and cancel_event.is_set():
        return _cancelled_result(url, request.mode, platform, "gallery-dl", t0)

    if is_instagram_story_url(url) and not has_cookies:
        return DownloadResult(
            success=False,
            url=url,
            mode=request.mode,
            platform="Instagram",
            extractor_used="gallery-dl:instagram",
            elapsed_seconds=time.monotonic() - t0,
            error_category="auth_required",
            error_message="Instagram Stories require a logged-in Instagram session.",
            suggestion="Select 'Cookies: Firefox' or export a Netscape cookies.txt while logged into instagram.com.",
        )

    selected_indices: set[int] | None = None
    max_selected_idx: int | None = None
    if request.playlist_items and request.playlist_items.strip():
        try:
            parsed = parse_playlist_items(request.playlist_items)
        except ValueError as exc:
            return DownloadResult(
                success=False,
                url=url,
                mode=request.mode,
                platform=platform,
                extractor_used="gallery-dl",
                elapsed_seconds=time.monotonic() - t0,
                error_category="invalid_range",
                error_message=str(exc),
                suggestion="Use valid playlist/gallery indices like '1-5' or '1,3,5'.",
            )
        if parsed:
            selected_indices = set(parsed)
            max_selected_idx = max(parsed)

    saved_files: list[Path] = []
    committed_files: list[Path] = []
    title_captured = ""
    extractor_used = "gallery-dl"
    last_error_msg: str | None = None
    staging_dir = create_staging_dir(out_dir)

    try:
        # Fast-path for unauthenticated public Instagram /p/ photo posts & albums
        if not has_cookies and ig_shortcode is not None:
            try:
                pub_res = _download_instagram_public_album(
                    url=url,
                    request=request,
                    out_dir=out_dir,
                    staging_dir=staging_dir,
                    selected_indices=selected_indices,
                    existing_snapshot=existing_snapshot,
                    ffmpeg_info=ffmpeg_info,
                    emit=_emit,
                    cancel_event=cancel_event,
                    t0=t0,
                )
                if pub_res is not None:
                    return pub_res
            except DownloadCancelledError:
                return _cancelled_result(url, request.mode, platform, "omnidl-instagram-public", t0)
            except Exception as exc:
                _LOGGER.debug("Public Instagram album fast-path failed: %s", exc)

        # Tier 1: gallery-dl DownloadJob inside isolated staging_dir (never touches pre-existing user files)
        tier1_partial_errors: list[str] = []
        try:
            gdl = _import_gallery_dl()
            use_subfolder = bool(request.allow_playlist and request.playlist_subfolder)
            with _GALLERY_LOCK:
                try:
                    _configure_gallery_dl(
                        gdl,
                        output_dir=staging_dir,
                        cookies_file=request.cookies_file,
                        cookies_from_browser=request.cookies_from_browser,
                        proxy=request.proxy,
                        rate_limit=request.rate_limit,
                        overwrite=True,
                        use_subfolder=use_subfolder,
                    )
                    ext_obj = gdl.extractor.find(url)
                    if ext_obj is not None:
                        _apply_extractor_overrides(gdl, ext_obj, is_download=True)
                        ext_cat = str(getattr(ext_obj, "category", "") or "")
                        extractor_used = f"gallery-dl:{ext_cat or 'web'}"
                        log_cap = _GalleryLogCapture()
                        dl_loggers = [
                            logging.getLogger(n) for n in {ext_cat, "download", "gallery-dl"} if n
                        ]
                        for lg in dl_loggers:
                            lg.addHandler(log_cap)
                        used_stems: set[str] = set()
                        seen_count = 0
                        last_media_selected = True
                        selected_total = len(selected_indices) if selected_indices else None
                        current_item_label: list[str] = [""]
                        current_item_idx: list[int] = [0]
                        active_res_lock = threading.Lock()
                        active_sessions: list[Any] = []
                        active_responses: deque[Any] = deque(maxlen=4)
                        job_done = threading.Event()

                        def _job_sleep(seconds: float, reason: str = "wait") -> None:
                            _cancellable_wait_seconds(
                                float(seconds or 0.0),
                                str(reason or "wait"),
                                gdl=gdl,
                                cancel_event=cancel_event,
                                emit=_emit,
                                item_label=current_item_label,
                                item_idx=current_item_idx,
                                item_total=selected_total,
                            )

                        def _job_wait(
                            seconds: float | None = None,
                            until: Any = None,
                            adjust: float = 1.0,
                            reason: str = "rate limit",
                        ) -> None:
                            if seconds:
                                secs = float(seconds)
                            elif until is not None:
                                until_ts = (
                                    until.timestamp()
                                    if hasattr(until, "timestamp")
                                    else float(until)
                                )
                                secs = until_ts - time.time()
                            else:
                                return
                            secs += float(adjust or 0.0)
                            if secs > 0.0:
                                _job_sleep(secs, str(reason or "rate limit"))

                        def _hook_session(sess: Any) -> None:
                            if sess is None or getattr(sess, "_omnidl_hooked", False):
                                return
                            sess._omnidl_hooked = True
                            with active_res_lock:
                                active_sessions.append(sess)
                            orig_req = getattr(sess, "request", None)
                            if not callable(orig_req):
                                return

                            def _cancellable_req(*args: Any, **kwargs: Any) -> Any:
                                if cancel_event is not None and cancel_event.is_set():
                                    raise gdl.exception.TerminateExtraction()
                                try:
                                    resp = orig_req(*args, **kwargs)
                                except Exception:
                                    if cancel_event is not None and cancel_event.is_set():
                                        raise gdl.exception.TerminateExtraction() from None
                                    raise
                                with active_res_lock:
                                    active_responses.append(resp)
                                if cancel_event is not None and cancel_event.is_set():
                                    with contextlib.suppress(Exception):
                                        resp.close()
                                    raise gdl.exception.TerminateExtraction()
                                return resp

                            sess.request = _cancellable_req

                        ext_obj.sleep = _job_sleep
                        ext_obj.wait = _job_wait
                        orig_ext_init = getattr(ext_obj, "initialize", None)
                        if callable(orig_ext_init):

                            def _wrapped_ext_init() -> None:
                                orig_ext_init()
                                _hook_session(getattr(ext_obj, "session", None))

                            ext_obj.initialize = _wrapped_ext_init
                        _hook_session(getattr(ext_obj, "session", None))

                        _base_dl_job: Any = gdl.job.DownloadJob

                        class _OmniDLGalleryJob(_base_dl_job):
                            def get_downloader(self, scheme: str) -> Any:
                                dl = super().get_downloader(scheme)
                                if (
                                    dl is None
                                    or getattr(dl, "_omnidl_hooked", False)
                                    or not (hasattr(dl, "session") and hasattr(dl, "receive"))
                                ):
                                    return dl
                                dl._omnidl_hooked = True
                                _hook_session(getattr(dl, "session", None))

                                last_retry_sleep: list[float] = [0.0]
                                orig_retry = getattr(dl, "interval_retry", None)
                                if callable(orig_retry):

                                    def _cancellable_retry(tries: int) -> float:
                                        secs = float(orig_retry(tries) or 0.0)
                                        last_retry_sleep[0] = secs
                                        _job_sleep(secs, "retry")
                                        return 0.0

                                    dl.interval_retry = _cancellable_retry

                                orig_429 = getattr(dl, "interval_429", None)
                                if callable(orig_429):

                                    def _cancellable_429(tries: int) -> float:
                                        secs = float(orig_429(tries) or 0.0)
                                        extra = max(0.0, secs - last_retry_sleep[0])
                                        last_retry_sleep[0] = 0.0
                                        _job_sleep(extra, "site rate limit")
                                        return 0.0

                                    dl.interval_429 = _cancellable_429

                                def _cancellable_receive(
                                    fp: Any,
                                    content: Any,
                                    bytes_total: Any,
                                    bytes_start: int,
                                ) -> int:
                                    rate_fn = getattr(dl, "rate", None)
                                    rate = rate_fn() if callable(rate_fn) else None
                                    write = fp.write
                                    bytes_downloaded = 0
                                    time_start = time.monotonic()
                                    last_emit = 0.0
                                    try:
                                        total_int = int(bytes_total) if bytes_total else 0
                                    except (TypeError, ValueError):
                                        total_int = 0

                                    try:
                                        for data in content:
                                            if cancel_event is not None and cancel_event.is_set():
                                                raise gdl.exception.TerminateExtraction()
                                            if not data:
                                                continue
                                            bytes_downloaded += len(data)
                                            write(data)
                                            now = time.monotonic()
                                            elapsed = max(0.001, now - time_start)
                                            if (now - last_emit) >= 0.12:
                                                last_emit = now
                                                speed = bytes_downloaded / elapsed
                                                cur_total = bytes_start + bytes_downloaded
                                                pct = (
                                                    min(99.9, (cur_total / total_int) * 100.0)
                                                    if total_int > 0
                                                    else None
                                                )
                                                eta = (
                                                    max(0.0, (total_int - cur_total) / speed)
                                                    if total_int > 0 and speed > 0
                                                    else None
                                                )
                                                _emit(
                                                    ProgressEvent(
                                                        status="downloading",
                                                        percent=pct,
                                                        downloaded_bytes=cur_total,
                                                        total_bytes=total_int or None,
                                                        speed_bytes_per_sec=speed,
                                                        eta_seconds=eta,
                                                        filename=current_item_label[0] or None,
                                                        message=f"[{current_item_idx[0]}] Downloading media...",
                                                        item_index=current_item_idx[0] or None,
                                                        item_total=selected_total,
                                                    )
                                                )
                                            if rate:
                                                time_expected = bytes_downloaded / rate
                                                if time_expected > elapsed:
                                                    _job_sleep(
                                                        time_expected - elapsed, "rate limit"
                                                    )
                                    except Exception:
                                        if cancel_event is not None and cancel_event.is_set():
                                            raise gdl.exception.TerminateExtraction() from None
                                        raise

                                    if cancel_event is not None and cancel_event.is_set():
                                        raise gdl.exception.TerminateExtraction()
                                    return bytes_downloaded

                                dl.receive = _cancellable_receive
                                dl._receive_rate = _cancellable_receive
                                return dl

                            def download(self, item_url: str) -> bool:
                                if cancel_event is not None and cancel_event.is_set():
                                    raise gdl.exception.TerminateExtraction()
                                ok = super().download(item_url)
                                if cancel_event is not None and cancel_event.is_set():
                                    raise gdl.exception.TerminateExtraction()
                                return ok

                            def handle_directory(self, kwdict: dict[str, Any]) -> None:
                                nonlocal title_captured
                                if cancel_event is not None and cancel_event.is_set():
                                    raise gdl.exception.TerminateExtraction()
                                if not title_captured:
                                    title_captured = _extract_kw_title(
                                        kwdict,
                                        fallback=_extract_kw_author(kwdict) or f"{platform} Gallery",
                                    )
                                if use_subfolder:
                                    kwdict["_omnidl_dir"] = sanitize_filename(
                                        title_captured or f"{platform} Gallery", max_length=80
                                    )
                                super().handle_directory(kwdict)

                            def handle_url(self, item_url: str, kwdict: dict[str, Any]) -> None:
                                nonlocal seen_count, title_captured, last_media_selected
                                if cancel_event is not None and cancel_event.is_set():
                                    raise gdl.exception.TerminateExtraction()

                                ext = str(kwdict.get("extension") or "").lower()
                                is_companion_audio = ext in _AUDIO_EXTS and seen_count > 0
                                if is_companion_audio:
                                    # Keep companion DASH audio aligned with its parent video selection
                                    if not last_media_selected:
                                        return
                                    current_idx = seen_count
                                else:
                                    seen_count += 1
                                    current_idx = seen_count
                                    if selected_indices is not None:
                                        if max_selected_idx is not None and seen_count > max_selected_idx:
                                            raise gdl.exception.StopExtraction()
                                        if seen_count not in selected_indices:
                                            last_media_selected = False
                                            return
                                    last_media_selected = True

                                if not title_captured:
                                    title_captured = _extract_kw_title(
                                        kwdict,
                                        fallback=_extract_kw_author(kwdict) or f"{platform} Image",
                                    )

                                clean_stem = _build_clean_item_stem(
                                    kwdict,
                                    platform=platform,
                                    item_index=current_idx,
                                    used_stems=used_stems,
                                )
                                kwdict["_omnidl_stem"] = clean_stem
                                current_item_label[0] = clean_stem
                                current_item_idx[0] = current_idx

                                _emit(
                                    ProgressEvent(
                                        status="downloading",
                                        percent=0.0,
                                        filename=clean_stem,
                                        message=f"[{current_idx}] Downloading media...",
                                        item_index=current_idx,
                                        item_total=selected_total,
                                    )
                                )
                                if self.pathfmt and self.pathfmt.realdirectory:
                                    Path(self.pathfmt.realdirectory).mkdir(
                                        parents=True, exist_ok=True
                                    )
                                super().handle_url(item_url, kwdict)

                                if cancel_event is not None and cancel_event.is_set():
                                    raise gdl.exception.TerminateExtraction()

                                if self.pathfmt and self.pathfmt.path:
                                    downloaded_path = Path(self.pathfmt.path)
                                    if downloaded_path.is_file():
                                        final_path = convert_image_file(
                                            downloaded_path,
                                            request.image_format,
                                            overwrite=True,
                                        )
                                        if (
                                            request.mode == DownloadMode.IMAGE
                                            and final_path.suffix.lower() in IMAGE_EXTENSIONS
                                        ):
                                            final_path = commit_staged_file(
                                                final_path,
                                                out_dir,
                                                staging_root=staging_dir,
                                                overwrite=request.overwrite,
                                            )
                                            if final_path not in committed_files:
                                                committed_files.append(final_path)
                                        if final_path not in saved_files:
                                            saved_files.append(final_path)

                        def _cancel_watcher() -> None:
                            while not job_done.is_set():
                                if cancel_event is not None and cancel_event.wait(0.08):
                                    with active_res_lock:
                                        for resp in list(active_responses):
                                            with contextlib.suppress(Exception):
                                                raw = getattr(resp, "raw", None)
                                                if raw is not None:
                                                    raw.close()
                                            with contextlib.suppress(Exception):
                                                resp.close()
                                        for sess in list(active_sessions):
                                            with contextlib.suppress(Exception):
                                                sess.close()
                                    return

                        watcher_thread: threading.Thread | None = None
                        if cancel_event is not None:
                            watcher_thread = threading.Thread(
                                target=_cancel_watcher,
                                name="omnidl-gdl-cancel-watcher",
                                daemon=True,
                            )
                            watcher_thread.start()

                        try:
                            dl_job = _OmniDLGalleryJob(ext_obj)
                            dl_job.run()
                        except gdl.exception.TerminateExtraction:
                            uncommitted = [p for p in saved_files if p not in committed_files]
                            _cleanup_new_files(uncommitted, existing_snapshot)
                            return _cancelled_result(
                                url,
                                request.mode,
                                platform,
                                extractor_used,
                                t0,
                                output_files=committed_files,
                            )
                        finally:
                            job_done.set()
                            if watcher_thread is not None:
                                watcher_thread.join(timeout=0.5)
                            for lg in dl_loggers:
                                lg.removeHandler(log_cap)

                        if log_cap.errors:
                            if not saved_files:
                                last_error_msg = log_cap.errors[-1]
                            else:
                                tier1_partial_errors = list(log_cap.errors[:20])
                finally:
                    gdl.config.clear()

            if saved_files:
                res = _finalize_downloaded_files(
                    saved_files,
                    request=request,
                    url=url,
                    platform=platform,
                    title=title_captured or f"{platform} Gallery",
                    extractor_used=extractor_used,
                    t0=t0,
                    ffmpeg_info=ffmpeg_info,
                    emit=_emit,
                    cancel_event=cancel_event,
                    finished_msg="Saved {count} file(s).",
                    dest_dir=out_dir,
                    staging_root=staging_dir,
                )
                if tier1_partial_errors and res.success:
                    res.failed_items = tier1_partial_errors
                    res.warning_message = (
                        f"Saved {len(res.output_files)} file(s); "
                        f"{len(tier1_partial_errors)} item(s) could not be downloaded."
                    )
                return res
        except MissingDependencyError:
            raise
        except DownloadCancelledError:
            uncommitted = [p for p in saved_files if p not in committed_files]
            _cleanup_new_files(uncommitted, existing_snapshot)
            return _cancelled_result(
                url, request.mode, platform, extractor_used, t0, output_files=committed_files
            )
        except Exception as exc:
            if committed_files:
                uncommitted = [p for p in saved_files if p not in committed_files]
                _cleanup_new_files(uncommitted, existing_snapshot)
                warn = (
                    f"Saved {len(committed_files)} file(s) before an error interrupted the gallery: "
                    f"{exc}"
                )
                _emit(
                    ProgressEvent(
                        status="finished",
                        percent=100.0,
                        filename=committed_files[0].name,
                        message=warn,
                    )
                )
                return DownloadResult(
                    success=True,
                    url=url,
                    mode=_resolve_result_mode(request.mode, committed_files),
                    platform=platform,
                    title=title_captured or f"{platform} Gallery",
                    output_files=list(committed_files),
                    extractor_used=extractor_used,
                    elapsed_seconds=time.monotonic() - t0,
                    warning_message=warn,
                    failed_items=[str(exc)],
                )
            saved_files.clear()
            last_error_msg = str(exc)

        # Tier 1b: If gallery-dl failed/returned 0 on a public Instagram /p/ post, try anonymous GraphQL
        if ig_shortcode is not None and has_cookies:
            try:
                pub_res = _download_instagram_public_album(
                    url=url,
                    request=request,
                    out_dir=out_dir,
                    staging_dir=staging_dir,
                    selected_indices=selected_indices,
                    existing_snapshot=existing_snapshot,
                    ffmpeg_info=ffmpeg_info,
                    emit=_emit,
                    cancel_event=cancel_event,
                    t0=t0,
                )
                if pub_res is not None:
                    return pub_res
            except DownloadCancelledError:
                return _cancelled_result(url, request.mode, platform, "omnidl-instagram-public", t0)
            except Exception:
                pass

        # Tier 2: Direct image URL or webpage OpenGraph image download inside staging_dir
        # (skip in Audio Only mode or when invoked as a Video fallback so cover art never masquerades as a video)
        if not allow_web_image_fallback:
            return DownloadResult(
                success=False,
                url=url,
                mode=request.mode,
                platform=platform,
                extractor_used=extractor_used,
                elapsed_seconds=time.monotonic() - t0,
                error_category="unavailable",
                error_message=last_error_msg or f"No gallery media found on {platform}.",
            )

        if request.mode == DownloadMode.AUDIO:
            return DownloadResult(
                success=False,
                url=url,
                mode=request.mode,
                platform=platform,
                elapsed_seconds=time.monotonic() - t0,
                error_category="unavailable",
                error_message=last_error_msg or f"No audio stream found on {platform}.",
                suggestion="Verify the link contains a video/audio story and valid cookies are selected.",
            )

        try:
            _emit(
                ProgressEvent(
                    status="fallback",
                    message="Extracting direct image / webpage cover...",
                )
            )
            page_title, img_urls = _extract_web_page_images(url, proxy=request.proxy)
            if img_urls:
                filtered = (
                    [u for i, u in enumerate(img_urls, start=1) if i in selected_indices]
                    if selected_indices is not None
                    else img_urls
                )
                total = len(filtered)
                staged_dir = (
                    staging_dir / sanitize_filename(page_title, max_length=90)
                    if (total > 1 and request.playlist_subfolder)
                    else staging_dir
                )
                for idx, img_url in enumerate(filtered, start=1):
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelledError("Download cancelled by user.")
                    stem = page_title if total == 1 else f"{page_title} ({idx:02d})"
                    _emit(
                        ProgressEvent(
                            status="downloading",
                            percent=(idx - 1) / max(1, total) * 100.0,
                            filename=stem,
                            message=f"[{idx}/{total}] Downloading image...",
                            item_index=idx,
                            item_total=total,
                        )
                    )
                    saved_path = _download_single_direct_image(
                        img_url,
                        staged_dir,
                        stem,
                        referer=url,
                        proxy=request.proxy,
                        overwrite=True,
                        image_format=request.image_format,
                        cancel_event=cancel_event,
                    )
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelledError("Download cancelled by user.")
                    committed_p = commit_staged_file(
                        saved_path,
                        out_dir,
                        staging_root=staging_dir,
                        overwrite=request.overwrite,
                    )
                    committed_files.append(committed_p)
                    saved_files.append(committed_p)

                if saved_files:
                    committed_imgs = [
                        commit_staged_file(
                            p,
                            out_dir,
                            staging_root=staging_dir,
                            overwrite=request.overwrite,
                        )
                        for p in saved_files
                    ]
                    _emit(
                        ProgressEvent(
                            status="finished",
                            percent=100.0,
                            filename=committed_imgs[0].name,
                            message=f"Saved {len(committed_imgs)} image(s).",
                        )
                    )
                    return DownloadResult(
                        success=True,
                        url=url,
                        mode=DownloadMode.IMAGE,
                        platform=platform,
                        title=page_title,
                        output_files=committed_imgs,
                        extractor_used="omnidl-direct-image"
                        if is_direct_image_url(url)
                        else "omnidl-web-image",
                        elapsed_seconds=time.monotonic() - t0,
                    )
        except DownloadCancelledError:
            uncommitted = [p for p in saved_files if p not in committed_files]
            _cleanup_new_files(uncommitted, existing_snapshot)
            return _cancelled_result(
                url, request.mode, platform, extractor_used, t0, output_files=committed_files
            )
        except Exception as exc:
            if committed_files:
                uncommitted = [p for p in saved_files if p not in committed_files]
                _cleanup_new_files(uncommitted, existing_snapshot)
                warn = (
                    f"Saved {len(committed_files)} image(s) before an error occurred: {exc}"
                )
                _emit(
                    ProgressEvent(
                        status="finished",
                        percent=100.0,
                        filename=committed_files[0].name,
                        message=warn,
                    )
                )
                return DownloadResult(
                    success=True,
                    url=url,
                    mode=DownloadMode.IMAGE,
                    platform=platform,
                    title=title_captured or f"{platform} Gallery",
                    output_files=list(committed_files),
                    extractor_used="omnidl-direct-image"
                    if is_direct_image_url(url)
                    else "omnidl-web-image",
                    elapsed_seconds=time.monotonic() - t0,
                    warning_message=warn,
                    failed_items=[str(exc)],
                )
            if not last_error_msg:
                last_error_msg = str(exc)

        err = (
            classify_error(last_error_msg)
            if last_error_msg
            else UnavailableMediaError(
                f"No downloadable media found at {url}.",
                suggestion="If this post/story is private or requires login, select Browser Cookies or cookies.txt.",
            )
        )
        return DownloadResult(
            success=False,
            url=url,
            mode=request.mode,
            platform=platform,
            extractor_used=extractor_used,
            elapsed_seconds=time.monotonic() - t0,
            error_category=err.category,
            error_message=str(err),
            suggestion=err.suggestion,
        )
    finally:
        cleanup_staging_dir(staging_dir)
