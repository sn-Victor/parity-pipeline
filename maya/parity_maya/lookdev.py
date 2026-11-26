"""Capture a Parity material in the Maya viewport for parity comparison.

Builds the same scene the reference renderer uses (unit sphere, orthographic
camera looking down -Z, width 2, grey background), playblasts it, and
compares the capture with the golden image:

    from parity_maya import lookdev
    lookdev.check_material("MI_Crate")   # prints ΔE2000 / SSIM and writes a heatmap

Viewport settings that matter (set by capture()): Viewport 2.0, no
anti-aliasing, colour management off for the capture (the shader outputs
display-ready sRGB), and the default lighting ignored (the shader is self-lit
from the rig uniforms).
"""
from __future__ import annotations

import os
import tempfile

from maya import cmds

from parity.shading.reference import BACKGROUND

from . import rig, shader


def _ball_scene(material: str):
    sphere = cmds.polySphere(name="parityLookdevBall", radius=1.0, subdivisionsX=180,
                             subdivisionsY=120, constructionHistory=False)[0]
    sg = cmds.listConnections(f"{material}.outColor", type="shadingEngine")[0]
    cmds.sets(sphere, edit=True, forceElement=sg)
    cam, cam_shape = cmds.camera(name="parityLookdevCam", orthographic=True, orthographicWidth=2.0,
                                 nearClipPlane=0.1, farClipPlane=100.0)
    cmds.setAttr(f"{cam}.translate", 0, 0, 10)
    cmds.setAttr(f"{cam_shape}.horizontalFilmAperture", 1.0)
    cmds.setAttr(f"{cam_shape}.verticalFilmAperture", 1.0)
    cmds.setAttr(f"{cam_shape}.filmFit", 1)  # horizontal
    return sphere, cam, cam_shape


def capture(material: str, path: str | None = None, size: int = 256) -> str:
    """Playblast the material ball to a PNG and return its path."""
    path = path or os.path.join(tempfile.gettempdir(), f"parity_maya_{material}.png")
    sphere, cam, cam_shape = _ball_scene(material)
    window = cmds.window(widthHeight=(size + 20, size + 20))
    cmds.paneLayout()
    panel = cmds.modelPanel(camera=cam, menuBarVisible=False)
    editor = cmds.modelPanel(panel, query=True, modelEditor=True)
    cmds.modelEditor(editor, edit=True, rendererName="vp2Renderer", displayAppearance="smoothShaded",
                     grid=False, headsUpDisplay=False, manipulators=False, selectionHiliteDisplay=False,
                     displayLights="default", allObjects=False, polymeshes=True)
    cmds.showWindow(window)
    saved = {
        "aa": cmds.getAttr("hardwareRenderingGlobals.multiSampleEnable"),
        "cm": cmds.colorManagementPrefs(query=True, cmEnabled=True),
        "bg": cmds.displayRGBColor("background", query=True),
    }
    try:
        cmds.setAttr("hardwareRenderingGlobals.multiSampleEnable", False)
        cmds.colorManagementPrefs(edit=True, cmEnabled=False)
        cmds.displayRGBColor("background", *BACKGROUND)
        cmds.displayPref(displayGradient=False)
        frame = cmds.currentTime(query=True)
        cmds.setFocus(panel)
        cmds.playblast(completeFilename=path, format="image", compression="png", frame=[frame],
                       width=size, height=size, percent=100, viewer=False, showOrnaments=False,
                       offScreen=True, forceOverwrite=True)
    finally:
        cmds.setAttr("hardwareRenderingGlobals.multiSampleEnable", saved["aa"])
        cmds.colorManagementPrefs(edit=True, cmEnabled=saved["cm"])
        cmds.displayRGBColor("background", *saved["bg"])
        cmds.deleteUI(window)
        cmds.delete(sphere, cam)
    return path


def check_material(material: str, out_dir: str | None = None, size: int = 256):
    """Capture `material`, render the reference with the same rig, compare."""
    from parity.shading.compare import ball_mask, compare, heatmap
    from parity.shading.reference import load_png, render_ball, save_png, to_uint8

    out_dir = out_dir or os.path.join(tempfile.gettempdir(), "parity_lookdev")
    os.makedirs(out_dir, exist_ok=True)
    pm = shader.read_material(material)
    current_rig = rig.read_rig()
    ref = to_uint8(render_ball(pm, current_rig, size, cmds.upAxis(query=True, axis=True).upper()))
    save_png(ref, os.path.join(out_dir, f"{material}_reference.png"))
    cap = load_png(capture(material, os.path.join(out_dir, f"{material}_maya.png"), size))
    result = compare(ref, cap, mask=ball_mask(size))
    save_png(heatmap(result.de_map), os.path.join(out_dir, f"{material}_heatmap.png"))
    print(f"[Parity] {material}: {result.summary()}\n         images in {out_dir}")
    return result
