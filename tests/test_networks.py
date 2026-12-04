"""Materials from any tool reach Unreal 1:1: MaterialX (open_pbr_surface as
Blender writes it, standard_surface, gltf_pbr), MDL OmniPBR and UsdPreviewSurface
networks all become the contract with their textures, and occlusion/roughness/
metallic kept in separate maps or other channels are packed into one ORM
texture instead of falling back to the sliders."""
import os

import numpy as np
import pytest
from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade
from test_rebase import _box

from parity.config import ProjectConfig
from parity.images import read_image, resize, save_png, srgb_to_linear
from parity.ingest import ingest_stage
from parity.manifest import build_manifest, diff_manifests
from parity.materials import (
    ParityMaterial,
    add_contract,
    author_material,
    read_material,
)

pytest.importorskip("PIL.Image")
CFG = ProjectConfig()
F = Sdf.ValueTypeNames


# ------------------------------------------------------------------ fixtures
def textures(folder, **maps):
    """Write name=pixels (HxWxC floats) as PNGs; returns name -> absolute path."""
    os.makedirs(folder, exist_ok=True)
    out = {}
    for name, pixels in maps.items():
        out[name] = os.path.join(str(folder), f"{name}.png")
        save_png(out[name], np.asarray(pixels, np.float32))
    return out


def gradient(h=4, w=4):
    return np.linspace(0.1, 0.9, h * w, dtype=np.float32).reshape(h, w, 1)


def checker(n=2):
    return (np.indices((n, n)).sum(axis=0) % 2).astype(np.float32)[:, :, None]


def scene(build) -> Usd.Stage:
    """A Y-up cm stage with one mesh bound to the material build(stage, path) makes."""
    stage = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(stage, "Y")
    UsdGeom.SetStageMetersPerUnit(stage, 0.01)
    UsdGeom.Xform.Define(stage, "/Asset")
    stage.SetDefaultPrim(stage.GetPrimAtPath("/Asset"))
    mesh = _box(stage, "/Asset/Crate", 50.0)
    mat = build(stage, "/Asset/Looks/MI_Crate")
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(mat)
    return stage


def preview(stage, path, inputs: dict):
    """A UsdPreviewSurface material; inputs: name -> value, or (file, output,
    scale, bias, colour space) for a texture."""
    mat = UsdShade.Material.Define(stage, path)
    ps = UsdShade.Shader.Define(stage, f"{path}/Surface")
    ps.CreateIdAttr("UsdPreviewSurface")
    mat.CreateSurfaceOutput().ConnectToSource(ps.CreateOutput("surface", F.Token))
    for i, (name, value) in enumerate(inputs.items()):
        kind = F.Color3f if name in ("diffuseColor", "emissiveColor") else F.Normal3f if name == "normal" else F.Float
        if isinstance(value, tuple) and isinstance(value[0], str):
            file, output, scale, bias, space = (value + (None, None, None))[:5]
            tex = UsdShade.Shader.Define(stage, f"{path}/Tex{i}")
            tex.CreateIdAttr("UsdUVTexture")
            tex.CreateInput("file", F.Asset).Set(file)
            tex.CreateInput("sourceColorSpace", F.Token).Set(space or "raw")
            if scale:
                tex.CreateInput("scale", F.Float4).Set(Gf.Vec4f(*scale))
            if bias:
                tex.CreateInput("bias", F.Float4).Set(Gf.Vec4f(*bias))
            out = tex.CreateOutput(output, F.Float3 if output == "rgb" else F.Float)
            ps.CreateInput(name, kind).ConnectToSource(out)
        else:
            ps.CreateInput(name, kind).Set(value)
    return mat


def ingested(stage, out):
    result, report = ingest_stage(stage, CFG, str(out))
    pm = read_material(UsdShade.Material(result.GetPrimAtPath("/Asset/Looks/MI_Crate")))
    return result, report, pm


def packed_pixels(report):
    assert len(report.textures) == 1, report.textures
    return read_image(report.textures[0])[0]


# ---------------------------------------------------------------- ORM packing
def test_separate_maps_are_packed_into_one_orm_texture(tmp_path):
    t = textures(tmp_path / "src", T_Crate_Roughness=gradient(), T_Crate_Metallic=checker(),
                 T_Crate_AO=np.full((4, 4, 1), 0.8))
    stage = scene(lambda s, p: preview(s, p, {"roughness": (t["T_Crate_Roughness"], "r"),
                                              "metallic": (t["T_Crate_Metallic"], "r"),
                                              "occlusion": (t["T_Crate_AO"], "r")}))
    before = read_material(UsdShade.Material(stage.GetPrimAtPath("/Asset/Looks/MI_Crate")))
    assert before.get("ormTexture") == "" and any("packs it into ORM" in n for n in before.notes)

    result, report, pm = ingested(stage, tmp_path / "out")
    assert os.path.basename(report.textures[0]) == "T_Crate_ORM.png"
    px = packed_pixels(report)
    assert np.allclose(px[:, :, 0], 0.8, atol=1 / 255)                 # R: occlusion
    assert np.allclose(px[:, :, 1], gradient()[:, :, 0], atol=1 / 255)  # G: roughness
    assert np.allclose(px[:, :, 2], resize(checker()[:, :, 0], 4, 4), atol=1 / 255)   # B: metallic, 2x2 -> 4x4
    assert pm.get("ormTexture") == "textures/T_Crate_ORM.png"           # next to the output, relative
    assert pm.get("roughness") == pytest.approx(1.0) and pm.get("metallic") == pytest.approx(1.0)
    assert not any("ORM" in n for n in report.notes)

    native = scene(lambda s, p: author_material(s, p, ParityMaterial("MI_Crate", {
        "baseColor": (0.18, 0.18, 0.18), "ormTexture": report.textures[0], "roughness": 1.0, "metallic": 1.0})))
    assert diff_manifests(build_manifest(native, CFG), build_manifest(result, CFG)) == []


def test_gloss_and_srgb_flagged_maps_are_baked(tmp_path):
    t = textures(tmp_path / "src", gloss=gradient(), metal=np.full((4, 4, 1), 0.5))
    stage = scene(lambda s, p: preview(s, p, {
        "roughness": (t["gloss"], "r", (-1, -1, -1, 1), (1, 1, 1, 0)),    # smoothness -> roughness
        "metallic": (t["metal"], "r", None, None, "sRGB")}))
    _, report, pm = ingested(stage, tmp_path / "out")
    px = packed_pixels(report)
    assert np.allclose(px[:, :, 1], 1.0 - gradient()[:, :, 0], atol=1 / 255)
    assert np.allclose(px[:, :, 2], srgb_to_linear(np.float32(128 / 255)), atol=1 / 255)
    assert np.allclose(px[:, :, 0], 1.0)                                 # no occlusion: no darkening
    assert pm.get("roughness") == 1.0 and pm.get("metallic") == 1.0      # baked into the texels


def test_a_scalar_multiplier_stays_on_the_slider(tmp_path):
    t = textures(tmp_path / "src", rough=gradient())
    stage = scene(lambda s, p: preview(s, p, {"roughness": (t["rough"], "r", (0.5, 0.5, 0.5, 1)), "metallic": 0.25}))
    _, report, pm = ingested(stage, tmp_path / "out")
    px = packed_pixels(report)
    assert np.allclose(px[:, :, 1], gradient()[:, :, 0], atol=1 / 255) and np.allclose(px[:, :, 2], 1.0)
    assert pm.get("roughness") == pytest.approx(0.5) and pm.get("metallic") == pytest.approx(0.25)


@pytest.mark.parametrize("red, packs", [(1.0, False), (0.0, True)])
def test_a_gltf_metal_roughness_texture_is_kept_or_repacked(tmp_path, red, packs):
    """glTF keeps roughness in G and metallic in B with no rule for R; the
    contract reads R as occlusion, so R must be white or the texture repacked."""
    mr = np.concatenate([np.full((4, 4, 1), red), gradient(), checker(4)], axis=2)
    t = textures(tmp_path / "src", metalRough=mr)
    stage = scene(lambda s, p: preview(s, p, {"roughness": (t["metalRough"], "g"),
                                              "metallic": (t["metalRough"], "b")}))
    assert any("red channel" in n for n in read_material(
        UsdShade.Material(stage.GetPrimAtPath("/Asset/Looks/MI_Crate"))).notes)
    _, report, pm = ingested(stage, tmp_path / "out")
    assert not any("red channel" in n for n in report.notes)
    if packs:
        px = packed_pixels(report)
        assert np.allclose(px[:, :, 0], 1.0) and np.allclose(px[:, :, 1:], mr[:, :, 1:], atol=1 / 255)
    else:
        assert not report.textures and pm.get("ormTexture").endswith("src/metalRough.png")


def test_without_an_output_folder_the_scalars_are_used_and_noted(tmp_path):
    t = textures(tmp_path / "src", rough=gradient())
    stage = scene(lambda s, p: preview(s, p, {"roughness": (t["rough"], "r")}))
    result, report = ingest_stage(stage, CFG)
    assert not report.textures and any("roughness comes from its own texture" in n for n in report.notes)


def test_a_missing_map_is_reported_not_fatal(tmp_path):
    stage = scene(lambda s, p: preview(s, p, {"roughness": (str(tmp_path / "gone.png"), "r")}))
    _, report, pm = ingested(stage, tmp_path / "out")
    assert not report.textures and any("not packed" in n for n in report.notes) and pm.get("ormTexture") == ""


# ------------------------------------------------------------------- MaterialX
def _node(stage, path, nid, **inputs):
    sh = UsdShade.Shader.Define(stage, path)
    sh.CreateIdAttr(nid)
    for name, (kind, value) in inputs.items():
        inp = sh.CreateInput(name, kind)
        if isinstance(value, (UsdShade.Output, UsdShade.Input)):
            inp.ConnectToSource(value)
        elif value is not None:
            inp.Set(value)
    return sh


def _out(sh, name="out", kind=F.Color3f):
    return sh.CreateOutput(name, kind)


def blender_openpbr(stage, path, t, with_preview=True):
    """OpenPBR as Blender's USD exporter writes it (checked with 4.5 and 5.3):
    the texture nodes in a NodeGraph, roughness and metallic each through
    image_vector4 + extract, a bare preview surface beside it."""
    mat = UsdShade.Material.Define(stage, path)
    graph = UsdShade.NodeGraph.Define(stage, f"{path}/NodeGraphs")
    uv = _out(_node(stage, f"{path}/NodeGraphs/uv", "ND_texcoord_vector2"), kind=F.Float2)

    def image(name, file, nid="ND_image_vector4", space=None):
        sh = _node(stage, f"{path}/NodeGraphs/{name}", nid, file=(F.Asset, file), texcoord=(F.Float2, uv))
        if space:
            sh.GetInput("file").GetAttr().SetColorSpace(space)
        return _out(sh, kind=F.Color4f if "color" in nid else F.Float4)

    def graph_out(name, src, kind):
        o = graph.CreateOutput(name, kind)
        o.ConnectToSource(src)
        return o
    base = _out(_node(stage, f"{path}/NodeGraphs/base_rgb", "ND_convert_color4_color3",
                      **{"in": (F.Color4f, image("base", t["albedo"], "ND_image_color4", "srgb_texture"))}))
    rough = _out(_node(stage, f"{path}/NodeGraphs/rough_x", "ND_extract_vector4",
                       **{"in": (F.Float4, image("rough", t["T_Crate_Roughness"])), "index": (F.Int, 0)}),
                 kind=F.Float)
    metal = _out(_node(stage, f"{path}/NodeGraphs/metal_x", "ND_extract_vector4",
                       **{"in": (F.Float4, image("metal", t["T_Crate_Metallic"])), "index": (F.Int, 0)}),
                 kind=F.Float)
    n3 = _out(_node(stage, f"{path}/NodeGraphs/n3", "ND_convert_vector4_vector3",
                    **{"in": (F.Float4, image("normal", t["normal"]))}), kind=F.Float3)
    nmap = _out(_node(stage, f"{path}/NodeGraphs/nmap", "ND_normalmap_float", **{"in": (F.Float3, n3)},
                      scale=(F.Float, 1.0)), kind=F.Float3)
    pbr = _node(stage, f"{path}/BSDF", "ND_open_pbr_surface_surfaceshader",
                base_color=(F.Color3f, graph_out("base_out", base, F.Color3f)), base_weight=(F.Float, 1.0),
                base_metalness=(F.Float, graph_out("metal_out", metal, F.Float)),
                specular_roughness=(F.Float, graph_out("rough_out", rough, F.Float)),
                specular_ior=(F.Float, 1.5), specular_weight=(F.Float, 1.0),
                emission_color=(F.Color3f, Gf.Vec3f(1, 0.5, 0.25)), emission_luminance=(F.Float, 2.0),
                geometry_normal=(F.Float3, graph_out("normal_out", nmap, F.Float3)),
                coat_weight=(F.Float, 0.0), coat_roughness=(F.Float, 0.03), subsurface_weight=(F.Float, 0.0))
    mat.CreateSurfaceOutput("mtlx").ConnectToSource(pbr.CreateOutput("surface", F.Token))
    if with_preview:
        ps = _node(stage, f"{path}/previewShader", "UsdPreviewSurface", diffuseColor=(F.Color3f, Gf.Vec3f(0.8)),
                   roughness=(F.Float, 0.4))
        mat.CreateSurfaceOutput().ConnectToSource(ps.CreateOutput("surface", F.Token))
    return mat


def _maps(folder):
    return textures(folder, albedo=np.full((4, 4, 3), 0.5), normal=np.tile([0.5, 0.5, 1.0], (4, 4, 1)),
                    T_Crate_Roughness=gradient(), T_Crate_Metallic=checker())


def test_blender_materialx_reads_like_the_same_preview_network(tmp_path):
    t = _maps(tmp_path / "src")
    mx = scene(lambda s, p: blender_openpbr(s, p, t))
    pm = read_material(UsdShade.Material(mx.GetPrimAtPath("/Asset/Looks/MI_Crate")))
    assert pm.source == "MaterialX open_pbr_surface"         # not the bare preview beside it
    assert pm.get("baseColorTexture") == t["albedo"] and pm.get("normalTexture") == t["normal"]
    assert pm.get("emissiveColor") == pytest.approx((1.0, 0.5, 0.25)) and pm.get("emissiveIntensity") == 2.0
    assert pm.get("specular") == pytest.approx(0.5) and pm.texture_color_spaces["baseColorTexture"] == "sRGB"
    assert not [n for n in pm.notes if "ORM" not in n]

    pv = scene(lambda s, p: preview(s, p, {"diffuseColor": (t["albedo"], "rgb", None, None, "sRGB"),
                                           "roughness": (t["T_Crate_Roughness"], "r"),
                                           "metallic": (t["T_Crate_Metallic"], "r"),
                                           "normal": (t["normal"], "rgb", (2, 2, 2, 1), (-1, -1, -1, 0)),
                                           "emissiveColor": Gf.Vec3f(2, 1, 0.5)}))
    got, report, _ = ingested(mx, tmp_path / "out_mx")
    want, _, _ = ingested(pv, tmp_path / "out_pv")
    assert os.path.basename(report.textures[0]) == "T_Crate_ORM.png"
    assert diff_manifests(build_manifest(want, CFG), build_manifest(got, CFG)) == []


def _surface(stage, path, nid, **inputs):
    mat = UsdShade.Material.Define(stage, path)
    sh = _node(stage, f"{path}/Surface", nid, **inputs)
    mat.CreateSurfaceOutput("mtlx").ConnectToSource(sh.CreateOutput("surface", F.Token))
    return mat


@pytest.mark.parametrize("nid, inputs, want, note", [
    ("ND_standard_surface_surfaceshader",
     dict(base=(F.Float, 0.5), base_color=(F.Color3f, Gf.Vec3f(0.8, 0.6, 0.4)), metalness=(F.Float, 1.0),
          specular_roughness=(F.Float, 0.35), specular_IOR=(F.Float, 1.5), opacity=(F.Color3f, Gf.Vec3f(0.5)),
          emission=(F.Float, 4.0), emission_color=(F.Color3f, Gf.Vec3f(1, 0.5, 0)), coat=(F.Float, 1.0)),
     {"baseColor": (0.4, 0.3, 0.2), "metallic": 1.0, "roughness": 0.35, "specular": 0.5, "opacity": 0.5,
      "opacityMode": "translucent", "emissiveColor": (1.0, 0.5, 0.0), "emissiveIntensity": 4.0}, "coat"),
    ("ND_standard_surface_surfaceshader", {},                                   # all nodedef defaults
     {"baseColor": (0.8, 0.8, 0.8), "metallic": 0.0, "roughness": 0.2, "specular": 0.5, "opacityMode": "opaque"},
     None),
    ("ND_open_pbr_surface_surfaceshader", dict(specular_ior=(F.Float, 1.0 / 0.6)),
     {"baseColor": (0.8, 0.8, 0.8), "roughness": 0.3, "specular": 0.0625 / 0.08}, None),
    ("ND_gltf_pbr_surfaceshader",
     dict(base_color=(F.Color3f, Gf.Vec3f(0.2, 0.3, 0.4)), metallic=(F.Float, 0.0), roughness=(F.Float, 0.6),
          alpha=(F.Float, 0.9), alpha_mode=(F.Int, 1), alpha_cutoff=(F.Float, 0.4), clearcoat=(F.Float, 0.5)),
     {"baseColor": (0.2, 0.3, 0.4), "metallic": 0.0, "roughness": 0.6, "opacity": 0.9, "opacityMode": "masked",
      "opacityMaskClip": 0.4}, "clearcoat"),
    ("ND_UsdPreviewSurface_surfaceshader",
     dict(diffuseColor=(F.Color3f, Gf.Vec3f(0.1, 0.2, 0.3)), roughness=(F.Float, 0.7), opacityThreshold=(F.Float, 0.5)),
     {"baseColor": (0.1, 0.2, 0.3), "roughness": 0.7, "opacityMode": "masked", "opacityMaskClip": 0.5}, None),
])
def test_materialx_surfaces_map_to_the_contract(nid, inputs, want, note):
    stage = Usd.Stage.CreateInMemory()
    pm = read_material(_surface(stage, "/M", nid, **inputs))
    for key, value in want.items():
        got = pm.get(key)
        assert got == (pytest.approx(value) if not isinstance(value, str) else value), key
    assert (note is None and not pm.notes) or any(note in n for n in pm.notes), pm.notes


def test_materialx_uvs_scaled_by_a_multiply_node_tile():
    stage = Usd.Stage.CreateInMemory()
    uv = _out(_node(stage, "/M/uv", "ND_texcoord_vector2"), kind=F.Float2)
    scaled = _out(_node(stage, "/M/scaled", "ND_multiply_vector2FA", in1=(F.Float2, uv), in2=(F.Float, 3.0)),
                  kind=F.Float2)
    base = _out(_node(stage, "/M/base", "ND_image_color3", file=(F.Asset, "a.png"), texcoord=(F.Float2, scaled)))
    pm = read_material(_surface(stage, "/M", "ND_open_pbr_surface_surfaceshader", base_color=(F.Color3f, base)))
    assert pm.get("baseColorTexture") == "a.png" and pm.get("uvTiling") == pytest.approx((3.0, 3.0)) and not pm.notes


def test_materialx_texture_paths_tiling_multipliers_and_inversion():
    stage = Usd.Stage.CreateInMemory()
    place = _out(_node(stage, "/M/place", "ND_place2d_vector2", scale=(F.Float2, Gf.Vec2f(0.5, 0.25))), kind=F.Float2)
    tiled = _out(_node(stage, "/M/base", "ND_tiledimage_color3", file=(F.Asset, "albedo.png"),
                       uvtiling=(F.Float2, Gf.Vec2f(2, 2))))
    tint = _out(_node(stage, "/M/tint", "ND_multiply_color3", in1=(F.Color3f, tiled),
                      in2=(F.Color3f, Gf.Vec3f(0.5, 0.25, 1.0))))
    gloss = _out(_node(stage, "/M/gloss", "ND_image_float", file=(F.Asset, "gloss.png"), texcoord=(F.Float2, place)),
                 kind=F.Float)
    rough = _out(_node(stage, "/M/rough", "ND_invert_float", **{"in": (F.Float, gloss)}), kind=F.Float)
    odd = _out(_node(stage, "/M/odd", "ND_noise2d_float"), kind=F.Float)
    pm = read_material(_surface(stage, "/M", "ND_standard_surface_surfaceshader", base_color=(F.Color3f, tint),
                                specular_roughness=(F.Float, rough), metalness=(F.Float, odd)))
    assert pm.get("baseColorTexture") == "albedo.png" and pm.get("baseColor") == pytest.approx((0.5, 0.25, 1.0))
    assert pm.get("uvTiling") == pytest.approx((2.0, 2.0))
    src = pm.orm_sources["roughness"]
    assert (src.image, src.scale, src.bias) == ("gloss.png", -1.0, 1.0)            # roughness = 1 - gloss
    assert any("metalness comes through ND_noise2d_float" in n for n in pm.notes) and pm.get("metallic") == 0.0
    assert any("different UV tiling" in n for n in pm.notes)                      # gloss tiles (2, 4)


# ------------------------------------------------------------------------- MDL
def omnipbr(stage, path, module="OmniPBR", **inputs):
    mat = UsdShade.Material.Define(stage, path)
    sh = UsdShade.Shader.Define(stage, f"{path}/Shader")
    sh.SetSourceAsset(Sdf.AssetPath(f"{module}.mdl"), "mdl")
    sh.SetSourceAssetSubIdentifier(module, "mdl")
    for name, (kind, value) in inputs.items():
        sh.CreateInput(name, kind).Set(value)
    mat.CreateSurfaceOutput("mdl").ConnectToSource(sh.CreateOutput("out", F.Token))
    return mat


def test_omnipbr_maps_to_the_contract():
    stage = Usd.Stage.CreateInMemory()
    pm = read_material(omnipbr(
        stage, "/M", diffuse_texture=(F.Asset, "albedo.png"), diffuse_tint=(F.Color3f, Gf.Vec3f(0.9, 0.8, 0.7)),
        reflectionroughness_texture=(F.Asset, "rough.png"), reflection_roughness_texture_influence=(F.Float, 1.0),
        metallic_constant=(F.Float, 1.0), specular_level=(F.Float, 0.25), enable_emission=(F.Bool, True),
        emissive_color=(F.Color3f, Gf.Vec3f(1, 0.5, 0)), emissive_intensity=(F.Float, 3.0),
        enable_opacity=(F.Bool, True), opacity_threshold=(F.Float, 0.5), normalmap_texture=(F.Asset, "n.png"),
        flip_tangent_v=(F.Bool, False), texture_scale=(F.Float2, Gf.Vec2f(2, 3))))
    assert pm.source == "MDL OmniPBR"
    assert pm.get("baseColorTexture") == "albedo.png" and pm.get("baseColor") == pytest.approx((0.9, 0.8, 0.7))
    assert pm.orm_sources["roughness"].image == "rough.png" and pm.orm_sources["roughness"].channel == "average"
    assert pm.get("metallic") == 1.0 and pm.get("specular") == pytest.approx(0.25)
    assert pm.get("emissiveColor") == pytest.approx((1.0, 0.5, 0.0)) and pm.get("emissiveIntensity") == 3.0
    assert pm.get("opacityMode") == "masked" and pm.get("opacityMaskClip") == 0.5
    assert pm.get("normalTexture") == "n.png" and pm.get("normalConvention") == "directx"
    assert pm.get("uvTiling") == pytest.approx((2.0, 3.0))


def test_omnipbr_defaults_apply_when_unauthored_and_orm_is_direct():
    stage = Usd.Stage.CreateInMemory()
    pm = read_material(omnipbr(stage, "/A"))
    assert pm.get("baseColor") == pytest.approx((0.2, 0.2, 0.2)) and pm.get("roughness") == 0.5
    assert pm.get("metallic") == 0.0 and pm.get("specular") == 0.5 and pm.get("opacityMode") == "opaque"
    pm = read_material(omnipbr(stage, "/B", enable_ORM_texture=(F.Bool, True), ORM_texture=(F.Asset, "orm.png"),
                               reflection_roughness_texture_influence=(F.Float, 1.0),
                               metallic_texture_influence=(F.Float, 1.0), ao_to_diffuse=(F.Float, 1.0)))
    assert pm.get("ormTexture") == "orm.png" and not pm.orm_direct and not pm.notes


def test_unreadable_mdl_is_reported_by_name(tmp_path):
    stage = scene(lambda s, p: omnipbr(s, p, "OmniGlass"))
    assert read_material(UsdShade.Material(stage.GetPrimAtPath("/Asset/Looks/MI_Crate"))) is None
    _, report = ingest_stage(stage, CFG, str(tmp_path))
    assert any("MDL OmniGlass isn't a network Parity reads" in n for n in report.notes)


def test_a_material_unreal_cant_read_gets_the_preview_network_with_its_contract():
    """An MDL-only material (OmniPBR) has no universal surface, so Unreal's USD
    importer gave the mesh its display-colour fallback (seen in UE 5.8): given
    the contract, it also gets the preview network. One with a universal
    surface of its own keeps that."""
    stage = Usd.Stage.CreateInMemory()
    mdl = omnipbr(stage, "/MDL", diffuse_color_constant=(F.Color3f, Gf.Vec3f(0.6, 0.3, 0.1)))
    add_contract(mdl, read_material(mdl))
    universal = mdl.ComputeSurfaceSource()[0]
    assert universal and universal.GetIdAttr().Get() == "UsdPreviewSurface"
    assert universal.GetInput("diffuseColor").Get() == pytest.approx((0.6, 0.3, 0.1))
    assert mdl.ComputeSurfaceSource("mdl")[0].GetPath() == "/MDL/Shader"          # its own network stays

    own = UsdShade.Material.Define(stage, "/Own")
    ps = UsdShade.Shader.Define(stage, "/Own/Mine")
    ps.CreateIdAttr("UsdPreviewSurface")
    ps.CreateInput("diffuseColor", F.Color3f).Set(Gf.Vec3f(0.2, 0.4, 0.6))
    own.CreateSurfaceOutput().ConnectToSource(ps.CreateOutput("surface", F.Token))
    add_contract(own, read_material(own))
    assert own.ComputeSurfaceSource()[0].GetPath() == "/Own/Mine"
