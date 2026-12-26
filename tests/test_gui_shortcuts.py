"""Tests for layout-independent Ctrl+A/C/V/X/Z keyboard shortcut handler (e.g. Arabic layout)."""

from __future__ import annotations

import tkinter as tk
from types import SimpleNamespace

from omnidl.gui import _handle_non_latin_ctrl_shortcut


class _FakeEntry(tk.Entry):
    def __init__(self) -> None:
        # Bypass real Tk window creation for headless unit testing
        self.generated: list[str] = []
        self.selected: tuple[object, object] | None = None
        self.cursor: object | None = None

    def event_generate(self, sequence: str, **_kw: object) -> None:  # type: ignore[override]
        self.generated.append(sequence)

    def select_range(self, start: object, end: object) -> None:  # type: ignore[override]
        self.selected = (start, end)

    def icursor(self, index: object) -> None:  # type: ignore[override]
        self.cursor = index


def test_arabic_ctrl_v_c_x_a_shortcuts() -> None:
    entry = _FakeEntry()

    # Arabic layout Ctrl+V sends keysym='Arabic_ra', keycode=86
    assert _handle_non_latin_ctrl_shortcut(
        SimpleNamespace(keysym="Arabic_ra", keycode=86, widget=entry)
    ) == "break"
    assert entry.generated == ["<<Paste>>"]

    # Arabic layout Ctrl+C sends keysym='Arabic_hamzaonyeh', keycode=67
    assert _handle_non_latin_ctrl_shortcut(
        SimpleNamespace(keysym="Arabic_hamzaonyeh", keycode=67, widget=entry)
    ) == "break"
    assert entry.generated == ["<<Paste>>", "<<Copy>>"]

    # Arabic layout Ctrl+A sends keysym='Arabic_sheen', keycode=65
    assert _handle_non_latin_ctrl_shortcut(
        SimpleNamespace(keysym="Arabic_sheen", keycode=65, widget=entry)
    ) == "break"
    assert entry.selected == (0, "end")


def test_english_layout_does_not_double_paste() -> None:
    entry = _FakeEntry()
    assert _handle_non_latin_ctrl_shortcut(
        SimpleNamespace(keysym="v", keycode=86, widget=entry)
    ) is None
    assert entry.generated == []
