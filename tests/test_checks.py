"""`parity checks`: the cases the Maya and Unreal check scripts run. Each must
carry the feature it exists to check, survive being copied to the machine
that has the applications, and the scripts themselves must import."""
import importlib
import json
import shutil
import sys
import types
from pathlib import Path
from unittest import mock

import pytest
from pxr import Sdf, Usd, UsdGeom, UsdLux

from parity.checks import CASES, build_checks
from parity.cli import main
from parity.manifest import build_manifest, diff_manifests

pytest.importorskip("PIL.Image")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def checks(tmp_path_factory):
    out = tmp_path_factory.mktemp("checks")
    build_checks(str(out))
    return out


def _manifest(checks, case):
    return json.loads((checks / case / f"{case}.manifest.json").read_text())


def test_every_case_is_written_with_its_manifest(checks):
    index = json.loads((checks / "checks.json").read_text())["cases"]
    assert sorted(index) == sorted(CASES)
    for case in CASES:
        stage = Usd.Stage.Open(str(checks / case / f"{case}.usda"))
        assert diff_manifests(_manifest(checks, case), build_manifest(stage)) == []


def test_each_case_carries_what_it_checks(checks):
    mx = _manifest(checks, "materialx_painted")["materials"]["MI_Painted"]["values"]
    assert (mx["ormTexture"], mx["baseColorTexture"], mx["normalTexture"]) == \
        ("T_Box_ORM.png", "T_Box_Albedo.png", "T_Box_Normal.png")
    maps = _manifest(checks, "preview_maps")["materials"]["MI_Maps"]["values"]
    assert maps["ormTexture"] == "T_Box_ORM.png" and maps["roughness"] == 1.0          # gloss inverted, baked
    omni = _manifest(checks, "omnipbr")["materials"]["MI_Omni"]["values"]
    assert omni["ormTexture"] == "T_Box_ORM.png"                                         # from the roughness map
    assert omni["metallic"] == pytest.approx(0.8) and omni["uvTiling"] == [2.0, 2.0]
    assert omni["emissiveColor"] == [1.0, 0.5, 0.0] and omni["emissiveIntensity"] == 2.0
    lights = _manifest(checks, "blender_lights")
    assert lights["lighting"]["sunIntensity"] == 3.0                                     # Strength, not / 4
    suns = {p: a["light"] for p, a in lights["actors"].items() if a["type"] == "DistantLight"}
    assert suns["/Sun"]["angle"] == pytest.approx(0.5) and suns["/Fill"]["intensity"] == 1.5
    stage = Usd.Stage.Open(str(checks / "blender_lights" / "blender_lights.usda"))
    assert stage.GetPrimAtPath("/Sun").GetAttribute("parity:sun").Get()
    assert not any(UsdLux.LightAPI(p).GetNormalizeAttr().Get() for p in stage.Traverse()
                   if p.HasAPI(UsdLux.LightAPI))


def test_the_cases_survive_being_copied_to_another_machine(checks, tmp_path):
    moved = tmp_path / "elsewhere" / "parity_checks"
    shutil.copytree(checks, moved)
    for case in ("materialx_painted", "preview_maps"):
        stage = Usd.Stage.Open(str(moved / case / f"{case}.usda"))
        shader = next(p for p in stage.Traverse() if p.GetName() == "ParityContract")
        for name in ("ormTexture", "baseColorTexture"):
            asset = shader.GetAttribute(f"inputs:{name}").Get()
            assert not Path(asset.path).is_absolute() and Path(asset.resolvedPath).is_file(), (case, asset)
            assert str(moved) in str(Path(asset.resolvedPath).resolve())


def test_cli_writes_the_cases(tmp_path, capsys):
    assert main(["checks", str(tmp_path / "c")]) == 0
    out = capsys.readouterr().out
    assert "mayapy maya/tests/run_maya_checks.py" in out and "run_unreal_checks.py" in out
    assert all((tmp_path / "c" / case / f"{case}.usda").is_file() for case in CASES)


@pytest.fixture
def isolated_modules():
    saved, saved_path = dict(sys.modules), list(sys.path)
    yield
    sys.modules.clear()
    sys.modules.update(saved)
    sys.path[:] = saved_path


def _stub_maya():
    maya = types.ModuleType("maya")
    maya.cmds, maya.mel, maya.standalone = mock.MagicMock(), mock.MagicMock(), mock.MagicMock()
    sys.modules.update({"maya": maya, "maya.cmds": maya.cmds, "maya.mel": maya.mel,
                        "maya.standalone": maya.standalone})
    return maya


def test_the_maya_check_script_imports(isolated_modules):
    _stub_maya()
    sys.path.insert(0, str(ROOT / "maya" / "tests"))
    module = importlib.import_module("run_maya_checks")
    assert callable(module.run) and module.main([]) == 2              # no --checks: usage, not a crash


def test_the_maya_test_script_imports_and_pytest_runs_every_test(isolated_modules):
    _stub_maya()
    sys.path.insert(0, str(ROOT / "maya" / "tests"))
    module = importlib.import_module("run_maya_tests")
    from test_maya import TESTS
    assert [fn.__name__ for fn in module.TESTS] == TESTS


def test_the_unreal_check_script_imports(isolated_modules):
    sys.modules["unreal"] = mock.MagicMock()
    sys.path.insert(0, str(ROOT / "unreal" / "tests"))
    module = importlib.import_module("run_unreal_checks")
    assert callable(module.run) and module.main([]) == 2


def test_a_failed_maya_run_still_writes_its_results(isolated_modules, tmp_path):
    _stub_maya()
    sys.path.insert(0, str(ROOT / "maya" / "tests"))
    module = importlib.import_module("run_maya_checks")
    assert module.main(["--checks", str(tmp_path)]) == 1                 # no checks.json there
    results = json.loads((tmp_path / "maya_results.json").read_text())
    assert results["cases"] == {} and "checks.json" in results["error"]


def test_a_failed_unreal_run_still_writes_its_results_and_quits(isolated_modules, tmp_path):
    unreal = sys.modules["unreal"] = mock.MagicMock()
    sys.path.insert(0, str(ROOT / "unreal" / "tests"))
    module = importlib.import_module("run_unreal_checks")
    assert module.main(["--checks", str(tmp_path), "--quit"]) == 1
    results = json.loads((tmp_path / "unreal_results.json").read_text())
    assert results["cases"] == {} and "checks.json" in results["error"]
    unreal.SystemLibrary.quit_editor.assert_called_once()


def test_the_maya_export_drops_maya_usds_copy_of_the_rig_sun(isolated_modules):
    """publish writes the rig's sun; the light mayaUSD exported for it would be
    a second sun in Unreal."""
    maya = _stub_maya()
    sys.path.insert(0, str(ROOT / "maya"))
    export = importlib.import_module("parity_maya.export")
    stage = Usd.Stage.CreateInMemory()
    UsdGeom.Xform.Define(stage, "/Crate")
    UsdLux.DistantLight.Define(stage, "/parity_sun")
    with mock.patch.object(export.rig, "find_sun", return_value="|parity_sun|parity_sunShape"):
        maya.cmds.listRelatives.return_value = ["|parity_sun"]
        export._drop_rig_sun(stage)
    assert not stage.GetPrimAtPath("/parity_sun") and stage.GetPrimAtPath("/Crate")
    assert Sdf.Path("/parity_sun") == export.prim_path("|parity_sun")
