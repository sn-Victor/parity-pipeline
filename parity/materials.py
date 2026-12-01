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
    notes: list[str] = field(default_factory=list)      # what a conversion couldn't carry over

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
    _author_contract(stage, path, material, mat)
    _author_preview_network(stage, path, material, mat)
    return material


def add_contract(material: UsdShade.Material, mat: ParityMaterial) -> UsdShade.Shader:
    """Give an existing material (e.g. a plain UsdPreviewSurface one from
    another DCC) the contract network, keeping the networks it has."""
    return _author_contract(material.GetPrim().GetStage(), material.GetPath(), material, mat)


def _author_contract(stage, path: Sdf.Path, material: UsdShade.Material, mat: ParityMaterial) -> UsdShade.Shader:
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
    return contract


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
    see_through = mat.get("opacityMode") != "opaque"
    opacity = float(mat.get("opacity"))
    if see_through and mat.get("opacityMode") == "masked":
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
                       scale=(base[0], base[1], base[2], opacity if see_through else 1.0))
        diffuse.ConnectToSource(tex.CreateOutput("rgb", Sdf.ValueTypeNames.Float3))
        if see_through:              # the contract: opacity multiplies the texture's alpha
            ps.CreateInput("opacity", Sdf.ValueTypeNames.Float).ConnectToSource(
                tex.CreateOutput("a", Sdf.ValueTypeNames.Float))
    else:
        diffuse.Set(base)
        if see_through:
            ps.CreateInput("opacity", Sdf.ValueTypeNames.Float).Set(opacity)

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


def _connected(inp) -> tuple[UsdShade.Shader | None, str | None]:
    """The shader and output name feeding a shader input."""
    if not inp or not inp.HasConnectedSource():
        return None, None
    source = inp.GetConnectedSource()
    return (UsdShade.Shader(source[0].GetPrim()), source[1]) if source else (None, None)


def _uv_texture(inp) -> tuple[UsdShade.Shader | None, str | None]:
    """(UsdUVTexture, output name) when a texture with a file feeds the input."""
    shader, output = _connected(inp)
    if shader and shader.GetIdAttr().Get() == "UsdUVTexture":
        file = shader.GetInput("file")
        if file and file.Get() and file.Get().path:
            return shader, output
    return None, None


def _value(shader: UsdShade.Shader, name: str, default=None):
    inp = shader.GetInput(name)
    return inp.Get() if inp and inp.GetAttr().HasAuthoredValue() else default


def _from_preview_surface(material: UsdShade.Material) -> ParityMaterial | None:
    """The contract from a plain UsdPreviewSurface network, textures included:
    what most USD exporters write (Houdini, 3ds Max, Cinema 4D, Omniverse,
    Blender's and Maya's own USD exporters). It inverts _author_preview_network
    and reads the usual third-party layouts: a UsdUVTexture on any input with
    scale as the multiplier, occlusion/roughness/metallic packed as R/G/B (ORM,
    glTF), normal maps through scale/bias, UsdTransform2d tiling, opacity from
    the base colour texture's alpha. What the contract can't express is listed
    in .notes instead of being dropped silently."""
    source = material.ComputeSurfaceSource()
    ps = source[0] if source else None
    if not ps or ps.GetIdAttr().Get() != "UsdPreviewSurface":
        return None
    values: dict[str, Any] = {}
    resolved: dict[str, str | None] = {}
    spaces: dict[str, str | None] = {}
    notes: list[str] = []

    def scalar(name):
        inp = ps.GetInput(name)
        if inp and inp.GetAttr().HasAuthoredValue() and not inp.HasConnectedSource():
            return _plain(inp.Get())
        return None

    def texture(key, tex) -> tuple:
        """Record the texture in slot key; returns its scale (the multiplier)."""
        file = tex.GetInput("file").Get()
        values[key], resolved[key] = file.path, file.resolvedPath or None
        spaces[key] = _value(tex, "sourceColorSpace") or None
        st, _ = _connected(tex.GetInput("st"))
        if st and st.GetIdAttr().Get() == "UsdTransform2d":
            scale = _value(st, "scale")
            if scale is not None and tuple(scale) != (1.0, 1.0):
                values["uvTiling"] = (float(scale[0]), float(scale[1]))
        return tuple(float(c) for c in _value(tex, "scale", (1.0, 1.0, 1.0, 1.0)))

    def hdr(key, rgb):                   # colour * intensity back to the two inputs
        peak = max(rgb)
        values[key] = tuple(c / peak for c in rgb) if peak > 1.0 else tuple(rgb)
        if peak > 1.0:
            values["emissiveIntensity"] = peak

    base_tex, _ = _uv_texture(ps.GetInput("diffuseColor"))
    if base_tex:
        values["baseColor"] = texture("baseColorTexture", base_tex)[:3]
    elif scalar("diffuseColor") is not None:
        values["baseColor"] = tuple(float(c) for c in scalar("diffuseColor"))

    rough_tex, rough_ch = _uv_texture(ps.GetInput("roughness"))
    metal_tex, metal_ch = _uv_texture(ps.GetInput("metallic"))
    same = metal_tex is not None and rough_tex is not None and \
        metal_tex.GetInput("file").Get() == rough_tex.GetInput("file").Get()
    if rough_tex and rough_ch == "g" and (metal_tex is None or (same and metal_ch == "b")):
        scale = texture("ormTexture", rough_tex)
        values["roughness"] = scale[1]
        values["metallic"] = scale[2] if metal_tex else float(scalar("metallic") or 0.0)
        occ_tex, occ_ch = _uv_texture(ps.GetInput("occlusion"))
        if occ_tex is None or occ_ch != "r":
            notes.append("ORM texture: its red channel is used as ambient occlusion")
    else:
        for name, tex in (("roughness", rough_tex), ("metallic", metal_tex)):
            if tex is not None:
                notes.append(f"{name} comes from its own texture; the contract packs it into ORM (G/B), "
                             "so the scalar is used")
            elif scalar(name) is not None:
                values[name] = float(scalar(name))

    normal_tex, _ = _uv_texture(ps.GetInput("normal"))
    if normal_tex:
        scale = texture("normalTexture", normal_tex)
        values["normalConvention"] = "directx" if scale[1] < 0 else "opengl"

    emissive_tex, _ = _uv_texture(ps.GetInput("emissiveColor"))
    if emissive_tex:
        hdr("emissiveColor", texture("emissiveTexture", emissive_tex)[:3])
    elif scalar("emissiveColor") is not None:
        hdr("emissiveColor", tuple(float(c) for c in scalar("emissiveColor")))

    opacity_tex, opacity_ch = _uv_texture(ps.GetInput("opacity"))
    threshold = scalar("opacityThreshold")
    from_base_alpha = opacity_tex is not None and base_tex is not None and opacity_ch == "a" and \
        opacity_tex.GetPrim() == base_tex.GetPrim()
    if from_base_alpha:
        values["opacity"] = float(_value(opacity_tex, "scale", (1.0, 1.0, 1.0, 1.0))[3])
        values["opacityMode"] = "masked" if threshold else "translucent"
    elif opacity_tex is not None:
        notes.append("opacity comes from a texture other than the base colour alpha; not carried over")
    elif (scalar("opacity") is not None and scalar("opacity") < 1.0) or threshold:
        values["opacity"] = float(scalar("opacity") if scalar("opacity") is not None else 1.0)
        values["opacityMode"] = "masked" if threshold else "translucent"
    if values.get("opacityMode") == "masked":
        values["opacityMaskClip"] = float(threshold)

    if scalar("specular") is not None:                   # written by _author_preview_network
        values["specular"] = float(scalar("specular"))
    elif scalar("ior") is not None and not scalar("useSpecularWorkflow"):
        f0 = ((float(scalar("ior")) - 1.0) / (float(scalar("ior")) + 1.0)) ** 2
        values["specular"] = f0 / 0.08                     # Unreal: F0 = 0.08 * Specular
    if scalar("useSpecularWorkflow"):
        notes.append("specular workflow (specularColor) is approximated by the metallic workflow")

    for key, value in list(values.items()):              # inside the contract's ranges
        spec = MATERIAL_INPUTS_BY_NAME[key]
        if spec.lo is not None and key != "uvTiling":
            if isinstance(value, float):
                values[key] = min(max(value, spec.lo), spec.hi)
            elif isinstance(value, tuple):
                values[key] = tuple(min(max(c, spec.lo), spec.hi) for c in value)
    prim = material.GetPrim()
    return ParityMaterial(prim.GetName(), values, prim_path=str(prim.GetPath()), resolved_textures=resolved,
                          texture_color_spaces=spaces, converted_from_preview=True, notes=notes)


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
