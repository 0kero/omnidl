"""Main OmniDL Desktop Application window (orchestrates Download, Queue, and History tabs)."""

from __future__ import annotations

import contextlib
import ctypes
import sys
import threading
import time
from pathlib import Path
from tkinter import filedialog, messagebox

from .. import __version__
from ..config import load_config, save_config
from ..engine import DownloadEngine
from ..ffmpeg_resolver import resolve_and_expose_ffmpeg
from ..history import HistoryStore
from ..models import (
    AudioFormat,
    DownloadMode,
    DownloadRequest,
    DownloadResult,
    MediaInfo,
    ProgressEvent,
    VideoQuality,
)
from ..queue_manager import QueueItem, QueueManager
from ..queue_store import QueueStore
from ..size_estimator import estimate_download_size
from ..updater import (
    AppUpdateCheckResult,
    UpdateInstallResult,
    check_for_app_update,
    get_active_ytdlp_version,
    install_update,
    should_run_weekly_check,
)
from ..url_utils import (
    detect_platform,
    has_playlist_context,
    parse_playlist_items,
    suggest_download_mode,
)
from .helpers import (
    fmt_duration,
    fmt_speed,
    handle_non_latin_ctrl_shortcut,
    open_path,
    resource_path,
)


def launch_gui() -> None:
    try:
        import customtkinter as ctk
    except ImportError as exc:
        raise RuntimeError(
            "CustomTkinter is required for the GUI. Install it with: pip install customtkinter pillow"
        ) from exc

    from .clip_panel import ClipPanel
    from .history_tab import HistoryTab
    from .playlist_panel import PlaylistPanel
    from .queue_tab import QueueTab

    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")

    cfg = load_config()
    history_store = HistoryStore()
    engine = DownloadEngine(
        ffmpeg_location=cfg.ffmpeg_location,
        auto_fetch_ffmpeg=True,
        history_store=history_store,
        record_history=True,
    )

    class OmniDLApp(ctk.CTk):
        def __init__(self) -> None:
            super().__init__()
            if sys.platform == "win32":
                with contextlib.suppress(Exception):
                    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                        "OmniDL.Desktop.App.1"
                    )
            self.title(f"OmniDL v{__version__} — Universal Video & Audio Downloader")
            self.geometry("880x760")
            self.minsize(780, 680)

            ico = resource_path("assets/omnidl.ico")
            if ico.is_file():
                with contextlib.suppress(Exception):
                    self.iconbitmap(str(ico))

            self._cancel_event: threading.Event | None = None
            self._busy = False
            self._closing = False
            self._updating_engine = False
            self._cookies_file: Path | None = None
            self._last_probed_info: MediaInfo | None = None
            self._probe_cache: dict[tuple[str, bool], MediaInfo] = {}
            self._last_auto_url: str = ""
            self._auto_inspect_job: str | None = None

            self._queue_manager = QueueManager(
                engine,
                store=QueueStore(),
                on_change=lambda: self.after(0, self._refresh_queue_ui),
                on_progress=lambda it, ev: self.after(
                    0, lambda i=it, e=ev: self.queue_tab.update_item_progress(i, e)
                ),
                on_item_finished=lambda it, res: self.after(
                    0, lambda i=it, r=res: self._on_queue_item_finished(i, r)
                ),
                on_queue_idle=lambda: self.after(0, self._on_queue_idle),
            )

            self._build_ui()
            self.bind_all("<Control-KeyPress>", handle_non_latin_ctrl_shortcut, add="+")
            self.protocol("WM_DELETE_WINDOW", self._on_close)
            self._refresh_ffmpeg_badge()
            self.history_tab.refresh()
            self._refresh_queue_ui()

            if cfg.auto_update_engine and should_run_weekly_check(cfg.last_update_check_ts):
                self.after(2000, lambda: self._run_engine_update(manual=False))

        # ------------------------------------------------------------------
        # UI Construction
        # ------------------------------------------------------------------
        def _build_ui(self) -> None:
            self.grid_columnconfigure(0, weight=1)
            self.grid_rowconfigure(1, weight=1)

            header = ctk.CTkFrame(self, fg_color="transparent")
            header.grid(row=0, column=0, padx=18, pady=(14, 6), sticky="ew")
            header.grid_columnconfigure(0, weight=1)

            title_row = ctk.CTkFrame(header, fg_color="transparent")
            title_row.grid(row=0, column=0, sticky="w")
            ctk.CTkLabel(
                title_row,
                text="OmniDL",
                font=ctk.CTkFont(size=25, weight="bold"),
            ).pack(side="left")
            ctk.CTkLabel(
                title_row,
                text=f"  v{__version__}",
                font=ctk.CTkFont(size=12, weight="bold"),
                text_color="#38BDF8",
            ).pack(side="left", pady=(6, 0))

            self.subtitle_label = ctk.CTkLabel(
                header,
                text=f"Video, Audio, Spotify & IG Photos  •  1,800+ Sites  •  yt-dlp v{get_active_ytdlp_version()}",
                font=ctk.CTkFont(size=12),
                text_color="#9AA4B2",
            )
            self.subtitle_label.grid(row=1, column=0, sticky="w")

            right_badges = ctk.CTkFrame(header, fg_color="transparent")
            right_badges.grid(row=0, column=1, rowspan=2, sticky="e")

            self.update_btn = ctk.CTkButton(
                right_badges,
                text="Check Updates",
                width=124,
                height=30,
                font=ctk.CTkFont(size=11, weight="bold"),
                fg_color="#1D4ED8",
                hover_color="#1E40AF",
                command=lambda: self._run_engine_update(manual=True),
            )
            self.update_btn.pack(side="left", padx=(0, 8))

            self.ffmpeg_badge = ctk.CTkLabel(
                right_badges,
                text="Checking FFmpeg...",
                corner_radius=8,
                padx=10,
                pady=4,
                font=ctk.CTkFont(size=11, weight="bold"),
            )
            self.ffmpeg_badge.pack(side="left")

            self.tabs = ctk.CTkTabview(self, segmented_button_selected_color="#2563EB")
            self.tabs.grid(row=1, column=0, padx=18, pady=(0, 14), sticky="nsew")

            self.tab_download = self.tabs.add("Download")
            self.tab_queue_frame = self.tabs.add("Queue")
            self.tab_history_frame = self.tabs.add("History")

            self._build_download_tab()
            self.queue_tab = QueueTab(
                self.tab_queue_frame,
                self._queue_manager,
                build_template_request=lambda: self._build_request_from_ui("https://example.com"),
                can_start_queue=lambda: not self._busy,
                log_fn=self._log,
                status_fn=lambda msg: self.status_label.configure(text=msg),
            )
            self.history_tab = HistoryTab(
                self.tab_history_frame,
                history_store,
                on_reuse_url=self._load_url_from_history,
                log_fn=self._log,
            )

        def _build_download_tab(self) -> None:
            tab = self.tab_download
            tab.grid_columnconfigure(0, weight=1)
            tab.grid_rowconfigure(4, weight=1)

            # URL Input Row
            url_frame = ctk.CTkFrame(tab)
            url_frame.grid(row=0, column=0, padx=6, pady=(6, 6), sticky="ew")
            url_frame.grid_columnconfigure(0, weight=1)

            self.url_entry = ctk.CTkEntry(
                url_frame,
                placeholder_text="Paste any video, Spotify track/playlist, YouTube playlist, or Instagram URL...",
                height=40,
                font=ctk.CTkFont(size=13),
            )
            self.url_entry.grid(row=0, column=0, padx=(12, 6), pady=10, sticky="ew")
            self.url_entry.bind("<KeyRelease>", lambda _e: self._on_url_changed(auto_inspect=False))
            self.url_entry.bind(
                "<<Paste>>",
                lambda _e: self.after(60, lambda: self._on_url_changed(auto_inspect=True)),
            )
            self.url_entry.bind("<Return>", lambda _e: self._on_inspect())

            ctk.CTkButton(
                url_frame,
                text="Paste",
                width=68,
                height=40,
                fg_color="#334155",
                hover_color="#475569",
                command=self._paste_url,
            ).grid(row=0, column=1, padx=4, pady=10)

            self.inspect_btn = ctk.CTkButton(
                url_frame,
                text="Inspect & Size",
                width=116,
                height=40,
                fg_color="#0F766E",
                hover_color="#115E59",
                command=self._on_inspect,
            )
            self.inspect_btn.grid(row=0, column=2, padx=(4, 12), pady=10)

            # Preview & Live Estimated Size Card
            preview = ctk.CTkFrame(tab)
            preview.grid(row=1, column=0, padx=6, pady=4, sticky="ew")
            preview.grid_columnconfigure(0, weight=1)

            self.preview_title = ctk.CTkLabel(
                preview,
                text="Paste a link — OmniDL will automatically inspect quality & estimated file size.",
                font=ctk.CTkFont(size=13, weight="bold"),
                anchor="w",
                justify="left",
            )
            self.preview_title.grid(row=0, column=0, padx=14, pady=(10, 2), sticky="ew")

            self.preview_meta = ctk.CTkLabel(
                preview,
                text="Platform: —  |  Duration: —  |  Resolutions: —",
                font=ctk.CTkFont(size=12),
                text_color="#9AA4B2",
                anchor="w",
            )
            self.preview_meta.grid(row=1, column=0, padx=14, pady=(0, 10), sticky="ew")

            self.size_pill = ctk.CTkLabel(
                preview,
                text="Est. Size: —",
                corner_radius=8,
                fg_color="#1E293B",
                text_color="#38BDF8",
                padx=12,
                pady=6,
                font=ctk.CTkFont(size=12, weight="bold"),
            )
            self.size_pill.grid(row=0, column=1, rowspan=2, padx=14, pady=10, sticky="e")

            # Options Card
            opts = ctk.CTkFrame(tab)
            opts.grid(row=2, column=0, padx=6, pady=6, sticky="ew")
            opts.grid_columnconfigure((0, 1, 2), weight=1)

            ctk.CTkLabel(opts, text="Download Mode", font=ctk.CTkFont(weight="bold")).grid(
                row=0, column=0, padx=14, pady=(10, 4), sticky="w"
            )
            self.mode_var = ctk.StringVar(
                value="Video" if cfg.default_mode == "video" else "Audio Only"
            )
            self.mode_switch = ctk.CTkSegmentedButton(
                opts,
                values=["Video", "Audio Only"],
                variable=self.mode_var,
                command=self._on_mode_change,
            )
            self.mode_switch.grid(row=1, column=0, padx=14, pady=(0, 8), sticky="ew")

            self.param1_label = ctk.CTkLabel(
                opts, text="Max Video Quality", font=ctk.CTkFont(weight="bold")
            )
            self.param1_label.grid(row=0, column=1, padx=10, pady=(10, 4), sticky="w")
            self.quality_menu = ctk.CTkOptionMenu(
                opts,
                values=["best", "2160p", "1440p", "1080p", "720p", "480p", "360p"],
                command=lambda _v: self._update_size_estimate(),
            )
            self.quality_menu.set(cfg.default_quality)
            self.quality_menu.grid(row=1, column=1, padx=10, pady=(0, 8), sticky="ew")

            self.audio_fmt_menu = ctk.CTkOptionMenu(
                opts,
                values=["mp3", "m4a", "opus", "flac", "wav", "best"],
                command=lambda _v: self._update_size_estimate(),
            )
            self.audio_fmt_menu.set(cfg.default_audio_format)

            self.param2_label = ctk.CTkLabel(
                opts, text="Browser Cookies (Auth)", font=ctk.CTkFont(weight="bold")
            )
            self.param2_label.grid(row=0, column=2, padx=14, pady=(10, 4), sticky="w")
            self.cookies_menu = ctk.CTkOptionMenu(
                opts,
                values=["None", "cookies.txt file...", "firefox", "edge", "chrome", "brave", "opera"],
                command=self._on_cookies_change,
            )
            self.cookies_menu.set(cfg.cookies_from_browser or "None")
            self.cookies_menu.grid(row=1, column=2, padx=14, pady=(0, 8), sticky="ew")

            # Checkboxes / Bitrate row
            checks = ctk.CTkFrame(opts, fg_color="transparent")
            checks.grid(row=2, column=0, columnspan=3, padx=14, pady=(2, 8), sticky="ew")

            self.compat_var = ctk.BooleanVar(value=cfg.compat_mp4)
            self.compat_chk = ctk.CTkCheckBox(
                checks,
                text="MP4 Compatible (H.264/AAC)",
                variable=self.compat_var,
                command=self._update_size_estimate,
            )
            self.compat_chk.pack(side="left", padx=(0, 14))

            self.subs_var = ctk.BooleanVar(value=False)
            self.subs_chk = ctk.CTkCheckBox(checks, text="Embed Subtitles", variable=self.subs_var)
            self.subs_chk.pack(side="left", padx=(0, 14))

            self.bitrate_menu = ctk.CTkOptionMenu(
                checks,
                width=120,
                values=["320 kbps", "256 kbps", "192 kbps", "128 kbps", "Best VBR"],
                command=lambda _v: self._update_size_estimate(),
            )
            default_br = (
                "Best VBR"
                if cfg.default_audio_bitrate == "0"
                else f"{cfg.default_audio_bitrate} kbps"
            )
            self.bitrate_menu.set(
                default_br
                if default_br in ("320 kbps", "256 kbps", "192 kbps", "128 kbps", "Best VBR")
                else "192 kbps"
            )

            self.playlist_var = ctk.BooleanVar(value=False)
            self.playlist_chk = ctk.CTkCheckBox(
                checks,
                text="Playlist Mode",
                variable=self.playlist_var,
                command=self._on_playlist_toggle,
            )
            self.playlist_chk.pack(side="left", padx=(0, 14))

            self.clip_enabled_var = ctk.BooleanVar(value=False)
            self.clip_chk = ctk.CTkCheckBox(
                checks,
                text="Clip Section",
                variable=self.clip_enabled_var,
                command=self._on_clip_toggle,
            )
            self.clip_chk.pack(side="right")

            # Modular expandable panels
            self.playlist_panel = PlaylistPanel(
                opts,
                on_change=self._update_size_estimate,
                on_load_videos=self._on_inspect,
            )
            self.clip_panel = ClipPanel(opts, on_change=self._update_size_estimate)

            # Output folder row (read-only: changed only via Browse)
            out_row = ctk.CTkFrame(opts, fg_color="transparent")
            out_row.grid(row=5, column=0, columnspan=3, padx=14, pady=(2, 10), sticky="ew")
            out_row.grid_columnconfigure(1, weight=1)

            ctk.CTkLabel(out_row, text="Save To:", font=ctk.CTkFont(weight="bold")).grid(
                row=0, column=0, padx=(0, 8)
            )
            self.output_entry = ctk.CTkEntry(out_row)
            self._set_output_entry(str(cfg.output_path))
            self.output_entry.grid(row=0, column=1, padx=(0, 8), sticky="ew")

            ctk.CTkButton(out_row, text="Browse", width=78, command=self._browse_folder).grid(
                row=0, column=2, padx=(0, 6)
            )
            ctk.CTkButton(
                out_row,
                text="Open Folder",
                width=95,
                fg_color="#334155",
                hover_color="#475569",
                command=lambda: open_path(Path(self.output_entry.get()).expanduser(), is_folder=True),
            ).grid(row=0, column=3, padx=(0, 8))

            self.by_platform_var = ctk.BooleanVar(value=cfg.organize_by_platform)
            self.by_platform_chk = ctk.CTkCheckBox(
                out_row,
                text="By Platform",
                variable=self.by_platform_var,
                width=96,
            )
            self.by_platform_chk.grid(row=0, column=4)

            self.delete_cookies_var = ctk.BooleanVar(value=False)
            self.delete_cookies_chk = ctk.CTkCheckBox(
                opts,
                text="Auto-delete cookies.txt after download (recommended for security)",
                variable=self.delete_cookies_var,
                text_color="#FCD34D",
            )

            # Action buttons & Progress
            action = ctk.CTkFrame(tab, fg_color="transparent")
            action.grid(row=3, column=0, padx=6, pady=4, sticky="ew")
            action.grid_columnconfigure(0, weight=1)

            btn_row = ctk.CTkFrame(action, fg_color="transparent")
            btn_row.grid(row=0, column=0, sticky="ew", pady=(0, 6))
            btn_row.grid_columnconfigure(0, weight=1)

            self.download_btn = ctk.CTkButton(
                btn_row,
                text="Download Now",
                height=42,
                font=ctk.CTkFont(size=14, weight="bold"),
                command=self._on_download,
            )
            self.download_btn.grid(row=0, column=0, padx=(0, 8), sticky="ew")

            self.add_queue_btn = ctk.CTkButton(
                btn_row,
                text="+ Add to Queue",
                width=145,
                height=42,
                font=ctk.CTkFont(size=13, weight="bold"),
                fg_color="#0F766E",
                hover_color="#115E59",
                command=self._on_add_current_to_queue,
            )
            self.add_queue_btn.grid(row=0, column=1, padx=(0, 8))

            self.cancel_btn = ctk.CTkButton(
                btn_row,
                text="Cancel",
                width=100,
                height=42,
                fg_color="#991B1B",
                hover_color="#7F1D1D",
                state="disabled",
                command=self._on_cancel,
            )
            self.cancel_btn.grid(row=0, column=2)

            self.progress_bar = ctk.CTkProgressBar(action, height=13)
            self.progress_bar.set(0)
            self.progress_bar.grid(row=1, column=0, sticky="ew")

            self.status_label = ctk.CTkLabel(
                action,
                text="Ready",
                font=ctk.CTkFont(size=12),
                text_color="#9AA4B2",
                anchor="w",
            )
            self.status_label.grid(row=2, column=0, pady=(4, 0), sticky="w")

            self.log_box = ctk.CTkTextbox(tab, height=115, font=ctk.CTkFont(family="Consolas", size=12))
            self.log_box.grid(row=4, column=0, padx=6, pady=(4, 6), sticky="nsew")
            self.log_box.configure(state="disabled")

            self._on_mode_change(self.mode_var.get())

        # ------------------------------------------------------------------
        # Helpers & State Management
        # ------------------------------------------------------------------
        def _refresh_ffmpeg_badge(self) -> None:
            info = resolve_and_expose_ffmpeg(cfg.ffmpeg_location, auto_fetch=False)
            if info.available:
                self.ffmpeg_badge.configure(text=f"FFmpeg Ready ({info.source})", fg_color="#166534")
            else:
                self.ffmpeg_badge.configure(text="FFmpeg: Auto-Fetch", fg_color="#854D0E")

        def _log(self, text: str) -> None:
            self.log_box.configure(state="normal")
            self.log_box.insert("end", text + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        def _set_output_entry(self, path_str: str) -> None:
            self.output_entry.configure(state="normal")
            self.output_entry.delete(0, "end")
            self.output_entry.insert(0, path_str)
            self.output_entry.configure(state="readonly")

        def _browse_folder(self) -> None:
            chosen = filedialog.askdirectory(initialdir=self.output_entry.get())
            if chosen:
                self._set_output_entry(chosen)
                cfg.output_dir = chosen
                save_config(cfg)

        def _on_cookies_change(self, value: str) -> None:
            if value == "cookies.txt file...":
                chosen = filedialog.askopenfilename(
                    title="Select Netscape cookies.txt file",
                    filetypes=[("Cookies text file", "*.txt"), ("All files", "*.*")],
                )
                if chosen:
                    self._cookies_file = Path(chosen)
                    self.delete_cookies_chk.grid(
                        row=6, column=0, columnspan=3, padx=14, pady=(0, 8), sticky="w"
                    )
                    self._log(f"[Cookies] Using file: {self._cookies_file}")
                else:
                    self._cookies_file = None
                    self.delete_cookies_var.set(False)
                    self.delete_cookies_chk.grid_forget()
                    self.cookies_menu.set("None")
            else:
                self._cookies_file = None
                self.delete_cookies_var.set(False)
                self.delete_cookies_chk.grid_forget()

        def _get_cookie_args(self) -> tuple[str | None, Path | None]:
            choice = self.cookies_menu.get()
            if choice == "cookies.txt file..." and self._cookies_file is not None:
                return None, self._cookies_file
            if choice in ("None", "cookies.txt file..."):
                return None, None
            return choice, None

        def _on_mode_change(self, value: str) -> None:
            if value == "Audio Only":
                self.param1_label.configure(text="Audio Format")
                self.quality_menu.grid_forget()
                self.audio_fmt_menu.grid(row=1, column=1, padx=10, pady=(0, 8), sticky="ew")
                self.compat_chk.pack_forget()
                self.subs_chk.pack_forget()
                self.bitrate_menu.pack(side="left", padx=(0, 14), before=self.playlist_chk)
            else:
                self.param1_label.configure(text="Max Video Quality")
                self.audio_fmt_menu.grid_forget()
                self.quality_menu.grid(row=1, column=1, padx=10, pady=(0, 8), sticky="ew")
                self.bitrate_menu.pack_forget()
                self.compat_chk.pack(side="left", padx=(0, 14), before=self.playlist_chk)
                self.subs_chk.pack(side="left", padx=(0, 14), before=self.playlist_chk)
            self._update_size_estimate()

        def _current_bitrate_value(self) -> str:
            br_label = self.bitrate_menu.get()
            return "0" if br_label == "Best VBR" else br_label.split()[0]

        def _paste_url(self) -> None:
            with contextlib.suppress(Exception):
                clip = self.clipboard_get().strip()
                if not clip:
                    return
                self._last_auto_url = ""
                self.url_entry.delete(0, "end")
                self.url_entry.insert(0, clip)
                self._on_url_changed(auto_inspect=True)

        def _schedule_auto_inspect(self, expected_url: str) -> None:
            if self._auto_inspect_job is not None:
                with contextlib.suppress(Exception):
                    self.after_cancel(self._auto_inspect_job)
                self._auto_inspect_job = None

            def _fire() -> None:
                self._auto_inspect_job = None
                current = self.url_entry.get().strip()
                if current == expected_url and not self._busy:
                    self._on_inspect()

            self._auto_inspect_job = self.after(120, _fire)

        def _on_url_changed(self, *, auto_inspect: bool = False) -> None:
            url = self.url_entry.get().strip()
            if not url or "." not in url or " " in url:
                return
            is_new = url != self._last_auto_url
            if not is_new and not auto_inspect:
                return
            self._last_auto_url = url
            self._last_probed_info = None
            self._probe_cache.clear()
            self.playlist_panel.reset()
            self.size_pill.configure(
                text="Inspecting..." if auto_inspect else "Est. Size: Click Inspect"
            )

            suggested = suggest_download_mode(url)
            target_label = "Audio Only" if suggested == DownloadMode.AUDIO else "Video"
            if self.mode_var.get() != target_label:
                self.mode_var.set(target_label)
                self._on_mode_change(target_label)
                self.status_label.configure(
                    text=f"Auto-selected {target_label} ({detect_platform(url)})"
                )

            is_pure_pl, is_vid_in_pl = has_playlist_context(url)
            if is_pure_pl:
                if not self.playlist_var.get():
                    self.playlist_var.set(True)
                    self._on_playlist_toggle(auto_probe=False)
            elif is_vid_in_pl and not self.playlist_var.get():
                self.status_label.configure(
                    text="Playlist detected in link — check 'Playlist Mode' to pick items or download all."
                )

            if auto_inspect:
                self._schedule_auto_inspect(url)

        def _on_playlist_toggle(self, *, auto_probe: bool = True) -> None:
            url = self.url_entry.get().strip()
            if self.playlist_var.get():
                if self.clip_enabled_var.get():
                    self.clip_enabled_var.set(False)
                    self.clip_panel.grid_forget()
                self.playlist_panel.grid(row=3, column=0, columnspan=3, padx=14, pady=(0, 8), sticky="ew")
                self.playlist_panel.set_mode(self.playlist_panel.mode_var.get())
                cached_pl = self._probe_cache.get((url, True))
                if cached_pl is not None:
                    self._show_preview(cached_pl, from_cache=True)
                    return
                if auto_probe and url and "." in url and not self._busy:
                    self._on_inspect()
            else:
                self.playlist_panel.grid_forget()
                cached_single = self._probe_cache.get((url, False))
                if cached_single is not None:
                    self._show_preview(cached_single, from_cache=True)
                    return
                if auto_probe and url and "." in url and not self._busy:
                    self._on_inspect()
                    return
            self._update_size_estimate()

        def _on_clip_toggle(self) -> None:
            if self.clip_enabled_var.get():
                if self.playlist_var.get():
                    self.playlist_var.set(False)
                    self.playlist_panel.grid_forget()
                self.clip_panel.grid(row=4, column=0, columnspan=3, padx=14, pady=(0, 8), sticky="ew")
                self.clip_panel.sync_widgets()
            else:
                self.clip_panel.grid_forget()
            self._update_size_estimate()

        def _build_request_from_ui(self, url: str) -> DownloadRequest:
            clip_obj = self.clip_panel.get_clip_range() if self.clip_enabled_var.get() else None
            playlist_items = (
                self.playlist_panel.get_playlist_items(sync_entries=True)
                if self.playlist_var.get()
                else None
            )
            if playlist_items:
                parse_playlist_items(playlist_items)

            cookies_browser, cookies_file = self._get_cookie_args()
            is_audio = self.mode_var.get() == "Audio Only"
            audio_bitrate = self._current_bitrate_value()

            cfg.output_dir = self.output_entry.get().strip() or cfg.output_dir
            cfg.organize_by_platform = self.by_platform_var.get()
            cfg.default_mode = DownloadMode.AUDIO.value if is_audio else DownloadMode.VIDEO.value
            cfg.default_quality = self.quality_menu.get()
            cfg.default_audio_format = self.audio_fmt_menu.get()
            cfg.default_audio_bitrate = audio_bitrate
            cfg.compat_mp4 = self.compat_var.get()
            if cookies_browser:
                cfg.cookies_from_browser = cookies_browser
            with contextlib.suppress(Exception):
                save_config(cfg)

            return DownloadRequest(
                url=url,
                mode=DownloadMode.AUDIO if is_audio else DownloadMode.VIDEO,
                quality=VideoQuality.parse(self.quality_menu.get()),
                audio_format=AudioFormat.parse(self.audio_fmt_menu.get()),
                audio_bitrate=audio_bitrate,
                compat_mp4=self.compat_var.get(),
                output_dir=Path(self.output_entry.get()).expanduser(),
                organize_by_platform=self.by_platform_var.get(),
                allow_playlist=self.playlist_var.get(),
                playlist_items=playlist_items,
                playlist_subfolder=self.playlist_panel.save_in_subfolder,
                subtitles=self.subs_var.get(),
                subtitle_langs=list(cfg.default_subtitle_langs),
                clip=clip_obj,
                cookies_from_browser=cookies_browser,
                cookies_file=cookies_file,
                auto_delete_cookies_file=(
                    self.delete_cookies_var.get() if cookies_file is not None else False
                ),
                proxy=cfg.default_proxy,
                rate_limit=cfg.default_rate_limit,
                ffmpeg_location=cfg.ffmpeg_location,
            )

        # ------------------------------------------------------------------
        # Engine Auto-Updater
        # ------------------------------------------------------------------
        def _run_engine_update(self, *, manual: bool) -> None:
            if self._updating_engine:
                return
            self._updating_engine = True
            self.update_btn.configure(state="disabled", text="Checking...")
            if manual:
                self._log("[Update] Checking PyPI for latest yt-dlp engine...")
                self.status_label.configure(text="Checking for engine updates...")

            def _on_status(msg: str) -> None:
                self.after(0, lambda m=msg: self.status_label.configure(text=m))

            def _worker() -> None:
                res = install_update(on_status=_on_status)
                app_chk: AppUpdateCheckResult | None = None
                if manual or cfg.check_app_updates:
                    app_chk = check_for_app_update(__version__)
                    cfg.last_app_update_check_ts = time.time()
                cfg.last_update_check_ts = time.time()
                with contextlib.suppress(Exception):
                    save_config(cfg)
                self.after(
                    0,
                    lambda r=res, a=app_chk: self._on_update_done(r, app_check=a, manual=manual),
                )

            threading.Thread(target=_worker, daemon=True).start()

        def _on_update_done(
            self,
            res: UpdateInstallResult,
            *,
            app_check: AppUpdateCheckResult | None = None,
            manual: bool,
        ) -> None:
            self._updating_engine = False
            self.update_btn.configure(state="normal", text="Check Updates")
            self.subtitle_label.configure(
                text=f"Video, Audio, Spotify & IG Photos  •  1,800+ Sites  •  yt-dlp v{get_active_ytdlp_version()}"
            )
            app_update_note = ""
            if app_check is not None and not app_check.error and app_check.update_available:
                app_update_note = (
                    f"New OmniDL v{app_check.latest_version} available on GitHub: {app_check.release_url}"
                )
                self._log(f"[App Update] {app_update_note}")

            if res.updated:
                self._log(f"[Update] {res.message}")
                self.status_label.configure(text=app_update_note or res.message)
                self.update_btn.configure(fg_color="#166534", hover_color="#15803D", text="Updated ✓")
                self.after(
                    4000,
                    lambda: self.update_btn.configure(
                        fg_color="#1D4ED8", hover_color="#1E40AF", text="Check Updates"
                    ),
                )
            elif app_update_note:
                self.status_label.configure(text=app_update_note)
                self.update_btn.configure(fg_color="#B45309", hover_color="#92400E", text="App Update!")
            elif res.success:
                if manual:
                    self._log(f"[Update] {res.message}")
                    self.status_label.configure(text=res.message)
                    self.update_btn.configure(fg_color="#166534", text="Up to Date ✓")
                    self.after(
                        3000,
                        lambda: self.update_btn.configure(fg_color="#1D4ED8", text="Check Updates"),
                    )
            elif manual:
                self._log(f"[Update Error] {res.message}")
                self.status_label.configure(text=res.message)

        # ------------------------------------------------------------------
        # Inspect & Live Size Estimation
        # ------------------------------------------------------------------
        def _update_size_estimate(self) -> None:
            info = self._last_probed_info
            if info is None:
                return
            clip_obj = (
                self.clip_panel.get_clip_range(sync_entries=False)
                if self.clip_enabled_var.get()
                else None
            )
            pl_items: str | None = None
            if self.playlist_var.get():
                with contextlib.suppress(ValueError):
                    pl_items = self.playlist_panel.get_playlist_items(sync_entries=False)

            is_audio = self.mode_var.get() == "Audio Only"
            est = estimate_download_size(
                info,
                mode=DownloadMode.AUDIO if is_audio else DownloadMode.VIDEO,
                quality=VideoQuality.parse(self.quality_menu.get()),
                compat_mp4=self.compat_var.get(),
                audio_format=AudioFormat.parse(self.audio_fmt_menu.get()),
                audio_bitrate=self._current_bitrate_value(),
                clip=clip_obj,
                playlist_items=pl_items,
            )
            self.size_pill.configure(text=f"Est. Size: {est.label}\n({est.detail})")

        def _set_busy(self, busy: bool) -> None:
            self._busy = busy
            self.download_btn.configure(state="disabled" if busy else "normal")
            self.inspect_btn.configure(state="disabled" if busy else "normal")
            self.cancel_btn.configure(state="normal" if busy else "disabled")

        def _on_inspect(self) -> None:
            url = self.url_entry.get().strip()
            if not url or self._busy:
                return
            self._set_busy(True)
            self.status_label.configure(text=f"Inspecting {detect_platform(url)}...")
            self.size_pill.configure(text="Calculating size...")
            cookies_browser, cookies_file = self._get_cookie_args()
            allow_pl = self.playlist_var.get()

            def _worker() -> None:
                try:
                    info = engine.probe(
                        url,
                        cookies_from_browser=cookies_browser,
                        cookies_file=cookies_file,
                        allow_playlist=allow_pl,
                    )
                    self._probe_cache[(url, allow_pl)] = info
                    self.after(0, lambda i=info: self._show_preview(i))
                except Exception as exc:
                    self.after(0, lambda err=exc: self._on_inspect_error(err))
                finally:
                    self.after(0, lambda: self._set_busy(False))

            threading.Thread(target=_worker, daemon=True).start()

        def _show_preview(self, info: MediaInfo, *, from_cache: bool = False) -> None:
            self._last_probed_info = info
            if info.duration_seconds and not info.is_playlist:
                self.clip_panel.configure_bounds(info.duration_seconds)
            suggested = suggest_download_mode(info.url)
            if suggested == DownloadMode.AUDIO and self.mode_var.get() != "Audio Only":
                self.mode_var.set("Audio Only")
                self._on_mode_change("Audio Only")
            if info.is_playlist:
                if not self.playlist_var.get():
                    self.playlist_var.set(True)
                    self._on_playlist_toggle(auto_probe=False)
                self.playlist_panel.populate(
                    info.title,
                    info.playlist_count,
                    info.playlist_entries,
                    from_cache=from_cache,
                )
            self.preview_title.configure(text=info.title)
            res_str = ", ".join(f"{h}p" for h in info.video_heights[:6]) or (
                "Audio (YouTube Music match)" if info.platform == "Spotify" else "Standard"
            )
            pl_note = f"  |  Playlist: {info.playlist_count} items" if info.is_playlist else ""
            self.preview_meta.configure(
                text=f"Platform: {info.platform}  |  Duration: {fmt_duration(info.duration_seconds)}  |  Resolutions: {res_str}{pl_note}"
            )
            self._update_size_estimate()
            if not from_cache:
                self.status_label.configure(
                    text="Inspection complete. Change quality/format to see updated size."
                )
                self._log(f"[Inspect] {info.platform} — {info.title} ({res_str})")

        def _on_inspect_error(self, exc: Exception) -> None:
            self._last_probed_info = None
            self.size_pill.configure(text="Est. Size: Unavailable")
            self.status_label.configure(text=f"Inspect failed: {exc}")
            self._log(f"[Inspect Error] {exc}")

        # ------------------------------------------------------------------
        # Single Download & Queue Bridge (with mutual concurrency guard)
        # ------------------------------------------------------------------
        def _on_download(self) -> None:
            url = self.url_entry.get().strip()
            if not url or self._busy:
                return
            if self._queue_manager.is_running:
                msg = "Queue is currently running. Click '+ Add to Queue' or stop the queue first."
                self.status_label.configure(text=msg)
                self._log(f"[Busy] {msg}")
                return
            try:
                req = self._build_request_from_ui(url)
            except ValueError as exc:
                self._log(f"[Error] {exc}")
                self.status_label.configure(text=str(exc))
                return

            self._cancel_event = threading.Event()
            self._set_busy(True)
            self.progress_bar.set(0)
            self.status_label.configure(text="Starting download...")
            self._log(f"[Start] ({req.mode.value}) {url}")

            def _on_progress(ev: ProgressEvent) -> None:
                self.after(0, lambda e=ev: self._update_progress(e))

            def _worker() -> None:
                res = engine.download(req, on_progress=_on_progress, cancel_event=self._cancel_event)
                self.after(0, lambda r=res: self._on_download_done(r))

            threading.Thread(target=_worker, daemon=True).start()

        def _update_progress(self, ev: ProgressEvent) -> None:
            if ev.percent is not None:
                self.progress_bar.set(max(0.0, min(1.0, ev.percent / 100.0)))
            speed = fmt_speed(ev.speed_bytes_per_sec)
            eta = f"ETA {int(ev.eta_seconds)}s" if ev.eta_seconds is not None else ""
            pct = f"{ev.percent:.1f}%" if ev.percent is not None else ""
            parts = [p for p in (ev.filename or ev.message, pct, speed, eta) if p]
            self.status_label.configure(text="  •  ".join(parts))

        def _on_download_done(self, res: DownloadResult) -> None:
            self._set_busy(False)
            if self._cookies_file is not None and not self._cookies_file.exists():
                self._cookies_file = None
                self.delete_cookies_var.set(False)
                self.delete_cookies_chk.grid_forget()
                self.cookies_menu.set("None")
                self._log("[Security] Exported cookies.txt was automatically deleted after download.")
            self._refresh_ffmpeg_badge()
            self.history_tab.refresh()
            if res.success:
                self.progress_bar.set(1.0)
                count_note = f" ({len(res.output_files)} files)" if len(res.output_files) > 1 else ""
                self.status_label.configure(
                    text=f"Done{count_note} in {res.elapsed_seconds:.1f}s: {res.title or res.url}"
                )
                for p in res.output_files[:10]:
                    self._log(f"[Saved] {p}")
                if len(res.output_files) > 10:
                    self._log(f"[Saved] ... and {len(res.output_files) - 10} more file(s).")
                if not res.output_files:
                    self._log(f"[Done] {res.title or res.url}")
            elif res.error_category == "cancelled":
                self.progress_bar.set(0)
                self.status_label.configure(text="Download cancelled (partial files cleaned up).")
                self._log("[Cancelled] Download stopped and partial files removed.")
            else:
                self.progress_bar.set(0)
                self.status_label.configure(text=f"Failed: {res.error_message}")
                self._log(f"[Failed] {res.error_message}")
                if res.suggestion:
                    self._log(f"[Tip] {res.suggestion}")

        def _on_cancel(self) -> None:
            if self._cancel_event is not None:
                self._cancel_event.set()
                self.status_label.configure(text="Cancelling...")
                self._log("[Cancel] Stopping download...")

        def _on_add_current_to_queue(self) -> None:
            url = self.url_entry.get().strip()
            if not url:
                return
            try:
                req = self._build_request_from_ui(url)
                title = (
                    self._last_probed_info.title
                    if self._last_probed_info and self._last_probed_info.url == req.url
                    else ""
                )
                item = self._queue_manager.add(url, req, title=title)
                self._log(f"[Queue] Added ({item.platform}): {item.display_title}")
                self.status_label.configure(
                    text=f"Added to queue ({self._queue_manager.pending_count} pending)."
                )
                self.url_entry.delete(0, "end")
                self._last_probed_info = None
                self._probe_cache.clear()
                self.size_pill.configure(text="Est. Size: —")
            except Exception as exc:
                self._log(f"[Queue Error] {exc}")
                self.status_label.configure(text=str(exc))

        def _on_queue_item_finished(self, item: QueueItem, res: DownloadResult) -> None:
            if res.success:
                self._log(f"[Queue Done] {item.display_title}")
            else:
                self._log(f"[Queue Failed] {item.url}: {res.error_message}")
            self.history_tab.refresh()

        def _on_queue_idle(self) -> None:
            self._log("[Queue] Queue finished.")
            self.history_tab.refresh()

        def _refresh_queue_ui(self) -> None:
            if hasattr(self, "queue_tab"):
                self.queue_tab.refresh()

        def _load_url_from_history(self, url: str) -> None:
            self._last_auto_url = ""
            self.url_entry.delete(0, "end")
            self.url_entry.insert(0, url)
            self.tabs.set("Download")
            self._on_url_changed(auto_inspect=True)

        def _on_close(self) -> None:
            if self._closing:
                return
            active_single = self._busy
            active_queue = self._queue_manager.is_running
            if active_single or active_queue:
                confirmed = messagebox.askyesno(
                    "Download in Progress",
                    "A download is currently running.\n\n"
                    "Stop the active download, clean up partial files, and exit OmniDL?",
                )
                if not confirmed:
                    return
                self._closing = True
                if self._cancel_event is not None:
                    self._cancel_event.set()
                if active_queue:
                    self._queue_manager.cancel_current(stop_queue=True)
                self.status_label.configure(text="Stopping active download before closing...")
                self.after(350, self.destroy)
                return
            self._closing = True
            self.destroy()

    app = OmniDLApp()
    app.mainloop()
