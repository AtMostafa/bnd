# Package interface
from .cli import dl, dl_light, init, up
from .data_transfer import download_animal, download_session, upload_session
from .pipeline.cli import ks, to_nwb, to_pyal

__all__ = [
    "dl",
    "up",
    "to_pyal",
    "ks",
    "upload_session",
    "download_session",
    "download_animal",
    "init",
    "to_nwb",
    "dl_light",
]
