"""Structured errors and human-friendly error classification."""

from __future__ import annotations

import re

from .logging_setup import redact_sensitive_text

_DRM_WORD_RE = re.compile(r"\bdrm\b")
_LOGIN_PHRASE_RE = re.compile(r"\blog\s+in\b")


class OmniDLError(Exception):
    """Base error with category and actionable remediation advice."""

    category: str = "error"

    def __init__(
        self,
        message: str,
        *,
        category: str | None = None,
        suggestion: str | None = None,
        original_error: Exception | None = None,
    ) -> None:
        super().__init__(message)
        if category is not None:
            self.category = category
        self.suggestion = suggestion
        self.original_error = original_error


class InvalidURLError(OmniDLError):
    category = "invalid_url"


class DRMProtectedError(OmniDLError):
    category = "drm_protected"


class AuthenticationRequiredError(OmniDLError):
    category = "auth_required"


class GeoRestrictedError(OmniDLError):
    category = "geo_restricted"


class UnavailableMediaError(OmniDLError):
    category = "unavailable"


class RateLimitedError(OmniDLError):
    category = "rate_limited"


class NetworkError(OmniDLError):
    category = "network"


class MissingDependencyError(OmniDLError):
    category = "missing_dependency"


class DownloadCancelledError(OmniDLError):
    category = "cancelled"


class UnsupportedSiteError(OmniDLError):
    category = "unsupported_site"


class StorageError(OmniDLError):
    category = "storage_error"


def classify_error(exc: Exception | str) -> OmniDLError:
    """Translate raw yt-dlp / network / OS errors into structured OmniDL errors."""
    if isinstance(exc, OmniDLError):
        return exc

    raw = redact_sensitive_text(str(exc).strip() or exc.__class__.__name__)
    lower = raw.lower()
    orig = exc if isinstance(exc, Exception) else None

    if any(
        token in lower
        for token in (
            "no space left on device",
            "errno 28",
            "disk full",
            "not enough space",
            "insufficient disk space",
        )
    ):
        return StorageError(
            f"Insufficient disk space in the output folder ({raw}).",
            category="disk_full",
            suggestion="Free up disk space or choose a different Save To drive/folder.",
            original_error=orig,
        )

    if any(
        token in lower
        for token in (
            "permission denied",
            "errno 13",
            "access is denied",
            "read-only file system",
            "operation not permitted",
        )
    ) and "cookie" not in lower:
        return StorageError(
            f"Cannot write to the selected output folder ({raw}).",
            category="permission_denied",
            suggestion="Choose a writable folder (e.g. Downloads\\OmniDL) or close apps locking the file.",
            original_error=orig,
        )

    if "does not look like a netscape format cookies file" in lower:
        return AuthenticationRequiredError(
            "The selected file is not a valid Netscape cookies.txt file.",
            category="invalid_cookies_file",
            suggestion="Export cookies using the 'Get cookies.txt LOCALLY' extension (Netscape format), not a plain text file.",
            original_error=orig,
        )

    if ("cookie" in lower or "cookies.txt" in lower) and any(
        token in lower for token in ("no such file", "does not exist", "file not found", "cannot find")
    ):
        return AuthenticationRequiredError(
            f"The specified cookies file could not be found ({raw}).",
            category="cookie_file_missing",
            suggestion="Re-export cookies.txt or choose a valid cookies file path.",
            original_error=orig,
        )

    if any(
        token in lower
        for token in (
            "http error 404",
            "404 not found",
            "http error 410",
            "410 gone",
        )
    ):
        return UnavailableMediaError(
            f"The requested media is unavailable or has been removed ({raw}).",
            suggestion="Verify the URL opens in a normal browser and is not deleted.",
            original_error=orig,
        )

    if _DRM_WORD_RE.search(lower) or any(
        token in lower
        for token in (
            "widevine",
            "playready",
            "fairplay",
            "encrypted stream",
            "this video is drm protected",
        )
    ):
        return DRMProtectedError(
            "This media is protected by DRM encryption and cannot be downloaded.",
            suggestion="Only non-DRM, publicly or session-accessible media streams are supported.",
            original_error=orig,
        )

    if any(
        token in lower
        for token in (
            "could not copy",
            "cookie database",
            "failed to decrypt with dpapi",
            "app-bound",
            "could not find chrome cookies",
            "could not find edge cookies",
        )
    ):
        return AuthenticationRequiredError(
            f"Could not read browser cookies ({raw}).",
            category="cookie_access_failed",
            suggestion=(
                "Windows locks Chrome/Edge cookies while background processes run. "
                "Either close all Edge/Chrome background tasks ('taskkill /F /IM msedge.exe'), "
                "use Firefox ('--cookies-from-browser firefox'), or export a cookies.txt file "
                "using the 'Get cookies.txt LOCALLY' browser extension and pass '--cookies cookies.txt'."
            ),
            original_error=orig,
        )

    if "instagram:story" in lower and any(
        token in lower for token in ("log in", "login", "cookies", "authentication")
    ):
        return AuthenticationRequiredError(
            "Instagram Stories require a logged-in Instagram session.",
            category="auth_required",
            suggestion=(
                "Select 'Cookies: Firefox' or export a Netscape cookies.txt while logged into Instagram, "
                "then Inspect again."
            ),
            original_error=orig,
        )

    if _LOGIN_PHRASE_RE.search(lower) or any(
        token in lower
        for token in (
            "sign in to confirm",
            "login required",
            "cookies.txt",
            "--cookies",
            "cookies are required",
            "need cookies",
            "require cookies",
            "requires cookies",
            "with cookies",
            "session cookies",
            "valid cookies",
            "export cookies",
            "provide cookies",
            "passing cookies",
            "fresh cookies",
            "browser cookies",
            "age-restricted",
            "confirm your age",
            "members-only",
            "subscribers only",
            "not a bot",
            "authentication",
            "http error 401",
            "401 unauthorized",
            "http error 403",
            "403 forbidden",
            "private video",
            "you must be logged in",
        )
    ):
        if "403" in lower and "forbidden" in lower:
            return AuthenticationRequiredError(
                f"Access denied by server (HTTP 403 Forbidden: {raw}).",
                suggestion=(
                    "Try passing browser cookies (--cookies-from-browser firefox/chrome) or "
                    "updating the engine ('omnidl update') — some CDNs also block expired links or regional IPs."
                ),
                original_error=orig,
            )
        return AuthenticationRequiredError(
            f"Access requires login, cookies, or age verification ({raw}).",
            suggestion=(
                "Pass --cookies-from-browser chrome (or edge/firefox/brave) "
                "or --cookies path/to/cookies.txt to use your logged-in browser session."
            ),
            original_error=orig,
        )

    if any(
        token in lower
        for token in (
            "geo-restricted",
            "geo-blocked",
            "geoblocked",
            "not available in your country",
            "not available in your region",
            "uploader has not made this video available in your country",
            "blocked in your country",
            "blocked in your region",
        )
    ):
        return GeoRestrictedError(
            f"This media is geo-restricted in your region ({raw}).",
            suggestion="Try using --proxy <proxy_url> or a VPN connected to an allowed region.",
            original_error=orig,
        )

    if any(
        token in lower
        for token in (
            "http error 429",
            "error 429",
            "status 429",
            "429 too many",
            "'429 ",
            '"429 ',
            "too many requests",
            "rate limit",
            "ratelimit",
            "slow down",
        )
    ):
        return RateLimitedError(
            f"The platform temporarily rate-limited requests ({raw}).",
            suggestion="Wait a moment, try --rate-limit 2M, or supply browser cookies.",
            original_error=orig,
        )

    if "impersonate" in lower and ("not available" in lower or "impersonation" in lower):
        return MissingDependencyError(
            f"Browser TLS impersonation dependency (curl-cffi) is required for this site ({raw}).",
            suggestion="Install curl-cffi ('pip install curl-cffi') or download the latest official OmniDL desktop release.",
            original_error=orig,
        )

    if any(
        token in lower
        for token in (
            "ffmpeg",
            "ffprobe",
            "avconv",
            "postprocessing",
        )
    ) and ("not found" in lower or "installed" in lower or "missing" in lower):
        return MissingDependencyError(
            f"FFmpeg/FFprobe is required for merging or audio conversion ({raw}).",
            suggestion="Run 'omnidl doctor' to inspect FFmpeg status or install static-ffmpeg / system FFmpeg.",
            original_error=orig,
        )

    if any(
        token in lower
        for token in (
            "video unavailable",
            "has been removed",
            "has been deleted",
            "account associated with this video has been terminated",
            "http error 404",
            "404 not found",
            "http error 410",
            "410 gone",
            "no video formats found",
            "channel does not exist",
            "page does not exist",
            "video does not exist",
        )
    ):
        return UnavailableMediaError(
            f"The requested media is unavailable or has been removed ({raw}).",
            suggestion="Verify the URL opens in a normal browser and is not deleted.",
            original_error=orig,
        )

    if any(
        token in lower
        for token in (
            "timed out",
            "timeout",
            "connection reset",
            "connection refused",
            "getaddrinfo failed",
            "name resolution",
            "temporary failure in name resolution",
            "network is unreachable",
            "ssl:",
            "ssl ",
            "sslerror",
            "ssl_",
            "certificate verify failed",
            "tls handshake",
            "eof occurred in violation of protocol",
            "unable to download webpage",
        )
    ):
        return NetworkError(
            f"Network failure while contacting the server ({raw}).",
            suggestion="Check your internet connection, firewall, or try again with --proxy.",
            original_error=orig,
        )

    if any(
        token in lower
        for token in (
            "unsupported url",
            "no suitable extractor",
        )
    ):
        return UnsupportedSiteError(
            f"No media stream could be extracted from this URL ({raw}).",
            suggestion="Make sure the link points directly to a page containing a video, audio, or image media stream.",
            original_error=orig,
        )

    return OmniDLError(
        raw,
        category="download_failed",
        suggestion="Try updating yt-dlp ('pip install -U yt-dlp') or passing --cookies-from-browser.",
        original_error=orig,
    )
