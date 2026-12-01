"""Interactive viewport check (needs a window, so no -b):

    blender --factory-startup --python blender/tests/run_viewport_test.py -- --out OUT_DIR

Opens a 3D View in Rendered shading with the Parity engine, frames a material
ball in an orthographic front view, screenshots the area (what the artist
sees, after Blender's display transform) and compares it with the reference
renderer. Writes OUT_DIR/viewport.json and exits 1 on failure.
"""
from __future__ import annotations

import json
import math
import os
import sys

import bpy

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(REPO, "blender", "addons"))
sys.path.insert(0, REPO)
import parity_blender  # noqa: E402

parity_blender.register()

import numpy as np  # noqa: E402
from mathutils import Quaternion  # noqa: E402

from parity.materials import ParityMaterial  # noqa: E402
from parity.shading.compare import compare  # noqa: E402
from parity.shading.reference import BACKGROUND, render_ball, save_png, to_uint8  # noqa: E402
from parity.testdata import MATERIAL_LIBRARY  # noqa: E402
from parity_blender import gpu as pgpu  # noqa: E402
from parity_blender import materials, rig  # noqa: E402

ARGS = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
OUT = os.path.abspath(ARGS[ARGS.index("--out") + 1]) if "--out" in ARGS else bpy.app.tempdir
os.makedirs(OUT, exist_ok=True)
MATERIAL = "gold"
STATE = {"step": 0, "result": None, "draws": 0, "draw_errors": []}

from parity_blender import engine as _engine  # noqa: E402

_view_draw = _engine.ParityRenderEngine.view_draw


def _counting_view_draw(self, context, depsgraph):
    STATE["draws"] += 1
    try:
        _view_draw(self, context, depsgraph)
    except Exception as exc:  # noqa: BLE001
        STATE["draw_errors"].append(repr(exc))
        raise


_engine.ParityRenderEngine.view_draw = _counting_view_draw


def view3d():
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == "VIEW_3D":
                return win, area
    win = bpy.context.window_manager.windows[0]
    area = max(win.screen.areas, key=lambda a: a.width * a.height)
    area.type = "VIEW_3D"
    return win, area


def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if not hasattr(bpy.types.Material, "parity"):
        parity_blender.register()


def setup():
    """Runs a timer tick after reset(): the factory file load finishes between
    ticks, and anything set in the same tick would be thrown away with it."""
    scene = bpy.context.scene
    rig.create_rig(scene)
    obj = bpy.data.objects.new("Ball", pgpu.sphere_mesh("ball_viewport"))
    scene.collection.objects.link(obj)
    materials.create_material("MI_Ball", [obj], **MATERIAL_LIBRARY[MATERIAL])
    scene.render.engine = "PARITY"
    area = view3d()[1]
    space = area.spaces.active
    space.shading.type = "RENDERED"
    space.overlay.show_overlays = False
    space.show_gizmo = False
    # (region visibility is not toggled: doing that from a timer crashes Blender)
    r3d = space.region_3d
    r3d.view_perspective = "ORTHO"
    r3d.view_rotation = Quaternion((1, 0, 0), math.radians(90))     # front view: looking down +Y
    r3d.view_location = (0, 0, 0)
    r3d.view_distance = 8.0                     # ball well inside the region, away from the UI
    area.tag_redraw()


def capture():
    """Screenshot the area, keep the middle of its 3D region (no header/toolbar)."""
    win, area = view3d()
    path = os.path.join(OUT, "viewport.png")
    with bpy.context.temp_override(window=win, area=area):
        bpy.ops.screen.screenshot_area(filepath=path)
    shot = pgpu.image_rgb8(bpy.data.images.load(path))
    h = shot.shape[0]
    region = next(r for r in area.regions if r.type == "WINDOW")
    x0, y0 = region.x - area.x, region.y - area.y          # bottom-left, in area pixels
    top = h - (y0 + region.height)
    side = int(min(region.width, region.height) * 0.7)
    cx, cy = x0 + region.width // 2, top + region.height // 2
    return shot[cy - side // 2: cy + side // 2, cx - side // 2: cx + side // 2]


def evaluate(shot: np.ndarray) -> dict:
    """Find the ball (pixels differing from the background), crop its square,
    resample to the reference size and compare the interior."""
    bg = to_uint8(np.array(BACKGROUND))
    diff = np.abs(shot.astype(int) - bg.astype(int)).sum(axis=2) > 6
    ys, xs = np.nonzero(diff)
    if len(xs) < 100:
        raise AssertionError("ball not visible in the viewport capture")
    cy, cx = (ys.min() + ys.max()) / 2.0, (xs.min() + xs.max()) / 2.0
    radius = max(ys.max() - ys.min(), xs.max() - xs.min()) / 2.0
    size = 96
    c = (np.arange(size) + 0.5) / size * 2.0 - 1.0
    gx, gy = np.meshgrid(c, c)
    sx = np.clip(np.round(cx + gx * radius).astype(int), 0, shot.shape[1] - 1)
    sy = np.clip(np.round(cy + gy * radius).astype(int), 0, shot.shape[0] - 1)
    cap = shot[sy, sx]
    pm = ParityMaterial(MATERIAL, dict(MATERIAL_LIBRARY[MATERIAL]))
    ref = to_uint8(render_ball(pm, rig.read_rig(bpy.context.scene), size, up_axis="Z"))
    save_png(cap, os.path.join(OUT, "viewport_ball.png"))
    save_png(ref, os.path.join(OUT, "viewport_reference.png"))
    mask = np.hypot(gx, gy) <= 0.85               # resampling blurs the silhouette; judge the shading
    r = compare(ref, cap, mask=mask)
    corner = shot[2, 2]
    return {"summary": r.summary(), "mean_de": r.mean_de, "p99_de": r.p99_de,
            "background": [int(v) for v in corner], "expected_background": [int(v) for v in bg],
            "passed": bool(r.mean_de < 1.5 and np.abs(corner.astype(int) - bg.astype(int)).max() <= 2),
            "blender": bpy.app.version_string, "ball_radius_px": float(radius)}


def step():
    s = STATE["step"]
    STATE["step"] += 1
    try:
        if s == 0:
            reset()
            return 0.5
        if s == 1:
            setup()
            return 0.5
        if s < 6:                                   # let the viewport draw a few times
            view3d()[1].tag_redraw()
            return 0.5
        STATE["result"] = evaluate(capture())
    except Exception as exc:  # noqa: BLE001
        import traceback
        STATE["result"] = {"passed": False, "error": f"{exc}\n{traceback.format_exc()}"}
    space = view3d()[1].spaces.active
    STATE["result"].update(draws=STATE["draws"], draw_errors=STATE["draw_errors"][:3],
                           shading=space.shading.type, engine=bpy.context.scene.render.engine)
    with open(os.path.join(OUT, "viewport.json"), "w") as f:
        json.dump(STATE["result"], f, indent=2)
    print("[VIEWPORT]", json.dumps(STATE["result"]))
    sys.stdout.flush()
    os._exit(0 if STATE["result"].get("passed") else 1)


# persistent: setup() loads factory settings, which would drop a normal timer
bpy.app.timers.register(step, first_interval=1.0, persistent=True)
