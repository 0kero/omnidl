"""Queue Tab controller for OmniDL Desktop GUI."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import customtkinter as ctk

from ..models import DownloadMode, DownloadRequest, ProgressEvent
from ..queue_manager import QueueItem, QueueManager


class QueueTab:
    """Encapsulates the multi-link sequential download Queue tab UI."""

    def __init__(
        self,
        parent: Any,
        queue_manager: QueueManager,
        *,
        build_template_request: Callable[[], DownloadRequest],
        can_start_queue: Callable[[], bool],
        log_fn: Callable[[str], None],
        status_fn: Callable[[str], None],
    ) -> None:
        self._tab = parent
        self._qm = queue_manager
        self._build_template = build_template_request
        self._can_start = can_start_queue
        self._log = log_fn
        self._status = status_fn
        self._progress_labels: dict[str, ctk.CTkLabel] = {}

        self._build()

    def _build(self) -> None:
        tab = self._tab
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(2, weight=1)

        bulk = ctk.CTkFrame(tab)
        bulk.grid(row=0, column=0, padx=6, pady=6, sticky="ew")
        bulk.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            bulk,
            text="Bulk Add Links (one URL per line — uses your current Download tab quality/mode settings):",
            font=ctk.CTkFont(size=12, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, columnspan=2, padx=12, pady=(8, 4), sticky="w")

        self.queue_input = ctk.CTkTextbox(bulk, height=74, font=ctk.CTkFont(size=12))
        self.queue_input.grid(row=1, column=0, padx=(12, 8), pady=(0, 10), sticky="ew")

        ctk.CTkButton(
            bulk,
            text="+ Add Links",
            width=120,
            height=74,
            fg_color="#0F766E",
            hover_color="#115E59",
            font=ctk.CTkFont(weight="bold"),
            command=self._on_add_bulk,
        ).grid(row=1, column=1, padx=(0, 12), pady=(0, 10))

        ctrl = ctk.CTkFrame(tab, fg_color="transparent")
        ctrl.grid(row=1, column=0, padx=6, pady=4, sticky="ew")

        self.start_btn = ctk.CTkButton(
            ctrl,
            text="Start Queue",
            width=125,
            font=ctk.CTkFont(weight="bold"),
            command=self._on_start,
        )
        self.start_btn.pack(side="left", padx=(0, 8))

        self.stop_btn = ctk.CTkButton(
            ctrl,
            text="Stop Queue",
            width=105,
            fg_color="#991B1B",
            hover_color="#7F1D1D",
            state="disabled",
            command=lambda: self._qm.cancel_current(stop_queue=True),
        )
        self.stop_btn.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            ctrl,
            text="Retry Failed",
            width=105,
            fg_color="#334155",
            hover_color="#475569",
            command=self._on_retry_failed,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            ctrl,
            text="Clear Finished",
            width=115,
            fg_color="#334155",
            hover_color="#475569",
            command=lambda: self._qm.clear_finished(),
        ).pack(side="left")

        self.summary_label = ctk.CTkLabel(
            ctrl,
            text="Queue empty",
            text_color="#9AA4B2",
            font=ctk.CTkFont(size=12),
        )
        self.summary_label.pack(side="right", padx=6)

        self.scroll = ctk.CTkScrollableFrame(tab)
        self.scroll.grid(row=2, column=0, padx=6, pady=(4, 6), sticky="nsew")
        self.scroll.grid_columnconfigure(0, weight=1)

    def _on_add_bulk(self) -> None:
        raw = self.queue_input.get("1.0", "end").strip()
        if not raw:
            return
        try:
            template = self._build_template()
        except ValueError as exc:
            self._log(f"[Queue Error] {exc}")
            return
        added, rejected = self._qm.add_many(raw.splitlines(), template)
        if added:
            self.queue_input.delete("1.0", "end")
            self._log(f"[Queue] Added {len(added)} link(s) to queue.")
        for bad_url, reason in rejected:
            self._log(f"[Queue Skipped] {bad_url}: {reason}")

    def _on_start(self) -> None:
        if not self._can_start():
            msg = "Wait for the active single download to finish or cancel it before starting Queue."
            self._status(msg)
            self._log(f"[Queue] {msg}")
            return
        if self._qm.start():
            self._log("[Queue] Started sequential download queue.")

    def _on_retry_failed(self) -> None:
        count = self._qm.retry_failed()
        if count:
            self._log(f"[Queue] Re-queued {count} failed/cancelled item(s).")

    def update_item_progress(self, item: QueueItem, ev: ProgressEvent) -> None:
        lbl = self._progress_labels.get(item.item_id)
        if lbl is not None and lbl.winfo_exists():
            pct = f"{ev.percent:.0f}%" if ev.percent is not None else "..."
            lbl.configure(text=f"Running {pct}")

    def refresh(self) -> None:
        items = self._qm.items()
        running = self._qm.is_running
        pending = self._qm.pending_count

        self.start_btn.configure(state="disabled" if (running or pending == 0) else "normal")
        self.stop_btn.configure(state="normal" if running else "disabled")
        self.summary_label.configure(
            text=f"{len(items)} total  •  {pending} pending"
            + ("  •  Running..." if running else "")
        )

        for child in self.scroll.winfo_children():
            child.destroy()
        self._progress_labels.clear()

        if not items:
            ctk.CTkLabel(
                self.scroll,
                text="Your download queue is empty. Add links above or click '+ Add to Queue' in the Download tab.",
                text_color="#9AA4B2",
            ).grid(row=0, column=0, pady=24)
            return

        badge_colors = {
            "pending": "#475569",
            "running": "#1D4ED8",
            "completed": "#166534",
            "skipped": "#854D0E",
            "cancelled": "#854D0E",
            "failed": "#991B1B",
        }

        for row_idx, it in enumerate(items):
            card = ctk.CTkFrame(self.scroll)
            card.grid(row=row_idx, column=0, padx=4, pady=4, sticky="ew")
            card.grid_columnconfigure(0, weight=1)

            mode_desc = (
                f"Audio {it.request.audio_format.value.upper()}"
                if it.request.mode == DownloadMode.AUDIO
                else f"Video {it.request.quality.value}"
            )
            title_txt = it.display_title
            if len(title_txt) > 68:
                title_txt = title_txt[:65] + "..."

            ctk.CTkLabel(
                card,
                text=title_txt,
                font=ctk.CTkFont(size=12, weight="bold"),
                anchor="w",
            ).grid(row=0, column=0, padx=10, pady=(6, 0), sticky="ew")

            ctk.CTkLabel(
                card,
                text=f"{it.platform}  •  {mode_desc}  •  {it.progress_message[:60]}",
                font=ctk.CTkFont(size=11),
                text_color="#9AA4B2",
                anchor="w",
            ).grid(row=1, column=0, padx=10, pady=(0, 6), sticky="ew")

            status_text = (
                f"Running {it.progress_percent:.0f}%"
                if it.status == "running"
                else it.status.upper()
            )
            status_lbl = ctk.CTkLabel(
                card,
                text=status_text,
                fg_color=badge_colors.get(it.status, "#334155"),
                corner_radius=6,
                padx=8,
                pady=3,
                font=ctk.CTkFont(size=11, weight="bold"),
            )
            status_lbl.grid(row=0, column=1, rowspan=2, padx=6, pady=6)
            self._progress_labels[it.item_id] = status_lbl

            ctk.CTkButton(
                card,
                text="✕",
                width=32,
                height=28,
                fg_color="#334155",
                hover_color="#991B1B",
                state="disabled" if it.status == "running" else "normal",
                command=lambda iid=it.item_id: self._qm.remove(iid),
            ).grid(row=0, column=2, rowspan=2, padx=(0, 8), pady=6)
