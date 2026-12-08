"""The shared lighting rig in Unreal: MPC_ParityLighting (drives the stylized
master), a directional light and a sky light (drive the lit master), and
manual exposure.

The sky light's cubemap is the rig's SkyColor above the horizon and
GroundColor below. That environment's irradiance is exactly the hemi(N)
ambient the DCC viewports and the stylized master use, so a Lit material's
shadow side gets the same ambient in the level as in Maya or Blender."""
from __future__ import annotations

import math
import os

import unreal
from pxr import Usd, UsdGeom

from parity.config import ProjectConfig
from parity.convert import convert_direction
from parity.hdr import hemisphere_name, write_hemisphere_hdr
from parity.lighting import read_rig, rig_prims

from .compat import EAL, MATERIAL_LIBRARY, actor_subsystem, asset_tools, linear_color, log, set_props, warn

SUN_LABEL = "Parity_Sun"
SKY_LABEL = "Parity_Sky"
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


def hemisphere_cubemap(rig, cfg: ProjectConfig | None = None):
    """The rig's sky/ground hemisphere as a TextureCube, next to the lighting
    collection. Written as a long-lat HDR and imported (UE 5.8's captured-scene
    sky light captured nothing from a sky dome); named after its colours, so it
    is imported once per rig."""
    cfg = cfg or ProjectConfig()
    folder = cfg.lighting_mpc.rsplit("/", 1)[0]
    name = hemisphere_name(rig.sky_color, rig.ground_color)
    cube = EAL.load_asset(f"{folder}/{name}") if EAL.does_asset_exist(f"{folder}/{name}") else None
    if isinstance(cube, unreal.TextureCube):
        return cube
    out = os.path.join(unreal.Paths.project_saved_dir(), "Parity")
    os.makedirs(out, exist_ok=True)
    hdr = write_hemisphere_hdr(os.path.join(out, f"{name}.hdr"), rig.sky_color, rig.ground_color)
    task = unreal.AssetImportTask()
    set_props(task, filename=str(hdr), destination_path=folder, automated=True, replace_existing=True, save=True)
    asset_tools().import_asset_tasks([task])
    cube = EAL.load_asset(f"{folder}/{name}")
    if not isinstance(cube, unreal.TextureCube):
        raise RuntimeError(f"importing {hdr} gave {cube}, not a TextureCube")
    return cube


def set_sky(comp, rig, cfg: ProjectConfig | None = None) -> None:
    """A sky light component lights with the rig's hemisphere."""
    comp.set_mobility(unreal.ComponentMobility.MOVABLE)
    set_props(comp, source_type=unreal.SkyLightSourceType.SLS_SPECIFIED_CUBEMAP, lower_hemisphere_is_black=False,
              real_time_capture=False, intensity=1.0)
    comp.set_cubemap(hemisphere_cubemap(rig, cfg))
    comp.recapture_sky()


def file_rig_lights(stage: Usd.Stage) -> list:
    """The light components Unreal's USD importer made for the rig's own sun and
    dome. Found before Parity_Sun and Parity_Sky exist, so the matcher can't
    take them for the file's."""
    from .gameplay import ActorIndex
    index = ActorIndex(stage)
    found = []
    for prim in rig_prims(stage):
        target = index.find(prim.GetPath())
        if target is None:
            continue
        if isinstance(target, unreal.LightComponentBase):
            comps = [target]
        elif isinstance(target, unreal.Actor):
            comps = list(target.get_components_by_class(unreal.LightComponentBase))
        else:
            comps = [c for c in target.get_children_components(True) if isinstance(c, unreal.LightComponentBase)]
        found += [c for c in comps if c.get_owner().get_actor_label() not in (SUN_LABEL, SKY_LABEL)]
    return found


def apply_rig(stage: Usd.Stage, cfg: ProjectConfig | None = None) -> dict:
    cfg = cfg or ProjectConfig()
    rig = read_rig(stage)
    # Parity_Sun and Parity_Sky light the level for the rig; the importer's copies
    # of the file's sun and dome would light it a second time
    retired = file_rig_lights(stage)
    for comp in retired:
        set_props(comp, affects_world=False)
        comp.set_visibility(False, False)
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

    sky = _find_or_spawn(unreal.SkyLight, SKY_LABEL)
    set_sky(sky.get_component_by_class(unreal.SkyLightComponent), rig, cfg)
    others = [a.get_actor_label() for a in actor_subsystem().get_all_level_actors()
              if isinstance(a, unreal.SkyLight) and a.get_actor_label() != SKY_LABEL]
    if others:
        warn(f"the level has its own sky light ({', '.join(others)}) next to {SKY_LABEL}: Unreal uses one")
    log(f"rig applied: sun {to_light}, intensity {rig.sun_intensity}, sky {rig.sky_color} / ground "
        f"{rig.ground_color}, exposure {rig.exposure} EV"
        + (f"; the file's own rig lights are off ({', '.join(sorted({c.get_owner().get_actor_label() for c in retired}))})"
           if retired else ""))
    return {"sun_direction_ue": to_light, "intensity": rig.sun_intensity, "file_rig_lights_off": len(retired)}
