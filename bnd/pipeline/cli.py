"""CLI commands for the data processing and spike sorting pipeline."""

from typing import Annotated

import typer

from ..config import _check_session_directory, _load_config
from ..resolve import resolve_sessions
from . import _check_processing_dependencies

PIPELINE_PANEL = "Pipeline"


def to_pyal(
    targets: Annotated[
        list[str],
        typer.Argument(
            help="Animal and/or session names to process. An animal means all its local sessions."
        ),
    ],
    kilosort_flag: bool = typer.Option(
        True,
        "-k/-K",
        "--kilosort/--dont-kilosort",
        help="Kilosort the session first (-k, default) or don't (-K). Skipped if a `_ksort` folder already exists.",
    ),
    custom_map: bool = typer.Option(
        False,
        "-c/-C",
        "--custom-map/--default-map",
        help="Use the custom channel map `custom_map.json` (-c) or the default map (-C, default).",
    ),
) -> None:
    """
    Convert sessions into pyaldata dataframes, saved as .mat files.
    An animal name converts all its local sessions. Requires the `processing` extra.

    \b
    If a session has no .nwb file, one is generated first; an existing .nwb file is reused.
    To regenerate it, run `bnd to-nwb`.

    \b
    Sessions are kilosorted first by default (unless a `_ksort` folder already exists). Use `-K` to skip kilosort.

    \b
    Basic usage:
        `bnd to-pyal M037_2024_01_01_10_00`  # Kilosorts data and converts to pyaldata
        `bnd to-pyal M037_2024_01_01_10_00 -K`  # Converts without kilosorting
        `bnd to-pyal M037_2024_01_01_10_00 -c`  # Uses custom mapping
        `bnd to-pyal M037 M038_2024_01_01_10_00`  # Every local session of M037, plus one session of M038
    """
    _check_processing_dependencies()
    from .pyaldata import run_pyaldata_conversion

    config = _load_config()
    for session_name in resolve_sessions(targets, config=config):
        session_path = config.get_local_session_path(session_name)
        _check_session_directory(session_path)
        run_pyaldata_conversion(session_path, kilosort_flag, custom_map)


def to_nwb(
    targets: Annotated[
        list[str],
        typer.Argument(
            help="Animal and/or session names to process. An animal means all its local sessions."
        ),
    ],
    kilosort_flag: bool = typer.Option(
        True,
        "-k/-K",
        "--kilosort/--dont-kilosort",
        help="Kilosort the session first (-k, default) or don't (-K). Skipped if a `_ksort` folder already exists.",
    ),
    custom_map: bool = typer.Option(
        False,
        "-c/-C",
        "--custom-map/--default-map",
        help="Use the custom channel map `custom_map.json` (-c) or the default map (-C, default).",
    ),
) -> None:
    """
    Convert sessions into .nwb files.
    An animal name converts all its local sessions. If a .nwb file already exists, you are asked before it is overwritten.
    Requires the `processing` extra.

    \b
    Sessions are kilosorted first by default (unless a `_ksort` folder already exists). Use `-K` to skip kilosort.

    \b
    Basic usage:
        `bnd to-nwb M037_2024_01_01_10_00`
        `bnd to-nwb M037_2024_01_01_10_00 -K`  # Converts without kilosorting
        `bnd to-nwb M037_2024_01_01_10_00 -c`  # Use custom channel mapping
        `bnd to-nwb M037`  # Every local session of M037
    """
    # TODO: Add channel map argument: no-map, default-map, custom-map
    _check_processing_dependencies()
    from .nwb import run_nwb_conversion

    config = _load_config()
    for session_name in resolve_sessions(targets, config=config):
        session_path = config.get_local_session_path(session_name)
        _check_session_directory(session_path)
        run_nwb_conversion(session_path, kilosort_flag, custom_map)


def ksort(
    targets: Annotated[
        list[str],
        typer.Argument(
            help="Animal and/or session names to process. An animal means all its local sessions."
        ),
    ],
) -> None:
    """
    Kilosort the given sessions on all available probes and recordings.
    An animal name kilosorts all its local sessions. Sessions that already have a `_ksort` folder are skipped.

    \b
    Runs in the separate `kilosort` conda environment (no `processing` extra required).

    \b
    Basic usage:
        `bnd ksort M037_2024_01_01_10_00`
        `bnd ksort M037 M038`  # Every local session of M037 and M038
    """
    from .kilosort import run_kilosort_on_session

    config = _load_config()
    for session_name in resolve_sessions(targets, config=config):
        session_path = config.get_local_session_path(session_name)
        _check_session_directory(session_path)
        run_kilosort_on_session(session_path)


def ks(
    targets: Annotated[
        list[str],
        typer.Argument(
            help="Animal names (M123) and/or session names (M123_2000_02_03_14_15) to kilosort."
        ),
    ],
) -> None:
    """
    Kilosort every not-yet-processed session of the given animals/sessions.
    An animal name expands to its ephys sessions (with a `_g?` gate folder) on the server.
    Session names given explicitly are always included. Requires the `processing` extra.

    \b
    A session is skipped if it already has a `_ksort` folder or a pyaldata/nwb file on the server.
    For every remaining session: download (no video), convert to pyaldata,
    upload back to the server, then replace the bulky local raw data with
    a light copy (like `dl-light`).

    \b
    Example usage:
        `yes | bnd ks M123 M124` kilosorts all pending sessions of M123 and M124
        `yes | bnd ks M123_2000_02_03_14_15 M123_2024_01_01_10_00` kilosorts just those sessions
    """
    _check_processing_dependencies()
    from .batch import run_kilosort_batch

    run_kilosort_batch(targets)


def register_commands(app: typer.Typer) -> None:
    """Attach pipeline commands to the main Typer CLI app."""
    app.command(rich_help_panel=PIPELINE_PANEL)(to_pyal)
    app.command(rich_help_panel=PIPELINE_PANEL)(to_nwb)
    app.command(rich_help_panel=PIPELINE_PANEL)(ksort)
    app.command(rich_help_panel=PIPELINE_PANEL)(ks)
