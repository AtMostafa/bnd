"""Tests for homogeneous type coercion of PyControl print events."""

import datetime
import importlib
import sys
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest


def _import_pycontrol_interface():
    """Import `pycontrol_interface`, stubbing heavy deps when running on base `bnd`."""
    try:
        return importlib.import_module("bnd.pipeline.nwbtools.pycontrol_interface")
    except ImportError:
        pass

    dateutil_mod = ModuleType("dateutil")
    dateutil_tz = ModuleType("dateutil.tz")
    dateutil_mod.tz = dateutil_tz

    neuroconv_mod = ModuleType("neuroconv")
    neuroconv_mod.BaseTemporalAlignmentInterface = object
    neuroconv_utils = ModuleType("neuroconv.utils")
    neuroconv_utils.DeepDict = dict

    pydantic_mod = ModuleType("pydantic")
    pydantic_mod.FilePath = str

    pynwb_mod = ModuleType("pynwb")
    pynwb_mod.NWBFile = object
    pynwb_behavior = ModuleType("pynwb.behavior")
    pynwb_behavior.BehavioralEvents = MagicMock()
    pynwb_behavior.Position = MagicMock()
    pynwb_behavior.SpatialSeries = MagicMock()
    pynwb_epoch = ModuleType("pynwb.epoch")
    pynwb_epoch.TimeIntervals = MagicMock()

    numpy_mod = ModuleType("numpy")
    numpy_mod.ndarray = object

    stubs = {
        "numpy": numpy_mod,
        "dateutil": dateutil_mod,
        "dateutil.tz": dateutil_tz,
        "neuroconv": neuroconv_mod,
        "neuroconv.utils": neuroconv_utils,
        "pydantic": pydantic_mod,
        "pynwb": pynwb_mod,
        "pynwb.behavior": pynwb_behavior,
        "pynwb.epoch": pynwb_epoch,
    }
    with patch.dict(sys.modules, stubs):
        sys.modules.pop("bnd.pipeline.nwbtools.pycontrol_data_import", None)
        sys.modules.pop("bnd.pipeline.nwbtools.pycontrol_interface", None)
        mod = importlib.import_module("bnd.pipeline.nwbtools.pycontrol_interface")
        sys.modules.pop("bnd.pipeline.nwbtools.pycontrol_data_import", None)
        sys.modules.pop("bnd.pipeline.nwbtools.pycontrol_interface", None)
        return mod


@pytest.mark.parametrize(
    "raw, expected, expected_type",
    [
        ([], [], None),
        ([1, 2, 3], [1, 2, 3], int),
        ([1, "0.5"], [1.0, 0.5], float),
        (["0.5", 1], [0.5, 1.0], float),
        ([1, 0.5], [1.0, 0.5], float),
        (["0.5", "1.5"], [0.5, 1.5], float),
        ([1, "None"], ["1", "None"], str),
        (["left", 0], ["left", "0"], str),
        (["left", "right"], ["left", "right"], str),
    ],
)
def test_coerce_print_values(raw, expected, expected_type):
    mod = _import_pycontrol_interface()
    result = mod._coerce_print_values(raw)
    assert result == expected
    if expected_type is not None:
        assert all(type(v) is expected_type for v in result)


def test_mixed_print_events_roundtrip_nwb(tmp_path):
    """Mixed int/float and int/str print events write and read cleanly via PyNWB/HDF5."""
    pynwb = pytest.importorskip("pynwb")
    pytest.importorskip("neuroconv")
    from bnd.pipeline.nwbtools.pycontrol_interface import PyControlInterface

    txt = tmp_path / "M141_2026_11_14_12_30.txt"
    txt.write_text(
        "\n".join(
            [
                "I Experiment name : test_exp",
                "I Task name : test_task",
                "I Setup ID : rig1",
                "I Subject ID : M141",
                "I Start date : 2026/11/14 12:30:00",
                "S {'init': 1}",
                "E {'ev': 2}",
                "D 0 1",
                "P 100 1, reward_zone_gain_multiplier",
                "P 200 0.5, reward_zone_gain_multiplier",
                "P 300 0.5, gain_float_first",
                "P 400 1, gain_float_first",
                "P 500 1, mixed_label",
                "P 600 None, mixed_label",
                "P 700 42, int_only",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    iface = PyControlInterface(tmp_path)
    nwbfile = pynwb.NWBFile(
        session_description="test",
        identifier="test-id",
        session_start_time=datetime.datetime(2026, 11, 14, 12, 30, tzinfo=datetime.timezone.utc),
    )
    iface.add_print_events(nwbfile)

    out_path = tmp_path / "out.nwb"
    with pynwb.NWBHDF5IO(out_path, "w") as io:
        io.write(nwbfile)

    with pynwb.NWBHDF5IO(out_path, "r") as io:
        read_nwb = io.read()
        ts = read_nwb.processing["behavior"]["print_events"].time_series
        assert list(ts["reward_zone_gain_multiplier"].data[:]) == pytest.approx([1.0, 0.5])
        assert list(ts["gain_float_first"].data[:]) == pytest.approx([0.5, 1.0])
        assert list(ts["mixed_label"].data[:]) == ["1", "None"]
        assert list(ts["int_only"].data[:]) == [42]
