"""Frontend JS (Node-backed), Auto-Best persistence, and Windows packaging unit tests.

All URLs, paths, and handles in this file are 100% synthetic placeholders.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from omnidl.history import HistoryStore
from omnidl.models import DownloadRequest, DownloadResult
from omnidl.queue_store import QueueStore
from omnidl.service import OmniDLService
from omnidl.webui import app as webui_app
from omnidl.webui.bridge import WebUIBridge
from omnidl.windows_installer import (
    _assert_not_locked,
    _dir_size_kb,
    _ps_quote,
    _write_uninstaller_script,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "src" / "omnidl" / "webui" / "static"


def _find_js_runtime() -> tuple[str, str] | None:
    node = shutil.which("node")
    if node:
        return ("node", node)
    deno = shutil.which("deno")
    if deno:
        return ("deno", deno)
    for cand in (
        REPO_ROOT / "dist" / "OmniDL" / "bin" / "deno.exe",
        REPO_ROOT / "build" / "deno_cache" / "deno.exe",
    ):
        if cand.is_file():
            return ("deno", str(cand))
    return None


def test_frontend_js_syntax_and_omni_utils_behavior() -> None:
    rt = _find_js_runtime()
    if rt is None:
        pytest.skip("Neither Node.js nor Deno is available to run JS tests")
    rt_kind, rt_bin = rt

    js_files = sorted(STATIC_DIR.glob("*.js"))
    assert len(js_files) == 5
    for jf in js_files:
        cmd = [rt_bin, "--check", str(jf)] if rt_kind == "node" else [rt_bin, "check", "--no-config", str(jf)]
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, f"Syntax error in {jf.name}: {proc.stderr}"

    utils_src = (STATIC_DIR / "utils.js").read_text(encoding="utf-8")
    harness = f"""
const window = {{}};
{utils_src}
const U = window.OmniUtils;
function eq(a, b, msg) {{
  if (a !== b) throw new Error((msg || 'Assertion failed') + ': expected ' + JSON.stringify(b) + ', got ' + JSON.stringify(a));
}}

eq(U.escapeHtml('<script>"x"</script>'), '&lt;script&gt;&quot;x&quot;&lt;/script&gt;');
eq(U.formatLangLabel('ar'), 'Arabic (ar)');
eq(U.formatLangLabel('zz'), 'ZZ');

// Strict domain matching blocks lookalike domains
eq(U.hostMatches('www.youtube.com', 'youtube.com'), true);
eq(U.hostMatches('notyoutube.com', 'youtube.com'), false);
eq(U.isPurePlaylistUrl('https://www.youtube.com/playlist?list=PLSample123'), true);
eq(U.isPurePlaylistUrl('https://notyoutube.com/playlist?list=PLSample123'), false);
eq(U.isPurePlaylistUrl('@sample_creator'), true);
eq(U.isPurePlaylistUrl('https://open.spotify.com/playlist/PLSample123'), true);

// parentDir handles normal Windows/POSIX paths AND drive root
eq(U.parentDir('C:\\\\Users\\\\sample\\\\video.mp4'), 'C:\\\\Users\\\\sample');
eq(U.parentDir('D:\\\\video.mp4'), 'D:\\\\');
eq(U.parentDir('/tmp/sample/video.mp4'), '/tmp/sample');
eq(U.parentDir('/video.mp4'), '/');
eq(U.parentDir('plain.mp4'), '');

// URL mode classifiers
eq(U.isValidLinkOrShorthand('@sample_creator'), true);
eq(U.isValidLinkOrShorthand('https://example.com/v'), true);
eq(U.isValidLinkOrShorthand('not a link'), false);
eq(U.isImageFirstUrl('https://imgur.com/gallery/SampleAlbum99'), true);
eq(U.isImageFirstUrl('https://example.com/photo.webp'), true);
eq(U.isAudioFirstUrl('https://open.spotify.com/track/SampleTrack01'), true);
eq(U.isVideoOnlyUrl('https://www.instagram.com/reel/SampleReel01/'), true);
eq(U.isVideoOnlyUrl('https://notfacebook.com/reel/SampleReel01/'), false);

// Formatting & range compression
eq(U.fmtDuration(3661), '1:01:01');
eq(U.fmtDuration(75), '01:15');
eq(U.parseTimestamp('01:30'), 90);
eq(U.parseTimestamp('1:00:05'), 3605);
eq(U.parseTimestamp('bad'), null);
eq(U.parseTimestamp('-1:30'), null);
eq(U.parseTimestamp('01:-30'), null);
eq(U.parseTimestamp('01:75'), null);
eq(U.parseTimestamp('1:60:00'), null);
eq(U.parseTimestamp('01:Infinity'), null);
eq(U.fmtSpeed(2048), '2.0 KB/s');
eq(U.fmtBytes(1048576), '1.0 MB');
eq(U.indicesToRangeSpec([5, 1, 2, 3, 7, 8, 2]), '1-3,5,7-8');
console.log('OK');
"""
    eval_cmd = [rt_bin, "-e", harness] if rt_kind == "node" else [rt_bin, "eval", "--no-config", harness]
    res = subprocess.run(
        eval_cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res.returncode == 0, f"JS harness failed ({rt_kind}):\n{res.stderr}\n{res.stdout}"
    assert "OK" in res.stdout


def test_bridge_preserves_default_quality_on_auto_short_best(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIDL_DATA_DIR", str(tmp_path / "data"))
    history_store = HistoryStore(db_path=tmp_path / "data" / "history.db")
    queue_store = QueueStore(db_path=tmp_path / "data" / "queue.db")

    class _MiniEngine:
        def download(self, request: DownloadRequest, **kw: Any) -> DownloadResult:
            return DownloadResult(success=True, url=request.url, mode=request.mode, title="Reel")

    service = OmniDLService(
        app_version="3.6.3",
        config_path=tmp_path / "config.json",
        history_store=history_store,
        queue_store=queue_store,
        engine=_MiniEngine(),  # type: ignore[arg-type]
    )
    default_out = str(tmp_path / "default_out")
    service.update_settings(
        {
            "default_quality": "720p",
            "compat_mp4": True,
            "default_mode": "video",
            "organize_by_platform": False,
            "output_dir": default_out,
        }
    )
    bridge = WebUIBridge(service, window_title="OmniDL Test")
    monkeypatch.setattr(bridge, "_emit", lambda _n, _d: None)

    # 1. One-off 4K download with WhatsApp MP4 turned off & custom folder must NEVER mutate saved Settings
    res = bridge.start_download(
        {
            "url": "https://example.com/watch?v=Sample4KVid01",
            "mode": "video",
            "quality": "2160p",
            "compat_mp4": False,
            "organize_by_platform": True,
            "output_dir": str(tmp_path / "one_off_4k"),
        }
    )
    assert res["ok"] is True
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and bridge.has_active_work():
        time.sleep(0.02)
    saved = bridge.get_settings()["settings"]
    assert saved["default_quality"] == "720p"
    assert saved["compat_mp4"] is True
    assert saved["organize_by_platform"] is False
    assert saved["output_dir"] == default_out

    # 2. Settings tab auto-save (update_settings) DOES persist changes immediately
    upd = bridge.update_settings({"default_quality": "1080p", "compat_mp4": False})
    assert upd["ok"] is True
    assert bridge.get_settings()["settings"]["default_quality"] == "1080p"
    assert bridge.get_settings()["settings"]["compat_mp4"] is False

    # 3. Settings HTML uses Auto-Saved status pill + Default Browser Cookies (no manual Save button)
    html = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "omnidl"
        / "webui"
        / "static"
        / "index.html"
    ).read_text(encoding="utf-8")
    assert 'id="settingsAutoSaveStatus"' in html
    assert 'id="setCookiesBrowser"' in html
    assert 'id="saveSettingsBtn"' not in html


def test_windows_installer_and_webui_app_path_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. PowerShell single-quote escaping
    assert _ps_quote("C:\\Users\\O'Brien\\OmniDL") == "C:\\Users\\O''Brien\\OmniDL"

    # 2. Directory size helper & uninstaller script UTF-8 codepage
    app_dir = tmp_path / "OmniDL"
    app_dir.mkdir()
    (app_dir / "OmniDL.exe").write_bytes(b"X" * 4096)
    assert _dir_size_kb(app_dir) >= 4
    _assert_not_locked(app_dir / "OmniDL.exe")

    cmd_path = _write_uninstaller_script(
        app_dir,
        tmp_path / "Start Menu" / "OmniDL.lnk",
        tmp_path / "Desktop" / "OmniDL.lnk",
    )
    cmd_text = cmd_path.read_text(encoding="utf-8")
    assert "chcp 65001 >nul" in cmd_text
    assert "App Paths\\OmniDL.exe" in cmd_text

    # 3. webui/app.py static dir & icon path resolvers (dev & frozen modes)
    assert webui_app._resolve_webui_static_dir().is_dir()
    assert webui_app._resolve_icon_path().name == "omnidl.ico"

    fake_meipass = tmp_path / "meipass"
    (fake_meipass / "omnidl" / "webui" / "static").mkdir(parents=True)
    (fake_meipass / "assets").mkdir(parents=True)
    (fake_meipass / "assets" / "omnidl.ico").write_bytes(b"ico")
    monkeypatch.setattr(webui_app.sys, "frozen", True, raising=False)
    monkeypatch.setattr(webui_app.sys, "_MEIPASS", str(fake_meipass), raising=False)
    assert webui_app._resolve_webui_static_dir() == fake_meipass / "omnidl" / "webui" / "static"
    assert webui_app._resolve_icon_path() == fake_meipass / "assets" / "omnidl.ico"


def test_css_and_html_integrity_and_single_graphite_indigo_theme(tmp_path: Path) -> None:
    import json
    import re

    from omnidl.config import load_config

    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = "\n".join(p.read_text(encoding="utf-8") for p in STATIC_DIR.glob("*.js"))
    corpus = html + "\n" + js

    # 1. Zero unused CSS custom properties and zero dead CSS classes
    defined_vars = set(re.findall(r"(--[a-z0-9-]+)\s*:", css))
    used_vars = set(re.findall(r"var\((--[a-z0-9-]+)", css))
    assert defined_vars - used_vars == set()

    css_no_colors = re.sub(r"rgba?\([^)]*\)", "", css)
    classes = set(re.findall(r"\.([a-zA-Z_][a-zA-Z0-9_-]*)", css_no_colors))
    unused_classes = [c for c in sorted(classes) if not re.search(rf"\b{re.escape(c)}\b", corpus)]
    assert unused_classes == []

    # 2. Zero duplicate HTML IDs and every <button> in HTML & dynamic tabs_ui.js sets type=
    ids = re.findall(r'id="([^"]+)"', html)
    assert len(ids) == len(set(ids))
    assert re.findall(r"<button(?![^>]*\btype=)", html) == []
    tabs_js = (STATIC_DIR / "tabs_ui.js").read_text(encoding="utf-8")
    assert re.findall(r"<button(?![^>]*\btype=)", tabs_js) == []

    # 3. Single Graphite Indigo theme only (no removed nordic/sage/onyx selectors or picker)
    for removed in ("nordic", "sage", "onyx", "data-palette", "paletteGrid"):
        assert removed not in css
        assert removed not in html

    # 4. Legacy config.json with removed palette migrates cleanly to "indigo"
    legacy_cfg = tmp_path / "config.json"
    legacy_cfg.write_text(json.dumps({"theme": "dark", "palette": "onyx"}), encoding="utf-8")
    loaded = load_config(legacy_cfg)
    assert loaded.palette == "indigo"

