"""History Tab controller for OmniDL Desktop GUI."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from tkinter import messagebox
from typing import Any

import customtkinter as ctk

from ..history import HistoryEntry, HistoryStore
from ..size_estimator import format_size_bytes
from .helpers import open_path


class HistoryTab:
    """Encapsulates the searchable persistent SQLite download History tab."""

    def __init__(
        self,
        parent: Any,
        history_store: HistoryStore,
        *,
        on_reuse_url: Callable[[str], None],
        log_fn: Callable[[str], None],
    ) -> None:
        self._tab = parent
        self._store = history_store
        self._on_reuse_url = on_reuse_url
        self._log = log_fn
        self._search_debounce_job: str | None = None
        self._build()

    def _build(self) -> None:
        tab = self._tab
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(1, weight=1)

        bar = ctk.CTkFrame(tab, fg_color="transparent")
        bar.grid(row=0, column=0, padx=6, pady=(6, 4), sticky="ew")
        bar.grid_columnconfigure(0, weight=1)

        self.search_entry = ctk.CTkEntry(
            bar,
            placeholder_text="Search download history by title, URL, or platform...",
            height=36,
        )
        self.search_entry.grid(row=0, column=0, padx=(0, 8), sticky="ew")
        self.search_entry.bind("<KeyRelease>", self._on_search_key_release)

        ctk.CTkButton(
            bar,
            text="Refresh",
            width=85,
            height=36,
            fg_color="#334155",
            hover_color="#475569",
            command=self.refresh,
        ).grid(row=0, column=1, padx=(0, 8))

        ctk.CTkButton(
            bar,
            text="Clear History",
            width=110,
            height=36,
            fg_color="#991B1B",
            hover_color="#7F1D1D",
            command=self._on_clear,
        ).grid(row=0, column=2)

        self.scroll = ctk.CTkScrollableFrame(tab)
        self.scroll.grid(row=1, column=0, padx=6, pady=(4, 6), sticky="nsew")
        self.scroll.grid_columnconfigure(0, weight=1)

    def _on_search_key_release(self, _event: Any = None) -> None:
        if self._search_debounce_job is not None:
            with contextlib.suppress(Exception):
                self._tab.after_cancel(self._search_debounce_job)
            self._search_debounce_job = None
        self._search_debounce_job = self._tab.after(180, self._run_debounced_refresh)

    def _run_debounced_refresh(self) -> None:
        self._search_debounce_job = None
        self.refresh()

    def _on_delete_entry(self, entry: HistoryEntry) -> None:
        if self._store.delete_entry(entry.id):
            self.refresh()
            self._log(f"[History] Removed record: {entry.title}")

    def _on_clear(self) -> None:
        if not self._store.list_entries(limit=1):
            self._log("[History] History is already empty.")
            return
        confirmed = messagebox.askyesno(
            "Clear Download History",
            "Delete all recorded download history?\n\n"
            "(Your downloaded files on disk will NOT be deleted.)",
        )
        if not confirmed:
            return
        self._store.clear()
        self.refresh()
        self._log("[History] Cleared all download history.")

    def refresh(self) -> None:
        query = self.search_entry.get().strip() if hasattr(self, "search_entry") else ""
        entries: list[HistoryEntry] = self._store.list_entries(limit=80, search=query or None)

        for child in self.scroll.winfo_children():
            child.destroy()

        if not entries:
            ctk.CTkLabel(
                self.scroll,
                text="No downloads recorded yet.",
                text_color="#9AA4B2",
            ).grid(row=0, column=0, pady=24)
            return

        status_colors = {
            "completed": "#166534",
            "skipped": "#854D0E",
            "cancelled": "#854D0E",
            "failed": "#991B1B",
        }

        for idx, entry in enumerate(entries):
            card = ctk.CTkFrame(self.scroll)
            card.grid(row=idx, column=0, padx=4, pady=4, sticky="ew")
            card.grid_columnconfigure(0, weight=1)

            title_txt = entry.title if len(entry.title) <= 66 else entry.title[:63] + "..."
            ctk.CTkLabel(
                card,
                text=title_txt,
                font=ctk.CTkFont(size=12, weight="bold"),
                anchor="w",
            ).grid(row=0, column=0, padx=10, pady=(6, 0), sticky="ew")

            size_txt = (
                format_size_bytes(entry.total_size_bytes, exact=True)
                if entry.total_size_bytes > 0
                else "—"
            )
            meta_txt = f"{entry.created_at}  •  {entry.platform}  •  {entry.format_summary}  •  {size_txt}"
            if entry.status == "failed" and entry.error_message:
                meta_txt += f"  •  {entry.error_message[:50]}"

            ctk.CTkLabel(
                card,
                text=meta_txt,
                font=ctk.CTkFont(size=11),
                text_color="#9AA4B2",
                anchor="w",
            ).grid(row=1, column=0, padx=10, pady=(0, 6), sticky="ew")

            actions = ctk.CTkFrame(card, fg_color="transparent")
            actions.grid(row=0, column=1, rowspan=2, padx=8, pady=6)

            ctk.CTkLabel(
                actions,
                text=entry.status.upper(),
                fg_color=status_colors.get(entry.status, "#334155"),
                corner_radius=6,
                padx=7,
                pady=2,
                font=ctk.CTkFont(size=10, weight="bold"),
            ).pack(side="left", padx=(0, 6))

            first_file = next((p for p in entry.file_paths if p.exists()), None)
            if first_file is not None:
                ctk.CTkButton(
                    actions,
                    text="Open",
                    width=54,
                    height=26,
                    font=ctk.CTkFont(size=11),
                    command=lambda p=first_file: open_path(p, is_folder=False),
                ).pack(side="left", padx=(0, 4))
                ctk.CTkButton(
                    actions,
                    text="Folder",
                    width=58,
                    height=26,
                    fg_color="#334155",
                    hover_color="#475569",
                    font=ctk.CTkFont(size=11),
                    command=lambda p=first_file.parent: open_path(p, is_folder=True),
                ).pack(side="left", padx=(0, 4))

            ctk.CTkButton(
                actions,
                text="Reuse",
                width=54,
                height=26,
                fg_color="#334155",
                hover_color="#475569",
                font=ctk.CTkFont(size=11),
                command=lambda u=entry.url: self._on_reuse_url(u),
            ).pack(side="left", padx=(0, 4))

            ctk.CTkButton(
                actions,
                text="✕",
                width=28,
                height=26,
                fg_color="#7F1D1D",
                hover_color="#991B1B",
                font=ctk.CTkFont(size=11, weight="bold"),
                command=lambda e=entry: self._on_delete_entry(e),
            ).pack(side="left")
