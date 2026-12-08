"""The shared lighting rig, stored as UsdLux lights.

  DistantLight with parity:sun = true   -> sun direction, colour, intensity
  DomeLight with parity:skyColor/groundColor/exposure -> hemisphere ambient

The Maya viewport shader, Unreal's MPC_ParityLighting and the reference
renderer are all driven from these values, so every view is lit the same.
"""
from __future__ import annotations

import math
import os
import re

from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux

from .schema import (
    EXPOSURE_ATTR,
    GROUND_COLOR_ATTR,
    PROVENANCE_KEY,
    SKY_COLOR_ATTR,
    SUN_ATTR,
    LightingRig,
)


def _toward_light(prim: Usd.Prim, time) -> tuple[float, float, float]:
    """A DistantLight emits along its local -Z, so +Z (the third matrix row)
    points towards the light."""
    m = UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(time)
    v = Gf.Vec3d(m[2][0], m[2][1], m[2][2]).GetNormalized()
    return (v[0], v[1], v[2])


def _illuminance(prim: Usd.Prim) -> float:
    light = UsdLux.LightAPI(prim)
    return float(light.GetIntensityAttr().Get() or 0.0) * 2.0 ** float(light.GetExposureAttr().Get() or 0.0)


def find_sun(stage: Usd.Stage, flagged_only: bool = False) -> Usd.Prim | None:
    """The rig's sun: the DistantLight flagged parity:sun, else (unless
    flagged_only) the brightest DistantLight, the key light (the first of
    equals)."""
    suns = [p for p in stage.Traverse() if p.IsA(UsdLux.DistantLight)]
    flagged = [p for p in suns if p.GetAttribute(SUN_ATTR).Get()]
    if flagged or flagged_only:
        return (flagged or [None])[0]
    return max(suns, key=_illuminance, default=None)


def flag_sun(stage: Usd.Stage) -> Usd.Prim | None:
    """Make the rig's sun explicit (parity:sun) when no light is flagged, so
    every tool downstream picks the same one. Returns it."""
    sun = find_sun(stage)
    if sun is not None and not sun.GetAttribute(SUN_ATTR).Get():
        sun.CreateAttribute(SUN_ATTR, Sdf.ValueTypeNames.Bool, custom=True).Set(True)
    return sun


def rig_prims(stage: Usd.Stage) -> list[Usd.Prim]:
    """The lights the rig is read from: the sun (find_sun) and the dome lights.
    Unreal's USD importer makes lights of them too, which the rig's own
    Parity_Sun and Parity_Sky stand for."""
    sun = find_sun(stage)
    return ([sun] if sun is not None else []) + [p for p in stage.Traverse() if p.IsA(UsdLux.DomeLight)]


def read_rig(stage: Usd.Stage, time=Usd.TimeCode.Default()) -> LightingRig:
    rig = LightingRig()
    sun = find_sun(stage)
    if sun is not None:
        light = UsdLux.DistantLight(sun)
        rig.sun_direction = _toward_light(sun, time)
        rig.sun_color = tuple(light.GetColorAttr().Get(time) or (1, 1, 1))
        rig.sun_intensity = float(light.GetIntensityAttr().Get(time)) * 2.0 ** float(
            light.GetExposureAttr().Get(time) or 0.0)
        rig.sun_angle = float(light.GetAngleAttr().Get(time))
    for p in stage.Traverse():
        if p.IsA(UsdLux.DomeLight):
            for attr, key in ((SKY_COLOR_ATTR, "sky_color"), (GROUND_COLOR_ATTR, "ground_color")):
                a = p.GetAttribute(attr)
                if a and a.HasAuthoredValue():
                    setattr(rig, key, tuple(a.Get(time)))
            a = p.GetAttribute(EXPOSURE_ATTR)
            if a and a.HasAuthoredValue():
                rig.exposure = float(a.Get(time))
            break
    return rig


def author_rig(stage: Usd.Stage, rig: LightingRig, root: str = "/World/Lighting") -> None:
    """Write a rig: the sun is aimed by rotating its -Z axis away from sun_direction."""
    UsdGeom.Xform.Define(stage, root)
    sun = UsdLux.DistantLight.Define(stage, f"{root}/Sun")
    sun.CreateIntensityAttr(rig.sun_intensity)
    sun.CreateColorAttr(Gf.Vec3f(*rig.sun_color))
    sun.CreateAngleAttr(float(rig.sun_angle))
    sun.GetPrim().CreateAttribute(SUN_ATTR, Sdf.ValueTypeNames.Bool, custom=True).Set(True)
    to_light = Gf.Vec3d(*rig.sun_direction).GetNormalized()
    rot = Gf.Rotation(Gf.Vec3d(0, 0, 1), to_light)
    UsdGeom.Xformable(sun).AddOrientOp().Set(Gf.Quatf(rot.GetQuat()))

    dome = UsdLux.DomeLight.Define(stage, f"{root}/Sky")
    dome.CreateIntensityAttr(1.0)
    prim = dome.GetPrim()
    prim.CreateAttribute(SKY_COLOR_ATTR, Sdf.ValueTypeNames.Color3f, custom=True).Set(Gf.Vec3f(*rig.sky_color))
    prim.CreateAttribute(GROUND_COLOR_ATTR, Sdf.ValueTypeNames.Color3f, custom=True).Set(Gf.Vec3f(*rig.ground_color))
    prim.CreateAttribute(EXPOSURE_ATTR, Sdf.ValueTypeNames.Float, custom=True).Set(float(rig.exposure))


# ------------------------------------------------------------------ light units
# What a light means differs between exporters even when both write UsdLux.
# Parity reads every light the way Unreal's USD importer does: a distant
# light's intensity * 2^exposure is its illuminance (the directional light's
# lux, the rig's sun intensity), and an area-type light's is its radiance,
# so Unreal's power is radiance * pi * area. Files are brought into that one
# form: normalize is folded into the intensity, and exporter conventions are
# undone (blender_exporter_lights).
BLENDER_SUN_SCALE = 4.0      # Blender's USD exporter writes a sun's Strength / 4 (it says: to match Karma)
UNREAL_WHITE_K = 6500.0      # Unreal's colour temperature white point: 6500 K is no tint


def is_area_light(prim: Usd.Prim) -> bool:
    """Lights whose intensity is a radiance over an emitting area."""
    return any(prim.IsA(t) for t in (UsdLux.SphereLight, UsdLux.RectLight, UsdLux.DiskLight, UsdLux.CylinderLight))


def emitting_area(prim: Usd.Prim, time=None) -> float | None:
    """The world-space area (stage units squared) UsdLux divides a normalized
    light's emission by; None for lights without one (distant, dome)."""
    time = Usd.TimeCode.Default() if time is None else time
    m = UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(time)
    sx, sy, sz = (Gf.Vec3d(m[i][0], m[i][1], m[i][2]).GetLength() for i in range(3))
    if prim.IsA(UsdLux.SphereLight):
        r = UsdLux.SphereLight(prim).GetRadiusAttr().Get(time)
        return 4.0 * math.pi * r * r * (sx * sy + sy * sz + sz * sx) / 3.0
    if prim.IsA(UsdLux.RectLight):
        light = UsdLux.RectLight(prim)
        return light.GetWidthAttr().Get(time) * light.GetHeightAttr().Get(time) * sx * sy
    if prim.IsA(UsdLux.DiskLight):
        r = UsdLux.DiskLight(prim).GetRadiusAttr().Get(time)
        return math.pi * r * r * sx * sy
    if prim.IsA(UsdLux.CylinderLight):          # along X; the end caps don't emit
        light = UsdLux.CylinderLight(prim)
        return 2.0 * math.pi * light.GetRadiusAttr().Get(time) * light.GetLengthAttr().Get(time) * sx * (sy + sz) / 2
    return None


def _size_attrs(prim: Usd.Prim) -> list:
    return [a for a in (prim.GetAttribute(f"inputs:{n}") for n in ("radius", "width", "height", "length")) if a]


def _scale_attr(attr, k: float, fallback: bool = False) -> None:
    """Multiply an attribute's samples and default by k; fallback: also an
    unauthored attribute (its schema fallback, authored scaled)."""
    times = attr.GetTimeSamples()
    for t in times:
        attr.Set(attr.Get(t) * k, t)
    if (attr.HasAuthoredValue() or fallback) and not times and attr.Get() is not None:
        attr.Set(attr.Get() * k)


def _rescale_by_area(prim: Usd.Prim, mpu: float, power: int) -> bool:
    """intensity * (area in m²)^power at every sample (sizes may be animated);
    False for a zero-size light."""
    intensity = UsdLux.LightAPI(prim).GetIntensityAttr()
    times = sorted(set(intensity.GetTimeSamples()).union(*(a.GetTimeSamples() for a in _size_attrs(prim))))
    codes = [Usd.TimeCode(t) for t in times] or [Usd.TimeCode.Default()]
    areas = [emitting_area(prim, t) for t in codes]
    if not all(areas):
        return False
    values = [intensity.Get(t) * (a * mpu * mpu) ** power for t, a in zip(codes, areas)]
    if times:
        intensity.Clear()
        for t, v in zip(codes, values):
            intensity.Set(v, t)
    else:
        intensity.Set(values[0])
    return True


def denormalize_lights(stage: Usd.Stage) -> list[str]:
    """Fold inputs:normalize into the intensity (then normalize = false): an
    area-type light's intensity becomes its radiance, intensity / area in m².
    It emits the same, but no longer depends on whether a reader applies
    normalize (Unreal versions differ) or on the stage's units (a rebase
    changes the area's numbers). Distant lights only lose the flag: their
    intensity is illuminance. Returns the paths changed."""
    mpu = UsdGeom.GetStageMetersPerUnit(stage)
    changed = []
    for prim in stage.Traverse():
        if not prim.HasAPI(UsdLux.LightAPI):
            continue
        light = UsdLux.LightAPI(prim)
        flag = light.GetNormalizeAttr()
        if not flag or not flag.Get():
            continue
        if is_area_light(prim) and not _rescale_by_area(prim, mpu, -1):
            continue                                # a zero-size light: nothing to divide by
        flag.Set(False)
        changed.append(str(prim.GetPath()))
    return changed


def exporter_of(layer: Sdf.Layer) -> tuple[str, tuple[int, ...]] | None:
    """(exporter, version) from what the exporter stamps on the layer; a
    Parity export (in Parity's conventions already) is ("parity", ())."""
    if PROVENANCE_KEY in (layer.customLayerData or {}):
        return "parity", ()
    m = re.match(r"Blender v(\d+)\.(\d+)", layer.documentation or "")
    if m:
        return "blender", (int(m.group(1)), int(m.group(2)))
    return None


def blender_exporter_lights(stage: Usd.Stage) -> list[str]:
    """Undo Blender's USD exporter conventions (4.5 and 5.x, checked): it
    writes a sun's Strength / 4 and half its angle. Parity keeps Strength (the
    rig's sun intensity and Unreal's lux) and the full angle. Its other lights
    are UsdLux already (power / pi, normalized). Returns the paths changed."""
    changed = []
    for prim in stage.Traverse():
        if prim.IsA(UsdLux.DistantLight):
            light = UsdLux.DistantLight(prim)
            _scale_attr(light.GetIntensityAttr(), BLENDER_SUN_SCALE)
            if light.GetAngleAttr().HasAuthoredValue():
                _scale_attr(light.GetAngleAttr(), 2.0)
            changed.append(str(prim.GetPath()))
    return changed


def to_blender_importer(stage: Usd.Stage, blender_convention: bool = False) -> list[str]:
    """Put lights in the form Blender's USD importer reads (it takes every
    light as Blender's exporter writes it: power / pi whatever normalize says,
    a sun's Strength / 4 at half its angle), so it recovers the light the file
    means: area lights with normalize off get it back on (intensity * area in
    m²), suns get Blender's convention unless the file has it already
    (blender_convention: straight from Blender's exporter). Returns the paths
    changed."""
    mpu = UsdGeom.GetStageMetersPerUnit(stage)
    changed = []
    for prim in stage.Traverse():
        if prim.IsA(UsdLux.DistantLight) and not blender_convention:
            light = UsdLux.DistantLight(prim)
            _scale_attr(light.GetIntensityAttr(), 1.0 / BLENDER_SUN_SCALE, fallback=True)
            _scale_attr(light.GetAngleAttr(), 0.5, fallback=True)
            changed.append(str(prim.GetPath()))
        elif is_area_light(prim) and not UsdLux.LightAPI(prim).GetNormalizeAttr().Get():
            if _rescale_by_area(prim, mpu, 1):
                UsdLux.LightAPI(prim).GetNormalizeAttr().Set(True)
                changed.append(str(prim.GetPath()))
    return changed


def light_values(prim: Usd.Prim, time, meters_per_unit: float) -> dict:
    """What Unreal's light gets from a UsdLux light, in a form that doesn't
    depend on how the file wrote it: intensity with exposure and normalize
    folded in, linear colour, a colour temperature only when it tints, sizes
    in cm, cone angles."""
    light = UsdLux.LightAPI(prim)
    intensity = float(light.GetIntensityAttr().Get(time) or 0.0) * 2.0 ** float(light.GetExposureAttr().Get(time) or 0)
    area_light = is_area_light(prim)
    if area_light and light.GetNormalizeAttr().Get(time):
        area = emitting_area(prim, time)
        if area:
            intensity /= area * meters_per_unit * meters_per_unit
    out: dict = {"intensity": intensity, "color": [float(c) for c in (light.GetColorAttr().Get(time) or (1, 1, 1))]}
    if light.GetEnableColorTemperatureAttr().Get(time):
        kelvin = float(light.GetColorTemperatureAttr().Get(time) or UNREAL_WHITE_K)
        if abs(kelvin - UNREAL_WHITE_K) > 1e-3:
            out["temperature"] = kelvin
    for name in ("diffuse", "specular"):
        a = prim.GetAttribute(f"inputs:{name}")
        if a and a.HasAuthoredValue() and abs(float(a.Get(time)) - 1.0) > 1e-6:
            out[name] = float(a.Get(time))
    cm = meters_per_unit * 100.0
    for name in ("radius", "width", "height", "length"):
        if area_light:
            a = prim.GetAttribute(f"inputs:{name}")
            if a and a.IsDefined() and a.Get(time) is not None:
                out[f"{name}_cm"] = float(a.Get(time)) * cm
    if prim.IsA(UsdLux.DistantLight):
        out["angle"] = float(UsdLux.DistantLight(prim).GetAngleAttr().Get(time))
    if prim.HasAPI(UsdLux.ShapingAPI):
        shaping = UsdLux.ShapingAPI(prim)
        out["cone_angle"] = float(shaping.GetShapingConeAngleAttr().Get(time))
        out["cone_softness"] = float(shaping.GetShapingConeSoftnessAttr().Get(time) or 0.0)
    for name in ("inputs:texture:file",):
        a = prim.GetAttribute(name)
        if a and a.HasAuthoredValue() and a.Get(time) and a.Get(time).path:
            out["texture"] = os.path.basename(a.Get(time).path)
    return out
