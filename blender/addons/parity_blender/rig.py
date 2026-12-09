"""The shared lighting rig in Blender.

A Sun light with light.parity.is_sun is the sun; its Parity properties hold the
hemisphere ambient and exposure (Maya keeps the same values as extra
attributes on its directional light). The Parity render engine draws with the
rig, and the exporter hands it to parity.publish, which writes it to USD in
project space for Unreal's MPC_ParityLighting and directional light.

Blender's sun Strength is used directly as the rig's sun intensity, so a value
typed in Blender, in Maya and in USD means the same thing.
"""
from __future__ import annotations

import math

import bpy
from mathutils import Vector

from parity.rebase import Rebase
from parity.schema import LightingRig

SUN_NAME = "parity_sun"


def blender_mpu(scene) -> float:
    """Metres per Blender unit (Scene > Units > Unit Scale)."""
    return float(scene.unit_settings.scale_length or 1.0)


def find_sun(scene=None):
    scene = scene or bpy.context.scene
    suns = [o for o in scene.objects if o.type == "LIGHT" and o.data.type == "SUN"]
    flagged = [o for o in suns if o.data.parity.is_sun]
    return (flagged or [None])[0]


def default_rig_blender() -> LightingRig:
    """The schema default rig, with its (Y-up) sun direction in Blender's Z-up world."""
    rig = LightingRig()
    rig.sun_direction = tuple(Rebase("Y", 1.0, "Z", 1.0).direction(rig.sun_direction))
    return rig


def read_rig(scene=None) -> LightingRig:
    """The rig in Blender world space."""
    scene = scene or bpy.context.scene
    obj = find_sun(scene)
    if obj is None:
        rig = default_rig_blender()
    else:
        rig = LightingRig()
        z = obj.matrix_world.to_3x3() @ Vector((0.0, 0.0, 1.0))   # a sun shines down -Z: +Z points at it
        z.normalize()
        rig.sun_direction = (z.x, z.y, z.z)
        rig.sun_color = tuple(float(c) for c in obj.data.color)
        rig.sun_intensity = float(obj.data.energy)
        rig.sun_angle = math.degrees(obj.data.angle)
        p = obj.data.parity
        rig.sky_color = tuple(float(c) for c in p.skyColor)
        rig.ground_color = tuple(float(c) for c in p.groundColor)
        rig.exposure = float(p.exposure)
    return rig


def aim(obj, direction_world) -> None:
    """Rotate a light so its world +Z points along direction_world (it shines
    the other way), whatever it is parented to. The parent's matrix_world must
    be current (view_layer.update() after moving or reparenting things)."""
    q = Vector((0.0, 0.0, 1.0)).rotation_difference(Vector(direction_world).normalized())
    if obj.parent is not None:
        parent = (obj.parent.matrix_world @ obj.matrix_parent_inverse).to_3x3().normalized().to_quaternion()
        q = parent.inverted() @ q
    obj.rotation_mode = "QUATERNION"
    obj.rotation_quaternion = q
    obj.rotation_mode = "XYZ"


def create_rig(scene=None, rig: LightingRig | None = None, set_color_management: bool = True):
    """Create (or update) the Parity sun. rig is in Blender world space."""
    scene = scene or bpy.context.scene
    rig = rig or default_rig_blender()
    obj = find_sun(scene)
    if obj is None:
        light = bpy.data.lights.new(SUN_NAME, "SUN")
        obj = bpy.data.objects.new(SUN_NAME, light)
        scene.collection.objects.link(obj)
    apply_rig(obj, rig)
    if set_color_management:
        setup_color_management(scene)
    return obj


def apply_rig(obj, rig: LightingRig) -> None:
    light = obj.data
    light.parity.is_sun = True
    light.color = rig.sun_color
    light.energy = rig.sun_intensity
    light.angle = math.radians(rig.sun_angle)
    light.parity.skyColor = rig.sky_color
    light.parity.groundColor = rig.ground_color
    light.parity.exposure = rig.exposure
    aim(obj, rig.sun_direction)


def setup_color_management(scene) -> list[str]:
    """The Parity shader applies the exposure and Unreal's display transform
    itself (like the Maya viewport), so Blender's view transform must only apply the sRGB encoding:
    view 'Standard', no look, no exposure/gamma. This is the Blender equivalent
    of Maya's 'Raw' colour management for the OGSFX shader."""
    vs = scene.view_settings
    changed = []
    for attr, value in (("view_transform", "Standard"), ("look", "None"), ("exposure", 0.0), ("gamma", 1.0)):
        try:
            if getattr(vs, attr) != value:
                setattr(vs, attr, value)
                changed.append(attr)
        except TypeError:
            pass
    if scene.display_settings.display_device != "sRGB":
        try:
            scene.display_settings.display_device = "sRGB"
            changed.append("display_device")
        except TypeError:
            pass
    return changed


def color_management_ok(scene) -> bool:
    vs = scene.view_settings
    return vs.view_transform == "Standard" and vs.look in ("None", "") and abs(vs.exposure) < 1e-6 \
        and abs(vs.gamma - 1.0) < 1e-6
