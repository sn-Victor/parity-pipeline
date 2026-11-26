"""Import the Maya and Unreal packages against stub `maya`/`unreal` modules.

This can't test behaviour (that needs the real applications), but it catches
syntax errors, bad imports and references to things the core doesn't export,
so DCC code can't silently rot in CI.
"""
import importlib
import sys
import types
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]

MAYA_MODULES = ["parity_maya", "parity_maya.shader", "parity_maya.rig", "parity_maya.gamedata",
                "parity_maya.export", "parity_maya.lookdev", "parity_maya.ui"]
UNREAL_MODULES = ["parity_unreal", "parity_unreal.compat", "parity_unreal.textures", "parity_unreal.masters",
                  "parity_unreal.materials", "parity_unreal.gameplay", "parity_unreal.lighting",
                  "parity_unreal.cinematics", "parity_unreal.importer", "parity_unreal.lookdev",
                  "parity_unreal.menu"]


@pytest.fixture
def isolated_modules():
    saved = dict(sys.modules)
    saved_path = list(sys.path)
    yield
    sys.modules.clear()
    sys.modules.update(saved)
    sys.path[:] = saved_path


@pytest.mark.parametrize("module", MAYA_MODULES)
def test_maya_package_imports(module, isolated_modules):
    maya = types.ModuleType("maya")
    maya.cmds = mock.MagicMock()
    maya.mel = mock.MagicMock()
    sys.modules.update({"maya": maya, "maya.cmds": maya.cmds, "maya.mel": maya.mel})
    sys.path.insert(0, str(ROOT / "maya"))
    importlib.import_module(module)


@pytest.mark.parametrize("module", UNREAL_MODULES)
def test_unreal_package_imports(module, isolated_modules):
    sys.modules["unreal"] = mock.MagicMock()
    sys.path.insert(0, str(ROOT / "unreal" / "Python"))
    importlib.import_module(module)


def test_maya_gamedata_name_mapping(isolated_modules):
    maya = types.ModuleType("maya")
    maya.cmds = mock.MagicMock()
    sys.modules.update({"maya": maya, "maya.cmds": maya.cmds})
    sys.path.insert(0, str(ROOT / "maya"))
    gd = importlib.import_module("parity_maya.gamedata")
    assert gd.maya_name("game:bp:OpenAngle") == "game_bp_OpenAngle"
    assert gd.usd_name("game_bp_OpenAngle") == "game:bp:OpenAngle"
    assert gd.usd_name("game_collision") == "game:collision"


def test_maya_prim_path_mapping(isolated_modules):
    maya = types.ModuleType("maya")
    maya.cmds = mock.MagicMock()
    sys.modules.update({"maya": maya, "maya.cmds": maya.cmds})
    sys.path.insert(0, str(ROOT / "maya"))
    export = importlib.import_module("parity_maya.export")
    assert str(export.prim_path("|World|set:Crate_01|Geo")) == "/World/Crate_01/Geo"


def test_unreal_png_writer_produces_valid_png(tmp_path, isolated_modules):
    sys.modules["unreal"] = mock.MagicMock()
    sys.path.insert(0, str(ROOT / "unreal" / "Python"))
    textures = importlib.import_module("parity_unreal.textures")
    path = tmp_path / "n.png"
    textures._write_png(str(path), (128, 128, 255), size=4)
    from PIL import Image
    img = Image.open(path)
    assert img.size == (4, 4) and img.getpixel((2, 2)) == (128, 128, 255)
