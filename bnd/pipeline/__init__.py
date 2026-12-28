"""
Pipeline package
"""

from importlib.util import find_spec

import typer
from rich import print

from ..config import get_repo_url

# Top-level import names provided by the `bnd[processing]` extra.
PROCESSING_MODULES: tuple[str, ...] = (
    "pynwb",
    "ndx_pose",
    "neuroconv",
    "h5py",
    "spikeinterface",
    "probeinterface",
    "numpy",
    "pandas",
    "scipy",
    "pydantic",
    "dateutil",
    "six",
)

_DEFAULT_REPO_URL = "https://github.com/AtMostafa/bnd"


def missing_processing_dependencies(
    modules: tuple[str, ...] = PROCESSING_MODULES,
) -> list[str]:
    """Return any required processing modules that are not importable."""
    return [mod for mod in modules if find_spec(mod) is None]


def _check_processing_dependencies(
    modules: tuple[str, ...] = PROCESSING_MODULES,
) -> None:
    """Exit cleanly with an install hint if `bnd[processing]` dependencies are missing."""
    missing = missing_processing_dependencies(modules)
    if not missing:
        return

    repo_url = (get_repo_url() or _DEFAULT_REPO_URL).rstrip("/")
    print(
        f"[red]Missing processing dependencies: {', '.join(missing)}.[/]\n"
        "Install the processing extra with:\n"
        f'  uv tool install --reinstall "bnd\\[processing] @ git+{repo_url}.git"\n'
        "or:\n"
        '  pip install "bnd\\[processing]"'
    )
    raise typer.Exit(code=1)
