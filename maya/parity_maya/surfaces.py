"""Maya's own surface shaders in the contract, read from the Maya nodes.

mayaUSD 0.38 (Maya 2027) writes them wrongly or not at all: aiStandardSurface
gets no network, openPBRSurface's colour a stray gamma, a textured base colour
loses its base weight, and normal maps through bump2d or aiNormalMap are left
unconnected. So for standardSurface, aiStandardSurface, openPBRSurface and
lambert, Parity writes the network itself as the MaterialX nodes they are
(Standard Surface, OpenPBR) and reads it like any other tool's network
(parity.materials.read_third_party), which keeps IOR to specular, emission,
opacity, ORM packing and the notes about what the contract can't hold in one
place. Other shaders (blinn, phong, usdPreviewSurface...) keep mayaUSD's
network, with the normal map added from Maya.

Maya keeps shader colours in its rendering space (ACEScg by default) and
Unreal works in linear Rec.709, so constant colours are converted; textures
say their own colour space.
"""
from __future__ import annotations

import os

from pxr import Sdf, Usd, UsdShade

from maya import cmds
from parity.materials import ParityMaterial, read_third_party

STANDARD_SURFACE = "ND_standard_surface_surfaceshader"
OPEN_PBR = "ND_open_pbr_surface_surfaceshader"

# Maya attribute -> MaterialX input (the Maya names are the MaterialX ones in camelCase)
_STANDARD = {"base": "base", "baseColor": "base_color", "diffuseRoughness": "diffuse_roughness",
             "metalness": "metalness", "specular": "specular", "specularColor": "specular_color",
             "specularRoughness": "specular_roughness", "specularIOR": "specular_IOR",
             "specularAnisotropy": "specular_anisotropy", "transmission": "transmission", "subsurface": "subsurface",
             "sheen": "sheen", "coat": "coat", "thinFilmThickness": "thin_film_thickness",
             "thinWalled": "thin_walled", "emission": "emission", "emissionColor": "emission_color",
             "opacity": "opacity", "normalCamera": "normal"}
_OPEN_PBR = {"baseWeight": "base_weight", "baseColor": "base_color", "baseDiffuseRoughness": "base_diffuse_roughness",
             "baseMetalness": "base_metalness", "specularWeight": "specular_weight", "specularColor": "specular_color",
             "specularRoughness": "specular_roughness", "specularIOR": "specular_ior",
             "specularRoughnessAnisotropy": "specular_roughness_anisotropy",
             "transmissionWeight": "transmission_weight", "subsurfaceWeight": "subsurface_weight",
             "fuzzWeight": "fuzz_weight", "coatWeight": "coat_weight", "thinFilmWeight": "thin_film_weight",
             "emissionLuminance": "emission_luminance", "emissionColor": "emission_color",
             "geometryOpacity": "geometry_opacity", "geometryThinWalled": "geometry_thin_walled",
             "normalCamera": "geometry_normal"}
# lambert as the Standard Surface it is: diffuse only, incandescence as emission
_LAMBERT = {"diffuse": "base", "color": "base_color", "incandescence": "emission_color", "normalCamera": "normal"}
SHADERS = {"standardSurface": (STANDARD_SURFACE, _STANDARD), "aiStandardSurface": (STANDARD_SURFACE, _STANDARD),
           "openPBRSurface": (OPEN_PBR, _OPEN_PBR), "lambert": (STANDARD_SURFACE, _LAMBERT)}
COLOURS = {"base_color", "specular_color", "emission_color"}       # in the rendering space; opacity is a weight

# linear RGB in a Maya rendering space -> linear Rec.709 (Bradford-adapted, as in the ACES / OCIO configs)
_TO_REC709 = {
    "ap1": ((1.70505, -0.62179, -0.08326), (-0.13026, 1.14080, -0.01055), (-0.02400, -0.12897, 1.15297)),
    "p3": ((1.22494, -0.22494, 0.0), (-0.04206, 1.04206, 0.0), (-0.01964, -0.07864, 1.09828)),
    "2020": ((1.66049, -0.58764, -0.07285), (-0.12455, 1.13290, -0.00835), (-0.01815, -0.10058, 1.11873)),
}


def rendering_space() -> str | None:
    """The scene's rendering space, None with colour management off."""
    if not cmds.colorManagementPrefs(query=True, cmEnabled=True):
        return None
    return cmds.colorManagementPrefs(query=True, renderingSpaceName=True)


def rec709_matrix(space: str | None):
    """The matrix to linear Rec.709 for a rendering space; None for Rec.709
    itself (or colour management off); raises KeyError for one it doesn't know."""
    s = (space or "").lower()
    if not s or ("709" in s or "srgb" in s) and "p3" not in s and "2020" not in s:
        return None
    for key, matrix in (("ap1", _TO_REC709["ap1"]), ("acescg", _TO_REC709["ap1"]), ("p3", _TO_REC709["p3"]),
                        ("2020", _TO_REC709["2020"])):
        if key in s:
            return matrix
    raise KeyError(space)


def to_rec709(rgb, matrix) -> tuple[float, float, float]:
    if matrix is None:
        return tuple(float(c) for c in rgb)
    return tuple(sum(m * c for m, c in zip(row, rgb)) for row in matrix)


# ------------------------------------------------------------------ textures
def _file_path(node: str) -> str:
    if cmds.getAttr(f"{node}.uvTilingMode"):                  # UDIM and other tile patterns
        path = cmds.getAttr(f"{node}.computedFileTextureNamePattern") or ""
    else:
        path = cmds.getAttr(f"{node}.fileTextureName") or ""
        if path and not os.path.isabs(path):
            path = cmds.workspace(expandName=path)
    return path.replace("\\", "/")


def _colour_space(node: str) -> str | None:
    """A file node's colour space as MaterialX names it."""
    space = (cmds.getAttr(f"{node}.colorSpace") or "").strip()
    s = space.lower()
    if s.startswith("srgb"):
        return "srgb_texture"
    if "raw" in s or s in ("data", "utility - raw", "non-color"):
        return "raw"
    if "linear" in s and ("709" in s or "srgb" in s):
        return "lin_rec709"
    if "acescg" in s or "ap1" in s:
        return "acescg"
    return space or None


def _connection(plug: str) -> str | None:
    """The plug feeding plug, through unit conversion nodes."""
    found = cmds.listConnections(plug, source=True, destination=False, plugs=True, skipConversionNodes=True) or []
    return found[0] if found else None


class _Network:
    """A MaterialX network for one Maya shader, in a stage of its own."""

    def __init__(self, nid: str):
        self.stage = Usd.Stage.CreateInMemory()
        self.material = UsdShade.Material.Define(self.stage, "/M")
        self.surface = UsdShade.Shader.Define(self.stage, "/M/surface")
        self.surface.CreateIdAttr(nid)
        self.material.CreateSurfaceOutput("mtlx").ConnectToSource(
            self.surface.CreateOutput("out", Sdf.ValueTypeNames.Token))
        self.notes: list[str] = []
        self.normal_convention: str | None = None
        self._n = 0

    def node(self, nid: str, output_type) -> tuple[UsdShade.Shader, UsdShade.Output]:
        self._n += 1
        shader = UsdShade.Shader.Define(self.stage, f"/M/n{self._n}")
        shader.CreateIdAttr(nid)
        return shader, shader.CreateOutput("out", output_type)

    def texcoord(self, file_node: str) -> UsdShade.Output:
        """UVs as the file node's place2dTexture lays them out (tiling only)."""
        _, uv = self.node("ND_texcoord_vector2", Sdf.ValueTypeNames.Float2)
        repeat = tuple(cmds.getAttr(f"{file_node}.repeatUV")[0])
        if repeat != (1.0, 1.0):
            mul, out = self.node("ND_multiply_vector2", Sdf.ValueTypeNames.Float2)
            mul.CreateInput("in1", Sdf.ValueTypeNames.Float2).ConnectToSource(uv)
            mul.CreateInput("in2", Sdf.ValueTypeNames.Float2).Set(repeat)
            uv = out
        moved = [a for a, neutral in (("offset", (0.0, 0.0)), ("rotateUV", 0.0), ("translateFrame", (0.0, 0.0)),
                                      ("rotateFrame", 0.0), ("coverage", (1.0, 1.0)))
                 if _plain(cmds.getAttr(f"{file_node}.{a}")) != neutral]
        if moved:
            self.notes.append(f"{file_node}: UV {'/'.join(moved)} isn't part of the contract (only tiling is)")
        return uv

    def image(self, file_node: str, channel: str) -> UsdShade.Output:
        """A file texture's colour (channel 'rgb') or one channel ('r', 'g', 'b', 'a'),
        with the file node's gain and invert."""
        nid, out_type = (("ND_image_color3", Sdf.ValueTypeNames.Color3f) if channel == "rgb" else
                         ("ND_image_color4", Sdf.ValueTypeNames.Color4f))
        img, out = self.node(nid, out_type)
        file_input = img.CreateInput("file", Sdf.ValueTypeNames.Asset)
        file_input.Set(Sdf.AssetPath(_file_path(file_node)))
        space = _colour_space(file_node)
        if space:
            file_input.GetAttr().SetColorSpace(space)
        img.CreateInput("texcoord", Sdf.ValueTypeNames.Float2).ConnectToSource(self.texcoord(file_node))
        if channel != "rgb":
            ext, out = self.node("ND_extract_color4", Sdf.ValueTypeNames.Float)
            ext.CreateInput("in", Sdf.ValueTypeNames.Color4f).ConnectToSource(img.GetOutput("out"))
            ext.CreateInput("index", Sdf.ValueTypeNames.Int).Set("rgba".index(channel))
            if channel == "a" and cmds.getAttr(f"{file_node}.alphaIsLuminance"):
                self.notes.append(f"{file_node}: alpha is its luminance in Maya; the contract reads the alpha "
                                  "channel")
        gain = (cmds.getAttr(f"{file_node}.alphaGain"),) if channel == "a" else \
            tuple(cmds.getAttr(f"{file_node}.colorGain")[0])
        if channel in ("r", "g", "b"):
            gain = (gain["rgb".index(channel)],)
        if any(abs(g - 1.0) > 1e-6 for g in gain):
            kind, typ = (("color3", Sdf.ValueTypeNames.Color3f) if channel == "rgb" else
                         ("float", Sdf.ValueTypeNames.Float))
            mul, mout = self.node(f"ND_multiply_{kind}", typ)
            mul.CreateInput("in1", typ).ConnectToSource(out)
            mul.CreateInput("in2", typ).Set(gain if channel == "rgb" else gain[0])
            out = mout
        offset = cmds.getAttr(f"{file_node}.alphaOffset") if channel == "a" else \
            max(abs(c) for c in cmds.getAttr(f"{file_node}.colorOffset")[0])
        if abs(offset) > 1e-6:
            self.notes.append(f"{file_node}: a colour/alpha offset isn't part of the contract")
        if cmds.getAttr(f"{file_node}.invert"):
            kind, typ = (("color3", Sdf.ValueTypeNames.Color3f) if channel == "rgb" else
                         ("float", Sdf.ValueTypeNames.Float))
            inv, iout = self.node(f"ND_invert_{kind}", typ)
            inv.CreateInput("in", typ).ConnectToSource(out)
            out = iout
        return out

    def normal_map(self, maya_node: str) -> UsdShade.Output | None:
        """normalCamera through bump2d (tangent-space normals) or aiNormalMap."""
        source = _normal_source(maya_node, self.notes)
        if source is None:
            return None
        file_node, strength, convention = source
        img, out = self.node("ND_image_vector3", Sdf.ValueTypeNames.Float3)
        file_input = img.CreateInput("file", Sdf.ValueTypeNames.Asset)
        file_input.Set(Sdf.AssetPath(_file_path(file_node)))
        file_input.GetAttr().SetColorSpace("raw")
        img.CreateInput("texcoord", Sdf.ValueTypeNames.Float2).ConnectToSource(self.texcoord(file_node))
        nm, nout = self.node("ND_normalmap_float", Sdf.ValueTypeNames.Float3)
        nm.CreateInput("in", Sdf.ValueTypeNames.Float3).ConnectToSource(out)
        nm.CreateInput("scale", Sdf.ValueTypeNames.Float).Set(float(strength))
        self.normal_convention = convention
        return nout


def _plain(v):
    if isinstance(v, list) and len(v) == 1 and isinstance(v[0], tuple):
        return tuple(float(c) for c in v[0])
    return float(v) if isinstance(v, (int, float, bool)) else v


def _normal_source(node: str, notes: list) -> tuple[str, float, str] | None:
    """(file node, strength, convention) of the tangent-space normal map a
    shader's normalCamera reads, or None (noting why when there is something
    the contract can't hold)."""
    if not cmds.attributeQuery("normalCamera", node=node, exists=True):
        return None
    plug = _connection(f"{node}.normalCamera")
    if not plug:
        return None
    src = plug.split(".")[0]
    kind = cmds.nodeType(src)
    if kind == "bump2d":
        files = cmds.listConnections(f"{src}.bumpValue", source=True, destination=False, type="file") or []
        interp = cmds.getAttr(f"{src}.bumpInterp")
        if not files:
            notes.append(f"{node}: its bump2d reads no file texture, so there is no normal map")
            return None
        if interp != 1:
            notes.append(f"{node}: {'a height bump' if interp == 0 else 'an object-space normal map'} isn't part "
                         "of the contract (tangent-space normal maps are), so there is no normal map")
            return None
        flip = cmds.attributeQuery("aiFlipG", node=src, exists=True) and cmds.getAttr(f"{src}.aiFlipG")
        return files[0], cmds.getAttr(f"{src}.bumpDepth"), "directx" if flip else "opengl"
    if kind == "aiNormalMap":
        files = cmds.listConnections(f"{src}.input", source=True, destination=False, type="file") or []
        if not files:
            notes.append(f"{node}: its aiNormalMap reads no file texture, so there is no normal map")
            return None
        if not cmds.getAttr(f"{src}.tangentSpace"):
            notes.append(f"{node}: an object-space normal map isn't part of the contract, so there is no normal map")
            return None
        return files[0], cmds.getAttr(f"{src}.strength"), "directx" if cmds.getAttr(f"{src}.invertY") else "opengl"
    notes.append(f"{node}: its normal comes through {kind}, which the contract can't express")
    return None


# ------------------------------------------------------------------ shaders
def read_surface(node: str) -> ParityMaterial | None:
    """The contract for a standardSurface, aiStandardSurface, openPBRSurface or
    lambert, read from the Maya node; None for any other shader."""
    kind = cmds.nodeType(node)
    if kind not in SHADERS:
        return None
    nid, inputs = SHADERS[kind]
    net = _Network(nid)
    try:
        matrix = rec709_matrix(rendering_space())
    except KeyError as exc:
        matrix = None
        net.notes.append(f"colours are in rendering space {exc}, which Parity can't convert to Unreal's "
                         "linear Rec.709; they are used as they are")
    for attr, name in inputs.items():
        if not cmds.attributeQuery(attr, node=node, exists=True):
            continue
        if attr == "normalCamera":
            normal = net.normal_map(node)
            if normal is not None:
                net.surface.CreateInput(name, Sdf.ValueTypeNames.Float3).ConnectToSource(normal)
            continue
        value = _plain(cmds.getAttr(f"{node}.{attr}"))
        colour = isinstance(value, tuple)
        typ = Sdf.ValueTypeNames.Color3f if colour else Sdf.ValueTypeNames.Float
        inp = net.surface.CreateInput(name, typ)
        plug = _connection(f"{node}.{attr}")
        src = plug.split(".")[0] if plug else None
        if src and cmds.nodeType(src) == "file":
            channel = {"outColor": "rgb", "outColorR": "r", "outColorG": "g", "outColorB": "b",
                       "outAlpha": "a"}.get(plug.split(".", 1)[1])
            if channel and (channel == "rgb") == colour:
                inp.ConnectToSource(net.image(src, channel))
                continue
        if src:
            net.notes.append(f"{attr} comes through {cmds.nodeType(src)} {src}, which the contract can't express; "
                             "the attribute's own value is used")
        elif colour and any(_connection(f"{node}.{attr}{c}") for c in "RGB"):
            net.notes.append(f"{attr} is connected per channel, which the contract can't express; "
                             "the attribute's own value is used")
        inp.Set(to_rec709(value, matrix) if colour and name in COLOURS else value)
    if kind == "lambert":
        _lambert_extras(node, net)
    pm = read_third_party(net.material)
    if pm is None:
        return None
    pm.name = node.split(":")[-1]
    pm.notes = net.notes + [n for n in pm.notes if n not in net.notes]
    if net.normal_convention and "normalTexture" in pm.values:
        pm.values["normalConvention"] = net.normal_convention
    return pm


def _lambert_extras(node: str, net: _Network) -> None:
    """A lambert has no specular lobe, glows with its incandescence and is
    see-through by its transparency."""
    for name, value in (("specular", 0.0), ("specular_roughness", 1.0), ("emission", 1.0)):
        net.surface.CreateInput(name, Sdf.ValueTypeNames.Float).Set(value)
    transparency = tuple(cmds.getAttr(f"{node}.transparency")[0])
    if _connection(f"{node}.transparency"):
        net.notes.append("transparency is connected, which the contract can't express; the attribute's own value "
                         "is used")
    net.surface.CreateInput("opacity", Sdf.ValueTypeNames.Color3f).Set(tuple(1.0 - t for t in transparency))


def add_normal_map(pm: ParityMaterial, node: str) -> None:
    """A normal map mayaUSD left unconnected (bump2d, aiNormalMap) onto a
    material read from its network."""
    if pm.values.get("normalTexture"):
        return
    source = _normal_source(node, pm.notes)
    if source is not None:
        file_node, strength, convention = source
        pm.values["normalTexture"] = _file_path(file_node)
        pm.values["normalConvention"] = convention
        if abs(strength - 1.0) > 1e-6:
            pm.notes.append(f"normal map strength {strength:g} isn't part of the contract (1 is used)")


def convert_network_colours(material: UsdShade.Material) -> None:
    """mayaUSD copies Maya's colours as they are; convert the constant colours
    of the UsdPreviewSurface it wrote to linear Rec.709 before it is read."""
    try:
        matrix = rec709_matrix(rendering_space())
    except KeyError:
        return
    if matrix is None:
        return
    for prim in Usd.PrimRange(material.GetPrim()):
        shader = UsdShade.Shader(prim)
        if not shader or shader.GetIdAttr().Get() != "UsdPreviewSurface":
            continue
        for name in ("diffuseColor", "emissiveColor", "specularColor"):
            inp = shader.GetInput(name)
            if inp and not inp.HasConnectedSource() and inp.Get() is not None:
                inp.Set(to_rec709(inp.Get(), matrix))
