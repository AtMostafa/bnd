"""Action helpers and suspend-friendly command runners for the bnd TUI."""

from __future__ import annotations

import platform
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import typer
from rich import print as rprint

from ..config import Config
from ..data_transfer import download_session, download_session_light, upload_session
from ..pipeline import _check_processing_dependencies
from ..resolve import last_session, resolve_sessions
from .scanner import (
    BrowserEntry,
    EntryKind,
    current_animal,
    current_session,
    dir_size_bytes,
    find_unsynced_local_files,
)


@dataclass
class CleanupAudit:
    sessions: list[str]
    total_bytes: int
    remote_reachable: bool
    unsynced_by_session: dict[str, list[Path]]

    @property
    def total_unsynced(self) -> int:
        return sum(len(files) for files in self.unsynced_by_session.values())


def extract_targets(
    rel_path: Path,
    selected: list[str],
    highlighted: BrowserEntry | None,
) -> list[str]:
    """Determine animal/session targets from explicit selection, cursor, or open path."""
    if selected:
        return list(dict.fromkeys(selected))
    if highlighted is not None and highlighted.selectable and highlighted.target_name:
        return [highlighted.target_name]
    session = current_session(rel_path)
    if session is not None:
        return [session]
    animal = current_animal(rel_path)
    if animal is not None:
        return [animal]
    return []


def resolve_local_sessions_for_cleanup(config: Config, targets: list[str]) -> list[str]:
    """Expand animal/session targets into existing local sessions without exiting."""
    if not targets:
        return []
    try:
        return resolve_sessions(targets, remote=False, config=config)
    except typer.Exit:
        return []


def audit_local_cleanup(config: Config, targets: list[str]) -> CleanupAudit:
    """Compute local bytes and unsynced-file counts for sessions targeted for cleanup."""
    sessions = resolve_local_sessions_for_cleanup(config, targets)
    total_bytes = 0
    remote_reachable = True
    unsynced_by_session: dict[str, list[Path]] = {}

    for session in sessions:
        local_path = config.get_local_session_path(session)
        size = dir_size_bytes(local_path)
        if size is not None:
            total_bytes += size
        reachable, unsynced = find_unsynced_local_files(config, session)
        if not reachable:
            remote_reachable = False
        if unsynced:
            unsynced_by_session[session] = unsynced

    return CleanupAudit(
        sessions=sessions,
        total_bytes=total_bytes,
        remote_reachable=remote_reachable,
        unsynced_by_session=unsynced_by_session,
    )


def copy_to_clipboard(text: str, app: Any = None) -> tuple[bool, str]:
    """Copy `text` to the system clipboard, falling back to Textual's OSC 52 helper."""
    system = platform.system()
    candidates: list[list[str]] = []
    if system == "Darwin":
        candidates.append(["pbcopy"])
    elif system == "Windows":
        candidates.append(["clip"])
    else:
        candidates.extend(
            [
                ["wl-copy"],
                ["xclip", "-selection", "clipboard"],
                ["xsel", "--clipboard", "--input"],
            ]
        )

    for cmd in candidates:
        if shutil.which(cmd[0]) is None:
            continue
        try:
            subprocess.run(cmd, input=text, text=True, check=True)
            return (True, cmd[0])
        except (OSError, subprocess.SubprocessError):
            continue

    if app is not None and hasattr(app, "copy_to_clipboard"):
        app.copy_to_clipboard(text)
        return (True, "terminal clipboard")

    return (False, "no clipboard tool found")


def _pause_before_return() -> None:
    try:
        input("\nPress Enter to return to bnd...")
    except (EOFError, KeyboardInterrupt):
        pass


def _run_safely(header: str, fn) -> None:
    rprint(f"\n[bold cyan]=== {header} ===[/]\n")
    try:
        fn()
    except typer.Exit as exc:
        if exc.exit_code:
            rprint(f"\n[yellow]Exited with code {exc.exit_code}.[/]")
    except KeyboardInterrupt:
        rprint("\n[yellow]Cancelled by user.[/]")
    except Exception as exc:
        rprint(f"\n[red]Error: {exc}[/]")
    finally:
        _pause_before_return()


def run_download(
    config: Config,
    targets: list[str],
    *,
    file_extension: str = ".*",
    max_size_mb: float = 0.0,
    do_video: bool = False,
) -> None:
    def _work() -> None:
        sessions = resolve_sessions(targets, remote=True, fuzzy=True, config=config)
        for session_name in sessions:
            download_session(session_name, file_extension, max_size_mb, do_video)

    _run_safely(f"bnd dl {' '.join(targets)}", _work)


def run_download_light(
    config: Config,
    targets: list[str],
    *,
    max_size_mb: float = 0.0,
) -> None:
    def _work() -> None:
        sessions = resolve_sessions(targets, remote=True, fuzzy=True, config=config)
        for session_name in sessions:
            download_session_light(session_name, max_size_mb)

    _run_safely(f"bnd dl-light {' '.join(targets)}", _work)


def run_upload(config: Config, targets: list[str]) -> None:
    def _work() -> None:
        sessions = resolve_sessions(targets, pick=last_session, config=config)
        for session_name in sessions:
            upload_session(session_name)

    _run_safely(f"bnd up {' '.join(targets)}", _work)


def run_pipeline(
    config: Config,
    command: str,
    targets: list[str],
    *,
    kilosort_flag: bool = True,
    custom_map: bool = False,
) -> None:
    def _work() -> None:
        if command == "ksort":
            from ..pipeline.kilosort import run_kilosort_on_session

            for session_name in resolve_sessions(targets, config=config):
                run_kilosort_on_session(config.get_local_session_path(session_name))
        elif command == "to-nwb":
            _check_processing_dependencies()
            from ..pipeline.nwb import run_nwb_conversion

            for session_name in resolve_sessions(targets, config=config):
                run_nwb_conversion(
                    config.get_local_session_path(session_name),
                    kilosort_flag,
                    custom_map,
                )
        elif command == "to-pyal":
            _check_processing_dependencies()
            from ..pipeline.pyaldata import run_pyaldata_conversion

            for session_name in resolve_sessions(targets, config=config):
                run_pyaldata_conversion(
                    config.get_local_session_path(session_name),
                    kilosort_flag,
                    custom_map,
                )
        elif command == "ks":
            _check_processing_dependencies()
            from ..pipeline.batch import run_kilosort_batch

            run_kilosort_batch(targets)
        else:
            raise ValueError(f"Unknown pipeline command: {command}")

    _run_safely(f"bnd {command} {' '.join(targets)}", _work)


def run_cleanup_delete(config: Config, sessions: list[str]) -> None:
    def _work() -> None:
        for session_name in sessions:
            local_path = config.get_local_session_path(session_name)
            if not local_path.exists():
                rprint(f"[yellow]{session_name}: already absent locally.[/]")
                continue
            shutil.rmtree(local_path)
            rprint(f"[green]Deleted local session: {local_path}[/]")

    _run_safely(f"Delete local copies ({len(sessions)} session(s))", _work)


def run_cleanup_lighten(
    config: Config,
    sessions: list[str],
    *,
    upload_first: bool = False,
) -> None:
    def _work() -> None:
        for session_name in sessions:
            local_path = config.get_local_session_path(session_name)
            if upload_first:
                upload_session(session_name)

            reachable, unsynced = find_unsynced_local_files(config, session_name)
            if not reachable:
                rprint(f"[red]{session_name}: remote unavailable. Skipping lighten.[/]")
                continue
            if unsynced:
                rprint(
                    f"[red]{session_name}: {len(unsynced)} file(s) still missing on remote. "
                    "Skipping lighten to avoid data loss.[/]"
                )
                continue

            if local_path.exists():
                shutil.rmtree(local_path)
            download_session_light(session_name, max_size_MB=0)
            rprint(f"[green]Replaced {session_name} with light local copy.[/]")

    _run_safely(f"Lighten local copies ({len(sessions)} session(s))", _work)
