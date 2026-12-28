"""Unit tests for omnidl.js_runtime (Deno/Node/Bun/QuickJS discovery & Windows downloader)."""

from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path
from typing import Any

import pytest

from omnidl import js_runtime


def test_resolve_js_runtime_bundled_system_and_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exe_suffix = ".exe" if os.name == "nt" else ""

    # 1. Bundled deno wins over system PATH
    bin_dir = tmp_path / "bundled_bin"
    bin_dir.mkdir()
    bundled_deno = bin_dir / f"deno{exe_suffix}"
    bundled_deno.write_bytes(b"fake-deno")
    monkeypatch.setattr(js_runtime, "_candidate_bundled_bin_dirs", lambda: [bin_dir])
    info = js_runtime.resolve_js_runtime()
    assert info.available is True
    assert info.name == "deno"
    assert info.source == "bundled"
    assert info.path == bundled_deno.resolve()

    # 2. Frozen executable path inspection includes exe_dir/bin and _MEIPASS/bin
    fake_exe = tmp_path / "dist" / "OmniDL.exe"
    fake_meipass = tmp_path / "meipass"
    monkeypatch.setattr(js_runtime.sys, "frozen", True, raising=False)
    monkeypatch.setattr(js_runtime.sys, "executable", str(fake_exe))
    monkeypatch.setattr(js_runtime.sys, "_MEIPASS", str(fake_meipass), raising=False)
    # Restore real helper temporarily
    orig_dirs = js_runtime._candidate_bundled_bin_dirs
    assert callable(orig_dirs)
    monkeypatch.undo()
    monkeypatch.setattr(js_runtime.sys, "frozen", True, raising=False)
    monkeypatch.setattr(js_runtime.sys, "executable", str(fake_exe))
    monkeypatch.setattr(js_runtime.sys, "_MEIPASS", str(fake_meipass), raising=False)
    frozen_dirs = js_runtime._candidate_bundled_bin_dirs()
    assert (fake_exe.resolve().parent / "bin") in frozen_dirs
    assert (fake_meipass / "bin") in frozen_dirs

    # 3. System PATH fallback & missing runtime
    monkeypatch.setattr(js_runtime, "_candidate_bundled_bin_dirs", lambda: [tmp_path / "empty"])
    fake_node = tmp_path / f"node{exe_suffix}"
    fake_node.write_bytes(b"node")
    monkeypatch.setattr(
        js_runtime.shutil, "which", lambda name: str(fake_node) if name == "node" else None
    )
    sys_info = js_runtime.resolve_js_runtime()
    assert sys_info.available is True
    assert sys_info.name == "node"
    assert sys_info.source == "system PATH"

    monkeypatch.setattr(js_runtime.shutil, "which", lambda _name: None)
    miss_info = js_runtime.resolve_js_runtime()
    assert miss_info.available is False
    assert miss_info.source == "missing"


def test_ensure_js_runtime_on_path_prepends_and_deduplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt_dir = tmp_path / "rt_bin"
    rt_dir.mkdir()
    rt_exe = rt_dir / "deno.exe"
    rt_exe.write_bytes(b"deno")

    other_dir = tmp_path / "other"
    monkeypatch.setenv("PATH", os.pathsep.join([str(other_dir), str(rt_dir)]))
    info = js_runtime.JSRuntimeInfo(name="deno", path=rt_exe, source="bundled")
    js_runtime.ensure_js_runtime_on_path(info)

    parts = os.environ["PATH"].split(os.pathsep)
    assert os.path.normcase(parts[0]) == os.path.normcase(str(rt_dir))
    assert sum(1 for p in parts if os.path.normcase(p) == os.path.normcase(str(rt_dir))) == 1

    # Missing info is a safe no-op
    before = os.environ["PATH"]
    js_runtime.ensure_js_runtime_on_path(js_runtime.JSRuntimeInfo(None, None, "missing"))
    assert os.environ["PATH"] == before

    # resolve_and_expose_js_runtime combines both
    monkeypatch.setattr(js_runtime, "resolve_js_runtime", lambda: info)
    assert js_runtime.resolve_and_expose_js_runtime() == info


def test_download_windows_deno_binary_extract_cache_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _make_zip_bytes(member_name: str, payload: bytes) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(member_name, payload)
        return buf.getvalue()

    class _FakeResp:
        def __init__(self, data: bytes) -> None:
            self._buf = io.BytesIO(data)

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *a: object) -> None:
            pass

    import hashlib

    raw_good = b"MZ" + b"0" * 128
    good_sha = hashlib.sha256(raw_good).hexdigest()
    zip_good = _make_zip_bytes("deno.exe", raw_good)
    zip_bad = _make_zip_bytes("readme.txt", b"no binary here")

    class _FakeOpener:
        payload = zip_good

        def open(self, req: Any, timeout: float = 90.0) -> _FakeResp:
            return _FakeResp(self.payload)

    monkeypatch.setattr(js_runtime, "build_ssl_opener", lambda *a, **kw: _FakeOpener())

    # 1. Valid archive extracts deno.exe and cleans up .zip and .part
    cache_dir = tmp_path / "deno_cache"
    out_exe = js_runtime.download_windows_deno_binary(cache_dir, expected_sha256=good_sha)
    assert out_exe == cache_dir / "deno.exe"
    assert out_exe.read_bytes().startswith(b"MZ")
    assert not (cache_dir / "deno-win64.zip").exists()
    assert not (cache_dir / "deno.exe.part").exists()

    # 2. Cached >1MB deno.exe returns immediately without HTTP when hash matches
    cached_payload = b"X" * 1_000_050
    cached_sha = hashlib.sha256(cached_payload).hexdigest()
    out_exe.write_bytes(cached_payload)
    monkeypatch.setattr(
        js_runtime,
        "build_ssl_opener",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should use cache")),
    )
    assert js_runtime.download_windows_deno_binary(cache_dir, expected_sha256=cached_sha) == out_exe

    # 3. Missing deno.exe in archive raises RuntimeError and cleans up temp files
    bad_dir = tmp_path / "deno_bad"
    _FakeOpener.payload = zip_bad
    monkeypatch.setattr(js_runtime, "build_ssl_opener", lambda *a, **kw: _FakeOpener())
    with pytest.raises(RuntimeError, match="did not contain deno.exe"):
        js_runtime.download_windows_deno_binary(bad_dir, expected_sha256=None)
    assert not (bad_dir / "deno-win64.zip").exists()
    assert not (bad_dir / "deno.exe.part").exists()
