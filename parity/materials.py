"""Author and read Parity materials in USD.

A Parity material is a UsdShade.Material with two networks:

  outputs:parity:surface -> ParityContract (info:id = ParityMaterial_v1)
      The exact parameters of the shared shading model. Maya, Unreal and the
      reference renderer all read this, so it is the 1:1 path.

  outputs:surface        -> UsdPreviewSurface + UsdUVTexture network
      A best-effort fallback for any other USD tool (usdview, Houdini...).
      Texture scale/bias inputs are used so the fallback still multiplies the
      scalars into the textures the same way the contract does.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pxr import Gf, Sdf, Usd, UsdShade

from .schema import (MATERIAL_INPUTS, MATERIAL_INPUTS_BY_NAME, PARITY_RENDER_CONTEXT,
                     PARITY_SHADER_ID, TEXTURE_INPUTS)

CONTRACT_SHADER_NAME = "ParityContract"
PREVIEW_SHADER_NAME = "PreviewSurface"


def _plain(value: Any) -> Any:
    """Convert pxr value types to plain Python for comparisons and JSON."""
    if isinstance(value, Sdf.AssetPath):
        return value.path
    if isinstance(value, (Gf.Vec2f, Gf.Vec3f, Gf.Vec2d, Gf.Vec3d)):
        return tuple(float(v) for v in value)
    return value


@dataclass
class ParityMaterial:
    name: str
    values: dict[str, Any] = field(default_factory=dict)
    # filled when read from a stage
    prim_path: str | None = None
    resolved_textures: dict[str, str | None] = field(default_factory=dict)
    texture_color_spaces: dict[str, str | None] = field(default_factory=dict)
    converted_from_preview: bool = False

    def __post_init__(self):
        unknown = set(self.values) - set(MATERIAL_INPUTS_BY_NAME)
        if unknown:
            raise KeyError(f"unknown material inputs: {', '.join(sorted(unknown))}")

    def get(self, key: str) -> Any:
        if key in self.values:
            return self.values[key]
        return MATERIAL_INPUTS_BY_NAME[key].default

    def set(self, key: str, value: Any) -> "ParityMaterial":
        if key not in MATERIAL_INPUTS_BY_NAME:
            raise KeyError(key)
        self.values[key] = value
        return self

    def resolved(self) -> dict[str, Any]:
        """Every contract input, with defaults filled in."""
        return {i.name: _plain(self.get(i.name)) for i in MATERIAL_INPUTS}

    @property
    def shading_model_index(self) -> float:
        return 1.0 if self.get("shadingModel") == "stylized" else 0.0


# ----------------------------------------------------------------------------- write
def author_material(stage: Usd.Stage, path: str | Sdf.Path, mat: ParityMaterial) -> UsdShade.Material:
    path = Sdf.Path(str(path))
    material = UsdShade.Material.Define(stage, path)

    contract = UsdShade.Shader.Define(stage, path.AppendChild(CONTRACT_SHADER_NAME))
    contract.CreateIdAttr(PARITY_SHADER_ID)
    for spec in MATERIAL_INPUTS:
        if spec.name not in mat.values:
            continue
        value = mat.values[spec.name]
        inp = contract.CreateInput(spec.name, spec.type)
        if spec.type == Sdf.ValueTypeNames.Asset:
            if not value:
                continue
            inp.Set(Sdf.AssetPath(value))
            inp.GetAttr().SetColorSpace("sRGB" if spec.color_space == "sRGB" else "raw")
        else:
            inp.Set(value)
    contract_out = contract.CreateOutput("surface", Sdf.ValueTypeNames.Token)
    material.CreateSurfaceOutput(PARITY_RENDER_CONTEXT).ConnectToSource(contract_out)

    _author_preview_network(stage, path, material, mat)
    return material


def _texture(stage, mat_path, name, file, color_space, st_out, scale=None, bias=None):
    tex = UsdShade.Shader.Define(stage, mat_path.AppendChild(name))
    tex.CreateIdAttr("UsdUVTexture")
    tex.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(file))
    tex.CreateInput("sourceColorSpace", Sdf.ValueTypeNames.Token).Set(color_space)
    tex.CreateInput("st", Sdf.ValueTypeNames.Float2).ConnectToSource(st_out)
    tex.CreateInput("wrapS", Sdf.ValueTypeNames.Token).Set("repeat")
    tex.CreateInput("wrapT", Sdf.ValueTypeNames.Token).Set("repeat")
    if scale is not None:
        tex.CreateInput("scale", Sdf.ValueTypeNames.Float4).Set(Gf.Vec4f(*scale))
    if bias is not None:
        tex.CreateInput("bias", Sdf.ValueTypeNames.Float4).Set(Gf.Vec4f(*bias))
    return tex


def _author_preview_network(stage, mat_path, material, mat: ParityMaterial):
    ps = UsdShade.Shader.Define(stage, mat_path.AppendChild(PREVIEW_SHADER_NAME))
    ps.CreateIdAttr("UsdPreviewSurface")
    material.CreateSurfaceOutput().ConnectToSource(ps.CreateOutput("surface", Sdf.ValueTypeNames.Token))

    base = Gf.Vec3f(*mat.get("baseColor"))
    rough = float(mat.get("roughness"))
    metal = float(mat.get("metallic"))
    emissive = Gf.Vec3f(*mat.get("emissiveColor")) * float(mat.get("emissiveIntensity"))
    ps.CreateInput("specular", Sdf.ValueTypeNames.Float).Set(float(mat.get("specular")))
    ps.CreateInput("useSpecularWorkflow", Sdf.ValueTypeNames.Int).Set(0)
    if mat.get("opacityMode") != "opaque":
        ps.CreateInput("opacity", Sdf.ValueTypeNames.Float).Set(float(mat.get("opacity")))
        if mat.get("opacityMode") == "masked":
            ps.CreateInput("opacityThreshold", Sdf.ValueTypeNames.Float).Set(float(mat.get("opacityMaskClip")))

    textures = [k for k in TEXTURE_INPUTS if mat.get(k)]
    st_out = None
    if textures:
        reader = UsdShade.Shader.Define(stage, mat_path.AppendChild("stReader"))
        reader.CreateIdAttr("UsdPrimvarReader_float2")
        reader.CreateInput("varname", Sdf.ValueTypeNames.String).Set("st")
        st_out = reader.CreateOutput("result", Sdf.ValueTypeNames.Float2)
        tiling = tuple(mat.get("uvTiling"))
        if tiling != (1.0, 1.0):
            xf = UsdShade.Shader.Define(stage, mat_path.AppendChild("uvTiling"))
            xf.CreateIdAttr("UsdTransform2d")
            xf.CreateInput("in", Sdf.ValueTypeNames.Float2).ConnectToSource(st_out)
            xf.CreateInput("scale", Sdf.ValueTypeNames.Float2).Set(Gf.Vec2f(*tiling))
            st_out = xf.CreateOutput("result", Sdf.ValueTypeNames.Float2)

    diffuse = ps.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f)
    if mat.get("baseColorTexture"):
        tex = _texture(stage, mat_path, "baseColorTex", mat.get("baseColorTexture"), "sRGB", st_out,
                       scale=(base[0], base[1], base[2], 1.0))
        diffuse.ConnectToSource(tex.CreateOutput("rgb", Sdf.ValueTypeNames.Float3))
    else:
        diffuse.Set(base)

    rough_in = ps.CreateInput("roughness", Sdf.ValueTypeNames.Float)
    metal_in = ps.CreateInput("metallic", Sdf.ValueTypeNames.Float)
    if mat.get("ormTexture"):
        tex = _texture(stage, mat_path, "ormTex", mat.get("ormTexture"), "raw", st_out,
                       scale=(1.0, rough, metal, 1.0))
        ps.CreateInput("occlusion", Sdf.ValueTypeNames.Float).ConnectToSource(
            tex.CreateOutput("r", Sdf.ValueTypeNames.Float))
        rough_in.ConnectToSource(tex.CreateOutput("g", Sdf.ValueTypeNames.Float))
        metal_in.ConnectToSource(tex.CreateOutput("b", Sdf.ValueTypeNames.Float))
    else:
        rough_in.Set(rough)
        metal_in.Set(metal)

    if mat.get("normalTexture"):
        dx = mat.get("normalConvention") == "directx"
        tex = _texture(stage, mat_path, "normalTex", mat.get("normalTexture"), "raw", st_out,
                       scale=(2.0, -2.0 if dx else 2.0, 2.0, 1.0),
                       bias=(-1.0, 1.0 if dx else -1.0, -1.0, 0.0))
        ps.CreateInput("normal", Sdf.ValueTypeNames.Normal3f).ConnectToSource(
            tex.CreateOutput("rgb", Sdf.ValueTypeNames.Float3))

    emissive_in = ps.CreateInput("emissiveColor", Sdf.ValueTypeNames.Color3f)
    if mat.get("emissiveTexture"):
        tex = _texture(stage, mat_path, "emissiveTex", mat.get("emissiveTexture"), "sRGB", st_out,
                       scale=(emissive[0], emissive[1], emissive[2], 1.0))
        emissive_in.ConnectToSource(tex.CreateOutput("rgb", Sdf.ValueTypeNames.Float3))
    else:
        emissive_in.Set(emissive)


# ------------------------------------------------------------------------------ read
def find_contract_shader(material: UsdShade.Material) -> UsdShade.Shader | None:
    out = material.GetSurfaceOutput(PARITY_RENDER_CONTEXT)
    if out:
        source = out.GetConnectedSource()
        if source:
            shader = UsdShade.Shader(source[0].GetPrim())
            if shader and shader.GetIdAttr().Get() == PARITY_SHADER_ID:
                return shader
    for child in material.GetPrim().GetChildren():
        shader = UsdShade.Shader(child)
        if shader and shader.GetIdAttr().Get() == PARITY_SHADER_ID:
            return shader
    return None


def read_material(material: UsdShade.Material) -> ParityMaterial | None:
    """Read the contract from a material; fall back to converting a plain
    UsdPreviewSurface (e.g. a file exported without the Parity exporter)."""
    shader = find_contract_shader(material)
    prim = material.GetPrim()
    if shader is None:
        return _from_preview_surface(material)
    values, resolved, spaces = {}, {}, {}
    for spec in MATERIAL_INPUTS:
        inp = shader.GetInput(spec.name)
        if not inp or not inp.GetAttr().HasAuthoredValue():
            continue
        value = inp.Get()
        if spec.type == Sdf.ValueTypeNames.Asset:
            resolved[spec.name] = value.resolvedPath or None
            spaces[spec.name] = inp.GetAttr().GetColorSpace() or None
        values[spec.name] = _plain(value)
    return ParityMaterial(prim.GetName(), values, prim_path=str(prim.GetPath()),
                          resolved_textures=resolved, texture_color_spaces=spaces)


def _from_preview_surface(material: UsdShade.Material) -> ParityMaterial | None:
    source = material.ComputeSurfaceSource()
    shader = source[0] if source else None
    if not shader or shader.GetIdAttr().Get() != "UsdPreviewSurface":
        return None
    values = {}
    for usd_name, key in (("diffuseColor", "baseColor"), ("metallic", "metallic"),
                          ("roughness", "roughness"), ("emissiveColor", "emissiveColor"),
                          ("opacity", "opacity")):
        inp = shader.GetInput(usd_name)
        if inp and inp.GetAttr().HasAuthoredValue() and not inp.HasConnectedSource():
            values[key] = _plain(inp.Get())
    prim = material.GetPrim()
    return ParityMaterial(prim.GetName(), values, prim_path=str(prim.GetPath()),
                          converted_from_preview=True)


def bound_material(prim: Usd.Prim) -> UsdShade.Material | None:
    mat, _ = UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial()
    return mat if mat else None


def binding_targets(mesh: Usd.Prim) -> list[Usd.Prim]:
    """Everything a material can be bound to on a mesh: the mesh and its
    material GeomSubsets (per-face slots)."""
    return [mesh] + [s.GetPrim() for s in UsdShade.MaterialBindingAPI(mesh).GetMaterialBindSubsets()]


def bind(prim: Usd.Prim, material: UsdShade.Material) -> None:
    UsdShade.MaterialBindingAPI.Apply(prim).Bind(material)


def in_shading_network(prim: Usd.Prim) -> bool:
    """True for materials, node graphs and shaders, and anything inside them."""
    p = prim
    while p and not p.IsPseudoRoot():
        if p.IsA(UsdShade.NodeGraph) or p.IsA(UsdShade.Shader):      # a Material is a NodeGraph
            return True
        p = p.GetParent()
    return False


def master_path(mat: ParityMaterial, cfg) -> str:
    """The Unreal parent material an instance of mat gets (cfg: ProjectConfig)."""
    return mat.get("unrealMaster") or (cfg.master_stylized if mat.get("shadingModel") == "stylized"
                                       else cfg.master_lit)
