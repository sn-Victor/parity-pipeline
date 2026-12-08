"""The shared lighting rig in Unreal: MPC_ParityLighting (drives the stylized
master), a directional light (drives the lit master) and manual exposure."""
from __future__ import annotations

import math

import unreal
from pxr import Usd, UsdGeom

from parity.config import ProjectConfig
from parity.convert import convert_direction
from parity.lighting import read_rig

from .compat import EAL, MATERIAL_LIBRARY, actor_subsystem, linear_color, log, set_props

SUN_LABEL = "Parity_Sun"
PPV_LABEL = "Parity_Exposure"


def _world():
    return unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()


def _find_or_spawn(cls, label):
    for a in actor_subsystem().get_all_level_actors():
        if isinstance(a, cls) and a.get_actor_label() == label:
            return a
    a = actor_subsystem().spawn_actor_from_class(cls, unreal.Vector(0, 0, 0))
    a.set_actor_label(label)
    return a


def sun_rotation(to_light) -> unreal.Rotator:
    """A directional light shines along its +X: point it away from the light
    (to_light is the direction towards the sun, Unreal world space)."""
    fx, fy, fz = (-c for c in to_light)
    return unreal.Rotator(roll=0.0, pitch=math.degrees(math.asin(max(-1.0, min(1.0, fz)))),
                          yaw=math.degrees(math.atan2(fy, fx)))


def set_mpc_values(mpc, rig, to_light) -> None:
    """The rig's values on the level's instance of the collection (what the
    stylized master reads while the level runs)."""
    for name, v in {"SunDirection": to_light, "SunColor": rig.sun_color,
                    "SkyColor": rig.sky_color, "GroundColor": rig.ground_color}.items():
        MATERIAL_LIBRARY.set_vector_parameter_value(_world(), mpc, name, linear_color(v))
    MATERIAL_LIBRARY.set_scalar_parameter_value(_world(), mpc, "SunIntensity", rig.sun_intensity)


def apply_rig(stage: Usd.Stage, cfg: ProjectConfig | None = None) -> dict:
    cfg = cfg or ProjectConfig()
    rig = read_rig(stage)
    up = UsdGeom.GetStageUpAxis(stage)
    to_light = convert_direction(rig.sun_direction, up)  # Unreal world space

    mpc = EAL.load_asset(cfg.lighting_mpc)
    if mpc:
        values = {"SunDirection": to_light, "SunColor": rig.sun_color,
                  "SkyColor": rig.sky_color, "GroundColor": rig.ground_color}
        vectors = mpc.get_editor_property("vector_parameters")
        for p in vectors:
            name = str(p.get_editor_property("parameter_name"))
            if name in values:
                p.set_editor_property("default_value", linear_color(values[name]))
        scalars = mpc.get_editor_property("scalar_parameters")
        for p in scalars:
            if str(p.get_editor_property("parameter_name")) == "SunIntensity":
                p.set_editor_property("default_value", rig.sun_intensity)
        set_props(mpc, vector_parameters=vectors, scalar_parameters=scalars)
        EAL.save_loaded_asset(mpc)
        set_mpc_values(mpc, rig, to_light)

    sun = _find_or_spawn(unreal.DirectionalLight, SUN_LABEL)
    sun.set_actor_rotation(sun_rotation(to_light), False)
    comp = sun.get_component_by_class(unreal.DirectionalLightComponent)
    comp.set_intensity(rig.sun_intensity)
    comp.set_light_color(linear_color(rig.sun_color))
    set_props(comp, light_source_angle=rig.sun_angle)

    ppv = _find_or_spawn(unreal.PostProcessVolume, PPV_LABEL)
    set_props(ppv, unbound=True)
    s = ppv.get_editor_property("settings")
    set_props(s, override_auto_exposure_method=True, auto_exposure_method=unreal.AutoExposureMethod.AEM_MANUAL,
              override_auto_exposure_bias=True, auto_exposure_bias=rig.exposure,
              override_auto_exposure_apply_physical_camera_exposure=True,
              auto_exposure_apply_physical_camera_exposure=False)
    set_props(ppv, settings=s)
    log(f"rig applied: sun {to_light}, intensity {rig.sun_intensity}, exposure {rig.exposure} EV")
    return {"sun_direction_ue": to_light, "intensity": rig.sun_intensity}
