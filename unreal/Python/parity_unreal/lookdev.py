"""Capture a Material Instance on the parity material ball in Unreal.

Same scene as parity.shading.reference: a sphere filling an orthographic
view, seen down the camera axis, lit by the rig. A SceneCapture2D renders it
to a render target that is exported as PNG; compare it with

    parity compare reference/MI_Crate.png Saved/Parity/MI_Crate_unreal.png --mask-ball

The stylized master runs the shared shader code, so it should match to
within ΔE ~1 (residual: Unreal's tonemapper vs. the ACES fit). The lit master
uses Unreal's real lighting (shadows, skylight, GI), so its residual measures
how far the Maya viewport approximation is from the engine.
"""
from __future__ import annotations

import os

import unreal

from .compat import EAL, actor_subsystem, log, set_props

SPHERE = "/Engine/BasicShapes/Sphere.Sphere"   # 100 cm diameter


def capture_material(mi_path: str, out_dir: str | None = None, size: int = 256, exposure: float = -1.0) -> str:
    out_dir = out_dir or os.path.join(unreal.Paths.project_saved_dir(), "Parity")
    os.makedirs(out_dir, exist_ok=True)
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    origin = unreal.Vector(0, 0, 100000)  # far from the level so nothing else is in frame

    ball = actor_subsystem().spawn_actor_from_class(unreal.StaticMeshActor, origin)
    smc = ball.static_mesh_component
    smc.set_static_mesh(EAL.load_asset(SPHERE))
    smc.set_material(0, EAL.load_asset(mi_path))

    # The reference camera looks down USD -Z with +Y up and +X right. Through the
    # importer's axis conversion that is Unreal -Y, +Z up, +X right: put the
    # capture on +Y and yaw it -90 degrees so the sun lights the same side.
    cap = actor_subsystem().spawn_actor_from_class(unreal.SceneCapture2D, origin + unreal.Vector(0, 500, 0),
                                                   unreal.Rotator(roll=0.0, pitch=0.0, yaw=-90.0))
    comp = cap.capture_component2d
    rt = unreal.RenderingLibrary.create_render_target2d(world, size, size,
                                                        unreal.TextureRenderTargetFormat.RTF_RGBA8)
    set_props(comp, projection_type=unreal.CameraProjectionMode.ORTHOGRAPHIC, ortho_width=100.0,
              texture_target=rt, capture_source=unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR,
              primitive_render_mode=unreal.SceneCapturePrimitiveRenderMode.PRM_USE_SHOW_ONLY_LIST,
              show_only_actors=[ball], capture_every_frame=False)
    pps = comp.get_editor_property("post_process_settings")
    set_props(pps, override_auto_exposure_method=True, auto_exposure_method=unreal.AutoExposureMethod.AEM_MANUAL,
              override_auto_exposure_bias=True, auto_exposure_bias=exposure,
              override_auto_exposure_apply_physical_camera_exposure=True,
              auto_exposure_apply_physical_camera_exposure=False)
    set_props(comp, post_process_settings=pps)
    try:
        comp.capture_scene()
        name = mi_path.rsplit("/", 1)[-1].split(".")[0] + "_unreal"
        unreal.RenderingLibrary.export_render_target(world, rt, out_dir, name + ".png")
        path = os.path.join(out_dir, name + ".png")
        log(f"captured {mi_path} -> {path}")
        return path
    finally:
        actor_subsystem().destroy_actor(cap)
        actor_subsystem().destroy_actor(ball)
