"""Measure Unreal's display transform from a game frame, for `parity display-lut`
(parity.shading.display):

    UnrealEditor-Cmd.exe <Project>.uproject -ExecCmds="py <repo>/unreal/tests/run_unreal_display_lut.py --out D:/lut [--ev 0] --quit" -unattended -nosplash

In a new blank level, one unlit plane's material computes from world position
a 198 x 198 atlas of cells (6 x 6 slices of 33 x 33): cell (r, g, b) emits
exp2(i / 32 * 18 - 12) - 2^-12 per channel. An unbound PostProcessVolume sets
manual exposure EV (no bloom, vignette, grain or lens flares, and no temporal
AA, which smears saturated cells into their neighbours); Play-In-Editor views
the plane through an orthographic camera and HighResShot saves the game
frame to <out>/display_lut_frame.png. Scene captures can't stand in for it:
they skip the exposure (eye adaptation is off) and their 8-bit final colour
lacks the sRGB encode.

Started with -ExecCmds, not -ExecutePythonScript: the editor has to keep
running frames. Results: <out>/unreal_display_lut.json.
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback

import unreal

PLANE_Z = 5000.0
EXTENT = 1980.0                  # cm: 10 cm per cell
FRAME_SIZE = 3168                # 16 px per cell
CELLS = 198

HLSL = """
float2 q = WP.xy / EXTENT + 0.5;
int cx = (int)floor(saturate(q.y) * (CELLS - 0.001));
int cy = (int)floor(saturate(1.0 - q.x) * (CELLS - 0.001));
int slice = (cy / 33) * 6 + (cx / 33);
if (slice > 32) return float3(0, 0, 0);
float3 u = float3(cx % 33, cy % 33, slice) / 32.0;
return exp2(u * 18.0 - 12.0) - exp2(-12.0);
""".replace("EXTENT", f"{EXTENT:.1f}").replace("CELLS", f"{CELLS:.1f}")


def _arg(argv, name, default=None):
    return argv[argv.index(name) + 1] if name in argv else default


def _material(folder: str):
    name = f"M_ParityDisplayLUT_{int(time.time())}"
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    mat = tools.create_asset(name, folder, unreal.Material, unreal.MaterialFactoryNew())
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    mel = unreal.MaterialEditingLibrary
    wp = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -600, 0)
    custom = mel.create_material_expression(mat, unreal.MaterialExpressionCustom, -300, 0)
    custom.set_editor_property("code", HLSL)
    custom.set_editor_property("output_type", unreal.CustomMaterialOutputType.CMOT_FLOAT3)
    inp = unreal.CustomInput()
    inp.set_editor_property("input_name", "WP")
    custom.set_editor_property("inputs", [inp])
    mel.connect_material_expressions(wp, "", custom, "WP")
    mel.connect_material_property(custom, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    mel.recompile_material(mat)
    return mat


def _scene(ev: float, folder: str) -> None:
    sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    plane = sub.spawn_actor_from_class(unreal.StaticMeshActor, unreal.Vector(0, 0, PLANE_Z))
    comp = plane.static_mesh_component
    comp.set_static_mesh(unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Plane"))
    comp.set_world_scale3d(unreal.Vector(EXTENT / 100.0 * 1.2, EXTENT / 100.0 * 1.2, 1.0))
    comp.set_material(0, _material(folder))
    comp.set_cast_shadow(False)
    ppv = sub.spawn_actor_from_class(unreal.PostProcessVolume, unreal.Vector(0, 0, 0))
    ppv.set_editor_property("unbound", True)
    s = ppv.get_editor_property("settings")
    for key, value in dict(auto_exposure_method=unreal.AutoExposureMethod.AEM_MANUAL, auto_exposure_bias=ev,
                           auto_exposure_apply_physical_camera_exposure=False, bloom_intensity=0.0,
                           vignette_intensity=0.0, lens_flare_intensity=0.0, film_grain_intensity=0.0,
                           motion_blur_amount=0.0).items():
        s.set_editor_property(f"override_{key}", True)
        s.set_editor_property(key, value)
    ppv.set_editor_property("settings", s)
    cam = sub.spawn_actor_from_class(unreal.CameraActor, unreal.Vector(0, 0, PLANE_Z + 3000),
                                     unreal.Rotator(roll=0.0, pitch=-90.0, yaw=0.0))
    cc = cam.camera_component
    cc.set_editor_property("projection_mode", unreal.CameraProjectionMode.ORTHOGRAPHIC)
    cc.set_editor_property("ortho_width", EXTENT)
    cc.set_editor_property("constrain_aspect_ratio", False)
    cam.set_actor_label("ParityDisplayLUT_Camera")


def main(argv) -> None:
    out = os.path.abspath(_arg(argv, "--out", "parity_display_lut")).replace("\\", "/")
    ev = float(_arg(argv, "--ev", "0"))
    os.makedirs(out, exist_ok=True)
    frame = f"{out}/display_lut_frame.png"
    results = {"unreal": unreal.SystemLibrary.get_engine_version(), "ev": ev, "frame": frame,
               "cells": CELLS, "frame_size": FRAME_SIZE}
    folder = "/Game/ParityDisplayLUT"
    levels = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    state = {"phase": 0, "ticks": 0, "t0": time.time(), "busy": False}

    def finish(error=None):
        unreal.unregister_slate_post_tick_callback(state["handle"])
        if error:
            results["error"] = error
            unreal.log_error(error)
        with open(f"{out}/unreal_display_lut.json", "w", encoding="utf-8") as f:
            json.dump(results, f, indent=1)
        if "--quit" in argv:
            unreal.SystemLibrary.quit_editor()

    def wait(seconds, ticks):
        return time.time() - state["t0"] > seconds and state["ticks"] > ticks

    def advance():
        state.update(phase=state["phase"] + 1, t0=time.time(), ticks=0)

    def tick(_dt):
        if state["busy"]:              # asset creation pumps Slate, which calls this again
            return
        state["busy"] = True
        state["ticks"] += 1
        try:
            phase = state["phase"]
            if phase == 0 and state["ticks"] > 20:     # a new level on the very first frame crashes the editor
                levels.new_level(f"{folder}/L_DisplayLUT_{int(time.time())}", False)
                advance()
            elif phase == 1 and state["ticks"] > 20:
                _scene(ev, folder)
                advance()
            elif phase == 2 and wait(4, 60):
                unreal.AutomationLibrary.finish_loading_before_screenshot()
                levels.editor_request_begin_play()
                advance()
            elif phase == 3 and wait(6, 120):
                world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world()
                cam = next(a for a in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.CameraActor)
                           if a.get_actor_label() == "ParityDisplayLUT_Camera")
                unreal.GameplayStatics.get_player_controller(world, 0).set_view_target_with_blend(cam, 0.0)
                # temporal AA smears a saturated cell several pixels into its neighbour;
                # flat colours don't need it
                for command in ("r.AntiAliasingMethod 0", "r.ScreenPercentage 100"):
                    unreal.SystemLibrary.execute_console_command(world, command)
                advance()
            elif phase == 4 and wait(3, 60):
                world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world()
                unreal.SystemLibrary.execute_console_command(
                    world, f'HighResShot {FRAME_SIZE}x{FRAME_SIZE} filename="{frame}"')
                advance()
            elif phase == 5 and wait(8, 10):
                levels.editor_request_end_play()
                advance()
            elif phase == 6 and wait(2, 10):
                finish()
        except Exception:  # noqa: BLE001  reported to the caller
            finish(traceback.format_exc())
        finally:
            state["busy"] = False

    state["handle"] = unreal.register_slate_post_tick_callback(tick)


if __name__ == "__main__":
    main(sys.argv[1:])
