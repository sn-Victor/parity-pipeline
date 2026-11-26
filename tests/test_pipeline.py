"""Game data, lighting, cameras, diff, config and the CLI."""
import json
import shutil

import pytest
from pxr import Sdf, Usd, UsdGeom

from parity import gamedata
from parity.cameras import bake_shot, horizontal_fov_deg, shot_info
from parity.cli import main
from parity.config import ProjectConfig, parse_toml_subset
from parity.diff import diff_stages
from parity.lighting import author_rig, read_rig
from parity.schema import LightingRig

SHOT = "shots/sq01/sh010/sh010.usda"


# ------------------------------------------------------------------- game data
def test_game_data_round_trip():
    stage = Usd.Stage.CreateInMemory()
    prim = UsdGeom.Xform.Define(stage, "/Door").GetPrim()
    gamedata.write_game_data(prim, {"blueprint": "/Game/BP/BP_Door", "game:tags": ["Door.Locked"],
                                    "game:bp:OpenAngle": 95.0, "game:bp:Locked": True})
    data = gamedata.read_game_data(prim)
    assert data == {"game:blueprint": "/Game/BP/BP_Door", "game:tags": ["Door.Locked"],
                    "game:bp:OpenAngle": 95.0, "game:bp:Locked": True}
    assert gamedata.blueprint_overrides(data) == {"OpenAngle": 95.0, "Locked": True}
    assert prim.GetAttribute("game:bp:Locked").GetTypeName() == Sdf.ValueTypeNames.Bool


def test_unknown_game_attribute_suggests_fix():
    prim = UsdGeom.Xform.Define(Usd.Stage.CreateInMemory(), "/X").GetPrim()
    with pytest.raises(KeyError, match="did you mean 'game:spawnPoint'"):
        gamedata.write_game_data(prim, {"game:spawnPiont": "player"})


@pytest.mark.parametrize("name, value, ok", [
    ("game:blueprint", "/Game/BP/BP_Door", True), ("game:blueprint", "BP_Door", False),
    ("game:collision", "capsule", True), ("game:collision", "cylinder", False),
    ("game:tags", ["A.B"], True), ("game:tags", ["has space"], False),
    ("game:mass", 0.0, True), ("game:mass", -1.0, False),
])
def test_value_checks(name, value, ok):
    assert (gamedata.check_value(name, value) is None) == ok


# --------------------------------------------------------------------- lighting
def test_rig_round_trip():
    stage = Usd.Stage.CreateInMemory()
    rig = LightingRig(sun_direction=(0.0, 0.6, 0.8), sun_color=(1, 0.5, 0.25), sun_intensity=4.0,
                      sky_color=(0.1, 0.2, 0.3), ground_color=(0.3, 0.2, 0.1), exposure=-0.5)
    author_rig(stage, rig)
    back = read_rig(stage)
    assert back.sun_direction == pytest.approx(rig.sun_direction, abs=1e-6)
    assert back.sun_color == pytest.approx(rig.sun_color)
    assert back.sun_intensity == pytest.approx(4.0)
    assert back.sky_color == pytest.approx(rig.sky_color)
    assert back.exposure == pytest.approx(-0.5)


# ----------------------------------------------------------------------- shots
def test_shot_info_and_bake(sample_dir):
    stage = Usd.Stage.Open(str(sample_dir / SHOT))
    info = shot_info(stage)
    assert (info.name, info.sequence, info.camera) == ("sh010", "sq01", "/World/Cameras/ShotCam")
    shot = bake_shot(stage)
    frames = shot["frames"]
    assert len(frames) == 96 and frames[0]["frame"] == 1001 and frames[-1]["frame"] == 1096
    assert frames[0]["focal_length_mm"] == pytest.approx(28) and frames[-1]["focal_length_mm"] == pytest.approx(50)
    assert frames[0]["sensor_width_mm"] == pytest.approx(36)
    assert frames[0]["location"] == pytest.approx([380, 520, 170])   # USD (380,170,520) -> UE (x, z, y)
    # aimed at the door: UE direction from camera to target (0,-300,110)
    pitch, yaw, _ = frames[0]["rotation"]
    assert yaw == pytest.approx(-114.8637, abs=1e-3) and pitch == pytest.approx(-3.7982, abs=1e-3)
    assert 35 < horizontal_fov_deg(frames[-1]) < 40
    yaws = [f["rotation"][1] for f in frames]
    assert max(abs(a - b) for a, b in zip(yaws, yaws[1:])) < 5   # continuous, no wraps


# ------------------------------------------------------------------------ diff
def test_diff_reports_semantic_changes(sample, tmp_path):
    shot = sample / SHOT
    v2 = shot.with_name("sh010_v2.usda")
    shutil.copy(shot, v2)
    anim2 = shot.with_name("anim_v2.usda")
    shutil.copy(shot.with_name("anim.usda"), anim2)
    layer = Sdf.Layer.FindOrOpen(str(v2))
    layer.subLayerPaths = ["lighting.usda", "anim_v2.usda", "layout.usda"]
    layer.Save()
    stage = Usd.Stage.Open(str(v2))
    stage.SetEditTarget(Sdf.Layer.FindOrOpen(str(anim2)))
    focal = UsdGeom.Camera(stage.GetPrimAtPath("/World/Cameras/ShotCam")).GetFocalLengthAttr()
    for f in range(1050, 1056):
        focal.Set(85.0, f)
    stage.GetEditTarget().GetLayer().Save()
    stage.SetEditTarget(stage.GetRootLayer())
    stage.DefinePrim("/World/Set/Crate_04", "Xform")
    stage.GetPrimAtPath("/World/Set/Crate_01").GetAttribute("game:tags").Set(["Loot.Rare"])
    stage.GetRootLayer().Save()

    changes = diff_stages(Usd.Stage.Open(str(shot)), Usd.Stage.Open(str(v2)))
    kinds = {(c.kind, c.path) for c in changes}
    assert ("keys", "/World/Cameras/ShotCam") in kinds
    assert ("added", "/World/Set/Crate_04") in kinds
    assert ("value", "/World/Set/Crate_01") in kinds
    keys = next(c for c in changes if c.kind == "keys")
    assert "6 key value(s) changed" in keys.detail


def test_diff_identical(sample_dir):
    s = Usd.Stage.Open(str(sample_dir / SHOT))
    assert diff_stages(s, Usd.Stage.Open(str(sample_dir / SHOT))) == []


# ---------------------------------------------------------------------- config
def test_config_load_and_unknown_key(tmp_path):
    (tmp_path / "parity.toml").write_text('[project]\nfps = 30\n[unreal]\ncontent_root = "/Game/X"\n')
    cfg = ProjectConfig.load(tmp_path / "parity.toml")
    assert cfg.fps == 30 and cfg.content_root == "/Game/X"
    (tmp_path / "bad.toml").write_text("[project]\nfsp = 30\n")
    with pytest.raises(ValueError, match="fsp"):
        ProjectConfig.load(tmp_path / "bad.toml")


def test_toml_fallback_parser_matches_tomllib():
    import tomllib
    text = '[a]\nx = 1\ny = 2.5\nz = "s # not a comment"\nflag = true  # comment\nlist = ["a", "b"]\n[b]\nq = false\n'
    assert parse_toml_subset(text) == tomllib.loads(text)


# ------------------------------------------------------------------------- cli
def test_cli_inspect_bake_reference(sample_dir, tmp_path, capsys):
    assert main(["inspect", str(sample_dir / SHOT)]) == 0
    out = capsys.readouterr().out
    assert "shot=sh010" in out and "blueprint=/Game/Parity/Blueprints/BP_Door" in out
    assert main(["bake-shot", str(sample_dir / SHOT), "-o", str(tmp_path / "cam.json")]) == 0
    assert len(json.loads((tmp_path / "cam.json").read_text())["frames"]) == 96
    assert main(["reference", str(sample_dir / SHOT), "-o", str(tmp_path / "ref"), "--size", "32"]) == 0
    assert (tmp_path / "ref" / "MI_Crate.png").exists() and (tmp_path / "ref" / "contact_sheet.png").exists()
    ref = str(tmp_path / "ref" / "MI_Crate.png")
    assert main(["compare", ref, ref, "--mask-ball", "--heatmap", str(tmp_path / "h.png")]) == 0
    assert main(["compare", ref, str(tmp_path / "ref" / "MI_Glow.png")]) == 1
