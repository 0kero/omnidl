"""v3.6.1 hotfix regression tests (CSP, staging IDs, animated GIF->WebP, CGNAT, redaction, uninstall)."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from omnidl.errors import classify_error
from omnidl.ffmpeg_resolver import FFmpegInfo
from omnidl.format_selector import build_ytdlp_options
from omnidl.history import HistoryStore
from omnidl.http_client import build_safe_opener, validate_http_url
from omnidl.logging_setup import redact_sensitive_text
from omnidl.models import DownloadMode, DownloadRequest, DownloadResult, ImageFormat
from omnidl.probe_service import extract_output_paths
from omnidl.queue_manager import QueueManager
from omnidl.queue_store import QueueStore
from omnidl.service import OmniDLService
from omnidl.staging import strip_staging_id_tag
from omnidl.subtitle_service import is_subtitle_error
from omnidl.web_image_fallback import convert_image_file
from omnidl.webui.bridge import WebUIBridge
from omnidl.windows_installer import _write_uninstaller_script

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_csp_allows_pywebview_eval_and_blocks_network() -> None:
    html = (REPO_ROOT / "src" / "omnidl" / "webui" / "static" / "index.html").read_text(encoding="utf-8")
    assert "'unsafe-eval'" in html
    assert "connect-src 'none'" in html
    assert 'id="autoSubCookieNotice"' in html


def test_uninstall_script_uses_delayed_expansion_for_special_chars(tmp_path: Path) -> None:
    install_dir = tmp_path / "R&D ^ Sample %USER%"
    install_dir.mkdir(parents=True)
    cmd_path = _write_uninstaller_script(
        install_dir,
        tmp_path / "Start.lnk",
        tmp_path / "Desktop.lnk",
    )
    text = cmd_path.read_text(encoding="utf-8")
    assert 'cmd /v:on /c timeout /t 2 /nobreak ^>nul ^& rmdir /s /q "!OMNIDL_DIR!"' in text


def test_staging_strip_id_handles_leading_and_double_underscores() -> None:
    assert strip_staging_id_tag("Sample Video __oid__LeadingId01__ [1080p].mp4") == "Sample Video [1080p].mp4"
    assert strip_staging_id_tag("Sample Video __oid_abc__def123__ [720p].mp4") == "Sample Video [720p].mp4"


def test_extract_output_paths_includes_sidecar_subtitles(tmp_path: Path) -> None:
    vid = tmp_path / "sample.mp4"
    sub = tmp_path / "sample.en.vtt"
    vid.write_bytes(b"video")
    sub.write_text("WEBVTT\n", encoding="utf-8")
    info = {
        "filepath": str(vid),
        "requested_subtitles": {"en": {"filepath": str(sub)}},
    }
    paths = extract_output_paths(info)
    assert vid in paths
    assert sub in paths


def test_animated_gif_to_webp_preserves_multiple_frames(tmp_path: Path) -> None:
    gif_path = tmp_path / "anim.gif"
    f1 = Image.new("RGB", (16, 16), (255, 0, 0))
    f2 = Image.new("RGB", (16, 16), (0, 255, 0))
    f1.save(gif_path, save_all=True, append_images=[f2], duration=100, loop=0)

    out_webp = convert_image_file(gif_path, ImageFormat.WEBP, overwrite=True)
    assert out_webp.suffix == ".webp"
    with Image.open(out_webp) as out_img:
        assert getattr(out_img, "is_animated", False) is True
        assert getattr(out_img, "n_frames", 1) == 2


def test_http_client_blocks_cgnat_and_keeps_system_proxy_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError, match="SSRF"):
        validate_http_url("http://100.64.0.1/internal", resolve_dns=False)

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:8888")
    opener = build_safe_opener(proxy=None)
    handler_names = [type(h).__name__ for h in opener.handlers]
    assert "ProxyHandler" in handler_names
    assert "FileHandler" not in handler_names


def test_bridge_strips_ffmpeg_location_and_service_coerces_bools(tmp_path: Path) -> None:
    svc = OmniDLService(
        config_path=tmp_path / "config.json",
        history_store=HistoryStore(tmp_path / "h.db"),
        queue_store=QueueStore(tmp_path / "q.db"),
    )
    bridge = WebUIBridge(service=svc)
    sanitized = bridge._sanitize_bridge_payload(
        {"url": "https://example.com/v", "ffmpeg_location": "C:\\evil\\calc.exe"}
    )
    assert "ffmpeg_location" not in sanitized

    updated = svc.update_settings({"compat_mp4": "false", "organize_by_platform": "false"})
    assert updated["compat_mp4"] is False
    assert updated["organize_by_platform"] is False


def test_redaction_in_errors_history_and_single_quoted_dicts(tmp_path: Path) -> None:
    assert "secret123" not in redact_sensitive_text("{'token': 'secret123'}")

    err = classify_error("Failed connecting via http://alice:secretpass@127.0.0.1:8080")
    assert "secretpass" not in str(err)

    hs = HistoryStore(tmp_path / "history.db")
    req = DownloadRequest(url="https://example.com/v?token=topsecret99", output_dir=tmp_path)
    hs.record(
        req,
        DownloadResult(
            success=False,
            url="https://example.com/v?token=topsecret99",
            mode=DownloadMode.VIDEO,
            error_message="Proxy http://bob:mysecret@proxy.example.com failed",
        ),
    )
    entry = hs.list_entries(limit=1)[0]
    assert "topsecret99" not in entry.url
    assert "mysecret" not in (entry.error_message or "")


def test_subtitle_error_regex_avoids_subreddit_false_positive() -> None:
    assert is_subtitle_error("HTTP Error 429: Too Many Requests on subreddit page") is False
    assert is_subtitle_error("HTTP Error 429: Too Many Requests for timedtext?tlang=ar") is True


def test_sponsorblock_remove_embeds_subtitles_before_cutting(tmp_path: Path) -> None:
    ff = tmp_path / "ffmpeg.exe"
    ff.write_bytes(b"MZ")
    req = DownloadRequest(
        url="https://example.com/v",
        mode=DownloadMode.VIDEO,
        subtitles=True,
        sponsorblock="remove",
        output_dir=tmp_path,
    )
    opts = build_ytdlp_options(req, FFmpegInfo(ff, None, "test"))
    keys = [pp["key"] for pp in opts["postprocessors"]]
    assert keys.index("FFmpegEmbedSubtitle") < keys.index("ModifyChapters")


def test_queue_preserves_cookies_on_partial_failure(tmp_path: Path) -> None:
    ck = tmp_path / "sample_cookies.txt"
    ck.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

    class _PartialEngine:
        def download(self, req: DownloadRequest, **_kw: object) -> DownloadResult:
            return DownloadResult(
                success=True,
                url=req.url,
                mode=req.mode,
                failed_items=["Track 2 (unavailable)"],
            )

    qm = QueueManager(_PartialEngine(), store=QueueStore(tmp_path / "q.db"))  # type: ignore[arg-type]
    req = DownloadRequest(
        url="https://example.com/pl",
        output_dir=tmp_path,
        cookies_file=ck,
        auto_delete_cookies_file=True,
    )
    qm.add(req.url, req)
    qm.start()
    qm.wait_until_idle(timeout=5.0)
    assert ck.is_file()  # Must NOT delete cookies.txt when failed_items is non-empty


def test_inno_setup_cleans_internal_dir_on_upgrade() -> None:
    iss = (REPO_ROOT / "installer" / "omnidl.iss").read_text(encoding="utf-8")
    assert "[InstallDelete]" in iss
    assert '{app}\\_internal' in iss
