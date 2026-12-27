"""Hardening unit tests for Phase 3 Group 3 (final 14 core utility, storage & service modules)."""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from omnidl.config import load_config
from omnidl.doctor import run_doctor
from omnidl.errors import (
    DRMProtectedError,
    MissingDependencyError,
    NetworkError,
    RateLimitedError,
    UnavailableMediaError,
    UnsupportedSiteError,
    classify_error,
)
from omnidl.ffmpeg_resolver import FFmpegInfo
from omnidl.format_selector import build_ytdlp_options, parse_rate_limit
from omnidl.history import HistoryStore, _summarize_format
from omnidl.logging_setup import configure_logging, redact_sensitive_text
from omnidl.models import (
    AudioFormat,
    ClipRange,
    DownloadMode,
    DownloadRequest,
    DownloadResult,
    parse_timestamp_to_seconds,
)
from omnidl.queue_manager import QueueManager
from omnidl.queue_store import QueueStore, deserialize_download_request
from omnidl.service import OmniDLService
from omnidl.updater import AppUpdateCheckResult, UpdateCheckResult
from omnidl.url_utils import has_playlist_context, to_canonical_playlist_url

# ---------------------------------------------------------------------------
# 1. logging_setup — Traceback & space-path redaction
# ---------------------------------------------------------------------------


def test_logging_redacts_tracebacks_and_cookie_paths_with_spaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path))
    log_path = configure_logging(level=logging.INFO, force=True)
    logger = logging.getLogger("omnidl.test_privacy")

    try:
        raise RuntimeError(
            "Proxy http://sample_user:sample_pass@proxy.example.com:8080 failed "
            "using C:\\Users\\Sample User\\my_cookies.txt and client_secret=top_secret_123"
        )
    except RuntimeError:
        logger.exception("Download crashed")

    logger.info("Using C:/Users/Sample User/ig_cookies.txt with Cookie: sessionid=xyz999; ds_user_id=42")

    # Flush handlers before reading
    for h in logging.getLogger("omnidl").handlers:
        h.flush()

    content = log_path.read_text(encoding="utf-8")
    assert "sample_pass" not in content
    assert "sample_user" not in content
    assert "my_cookies.txt" not in content
    assert "ig_cookies.txt" not in content
    assert "top_secret_123" not in content
    assert "xyz999" not in content
    assert "[REDACTED]" in content


def test_redact_sensitive_text_preserves_unrelated_paths() -> None:
    text = r"Saved C:\Downloads\sample_video.mp4 with C:\Users\Sample User\site_cookies.txt"
    redacted = redact_sensitive_text(text)
    assert r"C:\Downloads\sample_video.mp4" in redacted
    assert "site_cookies.txt" not in redacted
    assert "[REDACTED]" in redacted


# ---------------------------------------------------------------------------
# 2. errors — False positive elimination & gallery-dl 404/410 classification
# ---------------------------------------------------------------------------


def test_classify_error_no_429_false_positive_on_media_id() -> None:
    err = classify_error(
        "HttpError: '404 Not Found' for 'https://example.com/api/v1/media/4056429123456789012/info/'"
    )
    assert isinstance(err, UnavailableMediaError)
    assert not isinstance(err, RateLimitedError)


def test_classify_error_real_429_still_rate_limited() -> None:
    assert isinstance(classify_error("HTTP Error 429: Too Many Requests"), RateLimitedError)
    assert isinstance(classify_error("HttpError: '429 Too Many Requests'"), RateLimitedError)


def test_classify_error_no_drm_or_ssl_substring_false_positives() -> None:
    drm_false = classify_error("Failed to fetch https://example.com/watch?v=abcdrm12345")
    assert not isinstance(drm_false, DRMProtectedError)
    assert isinstance(classify_error("This stream is protected by DRM"), DRMProtectedError)

    ssl_false = classify_error("Unexpected hassle in classlist parser")
    assert not isinstance(ssl_false, NetworkError)
    assert isinstance(classify_error("SSL: CERTIFICATE_VERIFY_FAILED"), NetworkError)


def test_classify_error_410_and_clean_user_suggestions() -> None:
    assert isinstance(classify_error("HttpError: '410 Gone'"), UnavailableMediaError)

    imp_err = classify_error("Impersonate target chrome is not available")
    assert isinstance(imp_err, MissingDependencyError)
    assert "rebuild OmniDL.exe" not in (imp_err.suggestion or "")

    unsup = classify_error("Unsupported URL: https://example.com/page")
    assert isinstance(unsup, UnsupportedSiteError)
    assert "image" in (unsup.suggestion or "").lower()


# ---------------------------------------------------------------------------
# 3. format_selector — Reject 0 rate limit & clamp concurrent fragments
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_spec", ["0", "0M", "0.0K", "0G"])
def test_parse_rate_limit_rejects_zero(bad_spec: str) -> None:
    with pytest.raises(ValueError, match="greater than 0"):
        parse_rate_limit(bad_spec)


def test_build_ytdlp_options_clamps_concurrent_fragments(tmp_path: Path) -> None:
    ff = FFmpegInfo(ffmpeg_path=None, ffprobe_path=None, source="not found")
    req_high = DownloadRequest(
        url="https://example.com/SampleVid01",
        output_dir=tmp_path,
        concurrent_fragments=99,
    )
    req_low = DownloadRequest(
        url="https://example.com/SampleVid01",
        output_dir=tmp_path,
        concurrent_fragments=0,
    )
    assert build_ytdlp_options(req_high, ff)["concurrent_fragment_downloads"] == 16
    assert build_ytdlp_options(req_low, ff)["concurrent_fragment_downloads"] == 1


# ---------------------------------------------------------------------------
# 4. models — Timestamp & ClipRange strict validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_ts", ["", "-5", "-1:30", "01:-30", "01:75", "01:60:00", "01:00:60", "01:inf", "nan"])
def test_parse_timestamp_rejects_invalid_tokens(bad_ts: str) -> None:
    with pytest.raises(ValueError):
        parse_timestamp_to_seconds(bad_ts)


def test_clip_range_rejects_nan_and_inf() -> None:
    with pytest.raises(ValueError):
        ClipRange(start=float("nan"), end=10.0)
    with pytest.raises(ValueError):
        ClipRange(start=0.0, end=float("inf"))


# ---------------------------------------------------------------------------
# 5. url_utils — Strict host suffix matching against lookalike domains
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "spoof_url",
    [
        "https://notyoutube.com/playlist?list=PLSample123",
        "https://notyoutube.com/watch?v=SampleVid01&list=PLSample123",
        "https://myinstagram.com/stories/sample_creator/",
        "https://fakespotify.com/playlist/SamplePL123",
        "https://notsoundcloud.com/sample_creator/sets/mix",
        "https://notvimeo.com/album/12345",
    ],
)
def test_has_playlist_context_rejects_lookalike_domains(spoof_url: str) -> None:
    assert has_playlist_context(spoof_url) == (False, False)


def test_to_canonical_playlist_url_ignores_lookalike_domain() -> None:
    spoof = "https://notyoutube.com/watch?v=SampleVid01&list=PLSample123"
    assert to_canonical_playlist_url(spoof) == spoof


# ---------------------------------------------------------------------------
# 6. config & service — Self-healing config + full settings validation
# ---------------------------------------------------------------------------


def test_load_config_self_heals_corrupted_values(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "output_dir": "",
                "theme": "neon",
                "palette": "onyx",
                "default_mode": "aliens",
                "default_quality": "99999p",
                "default_audio_format": "exe",
                "default_image_format": "bmp",
                "concurrent_fragments": "bad",
                "default_subtitle_langs": "en, ar",
            }
        ),
        encoding="utf-8",
    )
    cfg = load_config(cfg_path)
    assert cfg.output_dir
    assert cfg.theme == "dark"
    assert cfg.palette == "indigo"
    assert cfg.default_mode == "video"
    assert cfg.default_quality == "best"
    assert cfg.default_audio_format == "mp3"
    assert cfg.default_image_format == "original"
    assert cfg.concurrent_fragments == 4
    assert cfg.default_subtitle_langs == ["en", "ar"]


def test_service_update_settings_strict_validation_and_check_updates(tmp_path: Path) -> None:
    svc = OmniDLService(
        config_path=tmp_path / "config.json",
        history_store=HistoryStore(tmp_path / "history.db"),
        queue_store=QueueStore(tmp_path / "queue.db"),
        engine=MagicMock(),
    )

    for bad_patch in (
        {"default_mode": "aliens"},
        {"default_quality": "banana"},
        {"default_audio_format": "exe"},
        {"default_audio_bitrate": "abc"},
        {"cookies_from_browser": "unknownbrowser"},
        {"output_dir": "   "},
        {"default_rate_limit": "0M"},
    ):
        with pytest.raises(ValueError):
            svc.update_settings(bad_patch)

    updated = svc.update_settings(
        {
            "default_mode": "audio",
            "default_quality": "1080p",
            "default_audio_format": "flac",
            "default_audio_bitrate": "0",
            "cookies_from_browser": "firefox:default",
        }
    )
    assert updated["default_mode"] == "audio"
    assert updated["default_quality"] == "1080p"
    assert updated["default_audio_format"] == "flac"
    assert updated["default_audio_bitrate"] == "0"
    assert updated["cookies_from_browser"] == "firefox:default"

    req = svc.build_request({"url": "https://example.com/SampleVid01", "concurrent_fragments": 99})
    assert req.concurrent_fragments == 16

    fake_eng = UpdateCheckResult(
        current_version="2026.01.01",
        latest_version="2026.02.01",
        update_available=True,
        artifacts=[],
        gallery_dl_current="1.30.0",
        gallery_dl_latest="1.32.0",
    )
    fake_app = AppUpdateCheckResult(
        current_version="3.2.0",
        latest_version="3.2.0",
        update_available=False,
    )
    with (
        patch("omnidl.service.check_for_updates", return_value=fake_eng),
        patch("omnidl.service.check_for_app_update", return_value=fake_app),
    ):
        res = svc.check_updates(install_engine=False)
    assert res["engine"]["gallery_dl_current"] == "1.30.0"
    assert res["engine"]["gallery_dl_latest"] == "1.32.0"


# ---------------------------------------------------------------------------
# 7. queue_manager & queue_store — Batched add_many & safe deserialization
# ---------------------------------------------------------------------------


def test_queue_add_many_persists_once_and_handles_oserror_cookie_cleanup(tmp_path: Path) -> None:
    store = QueueStore(tmp_path / "queue.db")
    qm = QueueManager(MagicMock(), store=store)
    req = DownloadRequest(url="https://example.com/template", output_dir=tmp_path)

    with patch.object(store, "save_rows", wraps=store.save_rows) as spy_save:
        added, rejected = qm.add_many(
            [
                "https://example.com/SampleVid01",
                "https://example.com/SampleVid02",
                "https://example.com/SampleVid03",
                "not a valid url",
            ],
            req,
        )
    assert len(added) == 3
    assert len(rejected) == 1
    assert spy_save.call_count == 1

    # _maybe_cleanup_deferred_cookie_file must not crash on OSError in Path.resolve()
    with patch.object(Path, "resolve", side_effect=OSError("drive removed")):
        assert qm._maybe_cleanup_deferred_cookie_file(tmp_path / "cookies.txt") is False


def test_queue_store_deserialize_clamps_bounds_and_strips_legacy_proxy_creds() -> None:
    raw = json.dumps(
        {
            "url": "https://example.com/SampleVid01",
            "proxy": "http://sample_user:sample_pass@proxy.example.com:8080",
            "concurrent_fragments": "corrupt",
            "retries": 9999,
        }
    )
    req = deserialize_download_request(raw, "https://example.com/fallback")
    assert req.proxy is None
    assert req.concurrent_fragments == 4
    assert req.retries == 50


# ---------------------------------------------------------------------------
# 8. history — Malformed JSON resilience, LIKE wildcard escaping & atomic export
# ---------------------------------------------------------------------------


def test_history_resilient_json_literal_like_search_and_atomic_export(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "history.db")
    req_a = DownloadRequest(url="https://example.com/1", output_dir=tmp_path)
    res_a = DownloadResult(
        success=True,
        url="https://example.com/1",
        mode=DownloadMode.VIDEO,
        platform="YouTube",
        title="100% Pure Sample_Video",
    )
    req_b = DownloadRequest(url="https://example.com/2", output_dir=tmp_path)
    res_b = DownloadResult(
        success=True,
        url="https://example.com/2",
        mode=DownloadMode.AUDIO,
        platform="YouTube",
        title="1000 Regular SampleXVideo",
    )
    id_a = store.record(req_a, res_a)
    store.record(req_b, res_b)

    # Corrupt file_paths_json of one row directly in SQLite
    with contextlib.closing(sqlite3.connect(str(tmp_path / "history.db"))) as conn, conn:
        conn.execute("UPDATE downloads SET file_paths_json = '{bad json' WHERE id = ?", (id_a,))

    # Must not crash on malformed JSON
    all_entries = store.list_entries()
    assert len(all_entries) == 2
    entry_a = next(e for e in all_entries if e.id == id_a)
    assert entry_a.file_paths == []

    # Literal '%' and '_' search must NOT match wildcards
    pct_hits = store.list_entries(search="100%")
    assert [e.title for e in pct_hits] == ["100% Pure Sample_Video"]

    under_hits = store.list_entries(search="Sample_Video")
    assert [e.title for e in under_hits] == ["100% Pure Sample_Video"]

    # Format summary uses result.mode consistently
    assert _summarize_format(
        DownloadRequest(url="https://example.com/x", mode=DownloadMode.VIDEO, audio_format=AudioFormat.MP3),
        DownloadResult(success=True, url="https://example.com/x", mode=DownloadMode.AUDIO),
    ) == "MP3 (192k)"

    # Atomic JSON & CSV export leave no temp files
    json_out = tmp_path / "export.json"
    csv_out = tmp_path / "export.csv"
    assert store.export_entries(json_out, fmt="json") == 2
    assert store.export_entries(csv_out, fmt="csv") == 2
    assert json_out.is_file() and csv_out.is_file()
    assert not list(tmp_path.glob(".history_export_*.tmp"))

    with pytest.raises(ValueError, match="Unsupported export format"):
        store.export_entries(tmp_path / "export.xml", fmt="xml")


# ---------------------------------------------------------------------------
# 9. ffmpeg_resolver & doctor — is_file() guard & Pillow diagnostic
# ---------------------------------------------------------------------------


def test_ffmpeg_info_rejects_directories_and_doctor_checks_pillow(tmp_path: Path) -> None:
    dir_info = FFmpegInfo(ffmpeg_path=tmp_path, ffprobe_path=tmp_path, source="test")
    assert dir_info.available is False
    assert dir_info.has_ffprobe is False

    report = run_doctor(auto_fetch_ffmpeg=False)
    check_names = [c.name for c in report.checks]
    assert any("Pillow" in name for name in check_names)
