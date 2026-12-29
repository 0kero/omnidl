"""Anonymous public Instagram post & carousel extractor (Polaris GraphQL + embed fallback).

Works without login/cookies on public Instagram /p/ and /tv/ posts so users can preview
and selectively download full-resolution uncropped photos & complete carousels even when
gallery-dl's unauthenticated legacy API returns 401 Unauthorized.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from .web_image_fallback import BROWSER_UA, build_ssl_opener

_LOGGER = logging.getLogger("omnidl.instagram_public")

_IG_SHORTCODE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_IG_POST_RE = re.compile(r"/(?:p|tv)/([A-Za-z0-9_-]{5,45})(?:/|$)")
_IG_STORY_RE = re.compile(r"^/stories/(?:highlights/\d+|[^/?#]+)(?:/\d+)?/?$", re.IGNORECASE)


def _extract_embed_gql_strings(html: str) -> list[str]:
    """Extract JS double-quoted string literals containing 'shortcode_media' in linear time (no ReDoS)."""
    results: list[str] = []
    marker = "shortcode_media"
    n = len(html)
    search_from = 0
    while search_from < n:
        hit = html.find(marker, search_from)
        if hit < 0:
            break
        # Walk backwards to opening unescaped double quote
        start = hit - 1
        while start >= 0:
            if html[start] == '"':
                bs = 0
                k = start - 1
                while k >= 0 and html[k] == "\\":
                    bs += 1
                    k -= 1
                if bs % 2 == 0:
                    break
            start -= 1
        if start < 0:
            search_from = hit + len(marker)
            continue
        # Walk forwards from start + 1 to closing unescaped double quote
        i = start + 1
        escaped = False
        end = -1
        while i < n:
            ch = html[i]
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                end = i
                break
            i += 1
        if end < 0:
            break
        results.append(html[start + 1 : end])
        search_from = end + 1
    return results


@dataclass(frozen=True)
class PublicInstagramSlide:
    index: int
    url: str
    is_video: bool = False
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True)
class PublicInstagramAlbum:
    shortcode: str
    title: str
    uploader: str | None
    slides: list[PublicInstagramSlide]


def extract_instagram_post_shortcode(url: str) -> str | None:
    """Return the Instagram shortcode for /p/<code> or /tv/<code> URLs, else None."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not (host == "instagram.com" or host.endswith(".instagram.com") or host == "instagr.am"):
        return None
    m = _IG_POST_RE.search(parsed.path)
    return m.group(1) if m else None


def is_instagram_story_url(url: str) -> bool:
    """Return True if the URL points to Instagram Stories or Highlights."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not (host == "instagram.com" or host.endswith(".instagram.com")):
        return False
    return bool(_IG_STORY_RE.match(parsed.path))


def shortcode_to_media_id(shortcode: str) -> str | None:
    """Convert a public (11-char) or private (39-char) Instagram shortcode to numeric media_id."""
    clean = (shortcode or "").strip()
    if not clean:
        return None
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


def _pick_best_candidate(candidates: list[Any]) -> tuple[str | None, int | None, int | None]:
    best_url: str | None = None
    best_area = -1
    best_w: int | None = None
    best_h: int | None = None
    for cand in candidates:
        if not isinstance(cand, dict):
            continue
        u = cand.get("url")
        if not isinstance(u, str) or not u.startswith(("http://", "https://")):
            continue
        w = cand.get("width")
        h = cand.get("height")
        area = int(w) * int(h) if isinstance(w, int) and isinstance(h, int) else 0
        # Strict `>` preserves candidates[0] (full uncropped HD) when dimensions are omitted
        if best_url is None or area > best_area:
            best_url = u
            best_area = area
            best_w = w if isinstance(w, int) else None
            best_h = h if isinstance(h, int) else None
    return best_url, best_w, best_h


def _clean_caption_snippet(raw_caption: str | None, max_len: int = 70) -> str:
    if not raw_caption:
        return ""
    first_line = next((ln.strip() for ln in str(raw_caption).splitlines() if ln.strip()), "")
    cleaned = re.sub(r"\s+#\S+", "", first_line).strip()
    if not cleaned:
        cleaned = first_line
    return cleaned[:max_len].strip(" -_.,|")


def parse_instagram_polaris_media(
    payload: dict[str, Any],
    *,
    shortcode: str = "",
) -> PublicInstagramAlbum | None:
    """Parse Polaris GraphQL or embed shortcode_media JSON into a PublicInstagramAlbum."""
    media = (
        ((payload.get("data") or {}).get("xig_polaris_media") or {}).get("if_not_gated_logged_out")
        or (payload.get("data") or {}).get("xdt_shortcode_media")
        or (payload.get("data") or {}).get("shortcode_media")
        or payload.get("shortcode_media")
        or payload
    )
    if not isinstance(media, dict):
        return None

    owner = media.get("owner") or media.get("user") or {}
    username = (
        str(owner.get("username") or "").strip() if isinstance(owner, dict) else ""
    ) or None

    raw_cap = ""
    edge_cap = (media.get("edge_media_to_caption") or {}).get("edges") or []
    if isinstance(edge_cap, list) and edge_cap and isinstance(edge_cap[0], dict):
        raw_cap = str((edge_cap[0].get("node") or {}).get("text") or "").strip()
    elif isinstance(media.get("caption"), dict):
        raw_cap = str(media["caption"].get("text") or "").strip()

    snippet = _clean_caption_snippet(raw_cap)
    if username and snippet:
        title = f"{username} - {snippet}"
    elif snippet:
        title = snippet
    elif username:
        title = f"{username} — Instagram Post"
    else:
        title = "Instagram Post"

    slides: list[PublicInstagramSlide] = []

    def _add_node(node: dict[str, Any]) -> None:
        idx = len(slides) + 1
        is_vid = bool(node.get("is_video") or node.get("media_type") == 2)
        if is_vid:
            vid_url = node.get("video_url")
            w = h = None
            if not isinstance(vid_url, str):
                vvers = node.get("video_versions") or []
                vid_url, w, h = (
                    _pick_best_candidate(vvers) if isinstance(vvers, list) else (None, None, None)
                )
            else:
                dims = node.get("dimensions") or {}
                if isinstance(dims, dict):
                    w = dims.get("width") if isinstance(dims.get("width"), int) else None
                    h = dims.get("height") if isinstance(dims.get("height"), int) else None
            if vid_url:
                slides.append(
                    PublicInstagramSlide(index=idx, url=vid_url, is_video=True, width=w, height=h)
                )
            # Do not silently degrade a video slide to its poster thumbnail if video_url is gated/missing
            return

        img_url: str | None = None
        w = h = None
        iv2 = node.get("image_versions2")
        if isinstance(iv2, dict) and isinstance(iv2.get("candidates"), list):
            img_url, w, h = _pick_best_candidate(iv2["candidates"])
        if not img_url and isinstance(node.get("display_resources"), list):
            norm = [
                {
                    "url": r.get("src"),
                    "width": r.get("config_width"),
                    "height": r.get("config_height"),
                }
                for r in node["display_resources"]
                if isinstance(r, dict)
            ]
            img_url, w, h = _pick_best_candidate(norm)
        if not img_url and isinstance(node.get("display_url"), str):
            img_url = node["display_url"]
            dims = node.get("dimensions") or {}
            if isinstance(dims, dict):
                w = dims.get("width") if isinstance(dims.get("width"), int) else None
                h = dims.get("height") if isinstance(dims.get("height"), int) else None
        if img_url:
            slides.append(
                PublicInstagramSlide(index=idx, url=img_url, is_video=False, width=w, height=h)
            )

    sidecar = (media.get("edge_sidecar_to_children") or {}).get("edges")
    carousel = media.get("carousel_media")
    if isinstance(sidecar, list) and sidecar:
        for edge in sidecar:
            if isinstance(edge, dict) and isinstance(edge.get("node"), dict):
                _add_node(edge["node"])
    elif isinstance(carousel, list) and carousel:
        for item in carousel:
            if isinstance(item, dict):
                _add_node(item)
    else:
        _add_node(media)

    if not slides:
        return None
    return PublicInstagramAlbum(
        shortcode=shortcode,
        title=title,
        uploader=username,
        slides=slides,
    )


def _fetch_polaris_logged_out_graphql(
    shortcode: str,
    media_id: str,
    *,
    proxy: str | None = None,
    timeout: float = 18.0,
) -> dict[str, Any] | None:
    """Query Instagram's public PolarisLoggedOutDesktopWWWPostRootContentQuery endpoint."""
    try:
        from curl_cffi import requests as cffi_requests  # type: ignore[import-untyped]

        proxies = {"http": proxy, "https": proxy} if proxy else None
        base_headers = {
            "User-Agent": BROWSER_UA,
            "X-IG-App-ID": "936619743392459",
            "X-ASBD-ID": "359341",
            "X-IG-WWW-Claim": "0",
            "Origin": "https://www.instagram.com",
            "Accept": "*/*",
        }
        with cffi_requests.Session(impersonate="chrome") as sess:
            sess.get(
                f"https://www.instagram.com/api/v1/web/get_ruling_for_content/?content_type=MEDIA&target_id={media_id}",
                headers=base_headers,
                proxies=proxies,
                timeout=timeout,
                allow_redirects=False,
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
                allow_redirects=False,
            )
            if resp.status_code == 200:
                raw_bytes = bytes(resp.content)[: 4 * 1024 * 1024]
                parsed = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    return parsed
    except Exception as exc:
        _LOGGER.debug("Polaris logged-out GraphQL failed for %s: %s", shortcode, exc)
    return None


def _fetch_embed_captioned_fallback(
    shortcode: str,
    *,
    proxy: str | None = None,
    timeout: float = 15.0,
) -> PublicInstagramAlbum | None:
    """Fallback to /p/{shortcode}/embed/captioned/ gql_data when Polaris GraphQL is unavailable."""
    opener = build_ssl_opener(proxy)

    for embed_url in (
        f"https://www.instagram.com/p/{shortcode}/embed/captioned/",
        f"https://www.instagram.com/p/{shortcode}/embed/",
    ):
        try:
            req = urllib.request.Request(
                embed_url,
                headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
            )
            with opener.open(req, timeout=timeout) as resp:
                html = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
            for raw_js_str in _extract_embed_gql_strings(html):
                try:
                    unescaped = json.loads(f'"{raw_js_str}"')
                    payload = json.loads(unescaped)
                except Exception:
                    continue
                if isinstance(payload, dict):
                    raw_gql = payload.get("gql_data")
                    gql = raw_gql if isinstance(raw_gql, dict) else payload
                    album = parse_instagram_polaris_media(gql, shortcode=shortcode)
                    if album is not None:
                        return album
        except Exception:
            continue
    return None


def fetch_instagram_public_album(
    url: str,
    *,
    proxy: str | None = None,
    timeout: float = 18.0,
) -> PublicInstagramAlbum | None:
    """Fetch public Instagram post/carousel anonymously (Polaris GraphQL -> embed fallback)."""
    shortcode = extract_instagram_post_shortcode(url)
    if not shortcode or len(shortcode) > 20:
        return None
    media_id = shortcode_to_media_id(shortcode)
    if media_id:
        payload = _fetch_polaris_logged_out_graphql(
            shortcode, media_id, proxy=proxy, timeout=timeout
        )
        if payload is not None:
            album = parse_instagram_polaris_media(payload, shortcode=shortcode)
            if album is not None:
                return album
    return _fetch_embed_captioned_fallback(shortcode, proxy=proxy, timeout=timeout)
