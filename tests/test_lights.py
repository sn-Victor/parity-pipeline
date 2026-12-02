"""Lights reach Unreal 1:1 whatever exporter wrote them: every light is read the
way Unreal's USD importer reads it (a distant light's intensity is illuminance,
an area light's is radiance), normalize is folded into the intensity with the
area in square metres, and exporter conventions are undone (Blender's suns)."""
import math

import pytest
from pxr import Gf, Usd, UsdGeom, UsdLux

from parity.config import ProjectConfig
from parity.ingest import ingest_stage
from parity.lighting import author_rig, denormalize_lights, light_values, read_rig
from parity.manifest import build_manifest, diff_manifests
from parity.publish import PublishSpec, post_process
from parity.schema import LightingRig

CFG = ProjectConfig()


def stage_in(mpu: float, up: str = "Z", doc: str = "") -> Usd.Stage:
    stage = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageMetersPerUnit(stage, mpu)
    UsdGeom.SetStageUpAxis(stage, up)
    if doc:
        stage.GetRootLayer().documentation = doc
    return stage


def blender_lights(stage: Usd.Stage, unit: float = 1.0) -> Usd.Stage:
    """What Blender's exporter writes (checked with 4.5 and 5.3) for a 1000 W
    point (radius 0.1 m), a 45 degree spot, a 2x1 m 100 W area light and a
    Strength 3 sun with a 0.5 degree disk; unit = scene units per metre."""
    point = UsdLux.SphereLight.Define(stage, "/Point")
    point.CreateRadiusAttr(0.1 * unit)
    point.CreateIntensityAttr(1000 / math.pi)
    point.CreateNormalizeAttr(True)
    spot = UsdLux.SphereLight.Define(stage, "/Spot")
    spot.CreateRadiusAttr(0.1 * unit)
    spot.CreateIntensityAttr(1000 / math.pi)
    spot.CreateNormalizeAttr(True)
    shaping = UsdLux.ShapingAPI.Apply(spot.GetPrim())
    shaping.CreateShapingConeAngleAttr(22.5)
    shaping.CreateShapingConeSoftnessAttr(0.15)
    area = UsdLux.RectLight.Define(stage, "/Area")
    area.CreateWidthAttr(2.0 * unit)
    area.CreateHeightAttr(1.0 * unit)
    area.CreateIntensityAttr(100 / math.pi)
    area.CreateNormalizeAttr(True)
    sun = UsdLux.DistantLight.Define(stage, "/Sun")
    sun.CreateIntensityAttr(0.75)
    sun.CreateAngleAttr(0.25)
    sun.CreateNormalizeAttr(True)
    return stage


def lights(manifest: dict) -> dict:
    return {p: a["light"] for p, a in manifest["actors"].items() if "light" in a}


def test_normalize_is_folded_with_the_area_in_square_metres():
    for mpu, unit in ((1.0, 1.0), (0.01, 100.0)):
        stage = blender_lights(stage_in(mpu), unit)
        assert set(denormalize_lights(stage)) == {"/Point", "/Spot", "/Area", "/Sun"}
        point = UsdLux.SphereLight(stage.GetPrimAtPath("/Point"))
        assert not point.GetNormalizeAttr().Get()
        # 1000 W -> radiance = (P / pi) / (4 pi r^2): the same in metres and centimetres
        assert point.GetIntensityAttr().Get() == pytest.approx(1000 / math.pi / (4 * math.pi * 0.01))
        assert UsdLux.RectLight(stage.GetPrimAtPath("/Area")).GetIntensityAttr().Get() == pytest.approx(100 / math.pi / 2)
        assert UsdLux.DistantLight(stage.GetPrimAtPath("/Sun")).GetIntensityAttr().Get() == 0.75   # illuminance


def test_the_area_is_measured_in_world_space():
    stage = stage_in(1.0)
    UsdGeom.Xformable(UsdGeom.Xform.Define(stage, "/Big")).AddScaleOp().Set(Gf.Vec3f(2, 2, 2))
    disk = UsdLux.DiskLight.Define(stage, "/Big/Disk")
    disk.CreateRadiusAttr(0.5)
    disk.CreateIntensityAttr(10.0)
    disk.CreateNormalizeAttr(True)
    cyl = UsdLux.CylinderLight.Define(stage, "/Cyl")
    cyl.CreateRadiusAttr(0.5)
    cyl.CreateLengthAttr(2.0)
    cyl.CreateIntensityAttr(10.0)
    cyl.CreateNormalizeAttr(True)
    for t in (1, 2):                                  # animated intensity: every sample is folded
        disk.GetIntensityAttr().Set(10.0 * t, t)
    denormalize_lights(stage)
    world_disk = math.pi * 0.5 ** 2 * 4               # scaled by 2 in x and y
    assert disk.GetIntensityAttr().Get(2) == pytest.approx(20.0 / world_disk)
    assert cyl.GetIntensityAttr().Get() == pytest.approx(10.0 / (2 * math.pi * 0.5 * 2.0))


def test_a_light_reads_the_same_however_the_file_wrote_it():
    a = stage_in(1.0)
    la = UsdLux.SphereLight.Define(a, "/L")
    la.CreateRadiusAttr(0.1)
    la.CreateIntensityAttr(500.0)
    la.CreateExposureAttr(1.0)                         # 500 * 2^1
    la.CreateNormalizeAttr(True)
    la.CreateEnableColorTemperatureAttr(True)          # 6500 K: Unreal's white, no tint
    b = stage_in(0.01, "Y")
    lb = UsdLux.SphereLight.Define(b, "/L")
    lb.CreateRadiusAttr(10.0)
    lb.CreateIntensityAttr(1000.0 / (4 * math.pi * 0.01))
    va = light_values(a.GetPrimAtPath("/L"), Usd.TimeCode.Default(), 1.0)
    vb = light_values(b.GetPrimAtPath("/L"), Usd.TimeCode.Default(), 0.01)
    assert va.keys() == vb.keys() and "temperature" not in va
    assert va["intensity"] == pytest.approx(vb["intensity"]) and va["radius_cm"] == pytest.approx(vb["radius_cm"])
    assert va["radius_cm"] == pytest.approx(10.0)
    la.CreateColorTemperatureAttr(3200.0)
    assert light_values(a.GetPrimAtPath("/L"), Usd.TimeCode.Default(), 1.0)["temperature"] == 3200.0


@pytest.mark.parametrize("doc, converted", [("Blender v4.5.17 LTS", True), ("Blender v5.3.0", True),
                                            ("Blender v4.2.3 LTS", False), ("", False)])
def test_blender_exporter_suns_come_back_to_strength(doc, converted):
    stage, report = ingest_stage(blender_lights(stage_in(1.0, doc=doc)), CFG)
    m = build_manifest(stage, CFG)
    sun = lights(m)["/Sun"]
    assert (sun["intensity"], sun["angle"]) == ((3.0, 0.5) if converted else (0.75, 0.25))
    assert m["lighting"]["sunIntensity"] == sun["intensity"]
    assert any("taken as written" in n for n in report.notes) == doc.startswith("Blender v4.2")
    # the area lights: Unreal gets P = radiance * pi * area = Blender's watts, in any units
    point = lights(m)["/Point"]
    area_m2 = 4 * math.pi * (point["radius_cm"] / 100) ** 2
    assert point["intensity"] * math.pi * area_m2 == pytest.approx(1000.0, rel=1e-3)


def test_ingested_blender_lights_match_however_the_scene_was_scaled():
    metres, _ = ingest_stage(blender_lights(stage_in(1.0, doc="Blender v5.3.0")), CFG)
    cm, _ = ingest_stage(blender_lights(stage_in(0.01, doc="Blender v5.3.0"), 100.0), CFG)
    assert diff_manifests(build_manifest(metres, CFG), build_manifest(cm, CFG)) == []


def test_publish_folds_normalize_before_the_rebase():
    """A normalized light divides by its area in stage units, so baking metres
    into centimetres would dim it 10,000x for a reader that applies normalize."""
    stage = blender_lights(stage_in(1.0))
    UsdGeom.Xform.Define(stage, "/Root")
    stage.SetDefaultPrim(stage.GetPrimAtPath("/Root"))
    before = lights(build_manifest(stage, CFG))
    post_process(stage, PublishSpec(source="test"), CFG)
    assert UsdGeom.GetStageMetersPerUnit(stage) == pytest.approx(0.01)
    after = lights(build_manifest(stage, CFG))
    assert not UsdLux.SphereLight(stage.GetPrimAtPath("/Point")).GetNormalizeAttr().Get()
    assert diff_manifests({"l": before}, {"l": after}) == []


def test_blender_importer_gets_lights_in_its_exporters_units():
    """Blender's USD importer reads power / pi for every light and a sun's
    Strength / 4 at half its angle; Parity's form is turned back into that."""
    from parity.lighting import to_blender_importer
    stage = blender_lights(stage_in(1.0))
    denormalize_lights(stage)
    for path in ("/Sun",):
        light = UsdLux.DistantLight(stage.GetPrimAtPath(path))
        light.GetIntensityAttr().Set(3.0)               # Parity: Strength
        light.GetAngleAttr().Set(0.5)                   # and the full angle
    UsdLux.DistantLight.Define(stage, "/Plain")         # unauthored: the schema's fallbacks count too
    to_blender_importer(stage)
    point = UsdLux.SphereLight(stage.GetPrimAtPath("/Point"))
    assert point.GetNormalizeAttr().Get() and point.GetIntensityAttr().Get() == pytest.approx(1000 / math.pi)
    sun = UsdLux.DistantLight(stage.GetPrimAtPath("/Sun"))
    assert (sun.GetIntensityAttr().Get(), sun.GetAngleAttr().Get()) == pytest.approx((0.75, 0.25))
    plain = UsdLux.DistantLight(stage.GetPrimAtPath("/Plain"))
    assert (plain.GetIntensityAttr().Get(), plain.GetAngleAttr().Get()) == pytest.approx((50000 / 4, 0.265))
    raw = blender_lights(stage_in(1.0))                 # straight from Blender's exporter: already its units
    to_blender_importer(raw, blender_convention=True)
    assert UsdLux.DistantLight(raw.GetPrimAtPath("/Sun")).GetIntensityAttr().Get() == 0.75


def test_an_ingested_file_is_never_taken_for_the_exporters_again():
    once, _ = ingest_stage(blender_lights(stage_in(1.0, doc="Blender v5.3.0")), CFG)
    twice, report = ingest_stage(once, CFG)
    assert not any("Strength" in item for item in report.lights)
    assert diff_manifests(build_manifest(once, CFG), build_manifest(twice, CFG)) == []


def test_the_rig_carries_the_sun_angle():
    stage = stage_in(0.01, "Y")
    author_rig(stage, LightingRig(sun_angle=0.5))
    assert read_rig(stage).sun_angle == pytest.approx(0.5)
    assert read_rig(stage_in(0.01, "Y")).sun_angle == pytest.approx(0.53)   # no sun: the default


def test_the_project_sensor_width_is_configurable(tmp_path):
    (tmp_path / "parity.toml").write_text("[camera]\nsensor_width_mm = 24.89\n")
    assert ProjectConfig.load(tmp_path / "parity.toml").sensor_width_mm == pytest.approx(24.89)
    assert ProjectConfig().sensor_width_mm == 36.0
