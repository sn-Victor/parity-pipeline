import pytest
from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade, Vt

from parity.materials import (
    ParityMaterial,
    author_material,
    bind,
    bound_material,
    find_contract_shader,
    material_bindings,
    read_material,
    remove_materials,
)
from parity.schema import MATERIAL_INPUTS


@pytest.fixture
def stage():
    s = Usd.Stage.CreateInMemory()
    UsdGeom.Xform.Define(s, "/World")
    return s


def test_round_trip_every_input(stage):
    values = {
        "shadingModel": "stylized", "baseColor": (0.2, 0.3, 0.4), "metallic": 1.0, "roughness": 0.25,
        "specular": 0.4, "emissiveColor": (1.0, 0.5, 0.0), "emissiveIntensity": 3.0, "opacity": 0.5,
        "opacityMode": "masked", "opacityMaskClip": 0.4, "uvTiling": (2.0, 3.0), "rampSteps": 3.0,
        "rampSoftness": 0.1, "shadowTint": (0.1, 0.2, 0.3), "rimStrength": 0.7, "rimColor": (0.9, 0.8, 0.7),
        "baseColorTexture": "tex/a.png", "ormTexture": "tex/b.png", "normalTexture": "tex/c.png",
        "emissiveTexture": "tex/d.png", "normalConvention": "directx", "unrealMaster": "/Game/M_Custom",
    }
    assert set(values) == {i.name for i in MATERIAL_INPUTS}, "test must cover the whole contract"
    author_material(stage, "/World/Materials/MI_Test", ParityMaterial("MI_Test", values))
    back = read_material(UsdShade.Material(stage.GetPrimAtPath("/World/Materials/MI_Test")))
    for key, value in values.items():
        got = back.get(key)
        if isinstance(value, (tuple, float)):  # USD stores float32
            assert got == pytest.approx(value), key
        else:
            assert got == value, key
    assert back.texture_color_spaces == {"baseColorTexture": "sRGB", "ormTexture": "raw",
                                         "normalTexture": "raw", "emissiveTexture": "sRGB"}


def test_unknown_input_rejected():
    with pytest.raises(KeyError):
        ParityMaterial("bad", {"albedo": (1, 0, 0)})


def test_contract_is_on_its_own_render_context(stage):
    mat = author_material(stage, "/World/M", ParityMaterial("M", {"roughness": 0.3}))
    assert mat.GetSurfaceOutput("parity").HasConnectedSource()
    assert find_contract_shader(mat).GetIdAttr().Get() == "ParityMaterial_v1"
    # universal output -> UsdPreviewSurface for other USD tools
    assert mat.ComputeSurfaceSource()[0].GetIdAttr().Get() == "UsdPreviewSurface"


def test_preview_fallback_multiplies_scalars_into_textures(stage):
    author_material(stage, "/World/M", ParityMaterial("M", {
        "baseColor": (0.5, 0.25, 1.0), "baseColorTexture": "a.png", "roughness": 0.6, "metallic": 0.8,
        "ormTexture": "orm.png", "normalTexture": "n.png", "normalConvention": "directx"}))
    orm = UsdShade.Shader(stage.GetPrimAtPath("/World/M/ormTex"))
    assert orm.GetInput("scale").Get() == Gf.Vec4f(1.0, 0.6, 0.8, 1.0)
    assert orm.GetInput("sourceColorSpace").Get() == "raw"
    base = UsdShade.Shader(stage.GetPrimAtPath("/World/M/baseColorTex"))
    assert base.GetInput("scale").Get() == Gf.Vec4f(0.5, 0.25, 1.0, 1.0)
    nrm = UsdShade.Shader(stage.GetPrimAtPath("/World/M/normalTex"))
    assert nrm.GetInput("scale").Get() == Gf.Vec4f(2, -2, 2, 1)   # DirectX: green flipped
    assert nrm.GetInput("bias").Get() == Gf.Vec4f(-1, 1, -1, 0)
    ps = UsdShade.Shader(stage.GetPrimAtPath("/World/M/PreviewSurface"))
    src = ps.GetInput("roughness").GetConnectedSource()
    assert src[0].GetPrim().GetName() == "ormTex" and src[1] == "g"


def test_plain_preview_surface_is_converted(stage):
    mat = UsdShade.Material.Define(stage, "/World/Legacy")
    ps = UsdShade.Shader.Define(stage, "/World/Legacy/PS")
    ps.CreateIdAttr("UsdPreviewSurface")
    ps.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set((0.1, 0.2, 0.3))
    ps.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(0.7)
    mat.CreateSurfaceOutput().ConnectToSource(ps.ConnectableAPI(), "surface")
    pm = read_material(mat)
    assert pm.converted_from_preview
    assert pm.get("baseColor") == pytest.approx((0.1, 0.2, 0.3))
    assert pm.get("roughness") == pytest.approx(0.7)


def test_binding(stage):
    mesh = UsdGeom.Mesh.Define(stage, "/World/Mesh")
    mat = author_material(stage, "/World/M", ParityMaterial("M"))
    bind(mesh.GetPrim(), mat)
    assert bound_material(mesh.GetPrim()).GetPath() == mat.GetPath()


def _maya_usd_export(stage):
    """Laid out the way mayaUSD writes materials (shadingMode useRegistry): one
    per shading group, named after it, in a scope under the root, bound to the
    mesh, or to one GeomSubset per shading group for a per-face assignment."""
    UsdGeom.Scope.Define(stage, "/World/mtl")
    mats = {}
    for name in ("blinn1SG", "standardSurface2SG", "initialShadingGroup"):
        mats[name] = UsdShade.Material.Define(stage, f"/World/mtl/{name}")
        surface = UsdShade.Shader.Define(stage, f"/World/mtl/{name}/surface")
        surface.CreateIdAttr("UsdPreviewSurface")
        mats[name].CreateSurfaceOutput().ConnectToSource(surface.ConnectableAPI(), "surface")
    cube = UsdGeom.Mesh.Define(stage, "/World/cube")
    for name, faces in (("blinn1SG", [0, 1]), ("standardSurface2SG", [2, 3, 4, 5])):
        subset = UsdShade.MaterialBindingAPI(cube).CreateMaterialBindSubset(name, Vt.IntArray(faces))
        bind(subset.GetPrim(), mats[name])
    bind(UsdGeom.Mesh.Define(stage, "/World/sphere").GetPrim(), mats["initialShadingGroup"])
    bind(UsdGeom.Mesh.Define(stage, "/World/plane").GetPrim(), mats["standardSurface2SG"])


def test_an_exporters_materials_are_found_where_it_bound_them(stage):
    _maya_usd_export(stage)
    assert material_bindings(stage) == {
        "/World/mtl/blinn1SG": ["/World/cube/blinn1SG"],
        "/World/mtl/standardSurface2SG": ["/World/cube/standardSurface2SG", "/World/plane"],
        "/World/mtl/initialShadingGroup": ["/World/sphere"],
    }


def test_removing_an_exporters_materials_unbinds_them_and_keeps_the_face_slots(stage):
    _maya_usd_export(stage)
    remove_materials(stage, ["/World/mtl/initialShadingGroup"])
    assert not stage.GetPrimAtPath("/World/mtl/initialShadingGroup")
    assert not stage.GetPrimAtPath("/World/sphere").HasRelationship("material:binding")
    assert bound_material(stage.GetPrimAtPath("/World/plane")).GetPath() == "/World/mtl/standardSurface2SG"

    remove_materials(stage, material_bindings(stage))
    assert material_bindings(stage) == {}
    assert not stage.GetPrimAtPath("/World/mtl"), "the scope they left empty goes too"
    for slot in ("blinn1SG", "standardSurface2SG"):             # publish binds its own materials to these
        assert stage.GetPrimAtPath(f"/World/cube/{slot}").IsA(UsdGeom.Subset)
