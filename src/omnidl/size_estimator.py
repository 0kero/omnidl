"""Pre-download output file size estimation based on probed formats and selected options."""

from __future__ import annotations

from dataclasses import dataclass

from .models import (
    AudioFormat,
    ClipRange,
    DownloadMode,
    FormatOption,
    ImageFormat,
    MediaInfo,
    VideoQuality,
)
from .url_utils import parse_playlist_items

# Fallback average total bitrate (kbps) when playlist formats couldn't be sampled
_FALLBACK_VIDEO_KBPS: dict[VideoQuality, float] = {
    VideoQuality.BEST: 4500.0,
    VideoQuality.UHD_4K: 16000.0,
    VideoQuality.QHD_1440: 9000.0,
    VideoQuality.FHD_1080: 4200.0,
    VideoQuality.HD_720: 2200.0,
    VideoQuality.SD_480: 1100.0,
    VideoQuality.LOW_360: 600.0,
}


@dataclass(frozen=True)
class SizeEstimate:
    bytes_estimate: int | None
    is_exact: bool
    label: str
    detail: str


def format_size_bytes(num_bytes: int | None, *, exact: bool = False) -> str:
    if num_bytes is None or num_bytes <= 0:
        return "Unknown"
    val = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0:
            prefix = "" if exact else "~"
            return f"{prefix}{val:.1f} {unit}" if unit != "B" else f"{prefix}{int(val)} B"
        val /= 1024.0
    prefix = "" if exact else "~"
    return f"{prefix}{val:.2f} TB"


def _format_bytes(fmt: FormatOption, duration: float | None) -> tuple[int | None, bool]:
    if fmt.filesize_bytes and fmt.filesize_bytes > 0:
        return fmt.filesize_bytes, fmt.filesize_is_exact
    rate_kbps = fmt.tbr or fmt.vbr or fmt.abr
    if rate_kbps and rate_kbps > 0 and duration and duration > 0:
        return int(rate_kbps * 1000.0 / 8.0 * duration), False
    return None, False


def _is_direct_http_protocol(protocol: str | None) -> bool:
    """Return True for direct HTTP/DASH protocols (False for HLS/m3u8 peak-bitrate manifests)."""
    if not protocol:
        return True
    low = protocol.lower()
    return "m3u8" not in low and "hls" not in low


def _vcodec_rank(vcodec: str | None) -> int:
    """Mirror yt-dlp's default FormatSorter video codec preference: AV1 > VP9 > H.264."""
    low = (vcodec or "").lower()
    if low.startswith(("av01", "av1")):
        return 4
    if low.startswith(("vp9", "vp09")):
        return 3
    if low.startswith(("avc1", "h264")):
        return 2
    return 1


def _acodec_rank(acodec: str | None, *, prefer_m4a: bool) -> int:
    low = (acodec or "").lower()
    if prefer_m4a:
        if low.startswith(("mp4a", "aac")):
            return 3
        if "opus" in low:
            return 2
        return 1
    if "opus" in low:
        return 3
    if low.startswith(("mp4a", "aac")):
        return 2
    return 1


def _pick_best_audio(formats: list[FormatOption], *, prefer_m4a: bool = False) -> FormatOption | None:
    audios = [f for f in formats if f.is_audio_only]
    if not audios:
        return None
    if prefer_m4a:
        m4as = [f for f in audios if f.ext == "m4a" or (f.acodec or "").startswith("mp4a")]
        if m4as:
            audios = m4as
    return max(
        audios,
        key=lambda f: (
            int(_is_direct_http_protocol(f.protocol)),
            int(bool(f.filesize_bytes and f.filesize_is_exact)),
            _acodec_rank(f.acodec, prefer_m4a=prefer_m4a),
            f.abr or f.tbr or 0.0,
            f.filesize_bytes or 0,
        ),
    )


def _pick_best_video(
    formats: list[FormatOption],
    *,
    max_height: int | None,
    compat_mp4: bool,
) -> FormatOption | None:
    videos = [f for f in formats if f.is_video]
    if not videos:
        return None

    if max_height is not None:
        capped = [f for f in videos if (f.height or 0) <= max_height]
        if capped:
            videos = capped

    best_avail_height = max((f.height or 0) for f in videos)
    # Mirror format_selector.py: only restrict to H.264/avc1 at <=1080p; do NOT silently cap
    # 1440p/4K VP9/AV1 streams down to 1080p when Best / 1440p / 4K is requested.
    use_h264_filter = compat_mp4 and best_avail_height <= 1080
    if use_h264_filter:
        avc = [f for f in videos if (f.vcodec or "").lower().startswith(("avc1", "h264"))]
        if avc:
            videos = avc
        else:
            mp4s = [f for f in videos if f.ext == "mp4"]
            if mp4s:
                videos = mp4s

    return max(
        videos,
        key=lambda f: (
            f.height or 0,
            int(_is_direct_http_protocol(f.protocol)),
            int(bool(f.filesize_bytes and f.filesize_is_exact)),
            round(f.fps or 0.0),
            0 if use_h264_filter else _vcodec_rank(f.vcodec),
            int(f.is_video_only),
            f.vbr or f.tbr or 0.0,
            f.filesize_bytes or 0,
        ),
    )


def estimate_download_size(
    info: MediaInfo,
    *,
    mode: DownloadMode,
    quality: VideoQuality = VideoQuality.BEST,
    compat_mp4: bool = True,
    audio_format: AudioFormat = AudioFormat.MP3,
    audio_bitrate: str = "192",
    image_format: ImageFormat = ImageFormat.ORIGINAL,
    clip: ClipRange | None = None,
    playlist_items: str | None = None,
) -> SizeEstimate:
    """Estimate output file size before downloading for the chosen mode and settings."""
    if info.is_live:
        return SizeEstimate(None, False, "Live stream", "Size depends on recording duration")
    if mode == DownloadMode.IMAGE:
        fmt_label = (
            "Original quality"
            if image_format == ImageFormat.ORIGINAL
            else f"Convert to {image_format.value.upper()}"
        )
        total_count = info.playlist_count or len(info.playlist_entries) or 1
        if info.is_playlist and total_count > 1:
            selected_count = total_count
            if playlist_items and playlist_items.strip():
                try:
                    parsed = parse_playlist_items(playlist_items, max_items=total_count)
                    selected_count = len(parsed)
                except ValueError:
                    pass
            noun = "photo" if selected_count == 1 else "photos"
            lbl = (
                f"{selected_count} of {total_count} photos"
                if selected_count != total_count
                else f"{selected_count} {noun}"
            )
            return SizeEstimate(None, False, lbl, f"Gallery • {fmt_label}")
        return SizeEstimate(None, False, "1 photo", fmt_label)
    if info.is_playlist:
        return _estimate_playlist_size(
            info,
            mode=mode,
            quality=quality,
            compat_mp4=compat_mp4,
            audio_format=audio_format,
            audio_bitrate=audio_bitrate,
            playlist_items=playlist_items,
        )

    duration = info.duration_seconds
    scale = 1.0
    clip_suffix = ""
    if clip is not None and duration and duration > 0:
        clip_dur = min(clip.end, duration) - clip.start
        if clip_dur > 0:
            scale = min(1.0, clip_dur / duration)
            clip_suffix = f" • clip {int(clip_dur)}s"

    # Audio-only estimation
    if mode == DownloadMode.AUDIO:
        eff_dur = (duration * scale) if (duration and duration > 0) else None
        if eff_dur and audio_format != AudioFormat.BEST:
            est, _tag = _estimate_audio_bytes_for_duration(
                eff_dur, audio_format, audio_bitrate, item_count=1
            )
            if audio_format == AudioFormat.WAV:
                detail = f"WAV uncompressed (16-bit PCM){clip_suffix}"
            elif audio_format == AudioFormat.FLAC:
                detail = f"FLAC lossless (approx){clip_suffix}"
            elif audio_bitrate.isascii() and audio_bitrate.isdigit() and int(audio_bitrate) > 0:
                detail = f"{audio_format.value.upper()} @ {int(audio_bitrate)} kbps{clip_suffix}"
            else:
                detail = f"{audio_format.value.upper()} Best VBR{clip_suffix}"
            return SizeEstimate(est, False, format_size_bytes(est, exact=False), detail)

        best_audio = _pick_best_audio(info.formats, prefer_m4a=(audio_format == AudioFormat.M4A))
        if best_audio is not None:
            raw_bytes, exact = _format_bytes(best_audio, duration)
            if raw_bytes is not None:
                scaled = int(raw_bytes * scale)
                is_ex = exact and scale == 1.0
                return SizeEstimate(
                    scaled,
                    is_ex,
                    format_size_bytes(scaled, exact=is_ex),
                    f"Audio ({best_audio.ext.upper()} {best_audio.acodec or ''}){clip_suffix}".strip(),
                )
        return SizeEstimate(None, False, "Unknown", "Server did not report duration/size")

    # Video estimation
    best_vid = _pick_best_video(
        info.formats,
        max_height=quality.max_height,
        compat_mp4=compat_mp4,
    )
    if best_vid is None:
        return SizeEstimate(None, False, "Unknown", "No video format metadata reported")

    vid_bytes, vid_exact = _format_bytes(best_vid, duration)
    if vid_bytes is None:
        return SizeEstimate(None, False, "Unknown", f"{best_vid.resolution} (size unreported)")

    needs_audio_merge = best_vid.acodec in (None, "none")
    will_reencode_high_res = (
        compat_mp4
        and (best_vid.height or 0) > 1080
        and not (best_vid.vcodec or "").lower().startswith(("avc1", "h264"))
    )
    total_bytes = vid_bytes
    all_exact = vid_exact and scale == 1.0 and not will_reencode_high_res
    detail_parts = [f"{best_vid.height}p" if best_vid.height else best_vid.resolution]

    if needs_audio_merge:
        best_aud = _pick_best_audio(
            info.formats,
            prefer_m4a=(compat_mp4 and not will_reencode_high_res),
        )
        if best_aud is not None:
            aud_bytes, aud_exact = _format_bytes(best_aud, duration)
            if aud_bytes is not None:
                total_bytes = int((vid_bytes + aud_bytes) * 1.015)  # ~1.5% container overhead
                all_exact = all_exact and aud_exact
                if will_reencode_high_res:
                    detail_parts.append("MP4 (re-encode)")
                else:
                    detail_parts.append("MP4" if compat_mp4 else best_vid.ext.upper())
            else:
                all_exact = False
        else:
            all_exact = False
    else:
        detail_parts.append("MP4 (re-encode)" if will_reencode_high_res else best_vid.ext.upper())

    final_bytes = int(total_bytes * scale)
    return SizeEstimate(
        bytes_estimate=final_bytes,
        is_exact=all_exact,
        label=format_size_bytes(final_bytes, exact=all_exact),
        detail=f"{' '.join(detail_parts)}{clip_suffix}",
    )


def _estimate_audio_bytes_for_duration(
    duration: float,
    audio_format: AudioFormat,
    audio_bitrate: str,
    item_count: int = 1,
) -> tuple[int, str]:
    art_overhead = 150_000 * max(1, item_count)
    if audio_format == AudioFormat.WAV:
        return int(1411.2 * 1000.0 / 8.0 * duration), "WAV"
    if audio_format == AudioFormat.FLAC:
        return int(850.0 * 1000.0 / 8.0 * duration) + art_overhead, "FLAC"
    if audio_format in (AudioFormat.MP3, AudioFormat.M4A, AudioFormat.OPUS):
        if audio_bitrate.isascii() and audio_bitrate.isdigit() and int(audio_bitrate) > 0:
            kbps = int(audio_bitrate)
            return int(kbps * 1000.0 / 8.0 * duration) + art_overhead, f"{audio_format.value.upper()} {kbps}k"
        return int(240.0 * 1000.0 / 8.0 * duration) + art_overhead, f"{audio_format.value.upper()} VBR"
    return int(160.0 * 1000.0 / 8.0 * duration) + art_overhead, "Audio"


def _estimate_playlist_size(
    info: MediaInfo,
    *,
    mode: DownloadMode,
    quality: VideoQuality,
    compat_mp4: bool,
    audio_format: AudioFormat,
    audio_bitrate: str,
    playlist_items: str | None,
) -> SizeEstimate:
    entries = list(info.playlist_entries)
    total_count = info.playlist_count or len(entries)

    if entries:
        if playlist_items and playlist_items.strip():
            try:
                chosen_indices = set(parse_playlist_items(playlist_items, max_items=total_count or None))
                selected_entries = [e for e in entries if e.index in chosen_indices]
            except ValueError:
                selected_entries = entries
        else:
            selected_entries = entries
    else:
        selected_entries = []

    selected_count = len(selected_entries) if selected_entries else total_count
    if not selected_entries and playlist_items and playlist_items.strip():
        try:
            parsed = parse_playlist_items(playlist_items, max_items=total_count or None)
            if parsed:
                selected_count = len(parsed)
        except ValueError:
            pass

    count_tag = (
        f"{selected_count} of {total_count} items"
        if total_count and selected_count != total_count
        else (f"{selected_count} items" if selected_count else "Playlist")
    )

    # Calculate total duration of the selected playlist items
    known_durs = [e.duration_seconds for e in selected_entries if e.duration_seconds and e.duration_seconds > 0]
    if known_durs:
        avg_dur = sum(known_durs) / len(known_durs)
        missing = max(0, selected_count - len(known_durs))
        selected_duration = sum(known_durs) + avg_dur * missing
    elif info.duration_seconds and info.duration_seconds > 0 and total_count > 0:
        selected_duration = info.duration_seconds * (selected_count / total_count)
    else:
        return SizeEstimate(None, False, count_tag, "Duration unavailable for size estimate")

    if mode == DownloadMode.AUDIO:
        est_bytes, fmt_tag = _estimate_audio_bytes_for_duration(
            selected_duration, audio_format, audio_bitrate, item_count=selected_count
        )
        return SizeEstimate(
            bytes_estimate=est_bytes,
            is_exact=False,
            label=format_size_bytes(est_bytes, exact=False),
            detail=f"{count_tag} • {fmt_tag}",
        )

    # Video playlist: prefer measured bytes/sec from sampled first playlist item
    bytes_per_sec: float | None = None
    fmt_tag = f"{quality.value} {'MP4' if compat_mp4 else 'Raw'}"
    if info.formats and info.sample_duration_seconds and info.sample_duration_seconds > 0:
        sample_info = MediaInfo(
            url=info.url,
            title=info.title,
            platform=info.platform,
            duration_seconds=info.sample_duration_seconds,
            formats=info.formats,
            video_heights=info.video_heights,
        )
        sample_est = estimate_download_size(
            sample_info,
            mode=DownloadMode.VIDEO,
            quality=quality,
            compat_mp4=compat_mp4,
        )
        if sample_est.bytes_estimate and sample_est.bytes_estimate > 0:
            bytes_per_sec = sample_est.bytes_estimate / info.sample_duration_seconds
            fmt_tag = sample_est.detail

    if bytes_per_sec is None:
        kbps = _FALLBACK_VIDEO_KBPS.get(quality, 2200.0)
        bytes_per_sec = kbps * 1000.0 / 8.0

    total_est = int(bytes_per_sec * selected_duration)
    return SizeEstimate(
        bytes_estimate=total_est,
        is_exact=False,
        label=format_size_bytes(total_est, exact=False),
        detail=f"{count_tag} • {fmt_tag}",
    )
