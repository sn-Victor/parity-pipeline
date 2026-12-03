"""Run the in-Blender tests (blender/tests/run_blender_tests.py) when Blender is
available: set PARITY_BLENDER to the executable, or have `blender` on PATH.

These are the end-to-end proofs for the Blender side: the export matches the
same scene built Maya-style, Maya assets survive Blender unchanged, and the
viewport shader matches the reference on Blender's GPU.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BLENDER = os.environ.get("PARITY_BLENDER") or shutil.which("blender")

pytestmark = pytest.mark.skipif(not BLENDER, reason="Blender not found (set PARITY_BLENDER)")


@pytest.fixture(scope="module")
def blender_results(tmp_path_factory, sample_dir):
    out = tmp_path_factory.mktemp("blender")
    cmd = [BLENDER, "-b", "--factory-startup", "--python", str(ROOT / "blender" / "tests" / "run_blender_tests.py"),
           "--", "--out", str(out), "--sample", str(sample_dir)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    results = out / "results.json"
    if not results.exists():
        pytest.fail(f"Blender run produced no results:\n{proc.stdout[-4000:]}\n{proc.stderr[-4000:]}")
    return dict(json.loads(results.read_text()), out=str(out))


TESTS = ["blender_export_matches_maya_equivalent", "export_has_no_root_conversion_transform",
         "game_data_round_trips_through_blender_properties", "maya_assets_import_and_reexport_identically",
         "blender_reimport_round_trip", "principled_materials_convert_to_the_contract",
         "fbx_and_gltf_convert_to_the_same_unreal_data", "blender_stock_usd_ingests_to_the_same_unreal_data",
         "painted_maps_pack_into_orm_through_fbx_obj_and_gltf",
         "materialx_only_blender_export_ingests_to_the_same_unreal_data",
         "blender_stock_usd_lights_reach_unreal_as_the_parity_export",
         "parity_lights_round_trip_through_blender", "animated_objects_reach_unreal_as_what_they_are",
         "vertex_colours_reach_unreal_on_the_mesh", "check_cases_round_trip_through_blender",
         "preview_network_updates_values_in_place", "rig_aims_a_parented_sun_in_world_space",
         "viewport_shader_matches_reference_on_gpu", "f12_render_through_color_management_matches_reference"]


@pytest.mark.parametrize("name", TESTS)
def test_in_blender(name, blender_results):
    result = next((r for r in blender_results["results"] if r["test"] == name), None)
    assert result is not None, f"{name} did not run"
    if result["status"] == "SKIP":
        pytest.skip(f"Blender {blender_results['blender']}: {result['detail']}")
    assert result["status"] == "PASS", result["detail"]


def test_cli_ingest_converts_fbx_through_blender(blender_results, tmp_path):
    """`parity ingest model.fbx` (Blender as a subprocess) gives Unreal what the
    scene's own Parity export gives it."""
    from parity.cli import main
    out_dir = Path(blender_results["out"])
    fbx, ref = out_dir / "formats.fbx", out_dir / "formats_ref.usda"
    if not fbx.is_file():
        pytest.skip("the format round-trip test did not write its FBX")
    out = tmp_path / "crate.usda"
    assert main(["ingest", str(fbx), "-o", str(out), "--blender", BLENDER]) == 0
    assert main(["match", "--no-shot", str(ref), str(out)]) == 0
