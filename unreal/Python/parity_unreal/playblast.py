"""Render a shot's Level Sequence frame by frame, through its camera, for
`parity review` (a side-by-side with the DCC's playblast).

Sequencer is opened on the sequence and stepped one frame per editor tick;
each frame a SceneCapture2D takes the camera-cut camera's transform and field
of view and renders the level:

  <out>/unreal.<frame>.png        Unreal's final image (its own tonemapper)
  <out>/unreal_hdr.<frame>.pfm    linear scene colour, for the viewport's tonemap

Lumen, AO, bloom and the like are off in the capture, as in the look-dev
scene: the DCC viewports have no global illumination, so the comparison is of
what both draw. The editor has to run frames, so render_sequence returns at
once and calls on_done(results) at the end.
"""
from __future__ import annotations

import array
import math
import os
import traceback

import unreal

from parity.hdr import write_pfm

from .compat import EAL, actor_subsystem, log, set_props, warn

LSE = unreal.LevelSequenceEditorBlueprintLibrary


def _world():
    return unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()


def cut_camera(sequence):
    """The CineCameraActor the sequence's camera cut track shows."""
    for track in sequence.get_tracks():
        if isinstance(track, unreal.MovieSceneCameraCutTrack):
            for section in track.get_sections():
                bound = LSE.get_bound_objects(section.get_camera_binding_id())
                cams = [b for b in bound if isinstance(b, unreal.CineCameraActor)]
                if cams:
                    return cams[0]
    raise RuntimeError(f"{sequence.get_name()} has no camera cut to a Cine Camera")


def _post_process(comp, exposure: float) -> None:
    pps = comp.get_editor_property("post_process_settings")
    values = {"auto_exposure_method": unreal.AutoExposureMethod.AEM_MANUAL, "auto_exposure_bias": exposure,
              "auto_exposure_apply_physical_camera_exposure": False,
              "dynamic_global_illumination_method": unreal.DynamicGlobalIlluminationMethod.NONE,
              "reflection_method": unreal.ReflectionMethod.NONE, "ambient_occlusion_intensity": 0.0,
              "bloom_intensity": 0.0, "vignette_intensity": 0.0, "lens_flare_intensity": 0.0,
              "motion_blur_amount": 0.0, "depth_of_field_fstop": 32.0}
    for key, value in values.items():
        set_props(pps, **{f"override_{key}": True, key: value})
    set_props(comp, post_process_settings=pps)


def _horizontal_fov(cine) -> float:
    comp = cine.get_cine_camera_component()
    width = comp.get_editor_property("filmback").get_editor_property("sensor_width")
    focal = comp.get_editor_property("current_focal_length")
    return math.degrees(2.0 * math.atan(width / (2.0 * focal)))


def render_sequence(sequence, out_dir: str, width: int = 960, height: int = 540, frames=None,
                    exposure: float = -1.0, on_done=None, camera_at=None, linear: bool = True,
                    prefix: str = "unreal"):
    """Render each frame of sequence (an asset or its path) into out_dir.
    frames defaults to the playback range. camera_at(frame) names the camera
    when the sequence cuts between shots' cameras (an edit); by default it is
    the sequence's camera cut. linear=False skips the linear capture."""
    sequence = EAL.load_asset(sequence) if isinstance(sequence, str) else sequence
    os.makedirs(out_dir, exist_ok=True)
    frames = list(frames or range(sequence.get_playback_start(), sequence.get_playback_end()))
    LSE.open_level_sequence(sequence)
    if camera_at is None:
        fixed = cut_camera(sequence)

        def camera_at(_frame):
            return fixed
    camera = camera_at(frames[0])
    cap = actor_subsystem().spawn_actor_from_class(unreal.SceneCapture2D, camera.get_actor_location())
    comp = cap.capture_component2d
    set_props(comp, capture_every_frame=False, capture_on_movement=False,
              primitive_render_mode=unreal.SceneCapturePrimitiveRenderMode.PRM_RENDER_SCENE_PRIMITIVES)
    _post_process(comp, exposure)
    world = _world()
    ldr = unreal.RenderingLibrary.create_render_target2d(world, width, height,
                                                         unreal.TextureRenderTargetFormat.RTF_RGBA8)
    hdr = unreal.RenderingLibrary.create_render_target2d(world, width, height,
                                                         unreal.TextureRenderTargetFormat.RTF_RGBA32F)
    state = {"i": 0, "phase": "warm", "ticks": 0, "written": []}

    def shoot(frame):
        cam = camera_at(frame if frame != "warmup" else frames[0])
        cap.set_actor_location_and_rotation(cam.get_actor_location(), cam.get_actor_rotation(), False, False)
        set_props(comp, fov_angle=_horizontal_fov(cam))
        if linear:
            set_props(comp, texture_target=hdr, capture_source=unreal.SceneCaptureSource.SCS_SCENE_COLOR_HDR)
            comp.capture_scene()
            values = array.array("f")
            for c in unreal.RenderingLibrary.read_render_target_raw(world, hdr, False):
                values.extend((c.r, c.g, c.b))
            write_pfm(os.path.join(out_dir, f"{prefix}_hdr.{frame}.pfm"), width, height, values)
        set_props(comp, texture_target=ldr, capture_source=unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR)
        comp.capture_scene()
        unreal.RenderingLibrary.export_render_target(world, ldr, out_dir, f"{prefix}.{frame}.png")
        state["written"].append(frame)

    def finish(error=None):
        unreal.unregister_slate_post_tick_callback(state["handle"])
        actor_subsystem().destroy_actor(cap)
        results = {"frames": state["written"], "camera": camera.get_actor_label(), "size": [width, height]}
        if error:
            results["error"] = error
            warn(error)
        else:
            log(f"rendered {len(state['written'])} frame(s) of {sequence.get_name()} into {out_dir}")
        if on_done:
            on_done(results)

    def tick(_dt):
        try:
            state["ticks"] += 1
            if state["phase"] == "warm":
                # one capture asks for every shader the shot needs; then they're compiled
                # and the sky light gets frames to process its cubemap
                if state["ticks"] == 1:
                    LSE.set_current_time(frames[0])
                elif state["ticks"] == 2:
                    shoot("warmup")
                    state["written"].pop()
                    for name in (f"{prefix}.warmup.png", f"{prefix}_hdr.warmup.pfm"):
                        if os.path.exists(os.path.join(out_dir, name)):
                            os.remove(os.path.join(out_dir, name))
                    unreal.AutomationLibrary.finish_loading_before_screenshot()
                elif state["ticks"] > 60:
                    state["phase"] = "set"
                return
            if state["i"] >= len(frames):
                finish()
                return
            frame = frames[state["i"]]
            if state["phase"] == "set":                 # Sequencer evaluates on the next tick
                LSE.set_current_time(frame)
                state["phase"] = "shoot"
            else:
                shoot(frame)
                state["i"] += 1
                state["phase"] = "set"
        except Exception:  # noqa: BLE001  reported to the caller
            finish(traceback.format_exc())

    state["handle"] = unreal.register_slate_post_tick_callback(tick)


__all__ = ["cut_camera", "render_sequence"]
