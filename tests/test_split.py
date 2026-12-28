"""Tests for the boundary between lightweight base `bnd` and `bnd[processing]`."""

import ast
import importlib
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from bnd.cli import app
from bnd.pipeline import PROCESSING_MODULES

from .conftest import B1

runner = CliRunner()
REPO_ROOT = Path(__file__).resolve().parent.parent


def test_help_groups_commands_by_panel():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0, result.output
    for panel in ("Data Transfer", "Listing", "Pipeline", "Config"):
        assert panel in result.output
    for command in ("up", "dl", "dl-light", "ls", "to-pyal", "to-nwb", "ksort", "ks", "init", "show-config"):
        assert command in result.output


def test_base_imports_do_not_pull_processing_deps():
    code = (
        "import sys; "
        "import bnd, bnd.cli, bnd.config, bnd.data_transfer, bnd.display, "
        "bnd.resolve, bnd.pipeline, bnd.pipeline.cli, bnd.pipeline.kilosort, "
        "bnd.tui, bnd.tui.scanner, bnd.tui.actions, bnd.tui.app; "
        f"loaded = sorted(m for m in {PROCESSING_MODULES!r} if m in sys.modules); "
        "assert not loaded, f'Unexpected processing imports: {loaded}'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("command", ["to-pyal", "to-nwb", "ks"])
def test_processing_commands_exit_cleanly_when_deps_missing(config, command):
    with patch("bnd.pipeline.find_spec", return_value=None):
        result = runner.invoke(app, [command, "M001"])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "Missing processing dependencies" in result.output
    assert "bnd[processing]" in result.output
    assert "AtMostafa/bnd.git" in result.output
    assert "BeNeuroLab" not in result.output


def test_ksort_does_not_require_processing_deps(config):
    with (
        patch("bnd.pipeline.find_spec", return_value=None),
        patch("bnd.pipeline.kilosort.run_kilosort_on_session") as run_ks,
    ):
        result = runner.invoke(app, ["ksort", "M002"])
    assert result.exit_code == 0, result.output
    run_ks.assert_called_once_with(config.get_local_session_path(B1))


def test_pipeline_modules_have_no_import_time_load_config():
    pipeline_dir = REPO_ROOT / "bnd" / "pipeline"
    offenders: list[str] = []

    for py_file in sorted(pipeline_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for stmt in tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            for node in ast.walk(stmt):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "_load_config"
                ):
                    offenders.append(f"{py_file.relative_to(REPO_ROOT)}:{node.lineno}")

    assert not offenders, f"Import-time _load_config() calls found: {offenders}"


def _import_nwb_with_stubs(kilosort_interface):
    """Import `bnd.pipeline.nwb` without requiring heavy processing dependencies."""
    stubs = {
        "numpy": ModuleType("numpy"),
        "bnd.pipeline.nwbtools": ModuleType("bnd.pipeline.nwbtools"),
        "bnd.pipeline.nwbtools.anipose_interface": ModuleType("bnd.pipeline.nwbtools.anipose_interface"),
        "bnd.pipeline.nwbtools.beneuro_converter": ModuleType("bnd.pipeline.nwbtools.beneuro_converter"),
        "bnd.pipeline.nwbtools.multiprobe_kilosort_interface": ModuleType(
            "bnd.pipeline.nwbtools.multiprobe_kilosort_interface"
        ),
    }
    stubs["bnd.pipeline.nwbtools"].__path__ = []
    stubs["bnd.pipeline.nwbtools.anipose_interface"].AniposeInterface = MagicMock()
    stubs["bnd.pipeline.nwbtools.beneuro_converter"].BeNeuroConverter = MagicMock()
    stubs[
        "bnd.pipeline.nwbtools.multiprobe_kilosort_interface"
    ].MultiProbeKiloSortInterface = kilosort_interface
    return stubs


def test_kilosort_load_failure_raises_instead_of_silently_dropping_spikes(tmp_path):
    session_name = "M001_2024_01_01_10_00"
    session_path = tmp_path / session_name
    probe_dir = session_path / f"{session_name}_ksort" / f"{session_name}_g0" / f"{session_name}_g0_imec0"
    probe_dir.mkdir(parents=True)
    (probe_dir / "spike_times.npy").write_bytes(b"")

    broken_interface = MagicMock(side_effect=ModuleNotFoundError("No module named 'six'"))
    stubs = _import_nwb_with_stubs(broken_interface)

    with patch.dict(sys.modules, stubs):
        sys.modules.pop("bnd.pipeline.nwb", None)
        nwb = importlib.import_module("bnd.pipeline.nwb")
        try:
            source_data: dict = {}
            with pytest.raises(ModuleNotFoundError, match="six"):
                nwb._try_adding_kilosort_to_source_data(source_data, session_path, custom_map=False)
            assert "Kilosort" not in source_data
        finally:
            sys.modules.pop("bnd.pipeline.nwb", None)


def test_kilosort_missing_gate_folder_raises(tmp_path):
    session_name = "M001_2024_01_01_10_00"
    session_path = tmp_path / session_name
    ksort_dir = session_path / f"{session_name}_ksort"
    ksort_dir.mkdir(parents=True)
    (ksort_dir / "spike_times.npy").write_bytes(b"")

    stubs = _import_nwb_with_stubs(MagicMock())

    with patch.dict(sys.modules, stubs):
        sys.modules.pop("bnd.pipeline.nwb", None)
        nwb = importlib.import_module("bnd.pipeline.nwb")
        try:
            with pytest.raises(FileNotFoundError, match="_ksort/\\*_g\\?"):
                nwb._try_adding_kilosort_to_source_data({}, session_path, custom_map=False)
        finally:
            sys.modules.pop("bnd.pipeline.nwb", None)


def test_processing_extra_declares_six():
    tomllib = pytest.importorskip("tomllib")
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    processing_deps = pyproject["project"]["optional-dependencies"]["processing"]
    assert any(dep.split()[0].split(">=")[0].split("==")[0] == "six" for dep in processing_deps)
    assert "six" in PROCESSING_MODULES


def test_spikeinterface_read_python_works(tmp_path):
    """Exercise spikeinterface's lazy `from six import exec_` inside `read_python`."""
    sc = pytest.importorskip("spikeinterface.core")
    params_file = tmp_path / "params.py"
    params_file.write_text("sample_rate = 30000.0\n", encoding="utf-8")
    assert sc.read_python(params_file)["sample_rate"] == 30000.0
