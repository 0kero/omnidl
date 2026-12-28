"""URL normalization, validation, platform detection, and filename sanitization."""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from .errors import InvalidURLError
from .models import DownloadMode

AUDIO_ONLY_EXTENSIONS = frozenset({".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac"})
VIDEO_EXTENSIONS = frozenset({".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".flv", ".ts", ".m3u8", ".mpd"})
IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif", ".tif", ".tiff"})
DIRECT_MEDIA_EXTENSIONS = AUDIO_ONLY_EXTENSIONS | VIDEO_EXTENSIONS

IMAGE_FIRST_DOMAINS = (
    "pinterest.com",
    "pin.it",
    "imgur.com",
    "i.imgur.com",
    "deviantart.com",
    "pixiv.net",
    "flickr.com",
    "artstation.com",
    "behance.net",
    "unsplash.com",
    "pexels.com",
    "wallhaven.cc",
    "500px.com",
    "danbooru.donmai.us",
    "gelbooru.com",
    "zerochan.net",
    "i.redd.it",
    "pbs.twimg.com",
)

AUDIO_FIRST_DOMAINS = (
    "music.youtube.com",
    "open.spotify.com",
    "play.spotify.com",
    "spotify.com",
    "spotify.link",
    "soundcloud.com",
    "on.soundcloud.com",
    "bandcamp.com",
    "mixcloud.com",
    "audiomack.com",
    "deezer.com",
    "anghami.com",
    "play.anghami.com",
    "music.apple.com",
    "podcasts.apple.com",
    "tidal.com",
)

PLATFORM_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    ("YouTube Music", ("music.youtube.com",)),
    ("YouTube", ("youtube.com", "youtu.be", "youtube-nocookie.com")),
    ("TikTok", ("tiktok.com", "vm.tiktok.com", "vt.tiktok.com")),
    ("Facebook", ("facebook.com", "fb.watch", "fb.com", "m.facebook.com")),
    ("Instagram", ("instagram.com", "instagr.am")),
    ("X / Twitter", ("x.com", "twitter.com", "t.co", "vxtwitter.com", "fxtwitter.com")),
    ("Reddit", ("reddit.com", "redd.it", "v.redd.it")),
    ("Twitch", ("twitch.tv", "clips.twitch.tv")),
    ("Vimeo", ("vimeo.com", "player.vimeo.com")),
    ("SoundCloud", ("soundcloud.com", "on.soundcloud.com")),
    ("Dailymotion", ("dailymotion.com", "dai.ly")),
    ("Bilibili", ("bilibili.com", "b23.tv")),
    ("LinkedIn", ("linkedin.com",)),
    ("Pinterest", ("pinterest.com", "pin.it")),
    ("Imgur", ("imgur.com", "i.imgur.com")),
    ("DeviantArt", ("deviantart.com",)),
    ("Pixiv", ("pixiv.net",)),
    ("Flickr", ("flickr.com",)),
    ("ArtStation", ("artstation.com",)),
    ("Behance", ("behance.net",)),
    ("Unsplash", ("unsplash.com",)),
    ("Pexels", ("pexels.com",)),
    ("Tumblr", ("tumblr.com",)),
    ("Rumble", ("rumble.com",)),
    ("Kick", ("kick.com",)),
    ("Threads", ("threads.net", "threads.com")),
    ("Snapchat", ("snapchat.com",)),
    ("Bandcamp", ("bandcamp.com",)),
    ("Spotify", ("open.spotify.com", "play.spotify.com", "spotify.com", "spotify.link")),
    ("Anghami", ("anghami.com", "play.anghami.com")),
    ("Audiomack", ("audiomack.com",)),
    ("Mixcloud", ("mixcloud.com",)),
    ("VK", ("vk.com", "vkvideo.ru")),
    ("Streamable", ("streamable.com",)),
    ("Loom", ("loom.com",)),
]

_WINDOWS_FORBIDDEN_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_IG_USERNAME_SHORTHAND_RE = re.compile(
    r"^(?:@|(?:ig|story|stories):@?)([A-Za-z0-9](?:[A-Za-z0-9._]{0,28}[A-Za-z0-9])?)$",
    re.IGNORECASE,
)
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def parse_browser_cookie_spec(spec: str) -> tuple[str, ...]:
    """Parse 'browser' or 'browser:Profile Name' into a yt-dlp/gallery-dl cookies tuple.

    Lowercases only the browser name while preserving exact case of profile names
    (e.g. 'Chrome:Profile 1' -> ('chrome', 'Profile 1')).
    """
    cleaned = spec.strip()
    if not cleaned:
        return ()
    if ":" in cleaned:
        browser, profile = cleaned.split(":", 1)
        b = browser.strip().lower()
        p = profile.strip()
        if b and p:
            return (b, p)
        return (b,) if b else ()
    return (cleaned.lower(),)


def normalize_url(raw: str) -> str:
    """Clean and validate an input URL, expanding @username shorthand to Instagram Stories."""
    cleaned = raw.strip().strip('"').strip("'").strip()
    if not cleaned:
        raise InvalidURLError("URL cannot be empty.", suggestion="Paste a full URL or type @username for Instagram Stories.")

    # Shorthand: '@username' or 'ig:username' / 'story:username' -> Instagram Stories URL
    shorthand_match = _IG_USERNAME_SHORTHAND_RE.fullmatch(cleaned)
    if shorthand_match:
        username = shorthand_match.group(1)
        return f"https://www.instagram.com/stories/{username}/"

    if "://" not in cleaned:
        # Allow schemeless domains like youtube.com/watch?v=... or www.tiktok.com/...
        if re.match(r"^[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+([/:?#].*)?$", cleaned):
            cleaned = f"https://{cleaned}"
        else:
            raise InvalidURLError(
                f"Invalid URL: '{raw}'.",
                suggestion="Provide a valid http:// or https:// link.",
            )

    try:
        parsed = urlparse(cleaned)
        host = parsed.hostname
    except ValueError as exc:
        raise InvalidURLError(
            f"Malformed URL: '{raw}'.",
            suggestion="Check for typos or invalid brackets in the link.",
        ) from exc

    if parsed.scheme.lower() not in ("http", "https"):
        raise InvalidURLError(
            f"Unsupported URL scheme '{parsed.scheme}'. Only http and https are allowed.",
            suggestion="Provide a web URL starting with https://.",
        )

    is_ip = False
    if host:
        try:
            ipaddress.ip_address(host)
            is_ip = True
        except ValueError:
            is_ip = False

    if not host or (not is_ip and host != "localhost" and "." not in host):
        raise InvalidURLError(
            f"URL is missing a valid hostname: '{raw}'.",
            suggestion="Check for typos in the link.",
        )

    return cleaned


def _host_matches(host: str, domain: str) -> bool:
    """Return True if host is an exact match or subdomain of domain."""
    return host == domain or host.endswith(f".{domain}")


def detect_platform(url: str) -> str:
    """Return a human-friendly platform name for the URL."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]

    for platform, domains in PLATFORM_PATTERNS:
        for domain in domains:
            if _host_matches(host, domain):
                return platform

    if is_direct_image_url(url):
        return "Direct Image"
    if is_direct_media_url(url):
        return "Direct Media"

    return host or "Web"


def is_direct_media_url(url: str) -> bool:
    """Check if the URL path directly ends with a known video/audio/manifest extension."""
    path = urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in DIRECT_MEDIA_EXTENSIONS)


def is_direct_image_url(url: str) -> bool:
    """Check if the URL path directly ends with a known still image extension."""
    path = urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in IMAGE_EXTENSIONS)


def is_image_first_url(url: str) -> bool:
    """Return True for image-centric platforms and direct image URLs."""
    parsed = urlparse(url if "://" in url else f"https://{url.strip()}")
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if any(_host_matches(host, d) for d in IMAGE_FIRST_DOMAINS):
        return True
    return is_direct_image_url(url)


def suggest_download_mode(url: str) -> DownloadMode:
    """Return AUDIO for audio-first sites, IMAGE for image-first links, else VIDEO."""
    parsed = urlparse(url if "://" in url else f"https://{url.strip()}")
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]

    for domain in AUDIO_FIRST_DOMAINS:
        if _host_matches(host, domain):
            return DownloadMode.AUDIO

    path = parsed.path.lower()
    if any(path.endswith(ext) for ext in AUDIO_ONLY_EXTENSIONS):
        return DownloadMode.AUDIO

    if is_image_first_url(url):
        return DownloadMode.IMAGE

    return DownloadMode.VIDEO


def format_seconds_timestamp(seconds: float) -> str:
    """Format seconds as MM:SS or H:MM:SS for Clip UI displays."""
    total = max(0, int(round(seconds)))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def has_playlist_context(url: str) -> tuple[bool, bool]:
    """Detect whether a URL is a pure playlist or a single video inside a playlist.

    Returns:
        (is_pure_playlist, is_video_in_playlist)
    """
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    path = parsed.path.lower().rstrip("/")
    query = parse_qs(parsed.query)

    if any(_host_matches(host, d) for d in ("youtube.com", "youtu.be")):
        has_list = bool(query.get("list"))
        has_video = bool(query.get("v")) or _host_matches(host, "youtu.be") or "/shorts/" in path
        if path.endswith("/playlist") and has_list:
            return True, False
        if has_list and has_video:
            return False, True
        if path.startswith(("/@", "/channel/", "/c/", "/user/")) and path.endswith(
            ("/videos", "/shorts", "/streams")
        ):
            return True, False

    if _host_matches(host, "soundcloud.com") and "/sets/" in path:
        return True, False

    if _host_matches(host, "vimeo.com") and ("/album/" in path or "/showcase/" in path):
        return True, False

    if _host_matches(host, "spotify.com") and ("/playlist/" in path or "/album/" in path):
        return True, False

    if _host_matches(host, "instagram.com") and path.startswith("/stories/"):
        parts = [p for p in path.split("/") if p]
        # /stories/<username> (all active stories) or /stories/highlights/<id>
        if len(parts) == 2 or (len(parts) >= 3 and parts[1] == "highlights"):
            return True, False

    return False, False


def to_canonical_playlist_url(url: str) -> str:
    """Convert a YouTube watch?v=...&list=PL... link to its canonical /playlist?list=... URL.

    Leaves YouTube Radio/Mix lists (RD...) and non-YouTube URLs untouched.
    """
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not any(_host_matches(host, d) for d in ("youtube.com", "youtu.be")):
        return url
    query = parse_qs(parsed.query)
    list_ids = query.get("list")
    if not list_ids:
        return url
    list_id = list_ids[0].strip()
    if not list_id or list_id.upper().startswith("RD"):
        return url
    scheme = parsed.scheme or "https"
    base_host = "music.youtube.com" if _host_matches(host, "music.youtube.com") else "www.youtube.com"
    return f"{scheme}://{base_host}/playlist?list={quote(list_id, safe='')}"


def indices_to_playlist_items(indices: list[int]) -> str:
    """Compress sorted 1-based indices [1, 2, 3, 5, 7, 8] into compact spec '1-3,5,7-8'."""
    unique = sorted({i for i in indices if i >= 1})
    if not unique:
        return ""
    ranges: list[str] = []
    start = prev = unique[0]
    for cur in unique[1:]:
        if cur == prev + 1:
            prev = cur
        else:
            ranges.append(f"{start}-{prev}" if start != prev else str(start))
            start = prev = cur
    ranges.append(f"{start}-{prev}" if start != prev else str(start))
    return ",".join(ranges)


MAX_PLAYLIST_ITEMS_EXPANDED = 10_000


def parse_playlist_items(spec: str, *, max_items: int | None = None) -> list[int]:
    """Parse a yt-dlp-style playlist item spec like '1-5, 8, 10-12' into sorted 1-based indices."""
    cleaned = spec.strip()
    if not cleaned:
        return []

    indices: list[int] = []
    seen: set[int] = set()
    for part in cleaned.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            bounds = token.split("-", 1)
            lo_str, hi_str = bounds[0].strip(), bounds[1].strip()
            if not (lo_str.isascii() and lo_str.isdigit() and hi_str.isascii() and hi_str.isdigit()):
                raise ValueError(
                    f"Invalid playlist range '{token}'. Use numbers like '1-5' or '1-3,7,10-12'."
                )
            start, end = int(lo_str), int(hi_str)
            if start < 1 or end < start:
                raise ValueError(
                    f"Invalid playlist range '{token}': end must be >= start >= 1."
                )
            upper = min(end, max_items) if max_items is not None else end
            if upper >= start and (len(indices) + (upper - start + 1)) > MAX_PLAYLIST_ITEMS_EXPANDED:
                raise ValueError(
                    f"Playlist selection exceeds maximum allowed size ({MAX_PLAYLIST_ITEMS_EXPANDED} items)."
                )
            for idx in range(start, upper + 1):
                if idx not in seen:
                    seen.add(idx)
                    indices.append(idx)
        else:
            if not (token.isascii() and token.isdigit()):
                raise ValueError(
                    f"Invalid playlist item '{token}'. Use positive integers or ranges like '1-5,8'."
                )
            idx = int(token)
            if idx < 1:
                raise ValueError("Playlist item indices must start at 1.")
            if (max_items is None or idx <= max_items) and idx not in seen:
                if len(indices) >= MAX_PLAYLIST_ITEMS_EXPANDED:
                    raise ValueError(
                        f"Playlist selection exceeds maximum allowed size ({MAX_PLAYLIST_ITEMS_EXPANDED} items)."
                    )
                seen.add(idx)
                indices.append(idx)

    if not indices and max_items is not None:
        return []
    return indices


def sanitize_filename(name: str, max_length: int = 160) -> str:
    """Sanitize a filename to be safe on Windows, macOS, and Linux."""
    cleaned = _WINDOWS_FORBIDDEN_RE.sub("_", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "media"
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .")
    stem = cleaned.split(".")[0].rstrip(" ").upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def load_urls_from_file(
    path: Path,
    *,
    warnings_out: list[str] | None = None,
) -> list[str]:
    """Read URLs from a text file, ignoring empty lines and '#' comments.

    If warnings_out is provided, invalid lines are skipped and recorded there instead of aborting.
    """
    if not path.exists():
        raise FileNotFoundError(f"Batch file not found: {path}")

    urls: list[str] = []
    seen: set[str] = set()
    for line_no, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            normalized = normalize_url(stripped)
        except InvalidURLError as exc:
            if warnings_out is not None:
                warnings_out.append(f"{path.name}:{line_no}: {exc}")
                continue
            raise
        if normalized not in seen:
            seen.add(normalized)
            urls.append(normalized)
    return urls
