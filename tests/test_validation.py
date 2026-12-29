"""Unit tests for shared validation helpers, SSRF multicast blocking, and bridge output_dir guard."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnidl.history import HistoryStore
from omnidl.http_client import validate_http_url
from omnidl.queue_store import QueueStore
from omnidl.service import OmniDLService
from omnidl.validation import (
    coerce_bool,
    is_dangerous_system_dir,
    proxy_has_credentials,
    validate_audio_bitrate,
    validate_browser_cookies,
    validate_concurrent_fragments,
    validate_output_dir,
    validate_proxy_url,
    validate_sponsorblock,
)
from omnidl.webui.bridge import WebUIBridge


def test_validation_helpers_normalize_and_reject_invalid_values(tmp_path: Path) -> None:
    assert coerce_bool("true", False) is True
    assert coerce_bool("false", True) is False
    assert coerce_bool("unknown", True) is True

    assert proxy_has_credentials("http://user:pass@proxy.example.com:8080") is True
    assert proxy_has_credentials("http://127.0.0.1:8080") is False
    assert validate_proxy_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080"
    assert validate_proxy_url("") is None
    with pytest.raises(ValueError, match="credentials"):
        validate_proxy_url("http://alice:secret@proxy.example.com:8080")
    with pytest.raises(ValueError, match="must start with"):
        validate_proxy_url("ftp://proxy.example.com:21")

    assert validate_browser_cookies("Firefox:Work Profile") == "firefox:Work Profile"
    assert validate_browser_cookies("none") is None
    with pytest.raises(ValueError, match="Unsupported browser"):
        validate_browser_cookies("netscape")

    assert validate_audio_bitrate("vbr") == "0"
    assert validate_audio_bitrate("320k") == "320"
    with pytest.raises(ValueError, match="Invalid audio bitrate"):
        validate_audio_bitrate("999")
    with pytest.raises(ValueError, match="Invalid audio bitrate"):
        validate_audio_bitrate("²")

    assert validate_sponsorblock("off") is None
    assert validate_sponsorblock("mark") == "mark"
    with pytest.raises(ValueError, match="SponsorBlock"):
        validate_sponsorblock("skip")

    assert validate_concurrent_fragments("8") == 8
    with pytest.raises(ValueError, match="between 1 and 16"):
        validate_concurrent_fragments(99)

    assert validate_output_dir(str(tmp_path / "downloads"), block_system_roots=True)


def test_http_client_blocks_multicast_and_bridge_blocks_system_root_output_dir(
    tmp_path: Path,
) -> None:
    # Multicast IPv4/IPv6 must be rejected by SSRF validation
    with pytest.raises(ValueError, match="SSRF"):
        validate_http_url("http://224.0.0.1/stream", resolve_dns=False)
    with pytest.raises(ValueError, match="SSRF"):
        validate_http_url("http://[ff02::1]/stream", resolve_dns=False)

    # Drive root / OS system directory must be blocked from WebUI update_settings
    root_dir = "C:\\" if os.name == "nt" else "/"
    assert is_dangerous_system_dir(root_dir) is True
    svc = OmniDLService(
        config_path=tmp_path / "cfg.json",
        history_store=HistoryStore(tmp_path / "h.db"),
        queue_store=QueueStore(tmp_path / "q.db"),
    )
    bridge = WebUIBridge(service=svc)
    res = bridge.update_settings({"output_dir": root_dir})
    assert res["ok"] is False
    assert "security" in res["error"].lower()

    # Bridge start_download / queue_add / queue_add_bulk must also reject system root output_dir
    res_dl = bridge.start_download({"url": "https://example.com/v", "output_dir": root_dir})
    assert res_dl["ok"] is False
    assert "security" in res_dl["error"].lower()

    res_qa = bridge.queue_add({"url": "https://example.com/v", "output_dir": root_dir})
    assert res_qa["ok"] is False
    assert "security" in res_qa["error"].lower()

    res_qb = bridge.queue_add_bulk(
        "https://example.com/v1\nhttps://example.com/v2",
        {"output_dir": root_dir},
    )
    assert res_qb["ok"] is False
    assert "security" in res_qb["error"].lower()

    # High-res WhatsApp MP4 notice banner exists in WebUI HTML
    index_html = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "omnidl"
        / "webui"
        / "static"
        / "index.html"
    ).read_text(encoding="utf-8")
    assert 'id="compatHighResNotice"' in index_html
    assert 'id="disableCompatFor4kBtn"' in index_html

