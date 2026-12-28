"""Phase 3 (P2) tests: real yt-dlp integration, packaging shim guard, CI/Release & GPL-2.0-only."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import yt_dlp

from omnidl.ffmpeg_resolver import FFmpegInfo
from omnidl.format_selector import build_ytdlp_options
from omnidl.models import AudioFormat, ClipRange, DownloadMode, DownloadRequest, VideoQuality

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_build_desktop_module():
    spec = importlib.util.spec_from_file_location("build_desktop", REPO_ROOT / "build_desktop.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_real_ytdlp_accepts_built_options_across_all_modes(tmp_path: Path) -> None:
    """Real yt_dlp.YoutubeDL(opts) integration test — zero network, verifies real option schema."""
    fake_ff = tmp_path / "ffmpeg.exe"
    fake_fp = tmp_path / "ffprobe.exe"
    fake_ff.write_bytes(b"MZ")
    fake_fp.write_bytes(b"MZ")
    ff_info = FFmpegInfo(ffmpeg_path=fake_ff, ffprobe_path=fake_fp, source="test")

    # 1. Video + compat MP4 + Subtitles + SponsorBlock Mark
    req_vid = DownloadRequest(
        url="https://example.com/watch?v=SampleVid01",
        mode=DownloadMode.VIDEO,
        quality=VideoQuality.FHD_1080,
        compat_mp4=True,
        subtitles=True,
        subtitle_langs=["en", "ar"],
        sponsorblock="mark",
        embed_metadata=True,
        output_dir=tmp_path,
    )
    opts_vid = build_ytdlp_options(req_vid, ff_info, staging_dir=tmp_path / "stage1")
    with yt_dlp.YoutubeDL(opts_vid) as ydl:
        pp_names = [type(pp).__name__ for pp in ydl._pps["post_process"]]
        assert "SponsorBlockPP" in pp_names
        assert "ModifyChaptersPP" in pp_names
        assert "FFmpegEmbedSubtitlePP" in pp_names
        assert "FFmpegMetadataPP" in pp_names
        assert pp_names.index("ModifyChaptersPP") < pp_names.index("FFmpegMetadataPP")

    # 2. Video + Clip + SponsorBlock Remove
    req_clip = DownloadRequest(
        url="https://example.com/watch?v=SampleVid02",
        mode=DownloadMode.VIDEO,
        quality=VideoQuality.BEST,
        clip=ClipRange(start=5.0, end=25.0),
        sponsorblock="remove",
        output_dir=tmp_path,
    )
    opts_clip = build_ytdlp_options(req_clip, ff_info, staging_dir=tmp_path / "stage2")
    with yt_dlp.YoutubeDL(opts_clip) as ydl:
        assert callable(ydl.params.get("download_ranges"))

    # 3. Audio MP3 + Cover Art + Browser:Profile Cookies
    req_aud = DownloadRequest(
        url="https://example.com/watch?v=SampleAudio01",
        mode=DownloadMode.AUDIO,
        audio_format=AudioFormat.MP3,
        audio_bitrate="320",
        embed_metadata=True,
        embed_thumbnail=True,
        cookies_from_browser="chrome:Profile 1",
        output_dir=tmp_path,
    )
    opts_aud = build_ytdlp_options(req_aud, ff_info, staging_dir=tmp_path / "stage3")
    with yt_dlp.YoutubeDL(opts_aud) as ydl:
        assert ydl.params["cookiesfrombrowser"] == ("chrome", "Profile 1")
        pp_names = [type(pp).__name__ for pp in ydl._pps["post_process"]]
        assert "FFmpegExtractAudioPP" in pp_names
        assert "EmbedThumbnailPP" in pp_names


def test_build_desktop_shim_detection(tmp_path: Path) -> None:
    bd = _load_build_desktop_module()
    # Missing or tiny shim -> rejected
    tiny = tmp_path / "ffmpeg.exe"
    tiny.write_bytes(b"shim" * 100)
    assert bd._is_shim_binary(tiny) is True
    assert bd._is_shim_binary(None) is True

    # Chocolatey/Scoop path even if large -> rejected
    choco = tmp_path / "chocolatey" / "bin" / "ffmpeg.exe"
    choco.parent.mkdir(parents=True)
    choco.write_bytes(b"\x00" * (1_100_000))
    assert bd._is_shim_binary(choco) is True

    # Normal path >= 1 MB -> accepted
    real_ff = tmp_path / "static" / "ffmpeg.exe"
    real_ff.parent.mkdir(parents=True)
    real_ff.write_bytes(b"\x00" * (1_100_000))
    assert bd._is_shim_binary(real_ff) is False


def test_workflows_hardening_and_gpl2_license_parity() -> None:
    release_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "build-windows:" in release_yml
    assert "publish-release:" in release_yml
    assert "contents: read" in release_yml
    assert "contents: write" in release_yml
    assert "RELEASE_REF_NAME: ${{ github.ref_name }}" in release_yml
    assert "Inno Setup compiler (ISCC.exe) not found" in release_yml
    assert 'dist\\OmniDL\\bin\\ffmpeg.exe" -version' in release_yml
    assert 'dist\\OmniDL\\bin\\deno.exe" --version' in release_yml
    assert "dist\\OmniDL\\licenses\\GPL-2.0.txt" in release_yml
    assert "dist\\OmniDL\\licenses\\GPL-3.0.txt" in release_yml

    ci_yml = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert '"3.11"' in ci_yml
    assert "python -m build --wheel" in ci_yml

    lic = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "GNU GENERAL PUBLIC LICENSE" in lic
    assert "Version 2, June 1991" in lic

    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "GNU General Public License v2 (GPLv2)" in pyproject
    assert (REPO_ROOT / "src" / "omnidl" / "webui" / "static" / "omnidl.ico").is_file()


def test_spotify_missing_total_count_still_warns_at_100_tracks(monkeypatch) -> None:
    import json

    from omnidl.spotify_resolver import _paginate_spotify_playlist, parse_spotify_embed_html

    # Embed HTML with 100 tracks and NO trackCount/totalTracks field must preserve total_track_count=None
    payload = {
        "props": {
            "pageProps": {
                "state": {
                    "data": {
                        "entity": {
                            "name": "Big Sample Playlist",
                            "trackList": [
                                {"title": f"Song {i}", "subtitle": "Example Artist", "duration": 180000}
                                for i in range(1, 101)
                            ],
                        }
                    }
                }
            }
        }
    }
    html = f'<html><script id="__NEXT_DATA__">{json.dumps(payload)}</script></html>'
    col = parse_spotify_embed_html(html, "playlist", "PLSampleUnknownTotal")
    assert col is not None
    assert col.total_track_count is None

    monkeypatch.setattr(
        "omnidl.spotify_resolver._http_get_text",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("offline")),
    )
    _paginate_spotify_playlist(col, access_token=None)
    assert col.truncated_limit_note is not None
    assert "first 100 tracks" in col.truncated_limit_note
