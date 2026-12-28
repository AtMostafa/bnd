import re
from datetime import datetime
from importlib.metadata import PackageNotFoundError, metadata, version
from pathlib import Path

import typer
from rich import print

from .logger import set_logging

logger = set_logging(__name__)


def get_version() -> str:
    """
    Returns the installed version of bnd.
    """
    return version("bnd")


def get_repo_url() -> str | None:
    """
    Returns the upstream repo URL from package metadata, if available.
    """
    try:
        urls = metadata("bnd").get_all("Project-URL") or []
    except PackageNotFoundError:
        return None
    return next(
        (
            url.split(", ", 1)[1]
            for url in urls
            if url.startswith("Repository")
        ),
        None,
    )


def _get_package_path() -> Path:
    """
    Returns the path to the package directory.
    """
    return Path(__file__).absolute().parent.parent


def _get_config_dir() -> Path:
    """
    Returns the path to the bnd configuration directory (~/.bnd/).
    Creates it if it doesn't exist.
    """
    config_dir = Path.home() / ".bnd"
    config_dir.mkdir(parents=True, exist_ok=True)
    return config_dir


def _get_env_path() -> Path:
    """
    Returns the path to the .env file containing the configuration settings.
    Checks ~/.bnd/.env first, falls back to legacy location (next to package) for migration.
    """
    new_path = _get_config_dir() / ".env"
    if new_path.exists():
        return new_path

    # Legacy: config stored next to the package source (editable / conda installs)
    legacy_path = _get_package_path() / ".env"
    if legacy_path.exists():
        return legacy_path

    # Default to the new location for fresh installs
    return new_path


def _check_session_directory(session_path):
    return


def _check_is_git_track(repo_path):
    folder = Path(repo_path)  # Convert to Path object
    assert (folder / ".git").is_dir()


def _check_root(root_path: Path):
    if not root_path.exists():
        print(f"[red]{root_path} does not exist.")
        raise typer.Exit(code=1)
    if not root_path.is_dir():
        print(f"[red]{root_path} is not a directory.")
        raise typer.Exit(code=1)

    files_in_root = [f.stem for f in root_path.iterdir()]

    if "raw" not in files_in_root:
        print(f"[red]No raw folder in {root_path}")
        raise typer.Exit(code=1)


class Config:
    """
    Class to load local configuration
    """

    def __init__(self, env_path=_get_env_path()):
        self.REMOTE_PATH = None
        self.LOCAL_PATH = None
        # Load the actual environment PATHs
        self.load_env(env_path)
        self.datetime_pattern = "%Y_%m_%d_%H_%M"
        self.session_name_re = r"^M\d{3}_(\d{4})_(\d{2})_(\d{2})_(\d{2})_(\d{2})"
        self.video_formats = (".avi", ".mp4", ".AVI", ".MP4")
        self.GATE_RE = re.compile(r"_g._")
        self.KSORT_RE = re.compile(r"_ksort", re.IGNORECASE)
        self.CAMERA_RE = re.compile(r"_cameras?\b", re.IGNORECASE)


    def load_env(self, env_path: Path):
        with open(env_path, "r") as file:
            for line in file:
                # Ignore comments and empty lines
                line = line.strip()
                if not line or line.startswith("#"):
                    continue

                # Parse key-value pairs
                key, value = map(str.strip, line.split("=", 1))

                # Set as environment variable
                setattr(self, key, Path(value))

    def get_local_animal_path(self, animal_name_like: str) -> Path:
        return self.LOCAL_PATH / "raw" / self.get_animal_name(animal_name_like)

    def get_remote_animal_path(self, animal_name_like: str) -> Path:
        return self.REMOTE_PATH / "raw" / self.get_animal_name(animal_name_like)

    def get_remote_session_path(self, session_name: str) -> Path:
        animal = self.get_animal_name(session_name)
        remote_session_path = self.REMOTE_PATH / "raw" / animal / session_name
        return remote_session_path

    def get_local_session_path(self, session_name: str) -> Path:
        animal = self.get_animal_name(session_name)
        local_session_path = self.LOCAL_PATH / "raw" / animal / session_name
        return local_session_path

    def convert_to_local(self, remote_path: Path) -> Path:
        "convert a remote path to a local path"
        assert str(remote_path).startswith(
            str(self.REMOTE_PATH)
        ), "Path is not in the remote directory"
        return self.LOCAL_PATH / remote_path.relative_to(self.REMOTE_PATH)

    def convert_to_remote(self, local_path: Path) -> Path:
        "convert a local path to a remote path"
        assert str(local_path).startswith(
            str(self.LOCAL_PATH)
        ), "Path is not in the local directory"
        return self.REMOTE_PATH / local_path.relative_to(self.LOCAL_PATH)

    def file_name_ok(self, file_name: str) -> bool:
        """
        Check if the file name follows the session name convention
        And the date-time is valid
        Returns True if it is, False otherwise.
        """
        match = re.match(self.session_name_re, file_name)

        if not match:
            logger.debug("file name not matching the pattern")
            return False  # Doesn't match the expected pattern

        # Extract the datetime parts
        year, month, day, hour, minute = map(int, match.groups())

        # Validate if it forms a correct date-time
        try:
            dt = datetime(year, month, day, hour, minute)
        except ValueError:
            logger.debug("Invalid datetime")
            return False

        # Do not allow future dates
        if dt.date() <= datetime.today().date():
            return True
        else:
            logger.debug("file has future date")
            return False

    @staticmethod
    def get_animal_name(session_name) -> str:
        return session_name[:4]

    @staticmethod
    def get_subdirectories_from_pattern(directory: Path, subdir_pattern: str):
        subdirectory_paths = list(directory.glob(subdir_pattern))

        return sorted(subdirectory_paths)


def _load_config() -> Config:
    """
    Loads the configuration settings from the .env file and returns it as a Config object.
    """
    if not _get_env_path().exists():
        print("[red]Config file not found. Run `bnd init` to create one.")
        raise typer.Exit(code=1)

    return Config()


def find_file(path: str | Path, extension: tuple[str] = ('.raw.kwd',)) -> list[Path]:
    """
    Recursively finds files with the specified extensions within the given path.
    `path` (str or Path): The directory in which to search for files.
    `extension`: A tuple of file extensions e.g., ('.dat', '.prm').
    """
    p = Path(path)
    if not p.exists():
        print(f"[red]Path does not exist: {p}")
        raise typer.Exit(code=1)

    # Convert extension to list if it is a string.
    if isinstance(extension, str):
        extension = extension.split()

    # Normalize extensions to ensure they start with a dot.
    normalized_exts = [ext if ext.startswith('.') else '.' + ext for ext in extension]

    found_files = []
    for ext in normalized_exts:
        for file in p.rglob(f"*{ext}"):
            if file.is_file():
                found_files.append(file)
    return found_files


def list_dirs(main_path: str | Path) -> list[str]:
    "List the names (strings) of directories under a path"
    # Create a Path object from the provided path string
    if isinstance(main_path, str):
        p = Path(main_path)
    else:
        p = main_path
    # List all directories in the given path
    directories = [d.name for d in p.iterdir() if d.is_dir()]
    return directories


def list_session_datetime(
    animal_path: str | Path, datetime_format: str | None = None
) -> tuple[list[datetime.date], list[str]]:
    """
    List and sort the datetimes of the sessions in a given path
    animal_path: path to the animal directory containing the session directories: /data/raw/M034/
    datetime_format: format of the date part of session names. Default: loaded from the config file.
    Return: - list of datetime objects sorted in ascending order,
            - list of session names in the format M034_2024_07_12_10_00
    """
    if datetime_format is None:
        datetime_format = _load_config().datetime_pattern
    # List all directories in the given path
    session_list = list_dirs(Path(animal_path))
    session_datetime_list = [
        datetime.strptime(s[5:], datetime_format) for s in session_list
    ]
    session_datetime_list.sort()
    sort_session_list = [
        f"{Path(animal_path).name}_{s.strftime(datetime_format)}"
        for s in session_datetime_list
    ]

    return session_datetime_list, sort_session_list


def get_last_session(animal_path: str | Path) -> str:
    """
    Get the name of the last session for a given animal: M034_2024_07_12_10_00
    animal_path: path to the directory containing the session directories : /data/raw/M034/
    """
    last_session = list_session_datetime(Path(animal_path))[1][-1]
    assert (
        Path(animal_path) / last_session
    ).is_dir(), f"Session {last_session} not found in {animal_path}"

    return last_session


def check_config() -> None:
    """Check that the local and remote root folders have the expected raw and processed folders."""
    config = _load_config()

    print(
        "Checking that local and remote root folders have the expected raw and processed folders..."
    )

    _check_root(config.LOCAL_PATH)
    _check_root(config.REMOTE_PATH)

    print("[green]Config looks good.")


def missing_ephys_sessions(animal: str, local_sessions: list[str]) -> list[str]:
    """Remote ephys sessions (`*_g?` gate folder) for `animal` absent locally."""
    config = _load_config()
    remote_animal = config.get_remote_animal_path(animal)
    if not remote_animal.is_dir():
        return []  # animal not on the remote
    have = set(local_sessions)
    _, remote_sessions = list_session_datetime(remote_animal)
    return [
        s
        for s in remote_sessions
        if s not in have
        and config.get_subdirectories_from_pattern(config.get_remote_session_path(s), "*_g?")
    ]
