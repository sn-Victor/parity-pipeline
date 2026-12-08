"""Render a shot through its camera in Viewport 2.0, frame by frame, for
`parity review` (a side-by-side with Unreal's frames):

    from parity_maya import playblast
    playblast.render_shot(r"D:/shots/sh010/sh010.usda", r"D:/review/sh010")

The shot is imported with parity_maya.importer (Parity materials, the rig,
the shot camera) and each frame is drawn with ogsRender into
<out>/maya.<frame>.png. The Parity shader outputs display-ready sRGB, so
colour management is off for the render. Maya runs .ogsfx shaders only on
the OpenGL core profile: headless, start mayapy with
MAYA_VP2_DEVICE_OVERRIDE=VirtualDeviceGLCore (`parity review` does).
"""
from __future__ import annotations

import os
import shutil

from maya import cmds


def render_frames(camera: str, out_dir: str, frames, width: int = 960, height: int = 540) -> list[str]:
    """Draw camera at each frame into out_dir/maya.<frame>.png."""
    os.makedirs(out_dir, exist_ok=True)
    scratch = os.path.join(out_dir, "_ogs")
    cmds.workspace(fileRule=["images", scratch])     # ogsRender writes <images>/<camera>/untitled.png
    cm = cmds.colorManagementPrefs(query=True, cmEnabled=True)
    cmds.colorManagementPrefs(edit=True, cmEnabled=False)
    shape = (cmds.listRelatives(camera, shapes=True, fullPath=True) or [camera])[0]
    aperture = (cmds.getAttr(f"{shape}.horizontalFilmAperture"), cmds.getAttr(f"{shape}.verticalFilmAperture"))
    cmds.setAttr(f"{shape}.filmFit", 1)               # horizontal, as Unreal's camera fits
    written = []
    try:
        cmds.select(clear=True)                       # no selection highlight in the frames
        for frame in frames:
            cmds.currentTime(frame)
            image = cmds.ogsRender(camera=camera, currentFrame=True, width=width, height=height)
            path = os.path.join(out_dir, f"maya.{frame}.png")
            if os.path.exists(path):
                os.remove(path)
            os.replace(image, path)
            written.append(path)
    finally:
        cmds.colorManagementPrefs(edit=True, cmEnabled=cm)
        shutil.rmtree(scratch, ignore_errors=True)
    if abs(aperture[0] / aperture[1] - width / height) > 0.01:
        print(f"[Parity] camera aperture {aperture[0]:.3f}x{aperture[1]:.3f} isn't {width}x{height}: "
              "the frame is fitted horizontally")
    return written


def render_shot(usd_path: str, out_dir: str, width: int = 960, height: int = 540, frames=None) -> dict:
    """Import usd_path into the current (normally new) scene and render its shot camera."""
    from . import importer
    result = importer.import_usd(usd_path)
    camera = result.get("camera")
    if not camera:
        raise RuntimeError(f"{usd_path} has no shot camera")
    if frames is None:                                # the shot's own range
        from pxr import Usd
        stage = Usd.Stage.Open(usd_path)
        frames = range(int(stage.GetStartTimeCode()), int(stage.GetEndTimeCode()) + 1)
    paths = render_frames(camera, out_dir, list(frames), width, height)
    return {"camera": camera, "frames": [int(os.path.basename(p).split(".")[1]) for p in paths],
            "materials": result.get("materials"), "size": [width, height]}


__all__ = ["render_frames", "render_shot"]
