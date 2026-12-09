"""Unreal's linear render and its game frame from a SceneCapture2D.

Measured in UE 5.8 against Play-In-Editor frames (the game's renderer, with
the level's PostProcessVolume):

- A scene capture ignores the manual exposure (auto_exposure_bias): its eye
  adaptation is off, so it always renders at the fixed exposure of EV 0. The
  tint on scene colour is applied, before the tone curve, so 2^EV there is
  the exposure. The bias is left at 0 so it can't apply twice if a later
  engine starts honouring it.
- SCS_FINAL_COLOR_LDR into an 8-bit target holds linear display values
  without the sRGB encode, so saved as a PNG it is far too dark and
  saturated. SCS_FINAL_TONE_CURVE_HDR into a float target, sRGB-encoded
  here, is the game frame: mean dE2000 0.12-0.14 from PIE on a 256-patch
  chart at EV -1 and -3.
- SCS_SCENE_COLOR_HDR is linear radiance before exposure and tonemapping.
"""
from __future__ import annotations

import array

import unreal

from parity.hdr import srgb8, write_pfm
from parity.png import write_png_rgb8

from .compat import set_props


def post_process(comp, exposure: float, **extra) -> None:
    """The rig's exposure, and nothing the DCC viewports don't draw (no
    Lumen, AO, bloom, vignette, lens flares, motion blur)."""
    pps = comp.get_editor_property("post_process_settings")
    gain = 2.0 ** exposure
    values = {"auto_exposure_method": unreal.AutoExposureMethod.AEM_MANUAL, "auto_exposure_bias": 0.0,
              "auto_exposure_apply_physical_camera_exposure": False,
              "scene_color_tint": unreal.LinearColor(gain, gain, gain, 1.0),
              "dynamic_global_illumination_method": unreal.DynamicGlobalIlluminationMethod.NONE,
              "reflection_method": unreal.ReflectionMethod.NONE, "ambient_occlusion_intensity": 0.0,
              "bloom_intensity": 0.0, "vignette_intensity": 0.0, "lens_flare_intensity": 0.0,
              "motion_blur_amount": 0.0, **extra}
    for key, value in values.items():
        set_props(pps, **{f"override_{key}": True, key: value})
    set_props(comp, post_process_settings=pps)


def _read(comp, world, target, source):
    set_props(comp, texture_target=target, capture_source=source)
    comp.capture_scene()
    values = array.array("f")
    for c in unreal.RenderingLibrary.read_render_target_raw(world, target, False):     # top row first
        values.extend((c.r, c.g, c.b))
    return values


def float_target(world, width: int, height: int):
    return unreal.RenderingLibrary.create_render_target2d(world, width, height,
                                                          unreal.TextureRenderTargetFormat.RTF_RGBA32F)


def capture_linear(comp, world, target, path: str) -> None:
    """Linear scene colour (no exposure, no tonemapping) as a PFM."""
    width, height = target.get_editor_property("size_x"), target.get_editor_property("size_y")
    write_pfm(path, width, height, _read(comp, world, target, unreal.SceneCaptureSource.SCS_SCENE_COLOR_HDR))


def capture_final(comp, world, target, path: str) -> None:
    """The game frame: Unreal's tone curve and display transform, sRGB PNG."""
    width, height = target.get_editor_property("size_x"), target.get_editor_property("size_y")
    rgb = srgb8(_read(comp, world, target, unreal.SceneCaptureSource.SCS_FINAL_TONE_CURVE_HDR))
    row = width * 3
    write_png_rgb8(path, width, height, (rgb[y * row:(y + 1) * row] for y in range(height)))


__all__ = ["capture_final", "capture_linear", "float_target", "post_process"]
