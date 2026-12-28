"""Phase 2 (P1) tests: concurrency, Queue/SQLite, privacy, Spotify/Instagram, CLI & licenses."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnidl.cli import _preprocess_argv, build_parser
from omnidl.cli import main as cli_main
from omnidl.config import UserConfig, load_config, proxy_has_credentials
from omnidl.doctor import run_doctor
from omnidl.errors import InvalidURLError, classify_error
from omnidl.ffmpeg_resolver import FFmpegInfo
from omnidl.format_selector import build_ytdlp_options
from omnidl.history import HistoryStore, _sanitize_csv_cell
from omnidl.instagram_public import _extract_embed_gql_strings, parse_instagram_polaris_media
from omnidl.logging_setup import redact_sensitive_text
from omnidl.models import DownloadMode, DownloadRequest, DownloadResult
from omnidl.queue_manager import QueueManager
from omnidl.queue_store import QueueStore
from omnidl.service import OmniDLService
from omnidl.spotify_resolver import (
    SpotifyCollection,
    SpotifyTrack,
    _paginate_spotify_playlist,
    score_youtube_candidate,
    select_best_youtube_url,
)
from omnidl.staging import unique_destination_path
from omnidl.url_utils import (
    load_urls_from_file,
    normalize_url,
    parse_browser_cookie_spec,
    parse_playlist_items,
    sanitize_filename,
    to_canonical_playlist_url,
)
from omnidl.webui.bridge import WebUIBridge


# ---------------------------------------------------------------------------
# 1. QueueManager unification, auth-reattach enforcement & History SQLite
# ---------------------------------------------------------------------------
def test_bridge_shares_single_service_queue_manager(tmp_path: Path) -> None:
    svc = OmniDLService(
        config_path=tmp_path / "config.json",
        history_store=HistoryStore(tmp_path / "history.db"),
        queue_store=QueueStore(tmp_path / "queue.db"),
    )
    bridge = WebUIBridge(service=svc)
    assert bridge._queue is svc.queue

    res = bridge.queue_add({"url": "https://example.com/watch?v=SampleVid01"})
    assert res["ok"] is True
    assert len(svc.queue.items()) == 1


def test_restored_auth_reattach_item_fails_instead_of_running_unauthenticated(tmp_path: Path) -> None:
    db_path = tmp_path / "queue.db"
    cookies_file = tmp_path / "sample_cookies.txt"
    cookies_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

    called: list[str] = []

    class DummyEngine:
        def download(self, req: DownloadRequest, **_kwargs: object) -> DownloadResult:
            called.append(req.url)
            return DownloadResult(success=True, url=req.url, mode=req.mode)

    store1 = QueueStore(db_path)
    qm1 = QueueManager(DummyEngine(), store=store1)  # type: ignore[arg-type]
    req = DownloadRequest(
        url="https://example.com/private/SamplePost01",
        output_dir=tmp_path,
        cookies_file=cookies_file,
    )
    qm1.add(req.url, req, title="Private Sample")

    # Simulate app restart: QueueStore loads item with needs_auth_reattach=True and cookies_file=None
    store2 = QueueStore(db_path)
    qm2 = QueueManager(DummyEngine(), store=store2)  # type: ignore[arg-type]
    assert qm2.needs_auth_reattach_count == 1
    assert qm2.items()[0].request.cookies_file is None

    done = threading.Event()
    qm2.set_callbacks(on_queue_idle=done.set)
    assert qm2.start() is True
    assert done.wait(timeout=5.0)
    assert called == []  # Never silently ran without cookies!
    item = qm2.items()[0]
    assert item.status == "failed"
    assert "cookies.txt" in item.progress_message


def test_history_csv_sanitizes_leading_spaces_and_exports_unlimited(tmp_path: Path) -> None:
    assert _sanitize_csv_cell("  =CMD|' /C calc'!A0").startswith("'")
    assert _sanitize_csv_cell("\t+1+1").startswith("'")
    assert _sanitize_csv_cell("Normal Sample Title") == "Normal Sample Title"

    store = HistoryStore(tmp_path / "history.db")
    req = DownloadRequest(url="https://example.com/v/Sample01", output_dir=tmp_path)
    for i in range(5):
        store.record(
            req,
            DownloadResult(
                success=True,
                url=f"https://example.com/v/Sample{i:02d}",
                mode=DownloadMode.VIDEO,
                title=f"  =SUM(A{i}:B{i})",
                platform="Example",
            ),
        )
    csv_out = tmp_path / "export.csv"
    exported = store.export_entries(csv_out, fmt="csv")
    assert exported == 5
    content = csv_out.read_text(encoding="utf-8-sig")
    assert "'  =SUM(A0:B0)" in content


def test_history_concurrent_writes_succeed(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "history.db")
    req = DownloadRequest(url="https://example.com/v/Sample01", output_dir=tmp_path)
    errors: list[Exception] = []

    def _worker(tid: int) -> None:
        try:
            for i in range(8):
                store.record(
                    req,
                    DownloadResult(
                        success=True,
                        url=f"https://example.com/v/T{tid}_{i}",
                        mode=DownloadMode.VIDEO,
                        title=f"Sample {tid}-{i}",
                    ),
                )
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(t,)) for t in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)
    assert not errors
    assert store.count() == 32


# ---------------------------------------------------------------------------
# 2. URL Utils, Browser:Profile Specs & Staging MAX_PATH
# ---------------------------------------------------------------------------
def test_browser_profile_spec_preserves_profile_case(tmp_path: Path) -> None:
    assert parse_browser_cookie_spec("Chrome:Profile 1") == ("chrome", "Profile 1")
    assert parse_browser_cookie_spec("FIREFOX") == ("firefox",)

    req = DownloadRequest(
        url="https://example.com/v/Sample01",
        output_dir=tmp_path,
        cookies_from_browser="Chrome:Profile 1",
    )
    opts = build_ytdlp_options(req, FFmpegInfo(None, None, "none"))
    assert opts["cookiesfrombrowser"] == ("chrome", "Profile 1")


def test_url_utils_ipv6_oom_cap_reserved_names_and_canonical_quote() -> None:
    assert normalize_url("https://[2001:db8::1]/sample.mp4") == "https://[2001:db8::1]/sample.mp4"
    with pytest.raises(InvalidURLError):
        normalize_url("http://[invalid-ipv6")

    assert sanitize_filename("CON .txt").startswith("_")
    assert (
        to_canonical_playlist_url("https://www.youtube.com/watch?v=SampleVid01&list=PLSample&foo=1")
        == "https://www.youtube.com/playlist?list=PLSample"
    )

    with pytest.raises(ValueError, match="maximum allowed size"):
        parse_playlist_items("1-9999999")
    with pytest.raises(ValueError):
        parse_playlist_items("١-٥")  # Non-ASCII digits rejected


def test_staging_clamps_long_paths_under_max_path(tmp_path: Path) -> None:
    very_long = "A" * 300 + ".mp4"
    clamped = unique_destination_path(tmp_path / very_long)
    assert len(str(clamped)) <= 240
    assert clamped.suffix == ".mp4"


# ---------------------------------------------------------------------------
# 3. Spotify Matcher & Pagination + Instagram Linear Parser
# ---------------------------------------------------------------------------
def test_spotify_word_boundary_and_min_score_threshold() -> None:
    track = SpotifyTrack(
        title="Recovery",
        artists=["Example Artist"],
        duration_seconds=210.0,
    )
    # "Recovery" contains substring "cover" — must NOT receive the -35 cover penalty
    good = {
        "title": "Example Artist - Recovery (Official Audio)",
        "channel": "Example Artist - Topic",
        "duration": 211,
        "id": "SampleGood01",
    }
    score = score_youtube_candidate(track, good)
    assert score > 100.0
    assert select_best_youtube_url(track, [good]) == "https://www.youtube.com/watch?v=SampleGood01"

    # Completely irrelevant video must be rejected by min_score=15.0
    unrelated = {
        "title": "Unrelated Cooking Vlog",
        "channel": "Random Kitchen",
        "duration": 900,
        "id": "SampleBad001",
    }
    assert select_best_youtube_url(track, [unrelated]) is None


def test_spotify_album_pagination_deduplicates_tracks(monkeypatch: pytest.MonkeyPatch) -> None:
    col = SpotifyCollection(
        kind="album",
        spotify_id="SampleAlbum01",
        title="Sample Big Album",
        tracks=[SpotifyTrack(title="Track 1", artists=["Example"], spotify_id="T1", track_number=1)],
        total_track_count=2,
    )

    def _fake_fetch(url: str, _token: str, **_kw: object) -> dict[str, object]:
        assert "/v1/albums/SampleAlbum01/tracks" in url
        return {
            "total": 2,
            "items": [
                {"id": "T1", "name": "Track 1", "artists": [{"name": "Example"}], "duration_ms": 180000},
                {"id": "T2", "name": "Track 2", "artists": [{"name": "Example"}], "duration_ms": 190000},
            ],
            "next": None,
        }

    monkeypatch.setattr("omnidl.spotify_resolver._fetch_spotify_json_with_token", _fake_fetch)
    _paginate_spotify_playlist(col, "fake_token")
    assert [t.spotify_id for t in col.tracks] == ["T1", "T2"]


def test_instagram_embed_parser_linear_no_redos_and_no_video_poster_degrade() -> None:
    # Adversarial 100KB string of escaped quotes without closing quote must finish instantaneously
    adversarial = '"' + ('\\"' * 50_000) + "shortcode_media"
    t0 = time.monotonic()
    assert _extract_embed_gql_strings(adversarial) == []
    assert (time.monotonic() - t0) < 0.5

    # Video slide missing video_url must NOT silently degrade into a photo slide
    payload = {
        "shortcode_media": {
            "is_video": True,
            "display_url": "https://example.com/poster.jpg",
            "owner": {"username": "example_creator"},
        }
    }
    assert parse_instagram_polaris_media(payload, shortcode="SampleCode1") is None


# ---------------------------------------------------------------------------
# 4. Privacy, Config, Errors, Doctor & CLI
# ---------------------------------------------------------------------------
def test_logging_redaction_json_unc_and_word_boundary() -> None:
    assert "considering" in redact_sensitive_text("considering option inside app")
    assert "[REDACTED]" in redact_sensitive_text('{"password": "secret123", "token": "abc"}')
    assert "secret123" not in redact_sensitive_text('{"password": "secret123"}')
    assert "[REDACTED]" in redact_sensitive_text(r"\\fileserver\share\my_cookies.txt")


def test_config_strict_bools_corrupt_backup_and_proxy_creds_rejected(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text("{corrupt json", encoding="utf-8")
    loaded = load_config(cfg_path)
    assert isinstance(loaded, UserConfig)
    assert (tmp_path / "config.json.bak").is_file()

    cfg_bool = UserConfig(compat_mp4="false", default_proxy="http://user:pass@127.0.0.1:8080")  # type: ignore[arg-type]
    assert cfg_bool.compat_mp4 is False
    assert cfg_bool.default_proxy is None
    assert proxy_has_credentials("http://user:pass@127.0.0.1:8080") is True
    assert proxy_has_credentials("socks5://127.0.0.1:1080") is False

    svc = OmniDLService(
        config_path=tmp_path / "svc_config.json",
        history_store=HistoryStore(tmp_path / "h.db"),
        queue_store=QueueStore(tmp_path / "q.db"),
    )
    with pytest.raises(ValueError, match="Proxy credentials"):
        svc.update_settings({"default_proxy": "http://alice:secret@127.0.0.1:8080"})


def test_errors_404_before_drm_and_strict_login_cookie_matching() -> None:
    err_404 = classify_error("HTTP Error 404: Not Found for https://example.com/drm/item")
    assert err_404.category == "unavailable"

    err_blog = classify_error("Failed to parse blog in archive")
    assert err_blog.category == "download_failed"

    err_generic = classify_error("Unexpected server error mentioning cookies policy page")
    assert err_generic.category == "download_failed"


def test_cli_flag_before_url_batch_skip_invalid_and_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _preprocess_argv(["-a", "https://example.com/watch?v=Sample01"]) == [
        "download",
        "-a",
        "https://example.com/watch?v=Sample01",
    ]
    parser = build_parser(UserConfig())
    ns = parser.parse_args(_preprocess_argv(["-a", "--cookies-from-browser", "chrome:Profile 1", "https://example.com/v"]))
    assert ns.command == "download"
    assert ns.audio is True
    assert ns.cookies_from_browser == "chrome:Profile 1"

    batch_file = tmp_path / "urls.txt"
    batch_file.write_text("not a url\nhttps://example.com/v/Sample01\n", encoding="utf-8")
    warns: list[str] = []
    urls = load_urls_from_file(batch_file, warnings_out=warns)
    assert urls == ["https://example.com/v/Sample01"]
    assert len(warns) == 1

    monkeypatch.setenv("OMNIDL_CONFIG_DIR", str(tmp_path))
    assert cli_main(["config", "--set", "default_proxy=http://u:p@127.0.0.1:8080"]) == 2

    # Doctor checks rich as missing if absent
    monkeypatch.setattr("omnidl.doctor._pkg_version", lambda name, _dist=None: None if name == "rich" else "1.0")
    monkeypatch.setattr("omnidl.doctor.resolve_ffmpeg", lambda *_a, **_kw: FFmpegInfo(None, None, "none"))
    monkeypatch.setattr("omnidl.doctor.resolve_js_runtime", lambda: SimpleNamespace(available=False, name=None, source="missing", path=None))
    rep = run_doctor(auto_fetch_ffmpeg=False)
    rich_check = next(c for c in rep.checks if c.name.startswith("rich"))
    assert rich_check.status == "missing"


def test_bundled_local_gpl_license_texts_and_notices() -> None:
    root = Path(__file__).resolve().parents[1]
    gpl2 = root / "licenses" / "GPL-2.0.txt"
    gpl3 = root / "licenses" / "GPL-3.0.txt"
    notice = (root / "THIRD_PARTY_LICENSES.txt").read_text(encoding="utf-8")
    assert gpl2.is_file() and "Version 2, June 1991" in gpl2.read_text(encoding="utf-8")
    assert gpl3.is_file() and "Version 3, 29 June 2007" in gpl3.read_text(encoding="utf-8")
    for required in ("licenses/GPL-2.0.txt", "licenses/GPL-3.0.txt", "pythonnet", "clr-loader", "bottle", "BSD-2-Clause"):
        assert required in notice
