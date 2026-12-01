"""Look-dev check: does Blender's viewport shader match the reference?

Renders the reference scene (orthographic unit sphere, the scene's rig) with
the exact shader the Parity engine uses, renders the NumPy reference with the
same rig, and compares them with CIEDE2000, as parity_maya.lookdev does:

    from parity_blender import lookdev
    lookdev.check_material(bpy.data.materials["MI_Crate"])
"""
from __future__ import annotations

import os
import tempfile

import bpy

from parity.shading.compare import ball_mask, compare, heatmap
from parity.shading.reference import render_ball, save_png, to_uint8

from . import gpu, materials, rig


def check_material(mat, out_dir: str | None = None, size: int = 256, scene=None):
    scene = scene or bpy.context.scene
    out_dir = out_dir or os.path.join(tempfile.gettempdir(), "parity_lookdev")
    os.makedirs(out_dir, exist_ok=True)
    pm = materials.read_material(mat, textures=False)  # the ball is rendered without textures
    current = rig.read_rig(scene)                       # Blender (Z-up) world space
    ref = to_uint8(render_ball(pm, current, size, up_axis="Z"))
    cap = gpu.render_ball(pm, current, size)
    result = compare(ref, cap, mask=ball_mask(size))
    name = bpy.path.clean_name(mat.name)
    save_png(ref, os.path.join(out_dir, f"{name}_reference.png"))
    save_png(cap, os.path.join(out_dir, f"{name}_blender.png"))
    save_png(heatmap(result.de_map), os.path.join(out_dir, f"{name}_heatmap.png"))
    print(f"[Parity] {mat.name}: {result.summary()}\n         images in {out_dir}")
    return result
