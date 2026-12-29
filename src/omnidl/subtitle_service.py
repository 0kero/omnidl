"""Smart subtitle pre-download verification and error detection helpers for OmniDL."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from .format_selector import SubtitlePlan, resolve_smart_subtitles
from .models import DownloadMode, DownloadRequest, ProgressEvent
from .probe_service import SilentYtdlpLogger
from .url_utils import parse_browser_cookie_spec

_SUB_429_CONTEXT_RE = re.compile(
    r"\b(?:subtitles?|captions?|timedtext)\b|tlang=|\.(?:vtt|srt|ttml)\b",
    re.IGNORECASE,
)


def is_subtitle_error(err_text: str) -> bool:
    """Return True when a yt-dlp/FFmpeg error was caused by subtitle fetching or embedding."""
    low = (err_text or "").lower()
    if any(
        needle in low
        for needle in (
            "unable to download video subtitles",
            "ffmpegembedsubtitle",
            "timedtext",
            "subtitle",
            "did not get any data blocks",
        )
    ):
        return True
    # Only treat HTTP 429 as subtitle-related when explicit subtitle/caption context is present
    return ("http error 429" in low or "too many requests" in low) and bool(
        _SUB_429_CONTEXT_RE.search(low)
    )


def prepare_smart_subtitles(
    *,
    yt_dlp: Any,
    effective_url: str,
    effective_request: DownloadRequest,
    effective_allow_playlist: bool,
    impersonate_target: Any | None,
    on_progress: Callable[[ProgressEvent], None],
) -> tuple[DownloadRequest, SubtitlePlan | None]:
    """Refine subtitle options against tracks actually available on the target media.

    - For playlists, restricts to manual subtitles to avoid YouTube HTTP 429 storms.
    - For single videos, pre-checks available tracks and picks manual -> native auto -> translated.
    """
    if effective_request.mode != DownloadMode.VIDEO or not effective_request.subtitles:
        return effective_request, None

    if effective_allow_playlist:
        if effective_request.write_auto_subtitles:
            on_progress(
                ProgressEvent(
                    status="probing",
                    message="Playlist subtitles: embedding available manual subtitles (avoiding auto-caption rate limits)...",
                )
            )
            return replace(effective_request, write_auto_subtitles=False), None
        return effective_request, None

    probe_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "logger": SilentYtdlpLogger(),
    }
    if effective_request.cookies_from_browser:
        spec = parse_browser_cookie_spec(effective_request.cookies_from_browser)
        if spec:
            probe_opts["cookiesfrombrowser"] = spec
    elif effective_request.cookies_file:
        probe_opts["cookiefile"] = str(Path(effective_request.cookies_file).expanduser())
    if effective_request.proxy:
        probe_opts["proxy"] = effective_request.proxy
    if impersonate_target is not None:
        probe_opts["impersonate"] = impersonate_target

    try:
        with yt_dlp.YoutubeDL(probe_opts) as pydl:
            pinfo = pydl.extract_info(effective_url, download=False)
        if isinstance(pinfo, dict) and ("subtitles" in pinfo or "automatic_captions" in pinfo):
            raw_m = pinfo.get("subtitles") or {}
            raw_a = pinfo.get("automatic_captions") or {}
            manual_keys = list(raw_m.keys()) if isinstance(raw_m, dict) else []
            auto_keys = list(raw_a.keys()) if isinstance(raw_a, dict) else []
            plan = resolve_smart_subtitles(
                effective_request.subtitle_langs,
                manual_keys,
                auto_keys,
                allow_auto=effective_request.write_auto_subtitles,
            )
            if not plan.selected_langs:
                on_progress(
                    ProgressEvent(
                        status="probing",
                        message="No matching subtitles available on this video; downloading video cleanly...",
                    )
                )
                return replace(effective_request, subtitles=False), plan
            updated = replace(
                effective_request,
                subtitle_langs=plan.selected_langs,
                write_auto_subtitles=plan.needs_auto_captions,
            )
            langs_str = ", ".join(plan.selected_langs)
            if plan.skipped_langs:
                skipped_str = ", ".join(plan.skipped_langs)
                msg = f"Embedding available subtitles: {langs_str} (not available: {skipped_str})"
            else:
                msg = f"Embedding verified subtitles: {langs_str}"
            on_progress(ProgressEvent(status="probing", message=msg))
            return updated, plan
    except Exception:
        pass

    return effective_request, None
