"""Visual Clip Section panel (Start/End sliders, +-5s steppers, presets, live duration)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import customtkinter as ctk

from ..models import ClipRange, parse_timestamp_to_seconds
from ..url_utils import format_seconds_timestamp


class ClipPanel(ctk.CTkFrame):
    """Expandable visual clip range selector."""

    def __init__(
        self,
        master: Any,
        *,
        on_change: Callable[[], None],
    ) -> None:
        super().__init__(master, fg_color="#111827", corner_radius=8)
        self._on_change = on_change
        self._max_seconds: int = 600
        self._start_sec: int = 0
        self._end_sec: int = 30
        self._syncing: bool = False

        self.grid_columnconfigure(4, weight=1)
        self._build()

    def _build(self) -> None:
        # Row 0: Start controls
        ctk.CTkLabel(
            self, text="Start:", width=44, anchor="w", font=ctk.CTkFont(size=12, weight="bold")
        ).grid(row=0, column=0, padx=(10, 4), pady=(8, 3), sticky="w")
        ctk.CTkButton(
            self,
            text="-5s",
            width=36,
            height=26,
            fg_color="#334155",
            hover_color="#475569",
            command=lambda: self._nudge("start", -5),
        ).grid(row=0, column=1, padx=2, pady=(8, 3))
        self.start_entry = ctk.CTkEntry(self, width=68, height=26, justify="center")
        self.start_entry.insert(0, "00:00")
        self.start_entry.grid(row=0, column=2, padx=2, pady=(8, 3))
        self.start_entry.bind("<FocusOut>", lambda _e: self._apply_entries())
        self.start_entry.bind("<Return>", lambda _e: self._apply_entries())
        ctk.CTkButton(
            self,
            text="+5s",
            width=36,
            height=26,
            fg_color="#334155",
            hover_color="#475569",
            command=lambda: self._nudge("start", 5),
        ).grid(row=0, column=3, padx=(2, 8), pady=(8, 3))
        self.start_slider = ctk.CTkSlider(
            self, from_=0, to=self._max_seconds, command=self._on_start_slider
        )
        self.start_slider.set(0)
        self.start_slider.grid(row=0, column=4, padx=(0, 12), pady=(8, 3), sticky="ew")

        # Row 1: End controls
        ctk.CTkLabel(
            self, text="End:", width=44, anchor="w", font=ctk.CTkFont(size=12, weight="bold")
        ).grid(row=1, column=0, padx=(10, 4), pady=3, sticky="w")
        ctk.CTkButton(
            self,
            text="-5s",
            width=36,
            height=26,
            fg_color="#334155",
            hover_color="#475569",
            command=lambda: self._nudge("end", -5),
        ).grid(row=1, column=1, padx=2, pady=3)
        self.end_entry = ctk.CTkEntry(self, width=68, height=26, justify="center")
        self.end_entry.insert(0, "00:30")
        self.end_entry.grid(row=1, column=2, padx=2, pady=3)
        self.end_entry.bind("<FocusOut>", lambda _e: self._apply_entries())
        self.end_entry.bind("<Return>", lambda _e: self._apply_entries())
        ctk.CTkButton(
            self,
            text="+5s",
            width=36,
            height=26,
            fg_color="#334155",
            hover_color="#475569",
            command=lambda: self._nudge("end", 5),
        ).grid(row=1, column=3, padx=(2, 8), pady=3)
        self.end_slider = ctk.CTkSlider(
            self, from_=0, to=self._max_seconds, command=self._on_end_slider
        )
        self.end_slider.set(30)
        self.end_slider.grid(row=1, column=4, padx=(0, 12), pady=3, sticky="ew")

        # Row 2: Summary & 1-click presets
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=2, column=0, columnspan=5, padx=10, pady=(2, 8), sticky="ew")

        self.summary_lbl = ctk.CTkLabel(
            footer,
            text="Selected: 00:00 -> 00:30  (30s)",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#38BDF8",
        )
        self.summary_lbl.pack(side="left")

        for preset_lbl, preset_key in (
            ("Full", "full"),
            ("Last 30s", "last30"),
            ("First 1m", "first60"),
            ("First 30s", "first30"),
        ):
            ctk.CTkButton(
                footer,
                text=preset_lbl,
                width=66,
                height=24,
                font=ctk.CTkFont(size=11),
                fg_color="#1E293B",
                hover_color="#334155",
                command=lambda k=preset_key: self._set_preset(k),
            ).pack(side="right", padx=(4, 0))

    def configure_bounds(self, duration_seconds: float | None) -> None:
        self._max_seconds = (
            max(5, int(duration_seconds)) if duration_seconds and duration_seconds >= 5 else 600
        )
        self.start_slider.configure(to=self._max_seconds)
        self.end_slider.configure(to=self._max_seconds)
        if self._start_sec >= self._max_seconds:
            self._start_sec = 0
        if self._end_sec > self._max_seconds or self._end_sec <= self._start_sec:
            self._end_sec = min(self._max_seconds, max(self._start_sec + 30, 30))
        self.sync_widgets()

    def sync_widgets(self) -> None:
        self._syncing = True
        try:
            self._start_sec = max(0, min(self._start_sec, max(0, self._max_seconds - 1)))
            self._end_sec = max(self._start_sec + 1, min(self._end_sec, self._max_seconds))

            self.start_slider.set(self._start_sec)
            self.end_slider.set(self._end_sec)

            self.start_entry.delete(0, "end")
            self.start_entry.insert(0, format_seconds_timestamp(self._start_sec))
            self.end_entry.delete(0, "end")
            self.end_entry.insert(0, format_seconds_timestamp(self._end_sec))

            dur = self._end_sec - self._start_sec
            self.summary_lbl.configure(
                text=(
                    f"Selected: {format_seconds_timestamp(self._start_sec)}"
                    f" -> {format_seconds_timestamp(self._end_sec)}  ({dur}s)"
                )
            )
        finally:
            self._syncing = False
        self._on_change()

    def get_clip_range(self, *, sync_entries: bool = True) -> ClipRange | None:
        if sync_entries:
            self._apply_entries()
        if self._end_sec <= self._start_sec:
            return None
        return ClipRange(start=float(self._start_sec), end=float(self._end_sec))

    def _on_start_slider(self, value: float) -> None:
        if self._syncing:
            return
        self._start_sec = int(round(value))
        if self._start_sec >= self._end_sec:
            self._end_sec = min(self._max_seconds, self._start_sec + 5)
        self.sync_widgets()

    def _on_end_slider(self, value: float) -> None:
        if self._syncing:
            return
        self._end_sec = int(round(value))
        if self._end_sec <= self._start_sec:
            self._start_sec = max(0, self._end_sec - 5)
        self.sync_widgets()

    def _nudge(self, which: str, delta: int) -> None:
        if which == "start":
            self._start_sec = max(0, min(self._max_seconds - 1, self._start_sec + delta))
            if self._start_sec >= self._end_sec:
                self._end_sec = min(self._max_seconds, self._start_sec + 5)
        else:
            self._end_sec = max(1, min(self._max_seconds, self._end_sec + delta))
            if self._end_sec <= self._start_sec:
                self._start_sec = max(0, self._end_sec - 5)
        self.sync_widgets()

    def _apply_entries(self) -> None:
        if self._syncing:
            return
        try:
            start_val = int(round(parse_timestamp_to_seconds(self.start_entry.get())))
            end_val = int(round(parse_timestamp_to_seconds(self.end_entry.get())))
        except ValueError:
            self.sync_widgets()
            return
        if end_val > self._max_seconds:
            self._max_seconds = end_val
            self.start_slider.configure(to=self._max_seconds)
            self.end_slider.configure(to=self._max_seconds)
        self._start_sec = max(0, start_val)
        self._end_sec = max(self._start_sec + 1, end_val)
        self.sync_widgets()

    def _set_preset(self, preset: str) -> None:
        if preset == "first30":
            self._start_sec = 0
            self._end_sec = min(self._max_seconds, 30)
        elif preset == "first60":
            self._start_sec = 0
            self._end_sec = min(self._max_seconds, 60)
        elif preset == "last30":
            self._end_sec = self._max_seconds
            self._start_sec = max(0, self._max_seconds - 30)
        else:
            self._start_sec = 0
            self._end_sec = self._max_seconds
        self.sync_widgets()
