"""A model from any DCC gets to Unreal 1:1: parity.ingest takes USD written in
any exporter's conventions (units, up axis, a root conversion wrapper, plain
UsdPreviewSurface materials, Maya-style game_* properties) to the same
manifest as the same scene authored natively in the project's conventions."""
import pytest
from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdShade

from parity.cli import main
from parity.config import ProjectConfig
from parity.gamedata import from_dcc_properties, read_game_data
from parity.ingest import ingest_stage
from parity.manifest import build_manifest, diff_manifests
from parity.materials import ParityMaterial, _from_preview_surface, author_material, bound_material, read_material
from parity.rebase import rebase_stage, root_conversion
from parity.testdata import MATERIAL_LIBRARY
from parity.validate import validate

from test_rebase import blender_like_stage

CFG = ProjectConfig()
TEXTURES = ("albedo.png", "orm.png", "normal.png")


def _preview_material(stage, path, tex_dir="tex"):
    """A plain UsdPreviewSurface network laid out the way third-party
    exporters write it: textures on diffuse, packed occlusion/roughness/
    metallic (R/G/B), a normal map through scale/bias, multipliers in scale."""
    mat = UsdShade.Material.Define(stage, path)
    ps = UsdShade.Shader.Define(stage, f"{path}/Surface")
    ps.CreateIdAttr("UsdPreviewSurface")
    mat.CreateSurfaceOutput().ConnectToSource(ps.CreateOutput("surface", Sdf.ValueTypeNames.Token))
    reader = UsdShade.Shader.Define(stage, f"{path}/UV")
    reader.CreateIdAttr("UsdPrimvarReader_float2")
    reader.CreateInput("varname", Sdf.ValueTypeNames.String).Set("st")
    st = reader.CreateOutput("result", Sdf.ValueTypeNames.Float2)

    def texture(name, file, space, scale=(1, 1, 1, 1), bias=None):
        t = UsdShade.Shader.Define(stage, f"{path}/{name}")
        t.CreateIdAttr("UsdUVTexture")
        t.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(f"{tex_dir}/{file}")
        t.CreateInput("sourceColorSpace", Sdf.ValueTypeNames.Token).Set(space)
        t.CreateInput("st", Sdf.ValueTypeNames.Float2).ConnectToSource(st)
        t.CreateInput("scale", Sdf.ValueTypeNames.Float4).Set(Gf.Vec4f(*scale))
        if bias:
            t.CreateInput("bias", Sdf.ValueTypeNames.Float4).Set(Gf.Vec4f(*bias))
        return t
    albedo = texture("Albedo", "albedo.png", "sRGB", (0.9, 0.8, 0.7, 1))
    ps.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).ConnectToSource(
        albedo.CreateOutput("rgb", Sdf.ValueTypeNames.Float3))
    orm = texture("ORM", "orm.png", "raw", (1, 0.75, 1, 1))
    for inp, channel in (("occlusion", "r"), ("roughness", "g"), ("metallic", "b")):
        ps.CreateInput(inp, Sdf.ValueTypeNames.Float).ConnectToSource(orm.CreateOutput(channel,
                                                                                      Sdf.ValueTypeNames.Float))
    normal = texture("Normal", "normal.png", "raw", (2, 2, 2, 1), (-1, -1, -1, 0))
    ps.CreateInput("normal", Sdf.ValueTypeNames.Normal3f).ConnectToSource(
        normal.CreateOutput("rgb", Sdf.ValueTypeNames.Float3))
    ps.CreateInput("ior", Sdf.ValueTypeNames.Float).Set(1.5)
    return mat


def dcc_scene(up="Z", mpu=1.0, path=None):
    """The test scene with a textured preview material, written natively in
    a DCC's conventions (Blender Z-up m, Houdini Y-up m, Max Z-up inches...)."""
    stage = blender_like_stage(path)
    mat = _preview_material(stage, "/Props/Looks/MI_Crate")
    UsdShade.MaterialBindingAPI.Apply(stage.GetPrimAtPath("/Props/Crate")).Bind(mat)
    crate = stage.GetPrimAtPath("/Props/Crate")
    crate.CreateAttribute("userProperties:game_collision", Sdf.ValueTypeNames.Int, custom=True).Set(1)   # "box"
    crate.CreateAttribute("userProperties:game_tags", Sdf.ValueTypeNames.String, custom=True).Set("Breakable, Prop")
    crate.CreateAttribute("userProperties:game_bp_Health", Sdf.ValueTypeNames.Int, custom=True).Set(250)
    rebase_stage(stage, up, mpu)
    return stage


def wrapped_like_stock_exporter(src: Usd.Stage) -> Usd.Stage:
    """What exporters that convert with a transform write (Blender's stock USD
    exporter and others): the scene unchanged under a root rotate(-90) and
    scale(100), the stage labelled Y-up centimetres, lens values in cm."""
    out = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(out, "Y")
    UsdGeom.SetStageMetersPerUnit(out, 0.01)
    out.SetStartTimeCode(src.GetStartTimeCode())
    out.SetEndTimeCode(src.GetEndTimeCode())
    root = UsdGeom.Xform.Define(out, "/root")
    UsdGeom.XformCommonAPI(root).SetRotate((-90, 0, 0))
    UsdGeom.XformCommonAPI(root).SetScale((100, 100, 100))
    flat = src.Flatten()
    for child in src.GetPseudoRoot().GetChildren():
        Sdf.CopySpec(flat, child.GetPath(), out.GetRootLayer(), Sdf.Path("/root").AppendChild(child.GetName()))
    for prim in out.Traverse():
        if prim.IsA(UsdGeom.Camera):
            for name in ("focalLength", "horizontalAperture", "verticalAperture", "focusDistance"):
                a = prim.GetAttribute(name)
                a.Set(a.Get() * 100)
            clip = prim.GetAttribute("clippingRange")
            clip.Set(clip.Get() * 100)
    out.SetDefaultPrim(root.GetPrim())
    return out


def under_root(src: Usd.Stage) -> Usd.Stage:
    """src with its root prims moved under an untransformed /root."""
    out = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(out, UsdGeom.GetStageUpAxis(src))
    UsdGeom.SetStageMetersPerUnit(out, UsdGeom.GetStageMetersPerUnit(src))
    out.SetStartTimeCode(src.GetStartTimeCode())
    out.SetEndTimeCode(src.GetEndTimeCode())
    UsdGeom.Xform.Define(out, "/root")
    flat = src.Flatten()
    for child in src.GetPseudoRoot().GetChildren():
        Sdf.CopySpec(flat, child.GetPath(), out.GetRootLayer(), Sdf.Path("/root").AppendChild(child.GetName()))
    return out


def stock_blender_like(src: Usd.Stage) -> Usd.Stage:
    """Blender's stock USD export layout: the conversion wrapper on a generated
    /root, every object an Xform with an untransformed shape child of the same
    name (object properties on the Xform), materials in /root/_materials."""
    stage = wrapped_like_stock_exporter(src)
    layer = stage.GetRootLayer()
    stage.GetPrimAtPath("/root").SetCustomDataByKey("Blender:generated", True)
    shapes = [p.GetPath() for p in stage.Traverse()
              if (p.IsA(UsdGeom.Gprim) or p.IsA(UsdGeom.Camera) or p.IsA(UsdLux.DistantLight))
              and UsdGeom.Xformable(p).GetOrderedXformOps()]
    for path in shapes:
        tmp = path.GetParentPath().AppendChild(path.name + "_data")
        Sdf.CopySpec(layer, path, layer, tmp)
        stage.RemovePrim(path)
        xform = UsdGeom.Xform.Define(stage, path)
        data = layer.GetPrimAtPath(tmp)
        for prop in list(data.properties):
            if prop.name.startswith(("xformOp", "userProperties:")):
                Sdf.CopySpec(layer, prop.path, layer, path.AppendProperty(prop.name))
                data.RemoveProperty(prop)
        Sdf.CopySpec(layer, tmp, layer, path.AppendChild(path.name))
        stage.RemovePrim(tmp)
        assert xform
    Sdf.CopySpec(layer, "/root/Props/Looks", layer, "/root/_materials")
    stage.RemovePrim("/root/Props/Looks")
    mat = UsdShade.Material(stage.GetPrimAtPath("/root/_materials/MI_Crate"))
    UsdShade.MaterialBindingAPI(stage.GetPrimAtPath("/root/Props/Crate/Crate")).Bind(mat)
    return stage


def _actors(manifest):
    return {"actors": {p: {k: v for k, v in a.items() if k != "game"} for p, a in manifest["actors"].items()}}


# ------------------------------------------------------------------ materials
@pytest.mark.parametrize("name", list(MATERIAL_LIBRARY) + ["textured", "glass"])
def test_preview_network_round_trips_the_contract(name):
    values = dict(MATERIAL_LIBRARY.get(name, {}))
    if name == "textured":
        values = {"baseColor": (0.8, 0.7, 0.6), "baseColorTexture": "tex/albedo.png", "ormTexture": "tex/orm.png",
                  "roughness": 0.6, "metallic": 1.0, "normalTexture": "tex/n.png", "normalConvention": "directx",
                  "emissiveColor": (1.0, 0.5, 0.25), "emissiveIntensity": 3.0, "emissiveTexture": "tex/e.png",
                  "uvTiling": (2.0, 3.0), "opacityMode": "masked", "opacity": 0.8, "opacityMaskClip": 0.4,
                  "specular": 0.3}
    elif name == "glass":
        values = {"baseColor": (0.9, 0.95, 1.0), "opacityMode": "translucent", "opacity": 0.25}
    pm = ParityMaterial(name, values)
    stage = Usd.Stage.CreateInMemory()
    back = _from_preview_surface(author_material(stage, f"/M/{name}", pm))
    want, got = pm.resolved(), back.resolved()
    for key in ("baseColor", "baseColorTexture", "metallic", "roughness", "specular", "ormTexture", "normalTexture",
                "normalConvention", "emissiveTexture", "opacity", "opacityMode", "opacityMaskClip", "uvTiling"):
        numeric = isinstance(want[key], (float, tuple))
        assert got[key] == pytest.approx(want[key]) if numeric else got[key] == want[key], key
    emissive = [c * want["emissiveIntensity"] for c in want["emissiveColor"]]
    assert [c * got["emissiveIntensity"] for c in got["emissiveColor"]] == pytest.approx(emissive)
    assert not back.notes


def test_third_party_preview_material_keeps_its_textures():
    stage = Usd.Stage.CreateInMemory()
    pm = read_material(_preview_material(stage, "/Looks/M"))
    assert pm.converted_from_preview
    assert pm.get("baseColorTexture") == "tex/albedo.png" and pm.get("baseColor") == pytest.approx((0.9, 0.8, 0.7))
    assert pm.get("ormTexture") == "tex/orm.png" and pm.get("roughness") == pytest.approx(0.75)
    assert pm.get("normalTexture") == "tex/normal.png" and pm.get("normalConvention") == "opengl"
    assert pm.get("specular") == pytest.approx(0.5)            # IOR 1.5 is F0 0.04, Unreal Specular 0.5
    assert pm.texture_color_spaces["baseColorTexture"] == "sRGB" and not pm.notes


def test_what_the_contract_cannot_carry_is_noted():
    stage = Usd.Stage.CreateInMemory()
    mat = UsdShade.Material.Define(stage, "/M")
    ps = UsdShade.Shader.Define(stage, "/M/S")
    ps.CreateIdAttr("UsdPreviewSurface")
    mat.CreateSurfaceOutput().ConnectToSource(ps.CreateOutput("surface", Sdf.ValueTypeNames.Token))
    tex = UsdShade.Shader.Define(stage, "/M/Rough")
    tex.CreateIdAttr("UsdUVTexture")
    tex.CreateInput("file", Sdf.ValueTypeNames.Asset).Set("rough.png")
    ps.CreateInput("roughness", Sdf.ValueTypeNames.Float).ConnectToSource(tex.CreateOutput("r",
                                                                                         Sdf.ValueTypeNames.Float))
    pm = read_material(mat)
    assert pm.get("ormTexture") == "" and any("roughness" in n for n in pm.notes)


# --------------------------------------------------------- conversion wrappers
def test_root_conversion_is_recognised():
    wrapped = wrapped_like_stock_exporter(blender_like_stage())
    rb = root_conversion(wrapped.GetPrimAtPath("/root"))
    assert rb is not None and rb.from_up == "Z" and rb.from_mpu == pytest.approx(1.0) and rb.s == pytest.approx(100)
    plain = Usd.Stage.CreateInMemory()
    prim = UsdGeom.Xform.Define(plain, "/Grp")
    UsdGeom.XformCommonAPI(prim).SetScale((2, 2, 2))             # an ordinary scale, not a unit conversion
    assert root_conversion(prim.GetPrim()) is None


def test_unwrapping_gives_unreal_the_natively_authored_scene():
    native = under_root(blender_like_stage())
    rebase_stage(native, "Y", 0.01)
    stage, report = ingest_stage(wrapped_like_stock_exporter(blender_like_stage()), CFG)
    assert report.unwrapped and report.rebase is None
    assert diff_manifests(build_manifest(native, CFG), build_manifest(stage, CFG)) == []
    assert not [i for i in validate(stage, CFG).issues if i.rule == "X003"]


def test_stock_exporter_layout_ingests_to_the_natively_authored_scene():
    """Wrapper root, Xform + shape pairs, an underscore scope: after ingest,
    Unreal gets exactly what the same scene written natively gives it."""
    native, report_native = ingest_stage(dcc_scene("Y", 0.01), CFG)
    stock = stock_blender_like(dcc_scene("Z", 1.0))
    assert stock.GetPrimAtPath("/root/Props/Crate/Crate").IsA(UsdGeom.Mesh)        # the layout being tested
    stage, report = ingest_stage(stock, CFG)
    assert len(report.merged) == 3 and report.dissolved == ["/root"] and report.unwrapped
    assert report.renamed == ["/_materials -> materials"]
    assert stage.GetPrimAtPath("/Props/Crate").IsA(UsdGeom.Mesh) and stage.GetPrimAtPath("/Cam").IsA(UsdGeom.Camera)
    assert diff_manifests(build_manifest(native, CFG), build_manifest(stage, CFG)) == []
    assert not [i for i in validate(stage, CFG).issues if i.severity.name == "ERROR" and i.rule != "M004"]


def test_animated_objects_written_as_xforms_ingest_as_what_they_are():
    """Blender's exporter, merging each object into its data prim, types every
    animated one Xform: ingest gives back the type, so Unreal gets the scene."""
    def scene():
        stage = dcc_scene("Z", 1.0)
        sun = UsdLux.DistantLight(stage.GetPrimAtPath("/Sun"))      # authored, as an exporter writes it
        sun.CreateIntensityAttr(3.0)
        sun.CreateAngleAttr(0.5)
        return stage
    native, _ = ingest_stage(scene(), CFG)
    merged = scene()
    for path in ("/Props/Crate", "/Cam", "/Sun"):
        merged.GetPrimAtPath(path).SetTypeName("Xform")
    stage, report = ingest_stage(merged, CFG)
    assert sorted(report.retyped) == ["/Cam: Xform -> Camera", "/Props/Crate: Xform -> Mesh",
                                      "/Sun: Xform -> DistantLight"]
    assert diff_manifests(build_manifest(native, CFG), build_manifest(stage, CFG)) == []


def test_renamed_root_stays_the_default_prim():
    from parity.ingest import _move
    stage = dcc_scene("Y", 0.01)
    layer = stage.GetRootLayer()
    assert _move(layer, Sdf.Path("/Props"), Sdf.Path.absoluteRootPath, "_Props")       # bindings follow it
    layer.defaultPrim = "_Props"
    assert bound_material(stage.GetPrimAtPath("/_Props/Crate")).GetPath() == Sdf.Path("/_Props/Looks/MI_Crate")
    stage, report = ingest_stage(stage, CFG)
    assert "/_Props -> Props" in report.renamed and stage.GetDefaultPrim().GetPath() == Sdf.Path("/Props")
    assert bound_material(stage.GetPrimAtPath("/Props/Crate")).GetPath() == Sdf.Path("/Props/Looks/MI_Crate")


def test_validator_flags_and_fixes_a_root_wrapper():
    stage = wrapped_like_stock_exporter(blender_like_stage())
    before = build_manifest(stage, CFG)
    issues = [i for i in validate(stage, CFG).issues if i.rule == "X003"]
    assert len(issues) == 1 and "100" in issues[0].message and "Z-up" in issues[0].message and issues[0].fix
    issues[0].fix()
    after = build_manifest(stage, CFG)
    assert after["actors"]["/root"]["scale"] == [1.0, 1.0, 1.0]
    crate = after["actors"]["/root/Props/Crate"]
    assert crate["scale"] == pytest.approx([1.0, 2.0, 3.0], abs=1e-3)       # its own scale, no root 100
    lo, hi = crate["mesh"]["bounds_cm"]
    assert lo == pytest.approx([-50, -50, -50]) and hi == pytest.approx([50, 50, 50])
    # world placement unchanged
    for path in ("/root/Props/Crate", "/root/Cam", "/root/Sun"):
        assert diff_manifests({"location": before["actors"][path]["location"]},
                              {"location": after["actors"][path]["location"]}) == [], path


# ---------------------------------------------------------- any DCC convention
@pytest.mark.parametrize("dcc,up,mpu", [("blender", "Z", 1.0), ("houdini", "Y", 1.0), ("max_inches", "Z", 0.0254),
                                        ("maya", "Y", 0.01), ("unreal_like", "Z", 0.01)])
def test_any_dcc_convention_ingests_to_the_same_unreal_data(dcc, up, mpu):
    truth = build_manifest(dcc_scene("Y", 0.01), CFG)        # authored natively in the project convention
    stage, report = ingest_stage(dcc_scene(up, mpu), CFG)
    got = build_manifest(stage, CFG)
    assert diff_manifests(_actors(truth), _actors(got)) == [], dcc
    assert got["materials"]["MI_Crate"]["values"]["ormTexture"] == "orm.png"
    assert not got["materials"]["MI_Crate"]["fromPreviewSurface"]          # it has the contract now
    assert report.materials == ["/Props/Looks/MI_Crate"]
    assert read_game_data(stage.GetPrimAtPath("/Props/Crate")) == {
        "game:collision": "box", "game:tags": ["Breakable", "Prop"], "game:bp:Health": 250}


def test_dcc_game_properties_map_to_game_data():
    assert from_dcc_properties({"game_collision": 2, "userProperties:game_lodGroup": "SmallProp",
                                "game_bp_OpenAngle": 95.0, "game:nanite": True, "other": 1}) == {
        "game:collision": "sphere", "game:lodGroup": "SmallProp", "game:bp:OpenAngle": 95.0, "game:nanite": True}


def test_cli_ingest_writes_a_file_unreal_gets_1_to_1(tmp_path):
    (tmp_path / "tex").mkdir()
    from parity.png import write_png_rgb8
    for name in TEXTURES:
        write_png_rgb8(tmp_path / "tex" / name, 2, 2, [b"\x80\x80\xff" * 2] * 2)
    src = tmp_path / "houdini.usda"
    houdini = dcc_scene("Y", 1.0, src)
    houdini.GetRootLayer().Save()
    out = tmp_path / "out" / "crate.usda"
    assert main(["ingest", str(src), "-o", str(out)]) == 0
    stage = Usd.Stage.Open(str(out))
    pm = read_material(UsdShade.Material(stage.GetPrimAtPath("/Props/Looks/MI_Crate")))
    assert pm.get("baseColorTexture") == "../tex/albedo.png" and pm.resolved_textures["baseColorTexture"]
    truth = tmp_path / "truth.usda"
    native = dcc_scene("Y", 0.01, truth)
    native.GetRootLayer().Save()
    assert main(["match", str(truth), str(out)]) == 1           # truth still has plain preview materials
    assert diff_manifests(_actors(build_manifest(Usd.Stage.Open(str(truth)), CFG)),
                          _actors(build_manifest(stage, CFG))) == []
    assert (tmp_path / "out" / "crate.parity.html").is_file()
