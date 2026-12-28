"""Unit and headless Textual Pilot tests for the interactive `bnd` dual-pane TUI."""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from bnd.cli import app as cli_app
from bnd.config import Config
from bnd.tui import launch_tui
from bnd.tui.actions import (
    audit_local_cleanup,
    extract_targets,
    run_cleanup_delete,
    run_cleanup_lighten,
)
from bnd.tui.app import BndApp
from bnd.tui.modals import (
    CleanupModal,
    DownloadLightModal,
    DownloadOptionsModal,
    FilePreviewModal,
    HelpModal,
    PipelineModal,
    UploadConfirmModal,
)
from bnd.tui.scanner import (
    BrowserEntry,
    EntryKind,
    audit_session_sync,
    detect_session_badges,
    dir_size_bytes,
    find_unsynced_local_files,
    format_size,
    list_pane_entries,
    read_file_preview,
)

from .conftest import A1, A2, A3, B1, R1


@pytest.fixture
def rich_config(tmp_path):
    """Fake local + remote tree with files, ephys gates, ksort, nwb, pyaldata, and .meta files."""
    local_raw = tmp_path / "local" / "raw"
    remote_raw = tmp_path / "remote" / "raw"

    # Local sessions: A1 (synced), A2 (synced + extra unsynced file), B1 (synced), R1 (synced)
    # Local-only animal: M003 (empty)
    for s in (A1, A2, B1, R1):
        (local_raw / s[:4] / s).mkdir(parents=True)
    (local_raw / "M003").mkdir(parents=True)

    # Remote sessions: A1, A2 (ephys + ksort + nwb + pyal), A3 (remote-only ephys), B1, R1
    for s in (A1, A2, A3, B1, R1):
        (remote_raw / s[:4] / s).mkdir(parents=True)

    # Populate A1 (synced on both sides)
    (local_raw / "M001" / A1 / "notes.txt").write_text("hello world\nline 2\n", newline="\n")
    (remote_raw / "M001" / A1 / "notes.txt").write_text("hello world\nline 2\n", newline="\n")
    (local_raw / "M001" / A1 / "raw.bin").write_bytes(b"\x00\x01\x02\x03" * 256)
    (remote_raw / "M001" / A1 / "raw.bin").write_bytes(b"\x00\x01\x02\x03" * 256)

    # Populate A2 (ephys + ksort + nwb + pyaldata on remote, unsynced file locally)
    (local_raw / "M001" / A2 / "unsynced.txt").write_text("only local")
    (remote_raw / "M001" / A2 / f"{A2}_g0").mkdir()
    (remote_raw / "M001" / A2 / f"{A2}_g0" / "probe.ap.meta").write_text("imDatPrb_type=0\nnSavedChans=385\n")
    (remote_raw / "M001" / A2 / f"{A2}_ksort").mkdir()
    (remote_raw / "M001" / A2 / f"{A2}.nwb").write_bytes(b"NWB" * 100)
    (remote_raw / "M001" / A2 / f"{A2}_pyaldata.mat").write_bytes(b"MAT" * 50)

    # Populate A3 (remote-only ephys)
    (remote_raw / "M001" / A3 / f"{A3}_g0").mkdir()
    (remote_raw / "M001" / A3 / "info.meta").write_text("nSavedChans=385\n")

    env = tmp_path / ".env"
    env.write_text(f"LOCAL_PATH = {tmp_path / 'local'}\nREMOTE_PATH = {tmp_path / 'remote'}\n")
    return Config(env)


# ---------------------------- scanner unit tests ----------------------------


def test_format_size():
    assert format_size(None) == "—"
    assert format_size(0) == "0B"
    assert format_size(512) == "512B"
    assert format_size(1536) == "1.5K"
    assert format_size(2 * 1024**3) == "2.0G"


def test_list_pane_entries_local_and_remote_sizing(rich_config):
    local_raw = rich_config.LOCAL_PATH / "raw"
    remote_raw = rich_config.REMOTE_PATH / "raw"

    # Level 0: animals
    res_local = list_pane_entries(local_raw, remote_raw, Path("."), is_local=True)
    assert res_local.status == "ok"
    names = [e.name for e in res_local.entries]
    assert names == ["M001", "M002", "M003", "R001"]
    m001 = next(e for e in res_local.entries if e.name == "M001")
    m003 = next(e for e in res_local.entries if e.name == "M003")
    assert m001.badges.sync_label() == "L+R"
    assert m003.badges.sync_label() == "L"

    # Level 2: session contents -> files have sizes on BOTH local and remote, remote dirs have None
    res_remote_a2 = list_pane_entries(remote_raw, local_raw, Path("M001") / A2, is_local=False)
    assert res_remote_a2.status == "ok"
    by_name = {e.name: e for e in res_remote_a2.entries}
    assert by_name[f"{A2}_g0/"].kind == EntryKind.DIR
    assert by_name[f"{A2}_g0/"].size_bytes is None  # never auto-sized on remote
    assert by_name[f"{A2}.nwb"].kind == EntryKind.FILE
    assert by_name[f"{A2}.nwb"].size_bytes == 300  # file size computed on remote


def test_detect_session_badges(rich_config):
    a2_remote = rich_config.get_remote_session_path(A2)
    badges = detect_session_badges(a2_remote, in_local=True, in_remote=True)
    assert badges.sync_label() == "L+R"
    assert badges.content_tags() == ["ep", "ks", "nwb", "pyal"]


def test_dir_size_bytes(rich_config):
    a1_local = rich_config.get_local_session_path(A1)
    size = dir_size_bytes(a1_local)
    assert size == len("hello world\nline 2\n") + 1024


def test_offline_remote_and_missing_subfolder(rich_config, tmp_path):
    missing_remote = tmp_path / "disconnected" / "raw"
    res = list_pane_entries(missing_remote, rich_config.LOCAL_PATH / "raw", Path("."), is_local=False)
    assert res.status == "offline"
    assert res.entries == []

    # A3 exists on remote but not locally -> local pane reports "missing"
    res_missing = list_pane_entries(
        rich_config.LOCAL_PATH / "raw",
        rich_config.REMOTE_PATH / "raw",
        Path("M001") / A3,
        is_local=True,
    )
    assert res_missing.status == "missing"


def test_read_file_preview_text_and_binary(rich_config):
    ok, text = read_file_preview(rich_config.get_local_session_path(A1) / "notes.txt")
    assert ok is True
    assert "hello world" in text

    ok_bin, msg = read_file_preview(rich_config.get_local_session_path(A1) / "raw.bin")
    assert ok_bin is False
    assert "Binary" in msg

    # Non-regular paths (directories and FIFOs) are rejected before open()
    ok_dir, msg_dir = read_file_preview(rich_config.get_local_session_path(A1))
    assert ok_dir is False
    assert "Not a regular file" in msg_dir

    if hasattr(os, "mkfifo"):
        fifo = rich_config.get_local_session_path(A1) / "pipe.txt"
        os.mkfifo(fifo)
        ok_fifo, msg_fifo = read_file_preview(fifo)
        assert ok_fifo is False
        assert "Not a regular file" in msg_fifo


def test_audit_rejects_remote_symlink_to_local(rich_config):
    local_notes = rich_config.get_local_session_path(A1) / "notes.txt"
    remote_notes = rich_config.get_remote_session_path(A1) / "notes.txt"
    remote_notes.unlink()
    try:
        remote_notes.symlink_to(local_notes)
    except OSError:
        pytest.skip("Symlink creation not permitted in this environment")

    res = audit_session_sync(rich_config, A1)
    assert res.remote_reachable is True
    assert [p.name for p in res.mismatched_on_remote] == ["notes.txt"]
    audit = audit_local_cleanup(rich_config, [A1])
    assert audit is not None
    assert audit.can_lighten is False


def test_find_unsynced_local_files(rich_config):
    reachable, unsynced_a1 = find_unsynced_local_files(rich_config, A1)
    assert reachable is True
    assert unsynced_a1 == []

    reachable, unsynced_a2 = find_unsynced_local_files(rich_config, A2)
    assert reachable is True
    assert [p.name for p in unsynced_a2] == ["unsynced.txt"]


# ---------------------------- actions unit tests ----------------------------


def test_extract_targets_priority():
    entry = BrowserEntry(
        name=A1,
        kind=EntryKind.SESSION,
        path=Path("/x"),
        rel_path=Path("M001") / A1,
        selectable=True,
        target_name=A1,
    )
    # Explicit selection wins
    assert extract_targets(Path("M001"), [A2, A1], entry) == [A2, A1]
    # Highlighted item next
    assert extract_targets(Path("M001"), [], entry) == [A1]
    # Open session when browsing files inside a session
    file_entry = BrowserEntry(name="notes.txt", kind=EntryKind.FILE, path=Path("/x/notes.txt"), rel_path=Path("M001") / A1 / "notes.txt")
    assert extract_targets(Path("M001") / A1, [], file_entry) == [A1]


def test_audit_local_cleanup_and_delete(rich_config):
    audit = audit_local_cleanup(rich_config, [A1, A2])
    assert audit.sessions == [A1, A2]
    assert audit.remote_reachable is True
    assert audit.total_unsynced == 1
    assert audit.total_bytes > 0

    with patch("bnd.tui.actions._pause_before_return"):
        run_cleanup_delete(rich_config, [A1])
    assert not rich_config.get_local_session_path(A1).exists()
    assert rich_config.get_remote_session_path(A1).exists()


def test_run_cleanup_lighten_refuses_unsynced_without_upload(rich_config):
    with (
        patch("bnd.tui.actions._pause_before_return"),
        patch("bnd.tui.actions.download_session_light") as dl_light,
    ):
        run_cleanup_lighten(rich_config, [A2], upload_first=False)
    dl_light.assert_not_called()
    assert (rich_config.get_local_session_path(A2) / "unsynced.txt").exists()


def test_audit_detects_truncated_remote_copy_and_blocks_lighten(rich_config):
    # Truncate remote copy of A1/notes.txt so it exists on remote with fewer bytes
    (rich_config.get_remote_session_path(A1) / "notes.txt").write_text("short", newline="\n")

    res = audit_session_sync(rich_config, A1)
    assert res.remote_reachable is True
    assert res.missing_on_remote == []
    assert [p.name for p in res.mismatched_on_remote] == ["notes.txt"]

    audit = audit_local_cleanup(rich_config, [A1])
    assert audit is not None
    assert audit.total_mismatched == 1
    assert audit.can_lighten is False

    # Even with upload_first=True, lighten refuses because `upload_session` won't overwrite remote
    with (
        patch("bnd.tui.actions._pause_before_return"),
        patch("bnd.tui.actions.upload_session") as up,
        patch("bnd.tui.actions.download_session_light") as dl_light,
    ):
        run_cleanup_lighten(rich_config, [A1], upload_first=True)
    up.assert_not_called()
    dl_light.assert_not_called()
    assert (rich_config.get_local_session_path(A1) / "notes.txt").read_text() == "hello world\nline 2\n"


def test_cleanup_ignores_non_session_sibling_directory(rich_config):
    # A stray non-session folder under M001 must not crash cleanup resolution
    (rich_config.LOCAL_PATH / "raw" / "M001" / "backup").mkdir()

    audit_session = audit_local_cleanup(rich_config, [A1])
    assert audit_session is not None
    assert audit_session.sessions == [A1]

    audit_animal = audit_local_cleanup(rich_config, ["M001"])
    assert audit_animal is not None
    assert audit_animal.sessions == [A1, A2]


def test_tui_clears_stale_entries_while_directory_scan_pending(rich_config):
    gate = threading.Event()
    real_list = list_pane_entries

    def slow_list(root_raw, counterpart_raw, rel_path, **kwargs):
        if rel_path == Path("M001"):
            gate.wait(timeout=5)
        return real_list(root_raw, counterpart_raw, rel_path, **kwargs)

    async def scenario():
        app = BndApp(rich_config)
        with patch("bnd.tui.pane.list_pane_entries", side_effect=slow_list):
            async with app.run_test(size=(120, 36)) as pilot:
                await _wait_for_workers(pilot, app)
                assert app.local_pane.highlighted_entry().name == "M001"

                # Start navigating into M001 while scan is blocked on `gate`
                await pilot.press("l")
                await pilot.pause()
                assert app.rel_path == Path("M001")
                assert app.local_pane.status == "loading"
                assert app.local_pane.visible_entries == []
                assert app.local_pane.highlighted_entry() is None
                # Actions must not target stale entries from /raw while loading
                await pilot.press("d")
                assert not isinstance(app.screen, DownloadOptionsModal)

                # Unblock scan and verify entries appear
                gate.set()
                await _wait_for_workers(pilot, app)
                assert app.local_pane.status == "ok"
                assert [e.name for e in app.local_pane.visible_entries] == ["..", A1, A2]

    asyncio.run(scenario())


def test_tui_cleanup_audit_runs_async_and_can_be_cancelled(rich_config):
    gate = threading.Event()
    started = threading.Event()
    real_audit = audit_local_cleanup

    def slow_audit(cfg, targets, *, cancel_event=None):
        started.set()
        gate.wait(timeout=5)
        return real_audit(cfg, targets, cancel_event=cancel_event)

    async def scenario():
        app = BndApp(rich_config)
        with patch("bnd.tui.app.audit_local_cleanup", side_effect=slow_audit):
            async with app.run_test(size=(120, 36)) as pilot:
                await _wait_for_workers(pilot, app)

                await pilot.press("x")
                await pilot.pause()
                assert started.is_set()
                assert not isinstance(app.screen, CleanupModal)

                # Cancel the in-flight audit with Esc before it finishes
                await pilot.press("escape")
                await pilot.pause()
                gate.set()
                await _wait_for_workers(pilot, app)
                assert not isinstance(app.screen, CleanupModal)

    asyncio.run(scenario())


def test_tui_preview_runs_async_and_can_be_cancelled(rich_config):
    gate = threading.Event()
    started = threading.Event()
    real_preview = read_file_preview

    def slow_preview(path):
        started.set()
        gate.wait(timeout=5)
        return real_preview(path)

    async def scenario():
        app = BndApp(rich_config)
        with patch("bnd.tui.app.read_file_preview", side_effect=slow_preview):
            async with app.run_test(size=(120, 36)) as pilot:
                await _wait_for_workers(pilot, app)
                await pilot.press("l")
                await _wait_for_workers(pilot, app)
                await pilot.press("j", "l")  # enter A1
                await _wait_for_workers(pilot, app)
                await pilot.press("j", "v")  # preview notes.txt
                await pilot.pause()
                assert started.is_set()
                assert not isinstance(app.screen, FilePreviewModal)

                # Cancel pending preview with Esc before read finishes
                await pilot.press("escape")
                await pilot.pause()
                gate.set()
                await _wait_for_workers(pilot, app)
                assert not isinstance(app.screen, FilePreviewModal)

    asyncio.run(scenario())


def test_tui_cleanup_modal_blocks_lighten_on_mismatched_remote(rich_config):
    (rich_config.get_remote_session_path(A1) / "notes.txt").write_text("short", newline="\n")

    async def scenario():
        app = BndApp(rich_config)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_workers(pilot, app)
            await pilot.press("l")
            await _wait_for_workers(pilot, app)
            await pilot.press("j")  # highlight A1
            await pilot.press("x")
            await _wait_for_workers(pilot, app)
            assert isinstance(app.screen, CleanupModal)
            assert app.screen.query_one("#mode-lighten").disabled is True
            assert app.screen.query_one("#mode-delete").value is True
            assert app.screen.query_one("#typed-confirm-row").display is True
            await pilot.press("escape")

    asyncio.run(scenario())


def test_tui_print_names_and_quit_shared_selection(rich_config):
    async def scenario():
        app = BndApp(rich_config)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_workers(pilot, app)
            await pilot.press("l")
            await _wait_for_workers(pilot, app)
            # Select A1 and A2 in Remote pane, switch to Local pane, then press y
            await pilot.press("tab", "j", "space", "space")
            assert app.selected_targets == [A1, A2]
            await pilot.press("tab")
            assert app.active_side == "local"
            await pilot.press("y")
            await pilot.pause()
        assert app.return_value == f"{A1} {A2}"

    asyncio.run(scenario())


def test_tui_print_paths_and_quit(rich_config):
    async def scenario():
        app = BndApp(rich_config)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_workers(pilot, app)
            await pilot.press("l")
            await _wait_for_workers(pilot, app)
            await pilot.press("j", "space", "space", "Y")
            await pilot.pause()
        expected = "\n".join(
            [
                str(rich_config.get_local_session_path(A1)),
                str(rich_config.get_local_session_path(A2)),
            ]
        )
        assert app.return_value == expected

    asyncio.run(scenario())


def test_launch_tui_prints_returned_output(rich_config, capsys):
    with (
        patch("bnd.tui._load_config", return_value=rich_config),
        patch("bnd.tui.app.BndApp.run", return_value=f"{A1} {A2}"),
    ):
        launch_tui()
    assert capsys.readouterr().out == f"{A1} {A2}\n"


def test_tui_cursor_wraps_around_in_local_and_remote(rich_config):
    async def scenario():
        app = BndApp(rich_config)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_workers(pilot, app)

            # Local pane: M001, M002, M003, R001
            assert app.local_pane.highlighted_entry().name == "M001"
            await pilot.press("k")
            assert app.local_pane.highlighted_entry().name == "R001"
            await pilot.press("j")
            assert app.local_pane.highlighted_entry().name == "M001"
            await pilot.press("up")
            assert app.local_pane.highlighted_entry().name == "R001"
            await pilot.press("down")
            assert app.local_pane.highlighted_entry().name == "M001"

            # Remote pane: M001, M002, R001
            await pilot.press("tab")
            assert app.remote_pane.highlighted_entry().name == "M001"
            await pilot.press("k")
            assert app.remote_pane.highlighted_entry().name == "R001"
            await pilot.press("j")
            assert app.remote_pane.highlighted_entry().name == "M001"
            await pilot.press("up")
            assert app.remote_pane.highlighted_entry().name == "R001"
            await pilot.press("down")
            assert app.remote_pane.highlighted_entry().name == "M001"

    asyncio.run(scenario())


# ---------------------------- CLI bare invocation ----------------------------


def test_bare_bnd_non_tty_prints_help():
    runner = CliRunner()
    result = runner.invoke(cli_app, [])
    assert result.exit_code == 0, result.output
    assert "Usage:" in result.output
    assert "Data Transfer" in result.output


# ---------------------------- Textual Pilot integration tests ----------------------------


async def _wait_for_workers(pilot, app: BndApp) -> None:
    await pilot.pause()
    await app.workers.wait_for_complete()
    await pilot.pause()


def test_tui_linked_navigation_and_selection(rich_config):
    async def scenario():
        app = BndApp(rich_config)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_workers(pilot, app)

            # Both panes start at raw/ (animals)
            assert app.rel_path == Path(".")
            assert app.active_side == "local"
            assert [e.name for e in app.local_pane.visible_entries] == ["M001", "M002", "M003", "R001"]
            assert [e.name for e in app.remote_pane.visible_entries] == ["M001", "M002", "R001"]

            # Local sizes computed automatically; remote dirs remain None
            m001_local = app.local_pane.visible_entries[0]
            m001_remote = app.remote_pane.visible_entries[0]
            assert m001_local.size_bytes is not None and m001_local.size_bytes > 0
            assert m001_remote.size_bytes is None

            # Enter M001 -> BOTH panes navigate into M001 together
            await pilot.press("l")
            await _wait_for_workers(pilot, app)
            assert app.rel_path == Path("M001")
            assert [e.name for e in app.local_pane.visible_entries] == ["..", A1, A2]
            assert [e.name for e in app.remote_pane.visible_entries] == ["..", A1, A2, A3]

            # Badges populated on A2 remote
            a2_remote = next(e for e in app.remote_pane.visible_entries if e.name == A2)
            assert a2_remote.badges.content_tags() == ["ep", "ks", "nwb", "pyal"]

            # Switch to remote pane, select A1 and A2 with Space
            await pilot.press("tab")
            assert app.active_side == "remote"
            await pilot.press("j")  # move from .. to A1
            await pilot.press("space")  # select A1 and advance to A2
            await pilot.press("space")  # select A2 and advance to A3
            assert app.remote_pane.selected_targets == [A1, A2]

            # Enter remote-only session A3 -> remote shows contents, local shows "missing"
            await pilot.press("l")
            await _wait_for_workers(pilot, app)
            assert app.rel_path == Path("M001") / A3
            assert app.remote_pane.status == "ok"
            assert app.local_pane.status == "missing"

            # Go back up -> both panes return to M001 together, cursor lands on A3
            await pilot.press("h")
            await _wait_for_workers(pilot, app)
            assert app.rel_path == Path("M001")
            assert app.local_pane.status == "ok"
            assert app.remote_pane.highlighted_entry().name == A3

            # Live filter with /
            await pilot.press("slash")
            await pilot.press("_", "0", "2", "_")
            await pilot.press("enter")
            assert [e.name for e in app.remote_pane.visible_entries] == ["..", A2]

            # Esc clears filter first, second Esc clears selections
            await pilot.press("escape")
            assert len(app.remote_pane.visible_entries) == 4
            assert app.remote_pane.selected_targets == [A1, A2]
            await pilot.press("escape")
            assert app.remote_pane.selected_targets == []

            # Toggle select all with `a` and deselect all with `a`
            await pilot.press("a")
            assert app.remote_pane.selected_targets == [A1, A2, A3]
            await pilot.press("a")
            assert app.remote_pane.selected_targets == []

            # On-demand remote folder sizing with `s`
            await pilot.press("g", "j")  # highlight A1 on remote
            assert app.remote_pane.highlighted_entry().size_bytes is None
            await pilot.press("s")
            await _wait_for_workers(pilot, app)
            assert app.remote_pane.highlighted_entry().size_bytes == len("hello world\nline 2\n") + 1024

            # Arrow keys Left / Right also navigate linked panes
            await pilot.press("right")
            await _wait_for_workers(pilot, app)
            assert app.rel_path == Path("M001") / A1
            await pilot.press("left")
            await _wait_for_workers(pilot, app)
            assert app.rel_path == Path("M001")

    asyncio.run(scenario())


def test_tui_modals_and_preview(rich_config):
    async def scenario():
        app = BndApp(rich_config)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_workers(pilot, app)

            # Help modal (includes Flags legend)
            await pilot.press("question_mark")
            assert isinstance(app.screen, HelpModal)
            for token in ("Flags column", "L / R / L+R", "ep", "ks", "nwb", "pyal"):
                assert token in HelpModal.HELP_TEXT
            await pilot.press("escape")

            # Download options modal
            await pilot.press("d")
            assert isinstance(app.screen, DownloadOptionsModal)
            await pilot.press("escape")

            # Download light modal
            await pilot.press("L")
            assert isinstance(app.screen, DownloadLightModal)
            await pilot.press("escape")

            # Upload confirm modal
            await pilot.press("u")
            assert isinstance(app.screen, UploadConfirmModal)
            await pilot.press("escape")

            # Pipeline modal
            await pilot.press("p")
            assert isinstance(app.screen, PipelineModal)
            await pilot.press("escape")

            # Cleanup modal (runs async audit, cancel focused by default)
            await pilot.press("x")
            await _wait_for_workers(pilot, app)
            assert isinstance(app.screen, CleanupModal)
            assert app.screen.focused.id == "cancel"
            await pilot.press("escape")

            # Preview text file inside M001 / A1
            await pilot.press("l")  # into M001
            await _wait_for_workers(pilot, app)
            await pilot.press("j", "l")  # into A1
            await _wait_for_workers(pilot, app)
            # Rows: .., notes.txt, raw.bin
            await pilot.press("j", "v")  # preview notes.txt
            await _wait_for_workers(pilot, app)
            assert isinstance(app.screen, FilePreviewModal)
            await pilot.press("escape")

    asyncio.run(scenario())


def test_tui_offline_remote_graceful(tmp_path):
    (tmp_path / "local" / "raw" / "M001" / A1).mkdir(parents=True)
    env = tmp_path / ".env"
    env.write_text(f"LOCAL_PATH = {tmp_path / 'local'}\nREMOTE_PATH = {tmp_path / 'missing_mount'}\n")
    cfg = Config(env)

    async def scenario():
        app = BndApp(cfg)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_workers(pilot, app)
            assert app.local_pane.status == "ok"
            assert app.remote_pane.status == "offline"
            # Attempting download notifies gracefully instead of crashing
            await pilot.press("d")
            assert not isinstance(app.screen, DownloadOptionsModal)

    asyncio.run(scenario())


def test_tui_modal_submission_and_cleanup_guardrail(rich_config):
    async def scenario():
        app = BndApp(rich_config)
        ran_calls: list[tuple] = []

        def fake_suspended(fn):
            fn()

        with (
            patch.object(app, "_run_suspended", side_effect=fake_suspended),
            patch(
                "bnd.tui.app.run_download",
                side_effect=lambda cfg, targets, **kw: ran_calls.append(("dl", targets, kw)),
            ),
            patch(
                "bnd.tui.app.run_cleanup_delete",
                side_effect=lambda cfg, sessions: ran_calls.append(("delete", sessions)),
            ),
        ):
            async with app.run_test(size=(120, 36)) as pilot:
                await _wait_for_workers(pilot, app)

                # Press d then Enter -> runs download with CLI defaults on highlighted M001
                await pilot.press("d")
                assert isinstance(app.screen, DownloadOptionsModal)
                await pilot.press("enter")
                await pilot.pause()
                assert ran_calls == [
                    (
                        "dl",
                        ["M001"],
                        {"file_extension": ".*", "max_size_mb": 0.0, "do_video": False},
                    )
                ]

                # Navigate into M001 and highlight unsynced local session A2
                await pilot.press("l")
                await _wait_for_workers(pilot, app)
                await pilot.press("j", "j")  # .. -> A1 -> A2
                assert app.local_pane.highlighted_entry().name == A2

                # Open cleanup modal -> select Delete -> clicking Proceed without 'delete' is blocked
                await pilot.press("x")
                await _wait_for_workers(pilot, app)
                assert isinstance(app.screen, CleanupModal)
                await pilot.click("#mode-delete")
                await pilot.click("#confirm")
                await pilot.pause()
                assert isinstance(app.screen, CleanupModal)  # still open!
                assert len(ran_calls) == 1

                # Type 'delete' into confirmation input and submit -> runs delete
                await pilot.click("#clean-confirm-input")
                await pilot.press("d", "e", "l", "e", "t", "e", "enter")
                await pilot.pause()
                assert ran_calls[-1] == ("delete", [A2])

    asyncio.run(scenario())
