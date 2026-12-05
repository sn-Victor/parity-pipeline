"""Parity tests that run inside Blender (no pytest needed).

    blender -b --factory-startup --python blender/tests/run_blender_tests.py -- \
        --out OUT_DIR [--sample SAMPLE_DIR] [--only NAME ...]

Writes OUT_DIR/results.json and exits 1 if anything failed. tests/test_blender.py
runs this when a Blender executable is available (PARITY_BLENDER=...).

What is proven here, without Maya or Unreal:
  * a Blender scene exports to the same Unreal manifest as the same scene built
    the way a Maya artist would (Y-up, cm, TRS) - independently constructed
  * Maya-authored assets imported into Blender and exported again give Unreal
    exactly what the Maya file did
  * Blender's GPU runs the generated viewport shader to within rounding of the
    NumPy reference (and through the F12 render + colour management path)
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
import traceback

import bpy
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(REPO, "blender", "addons"))
sys.path.insert(0, REPO)

import parity_blender  # noqa: E402

parity_blender.register()

from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade  # noqa: E402

from parity.config import ProjectConfig  # noqa: E402
from parity.gamedata import write_game_data  # noqa: E402
from parity.images import read_image, save_png  # noqa: E402
from parity.lighting import author_rig  # noqa: E402
from parity.manifest import build_manifest, diff_manifests, manifest_json  # noqa: E402
from parity.materials import ParityMaterial, author_material, bind  # noqa: E402
from parity.schema import SHOT_CAMERA_ATTR, SHOT_LAYER_KEY, LightingRig  # noqa: E402
from parity_blender import export, gamedata, importer, materials, rig  # noqa: E402

ARGS = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []


def _arg(name, default=None):
    return ARGS[ARGS.index(name) + 1] if name in ARGS else default


OUT = os.path.abspath(_arg("--out", os.path.join(bpy.app.tempdir, "parity_blender_tests")))
SAMPLE = _arg("--sample")
ONLY = [ARGS[i + 1] for i, a in enumerate(ARGS) if a == "--only"]
os.makedirs(OUT, exist_ok=True)
CFG = ProjectConfig()            # Y-up, cm, 24 fps: the Maya/Unreal defaults

TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


class Skip(Exception):
    pass


def reset_scene():
    """Empty the file without unloading the add-on."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if not hasattr(bpy.types.Material, "parity"):
        parity_blender.register()
    scene = bpy.context.scene
    scene.render.fps, scene.render.fps_base = 24, 1.0
    scene.frame_start, scene.frame_end = 1, 10
    return scene


def assert_match(a: dict, b: dict, label: str):
    diffs = diff_manifests(a, b)
    if diffs:
        with open(os.path.join(OUT, f"{label}_A.json"), "w") as f:
            f.write(manifest_json(a))
        with open(os.path.join(OUT, f"{label}_B.json"), "w") as f:
            f.write(manifest_json(b))
        raise AssertionError(f"{label}: {len(diffs)} difference(s):\n  " + "\n  ".join(diffs[:25]))


# ===================================================================== scenes
def build_blender_scene():
    """A small production-shaped scene, authored the Blender way (Z-up, metres)."""
    scene = reset_scene()
    scene.render.resolution_x, scene.render.resolution_y = 1920, 1080

    def empty(name, loc=(0, 0, 0), rot_z=0.0, parent=None):
        obj = bpy.data.objects.new(name, None)
        scene.collection.objects.link(obj)
        obj.location, obj.rotation_euler = loc, (0.0, 0.0, rot_z)
        obj.parent = parent
        return obj

    world = empty("World")
    props = empty("Props", (1, 2, 0), math.radians(30), world)
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    crate = bpy.context.object
    crate.name = "Crate"
    crate.parent = props
    crate.location, crate.rotation_euler = (2, 3, 0.5), (0, 0, 0.5)
    mi_crate = materials.create_material("MI_Crate", [crate], baseColor=(0.5, 0.35, 0.2), roughness=0.7)
    mi_metal = materials.create_material("MI_Metal", None, baseColor=(0.56, 0.57, 0.58), metallic=1.0,
                                         roughness=0.3)
    crate.data.materials.append(mi_metal)
    for i, poly in enumerate(crate.data.polygons):
        poly.material_index = 1 if i == 0 else 0
    assert crate.data.materials[0] == mi_crate
    gamedata.set_game_data(crate, collision="box", simulatePhysics=True, mass=35.0, lodGroup="SmallProp",
                           tags=["Breakable", "Prop.Crate"])

    door = empty("Door", (-4, 1, 0), math.radians(90), world)
    gamedata.set_game_data(door, blueprint="/Game/Parity/Blueprints/BP_Door", tags=["Interactable", "Door.Locked"],
                           bp_OpenAngle=95.0, bp_RequiredKey="Key_Vault")
    start = empty("PlayerStart", (0, -3, 0), 0.0, world)
    gamedata.set_game_data(start, spawnPoint="player")

    cam_data = bpy.data.cameras.new("shotCamShape")
    cam_data.lens, cam_data.sensor_width = 35.0, 36.0
    cam_data.clip_start, cam_data.clip_end = 0.1, 1000.0
    cam_data.dof.use_dof, cam_data.dof.focus_distance, cam_data.dof.aperture_fstop = True, 7.5, 2.8
    cam = bpy.data.objects.new("shotCam", cam_data)
    scene.collection.objects.link(cam)
    cam.parent = world
    cam.rotation_euler = (math.radians(90), 0, 0)
    for frame, x in ((1, 0.0), (10, 1.0)):
        cam.location = (x, -10, 2)
        cam.keyframe_insert("location", frame=frame)
    _linear_keys(cam)
    scene.camera = cam
    scene.parity.shot, scene.parity.sequence, scene.parity.camera = "sh010", "sq01", cam
    rig.create_rig(scene)
    return scene


def _linear_keys(obj):
    action = obj.animation_data.action
    curves = getattr(action, "fcurves", None)
    if curves is None:                    # Blender 5 layered actions
        curves = [c for layer in action.layers for strip in layer.strips
                  for bag in strip.channelbags for c in bag.fcurves]
    for fc in curves:
        for kp in fc.keyframe_points:
            kp.interpolation = "LINEAR"


def build_maya_equivalent(path: str) -> Usd.Stage:
    """The same scene, written the way mayaUSD + parity_maya would: Y-up,
    centimetres, translate/rotate ops. Built by hand from the scene description
    (not via parity.rebase), so it is an independent check of the conversion."""
    stage = Usd.Stage.CreateNew(path)
    UsdGeom.SetStageUpAxis(stage, "Y")
    UsdGeom.SetStageMetersPerUnit(stage, 0.01)
    stage.SetTimeCodesPerSecond(24)
    stage.SetFramesPerSecond(24)
    stage.SetStartTimeCode(1)
    stage.SetEndTimeCode(10)

    def xform(path, t=(0, 0, 0), ry=0.0, kind=UsdGeom.Xform):
        p = kind.Define(stage, path)
        api = UsdGeom.XformCommonAPI(p)
        api.SetTranslate(Gf.Vec3d(*t))
        api.SetRotate(Gf.Vec3f(0, ry, 0))
        return p

    world = xform("/World")
    stage.SetDefaultPrim(world.GetPrim())
    xform("/World/Props", (100, 0, -200), 30.0)          # Blender (1, 2, 0) m, 30 deg about up
    crate = xform("/World/Props/Crate", (200, 50, -300), math.degrees(0.5), UsdGeom.Mesh)
    pts = [(x, y, z) for x in (-50, 50) for y in (-50, 50) for z in (-50, 50)]
    crate.CreatePointsAttr(pts)
    crate.CreateFaceVertexCountsAttr([4] * 6)
    crate.CreateFaceVertexIndicesAttr([0, 1, 3, 2, 4, 6, 7, 5, 0, 4, 5, 1, 2, 3, 7, 6, 0, 2, 6, 4, 1, 5, 7, 3])
    mi_crate = author_material(stage, "/World/Materials/MI_Crate", ParityMaterial(
        "MI_Crate", {"baseColor": (0.5, 0.35, 0.2), "roughness": 0.7}))
    mi_metal = author_material(stage, "/World/Materials/MI_Metal", ParityMaterial(
        "MI_Metal", {"baseColor": (0.56, 0.57, 0.58), "metallic": 1.0, "roughness": 0.3}))
    bind(crate.GetPrim(), mi_crate)
    api = UsdShade.MaterialBindingAPI(crate)
    s_metal = api.CreateMaterialBindSubset("MI_Metal", [0])
    s_crate = api.CreateMaterialBindSubset("MI_Crate", [1, 2, 3, 4, 5])
    bind(s_metal.GetPrim(), mi_metal)
    bind(s_crate.GetPrim(), mi_crate)
    write_game_data(crate.GetPrim(), {"game:collision": "box", "game:simulatePhysics": True, "game:mass": 35.0,
                                      "game:lodGroup": "SmallProp", "game:tags": ["Breakable", "Prop.Crate"]})
    door = xform("/World/Door", (-400, 0, -100), 90.0)
    write_game_data(door.GetPrim(), {"game:blueprint": "/Game/Parity/Blueprints/BP_Door",
                                     "game:tags": ["Interactable", "Door.Locked"],
                                     "game:bp:OpenAngle": 95.0, "game:bp:RequiredKey": "Key_Vault"})
    start = xform("/World/PlayerStart", (0, 0, 300))
    write_game_data(start.GetPrim(), {"game:spawnPoint": "player"})

    cam = UsdGeom.Camera.Define(stage, "/World/shotCam")
    t_op = cam.AddTranslateOp()
    for f in range(1, 11):                               # linear keys, x 0 -> 1 m
        t_op.Set(Gf.Vec3d(100.0 * (f - 1) / 9.0, 200, 1000), f)
    cam.CreateFocalLengthAttr(35.0)
    cam.CreateHorizontalApertureAttr(36.0)
    cam.CreateVerticalApertureAttr(20.25)
    cam.CreateClippingRangeAttr(Gf.Vec2f(10, 100000))
    cam.CreateFocusDistanceAttr(750.0)
    cam.CreateFStopAttr(2.8)
    cam.GetPrim().CreateAttribute(SHOT_CAMERA_ATTR, Sdf.ValueTypeNames.Bool, custom=True).Set(True)
    author_rig(stage, LightingRig(), "/World/Lighting")
    stage.GetRootLayer().customLayerData = {SHOT_LAYER_KEY: {"shot": "sh010", "sequence": "sq01",
                                                             "camera": "/World/shotCam", "schemaVersion": 1}}
    stage.GetRootLayer().Save()
    return stage


# ====================================================================== tests
@test
def blender_export_matches_maya_equivalent():
    build_blender_scene()
    path = os.path.join(OUT, "blender_shot.usda")
    report = export.export_usd(path, selection=False, config=CFG)
    assert report.ok, report.to_text()
    stage = Usd.Stage.Open(path)
    assert UsdGeom.GetStageUpAxis(stage) == "Y" and UsdGeom.GetStageMetersPerUnit(stage) == 0.01
    maya = build_maya_equivalent(os.path.join(OUT, "maya_equivalent.usda"))
    assert_match(build_manifest(stage, CFG), build_manifest(maya, CFG), "blender_vs_maya")
    return f"{len(build_manifest(stage)['actors'])} actors, {report.summary()}"


@test
def export_has_no_root_conversion_transform():
    stage = Usd.Stage.Open(os.path.join(OUT, "blender_shot.usda"))
    world = UsdGeom.Xformable(stage.GetPrimAtPath("/World")).GetLocalTransformation()
    assert world == Gf.Matrix4d(1.0), f"root carries a conversion transform: {world}"
    crate = UsdGeom.Mesh(stage.GetPrimAtPath("/World/Props/Crate"))
    assert max(abs(c) for p in crate.GetPointsAttr().Get() for c in p) == 50.0
    assert not stage.GetPrimAtPath("/_materials"), "Blender's material scope should be replaced"
    assert all(not a.GetName().startswith("userProperties:blender") for p in stage.Traverse()
               for a in p.GetAttributes())
    return "geometry baked to cm, no root scale, no Blender leftovers"


@test
def game_data_round_trips_through_blender_properties():
    reset_scene()
    obj = bpy.data.objects.new("Thing", None)
    bpy.context.scene.collection.objects.link(obj)
    data = {"game:blueprint": "/Game/BP/BP_Chest", "game:tags": ["Loot", "Chest.Gold"], "game:mass": 12.5,
            "game:simulatePhysics": True, "game:bp:Gold": 250, "game:bp:Locked": True, "game:bp:Owner": "npc_7",
            "game:bp:Offset": (1.0, 2.0, 3.0)}
    gamedata.apply_game_data(obj, data)
    from parity.gamedata import canonical
    back = canonical(gamedata.read_game_data(obj))
    assert back == canonical(data), (back, canonical(data))
    return "Blueprint overrides keep int/bool/str/vector types"


@test
def maya_assets_import_and_reexport_identically():
    if not SAMPLE:
        raise Skip("no --sample dir (tests/test_blender.py generates it)")
    lines = []
    for name in ("crate", "door", "lamp"):
        src = os.path.join(SAMPLE, "assets", f"{name}.usda")
        reset_scene()
        info = importer.import_usd(src)
        out = os.path.join(OUT, f"roundtrip_{name}.usda")
        report = export.export_usd(out, selection=False, config=CFG)
        errors = [i for i in report.issues if i.severity.name == "ERROR"]
        assert not errors, f"{name}: " + "; ".join(f"{i.rule} {i.path} {i.message}" for i in errors)
        a = build_manifest(Usd.Stage.Open(src), CFG, include_shot=False)
        b = build_manifest(Usd.Stage.Open(out), CFG, include_shot=False)
        assert_match(a, b, f"roundtrip_{name}")
        lines.append(f"{name}: {info['objects']} objects, {info['materials']} materials")
    return "; ".join(lines)


@test
def blender_reimport_round_trip():
    src = os.path.join(OUT, "blender_shot.usda")
    if not os.path.isfile(src):
        raise Skip("blender_export_matches_maya_equivalent did not run")
    reset_scene()
    importer.import_usd(src)
    out = os.path.join(OUT, "blender_shot_reexport.usda")
    report = export.export_usd(out, selection=False, config=CFG)
    assert report.ok, report.to_text()
    assert_match(build_manifest(Usd.Stage.Open(src), CFG), build_manifest(Usd.Stage.Open(out), CFG),
                 "blender_reimport")
    return "export -> import -> export is lossless for Unreal (shot camera included)"


@test
def principled_materials_convert_to_the_contract():
    reset_scene()
    mat = bpy.data.materials.new("M_Principled")
    if hasattr(mat, "use_nodes"):
        try:
            mat.use_nodes = True
        except (AttributeError, TypeError):
            pass
    bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = (0.2, 0.4, 0.6, 1.0)
    bsdf.inputs["Metallic"].default_value = 1.0
    bsdf.inputs["Roughness"].default_value = 0.25
    bsdf.inputs["Specular IOR Level"].default_value = 0.4
    bsdf.inputs["Emission Color"].default_value = (1.0, 0.5, 0.0, 1.0)
    bsdf.inputs["Emission Strength"].default_value = 2.0
    pm = materials.read_material(mat)
    want = {"baseColor": (0.2, 0.4, 0.6), "metallic": 1.0, "roughness": 0.25, "specular": 0.4,
            "emissiveColor": (1.0, 0.5, 0.0), "emissiveIntensity": 2.0}
    for k, v in want.items():
        got = pm.get(k)
        ok = all(abs(a - b) < 1e-5 for a, b in zip(got, v)) if isinstance(v, tuple) else abs(got - v) < 1e-5
        assert ok, f"{k}: {got} != {v}"
    # a texture on Base Color: the viewport read leaves files alone, Convert keeps the very image
    image = bpy.data.images.new("T_Albedo", 8, 8)
    tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
    tex.image = image
    mat.node_tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    shading = materials.read_material(mat, textures=False)
    assert shading.get("baseColor") == (1.0, 1.0, 1.0) and "baseColorTexture" not in shading.values
    materials.convert_to_parity(mat)
    assert mat.parity.enabled and abs(mat.parity.roughness - 0.25) < 1e-6
    assert mat.parity.baseColorTexture == image
    # an alpha test as the glTF importer writes alphaMode MASK (Blender 4.2+): Alpha = 1 - (alpha < 0.25)
    clip = bpy.data.materials.new("M_Clip")
    try:
        clip.use_nodes = True
    except (AttributeError, TypeError):
        pass
    nodes, links = clip.node_tree.nodes, clip.node_tree.links
    bsdf = next(n for n in nodes if n.type == "BSDF_PRINCIPLED")
    tex = nodes.new("ShaderNodeTexImage")
    tex.image = image
    less, one_minus = nodes.new("ShaderNodeMath"), nodes.new("ShaderNodeMath")
    less.operation, one_minus.operation = "LESS_THAN", "SUBTRACT"
    less.inputs[1].default_value, one_minus.inputs[0].default_value = 0.25, 1.0
    links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    links.new(tex.outputs["Alpha"], less.inputs[0])
    links.new(less.outputs[0], one_minus.inputs[1])
    links.new(one_minus.outputs[0], bsdf.inputs["Alpha"])
    pm = materials.read_material(clip, textures=False)
    assert pm.get("opacityMode") == "masked" and abs(pm.get("opacityMaskClip") - 0.25) < 1e-6, pm.values
    links.new(tex.outputs["Alpha"], bsdf.inputs["Alpha"])          # plain alpha: blended
    assert materials.read_material(clip, textures=False).get("opacityMode") == "translucent"
    return "Principled values and textures become the contract (and Parity materials on request); alpha tests mask"


def build_format_scene():
    """A scene for the format round trips: hierarchy, a scaled mesh, two
    materials, game data on the objects both as Parity properties and as the
    game_* custom properties Maya/Max carry through FBX and glTF, a camera and
    the rig."""
    scene = reset_scene()
    props = bpy.data.objects.new("Props", None)
    scene.collection.objects.link(props)
    props.location, props.rotation_euler = (1, 2, 0), (0, 0, math.radians(30))
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    crate = bpy.context.object
    crate.name = crate.data.name = "Crate"
    crate.parent = props
    crate.location, crate.rotation_euler, crate.scale = (2, 3, 0.5), (0, 0, 0.5), (1, 2, 1)
    bpy.ops.mesh.primitive_uv_sphere_add(radius=0.5)
    ball = bpy.context.object
    ball.name = ball.data.name = "Ball"
    ball.location = (-2, 1, 0.5)
    materials.create_material("MI_Crate", [crate], baseColor=(0.5, 0.35, 0.2), roughness=0.7)
    materials.create_material("MI_Gold", [ball], baseColor=(1.0, 0.77, 0.34), metallic=1.0, roughness=0.3)
    for obj, data in ((crate, {"game:collision": "box", "game:mass": 35.0, "game:tags": ["Breakable"]}),
                      (ball, {"game:simulatePhysics": True})):
        gamedata.set_game_data(obj, **data)
        for key, value in data.items():
            obj[key.replace("game:", "game_")] = ", ".join(value) if isinstance(value, list) else value
    cam = bpy.data.objects.new("ShotCam", bpy.data.cameras.new("ShotCam"))
    scene.collection.objects.link(cam)
    cam.location, cam.rotation_euler = (0.5, -9, 2.5), (math.radians(80), 0, math.radians(4))
    cam.data.lens, cam.data.sensor_width = 40.0, 36.0
    rig.create_rig(scene)
    return scene


@test
def fbx_and_gltf_convert_to_the_same_unreal_data():
    """What `parity ingest model.fbx|.glb` does (Blender's importer, then the
    Parity exporter) gives Unreal what the scene's own Parity export gives it."""
    from parity_blender import convert
    build_format_scene()
    ref = os.path.join(OUT, "formats_ref.usda")
    export.export_usd(ref, selection=False, config=CFG, report_html=False)
    want = build_manifest(Usd.Stage.Open(ref), CFG)
    raw = "export_import_convert_lighting_mode"          # keep light values as they are, both ways
    fbx, glb = os.path.join(OUT, "formats.fbx"), os.path.join(OUT, "formats.glb")
    bpy.ops.export_scene.fbx(filepath=fbx, use_custom_props=True)
    bpy.ops.export_scene.gltf(filepath=glb, export_format="GLB", export_extras=True, export_cameras=True,
                              export_lights=True, **{raw: "RAW"})
    for path, options in ((fbx, {}), (glb, {raw: "RAW"})):
        reset_scene()
        convert.import_model(path, options=options)
        out = os.path.splitext(path)[0] + "_parity.usda"
        export.export_usd(out, selection=False, config=CFG, report_html=False)
        got = build_manifest(Usd.Stage.Open(out), CFG)
        assert_match(want, got, "formats_glb" if path == glb else "formats_fbx")
    return "FBX and glTF: identical, the glTF camera's lens included (rebuilt on the project sensor)"


@test
def blender_stock_usd_ingests_to_the_same_unreal_data():
    """Blender's own USD exporter (axis/unit conversion on a generated root,
    objects as Xform + shape, its material scope) through parity ingest."""
    from parity.ingest import ingest_stage
    build_format_scene()
    ref = os.path.join(OUT, "stock_ref.usda")
    export.export_usd(ref, selection=False, config=CFG, report_html=False)
    stock = os.path.join(OUT, "stock_blender.usda")
    bpy.ops.wm.usd_export(filepath=stock, **export.supported_options(bpy.ops.wm.usd_export, dict(
        convert_orientation=True, export_global_up_selection="Y", export_global_forward_selection="NEGATIVE_Z",
        convert_scene_units="CENTIMETERS", export_custom_properties=True, export_materials=True,
        export_animation=True)))
    stage, report = ingest_stage(Usd.Stage.Open(stock), CFG, OUT)

    def without_rig_prims(m):     # the rig is a sun + sky dome in Parity, a plain sun in a stock export
        m = dict(m)
        m["actors"] = {p: a for p, a in m["actors"].items() if a["type"] not in ("DistantLight", "DomeLight")
                       and not p.startswith("/Lighting")}
        return m
    assert_match(without_rig_prims(build_manifest(Usd.Stage.Open(ref), CFG)),
                 without_rig_prims(build_manifest(stage, CFG)), "stock_usd")
    return report.summary()


def _use_nodes(mat):
    try:
        mat.use_nodes = True
    except (AttributeError, TypeError):          # node trees are always on in Blender 5
        pass


def _gradient():
    return np.linspace(0.1, 0.9, 16, dtype=np.float32).reshape(4, 4, 1)


def _checker():
    return (np.indices((4, 4)).sum(axis=0) % 2).astype(np.float32)[:, :, None]


def build_painted_scene():
    """A box with the material a texture painting tool hands over: base colour,
    separate roughness and metallic maps, a normal map."""
    scene = reset_scene()
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    box = bpy.context.object
    box.name = box.data.name = "Box"
    box.location = (0.5, 1.0, 0.25)
    mat = bpy.data.materials.new("MI_Painted")
    _use_nodes(mat)
    box.data.materials.append(mat)
    tree = mat.node_tree
    bsdf = next(n for n in tree.nodes if n.type == "BSDF_PRINCIPLED")

    def texture(name, pixels, data=True):
        path = os.path.join(OUT, "painted_tex", name + ".png")
        save_png(path, np.asarray(pixels, np.float32))
        image = bpy.data.images.load(path, check_existing=True)
        if data:
            image.colorspace_settings.name = "Non-Color"
        node = tree.nodes.new("ShaderNodeTexImage")
        node.image = image
        return node
    tree.links.new(texture("T_Box_Albedo", np.tile([0.6, 0.4, 0.2], (4, 4, 1)), False).outputs["Color"],
                   bsdf.inputs["Base Color"])
    tree.links.new(texture("T_Box_Roughness", _gradient()).outputs["Color"], bsdf.inputs["Roughness"])
    tree.links.new(texture("T_Box_Metallic", _checker()).outputs["Color"], bsdf.inputs["Metallic"])
    normal_map = tree.nodes.new("ShaderNodeNormalMap")
    tree.links.new(texture("T_Box_Normal", np.tile([0.5, 0.5, 1.0], (4, 4, 1))).outputs["Color"],
                   normal_map.inputs["Color"])
    tree.links.new(normal_map.outputs["Normal"], bsdf.inputs["Normal"])
    return scene


def _painted_reference(name: str):
    """The painted scene's own Parity export: (manifest, ORM pixels)."""
    build_painted_scene()
    ref = os.path.join(OUT, name, "painted.usda")
    export.export_usd(ref, selection=False, config=CFG, report_html=False)
    orm = read_image(os.path.join(OUT, name, "textures", "T_Box_ORM.png"))[0][:, :, :3]
    assert np.allclose(orm[:, :, 0], 1.0) and np.allclose(orm[:, :, 1], _gradient()[:, :, 0], atol=1 / 255)
    assert np.allclose(orm[:, :, 2], _checker()[:, :, 0])
    return build_manifest(Usd.Stage.Open(ref), CFG), orm


@test
def painted_maps_pack_into_orm_through_fbx_obj_and_gltf():
    """Separate roughness/metallic maps (what Substance, Max or Maya hand
    over) become one ORM texture, the same one the Blender scene's own export
    packs, through every format that carries them."""
    from parity_blender import convert
    want, want_orm = _painted_reference("painted_ref")
    paths = {ext: os.path.join(OUT, f"painted.{ext}") for ext in ("fbx", "obj", "glb")}
    bpy.ops.export_scene.fbx(filepath=paths["fbx"], path_mode="ABSOLUTE")
    bpy.ops.wm.obj_export(filepath=paths["obj"], **export.supported_options(bpy.ops.wm.obj_export,
                                                                           {"export_pbr_extensions": True}))
    bpy.ops.export_scene.gltf(filepath=paths["glb"], export_format="GLB")
    done = []
    for ext, path in paths.items():
        reset_scene()
        convert.import_model(path)
        out = os.path.join(OUT, f"painted_{ext}", "painted.usda")
        export.export_usd(out, selection=False, config=CFG, report_html=False)
        got = build_manifest(Usd.Stage.Open(out), CFG)
        orm = got["materials"]["MI_Painted"]["values"]["ormTexture"]
        got_orm = read_image(os.path.join(os.path.dirname(out), "textures", orm))[0][:, :, :3]
        assert np.allclose(got_orm, want_orm, atol=1 / 255), f"{ext}: ORM pixels differ"
        if ext == "glb":    # glTF packs the maps itself (G/B, R white): the texture keeps the exporter's name
            got["materials"]["MI_Painted"]["values"]["ormTexture"] = "T_Box_ORM.png"
        if ext == "obj":    # OBJ has no object transforms (the exporter bakes them into the points)
            assert_match(want["materials"], got["materials"], "painted_obj")
        else:
            assert_match(want, got, f"painted_{ext}")
        done.append(ext.upper())
    return f"{', '.join(done)}: identical (OBJ: materials), the same ORM texture packed from the separate maps"


@test
def materialx_only_blender_export_ingests_to_the_same_unreal_data():
    """Blender's USD exporter with MaterialX instead of UsdPreviewSurface
    (OpenPBR in a node graph, roughness/metallic through extract nodes)."""
    from parity.ingest import ingest_stage
    from parity.materials import read_material
    want, want_orm = _painted_reference("mtlx_ref")
    stock = os.path.join(OUT, "mtlx_stock", "painted.usda")
    bpy.ops.wm.usd_export(filepath=stock, **export.supported_options(bpy.ops.wm.usd_export, dict(
        convert_orientation=True, export_global_up_selection="Y", export_global_forward_selection="NEGATIVE_Z",
        convert_scene_units="CENTIMETERS", export_materials=True, generate_preview_surface=False,
        generate_materialx_network=True, export_textures_mode="KEEP", export_textures=False, relative_paths=True)))
    src = Usd.Stage.Open(stock)
    mat = next(UsdShade.Material(p) for p in src.Traverse() if p.IsA(UsdShade.Material))
    assert read_material(mat).source == "MaterialX open_pbr_surface", read_material(mat).source
    stage, report = ingest_stage(src, CFG, os.path.join(OUT, "mtlx_ingested"))
    assert_match(want, build_manifest(stage, CFG), "materialx")
    assert np.allclose(read_image(report.textures[0])[0][:, :, :3], want_orm, atol=1 / 255)
    return report.summary()


def build_light_scene():
    """The rig, a fill sun and the lights an artist places: point, spot, area."""
    scene = reset_scene()

    def light(name, kind, energy, location, rotation=(0, 0, 0), **props):
        data = bpy.data.lights.new(name, kind)
        data.energy = energy
        for k, v in props.items():
            setattr(data, k, v)
        obj = bpy.data.objects.new(name, data)
        scene.collection.objects.link(obj)
        obj.location, obj.rotation_euler = location, tuple(math.radians(a) for a in rotation)
        return obj
    light("Point", "POINT", 1000.0, (1, 2, 3), shadow_soft_size=0.1, color=(1.0, 0.8, 0.6))
    light("Spot", "SPOT", 800.0, (-2, 0, 4), (30, 0, 45), shadow_soft_size=0.05, spot_size=math.radians(45),
          spot_blend=0.15)
    light("Panel", "AREA", 100.0, (0, -3, 2), (80, 0, 0), shape="RECTANGLE", size=2.0, size_y=1.0)
    light("Fill", "SUN", 1.5, (0, 0, 5), (20, 10, 0), angle=math.radians(2.0))
    rig.create_rig(scene)
    return scene


@test
def blender_stock_usd_lights_reach_unreal_as_the_parity_export():
    """Blender's exporter writes power / pi (normalized) for local lights and
    Strength / 4 at half the angle for suns; through ingest, every light gives
    Unreal what the Parity export gives it."""
    from parity.ingest import ingest_stage
    build_light_scene()
    ref = os.path.join(OUT, "lights_ref.usda")
    export.export_usd(ref, selection=False, config=CFG, report_html=False)
    want = build_manifest(Usd.Stage.Open(ref), CFG)
    stock = os.path.join(OUT, "lights_stock.usda")
    bpy.ops.wm.usd_export(filepath=stock, **export.supported_options(bpy.ops.wm.usd_export, dict(
        convert_orientation=True, export_global_up_selection="Y", export_global_forward_selection="NEGATIVE_Z",
        convert_scene_units="CENTIMETERS", export_lights=True)))
    stage, report = ingest_stage(Usd.Stage.Open(stock), CFG)
    got = build_manifest(stage, CFG)

    def lights(m, rig_path):
        out = {p: {"light": a["light"], "location": a["location"], "rotation": a["rotation"]}
               for p, a in m["actors"].items() if "light" in a and a["type"] != "DomeLight"}
        out["rig sun"] = {"light": out.pop(rig_path)["light"]}   # the rig keeps the direction (lighting), not roll
        return out
    assert_match({"lights": lights(want, "/Lighting/Sun"), "lighting": want["lighting"]},
                 {"lights": lights(got, "/parity_sun"), "lighting": got["lighting"]}, "stock_lights")
    return report.summary()


@test
def parity_lights_round_trip_through_blender():
    """A Parity file's lights (radiance, normalize folded; suns in Strength)
    come back into Blender as the same lights, though Blender's own USD
    importer reads power / pi and a sun's Strength / 4."""
    from parity.checks import compare
    build_light_scene()
    ref = os.path.join(OUT, "lights_roundtrip_ref.usda")
    export.export_usd(ref, selection=False, config=CFG, report_html=False)
    reset_scene()
    importer.import_usd(ref)
    point = bpy.data.objects["Point"].data
    assert abs(point.energy - 1000.0) < 0.5, f"point light came back at {point.energy} W"
    assert abs(bpy.data.objects["Fill"].data.energy - 1.5) < 1e-4, bpy.data.objects["Fill"].data.energy
    again = os.path.join(OUT, "lights_roundtrip_again.usda")
    export.export_usd(again, selection=False, config=CFG, report_html=False)
    diffs = compare(build_manifest(Usd.Stage.Open(ref), CFG), build_manifest(Usd.Stage.Open(again), CFG))
    assert not diffs, "; ".join(diffs[:25])
    return "point, spot, area, fill sun and rig: the same lights after Parity USD -> Blender -> Parity USD"


def build_animated_scene(animated: bool):
    """A mesh with a Parity material, point, spot, area and sun lights and a
    camera. animated: each one also moves, from where the still scene has it
    at frame 1."""
    scene = reset_scene()
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    door = bpy.context.object
    door.name = door.data.name = "Door"
    door.location = (1, 2, 0.5)
    materials.create_material("MI_Door", [door], baseColor=(0.4, 0.3, 0.2), roughness=0.6)
    objects = [door]
    for name, kind, energy, props in (("Bulb", "POINT", 100.0, {"shadow_soft_size": 0.1}),
                                      ("Spot", "SPOT", 200.0, {"spot_size": math.radians(40)}),
                                      ("Panel", "AREA", 50.0, {"size": 1.0}),
                                      ("Moon", "SUN", 2.0, {"angle": math.radians(1)})):
        data = bpy.data.lights.new(name, kind)
        data.energy = energy
        for key, value in props.items():
            setattr(data, key, value)
        obj = bpy.data.objects.new(name, data)
        scene.collection.objects.link(obj)
        obj.location, obj.rotation_euler = (len(objects), -2, 3), (math.radians(30), 0, math.radians(20))
        objects.append(obj)
    cam = bpy.data.objects.new("Cam", bpy.data.cameras.new("Cam"))
    scene.collection.objects.link(cam)
    cam.location, cam.rotation_euler = (0, -8, 2), (math.radians(80), 0, 0)
    objects.append(cam)
    if animated:
        for obj in objects:
            obj.keyframe_insert("location", frame=1)
            obj.location.x += 1.5
            obj.keyframe_insert("location", frame=10)
    scene.frame_set(1)
    return scene


@test
def animated_objects_reach_unreal_as_what_they_are():
    """Blender's exporter writes every animated object as an Xform holding its
    data (merge_parent_xform), which Unreal imports as an empty actor. The
    export gives each one its type back: at frame 1 the animated scene gives
    Unreal what the same scene standing still gives it."""
    build_animated_scene(False)
    still = os.path.join(OUT, "animated_still.usda")
    export.export_usd(still, selection=False, config=CFG, report_html=False)
    build_animated_scene(True)
    moving = os.path.join(OUT, "animated.usda")
    export.export_usd(moving, selection=False, config=CFG, report_html=False)
    stage = Usd.Stage.Open(moving)
    names = ("Door", "Bulb", "Spot", "Panel", "Moon", "Cam")
    types = {p.GetName(): p.GetTypeName() for p in stage.Traverse() if p.GetName() in names}
    assert types == {"Door": "Mesh", "Bulb": "SphereLight", "Spot": "SphereLight", "Panel": "RectLight",
                     "Moon": "DistantLight", "Cam": "Camera"}, types
    assert UsdGeom.Xformable(stage.GetPrimAtPath("/Door")).TransformMightBeTimeVarying()
    assert_match(build_manifest(Usd.Stage.Open(still), CFG, include_shot=False),
                 build_manifest(stage, CFG, include_shot=False), "animated")
    return "an animated mesh (material included), point, spot, area and sun lights and a camera keep their types"


@test
def vertex_colours_reach_unreal_on_the_mesh():
    """A mesh's colour attribute is exported where Unreal's USD importer reads
    vertex colours: displayColor, with the alpha in displayOpacity."""
    reset_scene()
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    cube = bpy.context.object
    cube.name = cube.data.name = "Painted"
    layer = cube.data.color_attributes.new("Wear", "BYTE_COLOR", "CORNER")
    for i, corner in enumerate(layer.data):
        corner.color = (float(i % 2), 0.5, float(1 - i % 2), 1.0 if i % 3 else 0.25)
    materials.create_material("MI_Painted", [cube], baseColor=(0.8, 0.8, 0.8))
    path = os.path.join(OUT, "vertex_colours.usda")
    export.export_usd(path, selection=False, config=CFG, report_html=False)
    stage = Usd.Stage.Open(path)
    api = UsdGeom.PrimvarsAPI(stage.GetPrimAtPath("/Painted"))
    colours, opacity = api.GetPrimvar("displayColor").Get(), api.GetPrimvar("displayOpacity").Get()
    assert len(colours) == 24 and not api.HasPrimvar("Wear"), (len(colours), [p.GetName() for p in api.GetPrimvars()])
    assert abs(colours[1][0] - 1.0) < 0.01 and abs(colours[0][2] - 1.0) < 0.01 and abs(min(opacity) - 0.25) < 0.01
    assert build_manifest(stage, CFG)["actors"]["/Painted"]["mesh"]["vertexColors"]
    return "a colour attribute (RGBA, per face corner) exports as displayColor + displayOpacity"


@test
def check_cases_round_trip_through_blender():
    """The cases the Maya and Unreal check scripts run (parity checks), run in
    Blender: import each with the Parity importer, export it, compare."""
    from parity.checks import build_checks, compare
    cases = build_checks(os.path.join(OUT, "checks"), CFG)
    done = []
    for name, case in cases.items():
        reset_scene()
        importer.import_usd(case["usd"])
        out = os.path.join(OUT, "checks_blender", f"{name}.usda")
        export.export_usd(out, selection=False, config=CFG, report_html=False)
        with open(case["manifest"], encoding="utf-8") as f:
            want = json.load(f)
        diffs = compare(want, build_manifest(Usd.Stage.Open(out), CFG))
        assert not diffs, f"{name}: " + "; ".join(diffs[:25])
        done.append(name)
    return f"{len(done)} cases identical through Blender: {', '.join(done)}"


@test
def preview_network_updates_values_in_place():
    """Dragging a slider must not rebuild the EEVEE/Cycles node tree (EEVEE
    would recompile the shader on every tick); a new texture slot does."""
    reset_scene()
    mat = materials.create_material("MI_Preview", None, baseColor=(0.8, 0.2, 0.1), roughness=0.4)
    nodes = mat.node_tree.nodes
    bsdf = nodes["Parity BSDF"]
    mat.parity.roughness = 0.9
    mat.parity.opacityMode = "translucent"
    mat.parity.opacity = 0.3
    assert nodes["Parity BSDF"] == bsdf, "a value change rebuilt the node tree"
    assert abs(bsdf.inputs["Roughness"].default_value - 0.9) < 1e-6
    assert abs(bsdf.inputs["Alpha"].default_value - 0.3) < 1e-6
    mat.parity.opacityMode = "opaque"
    assert abs(bsdf.inputs["Alpha"].default_value - 1.0) < 1e-6
    image = bpy.data.images.new("T_Base", 4, 4)
    mat.parity.baseColorTexture = image
    tex = nodes.get("Parity baseColorTexture")
    assert tex is not None and tex.image == image, "a new texture slot didn't add its node"
    assert tex.outputs["Color"].links[0].to_node == nodes["Parity Base Color Tint"]
    mat.parity.baseColor = (0.1, 0.2, 0.3)
    assert nodes.get("Parity baseColorTexture") == tex
    tint = materials._socket(nodes["Parity Base Color Tint"].inputs, "B_Color").default_value
    assert all(abs(a - b) < 1e-6 for a, b in zip(tint, (0.1, 0.2, 0.3)))
    return "values update the existing nodes; texture slots rebuild"


@test
def rig_aims_a_parented_sun_in_world_space():
    scene = reset_scene()
    holder = bpy.data.objects.new("Holder", None)
    scene.collection.objects.link(holder)
    holder.rotation_euler = (math.radians(30), math.radians(-50), math.radians(110))
    sun = rig.create_rig(scene)
    sun.parent = holder
    bpy.context.view_layer.update()
    want = LightingRig(sun_direction=(0.3, -0.5, 0.81))
    rig.apply_rig(sun, want)
    bpy.context.view_layer.update()
    got = rig.read_rig(scene).sun_direction
    norm = math.sqrt(sum(c * c for c in want.sun_direction))
    assert all(abs(g - w / norm) < 1e-5 for g, w in zip(got, want.sun_direction)), (got, want.sun_direction)
    return "the rig's direction is the sun's world direction, whatever it is parented to"


def _gpu_available() -> bool:
    try:
        from parity_blender import gpu as pgpu
        pgpu.shader()
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"GPU unavailable: {exc}")
        return False


@test
def viewport_shader_matches_reference_on_gpu():
    if not _gpu_available():
        raise Skip("no GPU context (Blender 4.x in background mode); run without -b")
    from parity.shading.compare import ball_mask, compare
    from parity.shading.reference import render_ball, save_png, to_uint8
    from parity.testdata import MATERIAL_LIBRARY
    from parity_blender import gpu as pgpu
    size = 128
    rig_blender = rig.default_rig_blender()
    worst = (0.0, "")
    for name, values in MATERIAL_LIBRARY.items():
        pm = ParityMaterial(name, dict(values))
        ref = to_uint8(render_ball(pm, rig_blender, size, up_axis="Z"))
        cap = pgpu.render_ball(pm, rig_blender, size)
        save_png(cap, os.path.join(OUT, f"gpu_{name}.png"))
        r = compare(ref, cap, mask=ball_mask(size))
        assert r.mean_de < 0.5 and r.p99_de < 1.5, f"{name}: {r.summary()}"
        worst = max(worst, (r.max_de, name))
    import gpu
    return f"9 materials on {gpu.platform.backend_type_get()}, worst max ΔE {worst[0]:.2f} ({worst[1]})"


@test
def f12_render_through_color_management_matches_reference():
    if not _gpu_available():
        raise Skip("no GPU context")
    from parity.shading.compare import ball_mask, compare
    from parity.shading.reference import render_ball, to_uint8
    from parity.testdata import MATERIAL_LIBRARY
    from parity_blender import gpu as pgpu
    scene = reset_scene()
    size = 128
    rig.create_rig(scene)
    obj = bpy.data.objects.new("Ball", pgpu.sphere_mesh("ball_f12"))
    scene.collection.objects.link(obj)
    materials.create_material("MI_Gold", [obj], **MATERIAL_LIBRARY["gold"])
    cam = bpy.data.objects.new("Cam", bpy.data.cameras.new("Cam"))
    cam.data.type, cam.data.ortho_scale = "ORTHO", 2.0
    cam.data.clip_start, cam.data.clip_end = 0.1, 100
    cam.location, cam.rotation_euler = (0, -10, 0), (math.radians(90), 0, 0)
    scene.collection.objects.link(cam)
    scene.camera = cam
    scene.render.engine = "PARITY"
    scene.render.resolution_x = scene.render.resolution_y = size
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_depth = "8"
    path = os.path.join(OUT, "f12_gold.png")
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    cap = pgpu.image_rgb8(bpy.data.images.load(path))
    pm = ParityMaterial("gold", dict(MATERIAL_LIBRARY["gold"]))
    ref = to_uint8(render_ball(pm, rig.read_rig(scene), size, up_axis="Z"))
    r = compare(ref, cap, mask=ball_mask(size, erode_px=3.0))
    assert r.mean_de < 1.0, f"F12 via view transform 'Standard': {r.summary()}"
    return f"engine render + Standard view transform: {r.summary()}"


# ===================================================================== runner
def main():
    results, failed = [], 0
    for fn in TESTS:
        if ONLY and fn.__name__ not in ONLY:
            continue
        t0 = time.time()
        try:
            detail = fn() or ""
            status = "PASS"
        except Skip as exc:
            status, detail = "SKIP", str(exc)
        except Exception as exc:  # noqa: BLE001
            status, detail = "FAIL", f"{exc}\n{traceback.format_exc()}"
            failed += 1
        results.append({"test": fn.__name__, "status": status, "detail": detail,
                        "seconds": round(time.time() - t0, 2)})
        print(f"[{status}] {fn.__name__}: {detail.splitlines()[0] if detail else ''}")
        if status == "FAIL":
            print(detail)
    summary = {"blender": bpy.app.version_string, "background": bpy.app.background, "results": results}
    with open(os.path.join(OUT, "results.json"), "w") as f:
        json.dump(summary, f, indent=2)
    print(f"{len(results) - failed}/{len(results)} passed or skipped; results in {OUT}")
    return failed


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(1 if code else 0)
