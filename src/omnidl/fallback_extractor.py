"""Tier-2 fallback media extractor for generic webpages not handled by yt-dlp."""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .errors import DownloadCancelledError
from .models import ProgressEvent
from .url_utils import is_direct_media_url, sanitize_filename
from .web_image_fallback import build_ssl_opener

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

_MEDIA_URL_REGEX = re.compile(
    r"""https?://[^\s"'<>\\]+?\.(?:m3u8|mpd|mp4|webm|mov|m4v|mp3|m4a|opus|flac|wav)(?:\?[^\s"'<>\\]*)?""",
    re.IGNORECASE,
)

_ALLOWED_DIRECT_MEDIA_EXTS = frozenset(
    {
        ".mp4",
        ".mkv",
        ".webm",
        ".mov",
        ".m4v",
        ".avi",
        ".mp3",
        ".m4a",
        ".wav",
        ".flac",
        ".ogg",
        ".opus",
        ".aac",
    }
)
_MANIFEST_EXTS = frozenset({".m3u8", ".mpd"})
_MEDIA_MIME_TO_EXT: dict[str, str] = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-matroska": ".mkv",
    "video/x-msvideo": ".avi",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/flac": ".flac",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/webm": ".webm",
}
_DISALLOWED_DIRECT_MIMES = (
    "text/",
    "application/json",
    "application/xml",
    "application/xhtml",
    "application/javascript",
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "application/dash+xml",
)


@dataclass
class FallbackMedia:
    page_url: str
    title: str
    candidates: list[str] = field(default_factory=list)
    thumbnail_url: str | None = None


def _score_candidate(url: str) -> tuple[int, int]:
    """Higher score = better candidate (prefer HLS/DASH/MP4 over small previews)."""
    lower = url.lower()
    path = urlparse(lower).path
    score = 0
    if path.endswith(".m3u8"):
        score += 90
    elif path.endswith(".mpd"):
        score += 85
    elif path.endswith(".mp4"):
        score += 80
    elif path.endswith((".webm", ".mov", ".m4v")):
        score += 70
    elif path.endswith((".mp3", ".m4a", ".flac", ".opus", ".wav")):
        score += 65
    else:
        score += 40

    if any(bad in lower for bad in ("preview", "thumb", "poster", "sprite", "ad_", "ads/")):
        score -= 40
    if any(good in lower for good in ("1080", "720", "hd", "master", "playlist", "high")):
        score += 15
    return (score, len(url))


def extract_media_from_html(html: str, base_url: str) -> FallbackMedia:
    """Parse HTML for embedded video/audio URLs (HTML5 tags, OpenGraph, JSON-LD, inline scripts)."""
    soup = BeautifulSoup(html, "html.parser")

    # Extract title
    title = ""
    og_title = soup.find("meta", attrs={"property": "og:title"})
    if og_title and og_title.get("content"):
        title = str(og_title["content"]).strip()
    elif soup.title and soup.title.string:
        title = soup.title.string.strip()
    if not title:
        title = Path(urlparse(base_url).path).stem or urlparse(base_url).hostname or "media"

    # Extract thumbnail
    thumbnail_url: str | None = None
    og_image = soup.find("meta", attrs={"property": "og:image"})
    if og_image and og_image.get("content"):
        thumbnail_url = urljoin(base_url, str(og_image["content"]).strip())

    found: list[str] = []

    def _add(raw_url: str | None) -> None:
        if not raw_url:
            return
        cleaned = raw_url.strip().replace(r"\/", "/")
        if not cleaned or cleaned.startswith(("blob:", "data:", "javascript:")):
            return
        full = urljoin(base_url, cleaned)
        parsed = urlparse(full)
        if parsed.scheme in ("http", "https") and full not in found:
            found.append(full)

    # 1. OpenGraph & Twitter card video/audio tags
    for attr_name, attr_val in (
        ("property", "og:video:secure_url"),
        ("property", "og:video:url"),
        ("property", "og:video"),
        ("property", "og:audio:secure_url"),
        ("property", "og:audio"),
        ("name", "twitter:player:stream"),
    ):
        for tag in soup.find_all("meta", attrs={attr_name: attr_val}):
            val = tag.get("content")
            _add(val if isinstance(val, str) else None)

    # 2. HTML5 <video>, <audio>, and <source> tags
    for tag in soup.find_all(["video", "audio"]):
        src = tag.get("src")
        dsrc = tag.get("data-src")
        _add(src if isinstance(src, str) else None)
        _add(dsrc if isinstance(dsrc, str) else None)
        for source in tag.find_all("source"):
            ssrc = source.get("src")
            sdsrc = source.get("data-src")
            _add(ssrc if isinstance(ssrc, str) else None)
            _add(sdsrc if isinstance(sdsrc, str) else None)

    # 3. JSON-LD structured data (VideoObject / AudioObject)
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        text = script.string or script.get_text()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except Exception:
            continue
        _collect_jsonld_urls(payload, _add)

    # 4. Inline scripts / attributes regex scan for direct media/stream URLs
    unescaped_html = html.replace(r"\/", "/").replace(r"\u002F", "/").replace(r"\u0026", "&")
    for match in _MEDIA_URL_REGEX.findall(unescaped_html):
        _add(match)

    # Rank candidates best-first
    ranked = sorted(found, key=_score_candidate, reverse=True)
    return FallbackMedia(
        page_url=base_url,
        title=title,
        candidates=ranked,
        thumbnail_url=thumbnail_url,
    )


def _collect_jsonld_urls(obj: object, add_fn: Callable[[str | None], None]) -> None:
    if isinstance(obj, list):
        for item in obj:
            _collect_jsonld_urls(item, add_fn)
    elif isinstance(obj, dict):
        obj_type = str(obj.get("@type", "")).lower()
        if "video" in obj_type or "audio" in obj_type or "media" in obj_type:
            for key in ("contentUrl", "contentURL", "url"):
                val = obj.get(key)
                if isinstance(val, str) and (key != "url" or is_direct_media_url(val)):
                    add_fn(val)
        for val in obj.values():
            if isinstance(val, (dict, list)):
                _collect_jsonld_urls(val, add_fn)


def fetch_and_extract_fallback(
    url: str,
    *,
    timeout: float = 20.0,
    proxy: str | None = None,
) -> FallbackMedia:
    """Fetch a webpage and extract candidate media streams."""
    if is_direct_media_url(url):
        stem = Path(urlparse(url).path).stem or "media"
        return FallbackMedia(page_url=url, title=stem, candidates=[url])

    opener = build_ssl_opener(proxy)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with opener.open(req, timeout=timeout) as resp:
        content_type = (resp.headers.get("Content-Type") or "").lower()
        if content_type.startswith(("video/", "audio/")) or "mpegurl" in content_type:
            stem = Path(urlparse(url).path).stem or "media"
            return FallbackMedia(page_url=url, title=stem, candidates=[resp.geturl()])
        raw_bytes = resp.read(5 * 1024 * 1024)  # Cap HTML read at 5 MB
        encoding = resp.headers.get_content_charset() or "utf-8"
        html = raw_bytes.decode(encoding, errors="replace")
        final_url = resp.geturl()

    return extract_media_from_html(html, final_url)


def _resolve_unique_path(dest: Path, *, overwrite: bool) -> Path:
    """Avoid silently clobbering existing files when overwrite=False."""
    if overwrite or not dest.exists():
        return dest
    stem = dest.stem
    suffix = dest.suffix
    parent = dest.parent
    for idx in range(2, 1000):
        cand = parent / f"{stem} ({idx}){suffix}"
        if not cand.exists():
            return cand
    return dest


def download_direct_stream(
    media_url: str,
    output_dir: Path,
    title: str,
    *,
    referer: str | None = None,
    proxy: str | None = None,
    timeout: float = 30.0,
    overwrite: bool = False,
    on_progress: Callable[[ProgressEvent], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Stream a direct media URL to disk with strict extension/MIME/Content-Length validation."""
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelledError("Download cancelled by user.")

    url_ext = Path(urlparse(media_url).path).suffix.lower()
    if url_ext in _MANIFEST_EXTS:
        raise ValueError(f"Refusing to save streaming manifest ({url_ext}) directly as a raw file.")

    output_dir.mkdir(parents=True, exist_ok=True)
    safe_name = sanitize_filename(title)

    opener = build_ssl_opener(proxy)

    headers = {"User-Agent": DEFAULT_USER_AGENT}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(media_url, headers=headers)

    part_file: Path | None = None
    downloaded = 0
    started_at = time.monotonic()
    try:
        with opener.open(req, timeout=timeout) as resp:
            ct_raw = str(resp.headers.get("Content-Type") or "")
            ct_main = ct_raw.split(";", 1)[0].strip().lower()
            if ct_main and any(ct_main.startswith(bad) for bad in _DISALLOWED_DIRECT_MIMES):
                raise ValueError(
                    f"Server returned non-media content ({ct_main}) instead of a media stream."
                )

            final_ext = Path(urlparse(resp.geturl() or media_url).path).suffix.lower()
            if final_ext in _MANIFEST_EXTS:
                raise ValueError(
                    f"Refusing to save streaming manifest ({final_ext}) directly as a raw file."
                )

            if url_ext in _ALLOWED_DIRECT_MEDIA_EXTS:
                ext = url_ext
            elif final_ext in _ALLOWED_DIRECT_MEDIA_EXTS:
                ext = final_ext
            elif ct_main in _MEDIA_MIME_TO_EXT:
                ext = _MEDIA_MIME_TO_EXT[ct_main]
            else:
                ext = ".mp4"

            dest = _resolve_unique_path(output_dir / f"{safe_name}{ext}", overwrite=overwrite)
            part_file = dest.with_suffix(dest.suffix + ".part")

            total_header = resp.headers.get("Content-Length")
            total_bytes = int(total_header) if total_header and total_header.strip().isdigit() else None
            chunk_size = 64 * 1024
            with part_file.open("wb") as fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelledError("Download cancelled by user.")
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if on_progress is not None:
                        elapsed = max(0.001, time.monotonic() - started_at)
                        speed = downloaded / elapsed
                        eta = ((total_bytes - downloaded) / speed) if (total_bytes and speed > 0) else None
                        pct = (downloaded / total_bytes * 100.0) if total_bytes else None
                        on_progress(
                            ProgressEvent(
                                status="downloading",
                                percent=pct,
                                downloaded_bytes=downloaded,
                                total_bytes=total_bytes,
                                speed_bytes_per_sec=speed,
                                eta_seconds=eta,
                                filename=dest.name,
                                message=f"Downloading {dest.name}",
                            )
                        )
        if downloaded == 0:
            raise ValueError("Server returned an empty media stream (0 bytes).")
        if total_bytes is not None and downloaded < total_bytes:
            raise ValueError(
                f"Incomplete stream download ({downloaded} of {total_bytes} bytes received)."
            )
        part_file.replace(dest)
    except Exception:
        if part_file is not None and part_file.exists():
            part_file.unlink(missing_ok=True)
        raise

    return dest
