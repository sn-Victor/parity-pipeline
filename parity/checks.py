"""Cases for checking the pipeline inside the applications: `parity checks DIR`.

Each case is a model the way another tool hands it over, brought in by
`parity ingest`: DIR/CASE/CASE.usda with its textures, plus CASE.manifest.json,
what Unreal should get from it. maya/tests/run_maya_checks.py and
unreal/tests/run_unreal_checks.py load every case in the application and
compare what the application ends up with against that manifest. The paths
added in 0.3.0 are then checked in Maya and Unreal, not only against stubs.

  materialx_painted  OpenPBR as Blender's MaterialX export writes it, separate
                     roughness/metallic maps packed into one ORM texture
  preview_maps       UsdPreviewSurface with separate occlusion, gloss (inverted)
                     and metallic maps, packed into ORM; a normal map
  omnipbr            MDL OmniPBR: base texture and tint, roughness map at full
                     influence, constant metallic, emission, tiling
  blender_lights     Blender's stock light conventions: point, spot, area and
                     two suns, the brighter of which becomes the rig's sun
"""
from __future__ import annotations

import copy
import json
import math
import os

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdShade

from .config import ProjectConfig
from .images import save_png
from .ingest import ingest_stage
from .manifest import build_manifest, diff_manifests, manifest_json

F = Sdf.ValueTypeNames
CASES = ("materialx_painted", "preview_maps", "omnipbr", "blender_lights")


def _source_stage(up: str = "Z", mpu: float = 1.0, doc: str = "") -> Usd.Stage:
    """A Blender-like source (Z-up metres) with one box, /Asset/Box."""
    stage = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(stage, up)
    UsdGeom.SetStageMetersPerUnit(stage, mpu)
    if doc:
        stage.GetRootLayer().documentation = doc
    UsdGeom.Xform.Define(stage, "/Asset")
    stage.SetDefaultPrim(stage.GetPrimAtPath("/Asset"))
    mesh = UsdGeom.Mesh.Define(stage, "/Asset/Box")
    h = 0.5
    mesh.CreatePointsAttr([(x, y, z) for x in (-h, h) for y in (-h, h) for z in (-h, h)])
    mesh.CreateFaceVertexCountsAttr([4] * 6)
    mesh.CreateFaceVertexIndicesAttr([0, 1, 3, 2, 4, 6, 7, 5, 0, 4, 5, 1, 2, 3, 7, 6, 0, 2, 6, 4, 1, 5, 7, 3])
    mesh.CreateExtentAttr([(-h,) * 3, (h,) * 3])
    UsdGeom.PrimvarsAPI(mesh).CreatePrimvar("st", F.TexCoord2fArray, UsdGeom.Tokens.vertex).Set(
        [(x, y) for x in (0, 1) for y in (0, 1)] * 2)
    UsdGeom.Xformable(mesh).AddTranslateOp().Set(Gf.Vec3d(0.5, 1.0, 0.25))
    return stage


def _maps(folder: str) -> dict[str, str]:
    """Small maps: albedo, normal, roughness (gradient), metallic (checker), AO."""
    ramp = np.linspace(0.1, 0.9, 64, dtype=np.float32).reshape(8, 8, 1)
    checker = (np.indices((8, 8)).sum(axis=0) % 2).astype(np.float32)[:, :, None]
    maps = {"T_Box_Albedo": np.tile(np.array([0.6, 0.4, 0.2], np.float32), (8, 8, 1)),
            "T_Box_Normal": np.tile(np.array([0.5, 0.5, 1.0], np.float32), (8, 8, 1)),
            "T_Box_Roughness": ramp, "T_Box_Gloss": 1.0 - ramp, "T_Box_Metallic": checker,
            "T_Box_AO": np.full((8, 8, 1), 0.8, np.float32)}
    out = {}
    for name, pixels in maps.items():
        out[name] = os.path.join(folder, f"{name}.png")
        save_png(out[name], pixels)
    return out


def _shader(stage, path, nid, **inputs):
    sh = UsdShade.Shader.Define(stage, path)
    sh.CreateIdAttr(nid)
    for name, (kind, value) in inputs.items():
        inp = sh.CreateInput(name, kind)
        if isinstance(value, (UsdShade.Output, UsdShade.Input)):
            inp.ConnectToSource(value)
        elif value is not None:
            inp.Set(value)
    return sh


def _bind(stage, mat):
    UsdShade.MaterialBindingAPI.Apply(stage.GetPrimAtPath("/Asset/Box")).Bind(mat)


def materialx_painted(maps: dict) -> Usd.Stage:
    stage = _source_stage()
    path = "/Asset/Looks/MI_Painted"
    mat = UsdShade.Material.Define(stage, path)
    graph = UsdShade.NodeGraph.Define(stage, f"{path}/NodeGraphs")
    uv = _shader(stage, f"{path}/NodeGraphs/uv", "ND_texcoord_vector2").CreateOutput("out", F.Float2)

    def image(name, file, nid="ND_image_vector4", space=None):
        sh = _shader(stage, f"{path}/NodeGraphs/{name}", nid, file=(F.Asset, file), texcoord=(F.Float2, uv))
        if space:
            sh.GetInput("file").GetAttr().SetColorSpace(space)
        return sh.CreateOutput("out", F.Color4f if "color" in nid else F.Float4)

    def node(name, nid, kind, **inputs):
        return _shader(stage, f"{path}/NodeGraphs/{name}", nid, **inputs).CreateOutput("out", kind)

    def expose(name, src, kind):
        out = graph.CreateOutput(name, kind)
        out.ConnectToSource(src)
        return out
    base = node("base_rgb", "ND_convert_color4_color3", F.Color3f,
                **{"in": (F.Color4f, image("base", maps["T_Box_Albedo"], "ND_image_color4", "srgb_texture"))})
    rough = node("rough_x", "ND_extract_vector4", F.Float,
                 **{"in": (F.Float4, image("rough", maps["T_Box_Roughness"])), "index": (F.Int, 0)})
    metal = node("metal_x", "ND_extract_vector4", F.Float,
                 **{"in": (F.Float4, image("metal", maps["T_Box_Metallic"])), "index": (F.Int, 0)})
    n3 = node("n3", "ND_convert_vector4_vector3", F.Float3, **{"in": (F.Float4, image("normal", maps["T_Box_Normal"]))})
    nmap = node("nmap", "ND_normalmap_float", F.Float3, **{"in": (F.Float3, n3)}, scale=(F.Float, 1.0))
    pbr = _shader(stage, f"{path}/BSDF", "ND_open_pbr_surface_surfaceshader",
                  base_color=(F.Color3f, expose("base_out", base, F.Color3f)), base_weight=(F.Float, 1.0),
                  base_metalness=(F.Float, expose("metal_out", metal, F.Float)),
                  specular_roughness=(F.Float, expose("rough_out", rough, F.Float)),
                  specular_ior=(F.Float, 1.5), specular_weight=(F.Float, 1.0),
                  emission_color=(F.Color3f, Gf.Vec3f(1, 0.5, 0.25)), emission_luminance=(F.Float, 0.0),
                  geometry_normal=(F.Float3, expose("normal_out", nmap, F.Float3)))
    mat.CreateSurfaceOutput("mtlx").ConnectToSource(pbr.CreateOutput("surface", F.Token))
    preview = _shader(stage, f"{path}/previewShader", "UsdPreviewSurface",
                      diffuseColor=(F.Color3f, Gf.Vec3f(0.8)), roughness=(F.Float, 0.4))
    mat.CreateSurfaceOutput().ConnectToSource(preview.CreateOutput("surface", F.Token))
    _bind(stage, mat)
    return stage


def preview_maps(maps: dict) -> Usd.Stage:
    stage = _source_stage("Y", 0.01)
    path = "/Asset/Looks/MI_Maps"
    mat = UsdShade.Material.Define(stage, path)
    ps = _shader(stage, f"{path}/Surface", "UsdPreviewSurface")
    mat.CreateSurfaceOutput().ConnectToSource(ps.CreateOutput("surface", F.Token))
    st = _shader(stage, f"{path}/st", "UsdPrimvarReader_float2", varname=(F.String, "st")).CreateOutput(
        "result", F.Float2)

    def texture(name, file, out, kind, space="raw", scale=None, bias=None):
        sh = _shader(stage, f"{path}/{name}", "UsdUVTexture", file=(F.Asset, file), st=(F.Float2, st),
                     sourceColorSpace=(F.Token, space))
        if scale:
            sh.CreateInput("scale", F.Float4).Set(Gf.Vec4f(*scale))
        if bias:
            sh.CreateInput("bias", F.Float4).Set(Gf.Vec4f(*bias))
        return sh.CreateOutput(out, kind)
    ps.CreateInput("diffuseColor", F.Color3f).ConnectToSource(
        texture("Albedo", maps["T_Box_Albedo"], "rgb", F.Float3, "sRGB"))
    ps.CreateInput("roughness", F.Float).ConnectToSource(            # a gloss map: roughness = 1 - gloss
        texture("Gloss", maps["T_Box_Gloss"], "r", F.Float, scale=(-1, -1, -1, 1), bias=(1, 1, 1, 0)))
    ps.CreateInput("metallic", F.Float).ConnectToSource(texture("Metal", maps["T_Box_Metallic"], "r", F.Float))
    ps.CreateInput("occlusion", F.Float).ConnectToSource(texture("AO", maps["T_Box_AO"], "r", F.Float))
    ps.CreateInput("normal", F.Normal3f).ConnectToSource(
        texture("Normal", maps["T_Box_Normal"], "rgb", F.Float3, scale=(2, 2, 2, 1), bias=(-1, -1, -1, 0)))
    _bind(stage, mat)
    return stage


def omnipbr(maps: dict) -> Usd.Stage:
    stage = _source_stage("Z", 0.01)                               # Omniverse: Z-up centimetres
    path = "/Asset/Looks/MI_Omni"
    mat = UsdShade.Material.Define(stage, path)
    sh = UsdShade.Shader.Define(stage, f"{path}/Shader")
    sh.SetSourceAsset(Sdf.AssetPath("OmniPBR.mdl"), "mdl")
    sh.SetSourceAssetSubIdentifier("OmniPBR", "mdl")
    for name, kind, value in (("diffuse_texture", F.Asset, maps["T_Box_Albedo"]),
                              ("diffuse_tint", F.Color3f, Gf.Vec3f(0.9, 0.85, 0.8)),
                              ("reflectionroughness_texture", F.Asset, maps["T_Box_Roughness"]),
                              ("reflection_roughness_texture_influence", F.Float, 1.0),
                              ("metallic_constant", F.Float, 0.8), ("enable_emission", F.Bool, True),
                              ("emissive_color", F.Color3f, Gf.Vec3f(1.0, 0.5, 0.0)),
                              ("emissive_intensity", F.Float, 2.0), ("texture_scale", F.Float2, Gf.Vec2f(2, 2))):
        sh.CreateInput(name, kind).Set(value)
    sh.GetInput("diffuse_texture").GetAttr().SetColorSpace("sRGB")
    mat.CreateSurfaceOutput("mdl").ConnectToSource(sh.CreateOutput("out", F.Token))
    _bind(stage, mat)
    return stage


def blender_lights(_maps: dict) -> Usd.Stage:
    """What Blender's USD exporter writes for its lights (checked with 4.5 and
    5.3): power / pi, normalized; a sun's Strength / 4 at half its angle."""
    stage = _source_stage(doc="Blender v5.3.0")

    def place(light, translate, rotate=(0.0, 0.0, 0.0)):
        xf = UsdGeom.Xformable(light)
        xf.AddTranslateOp().Set(Gf.Vec3d(*translate))
        xf.AddRotateXYZOp().Set(Gf.Vec3f(*rotate))
        light.CreateNormalizeAttr(True)
        return light
    point = place(UsdLux.SphereLight.Define(stage, "/Point"), (1, 2, 3))
    point.CreateRadiusAttr(0.1)
    point.CreateIntensityAttr(1000.0 / math.pi)
    point.CreateColorAttr(Gf.Vec3f(1.0, 0.8, 0.6))
    spot = place(UsdLux.SphereLight.Define(stage, "/Spot"), (-2, 0, 4), (30, 0, 45))
    spot.CreateRadiusAttr(0.05)
    spot.CreateIntensityAttr(800.0 / math.pi)
    shaping = UsdLux.ShapingAPI.Apply(spot.GetPrim())
    shaping.CreateShapingConeAngleAttr(22.5)
    shaping.CreateShapingConeSoftnessAttr(0.15)
    panel = place(UsdLux.RectLight.Define(stage, "/Panel"), (0, -3, 2), (80, 0, 0))
    panel.CreateWidthAttr(2.0)
    panel.CreateHeightAttr(1.0)
    panel.CreateIntensityAttr(100.0 / math.pi)
    for name, strength, angle, rotate in (("Sun", 3.0, 0.5, (40, 0, 30)), ("Fill", 1.5, 2.0, (20, 10, 0))):
        sun = place(UsdLux.DistantLight.Define(stage, f"/{name}"), (0, 0, 5), rotate)
        sun.CreateIntensityAttr(strength / 4.0)
        sun.CreateAngleAttr(angle / 2.0)
    return stage


def comparable(manifest: dict) -> dict:
    """A manifest with the lighting rig keyed by role, not path: every Parity
    exporter authors the rig (sun + sky dome) in one place, wherever the file
    had it. The sun's direction, colour and intensity and the sky's values
    are compared in the lighting section; its light values under "rig sun"."""
    m = copy.deepcopy(manifest)
    actors = m.get("actors", {})
    rig = [p for p, a in actors.items() if a.get("light", {}).get("rig")]
    for path in rig:
        actor = actors.pop(path)
        if actor["type"] == "DistantLight":
            actors["rig sun"] = {"light": actor["light"]}
    for parent in {p.rsplit("/", 1)[0] for p in rig}:          # the group that only holds the rig
        inside = [p for p in actors if p.startswith(parent + "/")]
        if parent in actors and actors[parent]["type"] == "Xform" and not inside and "game" not in actors[parent]:
            actors.pop(parent)
    return m


def compare(want: dict, got: dict) -> list[str]:
    """What differs between what Unreal should get (want) and what an
    application's file gives it (got), the rig compared by role."""
    return diff_manifests(comparable(want), comparable(got))


BUILDERS = {"materialx_painted": materialx_painted, "preview_maps": preview_maps, "omnipbr": omnipbr,
            "blender_lights": blender_lights}


def build_checks(out_dir: str, config: ProjectConfig | None = None) -> dict[str, dict]:
    """Write every case into out_dir; returns case -> {usd, manifest, report}."""
    cfg = config or ProjectConfig()
    out_dir = os.path.abspath(out_dir)
    maps = _maps(os.path.join(out_dir, "_sources"))
    written = {}
    for case, build in BUILDERS.items():
        folder = os.path.join(out_dir, case)
        os.makedirs(folder, exist_ok=True)
        stage, report = ingest_stage(build(maps), cfg, folder)
        usd = os.path.join(folder, f"{case}.usda")
        stage.GetRootLayer().Export(usd)
        manifest = build_manifest(Usd.Stage.Open(usd), cfg)
        path = os.path.join(folder, f"{case}.manifest.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(manifest_json(manifest))
        written[case] = {"usd": usd, "manifest": path, "report": report.summary(), "notes": report.notes}
    with open(os.path.join(out_dir, "checks.json"), "w", encoding="utf-8") as f:
        json.dump({"cases": {k: {"usd": v["usd"], "manifest": v["manifest"]} for k, v in written.items()}}, f, indent=2)
    return written


__all__ = ["CASES", "BUILDERS", "build_checks", "compare", "comparable"]
