"""Run the in-Maya tests (maya/tests/run_maya_tests.py) when Maya is installed:
PARITY_MAYAPY, or the newest mayapy parity.apps finds.

These prove the Maya side end to end: a scene built with Maya's own materials
reaches Unreal looking the way Maya shows it.
"""
import json
import subprocess
from pathlib import Path

import pytest

from parity import apps

ROOT = Path(__file__).resolve().parents[1]
MAYAPY = apps.find_mayapy()

pytestmark = pytest.mark.skipif(not MAYAPY, reason="Maya not found (set PARITY_MAYAPY)")


# Maya runs .ogsfx shaders only under the OpenGL core profile, the mode an artist's
# viewport needs; there GLSLShader makes the uniform attributes itself (a *Direction
# vec3 becomes a light matrix, a texture a colour attribute a file node drives).
# Headless, with no Viewport 2.0, the Parity shader makes them. Both must work.
DEVICES = {"default": {}, "core-profile": {"MAYA_VP2_DEVICE_OVERRIDE": "VirtualDeviceGLCore"}}


@pytest.fixture(scope="module", params=list(DEVICES))
def maya_results(request, tmp_path_factory):
    out = tmp_path_factory.mktemp(f"maya-{request.param}")
    cmd = [MAYAPY, str(ROOT / "maya" / "tests" / "run_maya_tests.py"), "--out", str(out)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800,
                          env=apps.app_env(DEVICES[request.param]), check=False)
    results = out / "results.json"
    if not results.exists():
        pytest.fail(f"Maya run produced no results:\n{proc.stdout[-4000:]}\n{proc.stderr[-4000:]}")
    return json.loads(results.read_text(encoding="utf-8"))


TESTS = ["maya_materials_reach_unreal_as_maya_shows_them", "parity_materials_keep_their_per_face_assignments",
         "arnold_and_openpbr_materials_reach_unreal_as_maya_shows_them",
         "colours_in_a_rec709_scene_reach_unreal_unchanged", "rotation_keys_turn_the_way_the_file_does",
         "an_imported_shot_exports_again_as_the_same_shot", "qt_game_data_panel_writes_and_reads_the_contract",
         "area_lights_reach_unreal_at_their_size"]


@pytest.mark.parametrize("name", TESTS)
def test_in_maya(name, maya_results):
    result = next((r for r in maya_results["results"] if r["test"] == name), None)
    assert result is not None, f"{name} did not run"
    if result["status"] == "SKIP":
        pytest.skip(f"Maya {maya_results['maya']}: {result['detail']}")
    assert result["status"] == "PASS", result["detail"]
