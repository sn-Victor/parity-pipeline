"""Build a small, production-shaped sample: assets, textures and a layered
shot, plus a deliberately broken shot for demonstrating the validator.

    parity sample ./demo

  demo/
    parity.toml
    textures/          crate_basecolor.png, crate_orm.png, crate_normal.png
    assets/            crate.usda, door.usda, lamp.usda, banner.usda (skinned)
    shots/sq01/sh010/  sh010.usda -> layout.usda, anim.usda, lighting.usda
    shots/sq01/sh020/  sh020.usda (broken on purpose)
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from pxr import Gf, Kind, Sdf, Usd, UsdGeom, UsdSkel, Vt

from .gamedata import write_game_data
from .lighting import author_rig
from .materials import ParityMaterial, author_material, bind
from .schema import SHOT_CAMERA_ATTR, SHOT_LAYER_KEY, SCHEMA_VERSION, LightingRig

FPS = 24.0


# --------------------------------------------------------------------- geometry
def _box_mesh(stage, path, size=(100.0, 100.0, 100.0), center=(0.0, 50.0, 0.0)) -> UsdGeom.Mesh:
    """Box with per-face normals and UVs (24 vertices), so hard edges survive."""
    sx, sy, sz = (s / 2 for s in size)
    cx, cy, cz = center
    faces = [  # normal, u axis, v axis
        ((1, 0, 0), (0, 0, -1), (0, 1, 0)), ((-1, 0, 0), (0, 0, 1), (0, 1, 0)),
        ((0, 1, 0), (1, 0, 0), (0, 0, -1)), ((0, -1, 0), (1, 0, 0), (0, 0, 1)),
        ((0, 0, 1), (1, 0, 0), (0, 1, 0)), ((0, 0, -1), (-1, 0, 0), (0, 1, 0)),
    ]
    pts, nrm, st, idx = [], [], [], []
    for n, u, v in faces:
        n, u, v = map(np.array, (n, u, v))
        base = len(pts)
        for du, dv, uv in ((-1, -1, (0, 0)), (1, -1, (1, 0)), (1, 1, (1, 1)), (-1, 1, (0, 1))):
            p = n + du * u + dv * v
            pts.append(Gf.Vec3f(cx + p[0] * sx, cy + p[1] * sy, cz + p[2] * sz))
            nrm.append(Gf.Vec3f(*map(float, n)))
            st.append(Gf.Vec2f(*uv))
        idx += [base, base + 1, base + 2, base + 3]
    mesh = UsdGeom.Mesh.Define(stage, path)
    mesh.CreatePointsAttr(pts)
    mesh.CreateFaceVertexCountsAttr([4] * 6)
    mesh.CreateFaceVertexIndicesAttr(idx)
    mesh.CreateNormalsAttr(nrm)
    mesh.SetNormalsInterpolation(UsdGeom.Tokens.faceVarying)
    mesh.CreateSubdivisionSchemeAttr(UsdGeom.Tokens.none)
    UsdGeom.PrimvarsAPI(mesh).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray,
                                            UsdGeom.Tokens.faceVarying).Set(st)
    mesh.CreateExtentAttr(UsdGeom.Boundable.ComputeExtentFromPlugins(mesh, Usd.TimeCode.Default()))
    return mesh


def _column_mesh(stage, path, radius=8.0, height=200.0, rings=8, segments=12) -> UsdGeom.Mesh:
    pts, nrm, st, counts, idx = [], [], [], [], []
    for r in range(rings + 1):
        y = height * r / rings
        for s in range(segments + 1):
            a = 2 * math.pi * s / segments
            pts.append(Gf.Vec3f(radius * math.cos(a), y, radius * math.sin(a)))
            nrm.append(Gf.Vec3f(math.cos(a), 0.0, math.sin(a)))
            st.append(Gf.Vec2f(s / segments, r / rings))
    row = segments + 1
    for r in range(rings):
        for s in range(segments):
            a, b = r * row + s, r * row + s + 1
            counts.append(4)
            idx += [a, a + row, b + row, b]
    mesh = UsdGeom.Mesh.Define(stage, path)
    mesh.CreatePointsAttr(pts)
    mesh.CreateFaceVertexCountsAttr(counts)
    mesh.CreateFaceVertexIndicesAttr(idx)
    mesh.CreateNormalsAttr(nrm)
    mesh.SetNormalsInterpolation(UsdGeom.Tokens.vertex)
    mesh.CreateSubdivisionSchemeAttr(UsdGeom.Tokens.none)
    UsdGeom.PrimvarsAPI(mesh).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray,
                                            UsdGeom.Tokens.vertex).Set(st)
    mesh.CreateExtentAttr(UsdGeom.Boundable.ComputeExtentFromPlugins(mesh, Usd.TimeCode.Default()))
    return mesh


# --------------------------------------------------------------------- textures
def _write_textures(tex_dir: Path) -> None:
    from PIL import Image
    tex_dir.mkdir(parents=True, exist_ok=True)
    n = 256
    y, x = np.mgrid[0:n, 0:n] / n
    planks = (np.floor(y * 4) % 2)[..., None]
    grain = (0.5 + 0.5 * np.sin(x * 60 + np.sin(y * 9) * 3))[..., None]
    base = np.array([168, 112, 64]) * (0.8 + 0.12 * grain + 0.08 * planks)
    edge = (np.minimum.reduce([x, y, 1 - x, 1 - y]) < 0.06)[..., None]
    base = np.where(edge, np.array([90, 92, 96]), base)
    Image.fromarray(base.clip(0, 255).astype(np.uint8)).save(tex_dir / "crate_basecolor.png")
    ao = 255 * (0.75 + 0.25 * np.minimum(1, np.minimum.reduce([x, y, 1 - x, 1 - y]) * 12))
    rough = np.where(edge[..., 0], 90, 200 - 30 * grain[..., 0])
    metal = np.where(edge[..., 0], 255, 0)
    Image.fromarray(np.stack([ao, rough, metal], -1).clip(0, 255).astype(np.uint8)).save(tex_dir / "crate_orm.png")
    groove = np.cos(y * 4 * 2 * np.pi) * 0.25
    nrm = np.stack([np.zeros_like(x), groove, np.ones_like(x)], -1)
    nrm /= np.linalg.norm(nrm, axis=-1, keepdims=True)
    Image.fromarray(((nrm * 0.5 + 0.5) * 255).astype(np.uint8)).save(tex_dir / "crate_normal.png")


# ------------------------------------------------------------------------ assets
def _new_stage(path: Path, root: str, kind=Kind.Tokens.component) -> tuple[Usd.Stage, Usd.Prim]:
    path.parent.mkdir(parents=True, exist_ok=True)
    stage = Usd.Stage.CreateNew(str(path))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
    UsdGeom.SetStageMetersPerUnit(stage, 0.01)
    prim = UsdGeom.Xform.Define(stage, f"/{root}").GetPrim()
    Usd.ModelAPI(prim).SetKind(kind)
    stage.SetDefaultPrim(prim)
    return stage, prim


def _asset_crate(out: Path):
    stage, root = _new_stage(out / "assets" / "crate.usda", "Crate")
    mesh = _box_mesh(stage, "/Crate/Geo/CrateMesh")
    mat = author_material(stage, "/Crate/Materials/MI_Crate", ParityMaterial("MI_Crate", {
        "baseColor": (1.0, 1.0, 1.0), "baseColorTexture": "../textures/crate_basecolor.png",
        "roughness": 1.0, "metallic": 1.0, "ormTexture": "../textures/crate_orm.png",
        "normalTexture": "../textures/crate_normal.png", "normalConvention": "opengl",
    }))
    bind(mesh.GetPrim(), mat)
    write_game_data(root, {"game:collision": "box", "game:simulatePhysics": True, "game:mass": 35.0,
                           "game:lodGroup": "SmallProp", "game:tags": ["Breakable", "Prop.Crate"]})
    stage.Save()


def _asset_door(out: Path):
    stage, root = _new_stage(out / "assets" / "door.usda", "Door")
    frame = _box_mesh(stage, "/Door/Geo/Frame", size=(140, 230, 30), center=(0, 115, 0))
    # the hinge has to be an Xform: transform ops on an untyped prim are read by nobody (X004)
    UsdGeom.Xform.Define(stage, "/Door/Geo/Hinge").AddTranslateOp().Set(Gf.Vec3d(-55, 0, 0))
    panel = _box_mesh(stage, "/Door/Geo/Hinge/Panel", size=(110, 210, 8), center=(55, 105, 0))
    stone = author_material(stage, "/Door/Materials/MI_Stone", ParityMaterial("MI_Stone", {
        "baseColor": (0.32, 0.30, 0.28), "roughness": 0.85}))
    wood = author_material(stage, "/Door/Materials/MI_PaintedWood", ParityMaterial("MI_PaintedWood", {
        "shadingModel": "stylized", "baseColor": (0.55, 0.12, 0.08), "roughness": 0.4,
        "rampSteps": 3.0, "rampSoftness": 0.06, "rimStrength": 0.35}))
    bind(frame.GetPrim(), stone)
    bind(panel.GetPrim(), wood)
    write_game_data(root, {"game:blueprint": "/Game/Parity/Blueprints/BP_Door",
                           "game:tags": ["Interactable", "Door.Locked"],
                           "game:bp:OpenAngle": 95.0, "game:bp:RequiredKey": "Key_Vault"})
    stage.Save()


def _asset_lamp(out: Path):
    stage, root = _new_stage(out / "assets" / "lamp.usda", "Lamp")
    post = _column_mesh(stage, "/Lamp/Geo/Post", radius=5, height=300, rings=2)
    bulb = _box_mesh(stage, "/Lamp/Geo/Bulb", size=(30, 30, 30), center=(0, 310, 0))
    metal = author_material(stage, "/Lamp/Materials/MI_Iron", ParityMaterial("MI_Iron", {
        "baseColor": (0.56, 0.57, 0.58), "metallic": 1.0, "roughness": 0.45}))
    glow = author_material(stage, "/Lamp/Materials/MI_Glow", ParityMaterial("MI_Glow", {
        "baseColor": (0.9, 0.8, 0.6), "emissiveColor": (1.0, 0.7, 0.35), "emissiveIntensity": 3.0,
        "roughness": 0.3}))
    bind(post.GetPrim(), metal)
    bind(bulb.GetPrim(), glow)
    write_game_data(root, {"game:collision": "capsule", "game:nanite": False, "game:castShadow": True})
    stage.Save()


def _asset_banner(out: Path):
    """A skinned column with a 3-joint skeleton and a sway animation (UsdSkel)."""
    stage, root = _new_stage(out / "assets" / "banner.usda", "Banner")
    skel_root = UsdSkel.Root.Define(stage, "/Banner/Rig")
    skel = UsdSkel.Skeleton.Define(stage, "/Banner/Rig/Skel")
    joints = ["root", "root/mid", "root/mid/tip"]
    skel.CreateJointsAttr(joints)
    bind_xf = [Gf.Matrix4d(1).SetTranslate(Gf.Vec3d(0, y, 0)) for y in (0, 100, 200)]
    rest = [Gf.Matrix4d(1), Gf.Matrix4d(1).SetTranslate(Gf.Vec3d(0, 100, 0)),
            Gf.Matrix4d(1).SetTranslate(Gf.Vec3d(0, 100, 0))]
    skel.CreateBindTransformsAttr(Vt.Matrix4dArray(bind_xf))
    skel.CreateRestTransformsAttr(Vt.Matrix4dArray(rest))

    mesh = _column_mesh(stage, "/Banner/Rig/Cloth", radius=10, height=200, rings=8)
    pts = mesh.GetPointsAttr().Get()
    indices, weights = [], []
    for p in pts:  # two influences per vertex, blended along the height
        t = p[1] / 100.0
        j = min(int(t), 1)
        w = t - j
        indices += [j, j + 1]
        weights += [1.0 - w, w]
    binding = UsdSkel.BindingAPI.Apply(mesh.GetPrim())
    binding.CreateSkeletonRel().SetTargets([skel.GetPath()])
    binding.CreateJointIndicesPrimvar(False, 2).Set(indices)
    binding.CreateJointWeightsPrimvar(False, 2).Set(weights)
    binding.CreateGeomBindTransformAttr(Gf.Matrix4d(1))

    anim = UsdSkel.Animation.Define(stage, "/Banner/Rig/Sway")
    anim.CreateJointsAttr(joints)
    anim.CreateTranslationsAttr(Vt.Vec3fArray([Gf.Vec3f(0, 0, 0), Gf.Vec3f(0, 100, 0), Gf.Vec3f(0, 100, 0)]))
    anim.CreateScalesAttr(Vt.Vec3hArray([Gf.Vec3h(1, 1, 1)] * 3))
    rot = anim.CreateRotationsAttr()
    for f in range(1, 49):
        a = math.sin(f / 48 * 2 * math.pi) * 12
        q = [Gf.Quatf(Gf.Rotation(Gf.Vec3d(0, 0, 1), a * k).GetQuat()) for k in (0.3, 1.0, 1.4)]
        rot.Set(Vt.QuatfArray(q), f)
    UsdSkel.BindingAPI.Apply(skel.GetPrim()).CreateAnimationSourceRel().SetTargets([anim.GetPath()])
    UsdSkel.BindingAPI.Apply(skel_root.GetPrim())
    cloth = author_material(stage, "/Banner/Materials/MI_Cloth", ParityMaterial("MI_Cloth", {
        "shadingModel": "stylized", "baseColor": (0.12, 0.32, 0.7), "roughness": 0.7, "rampSteps": 2.0,
        "rimStrength": 0.5, "rimColor": (0.7, 0.85, 1.0)}))
    bind(mesh.GetPrim(), cloth)
    stage.SetStartTimeCode(1)
    stage.SetEndTimeCode(48)
    stage.SetTimeCodesPerSecond(FPS)
    stage.SetFramesPerSecond(FPS)
    stage.Save()


# ------------------------------------------------------------------------- shots
def _layer(path: Path) -> Sdf.Layer:
    path.parent.mkdir(parents=True, exist_ok=True)
    layer = Sdf.Layer.CreateNew(str(path))
    return layer


def _shot_sh010(out: Path):
    shot_dir = out / "shots" / "sq01" / "sh010"
    for name in ("layout", "anim", "lighting"):
        _layer(shot_dir / f"{name}.usda").Save()
    root_path = shot_dir / "sh010.usda"
    stage = Usd.Stage.CreateNew(str(root_path))
    root_layer = stage.GetRootLayer()
    root_layer.subLayerPaths = ["lighting.usda", "anim.usda", "layout.usda"]  # strongest first
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
    UsdGeom.SetStageMetersPerUnit(stage, 0.01)
    stage.SetTimeCodesPerSecond(FPS)
    stage.SetFramesPerSecond(FPS)
    stage.SetStartTimeCode(1001)
    stage.SetEndTimeCode(1096)
    root_layer.customLayerData = {SHOT_LAYER_KEY: {
        "shot": "sh010", "sequence": "sq01", "schemaVersion": SCHEMA_VERSION,
        "camera": "/World/Cameras/ShotCam"}}

    world = UsdGeom.Xform.Define(stage, "/World")
    stage.SetDefaultPrim(world.GetPrim())

    # --- layout layer: set dressing and gameplay placement
    stage.SetEditTarget(Usd.EditTarget(Sdf.Layer.FindOrOpen(str(shot_dir / "layout.usda"))))
    ground = _box_mesh(stage, "/World/Set/Ground", size=(3000, 10, 3000), center=(0, -5, 0))
    gmat = author_material(stage, "/World/Set/Materials/MI_Ground", ParityMaterial("MI_Ground", {
        "baseColor": (0.24, 0.22, 0.18), "roughness": 0.95, "uvTiling": (8.0, 8.0)}))
    bind(ground.GetPrim(), gmat)
    write_game_data(ground.GetPrim(), {"game:collision": "complex", "game:lodGroup": "LevelArchitecture"})

    def place(name, asset, t, ry=0.0, s=1.0, time_offset=0.0):
        prim = stage.DefinePrim(f"/World/Set/{name}", "Xform")
        # assets animate from frame 1; a layer offset retimes them into shot frames
        prim.GetReferences().AddReference(f"../../../assets/{asset}.usda", Sdf.LayerOffset(time_offset))
        xf = UsdGeom.Xformable(prim)
        xf.AddTranslateOp().Set(Gf.Vec3d(*t))
        xf.AddRotateYOp().Set(ry)
        if s != 1.0:
            xf.AddScaleOp().Set(Gf.Vec3f(s, s, s))
        return prim

    place("Crate_01", "crate", (-220, 0, 120), 15)
    place("Crate_02", "crate", (-200, 100, 130), -10, 0.8)
    place("Crate_03", "crate", (-330, 0, 40), 40)
    place("Door_01", "door", (0, 0, -300))
    place("Lamp_01", "lamp", (220, 0, -150))
    place("Lamp_02", "lamp", (-260, 0, -220))
    place("Banner_01", "banner", (120, 0, -280), time_offset=1000.0)
    spawn = UsdGeom.Xform.Define(stage, "/World/Gameplay/PlayerStart")
    spawn.AddTranslateOp().Set(Gf.Vec3d(0, 0, 400))
    write_game_data(spawn.GetPrim(), {"game:spawnPoint": "player"})

    # --- anim layer: camera move and the door opening
    stage.SetEditTarget(Usd.EditTarget(Sdf.Layer.FindOrOpen(str(shot_dir / "anim.usda"))))
    UsdGeom.Xform.Define(stage, "/World/Cameras")
    cam = UsdGeom.Camera.Define(stage, "/World/Cameras/ShotCam")
    cam.GetPrim().CreateAttribute(SHOT_CAMERA_ATTR, Sdf.ValueTypeNames.Bool, custom=True).Set(True)
    cam.CreateHorizontalApertureAttr(36.0)
    cam.CreateVerticalApertureAttr(20.25)
    cam.CreateClippingRangeAttr(Gf.Vec2f(5.0, 100000.0))
    cam.CreateFStopAttr(2.8)
    translate = cam.AddTranslateOp()
    rotate = cam.AddRotateXYZOp()
    focal = cam.CreateFocalLengthAttr()
    focus = cam.CreateFocusDistanceAttr()
    for f in range(1001, 1097):
        t = (f - 1001) / 95.0
        e = t * t * (3 - 2 * t)
        pos = Gf.Vec3d(380 - 330 * e, 170 - 30 * e, 520 - 260 * e)
        target = Gf.Vec3d(0, 110, -300)
        d = target - pos
        yaw = math.degrees(math.atan2(-d[0], -d[2]))
        pitch = math.degrees(math.atan2(d[1], math.hypot(d[0], d[2])))
        translate.Set(pos, f)
        rotate.Set(Gf.Vec3f(pitch, yaw, 0.0), f)
        focal.Set(28.0 + 22.0 * e, f)
        focus.Set(float(d.GetLength()), f)
    hinge = stage.OverridePrim("/World/Set/Door_01/Geo/Hinge")
    hinge_rot = UsdGeom.Xformable(hinge).AddRotateYOp(opSuffix="open")
    for f, a in ((1001, 0.0), (1040, 0.0), (1080, -95.0), (1096, -95.0)):
        hinge_rot.Set(a, f)

    # --- lighting layer: the shared rig
    stage.SetEditTarget(Usd.EditTarget(Sdf.Layer.FindOrOpen(str(shot_dir / "lighting.usda"))))
    author_rig(stage, LightingRig(sun_direction=(0.45, 0.75, 0.5), sun_intensity=3.2, exposure=-1.0))

    for layer in stage.GetLayerStack(includeSessionLayers=False):
        layer.Save()


def _shot_broken(out: Path):
    """sh020: everything artists commonly get wrong, for the validator demo."""
    path = out / "shots" / "sq01" / "sh020" / "sh020.usda"
    path.parent.mkdir(parents=True, exist_ok=True)
    stage = Usd.Stage.CreateNew(str(path))
    stage.SetTimeCodesPerSecond(30)          # wrong fps; no units, no up axis, no default prim
    UsdGeom.Xform.Define(stage, "/World")
    m = UsdGeom.Mesh.Define(stage, "/World/Pièce_01")               # non-ASCII: valid USD, bad Unreal asset name
    m.CreatePointsAttr([Gf.Vec3f(0, 0, 0), Gf.Vec3f(1, 0, 0), Gf.Vec3f(0, 1, 0)])
    m.CreateFaceVertexCountsAttr([3])
    m.CreateFaceVertexIndicesAttr([0, 1, 5])                      # out of range
    mirrored = _box_mesh(stage, "/World/Mirrored")                 # no material
    UsdGeom.Xformable(mirrored).AddScaleOp().Set(Gf.Vec3f(-1, 1, 1))
    crate = _box_mesh(stage, "/World/Crate")
    mat = author_material(stage, "/World/Materials/MI_Bad", ParityMaterial("MI_Bad", {
        "baseColor": (0.0, 0.0, 0.0), "roughness": 1.4, "metallic": 0.5,
        "ormTexture": "../../../textures/missing_orm.png"}))
    stage.GetPrimAtPath("/World/Materials/MI_Bad/ParityContract").GetAttribute(
        "inputs:ormTexture").SetColorSpace("sRGB")                # wrong colour space
    bind(crate.GetPrim(), mat)
    write_game_data(crate.GetPrim(), {"game:blueprint": "BP_Crate"})          # not an object path
    crate.GetPrim().CreateAttribute("game:colision", Sdf.ValueTypeNames.Token, custom=True).Set("box")  # typo
    for name in ("CamA", "CamB"):                                     # ambiguous shot camera
        cam = UsdGeom.Camera.Define(stage, f"/World/{name}")
        cam.CreateFocalLengthAttr().Set(35.0, 1.5)                    # sub-frame key
    stage.Save()


def _shot_sh030(out: Path):
    """A second angle on sh010's set: a low push-in on the door, frames 1001-1048.
    It shares sh010's layout and lighting layers and has its own camera layer."""
    shot_dir = out / "shots" / "sq01" / "sh030"
    _layer(shot_dir / "anim.usda").Save()
    stage = Usd.Stage.CreateNew(str(shot_dir / "sh030.usda"))
    stage.GetRootLayer().subLayerPaths = ["../sh010/lighting.usda", "anim.usda", "../sh010/layout.usda"]
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
    UsdGeom.SetStageMetersPerUnit(stage, 0.01)
    stage.SetTimeCodesPerSecond(FPS)
    stage.SetFramesPerSecond(FPS)
    stage.SetStartTimeCode(1001)
    stage.SetEndTimeCode(1048)
    stage.GetRootLayer().customLayerData = {SHOT_LAYER_KEY: {
        "shot": "sh030", "sequence": "sq01", "schemaVersion": SCHEMA_VERSION, "camera": "/World/Cameras/ShotCam"}}
    stage.SetDefaultPrim(UsdGeom.Xform.Define(stage, "/World").GetPrim())
    stage.SetEditTarget(Usd.EditTarget(Sdf.Layer.FindOrOpen(str(shot_dir / "anim.usda"))))
    UsdGeom.Xform.Define(stage, "/World/Cameras")
    cam = UsdGeom.Camera.Define(stage, "/World/Cameras/ShotCam")
    cam.GetPrim().CreateAttribute(SHOT_CAMERA_ATTR, Sdf.ValueTypeNames.Bool, custom=True).Set(True)
    cam.CreateHorizontalApertureAttr(36.0)
    cam.CreateVerticalApertureAttr(20.25)
    cam.CreateClippingRangeAttr(Gf.Vec2f(5.0, 100000.0))
    translate, rotate = cam.AddTranslateOp(), cam.AddRotateXYZOp()
    cam.CreateFocalLengthAttr(35.0)
    for f in range(1001, 1049):
        t = (f - 1001) / 47.0
        pos = Gf.Vec3d(-260 + 120 * t, 60, -40 - 90 * t)
        d = Gf.Vec3d(0, 120, -300) - pos
        translate.Set(pos, f)
        rotate.Set(Gf.Vec3f(math.degrees(math.atan2(d[1], math.hypot(d[0], d[2]))),
                            math.degrees(math.atan2(-d[0], -d[2])), 0.0), f)
    for layer in stage.GetLayerStack(includeSessionLayers=False):
        layer.Save()


# the sample cut: a wide on sh010, the reverse on sh030 before the door moves, back to sh010 as it opens
SAMPLE_CUT = (("sh010", 1001, 1037), ("sh030", 1001, 1031), ("sh010", 1048, 1097))


def build_sample(out: str | Path) -> dict[str, Path]:
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "parity.toml").write_text(
        '[project]\nfps = 24\nmeters_per_unit = 0.01\nup_axis = "Y"\n\n'
        '[budgets]\nmax_triangles_per_mesh = 200000\nmax_joints = 256\n\n'
        '[unreal]\ncontent_root = "/Game/Parity"\n')
    _write_textures(out / "textures")
    _asset_crate(out)
    _asset_door(out)
    _asset_lamp(out)
    _asset_banner(out)
    _shot_sh010(out)
    _shot_sh030(out)
    _shot_broken(out)
    from .editorial import write_edl
    (out / "edit").mkdir(exist_ok=True)
    edl = write_edl(out / "edit" / "sq01_cut.edl", "sq01_cut", list(SAMPLE_CUT), FPS)
    return {"shot": out / "shots/sq01/sh010/sh010.usda",
            "shot2": out / "shots/sq01/sh030/sh030.usda",
            "broken": out / "shots/sq01/sh020/sh020.usda",
            "edit": edl,
            "config": out / "parity.toml"}
