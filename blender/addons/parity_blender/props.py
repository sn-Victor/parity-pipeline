"""Blender properties for the Parity contract, generated from parity.schema.

Property identifiers are the contract names (baseColor, ormTexture,
lodGroup...), so reading a Blender material or object back into USD is a copy,
as it is for Maya's GLSLShader attributes. Adding an input to the schema adds
it here too.
"""
from __future__ import annotations

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty,
                       IntProperty, PointerProperty, StringProperty)
from pxr import Sdf

from parity.schema import GAME_ATTRS, GAME_TOKEN_CHOICES, MATERIAL_INPUTS, TOKEN_CHOICES, LightingRig


def _items(choices):
    return [(c, c, "") for c in choices]


def _bounds(**kw) -> dict:
    """bpy.props rejects None for min/max: only pass the bounds that are set."""
    return {k: v for k, v in kw.items() if v is not None}


def _on_material_change(self, context):
    mat = self.id_data
    if getattr(mat, "parity", None) is not None and mat.parity.enabled and mat.parity.sync_preview:
        from . import materials
        try:
            materials.sync_preview(mat)
        except Exception as exc:  # noqa: BLE001  never break the UI over a preview
            print(f"[Parity] preview sync for {mat.name} failed: {exc}")


def material_annotations() -> dict:
    ann = {
        "enabled": BoolProperty(name="Parity Material", default=False, update=_on_material_change,
                                description="Export this material as the Parity contract (1:1 in Unreal)"),
        "sync_preview": BoolProperty(name="Sync EEVEE/Cycles Preview", default=True,
                                     description="Keep a Principled BSDF in step with the contract, so the "
                                                 "material also looks right outside the Parity engine"),
    }
    for spec in MATERIAL_INPUTS:
        name, t, kw = spec.name, spec.type, {"name": spec.name, "description": spec.doc,
                                             "update": _on_material_change}
        if name in TOKEN_CHOICES:
            ann[name] = EnumProperty(items=_items(TOKEN_CHOICES[name]), default=spec.default, **kw)
        elif t == Sdf.ValueTypeNames.Color3f:
            ann[name] = FloatVectorProperty(subtype="COLOR", size=3, default=spec.default,
                                            **_bounds(min=spec.lo, max=spec.hi), **kw)   # COLOR = linear
        elif t == Sdf.ValueTypeNames.Asset:
            ann[name] = PointerProperty(type=bpy.types.Image, **kw)
        elif t == Sdf.ValueTypeNames.Float:
            soft = min(spec.hi, 100.0) if spec.hi is not None else None
            ann[name] = FloatProperty(default=spec.default, **_bounds(min=spec.lo, max=spec.hi, soft_max=soft),
                                      **kw)
        elif t == Sdf.ValueTypeNames.Float2:
            ann[name] = FloatVectorProperty(size=2, default=spec.default, **_bounds(min=spec.lo, max=spec.hi),
                                            **kw)
        elif t == Sdf.ValueTypeNames.String:
            ann[name] = StringProperty(default=spec.default, **kw)
        else:
            raise TypeError(f"no Blender property type for contract input {name} ({t})")
    return ann


ParityMaterialProps = type("ParityMaterialProps", (bpy.types.PropertyGroup,),
                           {"__annotations__": material_annotations()})


# --------------------------------------------------------------------- game data
class ParityBlueprintOverride(bpy.types.PropertyGroup):
    """One game:bp:<Property> value (an Instance Editable Blueprint variable)."""
    name: StringProperty(name="Property", description="Blueprint variable name, e.g. OpenAngle")
    kind: EnumProperty(name="Type", items=[("FLOAT", "Float", ""), ("INT", "Int", ""), ("BOOL", "Bool", ""),
                                           ("STRING", "String", ""), ("VECTOR", "Vector", "")], default="FLOAT")
    float_value: FloatProperty(name="Value")
    int_value: IntProperty(name="Value")
    bool_value: BoolProperty(name="Value")
    string_value: StringProperty(name="Value")
    vector_value: FloatVectorProperty(name="Value", size=3)

    VALUE_PROPS = {"FLOAT": "float_value", "INT": "int_value", "BOOL": "bool_value", "STRING": "string_value",
                   "VECTOR": "vector_value"}

    def value(self):
        v = getattr(self, self.VALUE_PROPS[self.kind])
        return tuple(v) if self.kind == "VECTOR" else v

    def set_value(self, value) -> None:
        if isinstance(value, bool):
            self.kind, self.bool_value = "BOOL", value
        elif isinstance(value, int):
            self.kind, self.int_value = "INT", value
        elif isinstance(value, float):
            self.kind, self.float_value = "FLOAT", value
        elif isinstance(value, str):
            self.kind, self.string_value = "STRING", value
        else:
            self.kind, self.vector_value = "VECTOR", tuple(value)


def game_prop_name(usd_name: str) -> str:
    return usd_name.split(":", 1)[1]


def game_annotations() -> dict:
    ann = {}
    for spec in GAME_ATTRS:
        name, kw = game_prop_name(spec.name), {"name": game_prop_name(spec.name), "description": spec.doc}
        if spec.name in GAME_TOKEN_CHOICES:
            ann[name] = EnumProperty(items=_items(GAME_TOKEN_CHOICES[spec.name]), default=spec.default, **kw)
        elif spec.type == Sdf.ValueTypeNames.Bool:
            ann[name] = BoolProperty(default=spec.default, **kw)
        elif spec.type == Sdf.ValueTypeNames.Float:
            ann[name] = FloatProperty(default=spec.default, min=0.0, **kw)
        elif spec.type == Sdf.ValueTypeNames.StringArray:
            ann[name] = StringProperty(default="", **{**kw, "description": spec.doc + " (comma separated)"})
        else:
            ann[name] = StringProperty(default=spec.default, **kw)
    ann["bp_overrides"] = CollectionProperty(type=ParityBlueprintOverride, name="Blueprint Overrides")
    ann["bp_index"] = IntProperty(default=0)
    return ann


ParityGameData = type("ParityGameData", (bpy.types.PropertyGroup,), {"__annotations__": game_annotations()})


# ------------------------------------------------------------------ rig and shot
_RIG = LightingRig()


class ParityLightProps(bpy.types.PropertyGroup):
    is_sun: BoolProperty(name="Parity Sun", default=False,
                         description="This Sun light is the shared rig (viewport, look-dev and Unreal)")
    skyColor: FloatVectorProperty(name="Sky Color", subtype="COLOR", size=3, default=_RIG.sky_color, min=0.0)
    groundColor: FloatVectorProperty(name="Ground Color", subtype="COLOR", size=3, default=_RIG.ground_color,
                                     min=0.0)
    exposure: FloatProperty(name="Exposure (EV)", default=_RIG.exposure, soft_min=-10, soft_max=10)


def _camera_poll(self, obj):
    return obj.type == "CAMERA"


class ParitySceneProps(bpy.types.PropertyGroup):
    shot: StringProperty(name="Shot", description="Shot name written to customLayerData (default: file name)")
    sequence: StringProperty(name="Sequence")
    camera: PointerProperty(name="Shot Camera", type=bpy.types.Object, poll=_camera_poll,
                            description="The camera Unreal's Level Sequence cuts to (default: scene camera)")
    export_path: StringProperty(name="Export Path", subtype="FILE_PATH", default="//export.usda")
    selection_only: BoolProperty(name="Selection Only", default=False)


CLASSES = (ParityMaterialProps, ParityBlueprintOverride, ParityGameData, ParityLightProps, ParitySceneProps)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Material.parity = PointerProperty(type=ParityMaterialProps)
    bpy.types.Object.parity_game = PointerProperty(type=ParityGameData)
    bpy.types.Light.parity = PointerProperty(type=ParityLightProps)
    bpy.types.Scene.parity = PointerProperty(type=ParitySceneProps)


def unregister():
    for owner, attr in ((bpy.types.Scene, "parity"), (bpy.types.Light, "parity"),
                        (bpy.types.Object, "parity_game"), (bpy.types.Material, "parity")):
        if hasattr(owner, attr):
            delattr(owner, attr)
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
