"""Main Textual application for the `bnd` dual-pane interactive TUI."""

from __future__ import annotations

import functools
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import Footer, Input, Static

from ..config import Config, get_version
from ..pipeline import missing_processing_dependencies
from ..resolve import is_animal
from .actions import (
    CleanupAudit,
    audit_local_cleanup,
    extract_targets,
    run_cleanup_delete,
    run_cleanup_lighten,
    run_download,
    run_download_light,
    run_pipeline,
    run_upload,
)
from .modals import (
    CleanupModal,
    DownloadLightModal,
    DownloadOptionsModal,
    FilePreviewModal,
    HelpModal,
    PipelineModal,
    UploadConfirmModal,
    format_target_summary,
)
from .pane import DataPane
from .scanner import EntryKind, read_file_preview


def _ignore_when_typing(method: Callable[..., None]) -> Callable[..., None]:
    """Skip single-key app actions while the user is typing in an Input widget."""

    @functools.wraps(method)
    def wrapper(self: BndApp, *args: Any, **kwargs: Any) -> None:
        if isinstance(self.focused, Input):
            return
        method(self, *args, **kwargs)

    return wrapper


class BndApp(App[str | None]):
    """nnn-inspired always-linked dual-pane browser for local & remote bnd data."""

    CSS_PATH = "styles.tcss"
    TITLE = "bnd"

    BINDINGS = [
        Binding("tab", "switch_pane", "Pane", show=True, priority=True),
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("l", "enter_item", "Open", show=False),
        Binding("right", "enter_item", "Open", show=False),
        Binding("h", "go_up", "Up dir", show=False),
        Binding("left", "go_up", "Up dir", show=False),
        Binding("backspace", "go_up", "Up dir", show=False),
        Binding("g", "cursor_top", "Top", show=False),
        Binding("G", "cursor_bottom", "Bottom", show=False),
        Binding("space", "toggle_select", "Select", show=True),
        Binding("a", "toggle_select_all", "All", show=False),
        Binding("slash", "open_filter", "Filter", show=True),
        Binding("escape", "clear_filter_or_selection", "Clear", show=False),
        Binding("r", "refresh_panes", "Refresh", show=False),
        Binding("d", "download", "dl", show=True),
        Binding("L", "download_light", "dl-light", show=True),
        Binding("u", "upload", "up", show=True),
        Binding("p", "pipeline", "Pipeline", show=True),
        Binding("x", "cleanup", "Clean", show=True),
        Binding("y", "print_names", "Print", show=True),
        Binding("Y", "print_paths", "Print path", show=False),
        Binding("v", "preview_file", "Preview", show=False),
        Binding("s", "remote_size", "Size", show=False),
        Binding("question_mark", "show_help", "Help", show=True),
        Binding("q", "quit", "Quit", show=True),
    ]

    def __init__(self, config: Config) -> None:
        super().__init__()
        self.config = config
        self.rel_path: Path = Path(".")
        self.active_side: str = "local"
        self.selected_targets: list[str] = []
        self._cleanup_cancel = threading.Event()
        self._cleanup_gen: int = 0
        self._cleanup_in_progress: bool = False
        self._preview_gen: int = 0
        self._preview_in_progress: bool = False

    def compose(self) -> ComposeResult:
        yield Static("", id="top-bar")
        with Horizontal(id="panes"):
            yield DataPane(
                side="local",
                root_raw=self.config.LOCAL_PATH / "raw",
                counterpart_raw=self.config.REMOTE_PATH / "raw",
                datetime_pattern=self.config.datetime_pattern,
                selected_targets=self.selected_targets,
                id="local-pane",
            )
            yield DataPane(
                side="remote",
                root_raw=self.config.REMOTE_PATH / "raw",
                counterpart_raw=self.config.LOCAL_PATH / "raw",
                datetime_pattern=self.config.datetime_pattern,
                selected_targets=self.selected_targets,
                id="remote-pane",
            )
        yield Static("", id="selection-bar")
        yield Footer()

    @property
    def local_pane(self) -> DataPane:
        return self.query_one("#local-pane", DataPane)

    @property
    def remote_pane(self) -> DataPane:
        return self.query_one("#remote-pane", DataPane)

    @property
    def _panes(self) -> tuple[DataPane, DataPane]:
        return (self.local_pane, self.remote_pane)

    @property
    def active_pane(self) -> DataPane:
        return self.local_pane if self.active_side == "local" else self.remote_pane

    def on_mount(self) -> None:
        self._set_active_side("local")
        self.navigate_to(Path("."))

    def _set_active_side(self, side: str) -> None:
        self.active_side = side
        for pane in self._panes:
            pane.set_active(pane.side == side)
        self._update_bars()

    def _cancel_cleanup_audit(self) -> bool:
        was_running = self._cleanup_in_progress
        self._cleanup_cancel.set()
        self._cleanup_gen += 1
        self._cleanup_in_progress = False
        return was_running

    def _cancel_preview(self) -> bool:
        was_running = self._preview_in_progress
        self._preview_gen += 1
        self._preview_in_progress = False
        return was_running

    def navigate_to(self, rel_path: Path, *, highlight: str | None = None) -> None:
        """Always-linked navigation: move both Local and Remote panes together."""
        self._cancel_cleanup_audit()
        self._cancel_preview()
        self.rel_path = rel_path
        for pane in self._panes:
            pane.load_directory(rel_path, highlight=highlight)
        self._update_bars()

    def _update_bars(self) -> None:
        try:
            ver = get_version()
        except Exception:
            ver = "dev"

        rel_display = "/raw" if not self.rel_path.parts else f"/raw/{self.rel_path.as_posix()}"
        pane_label = "LOCAL" if self.active_side == "local" else "REMOTE"
        sel = self.active_pane.selected_targets

        sel_count = f"  │  Selected: {len(sel)}" if sel else ""
        self.query_one("#top-bar", Static).update(
            f"[bold]bnd {ver}[/]  │  [cyan]{rel_display}[/]  │  Active: [bold yellow]{pane_label}[/]{sel_count}"
        )

        sel_bar = self.query_one("#selection-bar", Static)
        if sel:
            sel_bar.update(
                f"[bold yellow]Selected ({len(sel)}):[/] {format_target_summary(sel, max_items=4)}"
            )
        elif targets := self._current_targets():
            sel_bar.update(f"[dim]Target:[/] {targets[0]}  [dim](Space to multi-select)[/]")
        else:
            sel_bar.update("[dim]No target selected — navigate to an animal or session.[/]")

    def _current_targets(self) -> list[str]:
        pane = self.active_pane
        if pane.status == "loading":
            return list(dict.fromkeys(pane.selected_targets))
        return extract_targets(self.rel_path, pane.selected_targets, pane.highlighted_entry())

    def _require_targets(self, verb: str, *, require_remote: bool = False) -> list[str] | None:
        if require_remote and self.remote_pane.status == "offline":
            self.notify("Remote storage is unavailable.", severity="error")
            return None
        targets = self._current_targets()
        if not targets:
            self.notify(f"Select or highlight an animal/session to {verb}.", severity="warning")
            return None
        return targets

    # ---------------- Pane message handlers ----------------

    def on_data_pane_navigate_requested(self, message: DataPane.NavigateRequested) -> None:
        self._set_active_side(message.pane.side)
        self.navigate_to(message.rel_path, highlight=message.highlight)

    def on_data_pane_preview_requested(self, message: DataPane.PreviewRequested) -> None:
        self._open_preview(message.path)

    def on_data_pane_selection_changed(self, message: DataPane.SelectionChanged) -> None:
        other = self.remote_pane if message.pane.is_local else self.local_pane
        other.refresh_selection_column()
        self._update_bars()

    def on_data_pane_pane_focused(self, message: DataPane.PaneFocused) -> None:
        if message.pane.side != self.active_side:
            self._set_active_side(message.pane.side)

    # ---------------- Navigation actions ----------------

    def action_switch_pane(self) -> None:
        if len(self.screen_stack) > 1:
            self.screen.focus_next()
            return
        if isinstance(self.focused, Input):
            return
        self._set_active_side("remote" if self.active_side == "local" else "local")

    @_ignore_when_typing
    def action_cursor_down(self) -> None:
        self.active_pane.move_cursor_delta(1)

    @_ignore_when_typing
    def action_cursor_up(self) -> None:
        self.active_pane.move_cursor_delta(-1)

    @_ignore_when_typing
    def action_cursor_top(self) -> None:
        self.active_pane.move_cursor_top()

    @_ignore_when_typing
    def action_cursor_bottom(self) -> None:
        self.active_pane.move_cursor_bottom()

    @_ignore_when_typing
    def action_enter_item(self) -> None:
        self.active_pane.enter_highlighted()

    @_ignore_when_typing
    def action_go_up(self) -> None:
        self.active_pane.go_up()

    @_ignore_when_typing
    def action_toggle_select(self) -> None:
        self.active_pane.toggle_select_current()

    @_ignore_when_typing
    def action_toggle_select_all(self) -> None:
        self.active_pane.toggle_select_all_visible()

    @_ignore_when_typing
    def action_open_filter(self) -> None:
        self.active_pane.open_filter()

    def action_clear_filter_or_selection(self) -> None:
        if self._cancel_cleanup_audit():
            self.notify("Cancelled cleanup audit.")
            return
        if self._cancel_preview():
            self.notify("Cancelled file preview.")
            return
        if self.active_pane.clear_filter():
            return
        self.active_pane.clear_selections()

    @_ignore_when_typing
    def action_refresh_panes(self) -> None:
        for pane in self._panes:
            pane.clear_caches()
        self.navigate_to(self.rel_path)
        self.notify("Refreshed local and remote panes.")

    @_ignore_when_typing
    def action_remote_size(self) -> None:
        if self.active_pane.is_local:
            self.notify("Local folder sizes are computed automatically.")
            return
        if self.active_pane.compute_highlighted_size():
            self.notify("Computing remote folder size...")
        else:
            self.notify("Highlight a remote folder to compute its size.", severity="warning")

    # ---------------- Suspend & refresh helper ----------------

    def _run_suspended(self, fn: Callable[[], None]) -> None:
        self._cancel_cleanup_audit()
        self._cancel_preview()
        for pane in self._panes:
            pane.cancel_workers()
        with self.suspend():
            fn()
        for pane in self._panes:
            pane.clear_caches()
        self.navigate_to(self.rel_path)

    # ---------------- Domain actions ----------------

    @_ignore_when_typing
    def action_download(self) -> None:
        targets = self._require_targets("download", require_remote=True)
        if not targets:
            return

        def _on_close(opts: dict[str, Any] | None) -> None:
            if opts is not None:
                self._run_suspended(lambda: run_download(self.config, targets, **opts))

        self.push_screen(DownloadOptionsModal(targets), _on_close)

    @_ignore_when_typing
    def action_download_light(self) -> None:
        targets = self._require_targets("download", require_remote=True)
        if not targets:
            return

        def _on_close(opts: dict[str, Any] | None) -> None:
            if opts is not None:
                self._run_suspended(lambda: run_download_light(self.config, targets, **opts))

        self.push_screen(DownloadLightModal(targets), _on_close)

    @_ignore_when_typing
    def action_upload(self) -> None:
        targets = self._require_targets("upload", require_remote=True)
        if not targets:
            return

        def _on_close(confirmed: bool | None) -> None:
            if confirmed:
                self._run_suspended(lambda: run_upload(self.config, targets))

        self.push_screen(UploadConfirmModal(targets), _on_close)

    @_ignore_when_typing
    def action_pipeline(self) -> None:
        targets = self._require_targets("process")
        if not targets:
            return

        def _on_close(opts: dict[str, Any] | None) -> None:
            if opts is not None:
                self._run_suspended(
                    lambda: run_pipeline(
                        self.config,
                        opts["command"],
                        targets,
                        kilosort_flag=opts["kilosort_flag"],
                        custom_map=opts["custom_map"],
                    )
                )

        self.push_screen(PipelineModal(targets, missing_processing_dependencies()), _on_close)

    @_ignore_when_typing
    def action_cleanup(self) -> None:
        targets = self._require_targets("clean up")
        if not targets:
            return

        self._cancel_cleanup_audit()
        self._cleanup_cancel = threading.Event()
        gen = self._cleanup_gen
        cancel = self._cleanup_cancel
        self._cleanup_in_progress = True
        self.notify("Auditing local sessions against remote... (Esc to cancel)")
        self._cleanup_audit_worker(targets, gen, cancel)

    @work(thread=True, exclusive=False)
    def _cleanup_audit_worker(
        self, targets: list[str], gen: int, cancel: threading.Event
    ) -> None:
        try:
            audit = audit_local_cleanup(self.config, targets, cancel_event=cancel)
        except Exception as exc:
            if not cancel.is_set() and gen == self._cleanup_gen:
                self.call_from_thread(self._on_cleanup_audit_error, str(exc), gen)
            return
        if cancel.is_set() or gen != self._cleanup_gen:
            return
        self.call_from_thread(self._on_cleanup_audit_done, audit, gen)

    def _on_cleanup_audit_error(self, message: str, gen: int) -> None:
        if gen != self._cleanup_gen:
            return
        self._cleanup_in_progress = False
        self.notify(f"Cleanup audit failed: {message}", severity="error")

    def _on_cleanup_audit_done(self, audit: CleanupAudit | None, gen: int) -> None:
        if gen != self._cleanup_gen:
            return
        self._cleanup_in_progress = False
        if audit is None or not audit.sessions:
            self.notify("No matching local sessions found to clean up.", severity="warning")
            return

        def _on_close(opts: dict[str, Any] | None) -> None:
            if opts is None:
                return
            if opts["mode"] == "delete":
                self._run_suspended(lambda: run_cleanup_delete(self.config, audit.sessions))
            else:
                self._run_suspended(
                    lambda: run_cleanup_lighten(
                        self.config, audit.sessions, upload_first=opts["upload_first"]
                    )
                )

        self.push_screen(CleanupModal(audit), _on_close)

    @_ignore_when_typing
    def action_print_names(self) -> None:
        targets = self._current_targets()
        if not targets:
            entry = self.active_pane.highlighted_entry()
            if entry is not None and entry.kind != EntryKind.PARENT:
                targets = [entry.name.rstrip("/")]
        if not targets:
            self.notify("Nothing to print.", severity="warning")
            return
        self.exit(" ".join(targets))

    @_ignore_when_typing
    def action_print_paths(self) -> None:
        pane = self.active_pane
        paths: list[str] = []
        if pane.selected_targets:
            for t in pane.selected_targets:
                p = (
                    pane.root_raw / t
                    if is_animal(t)
                    else pane.root_raw / self.config.get_animal_name(t) / t
                )
                paths.append(str(p))
        else:
            entry = pane.highlighted_entry()
            if entry is not None and entry.path is not None:
                paths.append(str(entry.path))
            elif pane.rel_path.parts:
                paths.append(str(pane.root_raw / pane.rel_path))
        if not paths:
            self.notify("Nothing to print.", severity="warning")
            return
        self.exit("\n".join(paths))

    @_ignore_when_typing
    def action_preview_file(self) -> None:
        entry = self.active_pane.highlighted_entry()
        if entry is None or entry.kind != EntryKind.FILE or entry.path is None:
            self.notify("Highlight a file to preview.", severity="warning")
            return
        self._open_preview(entry.path)

    def _open_preview(self, path: Path) -> None:
        self._preview_gen += 1
        gen = self._preview_gen
        self._preview_in_progress = True
        self._preview_worker(path, gen)

    @work(thread=True, exclusive=False)
    def _preview_worker(self, path: Path, gen: int) -> None:
        ok, content = read_file_preview(path)
        if gen != self._preview_gen:
            return
        self.call_from_thread(self._on_preview_loaded, path, ok, content, gen)

    def _on_preview_loaded(self, path: Path, ok: bool, content: str, gen: int) -> None:
        if gen != self._preview_gen:
            return
        self._preview_in_progress = False
        if not ok:
            self.notify(content, severity="warning")
            return
        self.push_screen(FilePreviewModal(path, content))

    @_ignore_when_typing
    def action_show_help(self) -> None:
        self.push_screen(HelpModal())
