"""parity.publish (the post-process every DCC shares) and parity.manifest /
`parity match` (the 'same data in Unreal' check)."""
import json

import pytest
from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdShade, UsdSkel, Vt

from parity.cli import main
from parity.config import ProjectConfig
from parity.gamedata import canonical, read_game_data
from parity.manifest import build_manifest, diff_manifests
from parity.materials import ParityMaterial, bound_material, read_material
from parity.publish import (PublishSpec, ensure_display_color, material_prim_name, post_process,
                            retype_merged_prims, settle_time_samples)
from parity.rebase import Rebase
from parity.schema import LightingRig
from parity.validate import validate

from test_rebase import blender_like_stage

CFG = ProjectConfig()


def raw_blender_export(path=None):
    """A Blender export as the add-on hands it to publish: Z-up metres, a
    multi-material mesh with per-face GeomSubsets, the exporter's own material
    prims and sun already cleaned away (parity_blender.export does that)."""
    stage = blender_like_stage(path)
    stage.RemovePrim("/Sun")
    api = UsdShade.MaterialBindingAPI.Apply(stage.GetPrimAtPath("/Props/Crate"))
    for name, faces in (("MI_Crate", [1, 2, 3, 4, 5]), ("MI_Metal", [0])):
        api.CreateMaterialBindSubset(name, faces)
    return stage


def blender_spec():
    return PublishSpec(
        source="blender test",
        materials={"MI Crate": ParityMaterial("MI Crate", {"baseColor": (0.5, 0.35, 0.2), "roughness": 0.7}),
                   "MI_Metal": ParityMaterial("MI_Metal", {"metallic": 1.0, "roughness": 0.3})},
        bindings=[("/Props/Crate", "MI Crate"), ("/Props/Crate/MI_Crate", "MI Crate"),
                  ("/Props/Crate/MI_Metal", "MI_Metal")],
        # Blender hands over every field; Maya would only send what the panel set
        game_data={"/Props/Crate": {"game:collision": "box", "game:nanite": False, "game:castShadow": True,
                                    "game:mass": 35.0, "game:tags": ["Breakable"], "game:blueprint": "",
                                    "game:spawnPoint": "none", "game:lodGroup": "None",
                                    "game:simulatePhysics": True}},
        shot="sh010", sequence="sq01", camera="/Cam", frame_range=(1, 10),
        # the rig in the DCC's (Blender's, Z-up) world: publish turns it into the project's
        rig=LightingRig(sun_direction=tuple(Rebase("Y", 1.0, "Z", 1.0).direction(LightingRig().sun_direction))),
        rig_up_axis="Z")


def test_publish_turns_a_raw_dcc_export_into_the_contract():
    stage = raw_blender_export()
    before = build_manifest(stage, CFG)
    result = post_process(stage, blender_spec(), CFG)
    assert result.rebase is not None and result.bound == 3 and not result.warnings
    assert UsdGeom.GetStageUpAxis(stage) == "Y" and UsdGeom.GetStageMetersPerUnit(stage) == pytest.approx(0.01)
    crate = stage.GetPrimAtPath("/Props/Crate")
    # material names become valid prim / Unreal asset names; subsets keep their slots
    mat = bound_material(stage.GetPrimAtPath("/Props/Crate/MI_Metal"))
    assert str(mat.GetPath()) == "/Props/Materials/MI_Metal"
    assert read_material(bound_material(crate)).name == "MI_Crate"
    # game data is canonical: defaults dropped, so a DCC that sends every field
    # writes exactly what one that sends only the changed fields writes
    assert read_game_data(crate) == {"game:collision": "box", "game:mass": 35.0, "game:tags": ["Breakable"],
                                     "game:simulatePhysics": True}
    layer = stage.GetRootLayer().customLayerData
    assert layer["parity"]["camera"] == "/Cam" and layer["paritySource"] == "blender test"
    # the actors themselves didn't move or change size (in Unreal's terms) during the rebase
    after = build_manifest(stage, CFG)

    def placement(actor):
        out = {k: actor[k] for k in ("location", "rotation", "scale")}
        if "mesh" in actor:
            out["bounds_cm"] = actor["mesh"]["bounds_cm"]
        return out
    for path in ("/Props", "/Props/Crate", "/Cam"):
        assert diff_manifests(placement(before["actors"][path]), placement(after["actors"][path])) == [], path
    assert not [i for i in validate(stage, CFG).issues if i.severity.name == "ERROR"]


def test_rig_is_converted_and_not_parented_under_a_transformed_root():
    stage = raw_blender_export()          # /Props is rotated and translated
    post_process(stage, blender_spec(), CFG)
    assert stage.GetPrimAtPath("/Lighting/Sun") and not stage.GetPrimAtPath("/Props/Lighting")
    from parity.lighting import read_rig
    got = read_rig(stage).sun_direction           # back in the project's Y-up world
    want = Gf.Vec3d(*LightingRig().sun_direction).GetNormalized()
    assert got == pytest.approx(tuple(want), abs=1e-6)


def test_canonical_game_data_is_dcc_neutral():
    maya_panel = {"game:collision": "box", "game:lodGroup": "None", "game:spawnPoint": "none",
                  "game:nanite": False, "game:simulatePhysics": False, "game:castShadow": True, "game:mass": 0.0}
    blender_props = {"collision": "box", "tags": "", "blueprint": "", "mass": 0}
    assert canonical(maya_panel) == canonical(blender_props) == {"game:collision": "box"}
    assert canonical({"game:tags": "A.B, C"}) == {"game:tags": ["A.B", "C"]}
    assert canonical({"game:bp:Health": 0}) == {"game:bp:Health": 0}      # overrides are always kept


def test_material_prim_names():
    assert material_prim_name("MI Metal") == "MI_Metal"
    assert material_prim_name("Material.001") == "Material_001"
    assert material_prim_name("1stCoat") == "M_1stCoat"


def test_xforms_holding_a_mesh_light_or_camera_get_their_type_back():
    """What Blender's exporter writes for every animated object
    (merge_parent_xform): a prim typed Xform that holds the data."""
    stage = Usd.Stage.CreateInMemory()
    F, B, T, A, E = (Sdf.ValueTypeNames.Float, Sdf.ValueTypeNames.Bool, Sdf.ValueTypeNames.Token,
                     Sdf.ValueTypeNames.Asset, Sdf.ValueTypeNames.Float3Array)
    box, flat = (E, [(-0.1, -0.1, -0.1), (0.1, 0.1, 0.1)]), (E, [(-0.5, -0.5, 0), (0.5, 0.5, 0)])
    lit = {"inputs:intensity": (F, 1.0)}
    cases = {
        "/Point": ("SphereLight", {**lit, "inputs:radius": (F, 0.1), "treatAsPoint": (B, True)}),
        "/Spot": ("SphereLight", {**lit, "inputs:radius": (F, 0.1)}),               # ShapingAPI, below
        "/Bulb": ("SphereLight", {**lit, "inputs:radius": (F, 0.1), "extent": box}),
        "/Disk": ("DiskLight", {**lit, "inputs:radius": (F, 0.5), "extent": flat}),
        "/Area": ("RectLight", {**lit, "inputs:width": (F, 1.0), "inputs:height": (F, 2.0)}),
        "/Panel": ("RectLight", {**lit, "extent": flat}),            # 1 x 1: width and height left at defaults
        "/Sun": ("DistantLight", {**lit, "inputs:angle": (F, 0.5)}),
        "/Moon": ("DistantLight", lit),                               # its angle at the default too
        "/Sky": ("DomeLight", {**lit, "inputs:texture:file": (A, Sdf.AssetPath("sky.hdr"))}),
        "/Tube": ("CylinderLight", {**lit, "inputs:length": (F, 1.0), "inputs:radius": (F, 0.1)}),
        "/Cam": ("Camera", {"focalLength": (F, 35.0), "projection": (T, "perspective")}),
        "/Group": ("Xform", {}),
    }
    for path, (_, attrs) in cases.items():
        prim = UsdGeom.Xform.Define(stage, path).GetPrim()
        for name, (kind, value) in attrs.items():
            prim.CreateAttribute(name, kind).Set(value)
    UsdLux.ShapingAPI.Apply(stage.GetPrimAtPath("/Spot"))
    box = UsdGeom.Mesh.Define(stage, "/Group/Box")
    box.CreatePointsAttr([(0, 0, 0), (1, 0, 0), (0, 1, 0)])
    box.CreateFaceVertexCountsAttr([3])
    box.CreateFaceVertexIndicesAttr([0, 1, 2])
    box.GetPrim().SetTypeName("Xform")
    changed = retype_merged_prims(stage)
    assert {p: stage.GetPrimAtPath(p).GetTypeName() for p in cases} == {p: t for p, (t, _) in cases.items()}
    assert stage.GetPrimAtPath("/Group/Box").IsA(UsdGeom.Mesh)
    assert len(changed) == 12 and "/Cam: Xform -> Camera" in changed


def test_vertex_colours_go_where_unreal_reads_them():
    """Exporters name the primvar after the colour set; Unreal's USD importer
    reads displayColor (and displayOpacity) into the mesh's vertex colours."""
    stage = Usd.Stage.CreateInMemory()

    def triangle(path):
        mesh = UsdGeom.Mesh.Define(stage, path)
        mesh.CreatePointsAttr([(0, 0, 0), (1, 0, 0), (0, 1, 0)])
        mesh.CreateFaceVertexCountsAttr([3])
        mesh.CreateFaceVertexIndicesAttr([0, 1, 2])
        return UsdGeom.PrimvarsAPI(mesh)
    painted = triangle("/Painted")              # Blender: RGBA per face corner
    painted.CreatePrimvar("Color", Sdf.ValueTypeNames.Color4fArray, UsdGeom.Tokens.faceVarying).Set(
        [(1, 0, 0, 1), (0, 1, 0, 0.5), (0, 0, 1, 1)])
    opaque = triangle("/Opaque")                # Maya: an indexed RGB colour set
    rgb = opaque.CreatePrimvar("colorSet1", Sdf.ValueTypeNames.Color3fArray, UsdGeom.Tokens.vertex)
    rgb.Set([(1, 1, 0), (0, 1, 1)])
    rgb.SetIndices(Vt.IntArray([0, 1, 0]))
    triangle("/Plain")
    assert ensure_display_color(stage) == ["/Painted", "/Opaque"]
    color = painted.GetPrimvar("displayColor")
    assert color.GetInterpolation() == UsdGeom.Tokens.faceVarying
    assert [tuple(c) for c in color.Get()] == [(1, 0, 0), (0, 1, 0), (0, 0, 1)]
    assert list(painted.GetPrimvar("displayOpacity").Get()) == [1.0, 0.5, 1.0] and not painted.HasPrimvar("Color")
    assert list(opaque.GetPrimvar("displayColor").GetIndices()) == [0, 1, 0]
    assert not opaque.GetPrimvar("displayOpacity").HasAuthoredValue()
    meshes = {p: a["mesh"] for p, a in build_manifest(stage)["actors"].items()}
    assert meshes["/Painted"]["vertexColors"] and meshes["/Opaque"]["vertexColors"]
    assert "vertexColors" not in meshes["/Plain"]


def test_an_exporter_that_knows_the_types_retypes_only_what_holds_data():
    """A DCC exporter passes each object's type. An object with children
    keeps an Xform and its data on a child, so that Xform stays one."""
    stage = Usd.Stage.CreateInMemory()
    merged = UsdGeom.Xform.Define(stage, "/Lamp").GetPrim()
    merged.CreateAttribute("inputs:intensity", Sdf.ValueTypeNames.Float).Set(5.0)      # a 1 x 1 area light
    parent = UsdGeom.Xform.Define(stage, "/Crate")
    UsdGeom.Mesh.Define(stage, "/Crate/Crate_mesh").CreatePointsAttr([(0, 0, 0)])
    changed = retype_merged_prims(stage, {"/Lamp": "RectLight", "/Crate": "Mesh"})
    assert changed == ["/Lamp: Xform -> RectLight"]
    assert parent.GetPrim().GetTypeName() == "Xform"


def test_transforms_written_only_as_samples_get_the_first_frames_value():
    """Blender writes an animated object's transform as samples alone; Unreal
    places actors from the value, so publish gives them the first frame's."""
    stage = Usd.Stage.CreateInMemory()
    stage.SetStartTimeCode(1)
    stage.SetEndTimeCode(10)
    turn = Gf.Matrix4d().SetRotate(Gf.Rotation(Gf.Vec3d(0, 0, 1), 90))
    still = UsdGeom.Xform.Define(stage, "/Still").AddTransformOp()
    still.Set(turn, 1)
    still.Set(turn, 10)
    moving = UsdGeom.Xform.Define(stage, "/Moving")
    move = moving.AddTranslateOp()
    move.Set(Gf.Vec3d(1, 0, 0), 1)
    move.Set(Gf.Vec3d(5, 0, 0), 10)
    hidden = UsdGeom.Xform.Define(stage, "/Hidden").GetVisibilityAttr()
    hidden.Set(UsdGeom.Tokens.invisible, 1)
    own = UsdGeom.Xform.Define(stage, "/Own").AddTranslateOp()
    own.Set(Gf.Vec3d(7, 0, 0))
    own.Set(Gf.Vec3d(9, 0, 0), 5)

    changed = settle_time_samples(stage)

    assert still.GetAttr().GetTimeSamples() == [] and still.Get() == turn          # never changes: a value
    assert move.Get() == Gf.Vec3d(1, 0, 0) and move.GetAttr().GetTimeSamples() == [1, 10]  # still animated
    assert hidden.Get() == UsdGeom.Tokens.invisible
    assert own.Get() == Gf.Vec3d(7, 0, 0)                                           # an authored value stays
    assert len(changed) == 3
    xf = UsdGeom.Xformable(moving)
    assert xf.GetLocalTransformation(Usd.TimeCode.Default()) == xf.GetLocalTransformation(1)


def test_manifest_names_the_skeleton_a_skinned_mesh_is_drawn_by():
    stage = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(stage, "Y")
    root = UsdSkel.Root.Define(stage, "/Char")
    skel = UsdSkel.Skeleton.Define(stage, "/Char/Skel")
    skel.CreateJointsAttr(["hip"])
    skin = UsdGeom.Mesh.Define(stage, "/Char/Body")
    loose = UsdGeom.Mesh.Define(stage, "/Prop")
    for mesh in (skin, loose):
        mesh.CreatePointsAttr([(0, 0, 0), (1, 0, 0), (0, 1, 0)])
        mesh.CreateFaceVertexCountsAttr([3])
        mesh.CreateFaceVertexIndicesAttr([0, 1, 2])
    UsdSkel.BindingAPI.Apply(root.GetPrim()).CreateSkeletonRel().SetTargets([skel.GetPath()])
    UsdSkel.BindingAPI.Apply(skin.GetPrim())
    actors = build_manifest(stage)["actors"]
    assert actors["/Char/Body"]["mesh"]["skeleton"] == "/Char/Skel"   # inherited from the SkelRoot
    assert "skeleton" not in actors["/Prop"]["mesh"]


def test_manifest_catches_a_root_conversion_transform():
    """The failure Blender's own exporter produces: same picture, but meshes in
    metres on actors scaled by 100. Unreal would get different data."""
    good = blender_like_stage()
    from parity.rebase import rebase_stage
    rebase_stage(good, "Y", 0.01)
    bad = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(bad, "Y")
    UsdGeom.SetStageMetersPerUnit(bad, 0.01)
    src = blender_like_stage()
    root = UsdGeom.Xform.Define(bad, "/Props")
    UsdGeom.XformCommonAPI(root).SetScale((100, 100, 100))
    UsdGeom.XformCommonAPI(root).SetRotate((-90, 0, 0))
    crate = UsdGeom.Mesh.Define(bad, "/Props/Crate")
    crate.CreatePointsAttr(src.GetPrimAtPath("/Props/Crate").GetAttribute("points").Get())
    diffs = diff_manifests(build_manifest(good, include_shot=False), build_manifest(bad, include_shot=False))
    assert any("bounds_cm" in d for d in diffs) and any("scale" in d for d in diffs)


def test_cli_match_and_manifest(tmp_path):
    a = tmp_path / "a.usda"
    b = tmp_path / "b.usda"
    s = blender_like_stage(a)
    s.GetRootLayer().Save()
    assert main(["rebase", str(a), "-o", str(b), "--up", "Y", "--meters-per-unit", "0.01"]) == 0
    assert main(["match", str(a), str(b)]) == 0             # Z-up metres == Y-up cm, for Unreal
    s2 = Usd.Stage.Open(str(b))
    UsdGeom.Xformable(s2.GetPrimAtPath("/Props")).GetOrderedXformOps()[0].Set(Gf.Matrix4d(1.0))
    s2.GetRootLayer().Save()
    assert main(["match", str(a), str(b)]) == 1
    out = tmp_path / "m.json"
    assert main(["manifest", str(a), "-o", str(out)]) == 0
    m = json.loads(out.read_text())
    assert m["actors"]["/Props/Crate"]["mesh"]["triangles"] == 12 and "shot" in m


def test_validator_fix_layer_rebases_without_touching_the_file(tmp_path):
    src = tmp_path / "blender.usda"
    s = blender_like_stage(src)
    s.GetRootLayer().Save()
    original = src.read_text()
    fix = tmp_path / "fix.usda"
    main(["validate", str(src), "--fix", "--fix-layer", str(fix)])
    assert src.read_text() == original
    fixed = Usd.Stage.Open(str(fix))
    assert UsdGeom.GetStageUpAxis(fixed) == "Y" and UsdGeom.GetStageMetersPerUnit(fixed) == pytest.approx(0.01)
    assert main(["match", str(src), str(fix)]) == 0
