"""Unreal's Python has no NumPy, and parity_unreal runs the validator, the
manifest, the shot bake, the rig and the material reader there. They must all
work without it; only rebasing a stage and packing textures need NumPy. (The
first run inside Unreal 5.8 failed on exactly this: the validator's rules
imported parity.rebase, which imported NumPy.)"""
import json
import subprocess
import sys
from pathlib import Path

from parity.checks import build_checks
from parity.config import ProjectConfig

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
import json, sys
sys.modules["numpy"] = None                          # as in Unreal's Python: importing it fails
root = sys.argv[1]
sys.path[:0] = [root, root + "/unreal/Python"]
from unittest import mock
sys.modules["unreal"] = mock.MagicMock()

from pxr import Usd, UsdGeom

import parity_unreal
for name in ("cinematics", "compat", "gameplay", "importer", "lighting", "lookdev", "masters", "playblast", "editorial", "panel", "materials",
             "menu", "textures", "verify"):
    __import__(f"parity_unreal.{name}")
from parity.cameras import bake_shot, shot_camera
from parity.config import ProjectConfig
from parity.lighting import find_sun, read_rig
from parity.manifest import build_manifest, diff_manifests
from parity.materials import binding_targets, bound_material, read_material
from parity.rebase import Rebase
from parity.validate import validate

cfg = ProjectConfig()
wrapper = Usd.Stage.CreateInMemory()                 # a Z-up, metres scene wrapped for Y-up cm
UsdGeom.SetStageUpAxis(wrapper, "Y")
UsdGeom.SetStageMetersPerUnit(wrapper, 0.01)
UsdGeom.Xform.Define(wrapper, "/Root").AddTransformOp().Set(Rebase("Z", 1.0, "Y", 0.01).C)
UsdGeom.Xform.Define(wrapper, "/Root/Box")
UsdGeom.Mesh.Define(wrapper, "/Root/Box/Mesh")
stages = [("wrapper", wrapper)] + [(p, Usd.Stage.Open(p)) for p in sys.argv[2:]]
out = {}
for name, stage in stages:
    report = validate(stage, cfg)
    manifest = build_manifest(stage, cfg)
    assert not diff_manifests(manifest, manifest)
    materials = sum(read_material(m) is not None for p in stage.Traverse() for t in binding_targets(p)
                    if (m := bound_material(t)))
    if find_sun(stage) is not None:
        read_rig(stage)
    if shot_camera(stage) is not None:
        bake_shot(stage)
    out[name] = {"summary": report.summary(), "rules": sorted({i.rule for i in report.issues}),
                 "actors": len(manifest["actors"]), "materials": materials}
print(json.dumps(out))
"""


def test_the_unreal_side_runs_without_numpy(sample_dir, tmp_path):
    cases = build_checks(str(tmp_path / "checks"), ProjectConfig())
    files = [info["usd"] for info in cases.values()] + [str(p) for p in Path(sample_dir).glob("*.usda")]
    proc = subprocess.run([sys.executable, "-c", SCRIPT, str(ROOT), *files], capture_output=True, text=True,
                          timeout=300, check=False)
    assert proc.returncode == 0, proc.stderr[-4000:]
    results = json.loads(proc.stdout.strip().splitlines()[-1])
    assert len(results) == len(files) + 1
    assert any(r["materials"] for r in results.values()), "the cases bind materials; none were read"
    assert "X003" in results["wrapper"]["rules"], results["wrapper"]      # found (a Rebase built) without NumPy
