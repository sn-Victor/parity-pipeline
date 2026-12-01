"""Parity materials in Blender.

A Parity material is an ordinary Blender material with mat.parity.enabled and
the contract values in mat.parity (identical names to the USD inputs). The
Parity render engine draws it with the generated shader Unreal runs; for EEVEE
and Cycles a Principled BSDF is kept in step (best effort, like the USD
preview network).

Materials that are not Parity materials still export: their Principled BSDF is
converted to the contract (Blender's Principled conventions line up with
Unreal's: Specular IOR Level 0.5 at IOR 1.5 gives F0 = 0.04 = 0.08 * 0.5).
"""
from __future__ import annotations

import os

import bpy
from pxr import Sdf

from parity.materials import ParityMaterial
from parity.schema import MATERIAL_INPUTS, MATERIAL_INPUTS_BY_NAME, TEXTURE_INPUTS

MANAGED = "parity_preview"          # custom property marking node trees this module owns
LAYOUT = "parity_preview_layout"    # what the managed tree was built for (see _layout)


def is_parity(mat) -> bool:
    return mat is not None and getattr(mat, "parity", None) is not None and mat.parity.enabled


# ------------------------------------------------------------------- textures
def image_path(image, texture_root: str | None) -> str:
    """Absolute file of an image (saving packed/generated images next to the
    export), made relative to texture_root with forward slashes."""
    if image is None:
        return ""
    path = bpy.path.abspath(image.filepath_raw or image.filepath, library=image.library)
    if not path or not os.path.isfile(path) or image.packed_file is not None:
        out_dir = os.path.join(texture_root or bpy.app.tempdir, "textures")
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, bpy.path.clean_name(image.name) + ".png")
        copy = image.copy()
        try:
            copy.filepath_raw = path
            copy.file_format = "PNG"
            copy.save()
        finally:
            bpy.data.images.remove(copy)
    path = os.path.abspath(path)
    if texture_root:
        try:
            path = os.path.relpath(path, texture_root)
        except ValueError:      # another drive on Windows: keep it absolute
            pass
    return path.replace(os.sep, "/")


def load_image(path: str, color_space: str):
    if not path or not os.path.isfile(path):
        return None
    img = bpy.data.images.load(path, check_existing=True)
    _set_color_space(img, color_space == "sRGB")
    return img


def _set_color_space(image, srgb: bool) -> None:
    # assigning it, even unchanged, reloads the image and re-uploads every texture using it
    name = "sRGB" if srgb else "Non-Color"
    if image.colorspace_settings.name != name:
        image.colorspace_settings.name = name


# ----------------------------------------------------------------- read/write
def contract_values(mat, texture_root: str | None = None, textures: bool = True) -> dict:
    p = mat.parity
    values = {}
    for spec in MATERIAL_INPUTS:
        v = getattr(p, spec.name)
        if spec.name in TEXTURE_INPUTS:
            path = image_path(v, texture_root) if textures else ""
            if path:
                values[spec.name] = path
        elif spec.type in (Sdf.ValueTypeNames.Color3f, Sdf.ValueTypeNames.Float2):
            values[spec.name] = tuple(float(c) for c in v)
        elif spec.type == Sdf.ValueTypeNames.Float:
            values[spec.name] = float(v)
        elif spec.type == Sdf.ValueTypeNames.String:
            if v:
                values[spec.name] = v
        else:
            values[spec.name] = v
    return values


def read_material(mat, texture_root: str | None = None, textures: bool = True) -> ParityMaterial:
    """Blender material -> USD material contract (Parity props, or converted
    from the Principled BSDF when the material isn't a Parity material).
    textures=False leaves the texture slots out without touching any file
    (the viewport and look-dev bind Blender images directly)."""
    if is_parity(mat):
        values = contract_values(mat, texture_root, textures)
    else:
        values = from_principled(mat, texture_root, textures)
    return ParityMaterial(mat.name, values)


def apply_contract(mat, pm: ParityMaterial, base_dir: str | None = None) -> None:
    """USD contract -> Blender material (used by the importer)."""
    p = mat.parity
    p.sync_preview = False             # one rebuild at the end, not one per property
    for spec in MATERIAL_INPUTS:
        value = pm.get(spec.name)
        if spec.name in TEXTURE_INPUTS:
            path = pm.resolved_textures.get(spec.name) or (
                os.path.join(base_dir, value) if value and base_dir and not os.path.isabs(value) else value)
            setattr(p, spec.name, load_image(path, spec.color_space) if value else None)
        elif spec.type in (Sdf.ValueTypeNames.Color3f, Sdf.ValueTypeNames.Float2):
            setattr(p, spec.name, tuple(value))
        else:
            setattr(p, spec.name, value)
    p.enabled = True
    p.sync_preview = True
    sync_preview(mat)


# --------------------------------------------------------- Principled -> contract
def _principled(mat):
    if not mat or not mat.node_tree:
        return None
    out = next((n for n in mat.node_tree.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output), None)
    if out and out.inputs["Surface"].is_linked:
        node = out.inputs["Surface"].links[0].from_node
        if node.type == "BSDF_PRINCIPLED":
            return node
    return next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)


def _upstream_image(socket, depth: int = 6):
    """The image texture feeding a socket (through mix/separate/normal-map nodes)."""
    if socket is None or depth <= 0 or not socket.is_linked:
        return None, None
    link = socket.links[0]
    node = link.from_node
    if node.type == "TEX_IMAGE":
        return node, link.from_socket.name
    for name in ("Color", "A", "Color1", "Image", "Vector", "Value"):
        inp = node.inputs.get(name)
        if inp is not None and inp.is_linked:
            found = _upstream_image(inp, depth - 1)
            if found[0] is not None:
                return found[0], (link.from_socket.name if node.type == "SEPARATE_COLOR" else found[1])
    return None, None


def _principled_textures(bsdf) -> dict:
    """Contract texture slot -> the Image Texture node feeding the Principled
    BSDF there. ORM only for a texture packed that way (roughness from G)."""
    inp = bsdf.inputs
    found = {"baseColorTexture": _upstream_image(inp["Base Color"])[0],
             "normalTexture": _upstream_image(inp.get("Normal"))[0],
             "emissiveTexture": _upstream_image(inp.get("Emission Color"))[0]}
    rough, channel = _upstream_image(inp["Roughness"])
    if channel in ("Green", "G"):
        found["ormTexture"] = rough
    return {k: n for k, n in found.items() if n is not None and n.image is not None}


def _tiling(tex_node) -> tuple[float, float] | None:
    vec = tex_node.inputs.get("Vector")
    if vec is None or not vec.is_linked:
        return None
    node = vec.links[0].from_node
    if node.type == "MAPPING" and node.inputs.get("Scale") is not None:
        s = node.inputs["Scale"].default_value
        return (float(s[0]), float(s[1]))
    return None


def from_principled(mat, texture_root: str | None = None, textures: bool = True) -> dict:
    bsdf = _principled(mat)
    if bsdf is None:
        c = tuple(mat.diffuse_color[:3]) if mat else (0.5, 0.5, 0.5)
        return {"baseColor": c, "metallic": float(getattr(mat, "metallic", 0.0)),
                "roughness": float(getattr(mat, "roughness", 0.5))}
    inp = bsdf.inputs
    tex = _principled_textures(bsdf)
    values: dict = {}

    def scalar(name, key):
        s = inp.get(name)
        if s is not None and not s.is_linked:
            values[key] = float(s.default_value)

    def texture(key):
        if textures:
            values[key] = image_path(tex[key].image, texture_root)

    base = inp["Base Color"]
    values["baseColor"] = tuple(float(c) for c in base.default_value[:3]) if not base.is_linked else (1.0, 1.0, 1.0)
    if "baseColorTexture" in tex:
        texture("baseColorTexture")
        tiling = _tiling(tex["baseColorTexture"])
        if tiling:
            values["uvTiling"] = tiling
    scalar("Metallic", "metallic")
    scalar("Roughness", "roughness")
    scalar("Specular IOR Level", "specular")
    if "ormTexture" in tex:            # roughness from G, metallic from B of the same image
        texture("ormTexture")
        values["roughness"] = 1.0
        metal_tex, metal_ch = _upstream_image(inp["Metallic"])
        if metal_tex is not None and metal_tex.image == tex["ormTexture"].image and metal_ch in ("Blue", "B"):
            values["metallic"] = 1.0
    if "normalTexture" in tex:
        texture("normalTexture")
        values["normalConvention"] = "opengl"            # Blender bakes OpenGL (+Y) normal maps
    em = inp.get("Emission Color")
    strength = inp.get("Emission Strength")
    if em is not None:
        if "emissiveTexture" in tex:
            texture("emissiveTexture")
            values["emissiveColor"] = (1.0, 1.0, 1.0)
        elif strength is not None and strength.default_value > 0:
            values["emissiveColor"] = tuple(float(c) for c in em.default_value[:3])
        if strength is not None and ("emissiveColor" in values):
            values["emissiveIntensity"] = float(strength.default_value)
    alpha = inp.get("Alpha")
    if alpha is not None and (alpha.is_linked or alpha.default_value < 1.0):
        values["opacity"] = float(alpha.default_value) if not alpha.is_linked else 1.0
        values["opacityMode"] = "masked" if getattr(mat, "blend_method", "") == "CLIP" else "translucent"
    for key, value in list(values.items()):          # keep inside the contract's ranges
        spec = MATERIAL_INPUTS_BY_NAME[key]
        if isinstance(value, float) and spec.lo is not None:
            values[key] = min(max(value, spec.lo), spec.hi)
        elif isinstance(value, tuple) and spec.lo is not None and key != "uvTiling":
            values[key] = tuple(min(max(c, spec.lo), spec.hi) for c in value)
    return values


def convert_to_parity(mat) -> None:
    """Copy the Principled BSDF into the Parity contract and enable it, keeping
    the exact images the Principled tree uses."""
    bsdf = _principled(mat)
    # read everything first: apply_contract may rebuild the tree, freeing these nodes
    images = {k: n.image for k, n in _principled_textures(bsdf).items()} if bsdf is not None else {}
    apply_contract(mat, ParityMaterial(mat.name, from_principled(mat, textures=False)))
    for key, image in images.items():
        setattr(mat.parity, key, image)


# ------------------------------------------------------- contract -> preview
def _socket(sockets, identifier):
    """Mix node sockets share names across data types; their identifiers don't."""
    return next(s for s in sockets if s.identifier == identifier)


def _layout(p) -> str:
    """What decides the preview network's shape. Anything else (scalars,
    colours, which image) is set on the existing nodes, so dragging a slider
    doesn't rebuild the tree and make EEVEE recompile its shader."""
    used = [k for k in TEXTURE_INPUTS if getattr(p, k)]
    if p.normalTexture and p.normalConvention == "directx":
        used.append("flipGreen")
    return ",".join(used)


def _build_preview(tree, p) -> None:
    """Create the managed node network for the current layout (no values)."""
    nodes, links = tree.nodes, tree.links
    nodes.clear()

    def node(kind, name, x, y):
        n = nodes.new(kind)
        n.name, n.location = name, (x, y)
        return n

    out = node("ShaderNodeOutputMaterial", "Parity Output", 400, 0)
    bsdf = node("ShaderNodeBsdfPrincipled", "Parity BSDF", 100, 0)
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    inp = bsdf.inputs
    if not any(getattr(p, k) for k in TEXTURE_INPUTS):
        return
    coord = node("ShaderNodeTexCoord", "Parity UV", -1100, 0)
    mapping = node("ShaderNodeMapping", "Parity Tiling", -900, 0)
    links.new(coord.outputs["UV"], mapping.inputs["Vector"])

    def tex(key, y):
        n = node("ShaderNodeTexImage", f"Parity {key}", -650, y)
        links.new(mapping.outputs["Vector"], n.inputs["Vector"])
        return n

    def multiply(name, color_socket, y):
        mix = node("ShaderNodeMix", name, -300, y)
        mix.data_type = "RGBA"
        mix.blend_type = "MULTIPLY"
        mix.inputs["Factor"].default_value = 1.0
        links.new(color_socket, _socket(mix.inputs, "A_Color"))
        return _socket(mix.outputs, "Result_Color")

    if p.baseColorTexture:
        links.new(multiply("Parity Base Color Tint", tex("baseColorTexture", 300).outputs["Color"], 300),
                  inp["Base Color"])
    if p.ormTexture:
        sep = node("ShaderNodeSeparateColor", "Parity ORM Channels", -350, 0)
        links.new(tex("ormTexture", 0).outputs["Color"], sep.inputs["Color"])
        for channel, socket, y in (("Green", "Roughness", -60), ("Blue", "Metallic", -160)):
            m = node("ShaderNodeMath", f"Parity {socket} Scale", -150, y)
            m.operation = "MULTIPLY"
            links.new(sep.outputs[channel], m.inputs[0])
            links.new(m.outputs[0], inp[socket])
    if p.normalTexture:
        nm = node("ShaderNodeNormalMap", "Parity Normal Map", -300, -350)
        color = tex("normalTexture", -350).outputs["Color"]
        if p.normalConvention == "directx":            # flip green for Blender's OpenGL convention
            sep = nodes.new("ShaderNodeSeparateColor")
            comb = nodes.new("ShaderNodeCombineColor")
            inv = nodes.new("ShaderNodeMath")
            inv.operation = "SUBTRACT"
            inv.inputs[0].default_value = 1.0
            links.new(color, sep.inputs["Color"])
            links.new(sep.outputs["Red"], comb.inputs["Red"])
            links.new(sep.outputs["Green"], inv.inputs[1])
            links.new(inv.outputs[0], comb.inputs["Green"])
            links.new(sep.outputs["Blue"], comb.inputs["Blue"])
            color = comb.outputs["Color"]
        links.new(color, nm.inputs["Color"])
        links.new(nm.outputs["Normal"], inp["Normal"])
    em = inp.get("Emission Color")
    if em is not None and p.emissiveTexture:
        links.new(multiply("Parity Emission Tint", tex("emissiveTexture", -650).outputs["Color"], -650), em)


def _set_preview_values(mat, tree, p) -> None:
    nodes = tree.nodes
    inp = nodes["Parity BSDF"].inputs
    mapping = nodes.get("Parity Tiling")
    if mapping is not None:
        mapping.inputs["Scale"].default_value = (p.uvTiling[0], p.uvTiling[1], 1.0)
    for key in TEXTURE_INPUTS:
        n = nodes.get(f"Parity {key}")
        image = getattr(p, key)
        if n is not None and image is not None:
            n.image = image
            _set_color_space(image, MATERIAL_INPUTS_BY_NAME[key].color_space == "sRGB")
    tint = nodes.get("Parity Base Color Tint")
    if tint is not None:
        _socket(tint.inputs, "B_Color").default_value = (*p.baseColor, 1.0)
    else:
        inp["Base Color"].default_value = (*p.baseColor, 1.0)
    inp["Metallic"].default_value = p.metallic
    inp["Roughness"].default_value = p.roughness
    if inp.get("Specular IOR Level") is not None:
        inp["Specular IOR Level"].default_value = p.specular
    for socket, value in (("Roughness", p.roughness), ("Metallic", p.metallic)):
        scale = nodes.get(f"Parity {socket} Scale")
        if scale is not None:
            scale.inputs[1].default_value = value
    em = inp.get("Emission Color")
    if em is not None:
        tint = nodes.get("Parity Emission Tint")
        if tint is not None:
            _socket(tint.inputs, "B_Color").default_value = (*p.emissiveColor, 1.0)
        else:
            em.default_value = (*p.emissiveColor, 1.0)
        inp["Emission Strength"].default_value = p.emissiveIntensity if any(p.emissiveColor) or \
            p.emissiveTexture else 0.0
    inp["Alpha"].default_value = p.opacity if p.opacityMode != "opaque" else 1.0
    if hasattr(mat, "surface_render_method"):
        method = "BLENDED" if p.opacityMode == "translucent" else "DITHERED"
        if mat.surface_render_method != method:
            mat.surface_render_method = method
    solid = (*p.baseColor, 1.0)                      # Solid view colour
    if tuple(mat.diffuse_color) != solid:
        mat.diffuse_color = solid


def sync_preview(mat) -> None:
    """Keep a Principled BSDF network in step with the contract (for
    EEVEE/Cycles). Only node trees this module created are touched; a
    hand-made tree is left alone unless it is empty."""
    if not is_parity(mat):
        return
    if hasattr(mat, "use_nodes") and not mat.use_nodes:
        try:
            mat.use_nodes = True
        except (AttributeError, TypeError):
            pass
    tree = mat.node_tree
    if tree is None:
        return
    if not mat.get(MANAGED) and any(n.type not in ("BSDF_PRINCIPLED", "OUTPUT_MATERIAL") for n in tree.nodes):
        return                                  # artist-built network: don't touch it
    p = mat.parity
    layout = _layout(p)
    if mat.get(LAYOUT) != layout or "Parity BSDF" not in tree.nodes:
        _build_preview(tree, p)
        mat[LAYOUT] = layout
    _set_preview_values(mat, tree, p)
    mat[MANAGED] = True


def create_material(name: str = "MI_Parity", assign_to=None, **values):
    """Create a Parity material (optionally assigning it to objects)."""
    mat = bpy.data.materials.new(name)
    mat[MANAGED] = True
    apply_contract(mat, ParityMaterial(name, values))
    for obj in assign_to or []:
        if obj.type == "MESH":
            if obj.data.materials:
                obj.data.materials[0] = mat
            else:
                obj.data.materials.append(mat)
    return mat
