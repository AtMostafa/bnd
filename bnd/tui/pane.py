"""Dual-pane browser widget for Local and Remote data folders."""

from __future__ import annotations

import threading
from pathlib import Path

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import DataTable, Input, Static

from .scanner import (
    BrowserEntry,
    EntryKind,
    ScanResult,
    SessionBadges,
    detect_session_badges,
    dir_size_bytes,
    format_size,
    list_pane_entries,
)


class _BrowserTable(DataTable):
    """DataTable with nnn-style folder navigation and wrap-around vertical movement."""

    def action_cursor_up(self) -> None:
        if isinstance(self.parent, DataPane):
            self.parent.move_cursor_delta(-1)

    def action_cursor_down(self) -> None:
        if isinstance(self.parent, DataPane):
            self.parent.move_cursor_delta(1)

    def action_cursor_left(self) -> None:
        if isinstance(self.parent, DataPane):
            self.parent.go_up()

    def action_cursor_right(self) -> None:
        if isinstance(self.parent, DataPane):
            self.parent.enter_highlighted()


class DataPane(Vertical):
    """One half (Local or Remote) of the linked dual-pane browser."""

    class NavigateRequested(Message):
        def __init__(self, pane: DataPane, rel_path: Path, highlight: str | None = None) -> None:
            super().__init__()
            self.pane = pane
            self.rel_path = rel_path
            self.highlight = highlight

    class PreviewRequested(Message):
        def __init__(self, pane: DataPane, path: Path) -> None:
            super().__init__()
            self.pane = pane
            self.path = path

    class SelectionChanged(Message):
        def __init__(self, pane: DataPane) -> None:
            super().__init__()
            self.pane = pane

    class PaneFocused(Message):
        def __init__(self, pane: DataPane) -> None:
            super().__init__()
            self.pane = pane

    def __init__(
        self,
        *,
        side: str,
        root_raw: Path,
        counterpart_raw: Path,
        datetime_pattern: str = "%Y_%m_%d_%H_%M",
        selected_targets: list[str] | None = None,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self.side = side  # "local" or "remote"
        self.is_local = side == "local"
        self.root_raw = root_raw
        self.counterpart_raw = counterpart_raw
        self.datetime_pattern = datetime_pattern

        self.rel_path: Path = Path(".")
        self.status: str = "ok"
        self.all_entries: list[BrowserEntry] = []
        self.visible_entries: list[BrowserEntry] = []
        self.selected_targets: list[str] = (
            selected_targets if selected_targets is not None else []
        )
        self.filter_text: str = ""

        self.size_cache: dict[Path, int] = {}
        self.badge_cache: dict[Path, SessionBadges] = {}

        self._load_gen: int = 0
        self._cancel_event = threading.Event()
        self._pending_highlight: str | None = None
        self._row_keys: dict[Path, str] = {}

    def compose(self) -> ComposeResult:
        label = "LOCAL" if self.is_local else "REMOTE"
        yield Static(f"{label}  {self.root_raw}", classes="pane-header", id=f"{self.side}-header")
        yield Input(
            placeholder="/ filter (Enter to apply, Esc to clear)",
            classes="pane-filter hidden",
            id=f"{self.side}-filter",
        )
        yield Static("", classes="pane-status hidden", id=f"{self.side}-status")
        table: DataTable = _BrowserTable(
            cursor_type="row",
            zebra_stripes=True,
            classes="pane-table",
            id=f"{self.side}-table",
        )
        table.add_column("", key="sel", width=2)
        table.add_column("Name", key="name")
        table.add_column("Flags", key="flags", width=16)
        table.add_column("Size", key="size", width=8)
        yield table

    @property
    def table(self) -> DataTable:
        return self.query_one(f"#{self.side}-table", DataTable)

    @property
    def filter_input(self) -> Input:
        return self.query_one(f"#{self.side}-filter", Input)

    @property
    def header(self) -> Static:
        return self.query_one(f"#{self.side}-header", Static)

    @property
    def status_view(self) -> Static:
        return self.query_one(f"#{self.side}-status", Static)

    def set_active(self, active: bool) -> None:
        self.set_class(active, "active-pane")
        if active:
            self.table.focus()

    def clear_caches(self) -> None:
        self.size_cache.clear()
        self.badge_cache.clear()

    def cancel_workers(self) -> None:
        self._cancel_event.set()

    def load_directory(self, rel_path: Path, *, highlight: str | None = None) -> None:
        """Load entries at `rel_path` asynchronously without blocking the UI.

        Clears stale rows immediately so actions can never target entries from the
        previous directory while a slow remote scan is in flight.
        """
        if highlight is None and rel_path == self.rel_path:
            current = self.highlighted_entry()
            if current is not None:
                highlight = current.name

        self._cancel_event.set()
        self._cancel_event = threading.Event()
        self._load_gen += 1
        gen = self._load_gen
        cancel = self._cancel_event

        self.rel_path = rel_path
        self._pending_highlight = highlight
        self.filter_text = ""
        self.filter_input.value = ""
        self.filter_input.add_class("hidden")

        # Immediately invalidate stale entries and table rows while scanning
        self.status = "loading"
        self.all_entries = []
        self.visible_entries = []
        self._row_keys.clear()
        self.table.clear()
        self.table.add_class("hidden")
        self.status_view.remove_class("hidden")
        self.status_view.update("[dim]Loading...[/]")

        self._update_header()
        self._scan_directory_worker(rel_path, gen, cancel)

    def _update_header(self) -> None:
        label = "LOCAL" if self.is_local else "REMOTE"
        display_path = self.root_raw if not self.rel_path.parts else self.root_raw / self.rel_path
        self.header.update(f"{label}  {display_path}")

    @work(thread=True, exclusive=False)
    def _scan_directory_worker(
        self, rel_path: Path, gen: int, cancel: threading.Event
    ) -> None:
        result = list_pane_entries(
            self.root_raw,
            self.counterpart_raw,
            rel_path,
            is_local=self.is_local,
            datetime_pattern=self.datetime_pattern,
            size_cache=self.size_cache,
            badge_cache=self.badge_cache,
        )
        if cancel.is_set() or gen != self._load_gen:
            return
        self.app.call_from_thread(self._apply_scan_result, result, gen, cancel)

    def _apply_scan_result(
        self, result: ScanResult, gen: int, cancel: threading.Event
    ) -> None:
        if gen != self._load_gen or cancel.is_set():
            return

        self.status = result.status
        self.all_entries = result.entries
        self._render_rows(highlight=self._pending_highlight)
        self._pending_highlight = None

        if result.status == "ok" and result.entries:
            self._enrich_entries_worker(list(result.entries), gen, cancel)

    @work(thread=True, exclusive=False)
    def _enrich_entries_worker(
        self, entries: list[BrowserEntry], gen: int, cancel: threading.Event
    ) -> None:
        # 1. Shallow session badges (fast single scandir on both local and remote)
        for entry in entries:
            if cancel.is_set() or gen != self._load_gen:
                return
            if entry.kind == EntryKind.SESSION and entry.path is not None:
                if entry.path not in self.badge_cache:
                    in_local = entry.badges.in_local if entry.badges else self.is_local
                    in_remote = entry.badges.in_remote if entry.badges else (not self.is_local)
                    badges = detect_session_badges(
                        entry.path, in_local=in_local, in_remote=in_remote
                    )
                    self.badge_cache[entry.path] = badges
                    entry.badges = badges
                    if not cancel.is_set() and gen == self._load_gen:
                        self.app.call_from_thread(self._update_entry_badges, entry.path, badges, gen)

        # 2. Local recursive directory sizes (never auto-walk remote dirs)
        if self.is_local:
            for entry in entries:
                if cancel.is_set() or gen != self._load_gen:
                    return
                if (
                    entry.kind in (EntryKind.ANIMAL, EntryKind.SESSION, EntryKind.DIR)
                    and entry.path is not None
                    and entry.path not in self.size_cache
                ):
                    size = dir_size_bytes(entry.path, cancel_event=cancel)
                    if size is None or cancel.is_set() or gen != self._load_gen:
                        return
                    self.size_cache[entry.path] = size
                    entry.size_bytes = size
                    self.app.call_from_thread(self._update_entry_size, entry.path, size, gen)

    def compute_highlighted_size(self) -> bool:
        """On-demand recursive size calculation for the highlighted folder (useful on Remote)."""
        entry = self.highlighted_entry()
        if (
            entry is None
            or entry.path is None
            or entry.kind not in (EntryKind.ANIMAL, EntryKind.SESSION, EntryKind.DIR)
        ):
            return False
        self._single_size_worker(entry.path, self._load_gen, self._cancel_event)
        return True

    @work(thread=True, exclusive=False)
    def _single_size_worker(self, path: Path, gen: int, cancel: threading.Event) -> None:
        size = dir_size_bytes(path, cancel_event=cancel)
        if size is None or cancel.is_set() or gen != self._load_gen:
            return
        self.size_cache[path] = size
        self.app.call_from_thread(self._update_entry_size, path, size, gen)

    def _update_entry_badges(self, path: Path, badges: SessionBadges, gen: int) -> None:
        if gen != self._load_gen:
            return
        for entry in self.all_entries:
            if entry.path == path:
                entry.badges = badges
                break
        row_key = self._row_keys.get(path)
        if row_key is not None:
            try:
                self.table.update_cell(row_key, "flags", Text.from_markup(badges.format_rich()))
            except Exception:
                pass

    def _update_entry_size(self, path: Path, size: int, gen: int) -> None:
        if gen != self._load_gen:
            return
        for entry in self.all_entries:
            if entry.path == path:
                entry.size_bytes = size
                break
        row_key = self._row_keys.get(path)
        if row_key is not None:
            try:
                self.table.update_cell(row_key, "size", self._format_size_cell(size))
            except Exception:
                pass

    def _format_size_cell(self, size_bytes: int | None) -> Text:
        return Text(format_size(size_bytes), justify="right")

    def _format_name_cell(self, entry: BrowserEntry) -> Text:
        if entry.kind == EntryKind.PARENT:
            return Text("..", style="dim")
        if entry.kind in (EntryKind.ANIMAL, EntryKind.SESSION, EntryKind.DIR):
            return Text(entry.name, style="bold cyan" if entry.kind == EntryKind.ANIMAL else "")
        return Text(entry.name)

    def _format_sel_cell(self, entry: BrowserEntry) -> Text:
        if entry.target_name and entry.target_name in self.selected_targets:
            return Text("●", style="bold yellow")
        return Text("")

    def _render_rows(self, *, highlight: str | None = None) -> None:
        table = self.table
        status_view = self.status_view

        if self.status == "offline":
            table.clear()
            table.add_class("hidden")
            status_view.remove_class("hidden")
            side_title = "Local" if self.is_local else "Remote"
            status_view.update(
                f"[bold yellow]{side_title} storage unavailable[/]\n\n"
                f"[dim]{self.root_raw}[/]\n\n"
                "Press [bold]r[/] to retry."
            )
            self.visible_entries = []
            self._row_keys.clear()
            return

        if self.status == "missing":
            table.clear()
            table.add_class("hidden")
            status_view.remove_class("hidden")
            if self.is_local:
                hint = "Press [bold]d[/] to download or [bold]L[/] for light copy.\nPress [bold]h[/] to go up."
            else:
                hint = "Press [bold]u[/] to upload.\nPress [bold]h[/] to go up."
            status_view.update(
                f"[dim]Not present {'locally' if self.is_local else 'on remote'}:[/]\n"
                f"[bold]{self.rel_path}[/]\n\n{hint}"
            )
            self.visible_entries = []
            self._row_keys.clear()
            return

        needle = self.filter_text.strip().lower()
        if needle:
            filtered = [
                e
                for e in self.all_entries
                if e.kind == EntryKind.PARENT or needle in e.name.lower()
            ]
        else:
            filtered = list(self.all_entries)

        if not filtered:
            table.clear()
            table.add_class("hidden")
            status_view.remove_class("hidden")
            status_view.update("[dim]Empty folder[/]")
            self.visible_entries = []
            self._row_keys.clear()
            return

        status_view.add_class("hidden")
        table.remove_class("hidden")

        prev_name = highlight
        if prev_name is None:
            current = self.highlighted_entry()
            if current is not None:
                prev_name = current.name

        table.clear()
        self.visible_entries = filtered
        self._row_keys.clear()

        target_row = 0
        for idx, entry in enumerate(filtered):
            key = f"row-{idx}"
            flags = Text.from_markup(entry.badges.format_rich()) if entry.badges else Text("")
            table.add_row(
                self._format_sel_cell(entry),
                self._format_name_cell(entry),
                flags,
                self._format_size_cell(entry.size_bytes),
                key=key,
            )
            if entry.path is not None:
                self._row_keys[entry.path] = key
            if prev_name is not None and entry.name.rstrip("/") == prev_name.rstrip("/"):
                target_row = idx

        if filtered:
            table.move_cursor(row=target_row)
        if (
            self.has_class("active-pane")
            and not self.filter_input.has_focus
            and len(self.app.screen_stack) == 1
        ):
            table.focus()
        self.post_message(self.SelectionChanged(self))

    # ---------------- Selection & Cursor helpers ----------------

    def highlighted_entry(self) -> BrowserEntry | None:
        if not self.visible_entries or self.table.row_count == 0:
            return None
        row_idx = self.table.cursor_row
        if 0 <= row_idx < len(self.visible_entries):
            return self.visible_entries[row_idx]
        return None

    def move_cursor_delta(self, delta: int) -> None:
        if self.table.row_count == 0:
            return
        new_row = (self.table.cursor_row + delta) % self.table.row_count
        self.table.move_cursor(row=new_row)
        self.post_message(self.SelectionChanged(self))

    def move_cursor_top(self) -> None:
        if self.table.row_count > 0:
            self.table.move_cursor(row=0)
            self.post_message(self.SelectionChanged(self))

    def move_cursor_bottom(self) -> None:
        if self.table.row_count > 0:
            self.table.move_cursor(row=self.table.row_count - 1)
            self.post_message(self.SelectionChanged(self))

    def toggle_select_current(self) -> None:
        entry = self.highlighted_entry()
        if entry is None:
            return
        if entry.selectable and entry.target_name:
            name = entry.target_name
            if name in self.selected_targets:
                self.selected_targets.remove(name)
            else:
                self.selected_targets.append(name)
            row_idx = self.table.cursor_row
            key = f"row-{row_idx}"
            try:
                self.table.update_cell(key, "sel", self._format_sel_cell(entry))
            except Exception:
                pass
            self.post_message(self.SelectionChanged(self))
        # Advance cursor like nnn
        if self.table.cursor_row + 1 < self.table.row_count:
            self.table.move_cursor(row=self.table.cursor_row + 1)

    def toggle_select_all_visible(self) -> None:
        selectable = [
            e.target_name for e in self.visible_entries if e.selectable and e.target_name
        ]
        if not selectable:
            return
        all_selected = all(name in self.selected_targets for name in selectable)
        if all_selected:
            for name in selectable:
                if name in self.selected_targets:
                    self.selected_targets.remove(name)
        else:
            for name in selectable:
                if name not in self.selected_targets:
                    self.selected_targets.append(name)
        self.refresh_selection_column()
        self.post_message(self.SelectionChanged(self))

    def clear_selections(self) -> None:
        if not self.selected_targets:
            return
        self.selected_targets.clear()
        self.refresh_selection_column()
        self.post_message(self.SelectionChanged(self))

    def refresh_selection_column(self) -> None:
        for idx, entry in enumerate(self.visible_entries):
            try:
                self.table.update_cell(f"row-{idx}", "sel", self._format_sel_cell(entry))
            except Exception:
                pass

    def enter_highlighted(self) -> None:
        entry = self.highlighted_entry()
        if entry is None:
            return
        if entry.kind == EntryKind.PARENT:
            leaving = self.rel_path.name if self.rel_path.parts else None
            self.post_message(self.NavigateRequested(self, entry.rel_path, highlight=leaving))
        elif entry.kind in (EntryKind.ANIMAL, EntryKind.SESSION, EntryKind.DIR):
            self.post_message(self.NavigateRequested(self, entry.rel_path))
        elif entry.kind == EntryKind.FILE and entry.path is not None:
            self.post_message(self.PreviewRequested(self, entry.path))

    def go_up(self) -> None:
        if not self.rel_path.parts:
            return
        leaving = self.rel_path.name
        parent = Path(".") if len(self.rel_path.parts) == 1 else self.rel_path.parent
        self.post_message(self.NavigateRequested(self, parent, highlight=leaving))

    # ---------------- Filter bar ----------------

    def open_filter(self) -> None:
        inp = self.filter_input
        inp.remove_class("hidden")
        inp.focus()

    def clear_filter(self) -> bool:
        had_filter = bool(self.filter_text) or not self.filter_input.has_class("hidden")
        self.filter_text = ""
        self.filter_input.value = ""
        self.filter_input.add_class("hidden")
        if had_filter:
            self._render_rows()
            self.table.focus()
        return had_filter

    # ---------------- Event handlers ----------------

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == f"{self.side}-filter":
            self.filter_text = event.value
            self._render_rows()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == f"{self.side}-filter":
            if not self.filter_text:
                self.filter_input.add_class("hidden")
            self.table.focus()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self.post_message(self.PaneFocused(self))
        self.enter_highlighted()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self.post_message(self.SelectionChanged(self))

    def on_click(self) -> None:
        self.post_message(self.PaneFocused(self))
