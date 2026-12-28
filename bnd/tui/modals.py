"""Modal dialogs for transfer options, pipeline runs, local cleanup, preview, and help."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, RadioButton, RadioSet, Static

from .actions import CleanupAudit
from .scanner import format_size


def _format_target_summary(targets: list[str]) -> str:
    if len(targets) <= 4:
        return ", ".join(targets)
    return f"{', '.join(targets[:3])}, ... (+{len(targets) - 3} more)"


class DownloadOptionsModal(ModalScreen[dict[str, Any] | None]):
    """Configure options for `bnd dl` (defaults mirror the CLI)."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, targets: list[str]) -> None:
        super().__init__()
        self.targets = targets

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Static("Download (bnd dl)", classes="modal-title")
            yield Static(
                f"Targets ({len(self.targets)}): {_format_target_summary(self.targets)}",
                classes="modal-subtitle",
            )
            yield Checkbox("Include video files (-v)", value=False, id="dl-video")
            with Horizontal(classes="modal-row"):
                yield Label("Extension (--ext):", classes="modal-label")
                yield Input(value=".*", id="dl-ext", classes="modal-input")
            with Horizontal(classes="modal-row"):
                yield Label("Max size MB (0=all):", classes="modal-label")
                yield Input(value="0", id="dl-max-size", classes="modal-input")
            yield Static("", id="dl-error", classes="modal-warning")
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Download", variant="primary", id="confirm")

    def on_mount(self) -> None:
        self.query_one("#confirm", Button).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _submit(self) -> None:
        raw_size = self.query_one("#dl-max-size", Input).value.strip() or "0"
        try:
            max_size_mb = float(raw_size)
            if max_size_mb < 0:
                raise ValueError("must be >= 0")
        except ValueError:
            self.query_one("#dl-error", Static).update("Max size must be a non-negative number.")
            return
        ext = self.query_one("#dl-ext", Input).value.strip() or ".*"
        do_video = self.query_one("#dl-video", Checkbox).value
        self.dismiss(
            {
                "do_video": do_video,
                "file_extension": ext,
                "max_size_mb": max_size_mb,
            }
        )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "confirm":
            self._submit()
        else:
            self.dismiss(None)


class DownloadLightModal(ModalScreen[dict[str, Any] | None]):
    """Configure options for `bnd dl-light`."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, targets: list[str]) -> None:
        super().__init__()
        self.targets = targets

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Static("Download Light (bnd dl-light)", classes="modal-title")
            yield Static(
                f"Targets ({len(self.targets)}): {_format_target_summary(self.targets)}",
                classes="modal-subtitle",
            )
            yield Static(
                "Skips videos, raw SpikeGLX files (keeps *.meta), _ksort, and camera folders.",
                classes="modal-subtitle",
            )
            with Horizontal(classes="modal-row"):
                yield Label("Max size MB (0=all):", classes="modal-label")
                yield Input(value="0", id="dl-light-max-size", classes="modal-input")
            yield Static("", id="dl-light-error", classes="modal-warning")
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Download Light", variant="primary", id="confirm")

    def on_mount(self) -> None:
        self.query_one("#confirm", Button).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _submit(self) -> None:
        raw_size = self.query_one("#dl-light-max-size", Input).value.strip() or "0"
        try:
            max_size_mb = float(raw_size)
            if max_size_mb < 0:
                raise ValueError("must be >= 0")
        except ValueError:
            self.query_one("#dl-light-error", Static).update(
                "Max size must be a non-negative number."
            )
            return
        self.dismiss({"max_size_mb": max_size_mb})

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "confirm":
            self._submit()
        else:
            self.dismiss(None)


class UploadConfirmModal(ModalScreen[bool]):
    """Confirm `bnd up` on selected local targets."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, targets: list[str]) -> None:
        super().__init__()
        self.targets = targets

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Static("Upload (bnd up)", classes="modal-title")
            yield Static(
                f"Targets ({len(self.targets)}): {_format_target_summary(self.targets)}",
                classes="modal-subtitle",
            )
            yield Static(
                "Existing files on remote are never overwritten. "
                "Animal names upload their most recent local session.",
                classes="modal-subtitle",
            )
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Upload", variant="primary", id="confirm")

    def on_mount(self) -> None:
        self.query_one("#confirm", Button).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm")


class PipelineModal(ModalScreen[dict[str, Any] | None]):
    """Choose a pipeline command (`to-pyal`, `to-nwb`, `ksort`, `ks`) and flags."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, targets: list[str], missing_deps: list[str]) -> None:
        super().__init__()
        self.targets = targets
        self.missing_deps = missing_deps

    def compose(self) -> ComposeResult:
        has_processing = not self.missing_deps
        req = "" if has_processing else " (requires bnd[processing])"
        with Vertical(classes="modal-box"):
            yield Static("Pipeline", classes="modal-title")
            yield Static(
                f"Targets ({len(self.targets)}): {_format_target_summary(self.targets)}",
                classes="modal-subtitle",
            )
            if not has_processing:
                yield Static(
                    "Processing extra not installed: only `ksort` is available.",
                    classes="modal-note",
                )
            with RadioSet(id="pipe-cmd"):
                yield RadioButton(
                    f"to-pyal  — kilosort, NWB, pyaldata (.mat){req}",
                    value=has_processing,
                    disabled=not has_processing,
                    id="cmd-to-pyal",
                )
                yield RadioButton(
                    f"to-nwb   — kilosort & NWB conversion{req}",
                    value=False,
                    disabled=not has_processing,
                    id="cmd-to-nwb",
                )
                yield RadioButton(
                    "ksort    — spike sort in `kilosort` conda env",
                    value=not has_processing,
                    id="cmd-ksort",
                )
                yield RadioButton(
                    f"ks       — batch dl → to-pyal → up → dl-light{req}",
                    value=False,
                    disabled=not has_processing,
                    id="cmd-ks",
                )
            yield Checkbox(
                "Run kilosort first (-k, for to-pyal / to-nwb)",
                value=True,
                id="pipe-kilosort",
            )
            yield Checkbox(
                "Use custom channel map (-c, for to-pyal / to-nwb)",
                value=False,
                id="pipe-custom-map",
            )
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Run", variant="primary", id="confirm")

    def on_mount(self) -> None:
        self.query_one("#confirm", Button).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _selected_command(self) -> str:
        radio = self.query_one("#pipe-cmd", RadioSet)
        pressed = radio.pressed_button
        if pressed is None or not pressed.id:
            return "ksort" if self.missing_deps else "to-pyal"
        return pressed.id.removeprefix("cmd-")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id != "confirm":
            self.dismiss(None)
            return
        self.dismiss(
            {
                "command": self._selected_command(),
                "kilosort_flag": self.query_one("#pipe-kilosort", Checkbox).value,
                "custom_map": self.query_one("#pipe-custom-map", Checkbox).value,
            }
        )


class CleanupModal(ModalScreen[dict[str, Any] | None]):
    """Delete local session copies or replace them with light copies (`dl-light`).

    Cancel is focused by default; deleting unsynced/unverified sessions requires typing `delete`.
    """

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, audit: CleanupAudit) -> None:
        super().__init__()
        self.audit = audit

    @property
    def _needs_typed_confirm_for_delete(self) -> bool:
        return (not self.audit.remote_reachable) or (self.audit.total_unsynced > 0)

    def compose(self) -> ComposeResult:
        audit = self.audit
        can_lighten = audit.can_lighten
        with Vertical(classes="modal-box"):
            yield Static("Local Disk Cleanup", classes="modal-title")
            yield Static(
                f"Local sessions ({len(audit.sessions)}): {_format_target_summary(audit.sessions)}\n"
                f"Current local disk usage: {format_size(audit.total_bytes)}",
                classes="modal-subtitle",
            )
            if not audit.remote_reachable:
                yield Static(
                    "WARNING: Remote storage is unreachable — cannot verify backups!",
                    classes="modal-warning",
                )
            else:
                if audit.total_mismatched > 0:
                    yield Static(
                        f"WARNING: {audit.total_mismatched} local file(s) differ in size/type "
                        "from remote (`bnd up` will NOT overwrite them)!",
                        classes="modal-warning",
                    )
                if audit.total_missing > 0:
                    yield Static(
                        f"WARNING: {audit.total_missing} local file(s) are missing on remote!",
                        classes="modal-warning",
                    )
                if audit.total_unsynced == 0:
                    yield Static(
                        "All local files match remote (type & byte size).",
                        classes="modal-ok",
                    )

            if not audit.remote_reachable:
                lighten_note = " (remote offline)"
            elif audit.total_mismatched > 0:
                lighten_note = " (blocked: remote mismatch)"
            else:
                lighten_note = ""

            with RadioSet(id="clean-mode"):
                yield RadioButton(
                    f"Lighten — replace bulky raw files with dl-light{lighten_note}",
                    value=can_lighten,
                    disabled=not can_lighten,
                    id="mode-lighten",
                )
                yield RadioButton(
                    "Delete  — remove entire local session folder(s)",
                    value=not can_lighten,
                    id="mode-delete",
                )

            if can_lighten and audit.total_missing > 0:
                yield Checkbox(
                    "Upload missing files first (bnd up) before lightening",
                    value=True,
                    id="clean-upload-first",
                )

            if self._needs_typed_confirm_for_delete:
                with Horizontal(classes="modal-row", id="typed-confirm-row"):
                    yield Label("Type 'delete' to confirm:", classes="modal-label")
                    yield Input(placeholder="delete", id="clean-confirm-input", classes="modal-input")

            yield Static("", id="clean-error", classes="modal-warning")
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Proceed", variant="error", id="confirm")

    def on_mount(self) -> None:
        # Never allow accidental Enter to trigger destructive cleanup.
        self.query_one("#cancel", Button).focus()
        self._sync_confirm_visibility()

    def _selected_mode(self) -> str:
        radio = self.query_one("#clean-mode", RadioSet)
        pressed = radio.pressed_button
        if pressed is None or not pressed.id:
            return "lighten" if self.audit.can_lighten else "delete"
        return pressed.id.removeprefix("mode-")

    def _sync_confirm_visibility(self) -> None:
        if not self._needs_typed_confirm_for_delete:
            return
        row = self.query_one("#typed-confirm-row")
        row.display = self._selected_mode() == "delete"

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        self._sync_confirm_visibility()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "clean-confirm-input":
            self._attempt_confirm()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id != "confirm":
            self.dismiss(None)
            return
        self._attempt_confirm()

    def _attempt_confirm(self) -> None:
        mode = self._selected_mode()
        if mode == "delete" and self._needs_typed_confirm_for_delete:
            typed = self.query_one("#clean-confirm-input", Input).value.strip().lower()
            if typed != "delete":
                self.query_one("#clean-error", Static).update(
                    "Type 'delete' to confirm removing unverified/unsynced local files."
                )
                return

        upload_first = False
        try:
            upload_first = self.query_one("#clean-upload-first", Checkbox).value
        except Exception:
            pass

        self.dismiss({"mode": mode, "upload_first": upload_first})


class FilePreviewModal(ModalScreen[None]):
    """Read-only scrollable viewer for text / .meta / .json / .txt files."""

    BINDINGS = [
        ("escape", "close", "Close"),
        ("q", "close", "Close"),
    ]

    def __init__(self, path: Path, content: str) -> None:
        super().__init__()
        self.path = path
        self.content = content

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box-wide"):
            yield Static(f"Preview: {self.path.name}", classes="modal-title")
            yield Static(str(self.path), classes="modal-subtitle")
            with VerticalScroll(id="preview-scroll"):
                yield Static(self.content, markup=False)
            with Horizontal(classes="modal-buttons"):
                yield Button("Close (Esc)", variant="primary", id="close")

    def on_mount(self) -> None:
        self.query_one("#preview-scroll").focus()

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)


class HelpModal(ModalScreen[None]):
    """Full keybinding reference for the bnd TUI."""

    BINDINGS = [
        ("escape", "close", "Close"),
        ("q", "close", "Close"),
        ("?", "close", "Close"),
    ]

    HELP_TEXT = """\
Navigation (always-linked Local & Remote panes)
  j / k or ↑ / ↓     Move cursor down / up
  l / Enter / →      Enter animal, session, or folder (preview text/.meta file)
  h / Backspace / ←  Go up one level (stops at raw/)
  g / G              Jump to top / bottom of list
  Tab                Switch active pane (Local ↔ Remote)
  /                  Live filter active pane (Enter keeps, Esc clears)
  r                  Refresh both panes and clear size/badge caches

Selection
  Space              Toggle selection on animal/session and move down
  a                  Toggle select all / none in current pane
  Esc                Clear filter first; press again to clear selections

Actions (act on selection, or highlighted item / open session)
  d                  Download (bnd dl) with video/ext/max-size options
  L                  Download light (bnd dl-light)
  u                  Upload (bnd up)
  p                  Pipeline menu (to-pyal, to-nwb, ksort, ks)
  x                  Local disk cleanup (lighten or delete local copy)
  y / Y              Print target name(s) / full path(s) to terminal and quit
  v                  Preview highlighted text/.meta file
  s                  Compute highlighted remote folder size on demand

General
  ?                  Toggle this help dialog
  q                  Quit

Flags column
  L / R / L+R        Present Locally only, Remotely only, or Both
  ep                 SpikeGLX ephys gate folder (*_g?)
  ks                 Kilosort output folder (*_ksort)
  nwb                NWB file (*.nwb)
  pyal               Pyaldata file (*_pyaldata*.mat)
"""

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Static("bnd TUI — Keybindings", classes="modal-title")
            with VerticalScroll(id="help-scroll"):
                yield Static(self.HELP_TEXT, markup=False)
            with Horizontal(classes="modal-buttons"):
                yield Button("Close (Esc)", variant="primary", id="close")

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)
