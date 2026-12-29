"""FFmpeg media post-processing: audio conversion, clip normalization, and WhatsApp-safe MP4."""

from __future__ import annotations

import contextlib
import json
import logging
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .errors import DownloadCancelledError
from .models import AudioFormat

_LOGGER = logging.getLogger("omnidl.media_processor")
_BITMAP_SUB_CODECS = frozenset({"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub", "dvb_teletext"})
_NATIVE_AUDIO_EXTS = frozenset({".mp3", ".m4a", ".opus", ".flac", ".wav", ".ogg", ".aac"})


def _parse_fps(stream: dict[str, object]) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = str(stream.get(key) or "").strip()
        if not raw or raw in ("0/0", "N/A"):
            continue
        if "/" in raw:
            num_s, den_s = raw.split("/", 1)
            try:
                num, den = float(num_s), float(den_s)
                if den > 0 and num > 0:
                    return num / den
            except ValueError:
                continue
        else:
            try:
                val = float(raw)
                if val > 0:
                    return val
            except ValueError:
                continue
    return 0.0


def run_cancellable_ffmpeg(
    cmd: list[str],
    cancel_event: threading.Event | None = None,
) -> int:
    """Execute FFmpeg silently (no Windows console window) with responsive cancellation."""
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
            raise DownloadCancelledError("Download cancelled by user.")
        time.sleep(0.12)
    return int(proc.returncode or 0)


def convert_to_audio(
    source: Path,
    ffmpeg_path: Path,
    audio_format: AudioFormat,
    bitrate: str,
    *,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Convert a downloaded direct media file to the requested audio format."""
    if audio_format == AudioFormat.BEST and source.suffix.lower() in _NATIVE_AUDIO_EXTS:
        return source
    target_ext = "m4a" if audio_format == AudioFormat.BEST else audio_format.value
    dest = source.with_suffix(f".{target_ext}")
    if dest == source:
        return source

    src_resolved = str(source.resolve())
    tmp_dest = dest.with_name(f"{dest.stem}.omnidl_audio.{target_ext}")
    cmd = [str(ffmpeg_path), "-y", "-i", src_resolved, "-vn"]
    if target_ext == "mp3" and bitrate == "0":
        cmd.extend(["-q:a", "0"])
    elif target_ext in ("mp3", "m4a", "opus"):
        cmd.extend(["-b:a", f"{bitrate}k" if bitrate.isdigit() and bitrate != "0" else "192k"])
    cmd.append(str(tmp_dest.resolve()))

    try:
        rc = run_cancellable_ffmpeg(cmd, cancel_event=cancel_event)
        if rc == 0 and tmp_dest.is_file() and tmp_dest.stat().st_size > 0:
            _atomic_replace(tmp_dest, dest)
            with contextlib.suppress(OSError):
                source.unlink(missing_ok=True)
            return dest
    except DownloadCancelledError:
        raise
    except Exception:
        pass
    finally:
        with contextlib.suppress(OSError):
            tmp_dest.unlink(missing_ok=True)
    return source


def _atomic_replace(src: Path, dst: Path) -> None:
    """Replace dst with src, retrying briefly on transient Windows antivirus file locks."""
    for attempt in range(4):
        try:
            src.replace(dst)
            return
        except PermissionError:
            if attempt == 3:
                raise
            time.sleep(0.03 * (attempt + 1))


def normalize_clipped_container(
    file_path: Path,
    ffmpeg_path: Path,
    *,
    cancel_event: threading.Event | None = None,
) -> bool:
    """Fast stream-copy remux to strip stale full-video chapters and reset MP4/MKV/M4A start PTS to 0."""
    ext = file_path.suffix.lower()
    if not file_path.is_file() or ext not in (".mp4", ".m4a", ".mov", ".mkv", ".webm"):
        return False

    tmp_out = file_path.with_name(f"{file_path.stem}.omnidl_fix{ext}")
    cmd = [
        str(ffmpeg_path),
        "-y",
        "-i",
        str(file_path.resolve()),
        "-map",
        "0:v?",
        "-map",
        "0:a?",
        "-map",
        "0:s?",
        "-dn",
        "-map_chapters",
        "-1",
        "-c",
        "copy",
        "-avoid_negative_ts",
        "make_zero",
    ]
    if ext in (".mp4", ".m4a", ".mov"):
        cmd.extend(["-movflags", "+faststart"])
    cmd.append(str(tmp_out.resolve()))

    try:
        rc = run_cancellable_ffmpeg(cmd, cancel_event=cancel_event)
        if rc == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0:
            _atomic_replace(tmp_out, file_path)
            return True
    except DownloadCancelledError:
        raise
    except Exception:
        pass
    finally:
        with contextlib.suppress(OSError):
            tmp_out.unlink(missing_ok=True)
    return False


def merge_video_and_audio(
    video_path: Path,
    audio_path: Path,
    ffmpeg_path: Path,
    *,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Merge a separate DASH video file and audio file into a single MP4 cleanly."""
    if not (video_path.is_file() and audio_path.is_file() and ffmpeg_path.is_file()):
        return video_path
    dest = video_path.with_suffix(".mp4")
    tmp_out = dest.with_name(f"{dest.stem}.omnidl_merged.mp4")
    cmd = [
        str(ffmpeg_path),
        "-y",
        "-i",
        str(video_path.resolve()),
        "-i",
        str(audio_path.resolve()),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ac",
        "2",
        "-movflags",
        "+faststart",
        "-brand",
        "mp42",
        str(tmp_out.resolve()),
    ]
    try:
        rc = run_cancellable_ffmpeg(cmd, cancel_event=cancel_event)
        if rc == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0:
            _atomic_replace(tmp_out, dest)
            if dest != video_path and video_path.exists():
                with contextlib.suppress(OSError):
                    video_path.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                audio_path.unlink(missing_ok=True)
            return dest
    except DownloadCancelledError:
        raise
    except Exception:
        pass
    finally:
        with contextlib.suppress(OSError):
            tmp_out.unlink(missing_ok=True)
    return video_path


def ensure_whatsapp_compatible_mp4(
    file_path: Path,
    ffmpeg_path: Path,
    ffprobe_path: Path | None,
    *,
    cancel_event: threading.Event | None = None,
    on_status: Callable[[str], None] | None = None,
) -> Path:
    """Guarantee MP4 compatibility (H.264 yuv420p + AAC + faststart, no attached_pic/broken SAR/fMP4).

    Fast-paths in ~30ms with zero re-encoding when the video is already standard H.264 yuv420p + AAC.
    Remuxes fragmented DASH MP4s (~50ms stream copy) and transcodes VP9/AV1/HEVC/10-bit/Opus Reels
    & Stories so they play with exact original aspect ratio and send cleanly on WhatsApp, iOS, and Windows.
    """
    if not file_path.is_file() or ffprobe_path is None or not ffprobe_path.is_file():
        return file_path
    ext = file_path.suffix.lower()
    if ext not in (".mp4", ".webm", ".mkv", ".mov", ".m4v"):
        return file_path

    resolved_input = str(file_path.resolve())
    try:
        probe = subprocess.run(
            [
                str(ffprobe_path),
                "-v",
                "error",
                "-show_streams",
                "-show_format",
                "-of",
                "json",
                resolved_input,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        parsed = json.loads(probe.stdout)
        streams = parsed.get("streams") or []
        fmt_info = parsed.get("format") or {}
    except Exception as exc:
        _LOGGER.warning("ffprobe failed on %s: %s", file_path.name, exc)
        return file_path

    video_streams = [
        s
        for s in streams
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
    ]
    attached_pics = [
        s
        for s in streams
        if s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic")
    ]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    if not video_streams:
        return file_path

    v0 = video_streams[0]
    v_codec = str(v0.get("codec_name") or "").lower()
    pix_fmt = str(v0.get("pix_fmt") or "").lower()
    v_tag = str(v0.get("codec_tag_string") or "").lower()
    v_profile = str(v0.get("profile") or "").lower()
    v_level = int(v0.get("level") or 0) if str(v0.get("level") or "").isdigit() else 0
    v_w = int(v0.get("width") or 0)
    v_h = int(v0.get("height") or 0)
    is_hd_or_less = max(v_w, v_h) <= 1920
    sar = str(v0.get("sample_aspect_ratio") or "1:1")
    has_weird_sar = sar not in ("", "0:1", "1:1", "N/A")
    has_odd_dims = (v_w > 0 and v_w % 2 != 0) or (v_h > 0 and v_h % 2 != 0)

    fmt_tags = fmt_info.get("tags") or {}
    major_brand = str(fmt_tags.get("major_brand") or "").strip().lower()
    is_fragmented_dash = major_brand in ("dash", "iso5", "iso6", "msdh", "msix")

    color_transfer = str(v0.get("color_transfer") or "").lower()
    is_hdr = color_transfer in ("arib-std-b67", "smpte2084")

    a_codec = str(audio_streams[0].get("codec_name") or "").lower() if audio_streams else "aac"
    a_profile = str(audio_streams[0].get("profile") or "").lower() if audio_streams else ""
    a_channels = int(audio_streams[0].get("channels") or 2) if audio_streams else 2
    standard_h264_profile = not v_profile or v_profile in (
        "baseline",
        "constrained baseline",
        "main",
        "high",
    )
    level_ok = (not is_hd_or_less) or v_level <= 42

    video_ok = (
        v_codec == "h264"
        and pix_fmt == "yuv420p"
        and standard_h264_profile
        and level_ok
        and not has_weird_sar
        and not has_odd_dims
        and not is_hdr
    )
    audio_ok = (not audio_streams) or (
        a_codec == "aac" and a_channels <= 2 and (not a_profile or a_profile == "lc")
    )
    container_ok = (
        ext == ".mp4"
        and not attached_pics
        and not is_fragmented_dash
        and (not v_tag or v_tag in ("avc1", "[0][0][0][0]"))
    )

    if video_ok and audio_ok and container_ok:
        return file_path

    if on_status is not None:
        on_status("Optimizing MP4 for universal / WhatsApp playback (H.264 + AAC)...")

    dest_mp4 = file_path.with_suffix(".mp4")
    tmp_out = dest_mp4.with_name(f"{dest_mp4.stem}.omnidl_compat.mp4")

    # Map exact stream indices from ffprobe so an attached_pic at index 0 can NEVER replace the video
    v_map = f"0:{v0['index']}" if isinstance(v0.get("index"), int) else "0:v:0"
    cmd = [
        str(ffmpeg_path),
        "-y",
        "-i",
        resolved_input,
        "-map",
        v_map,
    ]
    if audio_streams:
        a0 = audio_streams[0]
        a_map = f"0:{a0['index']}" if isinstance(a0.get("index"), int) else "0:a:0?"
        cmd.extend(["-map", a_map])

    text_sub_streams = [
        s
        for s in streams
        if s.get("codec_type") == "subtitle"
        and str(s.get("codec_name") or "").lower() not in _BITMAP_SUB_CODECS
    ]
    for s in text_sub_streams:
        if isinstance(s.get("index"), int):
            cmd.extend(["-map", f"0:{s['index']}"])
    cmd.append("-dn")

    v_fps = _parse_fps(v0)
    if video_ok:
        cmd.extend(["-c:v", "copy", "-tag:v", "avc1"])
    else:
        vf = (
            "scale=trunc(iw*sar/2)*2:trunc(ih/2)*2,setsar=1"
            if has_weird_sar
            else "scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
        )
        cmd.extend(
            [
                "-vf",
                vf,
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-profile:v",
                "high",
            ]
        )
        if is_hd_or_less:
            cmd.extend(["-level:v", "4.2" if v_fps > 31.0 else "4.1"])
        if is_hdr:
            cmd.extend(
                [
                    "-color_primaries",
                    "bt709",
                    "-color_trc",
                    "bt709",
                    "-colorspace",
                    "bt709",
                ]
            )
        cmd.extend(
            [
                "-crf",
                "20",
                "-preset",
                "veryfast",
            ]
        )

    if audio_streams:
        if audio_ok:
            cmd.extend(["-c:a", "copy"])
        else:
            cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ac", "2"])

    if text_sub_streams:
        cmd.extend(["-c:s", "mov_text"])
    cmd.extend(["-movflags", "+faststart", "-brand", "mp42", str(tmp_out.resolve())])

    try:
        rc = run_cancellable_ffmpeg(cmd, cancel_event=cancel_event)
        if rc == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0:
            _atomic_replace(tmp_out, dest_mp4)
            if dest_mp4 != file_path and file_path.exists():
                with contextlib.suppress(OSError):
                    file_path.unlink(missing_ok=True)
            return dest_mp4
    except DownloadCancelledError:
        raise
    except Exception as exc:
        _LOGGER.warning("WhatsApp MP4 optimization failed for %s: %s", file_path.name, exc)
    finally:
        with contextlib.suppress(OSError):
            tmp_out.unlink(missing_ok=True)
    return file_path
