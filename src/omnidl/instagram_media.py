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

from .errors import AuthenticationRequiredError, DownloadCancelledError, OmniDLError
from .fallback_extractor import DEFAULT_USER_AGENT
from .models import ProgressEvent
from .url_utils import parse_playlist_items, sanitize_filename

_IG_POST_RE = re.compile(
    r"https?://(?:www\.|m\.)?instagram\.com/(?:[^/]+/)?(?:p|reel|tv)/([A-Za-z0-9_-]+)",
    re.IGNORECASE,
)

_IG_STORY_RE = re.compile(
    r"https?://(?:www\.|m\.)?instagram\.com/stories/([^/?#]+)(?:/(\d+))?",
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


@dataclass
class InstagramStoryItem:
    story_id: str
    media_url: str
    is_video: bool
    duration_seconds: float | None = None
    thumbnail_url: str | None = None


@dataclass
class InstagramStoryCollection:
    username: str
    title: str
    items: list[InstagramStoryItem] = field(default_factory=list)
    cover_url: str | None = None


def is_instagram_post_url(url: str) -> bool:
    return _IG_POST_RE.search(url) is not None


def is_instagram_story_url(url: str) -> bool:
    return _IG_STORY_RE.search(url) is not None


def parse_instagram_story_url(url: str) -> tuple[str, str | None] | None:
    m = _IG_STORY_RE.search(url)
    if not m:
        return None
    return m.group(1), m.group(2)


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


_IG_SHORTCODE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def shortcode_to_media_id(shortcode: str) -> str | None:
    """Convert a public (11-char) or private (39-char = code + 28 suffix) shortcode to media_id."""
    clean = (shortcode or "").strip()
    if not clean:
        return None
    # Private Instagram posts append a 28-character access suffix to the real shortcode
    if len(clean) > 28:
        clean = clean[:-28]
    if not clean:
        return None
    pk = 0
    for ch in clean:
        idx = _IG_SHORTCODE_ALPHABET.find(ch)
        if idx < 0:
            return None
        pk = pk * 64 + idx
    return str(pk)


def _clean_caption_snippet(raw_caption: str | None, max_len: int = 65) -> str:
    if not raw_caption:
        return ""
    first_line = next((ln.strip() for ln in str(raw_caption).splitlines() if ln.strip()), "")
    # Strip trailing hashtags if the caption starts with real text
    cleaned = re.sub(r"\s+#\S+", "", first_line).strip()
    if not cleaned:
        cleaned = first_line
    return cleaned[:max_len].strip(" -_.,|")


def extract_images_from_instagram_json(data: Any) -> tuple[str | None, list[str]]:
    """Extract highest-res uncropped single or carousel image URLs from Instagram JSON payloads."""
    urls: list[str] = []
    username: str | None = None
    caption: str | None = None

    def _best_node_image(node: dict[str, Any]) -> str | None:
        # 1. Mobile / GraphQL Polaris image_versions2.candidates (pick largest width * height)
        iv2 = node.get("image_versions2")
        if isinstance(iv2, dict):
            best = _pick_best_candidate_url(iv2.get("candidates"))
            if best:
                return best
        # 2. Legacy GraphQL display_resources (pick largest config_width * config_height)
        resources = node.get("display_resources")
        if isinstance(resources, list) and resources:
            best_res_url: str | None = None
            best_area = -1
            for r in resources:
                if not isinstance(r, dict):
                    continue
                src = r.get("src")
                if not isinstance(src, str):
                    continue
                area = int(r.get("config_width") or 0) * int(r.get("config_height") or 0)
                if area >= best_area:
                    best_area = area
                    best_res_url = src
            if best_res_url:
                return best_res_url
        durl = node.get("display_url")
        return durl if isinstance(durl, str) else None

    def _walk(node: Any) -> None:
        nonlocal username, caption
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
                    best = _best_node_image(child)
                    if best:
                        urls.append(best)

        # GraphQL single photo (GraphImage)
        if not sidecar and not node.get("is_video") and isinstance(node.get("display_url"), str):
            best = _best_node_image(node)
            if best:
                urls.append(best)

        # Mobile API v1 / Polaris GraphQL carousel_media
        carousel = node.get("carousel_media")
        if isinstance(carousel, list):
            for slide in carousel:
                if isinstance(slide, dict) and slide.get("media_type", 1) == 1:
                    best = _best_node_image(slide)
                    if best:
                        urls.append(best)

        # Mobile API v1 / Polaris GraphQL single image
        if not carousel and node.get("media_type") == 1:
            best = _best_node_image(node)
            if best:
                urls.append(best)

        # Owner username & caption for clean descriptive filenames
        if username is None:
            owner = node.get("owner") or node.get("user")
            if isinstance(owner, dict) and owner.get("username"):
                username = str(owner["username"]).strip()

        if caption is None:
            cap_obj = node.get("caption")
            if isinstance(cap_obj, dict) and isinstance(cap_obj.get("text"), str):
                caption = _clean_caption_snippet(cap_obj["text"])
            else:
                cap_edges = (node.get("edge_media_to_caption") or {}).get("edges")
                if isinstance(cap_edges, list) and cap_edges:
                    first_node = cap_edges[0].get("node") if isinstance(cap_edges[0], dict) else None
                    if isinstance(first_node, dict) and isinstance(first_node.get("text"), str):
                        caption = _clean_caption_snippet(first_node["text"])

        for key, val in node.items():
            # Never recurse into "related / more from this account" grids
            if key in ("edge_owner_to_timeline_media", "edge_web_media_to_related_media"):
                continue
            if isinstance(val, (dict, list)):
                _walk(val)

    _walk(data)
    title: str | None = None
    if username and caption:
        title = f"{username} - {caption}"
    elif username:
        title = f"instagram_{username}"
    elif caption:
        title = caption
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

    # 1b. Modern Instagram SJS <script type="application/json"> (e.g. authenticated private posts)
    for script in soup.find_all("script", attrs={"type": "application/json"}):
        raw = script.string or script.get_text()
        if not raw or (
            "carousel_media" not in raw
            and "xdt_api__v1__media__shortcode__web_info" not in raw
            and "xig_polaris_media" not in raw
        ):
            continue
        try:
            sjs_payload = json.loads(raw)
        except Exception:
            continue
        sjs_title, sjs_imgs = extract_images_from_instagram_json(sjs_payload)
        if sjs_imgs:
            return InstagramAlbum(
                shortcode=shortcode,
                title=sjs_title or f"Instagram_Post_{shortcode}",
                image_urls=sjs_imgs,
            )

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

    clean_title = title if (title and title.lower() != "instagram") else f"Instagram_Post_{shortcode}"
    return InstagramAlbum(
        shortcode=shortcode,
        title=clean_title,
        image_urls=_dedupe_keep_order(found),
    )


def _host_matches_cookie_domain(target_host: str, cookie_domain: str) -> bool:
    host = target_host.strip().lower().rstrip(".")
    dom = cookie_domain.strip().lower().lstrip(".").rstrip(".")
    if not host or not dom:
        return False
    return host == dom or host.endswith(f".{dom}")


def _is_instagram_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "instagram.com" or host.endswith(".instagram.com")


def _load_cookies_dict(
    cookies_file: Path | None,
    *,
    target_url: str | None = None,
) -> dict[str, str]:
    """Load ONLY cookies whose domain matches target_url (strictly scoped to Instagram)."""
    if not cookies_file or not cookies_file.is_file():
        return {}
    target_host = (urlparse(target_url).hostname or "").lower() if target_url else "www.instagram.com"
    if not (target_host == "instagram.com" or target_host.endswith(".instagram.com")):
        return {}
    cj = http.cookiejar.MozillaCookieJar()
    try:
        cj.load(str(cookies_file), ignore_discard=True, ignore_expires=True)
        return {
            c.name: c.value
            for c in cj
            if c.value is not None and _host_matches_cookie_domain(target_host, c.domain or "")
        }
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
    send_cookies = cookies_file if (cookies_file and _is_instagram_host(url)) else None

    try:
        from curl_cffi import requests as cffi_requests  # type: ignore[import-untyped]

        proxies = {"http": proxy, "https": proxy} if proxy else None
        cookies = _load_cookies_dict(send_cookies, target_url=url) or None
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
    if send_cookies and send_cookies.is_file():
        cj = http.cookiejar.MozillaCookieJar()
        try:
            cj.load(str(send_cookies), ignore_discard=True, ignore_expires=True)
            handlers.append(urllib.request.HTTPCookieProcessor(cj))
        except Exception:
            pass
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers=hdrs)
    with opener.open(req, timeout=timeout) as resp:
        ctype = (resp.headers.get("Content-Type") or "").lower()
        return ctype, resp.read(15 * 1024 * 1024)


def _fetch_instagram_graphql_post(
    shortcode: str,
    media_id: str,
    *,
    proxy: str | None = None,
    timeout: float = 20.0,
) -> dict[str, Any] | None:
    """Fetch full uncropped post/carousel JSON via Instagram's public Polaris GraphQL query."""
    try:
        from curl_cffi import requests as cffi_requests  # type: ignore[import-untyped]

        proxies = {"http": proxy, "https": proxy} if proxy else None
        sess = cffi_requests.Session(impersonate="chrome")
        base_headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "X-IG-App-ID": "936619743392459",
            "X-ASBD-ID": "359341",
            "X-IG-WWW-Claim": "0",
            "Origin": "https://www.instagram.com",
            "Accept": "*/*",
        }
        sess.get(
            f"https://www.instagram.com/api/v1/web/get_ruling_for_content/?content_type=MEDIA&target_id={media_id}",
            headers=base_headers,
            proxies=proxies,
            timeout=timeout,
        )
        csrf = sess.cookies.get("csrftoken") or ""
        resp = sess.post(
            "https://www.instagram.com/api/graphql",
            headers={
                **base_headers,
                "X-FB-Friendly-Name": "PolarisLoggedOutDesktopWWWPostRootContentQuery",
                "X-CSRFToken": csrf,
                "X-FB-LSD": "AVqbxe3J_YA",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": f"https://www.instagram.com/p/{shortcode}/",
            },
            data={
                "lsd": "AVqbxe3J_YA",
                "fb_api_caller_class": "RelayModern",
                "fb_api_req_friendly_name": "PolarisLoggedOutDesktopWWWPostRootContentQuery",
                "server_timestamps": "true",
                "variables": json.dumps({"media_id": media_id}, separators=(",", ":")),
                "doc_id": "27130156389949648",
            },
            proxies=proxies,
            timeout=timeout,
        )
        if resp.status_code == 200:
            payload = json.loads(bytes(resp.content).decode("utf-8", errors="replace"))
            prod = ((payload.get("data") or {}).get("xig_polaris_media") or {}).get(
                "if_not_gated_logged_out"
            )
            if isinstance(prod, dict):
                return prod
    except Exception:
        pass
    return None


def fetch_instagram_album(
    url: str,
    *,
    cookies_file: Path | None = None,
    cookies_from_browser: str | None = None,
    proxy: str | None = None,
    timeout: float = 20.0,
) -> InstagramAlbum | None:
    """Fetch full uncropped Instagram photo(s)/carousel via Media API, Polaris GraphQL, and embed fallback."""
    shortcode = extract_instagram_shortcode(url)
    if not shortcode:
        return None
    media_id = shortcode_to_media_id(shortcode)

    # 1. Authenticated Media Info API (full uncropped carousel + caption when logged-in cookies exist)
    ig_cookies = _load_instagram_cookies_any(
        cookies_file=cookies_file,
        cookies_from_browser=cookies_from_browser,
    )
    if media_id and ig_cookies.get("sessionid"):
        for api_base in ("https://i.instagram.com/api/v1", "https://www.instagram.com/api/v1"):
            try:
                info_json = _http_get_ig_api(
                    f"{api_base}/media/{media_id}/info/",
                    ig_cookies=ig_cookies,
                    proxy=proxy,
                    timeout=timeout,
                )
                items = info_json.get("items") or []
                if isinstance(items, list) and items:
                    title, imgs = extract_images_from_instagram_json(items[0])
                    if imgs:
                        return InstagramAlbum(
                            shortcode=shortcode,
                            title=title or f"Instagram_Post_{shortcode}",
                            image_urls=imgs,
                        )
            except Exception:
                continue

    # 2. Public Polaris GraphQL API (full uncropped carousel slides + caption, ZERO cookies required!)
    if media_id:
        prod = _fetch_instagram_graphql_post(shortcode, media_id, proxy=proxy, timeout=timeout)
        if prod is not None:
            title, imgs = extract_images_from_instagram_json(prod)
            if imgs:
                return InstagramAlbum(
                    shortcode=shortcode,
                    title=title or f"Instagram_Post_{shortcode}",
                    image_urls=imgs,
                )

    # 3. Public embed captioned page fallback (gql_data)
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

    # 4. Direct post HTML fallback (OpenGraph single image)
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
    playlist_items: str | None = None,
    on_progress: Callable[[ProgressEvent], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> list[Path]:
    """Download all (or selected) discovered photos in an Instagram album atomically to output_dir."""
    urls_to_dl = list(album.image_urls)
    if playlist_items and len(urls_to_dl) > 1:
        selected = parse_playlist_items(playlist_items, max_items=len(urls_to_dl))
        urls_to_dl = [urls_to_dl[i - 1] for i in selected if 1 <= i <= len(urls_to_dl)]
    if not urls_to_dl:
        return []

    output_dir.mkdir(parents=True, exist_ok=True)
    base_name = sanitize_filename(album.title, max_length=120)
    saved: list[Path] = []
    total = len(urls_to_dl)

    try:
        for idx, img_url in enumerate(urls_to_dl, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user.")

            # Never forward Instagram session cookies to third-party CDN image hosts
            ctype, data = _http_get_with_retry(
                img_url,
                cookies_file=None,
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
                        output_dir / f"{base_name}{suffix}.jpg",
                        overwrite=overwrite,
                    )
                except Exception:
                    dest = _unique_photo_dest(
                        output_dir / f"{base_name}{suffix}{ext}",
                        overwrite=overwrite,
                    )
            else:
                dest = _unique_photo_dest(
                    output_dir / f"{base_name}{suffix}{ext}",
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


def _load_instagram_cookies_any(
    cookies_file: Path | None = None,
    cookies_from_browser: str | None = None,
) -> dict[str, str]:
    """Load strictly instagram.com cookies from either cookies.txt or a local browser."""
    if cookies_file is not None:
        return _load_cookies_dict(cookies_file, target_url="https://www.instagram.com/")
    if cookies_from_browser:
        try:
            from yt_dlp.cookies import extract_cookies_from_browser

            jar = extract_cookies_from_browser(cookies_from_browser.strip().lower())
            return {
                str(c.name): str(c.value)
                for c in jar
                if c.name
                and c.value is not None
                and _host_matches_cookie_domain("www.instagram.com", str(getattr(c, "domain", "") or ""))
            }
        except Exception:
            return {}
    return {}


def _http_get_ig_api(
    url: str,
    *,
    ig_cookies: dict[str, str],
    proxy: str | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Authenticated GET to Instagram web API using strictly scoped instagram.com cookies."""
    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Origin": "https://www.instagram.com",
        "Referer": "https://www.instagram.com/",
        "X-IG-App-ID": "936619743392459",
        "X-ASBD-ID": "359341",
        "X-IG-WWW-Claim": "0",
    }
    csrf = ig_cookies.get("csrftoken")
    if csrf:
        headers["X-CSRFToken"] = csrf

    try:
        from curl_cffi import requests as cffi_requests  # type: ignore[import-untyped]

        proxies = {"http": proxy, "https": proxy} if proxy else None
        resp = cffi_requests.get(
            url,
            headers=headers,
            cookies=ig_cookies,
            proxies=proxies,
            impersonate="chrome",
            timeout=timeout,
        )
        if resp.status_code == 200:
            data = json.loads(bytes(resp.content).decode("utf-8", errors="replace"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass

    ssl_ctx = ssl.create_default_context(cafile=certifi.where())
    handlers: list[urllib.request.BaseHandler] = [urllib.request.HTTPSHandler(context=ssl_ctx)]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    cookie_header = "; ".join(f"{k}={v}" for k, v in ig_cookies.items())
    req = urllib.request.Request(url, headers={**headers, "Cookie": cookie_header})
    with opener.open(req, timeout=timeout) as resp:
        data = json.loads(resp.read(8 * 1024 * 1024).decode("utf-8", errors="replace"))
    return data if isinstance(data, dict) else {}


def _pick_best_candidate_url(candidates: Any) -> str | None:
    """Pick highest-resolution uncropped candidate URL (preserving candidates[0] when dims omitted)."""
    if not isinstance(candidates, list) or not candidates:
        return None
    best_url: str | None = None
    best_area = -1
    for cand in candidates:
        if not isinstance(cand, dict):
            continue
        url = cand.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        if not _is_usable_photo_url(url):
            continue
        w = int(cand.get("width") or 0)
        h = int(cand.get("height") or 0)
        area = w * h
        # Strictly `>` so when Polaris GraphQL omits width/height (area == 0 for all),
        # candidates[0] (the full uncropped HD original) is NEVER overwritten by smaller thumbnails!
        if best_url is None or area > best_area:
            best_area = area
            best_url = url
    return best_url


def _extract_user_id_from_profile_html(html: str, username: str | None = None) -> str | None:
    """Extract target Instagram account's numeric ID (never the logged-in viewer's user_id)."""
    for pattern in (
        r"profilePage_(\d+)",
        r'"profile_id"\s*:\s*"(\d+)"',
        r'"target_id"\s*:\s*"(\d+)"',
    ):
        m = re.search(pattern, html)
        if m:
            return m.group(1)
    if username:
        esc = re.escape(username)
        for pattern in (
            rf'"id"\s*:\s*"(\d+)"[^}}]{{0,160}}"username"\s*:\s*"{esc}"',
            rf'"pk"\s*:\s*"(\d+)"[^}}]{{0,160}}"username"\s*:\s*"{esc}"',
            rf'"username"\s*:\s*"{esc}"[^}}]{{0,160}}"id"\s*:\s*"(\d+)"',
            rf'"username"\s*:\s*"{esc}"[^}}]{{0,160}}"pk"\s*:\s*"(\d+)"',
        ):
            m = re.search(pattern, html, re.IGNORECASE)
            if m:
                return m.group(1)
    return None


def _extract_story_items_from_sjs_html(html: str) -> list[dict[str, Any]]:
    """Extract raw story items from Instagram's preloaded <script type='application/json'> SJS data."""
    soup = BeautifulSoup(html, "html.parser")
    found_items: list[dict[str, Any]] = []

    def _walk(node: Any) -> None:
        if isinstance(node, list):
            for el in node:
                _walk(el)
            return
        if not isinstance(node, dict):
            return
        if isinstance(node.get("reels_media"), list):
            for reel in node["reels_media"]:
                if isinstance(reel, dict):
                    for it in reel.get("items") or []:
                        if isinstance(it, dict):
                            found_items.append(it)
            return
        for val in node.values():
            if isinstance(val, (dict, list)):
                _walk(val)

    for script in soup.find_all("script", attrs={"type": "application/json"}):
        raw = script.string or script.get_text()
        if not raw or "reels_media" not in raw:
            continue
        try:
            payload = json.loads(raw)
        except Exception:
            continue
        _walk(payload)
        if found_items:
            break
    return found_items


def _resolve_instagram_user_id(
    username: str,
    *,
    ig_cookies: dict[str, str],
    cookies_file: Path | None = None,
    proxy: str | None = None,
    timeout: float = 20.0,
) -> tuple[str | None, str]:
    """Resolve target Instagram account's numeric user ID safely (never returning viewer's own ID)."""
    owner_name = username

    # 1. Anonymous profile HTML first: guaranteed to embed ONLY the target account's profilePage_<id>
    try:
        _, raw_bytes = _http_get(
            f"https://www.instagram.com/{username}/",
            cookies_file=None,
            proxy=proxy,
            timeout=timeout,
        )
        html = raw_bytes.decode("utf-8", errors="replace")
        uid = _extract_user_id_from_profile_html(html, username=username)
        if uid:
            return uid, owner_name
    except Exception:
        pass

    # 2. Authenticated API endpoints (i.instagram.com & www.instagram.com)
    for api_base in ("https://i.instagram.com/api/v1", "https://www.instagram.com/api/v1"):
        try:
            prof = _http_get_ig_api(
                f"{api_base}/users/web_profile_info/?username={username}",
                ig_cookies=ig_cookies,
                proxy=proxy,
                timeout=timeout,
            )
            user_obj = (prof.get("data") or {}).get("user") or {}
            if isinstance(user_obj, dict) and user_obj.get("id"):
                owner_name = str(user_obj.get("full_name") or user_obj.get("username") or username)
                return str(user_obj["id"]), owner_name
        except Exception:
            continue

    # 3. Authenticated profile/story HTML fallback (strictly matching target username)
    for page_url in (
        f"https://www.instagram.com/{username}/",
        f"https://www.instagram.com/stories/{username}/",
    ):
        try:
            _, raw_bytes = _http_get(
                page_url,
                cookies_file=cookies_file,
                proxy=proxy,
                timeout=timeout,
            )
            html = raw_bytes.decode("utf-8", errors="replace")
            uid = _extract_user_id_from_profile_html(html, username=username)
            if uid:
                return uid, owner_name
        except Exception:
            continue

    return None, owner_name


def _parse_raw_story_items(raw_items: list[dict[str, Any]]) -> list[InstagramStoryItem]:
    items: list[InstagramStoryItem] = []
    seen_pks: set[str] = set()
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        pk = str(entry.get("pk") or entry.get("id") or "").split("_")[0]
        if pk and pk in seen_pks:
            continue
        vid_url = _pick_best_candidate_url(entry.get("video_versions"))
        img_url = _pick_best_candidate_url((entry.get("image_versions2") or {}).get("candidates"))
        if vid_url:
            dur = entry.get("video_duration")
            items.append(
                InstagramStoryItem(
                    story_id=pk,
                    media_url=vid_url,
                    is_video=True,
                    duration_seconds=float(dur) if isinstance(dur, (int, float)) and dur > 0 else None,
                    thumbnail_url=img_url,
                )
            )
            if pk:
                seen_pks.add(pk)
        elif img_url:
            items.append(
                InstagramStoryItem(
                    story_id=pk,
                    media_url=img_url,
                    is_video=False,
                    thumbnail_url=img_url,
                )
            )
            if pk:
                seen_pks.add(pk)
    return items


def fetch_instagram_stories(
    url: str,
    *,
    cookies_file: Path | None = None,
    cookies_from_browser: str | None = None,
    proxy: str | None = None,
    timeout: float = 20.0,
) -> InstagramStoryCollection | None:
    """Fetch active Instagram Stories or Highlights (both videos and photos) via web API & SJS."""
    parsed = parse_instagram_story_url(url)
    if parsed is None:
        return None
    username, story_id = parsed

    ig_cookies = _load_instagram_cookies_any(
        cookies_file=cookies_file,
        cookies_from_browser=cookies_from_browser,
    )
    if not ig_cookies.get("sessionid"):
        if cookies_file is not None or cookies_from_browser:
            raise AuthenticationRequiredError(
                "Your selected cookies do not contain an active Instagram login ('sessionid').",
                category="auth_required",
                suggestion=(
                    "Make sure you are signed in on instagram.com, then re-export cookies.txt "
                    "while on an instagram.com tab (using 'Get cookies.txt LOCALLY')."
                ),
            )
        raise AuthenticationRequiredError(
            "Instagram Stories require a logged-in Instagram session.",
            category="auth_required",
            suggestion=(
                "Select 'Cookies: Firefox' or export a Netscape cookies.txt while logged into instagram.com."
            ),
        )

    raw_items: list[dict[str, Any]] = []
    story_title = f"Highlight {story_id}" if username.lower() == "highlights" else f"Story by {username}"
    owner_name = "Instagram" if username.lower() == "highlights" else username

    # Fast path: when a specific numeric story_id is in the URL, query media/{story_id}/info/ directly!
    if username.lower() != "highlights" and story_id:
        for api_base in ("https://i.instagram.com/api/v1", "https://www.instagram.com/api/v1"):
            try:
                info_json = _http_get_ig_api(
                    f"{api_base}/media/{story_id}/info/",
                    ig_cookies=ig_cookies,
                    proxy=proxy,
                    timeout=timeout,
                )
                cand_items = info_json.get("items") or []
                if isinstance(cand_items, list) and cand_items:
                    raw_items = [it for it in cand_items if isinstance(it, dict)]
                    break
            except Exception:
                continue

    if not raw_items:
        if username.lower() == "highlights":
            if not story_id:
                raise OmniDLError(
                    "Instagram Highlight URL is missing a highlight ID.",
                    category="unavailable",
                )
            reel_id = f"highlight:{story_id}"
        else:
            user_id, owner_name = _resolve_instagram_user_id(
                username,
                ig_cookies=ig_cookies,
                cookies_file=cookies_file,
                proxy=proxy,
                timeout=timeout,
            )
            if not user_id:
                raise AuthenticationRequiredError(
                    f"Could not resolve Instagram account '@{username}' with the current cookies.",
                    category="auth_required",
                    suggestion=(
                        "Your Instagram session may have expired or require verification in your browser. "
                        "Open instagram.com, confirm you can view this story, and re-export cookies.txt."
                    ),
                )
            reel_id = user_id

        # 1. Try reels_media REST API (both www and i.instagram.com)
        for api_base in ("https://www.instagram.com/api/v1", "https://i.instagram.com/api/v1"):
            try:
                cand = _http_get_ig_api(
                    f"{api_base}/feed/reels_media/?reel_ids={reel_id}",
                    ig_cookies=ig_cookies,
                    proxy=proxy,
                    timeout=timeout,
                )
                reels_dict = cand.get("reels") or {}
                reel_node = reels_dict.get(reel_id) if isinstance(reels_dict, dict) else None
                if not isinstance(reel_node, dict):
                    reels_list = cand.get("reels_media") or []
                    reel_node = reels_list[0] if isinstance(reels_list, list) and reels_list else None
                if isinstance(reel_node, dict):
                    if reel_node.get("title"):
                        story_title = str(reel_node["title"]).strip() or story_title
                    extracted = reel_node.get("items") or []
                    if isinstance(extracted, list) and extracted:
                        raw_items = [it for it in extracted if isinstance(it, dict)]
                        break
            except Exception:
                continue

    # 2. SJS fallback: parse preloaded xdt_api__v1__feed__reels_media from authenticated story HTML
    if not raw_items:
        try:
            _, raw_bytes = _http_get(
                url,
                cookies_file=cookies_file,
                proxy=proxy,
                timeout=timeout,
            )
            story_html = raw_bytes.decode("utf-8", errors="replace")
            raw_items = _extract_story_items_from_sjs_html(story_html)
        except Exception:
            pass

    items = _parse_raw_story_items(raw_items)
    if username.lower() != "highlights" and story_id:
        exact = [it for it in items if it.story_id == story_id]
        if exact:
            items = exact

    if not items:
        raise OmniDLError(
            f"No active Instagram Stories found for '@{username}'.",
            category="unavailable",
            suggestion="Stories expire after 24 hours, or this account may be private / restricted.",
        )

    cover = next((it.thumbnail_url for it in items if it.thumbnail_url), None)
    return InstagramStoryCollection(
        username=owner_name,
        title=story_title,
        items=items,
        cover_url=cover,
    )


def download_instagram_stories(
    collection: InstagramStoryCollection,
    output_dir: Path,
    *,
    proxy: str | None = None,
    overwrite: bool = False,
    playlist_items: str | None = None,
    on_progress: Callable[[ProgressEvent], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> list[Path]:
    """Download video & photo items from an InstagramStoryCollection (zero cookies sent to CDN)."""
    items = list(collection.items)
    if playlist_items and len(items) > 1:
        selected = parse_playlist_items(playlist_items, max_items=len(items))
        items = [items[i - 1] for i in selected if 1 <= i <= len(items)]
    if not items:
        return []

    output_dir.mkdir(parents=True, exist_ok=True)
    base_name = sanitize_filename(collection.title, max_length=120)
    saved: list[Path] = []
    total = len(items)

    try:
        for idx, item in enumerate(items, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user.")

            ctype, data = _http_get_with_retry(
                item.media_url,
                cookies_file=None,
                proxy=proxy,
                headers={"Referer": "https://www.instagram.com/"},
                timeout=30.0,
                attempts=2,
            )

            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user.")

            suffix = f"_{idx:02d}" if total > 1 else ""
            if item.is_video:
                ext = ".mp4"
                out_bytes = data
            else:
                ext = Path(urlparse(item.media_url).path).suffix.lower()
                if ext not in (".jpg", ".jpeg", ".png", ".webp"):
                    ext = ".webp" if "webp" in ctype else (".png" if "png" in ctype else ".jpg")
                out_bytes = data
                if ext == ".webp":
                    try:
                        import io

                        from PIL import Image

                        img = Image.open(io.BytesIO(data)).convert("RGB")
                        buf = io.BytesIO()
                        img.save(buf, format="JPEG", quality=95)
                        out_bytes = buf.getvalue()
                        ext = ".jpg"
                    except Exception:
                        pass

            dest = _unique_photo_dest(
                output_dir / f"{base_name}{suffix}{ext}",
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
                kind_lbl = "video" if item.is_video else "photo"
                on_progress(
                    ProgressEvent(
                        status="downloading",
                        percent=(idx / total) * 100.0,
                        filename=dest.name,
                        message=f"Downloaded story {idx}/{total} ({kind_lbl})",
                    )
                )
    except DownloadCancelledError:
        for p in saved:
            p.unlink(missing_ok=True)
        raise

    return saved
