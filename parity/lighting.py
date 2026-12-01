"""The shared lighting rig, stored as UsdLux lights.

  DistantLight with parity:sun = true   -> sun direction, colour, intensity
  DomeLight with parity:skyColor/groundColor/exposure -> hemisphere ambient

The Maya viewport shader, Unreal's MPC_ParityLighting and the reference
renderer are all driven from these values, so every view is lit the same.
"""
from __future__ import annotations

from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux

from .schema import EXPOSURE_ATTR, GROUND_COLOR_ATTR, SKY_COLOR_ATTR, SUN_ATTR, LightingRig


def _toward_light(prim: Usd.Prim, time) -> tuple[float, float, float]:
    """A DistantLight emits along its local -Z, so +Z (the third matrix row)
    points towards the light."""
    m = UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(time)
    v = Gf.Vec3d(m[2][0], m[2][1], m[2][2]).GetNormalized()
    return (v[0], v[1], v[2])


def find_sun(stage: Usd.Stage, flagged_only: bool = False) -> Usd.Prim | None:
    """The rig's sun: the DistantLight flagged parity:sun, else (unless
    flagged_only) the first DistantLight."""
    suns = [p for p in stage.Traverse() if p.IsA(UsdLux.DistantLight)]
    flagged = [p for p in suns if p.GetAttribute(SUN_ATTR).Get()]
    return (flagged or ([] if flagged_only else suns) or [None])[0]


def read_rig(stage: Usd.Stage, time=Usd.TimeCode.Default()) -> LightingRig:
    rig = LightingRig()
    sun = find_sun(stage)
    if sun is not None:
        light = UsdLux.DistantLight(sun)
        rig.sun_direction = _toward_light(sun, time)
        rig.sun_color = tuple(light.GetColorAttr().Get(time) or (1, 1, 1))
        rig.sun_intensity = float(light.GetIntensityAttr().Get(time)) * 2.0 ** float(
            light.GetExposureAttr().Get(time) or 0.0)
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
