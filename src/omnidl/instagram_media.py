"""Instagram photo & carousel/album extractor (fallback when post has no video)."""

from __future__ import annotations

import http.cookiejar
import json
import re
import ssl
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import certifi
from bs4 import BeautifulSoup

from .errors import DownloadCancelledError
from .fallback_extractor import DEFAULT_USER_AGENT
from .models import ProgressEvent
from .url_utils import sanitize_filename

_IG_POST_RE = re.compile(
    r"https?://(?:www\.|m\.)?instagram\.com/(?:[^/]+/)?(?:p|reel|tv)/([A-Za-z0-9_-]+)",
    re.IGNORECASE,
)

_EMBED_GQL_STRING_RE = re.compile(r'"((?:[^"\\]|\\.)*shortcode_media(?:[^"\\]|\\.)*)"')

_EMBED_IMAGE_RE = re.compile(
    r'"display_url"\s*:\s*"(https?:\\?/\\?/[^"]+)"',
    re.IGNORECASE,
)


@dataclass
class InstagramAlbum:
    shortcode: str
    title: str
    image_urls: list[str] = field(default_factory=list)


def is_instagram_post_url(url: str) -> bool:
    return _IG_POST_RE.search(url) is not None


def extract_instagram_shortcode(url: str) -> str | None:
    m = _IG_POST_RE.search(url)
    return m.group(1) if m else None


def _clean_ig_url(raw: str) -> str:
    return (
        raw.replace(r"\u0026", "&")
        .replace(r"\u0025", "%")
        .replace(r"\/", "/")
        .replace("&amp;", "&")
        .strip()
    )


def _is_usable_photo_url(url: str) -> bool:
    lower = url.lower()
    if not lower.startswith(("http://", "https://")):
        return False
    # Filter out tiny profile pictures / icons / static sprites
    return not any(
        skip in lower
        for skip in ("s150x150", "p150x150", "static.cdninstagram.com/rsrc", "favicon")
    )


def _dedupe_keep_order(urls: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for u in urls:
        cleaned = _clean_ig_url(u)
        if not _is_usable_photo_url(cleaned):
            continue
        key = urlparse(cleaned).path
        if key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out


def extract_images_from_instagram_json(data: Any) -> tuple[str | None, list[str]]:
    """Extract high-res single or carousel image URLs from Instagram JSON payloads."""
    urls: list[str] = []
    title: str | None = None

    def _walk(node: Any) -> None:
        nonlocal title
        if isinstance(node, list):
            for item in node:
                _walk(item)
            return
        if not isinstance(node, dict):
            return

        # GraphQL carousel children (GraphSidecar)
        sidecar = node.get("edge_sidecar_to_children")
        if isinstance(sidecar, dict):
            for edge in sidecar.get("edges") or []:
                child = edge.get("node") if isinstance(edge, dict) else None
                if isinstance(child, dict) and not child.get("is_video"):
                    durl = child.get("display_url")
                    if isinstance(durl, str):
                        urls.append(durl)

        # GraphQL single photo (GraphImage)
        if not sidecar and not node.get("is_video") and isinstance(node.get("display_url"), str):
            urls.append(node["display_url"])

        # Mobile API v1 carousel_media
        carousel = node.get("carousel_media")
        if isinstance(carousel, list):
            for slide in carousel:
                if isinstance(slide, dict) and slide.get("media_type", 1) == 1:
                    iv2 = slide.get("image_versions2") or {}
                    cands = iv2.get("candidates") or []
                    if cands and isinstance(cands[0], dict) and isinstance(cands[0].get("url"), str):
                        urls.append(cands[0]["url"])

        # Mobile API v1 single image
        if not carousel and node.get("media_type") == 1:
            iv2 = node.get("image_versions2") or {}
            cands = iv2.get("candidates") or []
            if cands and isinstance(cands[0], dict) and isinstance(cands[0].get("url"), str):
                urls.append(cands[0]["url"])

        # Owner username for clean filename
        if title is None:
            owner = node.get("owner") or node.get("user")
            if isinstance(owner, dict) and owner.get("username"):
                title = f"instagram_{owner['username']}"

        for key, val in node.items():
            # Never recurse into "related / more from this account" grids
            if key in ("edge_owner_to_timeline_media", "edge_web_media_to_related_media"):
                continue
            if isinstance(val, (dict, list)):
                _walk(val)

    _walk(data)
    return title, _dedupe_keep_order(urls)


def extract_images_from_instagram_html(html: str, shortcode: str) -> InstagramAlbum:
    """Parse Instagram embed/post HTML for single photo or multi-slide album images."""
    # 1. Highest fidelity: double-encoded gql_data / shortcode_media JSON inside embed/captioned/
    for raw_js_str in _EMBED_GQL_STRING_RE.findall(html):
        try:
            unescaped = json.loads(f'"{raw_js_str}"')
            payload = json.loads(unescaped)
        except Exception:
            continue
        sm = (payload.get("gql_data") or payload).get("shortcode_media")
        if isinstance(sm, dict):
            gql_title, gql_imgs = extract_images_from_instagram_json(sm)
            if gql_imgs:
                return InstagramAlbum(
                    shortcode=shortcode,
                    title=gql_title or f"Instagram_{shortcode}",
                    image_urls=gql_imgs,
                )

    soup = BeautifulSoup(html, "html.parser")
    found: list[str] = []

    title: str | None = None
    og_title = soup.find("meta", attrs={"property": "og:title"})
    if og_title and og_title.get("content"):
        title = str(og_title["content"]).strip()
    elif soup.title and soup.title.string:
        title = soup.title.string.strip()

    # 2. Embedded JSON-LD ImageObject
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        text = script.string or script.get_text()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except Exception:
            continue
        items = payload if isinstance(payload, list) else [payload]
        for item in items:
            if not isinstance(item, dict):
                continue
            img = item.get("image")
            if isinstance(img, str):
                found.append(img)
            elif isinstance(img, list):
                for sub in img:
                    if isinstance(sub, str):
                        found.append(sub)
                    elif isinstance(sub, dict) and isinstance(sub.get("url"), str):
                        found.append(sub["url"])

    # 3. Direct display_url JSON fragments
    for match in _EMBED_IMAGE_RE.findall(html):
        found.append(match)

    # 4. Embed page main <img> element (only EmbeddedMediaImage, excluding related-post thumbnails)
    if not found:
        for img_tag in soup.find_all("img"):
            classes = " ".join(img_tag.get("class") or [])
            if "EmbeddedMediaImage" in classes:
                src = img_tag.get("src")
                if isinstance(src, str):
                    found.append(src)

    # 5. OpenGraph fallback (single photo)
    if not found:
        for prop in ("og:image:secure_url", "og:image"):
            tag = soup.find("meta", attrs={"property": prop})
            if tag and tag.get("content"):
                found.append(str(tag["content"]))

    clean_title = title or f"Instagram_{shortcode}"
    return InstagramAlbum(
        shortcode=shortcode,
        title=clean_title,
        image_urls=_dedupe_keep_order(found),
    )


def _load_cookies_dict(cookies_file: Path | None) -> dict[str, str]:
    if not cookies_file or not cookies_file.is_file():
        return {}
    cj = http.cookiejar.MozillaCookieJar()
    try:
        cj.load(str(cookies_file), ignore_discard=True, ignore_expires=True)
        return {c.name: c.value for c in cj if c.value is not None}
    except Exception:
        return {}


def _http_get(
    url: str,
    *,
    cookies_file: Path | None = None,
    proxy: str | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
) -> tuple[str, bytes]:
    """Fetch URL bytes using curl_cffi (Chrome TLS impersonation) with urllib fallback."""
    hdrs = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept-Language": "en-US,en;q=0.9",
        **(headers or {}),
    }

    try:
        from curl_cffi import requests as cffi_requests  # type: ignore[import-untyped]

        proxies = {"http": proxy, "https": proxy} if proxy else None
        cookies = _load_cookies_dict(cookies_file) or None
        resp = cffi_requests.get(
            url,
            headers=hdrs,
            cookies=cookies,
            proxies=proxies,
            impersonate="chrome",
            timeout=timeout,
        )
        if resp.status_code < 400:
            ctype = str(resp.headers.get("content-type") or "").lower()
            return ctype, bytes(resp.content)
    except Exception:
        pass

    # Fallback to stdlib urllib
    ssl_ctx = ssl.create_default_context(cafile=certifi.where())
    handlers: list[urllib.request.BaseHandler] = [urllib.request.HTTPSHandler(context=ssl_ctx)]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    if cookies_file and cookies_file.is_file():
        cj = http.cookiejar.MozillaCookieJar()
        try:
            cj.load(str(cookies_file), ignore_discard=True, ignore_expires=True)
            handlers.append(urllib.request.HTTPCookieProcessor(cj))
        except Exception:
            pass
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers=hdrs)
    with opener.open(req, timeout=timeout) as resp:
        ctype = (resp.headers.get("Content-Type") or "").lower()
        return ctype, resp.read(15 * 1024 * 1024)


def fetch_instagram_album(
    url: str,
    *,
    cookies_file: Path | None = None,
    proxy: str | None = None,
    timeout: float = 20.0,
) -> InstagramAlbum | None:
    """Fetch Instagram photo(s) from a post URL (public embed gql_data + authenticated JSON fallback)."""
    shortcode = extract_instagram_shortcode(url)
    if not shortcode:
        return None

    # 1. Public embed captioned page (returns full gql_data including all carousel slides, even without cookies!)
    for embed_url in (
        f"https://www.instagram.com/p/{shortcode}/embed/captioned/",
        f"https://www.instagram.com/p/{shortcode}/embed/",
    ):
        try:
            _, raw_bytes = _http_get(
                embed_url,
                cookies_file=cookies_file,
                proxy=proxy,
                timeout=timeout,
            )
            html = raw_bytes.decode("utf-8", errors="replace")
            album = extract_images_from_instagram_html(html, shortcode)
            if album.image_urls:
                return album
        except Exception:
            continue

    # 2. Authenticated JSON endpoint (best for private/logged-in posts when cookies.txt is provided)
    json_url = f"https://www.instagram.com/p/{shortcode}/?__a=1&__d=dis"
    try:
        ctype, raw_bytes = _http_get(
            json_url,
            cookies_file=cookies_file,
            proxy=proxy,
            headers={"X-IG-App-ID": "936619743392459", "Accept": "application/json"},
            timeout=timeout,
        )
        if "json" in ctype:
            payload = json.loads(raw_bytes.decode("utf-8", errors="replace"))
            title, imgs = extract_images_from_instagram_json(payload)
            if imgs:
                return InstagramAlbum(
                    shortcode=shortcode,
                    title=f"{title or 'Instagram'}_{shortcode}",
                    image_urls=imgs,
                )
    except Exception:
        pass

    # 3. Direct post HTML fallback (OpenGraph single image)
    try:
        _, raw_bytes = _http_get(
            f"https://www.instagram.com/p/{shortcode}/",
            cookies_file=cookies_file,
            proxy=proxy,
            timeout=timeout,
        )
        html = raw_bytes.decode("utf-8", errors="replace")
        album = extract_images_from_instagram_html(html, shortcode)
        if album.image_urls:
            return album
    except Exception:
        pass

    return None


def _unique_photo_dest(dest: Path, *, overwrite: bool) -> Path:
    if overwrite or not dest.exists():
        return dest
    for idx in range(2, 1000):
        cand = dest.with_name(f"{dest.stem} ({idx}){dest.suffix}")
        if not cand.exists():
            return cand
    return dest


def _http_get_with_retry(
    url: str,
    *,
    cookies_file: Path | None = None,
    proxy: str | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 25.0,
    attempts: int = 2,
) -> tuple[str, bytes]:
    last_exc: Exception | None = None
    for attempt in range(max(1, attempts)):
        try:
            return _http_get(
                url,
                cookies_file=cookies_file,
                proxy=proxy,
                headers=headers,
                timeout=timeout,
            )
        except Exception as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(0.5)
    assert last_exc is not None
    raise last_exc


def download_instagram_album(
    album: InstagramAlbum,
    output_dir: Path,
    *,
    cookies_file: Path | None = None,
    proxy: str | None = None,
    overwrite: bool = False,
    on_progress: Callable[[ProgressEvent], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> list[Path]:
    """Download all discovered photos in an Instagram album atomically to output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    base_name = sanitize_filename(album.title, max_length=120)
    saved: list[Path] = []
    total = len(album.image_urls)

    try:
        for idx, img_url in enumerate(album.image_urls, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user.")

            ctype, data = _http_get_with_retry(
                img_url,
                cookies_file=cookies_file,
                proxy=proxy,
                headers={"Referer": "https://www.instagram.com/"},
                timeout=25.0,
                attempts=2,
            )

            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user.")

            ext = Path(urlparse(img_url).path).suffix.lower()
            if ext not in (".jpg", ".jpeg", ".png", ".webp"):
                if "webp" in ctype:
                    ext = ".webp"
                elif "png" in ctype:
                    ext = ".png"
                else:
                    ext = ".jpg"

            suffix = f"_{idx:02d}" if total > 1 else ""
            # Convert WebP to universal high-quality JPEG when Pillow is available
            dest: Path
            out_bytes: bytes = data
            if ext == ".webp":
                try:
                    import io

                    from PIL import Image

                    img = Image.open(io.BytesIO(data)).convert("RGB")
                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=95)
                    out_bytes = buf.getvalue()
                    dest = _unique_photo_dest(
                        output_dir / f"{base_name} [{album.shortcode}]{suffix}.jpg",
                        overwrite=overwrite,
                    )
                except Exception:
                    dest = _unique_photo_dest(
                        output_dir / f"{base_name} [{album.shortcode}]{suffix}{ext}",
                        overwrite=overwrite,
                    )
            else:
                dest = _unique_photo_dest(
                    output_dir / f"{base_name} [{album.shortcode}]{suffix}{ext}",
                    overwrite=overwrite,
                )

            part = dest.with_suffix(dest.suffix + ".part")
            try:
                part.write_bytes(out_bytes)
                part.replace(dest)
            except Exception:
                part.unlink(missing_ok=True)
                raise

            saved.append(dest)

            if on_progress is not None:
                on_progress(
                    ProgressEvent(
                        status="downloading",
                        percent=(idx / total) * 100.0,
                        filename=dest.name,
                        message=f"Downloaded photo {idx}/{total}",
                    )
                )
    except DownloadCancelledError:
        for p in saved:
            p.unlink(missing_ok=True)
        raise

    return saved
