"""FFmpeg media post-processing: audio conversion, clip normalization, and WhatsApp-safe MP4."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .errors import DownloadCancelledError
from .models import AudioFormat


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
    target_ext = "mp3" if audio_format == AudioFormat.BEST else audio_format.value
    dest = source.with_suffix(f".{target_ext}")
    if dest == source:
        return source

    cmd = [str(ffmpeg_path), "-y", "-i", str(source), "-vn"]
    if target_ext in ("mp3", "m4a", "opus"):
        cmd.extend(["-b:a", f"{bitrate}k" if bitrate.isdigit() and bitrate != "0" else "192k"])
    cmd.append(str(dest))

    rc = run_cancellable_ffmpeg(cmd, cancel_event=cancel_event)
    if rc == 0 and dest.exists():
        source.unlink(missing_ok=True)
        return dest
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
        str(file_path),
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
    cmd.append(str(tmp_out))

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
        tmp_out.unlink(missing_ok=True)
    return False


def ensure_whatsapp_compatible_mp4(
    file_path: Path,
    ffmpeg_path: Path,
    ffprobe_path: Path | None,
    *,
    cancel_event: threading.Event | None = None,
    on_status: Callable[[str], None] | None = None,
) -> Path:
    """Guarantee MP4 compatibility (H.264 yuv420p + AAC + faststart, no attached_pic/broken SAR).

    Fast-paths in ~30ms with zero re-encoding when the video is already H.264 yuv420p + AAC.
    Automatically transcodes VP9/AV1/HEVC/10-bit/Opus Reels (e.g. Instagram/Facebook) so they
    play with exact original aspect ratio and send cleanly on WhatsApp, iOS, and Windows.
    """
    if not file_path.is_file() or ffprobe_path is None or not ffprobe_path.is_file():
        return file_path
    ext = file_path.suffix.lower()
    if ext not in (".mp4", ".webm", ".mkv", ".mov", ".m4v"):
        return file_path

    try:
        probe = subprocess.run(
            [
                str(ffprobe_path),
                "-v",
                "error",
                "-show_streams",
                "-of",
                "json",
                str(file_path),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        streams = json.loads(probe.stdout).get("streams") or []
    except Exception:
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
    sar = str(v0.get("sample_aspect_ratio") or "1:1")
    has_weird_sar = sar not in ("", "0:1", "1:1", "N/A")

    a_codec = str(audio_streams[0].get("codec_name") or "").lower() if audio_streams else "aac"

    video_ok = v_codec == "h264" and pix_fmt == "yuv420p" and not has_weird_sar
    audio_ok = (not audio_streams) or a_codec == "aac"
    container_ok = ext == ".mp4" and not attached_pics

    if video_ok and audio_ok and container_ok:
        return file_path

    if on_status is not None:
        on_status("Optimizing MP4 for universal / WhatsApp playback (H.264 + AAC)...")

    dest_mp4 = file_path.with_suffix(".mp4")
    tmp_out = dest_mp4.with_name(f"{dest_mp4.stem}.omnidl_compat.mp4")

    cmd = [
        str(ffmpeg_path),
        "-y",
        "-i",
        str(file_path),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-map",
        "0:s?",
        "-dn",
    ]

    if video_ok:
        cmd.extend(["-c:v", "copy"])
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

    has_subs = any(s.get("codec_type") == "subtitle" for s in streams)
    if has_subs:
        cmd.extend(["-c:s", "mov_text"])
    cmd.extend(["-movflags", "+faststart", str(tmp_out)])

    try:
        rc = run_cancellable_ffmpeg(cmd, cancel_event=cancel_event)
        if rc == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0:
            if dest_mp4 != file_path and file_path.exists():
                file_path.unlink(missing_ok=True)
            _atomic_replace(tmp_out, dest_mp4)
            return dest_mp4
    except DownloadCancelledError:
        raise
    except Exception:
        pass
    finally:
        tmp_out.unlink(missing_ok=True)
    return file_path
