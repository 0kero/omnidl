"""Spotify Track/Album/Playlist metadata resolver, YouTube audio matcher, and Mutagen tagger.

Note: Does NOT bypass or decrypt Spotify DRM. Reads public Spotify metadata only,
matches the official audio on YouTube/YouTube Music, and tags the downloaded file
with Spotify's official metadata and cover art.
"""

from __future__ import annotations

import io
import json
import logging
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from .fallback_extractor import DEFAULT_USER_AGENT
from .web_image_fallback import build_ssl_opener

_LOGGER = logging.getLogger("omnidl.spotify")

_SPOTIFY_URL_RE = re.compile(
    r"https?://(?:open|play)\.spotify\.com/(?:intl-[a-z-]+/)?(track|album|playlist)/([A-Za-z0-9]+)",
    re.IGNORECASE,
)

_UNWANTED_MATCH_KEYWORDS = (
    "reaction",
    "karaoke",
    "nightcore",
    "slowed",
    "reverb",
    "8d audio",
    "8d",
    "cover",
    "tutorial",
    "piano version",
    "guitar lesson",
    "bass boosted",
    "hour version",
    "1 hour",
    "10 hours",
)
_UNWANTED_MATCH_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (kw, re.compile(rf"\b{re.escape(kw)}\b", re.IGNORECASE))
    for kw in _UNWANTED_MATCH_KEYWORDS
)


@dataclass
class SpotifyTrack:
    title: str
    artists: list[str] = field(default_factory=list)
    album: str | None = None
    duration_seconds: float | None = None
    cover_url: str | None = None
    track_number: int | None = None
    spotify_id: str | None = None

    @property
    def artist_display(self) -> str:
        return ", ".join(self.artists) if self.artists else "Unknown Artist"

    @property
    def search_query(self) -> str:
        if self.artists:
            return f"{self.artists[0]} - {self.title} official audio"
        return f"{self.title} official audio"

    @property
    def display_name(self) -> str:
        if self.artists:
            return f"{self.artist_display} - {self.title}"
        return self.title


@dataclass
class SpotifyCollection:
    kind: str  # "track" | "album" | "playlist"
    spotify_id: str
    title: str
    creator: str | None = None
    cover_url: str | None = None
    tracks: list[SpotifyTrack] = field(default_factory=list)
    total_track_count: int | None = None
    truncated_limit_note: str | None = None

    @property
    def is_collection(self) -> bool:
        return self.kind in ("album", "playlist")


def is_spotify_url(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in ("open.spotify.com", "play.spotify.com", "spotify.link", "spotify.com")


def parse_spotify_url(url: str) -> tuple[str, str] | None:
    """Return (kind, spotify_id) for track/album/playlist URLs, or None."""
    m = _SPOTIFY_URL_RE.search(url)
    if not m:
        return None
    return m.group(1).lower(), m.group(2)


def _pick_largest_image(images: Any) -> str | None:
    if not isinstance(images, list) or not images:
        return None
    best_url: str | None = None
    best_area = -1
    for item in images:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url:
            continue
        w = item.get("maxWidth") or item.get("width") or 0
        h = item.get("maxHeight") or item.get("height") or w
        area = int(w) * int(h)
        if area >= best_area:
            best_area = area
            best_url = url
    return best_url


def _parse_spotify_embed_with_token(
    html: str, kind: str, spotify_id: str
) -> tuple[SpotifyCollection | None, str | None]:
    """Parse Spotify's embed page __NEXT_DATA__ JSON into tracks, metadata, and optional anon token."""
    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", attrs={"id": "__NEXT_DATA__"})
    if script is None:
        return None, None
    raw = script.string or script.get_text()
    if not raw:
        return None, None
    try:
        payload = json.loads(raw)
    except Exception:
        return None, None

    state = payload.get("props", {}).get("pageProps", {}).get("state", {})
    entity = state.get("data", {}).get("entity")
    if not isinstance(entity, dict):
        return None, None

    settings_obj = state.get("settings") or {}
    session_obj = settings_obj.get("session") if isinstance(settings_obj, dict) else {}
    anon_token = (
        (session_obj.get("accessToken") if isinstance(session_obj, dict) else None)
        or (settings_obj.get("accessToken") if isinstance(settings_obj, dict) else None)
    )
    access_token = str(anon_token).strip() if isinstance(anon_token, str) and anon_token.strip() else None

    title = str(entity.get("name") or entity.get("title") or "Spotify Media").strip()
    cover_url = _pick_largest_image(
        (entity.get("visualIdentity") or {}).get("image")
        or (entity.get("coverArt") or {}).get("sources")
    )

    if kind == "track":
        artists = [
            str(a["name"]).strip()
            for a in (entity.get("artists") or [])
            if isinstance(a, dict) and a.get("name")
        ]
        if not artists and entity.get("subtitle"):
            artists = [s.strip() for s in str(entity["subtitle"]).split(",") if s.strip()]
        dur_ms = entity.get("duration")
        dur_sec = (float(dur_ms) / 1000.0) if isinstance(dur_ms, (int, float)) and dur_ms > 0 else None
        album_name = None
        album_obj = entity.get("albumOfTrack")
        if isinstance(album_obj, dict) and album_obj.get("name"):
            album_name = str(album_obj["name"]).strip()
        track = SpotifyTrack(
            title=title,
            artists=artists,
            album=album_name,
            duration_seconds=dur_sec,
            cover_url=cover_url,
            track_number=1,
            spotify_id=spotify_id,
        )
        return (
            SpotifyCollection(
                kind="track",
                spotify_id=spotify_id,
                title=track.display_name,
                creator=track.artist_display,
                cover_url=cover_url,
                tracks=[track],
                total_track_count=1,
            ),
            access_token,
        )

    # Album or Playlist
    creator = str(entity.get("subtitle") or "").strip() or None
    track_list = entity.get("trackList") or []
    raw_total = entity.get("trackCount") or entity.get("totalTracks")
    total_count = int(raw_total) if isinstance(raw_total, int) and raw_total > 0 else None
    tracks: list[SpotifyTrack] = []
    for idx, item in enumerate(track_list, start=1):
        if not isinstance(item, dict):
            continue
        t_title = str(item.get("title") or item.get("name") or "").strip()
        if not t_title:
            continue
        sub = str(item.get("subtitle") or "").strip()
        artists = [a.strip() for a in re.split(r",\s*", sub) if a.strip()] if sub else []
        if not artists and creator and kind == "album":
            artists = [creator]
        dur_ms = item.get("duration")
        dur_sec = (float(dur_ms) / 1000.0) if isinstance(dur_ms, (int, float)) and dur_ms > 0 else None
        uri = str(item.get("uri") or "")
        tid = uri.rsplit(":", 1)[-1] if ":" in uri else None
        tracks.append(
            SpotifyTrack(
                title=t_title,
                artists=artists,
                album=title if kind == "album" else None,
                duration_seconds=dur_sec,
                cover_url=cover_url,
                track_number=idx,
                spotify_id=tid,
            )
        )

    return (
        SpotifyCollection(
            kind=kind,
            spotify_id=spotify_id,
            title=title,
            creator=creator,
            cover_url=cover_url,
            tracks=tracks,
            total_track_count=total_count,
        ),
        access_token,
    )


def parse_spotify_embed_html(html: str, kind: str, spotify_id: str) -> SpotifyCollection | None:
    """Parse Spotify's embed page __NEXT_DATA__ JSON into tracks and collection metadata."""
    collection, _token = _parse_spotify_embed_with_token(html, kind, spotify_id)
    return collection


def _is_spotify_api_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    return parsed.scheme == "https" and (parsed.hostname or "").lower() == "api.spotify.com"


def _fetch_spotify_json_with_token(
    url: str,
    access_token: str,
    *,
    proxy: str | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    if not _is_spotify_api_url(url):
        raise ValueError(f"Refusing to send Spotify Bearer token to non-API URL: {url}")
    opener = build_ssl_opener(proxy)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        },
    )
    with opener.open(req, timeout=timeout) as resp:
        data = json.loads(resp.read(4 * 1024 * 1024).decode("utf-8", errors="replace"))
    return data if isinstance(data, dict) else {}


def _paginate_spotify_playlist(
    collection: SpotifyCollection,
    access_token: str | None,
    *,
    proxy: str | None = None,
    max_tracks: int = 2000,
) -> None:
    """Attempt public Spotify API pagination beyond the 100-item embed page cap (playlists & albums)."""
    if (
        collection.total_track_count is not None
        and collection.total_track_count <= len(collection.tracks)
    ):
        return

    token = access_token
    if not token:
        try:
            _, raw_tok = _http_get_text(
                "https://open.spotify.com/get_access_token?reason=transport&productType=web_player",
                proxy=proxy,
                timeout=10.0,
            )
            tok_data = json.loads(raw_tok)
            cand = tok_data.get("accessToken") if isinstance(tok_data, dict) else None
            if isinstance(cand, str) and cand.strip():
                token = cand.strip()
        except Exception:
            token = None

    kind_label = "album" if collection.kind == "album" else "playlist"
    if not token:
        if len(collection.tracks) >= 100 or (
            collection.total_track_count and collection.total_track_count > len(collection.tracks)
        ):
            collection.truncated_limit_note = (
                f"Only the first {len(collection.tracks)} tracks were extracted — "
                f"Spotify caps public {kind_label} embeds at 100 tracks."
            )
        return

    if collection.kind == "album":
        next_url: str | None = (
            f"https://api.spotify.com/v1/albums/{collection.spotify_id}/tracks"
            f"?offset={len(collection.tracks)}&limit=50"
        )
        fallback_tracks_url: str | None = None
    else:
        next_url = (
            f"https://api.spotify.com/v1/playlists/{collection.spotify_id}/items"
            f"?offset={len(collection.tracks)}&limit=100"
        )
        fallback_tracks_url = (
            f"https://api.spotify.com/v1/playlists/{collection.spotify_id}/tracks"
            f"?offset={len(collection.tracks)}&limit=100"
        )
    tried_fallback_endpoint = False
    seen_ids: set[str] = {t.spotify_id for t in collection.tracks if t.spotify_id}
    try:
        while next_url and len(collection.tracks) < max_tracks:
            try:
                page = _fetch_spotify_json_with_token(next_url, token, proxy=proxy)
            except Exception:
                if (
                    fallback_tracks_url
                    and not tried_fallback_endpoint
                    and next_url != fallback_tracks_url
                ):
                    tried_fallback_endpoint = True
                    next_url = fallback_tracks_url
                    continue
                raise
            total = page.get("total")
            if isinstance(total, int) and total > 0:
                collection.total_track_count = total
            items = page.get("items") or []
            if not isinstance(items, list) or not items:
                break
            added_this_page = 0
            for entry in items:
                if collection.kind == "album":
                    track_obj = entry if isinstance(entry, dict) else None
                else:
                    track_obj = (
                        (entry.get("track") or entry.get("item"))
                        if isinstance(entry, dict)
                        else None
                    )
                if not isinstance(track_obj, dict):
                    continue
                t_title = str(track_obj.get("name") or "").strip()
                if not t_title:
                    continue
                tid = str(track_obj.get("id") or "").strip() or None
                if tid and tid in seen_ids:
                    continue
                if tid:
                    seen_ids.add(tid)
                artists = [
                    str(a.get("name")).strip()
                    for a in (track_obj.get("artists") or [])
                    if isinstance(a, dict) and a.get("name")
                ]
                album_obj = track_obj.get("album") or {}
                album_name = (
                    str(album_obj.get("name")).strip()
                    if isinstance(album_obj, dict) and album_obj.get("name")
                    else (collection.title if collection.kind == "album" else None)
                )
                track_cover = (
                    _pick_largest_image(album_obj.get("images"))
                    if isinstance(album_obj, dict)
                    else None
                ) or collection.cover_url
                dur_ms = track_obj.get("duration_ms")
                dur_sec = (
                    float(dur_ms) / 1000.0
                    if isinstance(dur_ms, (int, float)) and dur_ms > 0
                    else None
                )
                collection.tracks.append(
                    SpotifyTrack(
                        title=t_title,
                        artists=artists,
                        album=album_name,
                        duration_seconds=dur_sec,
                        cover_url=track_cover,
                        track_number=len(collection.tracks) + 1,
                        spotify_id=tid,
                    )
                )
                added_this_page += 1
            raw_next = page.get("next")
            cand_next = str(raw_next).strip() if isinstance(raw_next, str) and raw_next.strip() else None
            next_url = cand_next if (cand_next and _is_spotify_api_url(cand_next)) else None
            if added_this_page == 0 and not next_url:
                break
        if (
            collection.total_track_count
            and len(collection.tracks) < collection.total_track_count
        ):
            collection.truncated_limit_note = (
                f"Loaded {len(collection.tracks)} of {collection.total_track_count} Spotify tracks."
            )
    except Exception:
        if len(collection.tracks) > 100:
            collection.truncated_limit_note = (
                f"Loaded {len(collection.tracks)} Spotify tracks (remaining tracks could not be fetched)."
            )
        elif len(collection.tracks) >= 100 or (
            collection.total_track_count and collection.total_track_count > len(collection.tracks)
        ):
            collection.truncated_limit_note = (
                f"Only the first {len(collection.tracks)} tracks were extracted — "
                f"Spotify caps public {kind_label} embeds at 100 tracks."
            )


def _http_get_text(
    url: str,
    *,
    proxy: str | None = None,
    timeout: float = 15.0,
) -> tuple[str, str]:
    opener = build_ssl_opener(proxy)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with opener.open(req, timeout=timeout) as resp:
        final_url = resp.geturl()
        body = resp.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
    return final_url, body


def fetch_spotify_metadata(
    url: str,
    *,
    proxy: str | None = None,
) -> SpotifyCollection:
    """Resolve public Spotify track, album, or playlist metadata without an API key."""
    parsed = parse_spotify_url(url)
    if parsed is None:
        # Resolve spotify.link short redirects
        final_url, _ = _http_get_text(url, proxy=proxy)
        parsed = parse_spotify_url(final_url)
        if parsed is None:
            raise ValueError(
                "Unsupported Spotify URL. Provide a Spotify track, album, or public playlist link."
            )

    kind, spotify_id = parsed
    embed_url = f"https://open.spotify.com/embed/{kind}/{spotify_id}"
    _, embed_html = _http_get_text(embed_url, proxy=proxy)
    collection, access_token = _parse_spotify_embed_with_token(embed_html, kind, spotify_id)
    if collection is not None and collection.tracks:
        if kind in ("playlist", "album") and (
            len(collection.tracks) >= 100
            or (
                collection.total_track_count is not None
                and collection.total_track_count > len(collection.tracks)
            )
        ):
            _paginate_spotify_playlist(collection, access_token, proxy=proxy)
        if not collection.cover_url or any(not t.cover_url for t in collection.tracks):
            try:
                oembed_url = (
                    "https://open.spotify.com/oembed?url="
                    + urllib.parse.quote(f"https://open.spotify.com/{kind}/{spotify_id}", safe="")
                )
                _, oembed_raw = _http_get_text(oembed_url, proxy=proxy, timeout=10.0)
                oembed_data = json.loads(oembed_raw)
                fb_thumb = (
                    oembed_data.get("thumbnail_url") if isinstance(oembed_data, dict) else None
                )
                if isinstance(fb_thumb, str) and fb_thumb.startswith(("http://", "https://")):
                    if not collection.cover_url:
                        collection.cover_url = fb_thumb
                    for tr in collection.tracks:
                        if not tr.cover_url:
                            tr.cover_url = fb_thumb
            except Exception as exc:
                _LOGGER.debug("Spotify oEmbed cover fallback failed for %s: %s", spotify_id, exc)
        return collection

    # Fallback: official oEmbed (works for single tracks)
    if kind == "track":
        oembed_url = (
            "https://open.spotify.com/oembed?url="
            + urllib.parse.quote(f"https://open.spotify.com/track/{spotify_id}", safe="")
        )
        _, oembed_raw = _http_get_text(oembed_url, proxy=proxy)
        data = json.loads(oembed_raw)
        title = str(data.get("title") or "Spotify Track").strip()
        thumb = data.get("thumbnail_url")
        track = SpotifyTrack(title=title, cover_url=thumb, track_number=1, spotify_id=spotify_id)
        return SpotifyCollection(
            kind="track",
            spotify_id=spotify_id,
            title=title,
            cover_url=thumb,
            tracks=[track],
        )

    raise ValueError(
        "Could not read tracks from this Spotify link. Make sure the playlist is set to Public."
    )


_TITLE_NOISE_RE = re.compile(
    r"(?i)"
    r"(?:\s*[\(\[]\s*(?:feat\.?|ft\.?|featuring|remaster(?:ed)?|deluxe|bonus\s+track|"
    r"explicit|clean|radio\s+edit|single\s+version|album\s+version|original\s+mix|"
    r"official\s+(?:audio|video|lyric\s+video|music\s+video)|hd|hq|\d{4}\s+remaster)[^\)\]]*[\)\]])"
    r"|(?:\s*-\s*(?:remaster(?:ed)?(?:\s+\d{4})?|radio\s+edit|single\s+version|"
    r"album\s+version|bonus\s+track|deluxe\s+edition|explicit|clean|from\s+.+)$)"
)


_TITLE_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "you",
        "your",
        "with",
        "from",
        "this",
        "that",
        "into",
        "are",
        "was",
        "not",
        "but",
        "all",
        "our",
        "her",
        "his",
        "she",
        "out",
        "one",
        "can",
        "will",
        "just",
        "like",
        "what",
        "when",
        "who",
        "why",
        "how",
        "feat",
        "ft",
        "remix",
        "version",
        "edit",
        "mix",
        "official",
        "audio",
        "video",
        "في",
        "من",
        "على",
        "عن",
        "مع",
        "الى",
        "إلى",
        "يا",
        "ما",
        "لا",
    }
)


def _strip_title_noise(title: str) -> str:
    cleaned = _TITLE_NOISE_RE.sub("", title)
    return re.sub(r"\s+", " ", cleaned).strip(" -–—")


def _has_non_latin(text: str) -> bool:
    return any(ch.isalpha() and ord(ch) > 0x024F for ch in text)


def _phrase_in_text(phrase: str, text: str) -> bool:
    if not phrase or not text:
        return False
    return bool(re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text))


def score_youtube_candidate(track: SpotifyTrack, candidate: dict[str, Any]) -> float:
    """Score a YouTube search result against a Spotify track (higher = better match)."""
    score = 0.0
    cand_title = str(candidate.get("title") or "").lower()
    cand_channel = str(candidate.get("channel") or candidate.get("uploader") or "").lower()
    cand_dur = candidate.get("duration")

    track_title_lower = track.title.lower().strip()
    core_title = _strip_title_noise(track_title_lower)
    primary_artist = track.artists[0].lower() if track.artists else ""

    # 1. Title overlap (exact full title wins first so e.g. 'Radio Edit' / 'Remix' beats generic version;
    #    whole-word + stopword-aware overlap prevents unrelated songs sharing only 'the'/'you' from passing)
    cand_words = set(re.findall(r"\w+", cand_title))
    title_score = 0.0
    if _phrase_in_text(track_title_lower, cand_title):
        title_score = 35.0
    elif core_title and _phrase_in_text(core_title, cand_title):
        title_score = 28.0
    else:
        basis = core_title or track_title_lower
        all_words = re.findall(r"\w+", basis)
        meaningful = [w for w in all_words if len(w) > 2 and w not in _TITLE_STOPWORDS]
        if meaningful:
            matched = sum(1 for w in meaningful if w in cand_words)
            ratio = matched / len(meaningful)
            if matched >= 1 and ratio >= 0.5:
                title_score = 25.0 * ratio
        elif all_words:
            # Title consists entirely of short/stop words (e.g. "You and Me" or "Go"): require strong overlap
            matched = sum(1 for w in all_words if w in cand_words)
            ratio = matched / len(all_words)
            if matched >= 1 and ratio >= 0.6:
                title_score = 25.0 * ratio
    score += title_score

    # 2. Artist presence
    artist_matched = bool(
        primary_artist and (primary_artist in cand_title or primary_artist in cand_channel)
    )
    if artist_matched:
        score += 25.0

    # 3. Official / Topic channel preference
    if cand_channel.endswith(" - topic"):
        score += 30.0
    if "official audio" in cand_title or "official lyric" in cand_title:
        score += 18.0
    elif "official" in cand_title or "vevo" in cand_channel:
        score += 10.0

    # 4. Duration proximity (crucial to avoid 1-hour loops, reactions, or clips)
    dur_diff: float | None = None
    if track.duration_seconds and isinstance(cand_dur, (int, float)) and cand_dur > 0:
        dur_diff = abs(float(cand_dur) - track.duration_seconds)
        if dur_diff <= 5:
            score += 40.0
        elif dur_diff <= 15:
            score += 28.0
        elif dur_diff <= 30:
            score += 10.0
        elif dur_diff > 90:
            score -= 45.0
        else:
            score -= 15.0

    # Hard title gate: never accept an unrelated video or a different song by the same artist
    # purely because duration or Topic channel boosted the score.
    # Smart cross-script exception: non-Latin Spotify title (e.g. Arabic/Japanese) transliterated to
    # Latin on YouTube is still accepted when artist matches and duration is within 10 seconds.
    if title_score <= 0.0:
        cross_script_match = (
            _has_non_latin(track_title_lower)
            and not _has_non_latin(cand_title)
            and artist_matched
            and dur_diff is not None
            and dur_diff <= 10.0
        )
        if not cross_script_match:
            return -100.0

    # 5. Penalize covers/reactions/nightcore using whole-word boundaries (won't penalize "Discover" or "Recovery")
    for _kw, pat in _UNWANTED_MATCH_PATTERNS:
        if pat.search(cand_title) and not pat.search(track_title_lower):
            score -= 35.0

    return score


def select_best_youtube_url(
    track: SpotifyTrack,
    entries: list[dict[str, Any]],
    *,
    min_score: float = 15.0,
) -> str | None:
    """Pick the highest-scoring YouTube watch URL from ytsearch candidates above min_score."""
    valid = [e for e in entries if isinstance(e, dict) and (e.get("webpage_url") or e.get("url") or e.get("id"))]
    if not valid:
        return None
    scored = [(score_youtube_candidate(track, e), e) for e in valid]
    best_score, best = max(scored, key=lambda pair: pair[0])
    if best_score < min_score:
        return None
    url = best.get("webpage_url") or best.get("url")
    if isinstance(url, str) and url.startswith(("http://", "https://")):
        return url
    vid_id = best.get("id")
    if isinstance(vid_id, str) and vid_id:
        return f"https://www.youtube.com/watch?v={vid_id}"
    return None


def _normalize_cover_image(raw: bytes | None) -> tuple[bytes, str] | None:
    """Validate cover bytes and convert WebP/other formats to Windows-compatible JPEG."""
    if not raw:
        return None
    if raw.startswith(b"\xff\xd8\xff"):
        return raw, "image/jpeg"
    if raw.startswith(b"\x89PNG"):
        return raw, "image/png"
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as img:
            rgb = img.convert("RGB")
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=92, optimize=True)
            return buf.getvalue(), "image/jpeg"
    except Exception as exc:
        _LOGGER.warning("Ignoring invalid or unsupported Spotify cover image bytes: %s", exc)
        return None


def _download_cover_bytes(cover_url: str | None, *, proxy: str | None = None) -> bytes | None:
    if not cover_url:
        return None
    try:
        opener = build_ssl_opener(proxy)
        req = urllib.request.Request(cover_url, headers={"User-Agent": DEFAULT_USER_AGENT})
        with opener.open(req, timeout=15.0) as resp:
            raw = resp.read(5 * 1024 * 1024)
        norm = _normalize_cover_image(raw)
        return norm[0] if norm is not None else None
    except Exception as exc:
        _LOGGER.warning("Could not download Spotify cover art (%s): %s", cover_url, exc)
        return None


def apply_spotify_tags(
    file_path: Path,
    track: SpotifyTrack,
    *,
    cover_bytes: bytes | None = None,
    write_metadata: bool = True,
) -> bool:
    """Write Spotify's title, artist, album, track number, and/or Windows-compatible cover art."""
    if not file_path.is_file():
        return False
    norm_cover = _normalize_cover_image(cover_bytes) if cover_bytes else None
    if not write_metadata and norm_cover is None:
        return True
    ext = file_path.suffix.lower()
    try:
        if ext == ".mp3":
            from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1, TRCK
            from mutagen.id3 import error as id3_error

            try:
                tags = ID3(str(file_path))
            except id3_error:
                tags = ID3()
            if write_metadata:
                # UTF-16 (encoding=1) + ID3v2.3 guarantees native rendering in Windows 11 Explorer & Media Player
                tags.setall("TIT2", [TIT2(encoding=1, text=track.title)])
                if track.artists:
                    tags.setall("TPE1", [TPE1(encoding=1, text=track.artist_display)])
                if track.album:
                    tags.setall("TALB", [TALB(encoding=1, text=track.album)])
                if track.track_number:
                    tags.setall("TRCK", [TRCK(encoding=1, text=str(track.track_number))])
            if norm_cover is not None:
                c_bytes, c_mime = norm_cover
                # Windows Shell/Media Player requires ID3v2.3 APIC with empty description ("") and type=3 (Front Cover)
                tags.setall(
                    "APIC",
                    [APIC(encoding=0, mime=c_mime, type=3, desc="", data=c_bytes)],
                )
            try:
                tags.save(str(file_path), v2_version=3)
            except TypeError:
                tags.save(str(file_path))
            return True

        if ext in (".m4a", ".mp4"):
            from mutagen.mp4 import MP4, MP4Cover

            audio = MP4(str(file_path))
            if write_metadata:
                audio["\xa9nam"] = [track.title]
                if track.artists:
                    audio["\xa9ART"] = [track.artist_display]
                if track.album:
                    audio["\xa9alb"] = [track.album]
                if track.track_number:
                    audio["trkn"] = [(track.track_number, 0)]
            if norm_cover is not None:
                c_bytes, c_mime = norm_cover
                fmt = (
                    MP4Cover.FORMAT_PNG
                    if c_mime == "image/png"
                    else MP4Cover.FORMAT_JPEG
                )
                audio["covr"] = [MP4Cover(c_bytes, imageformat=fmt)]
            audio.save()
            return True

        if ext == ".flac":
            from mutagen.flac import FLAC, Picture

            flac_audio = FLAC(str(file_path))
            if write_metadata:
                flac_audio["title"] = track.title
                if track.artists:
                    flac_audio["artist"] = track.artist_display
                if track.album:
                    flac_audio["album"] = track.album
                if track.track_number:
                    flac_audio["tracknumber"] = str(track.track_number)
            if norm_cover is not None:
                c_bytes, c_mime = norm_cover
                pic = Picture()
                pic.type = 3
                pic.mime = c_mime
                pic.data = c_bytes
                flac_audio.clear_pictures()
                flac_audio.add_picture(pic)
            flac_audio.save()
            return True

        if ext == ".opus":
            import base64

            from mutagen.flac import Picture
            from mutagen.oggopus import OggOpus

            opus_audio = OggOpus(str(file_path))
            if write_metadata:
                opus_audio["title"] = track.title
                if track.artists:
                    opus_audio["artist"] = track.artist_display
                if track.album:
                    opus_audio["album"] = track.album
                if track.track_number:
                    opus_audio["tracknumber"] = str(track.track_number)
            if norm_cover is not None:
                c_bytes, c_mime = norm_cover
                pic = Picture()
                pic.type = 3
                pic.mime = c_mime
                pic.data = c_bytes
                opus_audio["metadata_block_picture"] = [
                    base64.b64encode(pic.write()).decode("ascii")
                ]
            opus_audio.save()
            return True
    except Exception as exc:
        _LOGGER.warning("Failed to write Spotify tags to %s: %s", file_path, exc)
        return False
    return False
