"""Parity materials in Maya.

A Parity material is a GLSLShader node running parity_viewport.ogsfx. Its
attributes are the shader's uniforms, which are named exactly like the USD
material contract, so reading a material back is a straight copy, and what the
artist sees in Viewport 2.0 is the same shading code Unreal runs.
"""
from __future__ import annotations

import os

from maya import cmds

from parity.materials import ParityMaterial
from parity.schema import MATERIAL_INPUTS

from . import SHADER_PATH

PARITY_TAG = "parityMaterial"            # bool attr marking our GLSLShader nodes
TEXTURE_INPUTS = ("baseColorTexture", "ormTexture", "normalTexture", "emissiveTexture")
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


def create_material(name: str = "MI_Parity", assign_to=None, **values) -> str:
    """Create a Parity material (and its shading group) and optionally assign it."""
    _ensure_plugins()
    if not os.path.isfile(SHADER_PATH):
        raise RuntimeError(f"Parity shader not built: {SHADER_PATH} (run shaders/build_shaders.py)")
    node = cmds.shadingNode("GLSLShader", asShader=True, name=name)
    cmds.setAttr(f"{node}.shader", SHADER_PATH, type="string")
    cmds.addAttr(node, longName=PARITY_TAG, attributeType="bool", defaultValue=True)
    sg = cmds.sets(renderable=True, noSurfaceShader=True, empty=True, name=f"{node}SG")
    cmds.connectAttr(f"{node}.outColor", f"{sg}.surfaceShader", force=True)
    for key, value in values.items():
        set_value(node, key, value)
    from . import rig
    rig.push_rig_to(node)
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
        cmds.setAttr(f"{node}.{key}", *value, type="double3" if len(value) == 3 else "double2")
    else:
        cmds.setAttr(f"{node}.{key}", value)


def _set_texture(node, key, path):
    """GLSLShader texture uniforms are string attributes holding a file path
    (or connected from a file node)."""
    cmds.setAttr(f"{node}.{key}", path or "", type="string")
    cmds.setAttr(f"{node}.{USE_FLAGS[key]}", 1.0 if path else 0.0)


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
                    path = os.path.relpath(path, texture_root).replace(os.sep, "/")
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
