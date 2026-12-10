"""Parity materials in Maya.

A Parity material is a GLSLShader node running parity_viewport.ogsfx. Its
attributes are the shader's uniforms, which are named exactly like the USD
material contract, so reading a material back is a straight copy, and what the
artist sees in Viewport 2.0 is the same shading code Unreal runs.

GLSLShader only adds those attributes when Viewport 2.0 compiles the shader,
which never happens in batch Maya (mayapy, render farms, the check runs), so
there they are added here with the types the uniforms get.
"""
from __future__ import annotations

import os
import re
from functools import cache

from maya import cmds
from parity.materials import ParityMaterial
from parity.schema import MATERIAL_INPUTS, TEXTURE_INPUTS

from . import DISPLAY_LUT_PATH, SHADER_PATH

PARITY_TAG = "parityMaterial"            # bool attr marking our GLSLShader nodes
USE_FLAGS = {"baseColorTexture": "useBaseColorTexture", "ormTexture": "useOrmTexture",
             "normalTexture": "useNormalTexture", "emissiveTexture": "useEmissiveTexture"}
TOKEN_ATTRS = {"shadingModel": ("lit", "stylized")}


def _ensure_plugins():
    for plugin in ("glslShader", "mayaUsdPlugin"):
        if not cmds.pluginInfo(plugin, query=True, loaded=True):
            cmds.loadPlugin(plugin, quiet=True)


def is_parity_material(node: str) -> bool:
    return (cmds.objExists(node) and cmds.nodeType(node) == "GLSLShader"
            and cmds.attributeQuery(PARITY_TAG, node=node, exists=True))


_UNIFORM = re.compile(r"^uniform\s+(float|vec2|vec3|texture2D)\s+(\w+)[^<;]*(<[^>]*>)?\s*(?:=\s*([^;]+))?;", re.MULTILINE)


@cache
def shader_uniforms() -> dict[str, tuple[str, tuple[float, ...], bool]]:
    """The viewport shader's uniforms that become node attributes:
    name -> (GLSL type, default, is a colour)."""
    with open(SHADER_PATH, encoding="utf-8") as f:
        text = f.read()
    return {m[2]: (m[1], tuple(float(v) for v in re.findall(r"-?[\d.]+(?:e-?\d+)?", m[4] or "")),
                   "ColorPicker" in (m[3] or "")) for m in _UNIFORM.finditer(text)}


def ensure_uniform_attrs(node: str) -> list[str]:
    """Add the attributes GLSLShader would make for the shader's uniforms where
    it hasn't (no Viewport 2.0), holding the shader's defaults: float -> float,
    vecN -> a float compound, texture2D -> a file path string. Returns those added."""
    added = []
    for name, (kind, default, colour) in shader_uniforms().items():
        if cmds.attributeQuery(name, node=node, exists=True):
            continue
        if kind == "float":
            cmds.addAttr(node, longName=name, attributeType="float", defaultValue=default[0] if default else 0.0)
        elif kind == "texture2D":
            cmds.addAttr(node, longName=name, dataType="string")
        else:
            n = int(kind[-1])
            cmds.addAttr(node, longName=name, attributeType=f"float{n}", usedAsColor=colour)
            for axis, value in zip(("RGB" if colour else "XYZ")[:n], default or (0.0,) * n):
                cmds.addAttr(node, longName=f"{name}{axis}", attributeType="float", parent=name, defaultValue=value)
        added.append(name)
    return added


def create_material(name: str = "MI_Parity", assign_to=None, **values) -> str:
    """Create a Parity material (and its shading group) and optionally assign it."""
    _ensure_plugins()
    if not os.path.isfile(SHADER_PATH):
        raise RuntimeError(f"Parity shader not built: {SHADER_PATH} (run shaders/build_shaders.py)")
    node = cmds.shadingNode("GLSLShader", asShader=True, name=name)
    cmds.setAttr(f"{node}.shader", SHADER_PATH, type="string")
    ensure_uniform_attrs(node)
    cmds.addAttr(node, longName=PARITY_TAG, attributeType="bool", defaultValue=True)
    sg = cmds.sets(renderable=True, noSurfaceShader=True, empty=True, name=f"{node}SG")
    cmds.connectAttr(f"{node}.outColor", f"{sg}.surfaceShader", force=True)
    for key, value in values.items():
        set_value(node, key, value)
    from . import rig
    rig.push_rig_to(node)                # the rig, and the display LUT
    if assign_to:
        cmds.sets(assign_to, edit=True, forceElement=sg)
    return node


def set_value(node: str, key: str, value) -> None:
    if key in TOKEN_ATTRS:
        cmds.setAttr(f"{node}.{key}", float(TOKEN_ATTRS[key].index(value)))
    elif key in TEXTURE_INPUTS:
        _set_texture(node, key, value)
    elif key in ("normalConvention",):
        cmds.setAttr(f"{node}.normalFlipGreen", 1.0 if value == "directx" else 0.0)
    elif not cmds.attributeQuery(key, node=node, exists=True):
        _store_extra(node, key, value)   # contract inputs the viewport doesn't need
    elif isinstance(value, (tuple, list)):
        cmds.setAttr(f"{node}.{key}", *value)          # a float compound, made by GLSLShader or by us
    else:
        cmds.setAttr(f"{node}.{key}", value)


def _set_texture(node, key, path):
    _wire_texture(node, key, path)
    cmds.setAttr(f"{node}.{USE_FLAGS[key]}", 1.0 if path else 0.0)


def ensure_display_lut(node: str) -> None:
    """Feed the shader Unreal's measured display LUT (parity.shading.display)."""
    if cmds.attributeQuery("displayLutTexture", node=node, exists=True):
        _wire_texture(node, "displayLutTexture", DISPLAY_LUT_PATH)


def _wire_texture(node, key, path):
    """A texture uniform: a string attribute holding the file path where
    ensure_uniform_attrs made it, or, under the OpenGL core profile, a colour
    attribute GLSLShader samples from a connected file node."""
    attr = f"{node}.{key}"
    if cmds.getAttr(attr, type=True) == "string":
        cmds.setAttr(attr, path or "", type="string")
    else:
        files = [s for s in cmds.listConnections(attr, source=True, destination=False) or []
                 if cmds.nodeType(s) == "file"]
        if path and not files:
            files = [cmds.shadingNode("file", asTexture=True, name=f"{node}_{key}")]
            cmds.connectAttr(f"{files[0]}.outColor", attr, force=True)
        for f in files:
            # the shader decodes sRGB itself, so the file node passes the texels through
            cmds.setAttr(f"{f}.ignoreColorSpaceFileRules", True)
            cmds.setAttr(f"{f}.colorSpace", "Raw", type="string")
            cmds.setAttr(f"{f}.fileTextureName", path or "", type="string")


def _store_extra(node, key, value):
    attr = f"parity_{key}"
    if not cmds.attributeQuery(attr, node=node, exists=True):
        cmds.addAttr(node, longName=attr, dataType="string")
    cmds.setAttr(f"{node}.{attr}", repr(value), type="string")


def _texture_path(node, key) -> str:
    if cmds.getAttr(f"{node}.{USE_FLAGS[key]}") < 0.5:
        return ""
    src = cmds.listConnections(f"{node}.{key}", source=True, destination=False) or []
    for s in src:
        if cmds.nodeType(s) == "file":
            return cmds.getAttr(f"{s}.fileTextureName") or ""
    return cmds.getAttr(f"{node}.{key}") or ""


def read_material(node: str, texture_root: str | None = None) -> ParityMaterial:
    """GLSLShader -> USD material contract. Texture paths are made relative to
    texture_root (normally the directory of the USD file being written)."""
    import ast
    values = {}
    for spec in MATERIAL_INPUTS:
        key = spec.name
        if key in TOKEN_ATTRS:
            values[key] = TOKEN_ATTRS[key][int(round(cmds.getAttr(f"{node}.{key}")))]
        elif key in TEXTURE_INPUTS:
            path = _texture_path(node, key)
            if path:
                if texture_root:
                    try:
                        path = os.path.relpath(path, texture_root)
                    except ValueError:      # another drive (Windows): no relative path exists
                        path = os.path.abspath(path)
                    path = path.replace(os.sep, "/")
                values[key] = path
        elif key == "normalConvention":
            values[key] = "directx" if cmds.getAttr(f"{node}.normalFlipGreen") > 0.5 else "opengl"
        elif cmds.attributeQuery(key, node=node, exists=True):
            v = cmds.getAttr(f"{node}.{key}")
            values[key] = tuple(float(c) for c in v[0]) if isinstance(v, list) else float(v)
        elif cmds.attributeQuery(f"parity_{key}", node=node, exists=True):
            values[key] = ast.literal_eval(cmds.getAttr(f"{node}.parity_{key}"))
    return ParityMaterial(node.split(":")[-1], values)


def material_for_mesh(shape: str) -> str | None:
    """The Parity material assigned to a mesh shape (first shading group)."""
    for sg in cmds.listConnections(shape, type="shadingEngine") or []:
        for shader in cmds.listConnections(f"{sg}.surfaceShader", source=True) or []:
            if is_parity_material(shader):
                return shader
    return None


def all_materials() -> list[str]:
    return [n for n in cmds.ls(type="GLSLShader") or [] if is_parity_material(n)]
