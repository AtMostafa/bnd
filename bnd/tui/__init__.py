"""Interactive dual-pane TUI for browsing and managing bnd data."""

from ..config import _load_config


def launch_tui() -> None:
    """Load bnd configuration and launch the interactive dual-pane TUI."""
    config = _load_config()
    from .app import BndApp

    output = BndApp(config).run()
    if output:
        print(output)
