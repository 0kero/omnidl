"""Universal Image, Album & Gallery download engine powered by gallery-dl + direct web fallback.

Supports 300+ image/gallery platforms (Instagram public & private posts/albums/stories/highlights,
X/Twitter photos, Reddit galleries, Pinterest, TikTok photo slideshows, Imgur, Pixiv, DeviantArt,
Flickr, ArtStation, Tumblr, etc.), plus anonymous public Instagram carousels, direct image URLs,
and generic OpenGraph webpage images.
"""

from __future__ import annotations

import logging
import mimetypes
import os
import re
import ssl
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import certifi
from bs4 import BeautifulSoup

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
from .updater import activate_engine_overlay
from .url_utils import (
    IMAGE_EXTENSIONS,
    detect_platform,
    is_direct_image_url,
    normalize_url,
    parse_playlist_items,
    sanitize_filename,
)

_LOGGER = logging.getLogger("omnidl.gallery")
_GALLERY_LOCK = threading.RLock()

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_IMAGE_MIME_TO_EXT: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/avif": ".avif",
    "image/tiff": ".tiff",
}

_PROBE_MAX_ITEMS = 200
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
    cfg.set(("extractor",), "retries", 3)
    cfg.set(("extractor",), "timeout", 25.0)
    cfg.set(("extractor", "instagram"), "include", "posts,reels,stories,highlights")

    if cookies_from_browser:
        # Clear cached browser cookies so newly logged-in sessions are always picked up
        cache = getattr(getattr(gdl.extractor, "common", None), "CACHE_COOKIES", None)
        if isinstance(cache, dict):
            cache.clear()
        cfg.set(("extractor",), "cookies", [cookies_from_browser.strip().lower()])
    elif cookies_file:
        cfg.set(("extractor",), "cookies", str(Path(cookies_file).expanduser()))

    if proxy:
        cfg.set(("extractor",), "proxy", proxy)

    if rate_limit:
        cfg.set(("downloader",), "rate", rate_limit)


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


def convert_image_file(path: Path, target_format: ImageFormat) -> Path:
    """Convert a downloaded image file to JPG/PNG/WEBP using Pillow (no-op for ORIGINAL or videos)."""
    if target_format == ImageFormat.ORIGINAL or not path.is_file():
        return path

    ext = path.suffix.lower()
    if ext not in IMAGE_EXTENSIONS:
        return path

    target_ext = f".{target_format.value}"
    if ext == target_ext or (target_format == ImageFormat.JPG and ext in (".jpg", ".jpeg")):
        return path

    try:
        from PIL import Image

        dest_path = path.with_suffix(target_ext)
        if dest_path == path:
            return path
        with Image.open(path) as img:
            save_kwargs: dict[str, Any] = {}
            out_img = img
            if target_format == ImageFormat.JPG:
                if img.mode in ("RGBA", "LA", "P"):
                    bg = Image.new("RGB", img.size, (255, 255, 255))
                    rgba = img.convert("RGBA")
                    bg.paste(rgba, mask=rgba.split()[-1])
                    out_img = bg
                elif img.mode != "RGB":
                    out_img = img.convert("RGB")
                save_kwargs = {"quality": 95, "subsampling": 0, "optimize": True}
                pil_fmt = "JPEG"
            elif target_format == ImageFormat.PNG:
                pil_fmt = "PNG"
                save_kwargs = {"optimize": True}
            else:
                pil_fmt = "WEBP"
                save_kwargs = {"quality": 92, "method": 4}

            out_img.save(dest_path, format=pil_fmt, **save_kwargs)

        if dest_path.is_file() and dest_path.stat().st_size > 0:
            path.unlink(missing_ok=True)
            return dest_path
    except Exception as exc:
        _LOGGER.debug("Image conversion to %s skipped for %s: %s", target_format.value, path.name, exc)
    return path


def _snapshot_existing_files(root: Path) -> set[str]:
    if not root.is_dir():
        return set()
    try:
        return {os.path.normcase(str(p.resolve())) for p in root.rglob("*") if p.is_file()}
    except OSError:
        return set()


def _cleanup_new_files(paths: list[Path], existing_snapshot: set[str]) -> None:
    for p in paths:
        try:
            if os.path.normcase(str(p.resolve())) in existing_snapshot:
                continue
            if p.is_file():
                p.unlink(missing_ok=True)
        except OSError:
            pass


def _build_ssl_opener(proxy: str | None = None) -> urllib.request.OpenerDirector:
    handlers: list[Any] = [
        urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=certifi.where()))
    ]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def _guess_image_ext(url: str, content_type: str = "") -> str:
    ct = content_type.split(";", 1)[0].strip().lower()
    if ct in _IMAGE_MIME_TO_EXT:
        return _IMAGE_MIME_TO_EXT[ct]
    path_ext = Path(urlparse(url).path).suffix.lower()
    if path_ext in IMAGE_EXTENSIONS:
        return ".jpg" if path_ext == ".jpeg" else path_ext
    guessed = mimetypes.guess_extension(ct) if ct else None
    if guessed and guessed.lower() in IMAGE_EXTENSIONS:
        return ".jpg" if guessed.lower() == ".jpeg" else guessed.lower()
    return ".jpg"


def _extract_web_page_images(
    url: str,
    *,
    proxy: str | None = None,
    timeout: float = 15.0,
) -> tuple[str, list[str]]:
    """Extract high-priority image URLs from a direct image URL or a generic webpage (og:image / img)."""
    if is_direct_image_url(url):
        stem = sanitize_filename(Path(urlparse(url).path).stem or "image", max_length=90)
        return stem, [url]

    opener = _build_ssl_opener(proxy)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _BROWSER_UA,
            "Accept": "text/html,application/xhtml+xml,image/*;q=0.9,*/*;q=0.8",
        },
    )
    with opener.open(req, timeout=timeout) as resp:
        content_type = str(resp.headers.get("Content-Type") or "").lower()
        final_url = resp.geturl() or url
        if content_type.startswith("image/"):
            stem = sanitize_filename(Path(urlparse(final_url).path).stem or "image", max_length=90)
            return stem, [final_url]
        html = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")

    soup = BeautifulSoup(html, "html.parser")
    page_title = ""
    if soup.title and soup.title.string:
        page_title = soup.title.string.strip()
    og_title = soup.find("meta", attrs={"property": "og:title"})
    if og_title and og_title.get("content"):
        page_title = str(og_title["content"]).strip()
    title = sanitize_filename(page_title or detect_platform(url), max_length=100)

    found: list[str] = []
    seen: set[str] = set()

    def _add(raw_src: Any) -> None:
        if not isinstance(raw_src, str):
            return
        src = raw_src.strip()
        if not src or src.startswith(("data:", "javascript:", "blob:")):
            return
        abs_url = urljoin(final_url, src)
        parsed = urlparse(abs_url)
        if parsed.scheme not in ("http", "https"):
            return
        if parsed.path.lower().endswith((".svg", ".ico")):
            return
        if abs_url not in seen:
            seen.add(abs_url)
            found.append(abs_url)

    for attr_name, attr_vals in (
        ("property", ("og:image:secure_url", "og:image", "og:image:url")),
        ("name", ("twitter:image:src", "twitter:image")),
    ):
        for val in attr_vals:
            for meta in soup.find_all("meta", attrs={attr_name: val}):
                _add(meta.get("content"))

    if not found:
        for img in soup.find_all("img"):
            src = img.get("data-src") or img.get("src") or ""
            w = str(img.get("width") or "").strip()
            h = str(img.get("height") or "").strip()
            if (w.isdigit() and int(w) < 120) or (h.isdigit() and int(h) < 120):
                continue
            _add(src)
            if len(found) >= 25:
                break

    return title, found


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
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelledError("Download cancelled by user.")

    opener = _build_ssl_opener(proxy)
    headers = {"User-Agent": _BROWSER_UA, "Accept": "image/*,*/*;q=0.8"}
    if referer:
        headers["Referer"] = referer

    req = urllib.request.Request(img_url, headers=headers)
    dest_dir.mkdir(parents=True, exist_ok=True)
    with opener.open(req, timeout=25.0) as resp:
        ct = str(resp.headers.get("Content-Type") or "")
        ext = _guess_image_ext(resp.geturl() or img_url, ct)
        out_path = dest_dir / f"{sanitize_filename(stem, max_length=120)}{ext}"
        if out_path.exists() and not overwrite:
            return convert_image_file(out_path, image_format)

        tmp_path = out_path.with_suffix(f"{ext}.part")
        try:
            with tmp_path.open("wb") as fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelledError("Download cancelled by user.")
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
            tmp_path.replace(out_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    return convert_image_file(out_path, image_format)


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
                # Photo-only story slides have no audio track; remove temp photo in Audio Only mode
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

    # Instagram Stories always require a logged-in Instagram session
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
    if not has_cookies and extract_instagram_post_shortcode(url) is not None:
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
            _configure_gallery_dl(
                gdl,
                output_dir=Path.cwd(),
                cookies_file=cookies_file,
                cookies_from_browser=cookies_from_browser,
                proxy=proxy,
            )
            ext_obj = gdl.extractor.find(url)
            if ext_obj is not None:
                ext_cat = str(getattr(ext_obj, "category", "") or "")
                probe_loggers = [
                    logging.getLogger(n)
                    for n in {ext_cat, "download", "gallery-dl"}
                    if n
                ]
                for lg in probe_loggers:
                    lg.addHandler(log_cap)
                try:
                    class _ProbeJob(gdl.job.Job):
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
                                    if isinstance(tv, str) and tv.startswith(("http://", "https://")):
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

                if items:
                    has_photos = any(not it.is_video for it in items)
                    # Do NOT hijack video-only Reels as a fake image gallery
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
                    first_thumb = next(
                        (it.thumb_url for it in items if it.thumb_url),
                        None,
                    )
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

                if log_cap.errors:
                    if extract_instagram_post_shortcode(url) is not None:
                        pub_album = fetch_instagram_public_album(url, proxy=proxy)
                        if pub_album is not None:
                            info = _public_ig_album_to_media_info(url, pub_album)
                            if info is not None:
                                return info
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
) -> DownloadResult:
    """Download images/albums/stories via gallery-dl + public Instagram & direct-image fallback."""
    t0 = time.monotonic() if started is None else started
    url = normalize_url(request.url)
    platform = detect_platform(url)
    out_dir = Path(request.output_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    existing_snapshot = _snapshot_existing_files(out_dir)
    has_cookies = bool(request.cookies_file or request.cookies_from_browser)

    def _emit(ev: ProgressEvent) -> None:
        if on_progress is not None:
            on_progress(ev)

    if cancel_event is not None and cancel_event.is_set():
        return DownloadResult(
            success=False,
            url=url,
            mode=DownloadMode.IMAGE,
            platform=platform,
            extractor_used="gallery-dl",
            elapsed_seconds=time.monotonic() - t0,
            error_category="cancelled",
            error_message="Download cancelled by user.",
        )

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
        parsed = parse_playlist_items(request.playlist_items)
        if parsed:
            selected_indices = set(parsed)
            max_selected_idx = max(parsed)

    saved_files: list[Path] = []
    title_captured = ""
    extractor_used = "gallery-dl"
    last_error_msg: str | None = None

    def _download_ig_public_slides() -> DownloadResult | None:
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
        target_dir = (
            out_dir / sanitize_filename(pub_album.title, max_length=90)
            if (total > 1 and request.playlist_subfolder)
            else out_dir
        )
        local_saved: list[Path] = []
        for pos, slide in enumerate(filtered_slides, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user.")
            stem = pub_album.title if total == 1 else f"{pub_album.title} ({slide.index:02d})"
            _emit(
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
                target_dir.mkdir(parents=True, exist_ok=True)
                out_v = target_dir / f"{sanitize_filename(stem, max_length=120)}.mp4"
                if not (out_v.exists() and not request.overwrite):
                    tmp_v = out_v.with_suffix(".mp4.part")
                    try:
                        with opener.open(req_v, timeout=30.0) as resp, tmp_v.open("wb") as fh:
                            while True:
                                if cancel_event is not None and cancel_event.is_set():
                                    raise DownloadCancelledError("Download cancelled by user.")
                                chunk = resp.read(64 * 1024)
                                if not chunk:
                                    break
                                fh.write(chunk)
                        tmp_v.replace(out_v)
                    except Exception:
                        tmp_v.unlink(missing_ok=True)
                        raise
                local_saved.append(out_v)
            else:
                local_saved.append(
                    _download_single_direct_image(
                        slide.url,
                        target_dir,
                        stem,
                        referer=None,
                        proxy=request.proxy,
                        overwrite=request.overwrite,
                        image_format=request.image_format,
                        cancel_event=cancel_event,
                    )
                )
        if not local_saved:
            return None
        local_saved = _postprocess_gallery_files(
            local_saved,
            mode=request.mode,
            audio_format=request.audio_format,
            audio_bitrate=request.audio_bitrate,
            compat_mp4=request.compat_mp4,
            ffmpeg_info=ffmpeg_info,
            on_progress=_emit,
            cancel_event=cancel_event,
        )
        _emit(
            ProgressEvent(
                status="finished",
                percent=100.0,
                filename=local_saved[0].name,
                message=f"Saved {len(local_saved)} Instagram item(s).",
            )
        )
        return DownloadResult(
            success=True,
            url=url,
            mode=DownloadMode.IMAGE,
            platform="Instagram",
            title=pub_album.title,
            output_files=local_saved,
            extractor_used="omnidl-instagram-public",
            elapsed_seconds=time.monotonic() - t0,
        )

    # Fast-path for unauthenticated public Instagram /p/ photo posts & albums
    if not has_cookies and extract_instagram_post_shortcode(url) is not None:
        try:
            pub_res = _download_ig_public_slides()
            if pub_res is not None:
                return pub_res
        except DownloadCancelledError:
            _cleanup_new_files(saved_files, existing_snapshot)
            return DownloadResult(
                success=False,
                url=url,
                mode=DownloadMode.IMAGE,
                platform=platform,
                extractor_used="omnidl-instagram-public",
                elapsed_seconds=time.monotonic() - t0,
                error_category="cancelled",
                error_message="Download cancelled by user.",
            )
        except Exception as exc:
            _LOGGER.debug("Public Instagram album fast-path failed: %s", exc)

    # Tier 1: gallery-dl DownloadJob (configure BEFORE extractor.find()!)
    try:
        gdl = _import_gallery_dl()
        use_subfolder = bool(request.allow_playlist and request.playlist_subfolder)
        with _GALLERY_LOCK:
            _configure_gallery_dl(
                gdl,
                output_dir=out_dir,
                cookies_file=request.cookies_file,
                cookies_from_browser=request.cookies_from_browser,
                proxy=request.proxy,
                rate_limit=request.rate_limit,
                overwrite=request.overwrite,
                use_subfolder=use_subfolder,
            )
            ext_obj = gdl.extractor.find(url)
            if ext_obj is not None:
                ext_cat = str(getattr(ext_obj, "category", "") or "")
                extractor_used = f"gallery-dl:{ext_cat or 'web'}"
                log_cap = _GalleryLogCapture()
                dl_loggers = [
                    logging.getLogger(n)
                    for n in {ext_cat, "download", "gallery-dl"}
                    if n
                ]
                for lg in dl_loggers:
                    lg.addHandler(log_cap)
                used_stems: set[str] = set()
                seen_count = 0

                class _OmniDLGalleryJob(gdl.job.DownloadJob):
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
                        nonlocal seen_count, title_captured
                        if cancel_event is not None and cancel_event.is_set():
                            raise gdl.exception.TerminateExtraction()
                        seen_count += 1
                        if selected_indices is not None:
                            if max_selected_idx is not None and seen_count > max_selected_idx:
                                raise gdl.exception.StopExtraction()
                            if seen_count not in selected_indices:
                                return

                        if not title_captured:
                            title_captured = _extract_kw_title(
                                kwdict,
                                fallback=_extract_kw_author(kwdict) or f"{platform} Image",
                            )

                        clean_stem = _build_clean_item_stem(
                            kwdict,
                            platform=platform,
                            item_index=seen_count,
                            used_stems=used_stems,
                        )
                        kwdict["_omnidl_stem"] = clean_stem

                        _emit(
                            ProgressEvent(
                                status="downloading",
                                filename=clean_stem,
                                message=f"[{seen_count}] Downloading media...",
                                item_index=seen_count,
                            )
                        )
                        super().handle_url(item_url, kwdict)

                        if cancel_event is not None and cancel_event.is_set():
                            raise gdl.exception.TerminateExtraction()

                        if self.pathfmt and self.pathfmt.path:
                            downloaded_path = Path(self.pathfmt.path)
                            if downloaded_path.is_file():
                                final_path = convert_image_file(
                                    downloaded_path, request.image_format
                                )
                                if final_path not in saved_files:
                                    saved_files.append(final_path)

                try:
                    dl_job = _OmniDLGalleryJob(ext_obj)
                    dl_job.run()
                except gdl.exception.TerminateExtraction:
                    _cleanup_new_files(saved_files, existing_snapshot)
                    return DownloadResult(
                        success=False,
                        url=url,
                        mode=DownloadMode.IMAGE,
                        platform=platform,
                        extractor_used=extractor_used,
                        elapsed_seconds=time.monotonic() - t0,
                        error_category="cancelled",
                        error_message="Download cancelled by user.",
                    )
                finally:
                    for lg in dl_loggers:
                        lg.removeHandler(log_cap)

                if saved_files:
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
                            error_message="FFmpeg is required to extract audio from stories.",
                            suggestion="Run 'omnidl doctor --bootstrap-ffmpeg' or install FFmpeg.",
                        )
                    saved_files = _postprocess_gallery_files(
                        saved_files,
                        mode=request.mode,
                        audio_format=request.audio_format,
                        audio_bitrate=request.audio_bitrate,
                        compat_mp4=request.compat_mp4,
                        ffmpeg_info=ffmpeg_info,
                        on_progress=_emit,
                        cancel_event=cancel_event,
                    )
                    if not saved_files and request.mode == DownloadMode.AUDIO:
                        return DownloadResult(
                            success=False,
                            url=url,
                            mode=DownloadMode.AUDIO,
                            platform=platform,
                            extractor_used=extractor_used,
                            elapsed_seconds=time.monotonic() - t0,
                            error_category="unavailable",
                            error_message="No video/audio story found to extract audio from (selected stories are photos only).",
                            suggestion="Switch to Image or Video mode to download photo stories.",
                        )
                    has_video = any(
                        p.suffix.lower().lstrip(".") in _VIDEO_EXTS for p in saved_files
                    )
                    has_image = any(p.suffix.lower() in IMAGE_EXTENSIONS for p in saved_files)
                    if request.mode == DownloadMode.AUDIO:
                        result_mode = DownloadMode.AUDIO
                    elif has_video and not has_image:
                        result_mode = DownloadMode.VIDEO
                    else:
                        result_mode = DownloadMode.IMAGE
                    _emit(
                        ProgressEvent(
                            status="finished",
                            percent=100.0,
                            filename=saved_files[0].name,
                            message=f"Saved {len(saved_files)} file(s).",
                        )
                    )
                    return DownloadResult(
                        success=True,
                        url=url,
                        mode=result_mode,
                        platform=platform,
                        title=title_captured or f"{platform} Gallery",
                        output_files=saved_files,
                        extractor_used=extractor_used,
                        elapsed_seconds=time.monotonic() - t0,
                    )

                if log_cap.errors:
                    last_error_msg = log_cap.errors[-1]
    except MissingDependencyError:
        raise
    except DownloadCancelledError:
        _cleanup_new_files(saved_files, existing_snapshot)
        return DownloadResult(
            success=False,
            url=url,
            mode=DownloadMode.IMAGE,
            platform=platform,
            extractor_used=extractor_used,
            elapsed_seconds=time.monotonic() - t0,
            error_category="cancelled",
            error_message="Download cancelled by user.",
        )
    except Exception as exc:
        last_error_msg = str(exc)

    # Tier 1b: If gallery-dl failed on a public Instagram /p/ post, try anonymous Polaris GraphQL
    if extract_instagram_post_shortcode(url) is not None:
        try:
            pub_res = _download_ig_public_slides()
            if pub_res is not None:
                return pub_res
        except DownloadCancelledError:
            _cleanup_new_files(saved_files, existing_snapshot)
            return DownloadResult(
                success=False,
                url=url,
                mode=DownloadMode.IMAGE,
                platform=platform,
                extractor_used="omnidl-instagram-public",
                elapsed_seconds=time.monotonic() - t0,
                error_category="cancelled",
                error_message="Download cancelled by user.",
            )
        except Exception:
            pass

    # Tier 2: Direct image URL or webpage OpenGraph image download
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
            target_dir = (
                out_dir / sanitize_filename(page_title, max_length=90)
                if (total > 1 and request.playlist_subfolder)
                else out_dir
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
                    target_dir,
                    stem,
                    referer=url,
                    proxy=request.proxy,
                    overwrite=request.overwrite,
                    image_format=request.image_format,
                    cancel_event=cancel_event,
                )
                saved_files.append(saved_path)

            if saved_files:
                _emit(
                    ProgressEvent(
                        status="finished",
                        percent=100.0,
                        filename=saved_files[0].name,
                        message=f"Saved {len(saved_files)} image(s).",
                    )
                )
                return DownloadResult(
                    success=True,
                    url=url,
                    mode=DownloadMode.IMAGE,
                    platform=platform,
                    title=page_title,
                    output_files=saved_files,
                    extractor_used="omnidl-direct-image"
                    if is_direct_image_url(url)
                    else "omnidl-web-image",
                    elapsed_seconds=time.monotonic() - t0,
                )
    except DownloadCancelledError:
        _cleanup_new_files(saved_files, existing_snapshot)
        return DownloadResult(
            success=False,
            url=url,
            mode=DownloadMode.IMAGE,
            platform=platform,
            extractor_used=extractor_used,
            elapsed_seconds=time.monotonic() - t0,
            error_category="cancelled",
            error_message="Download cancelled by user.",
        )
    except Exception as exc:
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
        mode=DownloadMode.IMAGE,
        platform=platform,
        extractor_used=extractor_used,
        elapsed_seconds=time.monotonic() - t0,
        error_category=err.category,
        error_message=str(err),
        suggestion=err.suggestion,
    )
