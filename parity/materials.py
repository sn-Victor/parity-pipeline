"""Author and read Parity materials in USD.

A Parity material is a UsdShade.Material with two networks:

  outputs:parity:surface -> ParityContract (info:id = ParityMaterial_v1)
      The exact parameters of the shared shading model. Maya, Unreal and the
      reference renderer all read this, so it is the 1:1 path.

  outputs:surface        -> UsdPreviewSurface + UsdUVTexture network
      A best-effort fallback for any other USD tool (usdview, Houdini...).
      Texture scale/bias inputs are used so the fallback still multiplies the
      scalars into the textures the same way the contract does.

Materials from other tools are read into the contract from what they have:
a MaterialX network (open_pbr_surface, standard_surface, gltf_pbr or
UsdPreviewSurface nodes), a UsdPreviewSurface network, or MDL OmniPBR.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from typing import Any

from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade

from .images import (
    ChannelSource,
    is_constant,
    load_sources,
    pack_channels,
    packed_name,
    read_image,
    save_png,
)
from .schema import (
    MATERIAL_INPUTS,
    MATERIAL_INPUTS_BY_NAME,
    PARITY_RENDER_CONTEXT,
    PARITY_SHADER_ID,
    TEXTURE_INPUTS,
)

CONTRACT_SHADER_NAME = "ParityContract"
PREVIEW_SHADER_NAME = "PreviewSurface"


def _plain(value: Any) -> Any:
    """Convert pxr value types to plain Python for comparisons and JSON."""
    if isinstance(value, Sdf.AssetPath):
        return value.path
    if isinstance(value, (Gf.Vec2f, Gf.Vec3f, Gf.Vec4f, Gf.Vec2d, Gf.Vec3d, Gf.Vec4d)):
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
    converted_from_preview: bool = False                # read from another tool's network, not the contract
    notes: list[str] = field(default_factory=list)      # what a conversion couldn't carry over
    source: str = ""                                    # the network it was read from, e.g. "MaterialX open_pbr_surface"
    # occlusion/roughness/metallic as they should be packed into ORM (pack_orm writes it)
    orm_sources: dict[str, ChannelSource] | None = None
    orm_direct: bool = False        # ormTexture is set: one texture already in ORM order, other channels unchecked
    orm_notes: list[str] = field(default_factory=list)  # the notes pack_orm resolves

    def __post_init__(self):
        unknown = set(self.values) - set(MATERIAL_INPUTS_BY_NAME)
        if unknown:
            raise KeyError(f"unknown material inputs: {', '.join(sorted(unknown))}")

    def get(self, key: str) -> Any:
        if key in self.values:
            return self.values[key]
        return MATERIAL_INPUTS_BY_NAME[key].default

    def set(self, key: str, value: Any) -> ParityMaterial:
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
    another DCC) the contract network, keeping the networks it has. One with
    no universal surface (only MDL, say) also gets the preview network: that
    is what Unreal's USD importer (and any other USD reader) reads, and
    without it Unreal gives the mesh its display-colour fallback instead."""
    stage = material.GetPrim().GetStage()
    shader = _author_contract(stage, material.GetPath(), material, mat)
    if not material.GetSurfaceOutput().HasConnectedSource():
        _author_preview_network(stage, material.GetPath(), material, mat)
    return shader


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
    """Read the contract from a material. Without one, convert the network
    another tool wrote (read_third_party)."""
    shader = find_contract_shader(material)
    prim = material.GetPrim()
    if shader is None:
        return read_third_party(material)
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


# ------------------------------------------------- other tools' shading networks
class _Unsupported(Exception):
    """A node between a surface input and its texture that the contract can't express."""


_CHANNELS = {"r": "r", "g": "g", "b": "b", "a": "a", "x": "r", "y": "g", "z": "b", "w": "a"}
_SRGB_SPACES = ("srgb", "srgb_texture", "g22_rec709", "g22_ap1")
_CONTRACT_SPACES = {"srgb": "sRGB", "srgb_texture": "sRGB", "g22_rec709": "sRGB", "raw": "raw", "lin_rec709": "raw",
                    "linear": "raw", "data": "raw", "auto": "auto"}
_ORM = (("occlusion", "r"), ("roughness", "g"), ("metallic", "b"))


def _tuple(v) -> tuple:
    if isinstance(v, (bool, int, float)):
        return (float(v),)
    return tuple(float(c) for c in v)


def _num(v) -> float:
    return _tuple(v)[0]


def _rgb(v) -> tuple:
    t = _tuple(v)
    return (t[0],) * 3 if len(t) == 1 else t[:3]


@dataclass(frozen=True)
class TexRef:
    """A texture feeding a surface input. The value it gives is
    texel * scale + bias per channel (r, g, b, a), times tint for a colour fed
    from one channel; `channel` is the channel a scalar input reads."""
    file: str
    resolved: str | None = None
    color_space: str | None = None      # as authored: sRGB / raw / auto, or a MaterialX colour space
    channel: str = "rgb"                # rgb for colours; r, g, b, a, average or luminance for scalars
    scale: tuple = (1.0, 1.0, 1.0, 1.0)
    bias: tuple = (0.0, 0.0, 0.0, 0.0)
    tint: tuple = (1.0, 1.0, 1.0)
    tiling: tuple | None = None
    notes: tuple = ()

    @property
    def single(self) -> bool:
        return self.channel not in ("rgb", "rgba")

    @property
    def srgb(self) -> bool:
        return (self.color_space or "").lower() in _SRGB_SPACES

    def pick(self, channel: str) -> TexRef:
        """One channel of it (a single channel stays what it is: a scalar
        broadcast to a colour and read back is the same scalar)."""
        return self if channel in ("rgb", "rgba") or self.single else replace(self, channel=channel)

    def times(self, k) -> TexRef:
        k = _tuple(k)
        if len(k) > 1 and self.single:
            return replace(self, tint=tuple(t * c for t, c in zip(self.tint, _rgb(k))))
        k4 = k * 4 if len(k) == 1 else tuple(k[:3]) + (k[3] if len(k) > 3 else 1.0,)
        return replace(self, scale=tuple(s * m for s, m in zip(self.scale, k4)),
                       bias=tuple(b * m for b, m in zip(self.bias, k4)))

    def inverted(self, amount: float = 1.0) -> TexRef:
        """amount - value (smoothness/gloss maps feeding roughness)."""
        return replace(self, scale=tuple(-s for s in self.scale), bias=tuple(amount - b for b in self.bias))

    def with_notes(self, *notes: str) -> TexRef:
        return replace(self, notes=self.notes + tuple(n for n in notes if n not in self.notes))

    def _index(self) -> int | None:
        return "rgba".index(self.channel) if self.channel in ("r", "g", "b", "a") else None

    @property
    def factor(self) -> float:
        """The multiplier on the channel a scalar input reads."""
        i = self._index()
        return self.scale[i] if i is not None else sum(self.scale[:3]) / 3.0

    @property
    def offset(self) -> float:
        i = self._index()
        return self.bias[i] if i is not None else sum(self.bias[:3]) / 3.0

    def rgb_factor(self) -> tuple:
        """The multiplier a colour input gets."""
        base = (self.factor,) * 3 if self.single else self.scale[:3]
        return tuple(b * t for b, t in zip(base, self.tint))

    def channel_source(self, base_dir: str | None = None) -> ChannelSource:
        image = self.resolved or self.file
        if base_dir and not os.path.isabs(image):
            image = os.path.join(base_dir, image)
        return ChannelSource(image, self.channel if self.single else "r", self.factor, self.offset, self.srgb)


def _producer(inp):
    """(shader, output name) that feeds inp, through any node graphs; else
    (None, value), (None, None) when nothing is authored."""
    if not inp:
        return None, None
    attrs = UsdShade.Utils.GetValueProducingAttributes(inp)
    if not attrs:
        return None, None
    attr = attrs[0]
    if UsdShade.Output.IsOutput(attr):
        return UsdShade.Shader(attr.GetPrim()), UsdShade.Output(attr).GetBaseName()
    return None, attr.Get()


def _value(node: UsdShade.Shader, name: str, default=None):
    """A plain authored value (also through node graph interfaces)."""
    shader, value = _producer(node.GetInput(name))
    return default if shader is not None or value is None else _plain(value)


def _resolve(node: UsdShade.Shader, name: str, depth: int = 0):
    """What an input gets: a plain value, a TexRef, or None when unauthored."""
    shader, value = _producer(node.GetInput(name))
    if shader is None:
        return _plain(value) if value is not None else None
    return _walk(shader, value, depth + 1)


def _walk_in(node, name, depth) -> TexRef:
    found = _resolve(node, name, depth)
    if not isinstance(found, TexRef):
        raise _Unsupported(f"{node.GetIdAttr().Get() or node.GetPath().name} without a texture")
    return found


def _uv_path(node: UsdShade.Shader, name: str) -> tuple[tuple | None, list[str]]:
    """UV tiling (and notes) from what feeds a texture's coordinates: the
    contract has one tiling for all its textures and no offset or rotation."""
    tiling, notes = (1.0, 1.0), []

    def times(t) -> tuple:
        return (tiling[0] * t[0], tiling[1] * t[1])
    shader, _ = _producer(node.GetInput(name))
    for _ in range(16):
        if shader is None:
            break
        nid = shader.GetIdAttr().Get() or ""
        if nid in ("UsdTransform2d", "ND_place2d_vector2"):
            scale = _value(shader, "scale")
            if scale is not None and tuple(scale) != (1.0, 1.0):
                # UsdTransform2d multiplies UVs by its scale; place2d divides them
                tiling = times((float(scale[0]), float(scale[1])) if nid == "UsdTransform2d" else
                               (1.0 / scale[0] if scale[0] else 1.0, 1.0 / scale[1] if scale[1] else 1.0))
            moved = [k for k, d in (("translation", (0.0, 0.0)), ("offset", (0.0, 0.0)), ("rotation", 0.0),
                                    ("rotate", 0.0)) if _value(shader, k, d) not in (d, None)]
            if moved:
                notes.append(f"UV {'/'.join(moved)} isn't part of the contract (only tiling is)")
            shader, _ = _producer(shader.GetInput("in" if nid == "UsdTransform2d" else "texcoord"))
        elif nid.startswith("ND_multiply_vector2"):           # UVs times a constant
            (node_a, value_a), (node_b, value_b) = (_producer(shader.GetInput(n)) for n in ("in1", "in2"))
            upstream, const = ("in1", value_b) if node_a is not None else ("in2", value_a)
            if const is not None:
                t = _tuple(const)
                tiling = times((t[0], t[0]) if len(t) == 1 else (t[0], t[1]))
            shader, _ = _producer(shader.GetInput(upstream))
        elif nid.startswith(("UsdPrimvarReader", "ND_texcoord_", "ND_geompropvalue_")):
            if nid.startswith("ND_texcoord_") and int(_value(shader, "index", 0) or 0) != 0:
                notes.append(f"a texture uses UV set {_value(shader, 'index')}; Unreal gets the first")
            break
        else:
            notes.append(f"UVs come through {nid or shader.GetPath().name}; plain UVs are used")
            break
    return (tiling if tiling != (1.0, 1.0) else None), notes


def _image(node: UsdShade.Shader, uv: str, space: str | None = None) -> TexRef:
    inp = node.GetInput("file")
    shader, value = _producer(inp)
    if shader is not None or not isinstance(value, Sdf.AssetPath) or not value.path:
        raise _Unsupported(f"{node.GetPath().name} (no texture file)")
    if "<UDIM>" in value.path.upper():
        raise _Unsupported(f"UDIM tiles ({value.path})")
    if space is None:
        space = inp.GetAttr().GetColorSpace() or None
    tiling, notes = _uv_path(node, uv)
    return TexRef(value.path, value.resolvedPath or None, space, tiling=tiling, notes=tuple(notes))


def _times_tiling(ref: TexRef, scale) -> TexRef:
    if scale is None or tuple(scale) == (1.0, 1.0):
        return ref
    base = ref.tiling or (1.0, 1.0)
    return replace(ref, tiling=(base[0] * float(scale[0]), base[1] * float(scale[1])))


def _walk(node: UsdShade.Shader, output: str, depth: int) -> TexRef:
    """The texture behind a node output, through the nodes that only pick
    channels, convert types, multiply by constants or invert."""
    if depth > 32:
        raise _Unsupported("a node graph too deep to follow")
    nid = node.GetIdAttr().Get() or ""
    if nid == "UsdUVTexture" or nid.startswith("ND_UsdUVTexture"):
        ref = _image(node, "st", _value(node, "sourceColorSpace"))
        scale, bias = _value(node, "scale"), _value(node, "bias")
        ref = replace(ref, scale=_tuple(scale) if scale is not None else ref.scale,
                      bias=_tuple(bias) if bias is not None else ref.bias)
        return ref.pick(output if output in ("r", "g", "b", "a") else "rgb")
    if nid.startswith(("ND_image_", "ND_tiledimage_")):
        ref = _image(node, "texcoord")
        if nid.startswith("ND_tiledimage_"):
            ref = _times_tiling(ref, _value(node, "uvtiling"))
            if _value(node, "uvoffset", (0.0, 0.0)) != (0.0, 0.0):
                ref = ref.with_notes("UV offset isn't part of the contract (only tiling is)")
        return ref.pick("r") if nid.endswith("_float") else ref
    if nid.startswith(("ND_gltf_image_", "ND_gltf_colorimage", "ND_gltf_normalmap")):
        ref = _times_tiling(_image(node, "texcoord"), _value(node, "scale"))       # KHR_texture_transform
        if _value(node, "offset", (0.0, 0.0)) != (0.0, 0.0) or _value(node, "rotate", 0.0) not in (0.0, None):
            ref = ref.with_notes("UV offset/rotation isn't part of the contract (only tiling is)")
        factor = _value(node, "color" if nid == "ND_gltf_colorimage" else "factor")
        if factor is not None:
            ref = ref.times(factor)
        if nid == "ND_gltf_colorimage":
            return ref.pick("a") if output == "outa" else ref
        return ref.pick("r") if "_float_" in nid else ref
    if nid.startswith(("ND_dot_", "ND_convert_")):
        return _walk_in(node, "in", depth)
    if nid.startswith("ND_normalmap"):
        ref = _walk_in(node, "in", depth)
        strength = _value(node, "scale", 1.0)
        if strength is not None and _tuple(strength) not in ((1.0,), (1.0, 1.0)):
            ref = ref.with_notes(f"normal map strength {strength} isn't part of the contract (1 is used)")
        return ref
    if nid.startswith("ND_extract_"):
        return _walk_in(node, "in", depth).pick("rgba"[int(_value(node, "index", 0) or 0)])
    if nid.startswith(("ND_separate2_", "ND_separate3_", "ND_separate4_")):
        return _walk_in(node, "in", depth).pick(_CHANNELS.get(output[-1:], "r"))
    if nid.startswith("ND_swizzle_"):
        channels = str(_value(node, "channels", "") or "")
        if len(channels) == 1 and channels in _CHANNELS:
            return _walk_in(node, "in", depth).pick(_CHANNELS[channels])
        if channels in ("rgb", "xyz", "rgba", "xyzw"):
            return _walk_in(node, "in", depth)
    if nid.startswith("ND_multiply_"):
        a, b = _resolve(node, "in1", depth), _resolve(node, "in2", depth)
        if isinstance(a, TexRef) and not isinstance(b, TexRef):
            return a.times(1.0 if b is None else b)
        if isinstance(b, TexRef) and not isinstance(a, TexRef):
            return b.times(1.0 if a is None else a)
    if nid.startswith("ND_invert_"):
        amount = _value(node, "amount", 1.0)
        return _walk_in(node, "in", depth).inverted(_num(amount) if amount is not None else 1.0)
    raise _Unsupported(nid or node.GetPath().name)


@dataclass
class _Surface:
    """What another tool's surface shader describes, in the contract's terms.
    Colours and scalars are plain values or a TexRef (its scale is the multiplier)."""
    kind: str
    base: Any = None
    opacity: Any = None
    opacity_mode: str = "translucent"       # when opacity is used
    opacity_clip: float | None = None
    occlusion: Any = None                   # None: no ambient occlusion
    roughness: Any = None
    metallic: Any = None
    specular: float | None = None
    normal: TexRef | None = None
    normal_convention: str = "opengl"
    emissive: Any = None
    notes: list[str] = field(default_factory=list)

    def get(self, sh: UsdShade.Shader, name: str, default=None):
        """An input's value or texture; its default (noted) when it comes
        through nodes the contract can't express."""
        try:
            found = _resolve(sh, name)
        except _Unsupported as exc:
            self.notes.append(f"{name} comes through {exc}, which the contract can't express; "
                              f"{_shown(default)} is used")
            return default
        return default if found is None else found

    def scalar(self, sh, name: str, default: float) -> float:
        v = self.get(sh, name, default)
        if isinstance(v, TexRef):
            self.notes.append(f"{name} is textured, which the contract can't express; {default:g} is used")
            return default
        return _num(v)

    def colour(self, sh, name: str, default: tuple) -> tuple:
        v = self.get(sh, name, default)
        if isinstance(v, TexRef):
            self.notes.append(f"{name} is textured, which the contract can't express; {_shown(default)} is used")
            return default
        return _rgb(v)

    def unsupported(self, sh, what: dict[str, float]) -> None:
        """Note the lobes (weights) the contract has no equivalent for."""
        for name, neutral in what.items():
            v = self.get(sh, name, neutral)
            if isinstance(v, TexRef) or _tuple(v) != _tuple(neutral):
                self.notes.append(f"{name} isn't part of the contract and is dropped")


def _shown(v) -> str:
    if v is None:
        return "nothing"
    t = _tuple(v)
    return f"{t[0]:g}" if len(t) == 1 else "(" + ", ".join(f"{c:g}" for c in t) + ")"


def _f0_specular(ior: float, weight: float = 1.0) -> float:
    """Unreal Specular for a dielectric of this IOR: F0 = 0.08 * Specular."""
    return weight * ((ior - 1.0) / (ior + 1.0)) ** 2 / 0.08


def _preview_surface(sh: UsdShade.Shader) -> _Surface:
    """UsdPreviewSurface, as a USD shader or a MaterialX node."""
    s = _Surface("UsdPreviewSurface")
    s.base = s.get(sh, "diffuseColor", (0.18, 0.18, 0.18))
    s.emissive = s.get(sh, "emissiveColor", (0.0, 0.0, 0.0))
    s.occlusion = s.get(sh, "occlusion")
    s.roughness = s.get(sh, "roughness", 0.5)
    s.metallic = s.get(sh, "metallic", 0.0)
    normal = s.get(sh, "normal")
    if isinstance(normal, TexRef):           # a DirectX map is read with a flipped green (scale.y < 0)
        s.normal, s.normal_convention = normal, "directx" if normal.scale[1] < 0 else "opengl"
    s.opacity = s.get(sh, "opacity", 1.0)
    threshold = s.scalar(sh, "opacityThreshold", 0.0)
    if threshold > 0:
        s.opacity_mode, s.opacity_clip = "masked", threshold
    if _value(sh, "specular") is not None:                      # written by _author_preview_network
        s.specular = s.scalar(sh, "specular", 0.5)
    elif s.scalar(sh, "useSpecularWorkflow", 0.0):
        s.notes.append("specular workflow (specularColor) is approximated by the metallic workflow")
    else:
        s.specular = _f0_specular(s.scalar(sh, "ior", 1.5))
    s.unsupported(sh, {"clearcoat": 0.0, "displacement": 0.0})
    return s


def _standard_surface(sh: UsdShade.Shader) -> _Surface:
    """Autodesk Standard Surface (MaterialX ND_standard_surface_surfaceshader)."""
    s = _Surface("MaterialX standard_surface")
    weight = s.scalar(sh, "base", 1.0)
    base = s.get(sh, "base_color", (0.8, 0.8, 0.8))
    s.base = base.times(weight) if isinstance(base, TexRef) else tuple(c * weight for c in _rgb(base))
    s.metallic = s.get(sh, "metalness", 0.0)
    s.roughness = s.get(sh, "specular_roughness", 0.2)
    s.specular = _f0_specular(s.scalar(sh, "specular_IOR", 1.5), s.scalar(sh, "specular", 1.0))
    emission = s.scalar(sh, "emission", 0.0)
    colour = s.get(sh, "emission_color", (1.0, 1.0, 1.0))
    s.emissive = colour.times(emission) if isinstance(colour, TexRef) else tuple(c * emission for c in _rgb(colour))
    opacity = s.get(sh, "opacity", (1.0, 1.0, 1.0))
    s.opacity = opacity if isinstance(opacity, TexRef) else sum(_rgb(opacity)) / 3.0
    normal = s.get(sh, "normal")
    s.normal = normal if isinstance(normal, TexRef) else None
    s.unsupported(sh, {"specular_color": (1.0, 1.0, 1.0), "diffuse_roughness": 0.0, "specular_anisotropy": 0.0,
                       "transmission": 0.0, "subsurface": 0.0, "sheen": 0.0, "coat": 0.0, "thin_film_thickness": 0.0,
                       "thin_walled": 0.0})
    return s


def _open_pbr(sh: UsdShade.Shader) -> _Surface:
    """OpenPBR Surface (MaterialX ND_open_pbr_surface_surfaceshader): what
    Blender writes when it exports MaterialX."""
    s = _Surface("MaterialX open_pbr_surface")
    weight = s.scalar(sh, "base_weight", 1.0)
    base = s.get(sh, "base_color", (0.8, 0.8, 0.8))
    s.base = base.times(weight) if isinstance(base, TexRef) else tuple(c * weight for c in _rgb(base))
    s.metallic = s.get(sh, "base_metalness", 0.0)
    s.roughness = s.get(sh, "specular_roughness", 0.3)
    s.specular = _f0_specular(s.scalar(sh, "specular_ior", 1.5), s.scalar(sh, "specular_weight", 1.0))
    luminance = s.scalar(sh, "emission_luminance", 0.0)
    colour = s.get(sh, "emission_color", (1.0, 1.0, 1.0))
    s.emissive = colour.times(luminance) if isinstance(colour, TexRef) else tuple(c * luminance for c in _rgb(colour))
    s.opacity = s.get(sh, "geometry_opacity", 1.0)
    normal = s.get(sh, "geometry_normal")
    s.normal = normal if isinstance(normal, TexRef) else None
    s.unsupported(sh, {"specular_color": (1.0, 1.0, 1.0), "base_diffuse_roughness": 0.0,
                       "specular_roughness_anisotropy": 0.0, "transmission_weight": 0.0, "subsurface_weight": 0.0,
                       "fuzz_weight": 0.0, "coat_weight": 0.0, "thin_film_weight": 0.0, "geometry_thin_walled": 0.0})
    return s


def _gltf_pbr(sh: UsdShade.Shader) -> _Surface:
    """glTF PBR (MaterialX ND_gltf_pbr_surfaceshader)."""
    s = _Surface("MaterialX gltf_pbr")
    s.base = s.get(sh, "base_color", (1.0, 1.0, 1.0))
    s.metallic = s.get(sh, "metallic", 1.0)
    s.roughness = s.get(sh, "roughness", 1.0)
    s.occlusion = s.get(sh, "occlusion")
    colour = s.colour(sh, "specular_color", (1.0, 1.0, 1.0))
    s.specular = _f0_specular(s.scalar(sh, "ior", 1.5), s.scalar(sh, "specular", 1.0) * sum(colour) / 3.0)
    if max(colour) - min(colour) > 1e-6:
        s.notes.append("a tinted specular_color is read as its average")
    strength = s.scalar(sh, "emissive_strength", 1.0)
    emissive = s.get(sh, "emissive", (0.0, 0.0, 0.0))
    s.emissive = emissive.times(strength) if isinstance(emissive, TexRef) else \
        tuple(c * strength for c in _rgb(emissive))
    mode = int(s.scalar(sh, "alpha_mode", 0.0))                  # 0 opaque, 1 mask, 2 blend
    if mode:
        s.opacity = s.get(sh, "alpha", 1.0)
        if mode == 1:
            s.opacity_mode, s.opacity_clip = "masked", s.scalar(sh, "alpha_cutoff", 0.5)
    normal = s.get(sh, "normal")
    s.normal = normal if isinstance(normal, TexRef) else None
    s.unsupported(sh, {"transmission": 0.0, "clearcoat": 0.0, "sheen_color": (0.0, 0.0, 0.0), "iridescence": 0.0,
                       "thickness": 0.0, "anisotropy_strength": 0.0})
    return s


# OmniPBR's parameters and defaults (OmniPBR.mdl, what Omniverse writes); the
# USD shader only carries the ones changed from these
_OMNIPBR = {
    "diffuse_color_constant": (0.2, 0.2, 0.2), "diffuse_tint": (1.0, 1.0, 1.0), "albedo_brightness": 1.0,
    "albedo_desaturation": 0.0, "albedo_add": 0.0,
    "reflection_roughness_constant": 0.5, "reflection_roughness_texture_influence": 0.0,
    "metallic_constant": 0.0, "metallic_texture_influence": 0.0, "specular_level": 0.5,
    "enable_ORM_texture": False, "ao_to_diffuse": 0.0,
    "enable_emission": False, "emissive_color": (1.0, 0.1, 0.1), "emissive_intensity": 40.0,
    "enable_opacity": False, "opacity_constant": 1.0, "enable_opacity_texture": False, "opacity_threshold": 0.0,
    "bump_factor": 1.0, "flip_tangent_v": True, "project_uvw": False,
    "texture_scale": (1.0, 1.0), "texture_translate": (0.0, 0.0), "texture_rotate": 0.0,
}
OMNIPBR_MODULES = ("OmniPBR", "OmniPBR_ClearCoat", "OmniPBR_Opacity")


def _mdl_asset(sh: UsdShade.Shader, name: str, tiling) -> TexRef | None:
    inp = sh.GetInput(name)
    value = inp.Get() if inp else None
    if not isinstance(value, Sdf.AssetPath) or not value.path:
        return None
    return TexRef(value.path, value.resolvedPath or None, inp.GetAttr().GetColorSpace() or None, tiling=tiling)


def _omnipbr(sh: UsdShade.Shader) -> _Surface:
    """NVIDIA OmniPBR (MDL), Omniverse's default material. Each texture blends
    with its constant by an influence: value = lerp(constant, texel, influence)."""
    s = _Surface("MDL OmniPBR")
    p = {k: _value(sh, k, d) for k, d in _OMNIPBR.items()}
    scale = tuple(p["texture_scale"])
    tiling = scale if scale != (1.0, 1.0) else None
    if tuple(p["texture_translate"]) != (0.0, 0.0) or p["texture_rotate"]:
        s.notes.append("texture_translate/texture_rotate aren't part of the contract (only tiling is)")
    if p["project_uvw"]:
        s.notes.append("projected UVW (project_uvw) isn't part of the contract; the mesh UVs are used")
    if p["albedo_desaturation"] or p["albedo_add"]:
        s.notes.append("albedo_desaturation/albedo_add aren't part of the contract")
    tint = tuple(c * float(p["albedo_brightness"]) for c in _rgb(p["diffuse_tint"]))
    base = _mdl_asset(sh, "diffuse_texture", tiling)
    s.base = base.times(tint) if base else tuple(a * b for a, b in zip(_rgb(p["diffuse_color_constant"]), tint))
    orm = _mdl_asset(sh, "ORM_texture", tiling) if p["enable_ORM_texture"] else None

    def blend(constant: float, influence: float, texture: TexRef | None):
        if texture is None or influence <= 0.0:
            return constant
        return replace(texture, scale=(influence,) * 4, bias=(constant * (1.0 - influence),) * 4)

    for key, const, infl, tex, ch in (("roughness", "reflection_roughness_constant",
                                       "reflection_roughness_texture_influence", "reflectionroughness_texture", "g"),
                                      ("metallic", "metallic_constant", "metallic_texture_influence",
                                       "metallic_texture", "b")):
        texture = orm.pick(ch) if orm else _mdl_asset(sh, tex, tiling)
        if texture is not None and not orm:
            texture = texture.pick("average")                    # OmniPBR reads these maps as mono averages
        setattr(s, key, blend(float(p[const]), float(p[infl]), texture))
    ao = orm.pick("r") if orm else _mdl_asset(sh, "ao_texture", tiling)
    if ao is not None and p["ao_to_diffuse"] > 0:                # OmniPBR only darkens diffuse by ao_to_diffuse
        s.occlusion = blend(1.0, float(p["ao_to_diffuse"]), ao if orm else ao.pick("average"))
    s.specular = float(p["specular_level"])                      # the same 0.08 * level convention as Unreal
    if p["enable_emission"]:
        colour = _mdl_asset(sh, "emissive_color_texture", tiling)
        intensity = float(p["emissive_intensity"])
        s.emissive = colour.times(intensity) if colour else tuple(c * intensity for c in _rgb(p["emissive_color"]))
        if _mdl_asset(sh, "emissive_mask_texture", None):
            s.notes.append("emissive_mask_texture isn't part of the contract")
    if p["enable_opacity"]:
        s.opacity = float(p["opacity_constant"])
        if p["enable_opacity_texture"]:
            tex = _mdl_asset(sh, "opacity_texture", tiling)
            if tex is not None:
                s.opacity = tex.pick("a").times(s.opacity)
        if p["opacity_threshold"] > 0:
            s.opacity_mode, s.opacity_clip = "masked", float(p["opacity_threshold"])
    normal = _mdl_asset(sh, "normalmap_texture", tiling)
    if normal is not None:
        # OmniPBR flips the tangent V by default, i.e. it expects OpenGL-style (+Y) maps
        s.normal, s.normal_convention = normal, "opengl" if p["flip_tangent_v"] else "directx"
        if p["bump_factor"] != 1.0:
            s.notes.append(f"normal map strength (bump_factor {p['bump_factor']:g}) isn't part of the contract")
    if _mdl_asset(sh, "detail_normalmap_texture", None):
        s.notes.append("detail_normalmap_texture isn't part of the contract")
    return s


_MATERIALX_SURFACES = (("ND_open_pbr_surface_surfaceshader", _open_pbr),
                       ("ND_standard_surface_surfaceshader", _standard_surface),
                       ("ND_gltf_pbr_surfaceshader", _gltf_pbr),
                       ("ND_UsdPreviewSurface_surfaceshader", _preview_surface))


def mdl_module(shader: UsdShade.Shader) -> str | None:
    """The MDL material a shader runs (its sub-identifier, else the module name)."""
    if shader.GetImplementationSource() != "sourceAsset":
        return None
    asset = shader.GetSourceAsset("mdl")
    if not asset or not asset.path:
        return None
    return shader.GetSourceAssetSubIdentifier("mdl") or os.path.splitext(os.path.basename(asset.path))[0]


def _reader(shader: UsdShade.Shader):
    nid = shader.GetIdAttr().Get() or ""
    if nid == "UsdPreviewSurface":
        return _preview_surface
    for prefix, reader in _MATERIALX_SURFACES:
        if nid.startswith(prefix):
            return reader
    return _omnipbr if mdl_module(shader) in OMNIPBR_MODULES else None


def _surface_shaders(material: UsdShade.Material):
    """The material's surface shaders, richest network first: MaterialX, then
    the universal output (UsdPreviewSurface), then MDL."""
    seen = set()
    for context in ("mtlx", "", "mdl"):
        source = material.ComputeSurfaceSource(context)
        shader = source[0] if source else None
        if shader and shader.GetPath() not in seen:
            seen.add(shader.GetPath())
            yield shader


def unreadable_network(material: UsdShade.Material) -> str:
    """What a material has instead of a network Parity reads, for reports."""
    for shader in _surface_shaders(material):
        module = mdl_module(shader)
        return f"MDL {module}" if module else (shader.GetIdAttr().Get() or str(shader.GetPath()))
    return "no surface shader"


def read_third_party(material: UsdShade.Material) -> ParityMaterial | None:
    """The contract from another tool's network, textures included: MaterialX
    (open_pbr_surface, standard_surface, gltf_pbr, UsdPreviewSurface nodes),
    UsdPreviewSurface (Houdini, 3ds Max, Cinema 4D, the stock Blender and Maya
    exporters) or MDL OmniPBR (Omniverse). What the contract can't express is
    listed in .notes instead of being dropped silently."""
    for shader in _surface_shaders(material):
        reader = _reader(shader)
        if reader is not None:
            surface = reader(shader)
            if reader is _omnipbr and mdl_module(shader) != "OmniPBR":
                surface.notes.append(f"{mdl_module(shader)} is read as OmniPBR; its extra layer is dropped")
            return _to_parity(material, surface)
    return None


def _from_preview_surface(material: UsdShade.Material) -> ParityMaterial | None:
    """The contract from the material's UsdPreviewSurface network alone."""
    source = material.ComputeSurfaceSource()
    shader = source[0] if source else None
    if not shader or shader.GetIdAttr().Get() != "UsdPreviewSurface":
        return None
    return _to_parity(material, _preview_surface(shader))


def _to_parity(material: UsdShade.Material, s: _Surface) -> ParityMaterial:
    """A _Surface as contract values. Occlusion, roughness and metallic in one
    texture in ORM order go straight into ormTexture; anything else is
    described in orm_sources for pack_orm to build the texture the contract
    needs (until then the scalars are used, and noted)."""
    values: dict[str, Any] = {}
    resolved: dict[str, str | None] = {}
    spaces: dict[str, str | None] = {}
    notes = list(dict.fromkeys(s.notes))
    tilings = []

    def uses(ref: TexRef) -> None:               # every texture the contract will sample
        notes.extend(n for n in ref.notes if n not in notes)
        tilings.append(tuple(ref.tiling) if ref.tiling else (1.0, 1.0))

    def texture(key: str, ref: TexRef) -> None:
        values[key], resolved[key] = ref.file, ref.resolved
        spaces[key] = _CONTRACT_SPACES.get((ref.color_space or "").lower(), ref.color_space)
        uses(ref)

    def colour(key: str, v) -> tuple:
        if not isinstance(v, TexRef):
            return _rgb(v)
        texture(f"{key}Texture", v)
        if v.single and v.channel != "r":
            notes.append(f"{key} reads one channel ({v.channel}) of {os.path.basename(v.file)}; "
                         "the contract uses its colour")
        if any(v.bias[:3]):
            notes.append(f"{key}: a texture offset (bias) isn't part of the contract")
        return v.rgb_factor()

    if s.base is not None:
        values["baseColor"] = colour("baseColor", s.base)

    if isinstance(s.opacity, TexRef):
        base_file = s.base.file if isinstance(s.base, TexRef) else None
        if s.opacity.channel == "a" and s.opacity.file == base_file:
            values["opacity"], values["opacityMode"] = s.opacity.factor, s.opacity_mode
        else:
            notes.append("opacity comes from a texture other than the base colour alpha; not carried over")
    elif s.opacity is not None and (_num(s.opacity) < 1.0 or s.opacity_mode == "masked"):
        values["opacity"], values["opacityMode"] = _num(s.opacity), s.opacity_mode
    if values.get("opacityMode") == "masked":
        values["opacityMaskClip"] = float(s.opacity_clip if s.opacity_clip is not None else 0.5)

    orm_sources, orm_direct, orm_notes = _orm(s, values, texture, uses)
    if s.specular is not None:
        values["specular"] = float(s.specular)
    if s.normal is not None:
        texture("normalTexture", s.normal)
        values["normalConvention"] = s.normal_convention
    if s.emissive is not None:
        rgb = colour("emissive", s.emissive)
        peak = max(rgb)
        values["emissiveColor"] = tuple(c / peak for c in rgb) if peak > 1.0 else tuple(rgb)
        if peak > 1.0:
            values["emissiveIntensity"] = peak
            if peak > MATERIAL_INPUTS_BY_NAME["emissiveIntensity"].hi:
                notes.append(f"emissive intensity {peak:g} is above the contract's maximum and is clamped")
    if tilings and tilings[0] != (1.0, 1.0):
        values["uvTiling"] = tilings[0]
    if any(t != tilings[0] for t in tilings):
        notes.append("textures use different UV tiling; the contract has one, so the first is used")

    for key, value in list(values.items()):              # inside the contract's ranges
        spec = MATERIAL_INPUTS_BY_NAME[key]
        if spec.lo is not None and key != "uvTiling":
            if isinstance(value, float):
                values[key] = min(max(value, spec.lo), spec.hi)
            elif isinstance(value, tuple):
                values[key] = tuple(min(max(c, spec.lo), spec.hi) for c in value)
    prim = material.GetPrim()
    return ParityMaterial(prim.GetName(), values, prim_path=str(prim.GetPath()), resolved_textures=resolved,
                          texture_color_spaces=spaces, converted_from_preview=True, notes=notes + orm_notes,
                          source=s.kind, orm_sources=orm_sources, orm_direct=orm_direct, orm_notes=orm_notes)


def _orm(s: _Surface, values: dict, texture, uses) -> tuple[dict | None, bool, list[str]]:
    textured = {k: getattr(s, k) for k, _ in _ORM if isinstance(getattr(s, k), TexRef)}
    for key in ("roughness", "metallic"):
        v = getattr(s, key)
        if v is not None and not isinstance(v, TexRef):
            values[key] = _num(v)
    if not textured:
        return None, False, []
    sources = {}
    for key, _ in _ORM:
        v = getattr(s, key)
        if isinstance(v, TexRef):
            sources[key] = v.channel_source()
        else:                                    # occlusion None: no ambient occlusion
            sources[key] = ChannelSource(value=1.0 if v is None else _num(v))
    notes = []
    one_file = len({t.file for t in textured.values()}) == 1
    in_order = all(textured[k].channel == ch for k, ch in _ORM if k in textured)
    plain = all(t.offset == 0.0 and not t.srgb for t in textured.values()) and \
        ("occlusion" not in textured or textured["occlusion"].factor == 1.0)
    if one_file and in_order and plain:
        texture("ormTexture", next(iter(textured.values())))
        for key in ("roughness", "metallic"):
            if key in textured:
                values[key] = textured[key].factor
        unused = [(k, ch) for k, ch in _ORM if k not in textured and not (k != "occlusion" and values.get(k) == 0.0)]
        for key, ch in unused:
            name = {"r": "red", "g": "green", "b": "blue"}[ch]
            notes.append(f"ORM texture: its {name} channel is used as ambient occlusion" if key == "occlusion"
                         else f"ORM texture: its {name} channel multiplies {key}")
        return sources, bool(unused), notes
    for ref in textured.values():
        uses(ref)
    for key, ch in _ORM:
        if key in textured:
            used = "the scalar" if key != "occlusion" else "no occlusion"
            notes.append(f"{key} comes from its own texture or channel; the contract packs it into ORM "
                         f"({ch.upper()}), so {used} is used until it is packed")
    return sources, False, notes


def pack_orm(pm: ParityMaterial, out_dir: str, read=read_image, taken: dict | None = None,
             base_dir: str | None = None) -> str | None:
    """Give pm the ORM texture its occlusion/roughness/metallic need
    (pm.orm_sources): written to out_dir/textures/<name>_ORM.png, unless the
    texture it already points at turns out to have neutral unused channels.
    Returns the file it wrote or reused (None when none was needed); the
    contract's ormTexture then holds its absolute path. taken: file name ->
    sources, shared across calls so equal textures are written once and
    different ones never share a name. Raises ImageReadError."""
    sources = pm.orm_sources
    if not sources:
        return None
    if base_dir:
        sources = {k: replace(v, image=os.path.join(base_dir, v.image))
                   if isinstance(v.image, str) and not os.path.isabs(v.image) else v for k, v in sources.items()}
    loaded = load_sources(list(sources.values()), read)
    if pm.orm_direct:
        image = next(v.image for v in sources.values() if not v.constant)
        pixels = loaded[image][0]

        def neutral(key: str, channel: str) -> bool:
            src = sources[key]
            if not src.constant:
                return True
            if key == "occlusion":
                return is_constant(pixels, ChannelSource(image, channel), src.value)
            return src.value == 0.0 or is_constant(pixels, ChannelSource(image, channel), 1.0)
        if all(neutral(k, ch) for k, ch in _ORM):
            _orm_resolved(pm)
            return None
    channels = []
    for key, _ in _ORM:
        src = sources[key]
        if key == "occlusion":                       # the contract has no occlusion scalar: bake it
            channels.append(src)
        elif src.constant:                           # texel 1, the scalar keeps the value (and its precision)
            channels.append(ChannelSource(value=1.0))
            pm.values[key] = src.value
        elif 0.0 <= src.scale <= 1.0 and src.bias == 0.0 and not src.srgb:
            channels.append(replace(src, scale=1.0))  # the scalar stays the multiplier
            pm.values[key] = src.scale
        else:
            channels.append(src)
            pm.values[key] = 1.0
    signature = tuple(channels)
    name = packed_name([_image_file(c.image) for c in channels if not c.constant], pm.name)
    stem, n = name[:-len(".png")], 2
    while taken is not None and taken.get(name, signature) != signature:
        name, n = f"{stem}_{n}.png", n + 1
    path = os.path.abspath(os.path.join(out_dir, "textures", name))
    if taken is None or name not in taken:
        pixels, bits = pack_channels(channels, read, loaded)
        save_png(path, pixels, bits)
    if taken is not None:
        taken[name] = signature
    pm.values["ormTexture"] = path.replace(os.sep, "/")
    pm.resolved_textures["ormTexture"] = path
    pm.texture_color_spaces["ormTexture"] = "raw"
    _orm_resolved(pm)
    return path


def _image_file(image) -> str:
    """A file-like name for an image handle: a path, or a Blender image's file or name."""
    if isinstance(image, str):
        return image
    return getattr(image, "filepath_raw", "") or getattr(image, "name", "") or ""


def _orm_resolved(pm: ParityMaterial) -> None:
    pm.notes = [n for n in pm.notes if n not in pm.orm_notes]
    pm.orm_notes, pm.orm_direct = [], False



def bound_material(prim: Usd.Prim) -> UsdShade.Material | None:
    mat, _ = UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial()
    return mat if mat else None


def binding_targets(mesh: Usd.Prim) -> list[Usd.Prim]:
    """Everything a material can be bound to on a mesh: the mesh and its
    material GeomSubsets (per-face slots)."""
    return [mesh] + [s.GetPrim() for s in UsdShade.MaterialBindingAPI(mesh).GetMaterialBindSubsets()]


def bind(prim: Usd.Prim, material: UsdShade.Material) -> None:
    UsdShade.MaterialBindingAPI.Apply(prim).Bind(material)


_DIRECT_BINDINGS = ("material:binding", "material:binding:full", "material:binding:preview")


def material_bindings(stage: Usd.Stage) -> dict[str, list[str]]:
    """Each material bound directly to a mesh or one of its GeomSubsets -> the
    paths bound to it, in stage order: what an exporter assigned where."""
    found: dict[str, list[str]] = {}
    for prim in stage.Traverse():
        if not prim.IsA(UsdGeom.Mesh):
            continue
        for target in binding_targets(prim):
            mat = UsdShade.MaterialBindingAPI(target).GetDirectBinding().GetMaterial()
            if mat:
                found.setdefault(str(mat.GetPath()), []).append(str(target.GetPath()))
    return found


def remove_materials(stage: Usd.Stage, paths) -> None:
    """Remove these materials and every direct binding to them; a scope they
    leave empty goes too."""
    paths = {Sdf.Path(str(p)) for p in paths}
    for prim in stage.Traverse():
        for name in _DIRECT_BINDINGS:
            rel = prim.GetRelationship(name)
            if rel and rel.GetTargets() and all(t in paths for t in rel.GetTargets()):
                prim.RemoveProperty(name)
    for path in sorted(paths):
        stage.RemovePrim(path)
        scope = stage.GetPrimAtPath(path.GetParentPath())
        if scope and scope.IsA(UsdGeom.Scope) and not scope.GetChildren():
            stage.RemovePrim(scope.GetPath())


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
