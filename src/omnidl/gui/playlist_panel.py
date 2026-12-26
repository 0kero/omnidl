"""Visual Playlist panel (All / Range From->To / Pick Specific Videos + Subfolder option)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import customtkinter as ctk

from ..models import PlaylistEntry
from ..url_utils import indices_to_playlist_items
from .helpers import fmt_duration


class PlaylistPanel(ctk.CTkFrame):
    """Expandable visual playlist item selector supporting All, Range, and Pick Videos."""

    def __init__(
        self,
        master: Any,
        *,
        on_change: Callable[[], None],
        on_load_videos: Callable[[], None],
    ) -> None:
        super().__init__(master, fg_color="#111827", corner_radius=8)
        self._on_change = on_change
        self._on_load_videos = on_load_videos

        self._total_items: int = 0
        self._from_idx: int = 1
        self._to_idx: int = 5
        self._entries: list[PlaylistEntry] = []
        self._pick_vars: dict[int, ctk.BooleanVar] = {}

        self.grid_columnconfigure(0, weight=1)
        self._build()

    @property
    def save_in_subfolder(self) -> bool:
        return bool(self.subfolder_var.get())

    def _build(self) -> None:
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, padx=10, pady=(8, 4), sticky="ew")

        self.mode_var = ctk.StringVar(value="All")
        self.mode_switch = ctk.CTkSegmentedButton(
            top,
            values=["All", "Range", "Pick Videos"],
            variable=self.mode_var,
            command=self.set_mode,
        )
        self.mode_switch.pack(side="left")

        self.subfolder_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            top,
            text="Save in Subfolder",
            variable=self.subfolder_var,
            font=ctk.CTkFont(size=12),
        ).pack(side="left", padx=(14, 0))

        self.load_btn = ctk.CTkButton(
            top,
            text="Load Videos",
            width=96,
            height=28,
            fg_color="#0F766E",
            hover_color="#115E59",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_load_videos,
        )
        self.load_btn.pack(side="right")

        # Sub-view A: All
        self.all_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.all_lbl = ctk.CTkLabel(
            self.all_frame,
            text="All videos/tracks in this playlist will be downloaded into a numbered subfolder.",
            font=ctk.CTkFont(size=11),
            text_color="#9AA4B2",
            anchor="w",
        )
        self.all_lbl.pack(fill="x", padx=2, pady=(2, 6))

        # Sub-view B: Range (From -> To)
        self.range_frame = ctk.CTkFrame(self, fg_color="transparent")
        r_row = ctk.CTkFrame(self.range_frame, fg_color="transparent")
        r_row.pack(fill="x", pady=(2, 4))

        ctk.CTkLabel(r_row, text="From #:", font=ctk.CTkFont(size=12, weight="bold")).pack(
            side="left", padx=(0, 4)
        )
        ctk.CTkButton(
            r_row,
            text="-",
            width=28,
            height=26,
            fg_color="#334155",
            hover_color="#475569",
            command=lambda: self._nudge_range("from", -1),
        ).pack(side="left", padx=2)
        self.from_entry = ctk.CTkEntry(r_row, width=52, height=26, justify="center")
        self.from_entry.insert(0, "1")
        self.from_entry.pack(side="left", padx=2)
        self.from_entry.bind("<FocusOut>", lambda _e: self._apply_range_entries())
        self.from_entry.bind("<Return>", lambda _e: self._apply_range_entries())
        ctk.CTkButton(
            r_row,
            text="+",
            width=28,
            height=26,
            fg_color="#334155",
            hover_color="#475569",
            command=lambda: self._nudge_range("from", 1),
        ).pack(side="left", padx=(2, 14))

        ctk.CTkLabel(r_row, text="To #:", font=ctk.CTkFont(size=12, weight="bold")).pack(
            side="left", padx=(0, 4)
        )
        ctk.CTkButton(
            r_row,
            text="-",
            width=28,
            height=26,
            fg_color="#334155",
            hover_color="#475569",
            command=lambda: self._nudge_range("to", -1),
        ).pack(side="left", padx=2)
        self.to_entry = ctk.CTkEntry(r_row, width=52, height=26, justify="center")
        self.to_entry.insert(0, "5")
        self.to_entry.pack(side="left", padx=2)
        self.to_entry.bind("<FocusOut>", lambda _e: self._apply_range_entries())
        self.to_entry.bind("<Return>", lambda _e: self._apply_range_entries())
        ctk.CTkButton(
            r_row,
            text="+",
            width=28,
            height=26,
            fg_color="#334155",
            hover_color="#475569",
            command=lambda: self._nudge_range("to", 1),
        ).pack(side="left", padx=2)

        for p_lbl, p_key in (
            ("All", "all"),
            ("Last 5", "last5"),
            ("First 10", "first10"),
            ("First 5", "first5"),
        ):
            ctk.CTkButton(
                r_row,
                text=p_lbl,
                width=58,
                height=24,
                font=ctk.CTkFont(size=11),
                fg_color="#1E293B",
                hover_color="#334155",
                command=lambda k=p_key: self._set_preset(k),
            ).pack(side="right", padx=(4, 0))

        self.range_summary = ctk.CTkLabel(
            self.range_frame,
            text="Selected: Items 1 -> 5  (5 items)",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#38BDF8",
            anchor="w",
        )
        self.range_summary.pack(fill="x", pady=(0, 6))

        # Sub-view C: Pick Specific Videos checklist
        self.pick_frame = ctk.CTkFrame(self, fg_color="transparent")
        pick_bar = ctk.CTkFrame(self.pick_frame, fg_color="transparent")
        pick_bar.pack(fill="x", pady=(2, 4))

        self.pick_summary = ctk.CTkLabel(
            pick_bar,
            text="Click 'Load Videos' to see and pick individual items.",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#38BDF8",
        )
        self.pick_summary.pack(side="left")

        ctk.CTkButton(
            pick_bar,
            text="Clear",
            width=56,
            height=24,
            font=ctk.CTkFont(size=11),
            fg_color="#1E293B",
            hover_color="#334155",
            command=lambda: self._set_all_picks(False),
        ).pack(side="right", padx=(4, 0))
        ctk.CTkButton(
            pick_bar,
            text="Select All",
            width=74,
            height=24,
            font=ctk.CTkFont(size=11),
            fg_color="#1E293B",
            hover_color="#334155",
            command=lambda: self._set_all_picks(True),
        ).pack(side="right")

        self.pick_scroll = ctk.CTkScrollableFrame(
            self.pick_frame, height=115, fg_color="#0F172A"
        )
        self.pick_scroll.pack(fill="x", pady=(0, 6))

    def reset(self) -> None:
        self._entries = []
        self._total_items = 0
        self._pick_vars.clear()

    def populate(
        self,
        title: str,
        total_count: int | None,
        entries: list[PlaylistEntry],
        *,
        from_cache: bool = False,
    ) -> None:
        self._entries = list(entries)
        self._total_items = total_count or len(self._entries)
        if self._total_items:
            self.all_lbl.configure(
                text=f"All {self._total_items} items in '{title}' will be downloaded."
            )
            if not from_cache:
                self._from_idx = 1
                self._to_idx = min(self._total_items, 5)
            self._sync_range_widgets()
        if not from_cache or not self._pick_vars:
            self._rebuild_pick_list()

    def set_mode(self, mode: str) -> None:
        self.all_frame.grid_forget()
        self.range_frame.grid_forget()
        self.pick_frame.grid_forget()
        if mode == "All":
            self.all_frame.grid(row=1, column=0, padx=10, pady=(0, 4), sticky="ew")
        elif mode == "Range":
            self.range_frame.grid(row=1, column=0, padx=10, pady=(0, 4), sticky="ew")
            self._sync_range_widgets()
        else:
            self.pick_frame.grid(row=1, column=0, padx=10, pady=(0, 4), sticky="ew")
            self._rebuild_pick_list()
        self._on_change()

    def get_playlist_items(self, *, sync_entries: bool = True) -> str | None:
        mode = self.mode_var.get()
        if mode == "All":
            return None
        if mode == "Range":
            if sync_entries:
                self._apply_range_entries()
            return f"{self._from_idx}-{self._to_idx}"
        if mode == "Pick Videos" and self._pick_vars:
            chosen = [idx for idx, v in self._pick_vars.items() if v.get()]
            if not chosen:
                raise ValueError("No videos selected in Pick Videos. Select at least one item.")
            if len(chosen) == len(self._pick_vars) and len(self._entries) == len(self._pick_vars):
                return None
            return indices_to_playlist_items(chosen)
        return None

    def _sync_range_widgets(self) -> None:
        max_n = self._total_items if self._total_items > 0 else 9999
        self._from_idx = max(1, min(self._from_idx, max_n))
        self._to_idx = max(self._from_idx, min(self._to_idx, max_n))
        self.from_entry.delete(0, "end")
        self.from_entry.insert(0, str(self._from_idx))
        self.to_entry.delete(0, "end")
        self.to_entry.insert(0, str(self._to_idx))
        count = self._to_idx - self._from_idx + 1
        of_txt = f" of {self._total_items}" if self._total_items > 0 else ""
        self.range_summary.configure(
            text=f"Selected: Items {self._from_idx} -> {self._to_idx}  ({count}{of_txt} items)"
        )
        self._on_change()

    def _nudge_range(self, which: str, delta: int) -> None:
        max_n = self._total_items if self._total_items > 0 else 9999
        if which == "from":
            self._from_idx = max(1, min(max_n, self._from_idx + delta))
            if self._from_idx > self._to_idx:
                self._to_idx = self._from_idx
        else:
            self._to_idx = max(1, min(max_n, self._to_idx + delta))
            if self._to_idx < self._from_idx:
                self._from_idx = self._to_idx
        self._sync_range_widgets()

    def _apply_range_entries(self) -> None:
        try:
            f_val = int(self.from_entry.get().strip())
            t_val = int(self.to_entry.get().strip())
        except ValueError:
            self._sync_range_widgets()
            return
        self._from_idx = max(1, f_val)
        self._to_idx = max(self._from_idx, t_val)
        self._sync_range_widgets()

    def _set_preset(self, preset: str) -> None:
        total = self._total_items
        if preset == "first5":
            self._from_idx = 1
            self._to_idx = min(total, 5) if total else 5
        elif preset == "first10":
            self._from_idx = 1
            self._to_idx = min(total, 10) if total else 10
        elif preset == "last5":
            if total:
                self._to_idx = total
                self._from_idx = max(1, total - 4)
            else:
                self._from_idx = 1
                self._to_idx = 5
        else:
            self._from_idx = 1
            self._to_idx = total if total else 50
        self._sync_range_widgets()

    def _rebuild_pick_list(self) -> None:
        for child in self.pick_scroll.winfo_children():
            child.destroy()
        self._pick_vars.clear()

        if not self._entries:
            ctk.CTkLabel(
                self.pick_scroll,
                text="No playlist videos loaded yet — click 'Load Videos' above to preview & pick items.",
                text_color="#9AA4B2",
                font=ctk.CTkFont(size=11),
            ).pack(pady=18)
            self.pick_summary.configure(text="Click 'Load Videos' to pick individual items.")
            return

        for entry in self._entries[:150]:
            var = ctk.BooleanVar(value=True)
            self._pick_vars[entry.index] = var
            dur_part = (
                f"  ({fmt_duration(entry.duration_seconds)})" if entry.duration_seconds else ""
            )
            label_title = entry.title if len(entry.title) <= 64 else entry.title[:61] + "..."
            ctk.CTkCheckBox(
                self.pick_scroll,
                text=f"#{entry.index:02d}  {label_title}{dur_part}",
                variable=var,
                font=ctk.CTkFont(size=11),
                checkbox_width=18,
                checkbox_height=18,
                command=self._update_pick_summary,
            ).pack(anchor="w", padx=6, pady=2)

        if len(self._entries) > 150:
            ctk.CTkLabel(
                self.pick_scroll,
                text=f"... showing first 150 of {len(self._entries)} items (use Range for higher indices).",
                text_color="#9AA4B2",
                font=ctk.CTkFont(size=11),
            ).pack(anchor="w", padx=6, pady=4)

        self._update_pick_summary()

    def _set_all_picks(self, selected: bool) -> None:
        for var in self._pick_vars.values():
            var.set(selected)
        self._update_pick_summary()

    def _update_pick_summary(self) -> None:
        if not self._pick_vars:
            return
        chosen = [idx for idx, v in self._pick_vars.items() if v.get()]
        spec = indices_to_playlist_items(chosen)
        preview = f" ({spec[:28]}...)" if len(spec) > 30 else (f" ({spec})" if spec else "")
        self.pick_summary.configure(
            text=f"Picked {len(chosen)} of {len(self._pick_vars)} videos{preview}"
        )
        self._on_change()
