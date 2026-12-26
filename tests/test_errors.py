"""Tests for error classification and actionable hints."""

from __future__ import annotations

import pytest

from omnidl.errors import (
    AuthenticationRequiredError,
    DRMProtectedError,
    GeoRestrictedError,
    MissingDependencyError,
    NetworkError,
    RateLimitedError,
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
    ],
)
def test_classify_error_categories(raw: str, expected_cls: type[Exception]) -> None:
    err = classify_error(RuntimeError(raw))
    assert isinstance(err, expected_cls)
    assert err.suggestion is not None
