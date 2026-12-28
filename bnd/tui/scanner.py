"""Filesystem scanning, session badges, sizing, and preview helpers for the TUI.

Pure stdlib + `bnd.config` (zero Textual or processing dependencies) so it stays fast
and independently unit-testable.
"""

from __future__ import annotations

import fnmatch
import os
import stat
import threading
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from pathlib import Path

from ..config import Config

BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".bin",
        ".dat",
        ".npy",
        ".npz",
        ".mat",
        ".nwb",
        ".h5",
        ".hdf5",
        ".avi",
        ".mp4",
        ".mov",
        ".mkv",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".tif",
        ".tiff",
        ".bmp",
        ".pdf",
        ".zip",
        ".gz",
        ".bz2",
        ".xz",
        ".tar",
        ".7z",
        ".pkl",
        ".pickle",
        ".pt",
        ".pth",
        ".onnx",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".pyc",
    }
)

_SYNC_STYLES: dict[str, str] = {"L+R": "green", "L": "cyan", "R": "yellow"}
_TAG_STYLES: dict[str, str] = {"ep": "magenta", "ks": "blue", "nwb": "cyan", "pyal": "green"}


class EntryKind(str, Enum):
    PARENT = "parent"
    ANIMAL = "animal"
    SESSION = "session"
    DIR = "dir"
    FILE = "file"


@dataclass(frozen=True)
class SessionBadges:
    in_local: bool = False
    in_remote: bool = False
    has_ephys: bool = False
    has_ksort: bool = False
    has_nwb: bool = False
    has_pyal: bool = False

    def sync_label(self) -> str:
        if self.in_local and self.in_remote:
            return "L+R"
        if self.in_local:
            return "L"
        if self.in_remote:
            return "R"
        return ""

    def content_tags(self) -> list[str]:
        flags = (
            (self.has_ephys, "ep"),
            (self.has_ksort, "ks"),
            (self.has_nwb, "nwb"),
            (self.has_pyal, "pyal"),
        )
        return [tag for enabled, tag in flags if enabled]

    def format_rich(self) -> str:
        parts: list[str] = []
        sync = self.sync_label()
        if sync:
            parts.append(f"[{_SYNC_STYLES[sync]}]{sync}[/]")
        for tag in self.content_tags():
            parts.append(f"[{_TAG_STYLES[tag]}]{tag}[/]")
        return " ".join(parts)


@dataclass
class BrowserEntry:
    name: str
    kind: EntryKind
    path: Path | None
    rel_path: Path
    size_bytes: int | None = None
    badges: SessionBadges | None = None
    selectable: bool = False
    target_name: str | None = None


@dataclass
class ScanResult:
    """Outcome of scanning a pane at a given relative path under `raw/`."""

    status: str  # "ok", "missing", "offline"
    entries: list[BrowserEntry]
    error: str | None = None


@dataclass
class SessionSyncResult:
    """Single-pass audit comparing a local session's files against its remote copy."""

    remote_reachable: bool
    local_bytes: int
    missing_on_remote: list[Path]
    mismatched_on_remote: list[Path]
    cancelled: bool = False


def current_animal(rel_path: Path) -> str | None:
    """Return the animal name if `rel_path` is at or below an animal folder."""
    return rel_path.parts[0] if len(rel_path.parts) >= 1 else None


def current_session(rel_path: Path) -> str | None:
    """Return the session name if `rel_path` is at or below a session folder."""
    return rel_path.parts[1] if len(rel_path.parts) >= 2 else None


def format_size(num_bytes: int | None) -> str:
    """Format byte counts concisely (e.g. `512B`, `1.4K`, `48.6G`), or `—` when unknown."""
    if num_bytes is None:
        return "—"
    if num_bytes < 1024:
        return f"{num_bytes}B"
    value = float(num_bytes)
    for unit in ("K", "M", "G", "T", "P"):
        value /= 1024.0
        if value < 100.0:
            return f"{value:.1f}{unit}"
        if value < 1024.0:
            return f"{value:.0f}{unit}"
    return f"{value:.1f}E"


def _is_dir_safe(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _entry_is_dir(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


def _entry_file_size(entry: os.DirEntry[str]) -> int | None:
    try:
        return entry.stat(follow_symlinks=False).st_size
    except OSError:
        return None


def _scandir_dir_names(path: Path) -> set[str]:
    if not _is_dir_safe(path):
        return set()
    try:
        with os.scandir(path) as it:
            return {e.name for e in it if _entry_is_dir(e)}
    except OSError:
        return set()


def _session_sort_key(name: str, datetime_pattern: str) -> tuple[int, datetime | str]:
    try:
        return (0, datetime.strptime(name[5:], datetime_pattern))
    except (ValueError, IndexError):
        return (1, name.lower())


def detect_session_badges(
    session_path: Path, *, in_local: bool = False, in_remote: bool = False
) -> SessionBadges:
    """Shallow single-scandir check for ephys gate, kilosort, NWB, and pyaldata outputs."""
    has_ephys = False
    has_ksort = False
    has_nwb = False
    has_pyal = False

    try:
        with os.scandir(session_path) as it:
            for entry in it:
                lower = entry.name.lower()
                if _entry_is_dir(entry):
                    if fnmatch.fnmatch(lower, "*_g?"):
                        has_ephys = True
                    if "_ksort" in lower:
                        has_ksort = True
                elif lower.endswith(".nwb"):
                    has_nwb = True
                elif lower.endswith(".mat") and "_pyaldata" in lower:
                    has_pyal = True
    except OSError:
        pass

    return SessionBadges(
        in_local=in_local,
        in_remote=in_remote,
        has_ephys=has_ephys,
        has_ksort=has_ksort,
        has_nwb=has_nwb,
        has_pyal=has_pyal,
    )


def list_pane_entries(
    root_raw: Path,
    counterpart_raw: Path | None,
    rel_path: Path,
    *,
    is_local: bool,
    datetime_pattern: str = "%Y_%m_%d_%H_%M",
    size_cache: dict[Path, int] | None = None,
    badge_cache: dict[Path, SessionBadges] | None = None,
) -> ScanResult:
    """List entries for one pane at `rel_path` under `root_raw`.

    - Depth 0 (`Path(".")`): Animals under `raw/`
    - Depth 1 (`Path("<animal>")`): Sessions under `raw/<animal>/`
    - Depth 2+ (`Path("<animal>/<session>/...")`): Session files & subfolders
    """
    cache = size_cache if size_cache is not None else {}
    badges_map = badge_cache if badge_cache is not None else {}

    if not _is_dir_safe(root_raw):
        return ScanResult(status="offline", entries=[], error=f"Unavailable: {root_raw}")

    depth = len(rel_path.parts)
    current_dir = root_raw if depth == 0 else root_raw / rel_path
    if not _is_dir_safe(current_dir):
        return ScanResult(status="missing", entries=[])

    entries: list[BrowserEntry] = []
    if depth > 0:
        parent_rel = Path(".") if depth == 1 else rel_path.parent
        entries.append(BrowserEntry(name="..", kind=EntryKind.PARENT, path=None, rel_path=parent_rel))

    counterpart_names: set[str] = set()
    if counterpart_raw is not None and depth in (0, 1):
        counterpart_dir = counterpart_raw if depth == 0 else counterpart_raw / rel_path
        counterpart_names = _scandir_dir_names(counterpart_dir)

    try:
        raw_entries = list(os.scandir(current_dir))
    except OSError as exc:
        return ScanResult(status="offline", entries=[], error=str(exc))

    dir_entries = [e for e in raw_entries if _entry_is_dir(e)]

    if depth in (0, 1):
        kind = EntryKind.ANIMAL if depth == 0 else EntryKind.SESSION
        sort_key = (
            (lambda e: e.name.lower())
            if depth == 0
            else (lambda e: _session_sort_key(e.name, datetime_pattern))
        )
        for e in sorted(dir_entries, key=sort_key):
            p = Path(e.path)
            in_other = e.name in counterpart_names
            in_local = is_local or in_other
            in_remote = (not is_local) or in_other
            cached = badges_map.get(p) if depth == 1 else None
            badges = (
                replace(cached, in_local=in_local, in_remote=in_remote)
                if cached is not None
                else SessionBadges(in_local=in_local, in_remote=in_remote)
            )
            entries.append(
                BrowserEntry(
                    name=e.name,
                    kind=kind,
                    path=p,
                    rel_path=Path(e.name) if depth == 0 else rel_path / e.name,
                    size_bytes=cache.get(p),
                    badges=badges,
                    selectable=True,
                    target_name=e.name,
                )
            )
    else:
        file_entries = [e for e in raw_entries if not _entry_is_dir(e)]
        for e in sorted(dir_entries, key=lambda e: e.name.lower()):
            p = Path(e.path)
            entries.append(
                BrowserEntry(
                    name=f"{e.name}/",
                    kind=EntryKind.DIR,
                    path=p,
                    rel_path=rel_path / e.name,
                    size_bytes=cache.get(p),
                )
            )
        for e in sorted(file_entries, key=lambda e: e.name.lower()):
            entries.append(
                BrowserEntry(
                    name=e.name,
                    kind=EntryKind.FILE,
                    path=Path(e.path),
                    rel_path=rel_path / e.name,
                    size_bytes=_entry_file_size(e),
                )
            )

    return ScanResult(status="ok", entries=entries)


def _walk_files(
    root: Path, *, cancel_event: threading.Event | None = None
) -> list[tuple[Path, int]] | None:
    """Recursively collect `(path, size_bytes)` for regular files under `root`, or `None` if cancelled."""
    files: list[tuple[Path, int]] = []
    stack: list[Path] = [root]
    steps = 0

    while stack:
        if cancel_event is not None and cancel_event.is_set():
            return None
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    steps += 1
                    if steps % 64 == 0 and cancel_event is not None and cancel_event.is_set():
                        return None
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            files.append((Path(entry.path), entry.stat(follow_symlinks=False).st_size))
                    except OSError:
                        continue
        except OSError:
            continue

    return files


def dir_size_bytes(
    path: Path, *, cancel_event: threading.Event | None = None
) -> int | None:
    """Recursively sum file sizes under `path`. Returns `None` if cancelled."""
    files = _walk_files(path, cancel_event=cancel_event)
    return None if files is None else sum(size for _, size in files)


def audit_session_sync(
    config: Config,
    session_name: str,
    *,
    cancel_event: threading.Event | None = None,
) -> SessionSyncResult:
    """Walk `session_name` locally once and verify each file exists on remote with matching type & size.

    Distinguishes files missing on remote (uploadable via `bnd up`) from files that already exist
    on remote with a different type or byte size (which `bnd up` will NOT overwrite).
    """
    local_session = config.get_local_session_path(session_name)
    remote_raw = config.REMOTE_PATH / "raw"
    if not _is_dir_safe(local_session):
        return SessionSyncResult(_is_dir_safe(remote_raw), 0, [], [])

    local_entries = _walk_files(local_session, cancel_event=cancel_event)
    if local_entries is None:
        return SessionSyncResult(False, 0, [], [], cancelled=True)

    local_bytes = sum(size for _, size in local_entries)
    all_local_paths = [p for p, _ in local_entries]
    if not _is_dir_safe(remote_raw):
        return SessionSyncResult(False, local_bytes, all_local_paths, [])

    missing: list[Path] = []
    mismatched: list[Path] = []
    for idx, (local_file, local_size) in enumerate(local_entries):
        if idx % 32 == 0 and cancel_event is not None and cancel_event.is_set():
            return SessionSyncResult(False, 0, [], [], cancelled=True)
        remote_file = config.convert_to_remote(local_file)
        try:
            remote_stat = remote_file.lstat()
        except FileNotFoundError:
            missing.append(local_file)
        except OSError:
            return SessionSyncResult(False, local_bytes, all_local_paths, [])
        else:
            if not stat.S_ISREG(remote_stat.st_mode) or remote_stat.st_size != local_size:
                mismatched.append(local_file)

    return SessionSyncResult(True, local_bytes, missing, mismatched)


def find_unsynced_local_files(config: Config, session_name: str) -> tuple[bool, list[Path]]:
    """Return `(remote_reachable, unsynced_files)` for `session_name`.

    Includes both files missing on remote and files whose remote counterpart differs in
    type or byte size.
    """
    res = audit_session_sync(config, session_name)
    return (res.remote_reachable, res.missing_on_remote + res.mismatched_on_remote)


def read_file_preview(path: Path, *, max_bytes: int = 65_536) -> tuple[bool, str]:
    """Read up to `max_bytes` of a text file for preview, guarding against binaries and special files."""
    if path.suffix.lower() in BINARY_EXTENSIONS:
        return (False, f"Binary file ({path.suffix}) — preview not supported.")

    try:
        st = path.stat()
        if not stat.S_ISREG(st.st_mode):
            return (False, "Not a regular file — preview not supported.")
        with open(path, "rb") as f:
            sample = f.read(max_bytes)
    except OSError as exc:
        return (False, f"Could not read file: {exc}")

    if b"\x00" in sample:
        return (False, "Binary file detected — preview not supported.")

    text = sample.decode("utf-8", errors="replace")
    if st.st_size > max_bytes:
        text += f"\n\n[... truncated at {format_size(max_bytes)} of {format_size(st.st_size)} ...]"
    return (True, text)
