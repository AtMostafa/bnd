"""Action helpers and suspend-friendly command runners for the bnd TUI."""

from __future__ import annotations

import base64
import os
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


def _is_ssh_session() -> bool:
    return bool(
        os.environ.get("SSH_CONNECTION")
        or os.environ.get("SSH_TTY")
        or os.environ.get("SSH_CLIENT")
    )


def _run_clipboard_cmd(
    cmd: list[str],
    text: str,
    *,
    env: dict[str, str] | None = None,
    as_bytes: bool = True,
) -> bool:
    if shutil.which(cmd[0]) is None:
        return False
    try:
        if as_bytes:
            subprocess.run(
                cmd,
                input=text.encode("utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=3,
                env=env,
            )
        else:
            subprocess.run(
                cmd,
                input=text,
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=3,
                env=env,
            )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _send_osc52(text: str, app: Any = None) -> bool:
    """Send an OSC 52 clipboard sequence (with tmux/screen passthrough when needed)."""
    b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
    if os.environ.get("TMUX"):
        seq = f"\x1bPtmux;\x1b\x1b]52;c;{b64}\a\x1b\\"
    elif os.environ.get("STY"):
        seq = f"\x1bP\x1b]52;c;{b64}\a\x1b\\"
    else:
        seq = f"\x1b]52;c;{b64}\a"

    if app is not None:
        driver = getattr(app, "_driver", None)
        if driver is not None:
            driver.write(seq)
            if hasattr(driver, "flush"):
                driver.flush()
            app._clipboard = text
            return True
        if hasattr(app, "copy_to_clipboard"):
            app.copy_to_clipboard(text)
            return True
    return False


def copy_to_clipboard(text: str, app: Any = None) -> tuple[bool, str]:
    """Copy `text` to the user's clipboard across local macOS/Linux/Windows, tmux, and SSH."""
    if _is_ssh_session():
        tmux_ok = False
        if os.environ.get("TMUX"):
            tmux_ok = _run_clipboard_cmd(["tmux", "load-buffer", "-w", "-"], text)
        osc_ok = _send_osc52(text, app=app)
        if osc_ok or tmux_ok:
            return (True, "OSC 52")
        return (False, "no terminal clipboard available over SSH")

    system = platform.system()
    if system == "Darwin":
        env = {**os.environ, "LANG": os.environ.get("LANG") or "en_US.UTF-8"}
        if _run_clipboard_cmd(["pbcopy"], text, env=env):
            return (True, "pbcopy")
        if _run_clipboard_cmd(
            [
                "osascript",
                "-e",
                "on run argv",
                "-e",
                "set the clipboard to item 1 of argv",
                "-e",
                "end run",
                "--",
                text,
            ],
            "",
            env=env,
        ):
            return (True, "osascript")
    elif system == "Windows":
        if _run_clipboard_cmd(["clip"], text, as_bytes=False):
            return (True, "clip")
    else:
        candidates: list[list[str]] = []
        if os.environ.get("WAYLAND_DISPLAY"):
            candidates.append(["wl-copy"])
        if os.environ.get("DISPLAY"):
            candidates.extend(
                [
                    ["xclip", "-selection", "clipboard"],
                    ["xsel", "--clipboard", "--input"],
                ]
            )
        for cmd in candidates:
            if _run_clipboard_cmd(cmd, text):
                return (True, cmd[0])

    if _send_osc52(text, app=app):
        return (True, "OSC 52")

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
