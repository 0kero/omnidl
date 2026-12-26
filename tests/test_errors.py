"""Tests for error classification and actionable hints."""

from __future__ import annotations

import pytest

from omnidl.errors import (
    AuthenticationRequiredError,
    DRMProtectedError,
    GeoRestrictedError,
    MissingDependencyError,
    NetworkError,
    OmniDLError,
    RateLimitedError,
    StorageError,
    UnavailableMediaError,
    UnsupportedSiteError,
    classify_error,
)


@pytest.mark.parametrize(
    ("raw", "expected_cls"),
    [
        ("ERROR: This video is DRM protected (Widevine)", DRMProtectedError),
        ("Could not copy Chrome cookie database. See https://github.com/yt-dlp/yt-dlp/issues/7271", AuthenticationRequiredError),
        ("Sign in to confirm you're not a bot", AuthenticationRequiredError),
        ("HTTP Error 403: Forbidden", AuthenticationRequiredError),
        ("This video is age-restricted and only available on YouTube", AuthenticationRequiredError),
        ("Video is geo-restricted and not available in your country", GeoRestrictedError),
        ("HTTP Error 429: Too Many Requests", RateLimitedError),
        ("ffmpeg not found. Please install or provide the path", MissingDependencyError),
        ("Video unavailable. This video has been removed by the uploader", UnavailableMediaError),
        ("Connection reset by peer / timed out", NetworkError),
        ("Unsupported URL: https://example.com/page", UnsupportedSiteError),
        ("OSError: [Errno 28] No space left on device", StorageError),
        ("PermissionError: [Errno 13] Permission denied: 'D:\\out.mp4'", StorageError),
        ("cookies.txt: No such file or directory", AuthenticationRequiredError),
    ],
)
def test_classify_error_categories(raw: str, expected_cls: type[Exception]) -> None:
    err = classify_error(RuntimeError(raw))
    assert isinstance(err, expected_cls)
    assert err.suggestion is not None


def test_classify_error_avoids_region_false_positive() -> None:
    err = classify_error("Unexpected error while processing video 'Best Food in the Region'")
    assert type(err) is OmniDLError
    assert err.category == "download_failed"
