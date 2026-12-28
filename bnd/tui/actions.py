"""Action helpers and suspend-friendly command runners for the bnd TUI."""

from __future__ import annotations

import os
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import typer
from rich import print as rprint

from ..config import Config
from ..data_transfer import download_session, download_session_light, upload_session
from ..pipeline import _check_processing_dependencies
from ..resolve import is_animal, last_session, resolve_sessions
from .scanner import (
    BrowserEntry,
    audit_session_sync,
    current_animal,
    current_session,
)


@dataclass
class CleanupAudit:
    sessions: list[str]
    total_bytes: int
    remote_reachable: bool
    missing_by_session: dict[str, list[Path]] = field(default_factory=dict)
    mismatched_by_session: dict[str, list[Path]] = field(default_factory=dict)

    @property
    def total_missing(self) -> int:
        return sum(len(files) for files in self.missing_by_session.values())

    @property
    def total_mismatched(self) -> int:
        return sum(len(files) for files in self.mismatched_by_session.values())

    @property
    def total_unsynced(self) -> int:
        return self.total_missing + self.total_mismatched

    @property
    def unsynced_by_session(self) -> dict[str, list[Path]]:
        return {
            session: files
            for session in self.sessions
            if (
                files := self.missing_by_session.get(session, [])
                + self.mismatched_by_session.get(session, [])
            )
        }

    @property
    def can_lighten(self) -> bool:
        """Lighten is only safe when remote is reachable and no remote file differs in size/type."""
        return self.remote_reachable and self.total_mismatched == 0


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
    fallback = current_session(rel_path) or current_animal(rel_path)
    return [fallback] if fallback is not None else []


def _is_valid_session_dir(name: str, animal: str, datetime_pattern: str) -> bool:
    if not name.startswith(f"{animal}_"):
        return False
    try:
        datetime.strptime(name[len(animal) + 1 :], datetime_pattern)
        return True
    except ValueError:
        return False


def resolve_local_sessions_for_cleanup(config: Config, targets: list[str]) -> list[str]:
    """Expand animal/session targets into existing local sessions without crashing on stray dirs."""
    resolved: list[str] = []
    for target in targets:
        try:
            if is_animal(target):
                animal_dir = config.get_local_animal_path(target)
                if animal_dir.is_dir():
                    resolved.extend(
                        sorted(
                            e.name
                            for e in os.scandir(animal_dir)
                            if e.is_dir(follow_symlinks=False)
                            and _is_valid_session_dir(e.name, target, config.datetime_pattern)
                        )
                    )
            elif len(target) > 4 and config.get_local_session_path(target).is_dir():
                resolved.append(target)
        except OSError:
            continue
    return list(dict.fromkeys(resolved))


def audit_local_cleanup(
    config: Config,
    targets: list[str],
    *,
    cancel_event: threading.Event | None = None,
) -> CleanupAudit | None:
    """Compute local bytes and missing/mismatched remote files for cleanup targets.

    Returns `None` if cancelled via `cancel_event`.
    """
    sessions = resolve_local_sessions_for_cleanup(config, targets)
    total_bytes = 0
    remote_reachable = True
    missing_by_session: dict[str, list[Path]] = {}
    mismatched_by_session: dict[str, list[Path]] = {}

    for session in sessions:
        if cancel_event is not None and cancel_event.is_set():
            return None
        res = audit_session_sync(config, session, cancel_event=cancel_event)
        if res.cancelled:
            return None
        total_bytes += res.local_bytes
        if not res.remote_reachable:
            remote_reachable = False
        if res.missing_on_remote:
            missing_by_session[session] = res.missing_on_remote
        if res.mismatched_on_remote:
            mismatched_by_session[session] = res.mismatched_on_remote

    return CleanupAudit(
        sessions=sessions,
        total_bytes=total_bytes,
        remote_reachable=remote_reachable,
        missing_by_session=missing_by_session,
        mismatched_by_session=mismatched_by_session,
    )


def _pause_before_return() -> None:
    try:
        input("\nPress Enter to return to bnd...")
    except (EOFError, KeyboardInterrupt):
        pass


def _run_safely(header: str, fn: Callable[[], None]) -> None:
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
        for session_name in resolve_sessions(targets, remote=True, fuzzy=True, config=config):
            download_session(session_name, file_extension, max_size_mb, do_video)

    _run_safely(f"bnd dl {' '.join(targets)}", _work)


def run_download_light(
    config: Config,
    targets: list[str],
    *,
    max_size_mb: float = 0.0,
) -> None:
    def _work() -> None:
        for session_name in resolve_sessions(targets, remote=True, fuzzy=True, config=config):
            download_session_light(session_name, max_size_mb)

    _run_safely(f"bnd dl-light {' '.join(targets)}", _work)


def run_upload(config: Config, targets: list[str]) -> None:
    def _work() -> None:
        for session_name in resolve_sessions(targets, pick=last_session, config=config):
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
            return

        _check_processing_dependencies()
        if command == "ks":
            from ..pipeline.batch import run_kilosort_batch

            run_kilosort_batch(targets)
            return

        if command == "to-nwb":
            from ..pipeline.nwb import run_nwb_conversion as convert
        elif command == "to-pyal":
            from ..pipeline.pyaldata import run_pyaldata_conversion as convert
        else:
            raise ValueError(f"Unknown pipeline command: {command}")

        for session_name in resolve_sessions(targets, config=config):
            convert(config.get_local_session_path(session_name), kilosort_flag, custom_map)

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


def _lighten_session(config: Config, session_name: str, *, upload_first: bool) -> None:
    check = audit_session_sync(config, session_name)
    if not check.remote_reachable:
        rprint(f"[red]{session_name}: remote unavailable. Skipping lighten.[/]")
        return
    if check.mismatched_on_remote:
        rprint(
            f"[red]{session_name}: {len(check.mismatched_on_remote)} local file(s) "
            "differ in size/type from remote (`bnd up` does not overwrite existing "
            "remote files). Skipping lighten to avoid data loss.[/]"
        )
        return

    if check.missing_on_remote:
        if not upload_first:
            rprint(
                f"[red]{session_name}: {len(check.missing_on_remote)} file(s) missing on remote. "
                "Skipping lighten to avoid data loss.[/]"
            )
            return
        upload_session(session_name)
        check = audit_session_sync(config, session_name)
        if not check.remote_reachable:
            rprint(f"[red]{session_name}: remote unavailable. Skipping lighten.[/]")
            return
        if check.missing_on_remote or check.mismatched_on_remote:
            n_bad = len(check.missing_on_remote) + len(check.mismatched_on_remote)
            rprint(
                f"[red]{session_name}: {n_bad} file(s) still missing or mismatched on remote. "
                "Skipping lighten to avoid data loss.[/]"
            )
            return

    local_path = config.get_local_session_path(session_name)
    if local_path.exists():
        shutil.rmtree(local_path)
    download_session_light(session_name, max_size_MB=0)
    rprint(f"[green]Replaced {session_name} with light local copy.[/]")


def run_cleanup_lighten(
    config: Config,
    sessions: list[str],
    *,
    upload_first: bool = False,
) -> None:
    def _work() -> None:
        for session_name in sessions:
            _lighten_session(config, session_name, upload_first=upload_first)

    _run_safely(f"Lighten local copies ({len(sessions)} session(s))", _work)
