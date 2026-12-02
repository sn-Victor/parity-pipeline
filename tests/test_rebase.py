"""Rebasing must not change what Unreal sees: every actor transform, mesh size,
camera, lens and light direction is identical before and after, in Unreal
units. The manifest is exactly that view, so it is the invariant tested here."""
import math
import random

import pytest
from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdSkel, Vt

from parity.convert import convert_point
from parity.manifest import build_manifest, diff_manifests
from parity.rebase import Rebase, axis_rotation, rebase_stage, root_conversion
from parity.validate import validate


def _box(stage, path, half=0.5):
    m = UsdGeom.Mesh.Define(stage, path)
    pts = [(x, y, z) for x in (-half, half) for y in (-half, half) for z in (-half, half)]
    m.CreatePointsAttr(pts)
    m.CreateFaceVertexCountsAttr([4] * 6)
    m.CreateFaceVertexIndicesAttr([0, 1, 3, 2, 4, 6, 7, 5, 0, 4, 5, 1, 2, 3, 7, 6, 0, 2, 6, 4, 1, 5, 7, 3])
    m.CreateNormalsAttr([(0, 0, 1)] * 8)
    m.CreateExtentAttr([(-half,) * 3, (half,) * 3])
    UsdGeom.PrimvarsAPI(m).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray, UsdGeom.Tokens.vertex).Set(
        [(x, y) for x in (0, 1) for y in (0, 1)] * 2)
    return m


def blender_like_stage(path=None) -> Usd.Stage:
    """Z-up, metres, matrix xform ops: what Blender's exporter writes natively."""
    stage = Usd.Stage.CreateNew(str(path)) if path else Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(stage, "Z")
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    stage.SetStartTimeCode(1)
    stage.SetEndTimeCode(10)
    props = UsdGeom.Xform.Define(stage, "/Props")
    UsdGeom.Xformable(props).AddTransformOp().Set(
        Gf.Matrix4d().SetRotate(Gf.Rotation((0, 0, 1), 30)) * Gf.Matrix4d().SetTranslate((1, 2, 0)))
    stage.SetDefaultPrim(props.GetPrim())
    crate = _box(stage, "/Props/Crate")
    op = UsdGeom.Xformable(crate).AddTransformOp()
    op.Set(Gf.Matrix4d().SetScale((1, 2, 3)) * Gf.Matrix4d().SetRotate(Gf.Rotation((1, 1, 0), 40))
           * Gf.Matrix4d().SetTranslate((2, 3, 0.5)))
    cam = UsdGeom.Camera.Define(stage, "/Cam")
    cam.CreateFocalLengthAttr(3.5)        # 35 mm at 1 m/unit (tenths of a unit)
    cam.CreateHorizontalApertureAttr(3.6)
    cam.CreateVerticalApertureAttr(2.025)
    cam.CreateFocusDistanceAttr(7.5)
    cam.CreateFStopAttr(2.8)
    cam.CreateClippingRangeAttr((0.1, 1000))
    cop = UsdGeom.Xformable(cam).AddTransformOp()
    for f in (1, 10):   # Blender camera rotated 80 deg about X looks along +Y-ish
        cop.Set(Gf.Matrix4d().SetRotate(Gf.Rotation((1, 0, 0), 80) * Gf.Rotation((0, 0, 1), f * 3))
                * Gf.Matrix4d().SetTranslate((f * 0.1, -10, 2)), f)
    cam.GetPrim().CreateAttribute("parity:shotCamera", Sdf.ValueTypeNames.Bool, custom=True).Set(True)
    sun = UsdLux.DistantLight.Define(stage, "/Sun")
    UsdGeom.Xformable(sun).AddTransformOp().Set(Gf.Matrix4d().SetRotate(Gf.Rotation((1, 0.2, 0), 35)))
    sun.GetPrim().CreateAttribute("parity:sun", Sdf.ValueTypeNames.Bool, custom=True).Set(True)
    return stage


def test_axis_rotation_matches_dcc_front_views():
    # Blender's -Y (towards the front-view camera) is Maya's +Z
    assert tuple(Gf.Vec3d(0, -1, 0) * axis_rotation("Z", "Y")) == (0, 0, 1)
    assert tuple(Gf.Vec3d(0, 0, 1) * axis_rotation("Z", "Y")) == (0, 1, 0)
    m = axis_rotation("Z", "Y") * axis_rotation("Y", "Z")
    assert all(math.isclose(m[i][j], float(i == j)) for i in range(3) for j in range(3))


def test_rebase_keeps_unreal_view_identical():
    stage = blender_like_stage()
    before = build_manifest(stage)
    report = rebase_stage(stage, "Y", 0.01)
    after = build_manifest(stage)
    assert UsdGeom.GetStageUpAxis(stage) == "Y" and UsdGeom.GetStageMetersPerUnit(stage) == 0.01
    assert report.transforms == 4 and report.cameras == 1 and report.lights == 1
    assert diff_manifests(before, after) == []
    # a 1 m box is 100 cm in Unreal, before and after
    lo, hi = after["actors"]["/Props/Crate"]["mesh"]["bounds_cm"]
    assert [b - a for a, b in zip(lo, hi)] == pytest.approx([100, 100, 100])


def test_rebase_bakes_data_rather_than_adding_a_root_scale():
    stage = blender_like_stage()
    rebase_stage(stage, "Y", 0.01)
    pts = UsdGeom.Mesh(stage.GetPrimAtPath("/Props/Crate")).GetPointsAttr().Get()
    assert max(abs(c) for p in pts for c in p) == pytest.approx(50.0)
    props = UsdGeom.Xformable(stage.GetPrimAtPath("/Props")).GetLocalTransformation()
    assert Gf.Vec3d(props[0][0], props[0][1], props[0][2]).GetLength() == pytest.approx(1.0)
    cam = UsdGeom.Camera(stage.GetPrimAtPath("/Cam"))
    assert cam.GetFocalLengthAttr().Get() == pytest.approx(350.0)   # still 35 mm at 0.01 m/unit
    assert cam.GetClippingRangeAttr().Get() == pytest.approx((10, 100000))
    assert len(UsdGeom.Xformable(cam).GetTimeSamples()) == 2
    assert not [i for i in validate(stage).issues if i.rule in ("S002", "S003", "X003")]


def test_rebase_round_trip_is_identity():
    stage = blender_like_stage()
    original = build_manifest(stage)
    pts = list(UsdGeom.Mesh(stage.GetPrimAtPath("/Props/Crate")).GetPointsAttr().Get())
    rebase_stage(stage, "Y", 0.01)
    rebase_stage(stage, "Z", 1.0)
    back = list(UsdGeom.Mesh(stage.GetPrimAtPath("/Props/Crate")).GetPointsAttr().Get())
    assert all((Gf.Vec3f(a) - Gf.Vec3f(b)).GetLength() < 1e-5 for a, b in zip(pts, back))
    assert diff_manifests(original, build_manifest(stage)) == []


def test_rebase_random_world_points_land_in_same_unreal_position():
    rng = random.Random(7)
    for _ in range(25):
        stage = Usd.Stage.CreateInMemory()
        UsdGeom.SetStageUpAxis(stage, "Z")
        UsdGeom.SetStageMetersPerUnit(stage, 1.0)
        a = UsdGeom.Xform.Define(stage, "/A")
        m = UsdGeom.Mesh.Define(stage, "/A/M")
        local = [(rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-1, 1)) for _ in range(5)]
        m.CreatePointsAttr(local)
        for prim in (a, m):
            axis = Gf.Vec3d(rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-1, 1))
            UsdGeom.Xformable(prim).AddTransformOp().Set(
                Gf.Matrix4d().SetScale(rng.uniform(0.5, 2))
                * Gf.Matrix4d().SetRotate(Gf.Rotation(axis, rng.uniform(0, 360)))
                * Gf.Matrix4d().SetTranslate((rng.uniform(-5, 5), rng.uniform(-5, 5), rng.uniform(-5, 5))))

        def world_ue(stage):
            up, mpu = UsdGeom.GetStageUpAxis(stage), UsdGeom.GetStageMetersPerUnit(stage)
            xf = UsdGeom.Xformable(stage.GetPrimAtPath("/A/M")).ComputeLocalToWorldTransform(Usd.TimeCode.Default())
            pts = UsdGeom.Mesh(stage.GetPrimAtPath("/A/M")).GetPointsAttr().Get()
            return [convert_point(tuple(xf.Transform(Gf.Vec3d(p))), up, mpu) for p in pts]
        before = world_ue(stage)
        rebase_stage(stage, "Y", 0.01)
        after = world_ue(stage)
        for p, q in zip(before, after):
            assert p == pytest.approx(q, rel=1e-6, abs=1e-4)   # float32 points


def test_rebase_skeleton_and_animation():
    stage = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(stage, "Z")
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    UsdSkel.Root.Define(stage, "/Rig")
    skel = UsdSkel.Skeleton.Define(stage, "/Rig/Skel")
    skel.CreateJointsAttr(["root", "root/tip"])
    rest = [Gf.Matrix4d(1).SetTranslate((0, 0, 1)), Gf.Matrix4d().SetRotate(Gf.Rotation((1, 0, 0), 30))
            * Gf.Matrix4d().SetTranslate((0, 0, 2))]
    skel.CreateRestTransformsAttr(Vt.Matrix4dArray(rest))
    skel.CreateBindTransformsAttr(Vt.Matrix4dArray([rest[0], rest[1] * rest[0]]))
    anim = UsdSkel.Animation.Define(stage, "/Rig/Anim")
    anim.CreateJointsAttr(["root", "root/tip"])
    anim.CreateTranslationsAttr(Vt.Vec3fArray([(0, 0, 1), (0, 0, 2)]))
    q = Gf.Quatf(Gf.Rotation((1, 0, 0), 30).GetQuat())
    anim.CreateRotationsAttr(Vt.QuatfArray([Gf.Quatf(1, 0, 0, 0), q]))
    anim.CreateScalesAttr(Vt.Vec3hArray([(1, 2, 3), (1, 1, 1)]))
    rebase_stage(stage, "Y", 0.01)
    rb = Rebase("Z", 1.0, "Y", 0.01)
    bind = skel.GetBindTransformsAttr().Get()
    # the tip joint's world position is converted like any point: (0, 0, 3) m -> (0, 300, 0) cm
    tip = bind[1].ExtractTranslation()
    expected = rb.point((rest[1] * rest[0]).ExtractTranslation())
    assert tuple(tip) == pytest.approx(tuple(expected), abs=1e-6)
    assert tuple(anim.GetTranslationsAttr().Get()[1]) == pytest.approx((0, 200, 0))
    assert tuple(anim.GetScalesAttr().Get()[0]) == pytest.approx((1, 3, 2))
    # the animated rotation equals the rest rotation expressed in the new basis
    rq = anim.GetRotationsAttr().Get()[1]
    m = Gf.Matrix4d().SetRotate(Gf.Quatd(rq.GetReal(), Gf.Vec3d(rq.GetImaginary())))
    want = rb.conj(Gf.Matrix4d().SetRotate(Gf.Rotation((1, 0, 0), 30)))
    assert all(math.isclose(m[i][j], want[i][j], abs_tol=1e-5) for i in range(3) for j in range(3))


def test_rebase_keeps_untransformed_cameras_and_lights_under_an_xform_aimed():
    """Exporters that don't merge transform and shape write the camera as an
    Xform with an untransformed Camera child; its frame still has to be kept."""
    stage = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(stage, "Z")
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    for path, kind in (("/CamXf", UsdGeom.Camera), ("/SunXf", UsdLux.DistantLight)):
        xf = UsdGeom.Xform.Define(stage, path)
        xf.AddTransformOp().Set(Gf.Matrix4d().SetRotate(Gf.Rotation((1, 0.3, 0), 70))
                                * Gf.Matrix4d().SetTranslate((1, -8, 2)))
        kind.Define(stage, f"{path}/Shape")
    before = build_manifest(stage)
    rebase_stage(stage, "Y", 0.01)
    assert diff_manifests(before, build_manifest(stage)) == []


def test_rebase_point_instancer_keeps_every_instance_in_place():
    stage = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(stage, "Z")
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    _box(stage, "/Inst/Protos/Box")
    inst = UsdGeom.PointInstancer.Define(stage, "/Inst")
    inst.CreatePrototypesRel().SetTargets(["/Inst/Protos/Box"])
    inst.CreateProtoIndicesAttr([0, 0, 0])
    inst.CreatePositionsAttr([(1, 2, 3), (-4, 0.5, 2), (0, 0, 0)])
    rots = [Gf.Rotation((0, 0, 1), 30), Gf.Rotation((1, 1, 0), 120), Gf.Rotation((1, 0, 0), -75)]
    inst.CreateOrientationsAttr(Vt.QuathArray([Gf.Quath(r.GetQuat()) for r in rots]))
    inst.CreateScalesAttr([(1, 2, 3), (0.5, 0.5, 2), (1, 1, 1)])
    t = Usd.TimeCode.Default()
    before = inst.ComputeInstanceTransformsAtTime(t, t)
    rebase_stage(stage, "Y", 0.01)
    after = inst.ComputeInstanceTransformsAtTime(t, t)
    rb = Rebase("Z", 1.0, "Y", 0.01)
    for b, a in zip(before, after):          # each instance, expressed in the new basis
        want = rb.conj(b)
        assert all(math.isclose(a[i][j], want[i][j], rel_tol=2e-3, abs_tol=2e-2) for i in range(4) for j in range(4))


def test_rebase_into_override_layer_leaves_original_untouched(tmp_path):
    src = tmp_path / "blender.usda"
    made = blender_like_stage(src)
    made.GetRootLayer().Save()
    del made
    original_text = src.read_text()
    over = Sdf.Layer.CreateNew(str(tmp_path / "fix.usda"))
    over.subLayerPaths.append("blender.usda")
    src_layer = Sdf.Layer.FindOrOpen(str(src))
    for key in ("upAxis", "metersPerUnit", "startTimeCode", "endTimeCode"):
        over.pseudoRoot.SetInfo(key, src_layer.pseudoRoot.GetInfo(key))
    stage = Usd.Stage.Open(over)
    before = build_manifest(stage)
    rebase_stage(stage, "Y", 0.01)
    assert diff_manifests(before, build_manifest(stage)) == []
    assert src.read_text() == original_text


def test_only_a_group_can_be_a_conversion_wrapper():
    """unwrap converts what is below the prim and drops the prim's own
    transform, so a light's axis rotation (its aim) or a mesh's own placement
    must never be taken for an exporter's conversion wrapper."""
    stage = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(stage, "Y")
    light = UsdLux.DistantLight.Define(stage, "/Sun")
    UsdGeom.XformCommonAPI(light).SetRotate((-90, 0, 0))
    group = UsdGeom.Xform.Define(stage, "/root")
    UsdGeom.XformCommonAPI(group).SetRotate((-90, 0, 0))
    lonely = UsdGeom.Xform.Define(stage, "/empty")
    UsdGeom.XformCommonAPI(lonely).SetRotate((-90, 0, 0))
    _box(stage, "/root/Box")
    assert root_conversion(light.GetPrim()) is None and root_conversion(lonely.GetPrim()) is None
    assert root_conversion(group.GetPrim()) is not None
