"""UI-agnostic application service facade for OmniDL (CLI, Desktop WebUI, and programmatic API)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import __version__
from .config import (
    _CONFIG_LOCK,
    UserConfig,
    _coerce_bool,
    load_config,
    proxy_has_credentials,
    reset_config,
    save_config,
)
from .doctor import run_doctor
from .engine import DownloadEngine, preflight_storage_check
from .ffmpeg_resolver import resolve_and_expose_ffmpeg
from .format_selector import normalize_subtitle_langs, parse_rate_limit
from .history import HistoryEntry, HistoryStore
from .js_runtime import resolve_js_runtime
from .logging_setup import get_log_file_path
from .models import (
    AudioFormat,
    ClipRange,
    DownloadMode,
    DownloadRequest,
    DownloadResult,
    ImageFormat,
    MediaInfo,
    ProgressEvent,
    VideoQuality,
)
from .queue_manager import QueueItem, QueueManager
from .queue_store import QueueStore
from .size_estimator import estimate_download_size
from .updater import (
    AppUpdateCheckResult,
    check_for_app_update,
    check_for_updates,
    get_active_gallery_dl_version,
    get_active_ytdlp_version,
    get_data_dir,
    install_update,
)
from .url_utils import has_playlist_context, suggest_download_mode


def media_info_to_dict(info: MediaInfo) -> dict[str, Any]:
    is_pure_pl, is_vid_in_pl = has_playlist_context(info.url)
    # Build concise deduplicated subtitle availability summary (manual + native auto first)
    manual_subs = list(info.manual_subtitles)
    auto_subs = list(info.auto_subtitles)
    orig_bases = {c.lower()[:-5] for c in auto_subs if c.lower().endswith("-orig")}
    native_auto = (
        [
            c
            for c in auto_subs
            if c.lower().endswith("-orig") or c.lower().split("-", 1)[0] in orig_bases
        ]
        if orig_bases
        else list(auto_subs)
    )
    is_short_video = bool(
        not info.is_playlist
        and not info.is_live
        and info.duration_seconds is not None
        and 0 < info.duration_seconds <= 300
    )
    suggested = (
        DownloadMode.IMAGE.value
        if info.media_kind == "image"
        else suggest_download_mode(info.url).value
    )
    return {
        "url": info.url,
        "title": info.title,
        "uploader": info.uploader,
        "platform": info.platform,
        "duration_seconds": info.duration_seconds,
        "is_playlist": info.is_playlist,
        "playlist_count": info.playlist_count,
        "playlist_entries": [
            {
                "index": e.index,
                "title": e.title,
                "duration_seconds": e.duration_seconds,
                "url": e.url,
            }
            for e in info.playlist_entries
        ],
        "thumbnail_url": info.thumbnail_url,
        "webpage_url": info.webpage_url,
        "video_heights": list(info.video_heights),
        "manual_subtitles": manual_subs,
        "auto_subtitles": auto_subs,
        "native_auto_subtitles": native_auto,
        "has_subtitles": bool(manual_subs or auto_subs),
        "warning_note": info.warning_note,
        "media_kind": info.media_kind,
        "is_short_video": is_short_video,
        "is_live": info.is_live,
        "extractor": info.extractor,
        "suggested_mode": suggested,
        "is_pure_playlist_url": is_pure_pl,
        "is_video_in_playlist_url": is_vid_in_pl,
    }


def download_result_to_dict(res: DownloadResult) -> dict[str, Any]:
    return {
        "success": res.success,
        "url": res.url,
        "mode": res.mode.value,
        "platform": res.platform,
        "title": res.title,
        "output_files": [str(p) for p in res.output_files],
        "extractor_used": res.extractor_used,
        "elapsed_seconds": round(res.elapsed_seconds, 2),
        "error_category": res.error_category,
        "error_message": res.error_message,
        "warning_message": res.warning_message,
        "failed_items": list(res.failed_items),
        "suggestion": res.suggestion,
        "skipped": res.skipped,
    }


def history_entry_to_dict(entry: HistoryEntry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "created_at": entry.created_at,
        "url": entry.url,
        "title": entry.title,
        "platform": entry.platform,
        "mode": entry.mode,
        "format_summary": entry.format_summary,
        "status": entry.status,
        "file_paths": [str(p) for p in entry.file_paths],
        "first_existing_file": next((str(p) for p in entry.file_paths if p.exists()), None),
        "total_size_bytes": entry.total_size_bytes,
        "elapsed_seconds": entry.elapsed_seconds,
        "extractor_used": entry.extractor_used,
        "error_message": entry.error_message,
    }


def queue_item_to_dict(item: QueueItem) -> dict[str, Any]:
    return {
        "item_id": item.item_id,
        "url": item.url,
        "platform": item.platform,
        "title": item.display_title,
        "status": item.status,
        "mode": item.request.mode.value,
        "quality": item.request.quality.value,
        "audio_format": item.request.audio_format.value,
        "image_format": item.request.image_format.value,
        "progress_percent": round(item.progress_percent, 1),
        "progress_message": item.progress_message,
        "needs_auth_reattach": bool(item.needs_auth_reattach),
    }


class OmniDLService:
    """High-level JSON-friendly application controller decoupling any UI from core internals."""

    def __init__(
        self,
        *,
        app_version: str = __version__,
        config_path: Path | None = None,
        history_store: HistoryStore | None = None,
        queue_store: QueueStore | None = None,
        engine: DownloadEngine | None = None,
        auto_fetch_ffmpeg: bool = False,
    ) -> None:
        self._app_version = app_version
        self._config_path = config_path
        self._config = load_config(config_path)
        self._history = history_store or HistoryStore()
        self._queue_store = queue_store or QueueStore()
        self._engine = engine or DownloadEngine(
            ffmpeg_location=self._config.ffmpeg_location,
            auto_fetch_ffmpeg=auto_fetch_ffmpeg,
            history_store=self._history,
            record_history=True,
        )
        self._queue = QueueManager(self._engine, store=self._queue_store)

    @property
    def engine(self) -> DownloadEngine:
        return self._engine

    @property
    def queue(self) -> QueueManager:
        return self._queue

    @property
    def history(self) -> HistoryStore:
        return self._history

    # ------------------------------------------------------------------
    # App info, settings & diagnostics
    # ------------------------------------------------------------------
    def get_app_info(self) -> dict[str, Any]:
        ff = resolve_and_expose_ffmpeg(self._config.ffmpeg_location, auto_fetch=False)
        js_rt = resolve_js_runtime()
        return {
            "version": self._app_version,
            "ytdlp_version": get_active_ytdlp_version(),
            "gallery_dl_version": get_active_gallery_dl_version(),
            "ffmpeg_available": ff.available,
            "ffmpeg_source": ff.source,
            "has_ffprobe": ff.has_ffprobe,
            "js_runtime_available": js_rt.available,
            "js_runtime_name": js_rt.name,
            "data_dir": str(get_data_dir()),
            "log_file": str(get_log_file_path()),
        }

    def get_settings(self) -> dict[str, Any]:
        self._config = load_config(self._config_path)
        return asdict(self._config)

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        bool_keys = {
            "organize_by_platform",
            "compat_mp4",
            "embed_thumbnail",
            "embed_metadata",
            "auto_update_engine",
            "check_app_updates",
            "default_subtitles",
            "short_video_best_quality",
        }
        with _CONFIG_LOCK:
            cfg = load_config(self._config_path)
            valid_fields = set(UserConfig.__dataclass_fields__.keys())
            valid_themes = {"dark", "light"}
            valid_palettes = {"indigo"}
            valid_browsers = {"chrome", "edge", "firefox", "brave", "opera", "vivaldi", "chromium", "safari"}
            valid_proxy_schemes = ("http://", "https://", "socks4://", "socks4a://", "socks5://", "socks5h://")
            for key, value in patch.items():
                if key not in valid_fields:
                    raise ValueError(f"Unknown setting '{key}'.")
                if key == "output_dir":
                    clean_dir = str(value or "").strip()
                    if not clean_dir:
                        raise ValueError("Output directory cannot be empty.")
                    value = clean_dir
                elif key == "default_mode":
                    try:
                        value = DownloadMode(str(value or "").strip().lower()).value
                    except ValueError as exc:
                        raise ValueError(
                            f"Invalid default mode '{value}'. Choose 'video', 'audio', or 'image'."
                        ) from exc
                elif key == "default_quality":
                    value = VideoQuality.parse(str(value or "")).value
                elif key == "default_audio_format":
                    value = AudioFormat.parse(str(value or "")).value
                elif key == "default_audio_bitrate":
                    raw_br = str(value or "").strip().lower().rstrip("k")
                    if raw_br in ("0", "vbr"):
                        value = "0"
                    elif raw_br.isdigit() and 32 <= int(raw_br) <= 512:
                        value = raw_br
                    else:
                        raise ValueError(
                            f"Invalid audio bitrate '{value}'. Choose '0' (VBR) or 32–512 kbps."
                        )
                elif key == "default_subtitle_langs":
                    value = normalize_subtitle_langs(value)
                elif key in bool_keys:
                    value = _coerce_bool(value, bool(getattr(cfg, key)))
                elif key == "theme":
                    clean_theme = str(value or "").strip().lower()
                    if clean_theme not in valid_themes:
                        raise ValueError(f"Invalid theme '{value}'. Choose 'dark' or 'light'.")
                    value = clean_theme
                elif key == "palette":
                    clean_palette = str(value or "").strip().lower()
                    if clean_palette not in valid_palettes:
                        raise ValueError(
                            f"Invalid palette '{value}'. Only 'indigo' (Graphite Indigo) is supported."
                        )
                    value = clean_palette
                elif key == "concurrent_fragments":
                    try:
                        n_frag = int(value)
                    except (TypeError, ValueError) as exc:
                        raise ValueError("Concurrent fragments must be an integer between 1 and 16.") from exc
                    if not (1 <= n_frag <= 16):
                        raise ValueError("Concurrent fragments must be between 1 and 16.")
                    value = n_frag
                elif key == "default_rate_limit":
                    raw_rl = str(value).strip() if value is not None else ""
                    if raw_rl:
                        parse_rate_limit(raw_rl)
                        value = raw_rl
                    else:
                        value = None
                elif key == "default_proxy":
                    raw_proxy = str(value).strip() if value is not None else ""
                    if raw_proxy:
                        if not raw_proxy.lower().startswith(valid_proxy_schemes):
                            raise ValueError(
                                "Proxy URL must start with http://, https://, socks4://, or socks5://."
                            )
                        if proxy_has_credentials(raw_proxy):
                            raise ValueError(
                                "Proxy credentials (user:pass@) cannot be saved in config.json for security. "
                                "Use a local/unauthenticated proxy or pass --proxy per session."
                            )
                        value = raw_proxy
                    else:
                        value = None
                elif key == "cookies_from_browser":
                    raw_browser = str(value).strip() if value is not None else ""
                    low_browser = raw_browser.lower()
                    if low_browser in ("", "none", "off"):
                        value = None
                    else:
                        if ":" in raw_browser:
                            base_browser, prof = raw_browser.split(":", 1)
                            base_browser = base_browser.strip().lower()
                            prof = prof.strip()
                            normalized_browser = f"{base_browser}:{prof}" if prof else base_browser
                        else:
                            base_browser = low_browser
                            normalized_browser = base_browser
                        if base_browser not in valid_browsers:
                            allowed = ", ".join(sorted(valid_browsers))
                            raise ValueError(
                                f"Unsupported browser '{value}'. Choose from: {allowed}."
                            )
                        value = normalized_browser
                elif key == "default_image_format":
                    value = ImageFormat.parse(str(value or "original")).value
                elif key == "sponsorblock":
                    raw_sb = str(value).strip().lower() if value is not None else ""
                    if raw_sb in ("", "none", "off"):
                        value = None
                    elif raw_sb in ("mark", "remove"):
                        value = raw_sb
                    else:
                        raise ValueError("SponsorBlock mode must be 'off', 'mark', or 'remove'.")
                setattr(cfg, key, value)
            save_config(cfg, self._config_path)
            self._config = cfg
            if "ffmpeg_location" in patch:
                self._engine._custom_ffmpeg = cfg.ffmpeg_location
                self._engine._cached_ffmpeg = None
            return asdict(cfg)

    def reset_settings(self) -> dict[str, Any]:
        cfg = reset_config(self._config_path)
        self._config = cfg
        self._engine._custom_ffmpeg = cfg.ffmpeg_location
        self._engine._cached_ffmpeg = None
        return asdict(cfg)

    def get_diagnostics(self, *, bootstrap_ffmpeg: bool = False) -> dict[str, Any]:
        report = run_doctor(auto_fetch_ffmpeg=bootstrap_ffmpeg)
        return {
            "healthy": report.healthy,
            "checks": [asdict(c) for c in report.checks],
        }

    def check_storage(self, output_dir: str | None = None) -> dict[str, Any]:
        target = Path(output_dir or self._config.output_dir).expanduser()
        try:
            preflight_storage_check(target)
            return {"ok": True, "path": str(target), "error": None}
        except Exception as exc:
            return {"ok": False, "path": str(target), "error": str(exc)}

    # ------------------------------------------------------------------
    # Probing, estimation & downloading
    # ------------------------------------------------------------------
    def inspect_url(
        self,
        url: str,
        *,
        allow_playlist: bool = False,
        cookies_from_browser: str | None = None,
        cookies_file: str | None = None,
        proxy: str | None = None,
        prefer_image: bool = False,
    ) -> dict[str, Any]:
        info = self._engine.probe(
            url,
            allow_playlist=allow_playlist,
            cookies_from_browser=cookies_from_browser,
            cookies_file=Path(cookies_file) if cookies_file else None,
            proxy=proxy or self._config.default_proxy,
            prefer_image=prefer_image,
        )
        return media_info_to_dict(info)

    def estimate_size_dict(
        self,
        info: MediaInfo,
        *,
        mode: str = "video",
        quality: str = "best",
        audio_format: str = "mp3",
        audio_bitrate: str = "192",
        image_format: str = "original",
        compat_mp4: bool = True,
        clip_spec: str | None = None,
        allow_playlist: bool = False,
        playlist_items: str | None = None,
    ) -> dict[str, Any]:
        est = estimate_download_size(
            info,
            mode=DownloadMode(mode),
            quality=VideoQuality.parse(quality),
            audio_format=AudioFormat.parse(audio_format),
            audio_bitrate=audio_bitrate,
            image_format=ImageFormat.parse(image_format),
            compat_mp4=compat_mp4,
            clip=ClipRange.parse(clip_spec) if clip_spec else None,
            playlist_items=playlist_items if allow_playlist else None,
        )
        return asdict(est)

    def build_request(self, payload: dict[str, Any]) -> DownloadRequest:
        cfg = self._config
        url = str(payload.get("url") or "").strip()
        mode = DownloadMode(str(payload.get("mode") or cfg.default_mode))
        quality = VideoQuality.parse(str(payload.get("quality") or cfg.default_quality))
        audio_format = AudioFormat.parse(
            str(payload.get("audio_format") or cfg.default_audio_format)
        )
        image_format = ImageFormat.parse(
            str(payload.get("image_format") or cfg.default_image_format)
        )
        clip_val = payload.get("clip")
        clip_obj: ClipRange | None = None
        if isinstance(clip_val, str) and clip_val.strip():
            clip_obj = ClipRange.parse(clip_val)
        elif isinstance(clip_val, dict) and "start" in clip_val and "end" in clip_val:
            clip_obj = ClipRange(start=float(clip_val["start"]), end=float(clip_val["end"]))

        cookies_file_raw = payload.get("cookies_file")
        cookies_path = Path(cookies_file_raw).expanduser() if cookies_file_raw else None

        sub_langs = payload.get("subtitle_langs")
        if isinstance(sub_langs, str):
            sub_langs = [x.strip() for x in sub_langs.split(",") if x.strip()]
        if not isinstance(sub_langs, list) or not sub_langs:
            sub_langs = list(cfg.default_subtitle_langs)

        if "cookies_from_browser" in payload:
            raw_browser = payload["cookies_from_browser"]
            if raw_browser is not None and str(raw_browser).strip():
                rb = str(raw_browser).strip()
                if ":" in rb:
                    b_name, b_prof = rb.split(":", 1)
                    cookies_browser = f"{b_name.strip().lower()}:{b_prof.strip()}" if b_prof.strip() else b_name.strip().lower()
                else:
                    cookies_browser = rb.lower()
            else:
                cookies_browser = None
        else:
            cookies_browser = cfg.cookies_from_browser

        return DownloadRequest(
            url=url,
            mode=mode,
            quality=quality,
            audio_format=audio_format,
            audio_bitrate=str(payload.get("audio_bitrate") or cfg.default_audio_bitrate),
            image_format=image_format,
            compat_mp4=bool(payload.get("compat_mp4", cfg.compat_mp4)),
            output_dir=Path(str(payload.get("output_dir") or cfg.output_path)).expanduser(),
            organize_by_platform=bool(
                payload.get("organize_by_platform", cfg.organize_by_platform)
            ),
            filename_template=payload.get("filename_template"),
            allow_playlist=bool(payload.get("allow_playlist", False)),
            playlist_items=payload.get("playlist_items"),
            playlist_subfolder=bool(payload.get("playlist_subfolder", True)),
            subtitles=bool(payload.get("subtitles", cfg.default_subtitles)),
            subtitle_langs=sub_langs,
            embed_thumbnail=bool(payload.get("embed_thumbnail", cfg.embed_thumbnail)),
            embed_metadata=bool(payload.get("embed_metadata", cfg.embed_metadata)),
            clip=clip_obj,
            sponsorblock=(
                payload.get("sponsorblock") if "sponsorblock" in payload else cfg.sponsorblock
            ),
            cookies_from_browser=cookies_browser,
            cookies_file=cookies_path,
            auto_delete_cookies_file=bool(
                payload.get("auto_delete_cookies_file", False) if cookies_path else False
            ),
            proxy=payload.get("proxy") or cfg.default_proxy,
            rate_limit=payload.get("rate_limit") or cfg.default_rate_limit,
            concurrent_fragments=max(
                1, min(16, int(payload.get("concurrent_fragments", cfg.concurrent_fragments)))
            ),
            ffmpeg_location=payload.get("ffmpeg_location") or cfg.ffmpeg_location,
            overwrite=bool(payload.get("overwrite", False)),
        )

    def download_sync(
        self,
        payload: dict[str, Any],
        *,
        on_progress: Callable[[ProgressEvent], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        req = self.build_request(payload)
        res = self._engine.download(req, on_progress=on_progress, cancel_event=cancel_event)
        return download_result_to_dict(res)

    # ------------------------------------------------------------------
    # Queue operations
    # ------------------------------------------------------------------
    def queue_list(self) -> list[dict[str, Any]]:
        return [queue_item_to_dict(it) for it in self._queue.items()]

    def queue_add(self, payload: dict[str, Any], *, title: str = "") -> dict[str, Any]:
        req = self.build_request(payload)
        item = self._queue.add(req.url, req, title=title)
        return queue_item_to_dict(item)

    def queue_remove(self, item_id: str) -> bool:
        return self._queue.remove(item_id)

    def queue_move(self, item_id: str, delta: int) -> bool:
        return self._queue.move_item(item_id, delta)

    def queue_start(self) -> bool:
        return self._queue.start()

    def queue_stop(self) -> None:
        self._queue.cancel_current(stop_queue=True)

    def queue_retry_failed(self) -> int:
        return self._queue.retry_failed()

    def queue_clear_finished(self) -> int:
        return self._queue.clear_finished()

    def queue_clear_all(self) -> int:
        return self._queue.clear_all()

    # ------------------------------------------------------------------
    # History operations
    # ------------------------------------------------------------------
    def history_list(
        self,
        *,
        limit: int = 80,
        search: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        return [
            history_entry_to_dict(e)
            for e in self._history.list_entries(limit=limit, search=search, status=status)
        ]

    def history_delete(self, entry_id: int) -> bool:
        return self._history.delete_entry(entry_id)

    def history_clear(self) -> int:
        return self._history.clear()

    def history_export(self, dest_path: str, *, fmt: str = "json") -> int:
        return self._history.export_entries(Path(dest_path).expanduser(), fmt=fmt)

    # ------------------------------------------------------------------
    # Updates
    # ------------------------------------------------------------------
    def check_updates(self, *, install_engine: bool = False) -> dict[str, Any]:
        if install_engine:
            eng_res = install_update()
            engine_payload = asdict(eng_res)
        else:
            eng_chk = check_for_updates()
            engine_payload = {
                "current_version": eng_chk.current_version,
                "latest_version": eng_chk.latest_version,
                "update_available": eng_chk.update_available,
                "gallery_dl_current": eng_chk.gallery_dl_current,
                "gallery_dl_latest": eng_chk.gallery_dl_latest,
                "error": eng_chk.error,
            }
        if self._config.check_app_updates:
            app_chk = check_for_app_update(self._app_version)
        else:
            app_chk = AppUpdateCheckResult(
                current_version=self._app_version,
                latest_version=self._app_version,
                update_available=False,
                error=None,
            )
        return {
            "engine": engine_payload,
            "app": asdict(app_chk),
        }
