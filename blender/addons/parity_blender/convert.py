"""Any format Blender reads -> a Parity USD file (what `parity ingest` runs
for FBX, glTF, OBJ, Alembic, STL and PLY).

    blender -b --factory-startup --python-expr "...; from parity_blender import convert; convert.main()" \
        -- model.fbx out.usda [parity.toml]

Blender's own importer reads the file, then the Parity exporter writes it, so a
model from 3ds Max, Cinema 4D, ZBrush, Substance or SketchUp lands on the same
path as one authored in Blender: baked units and axes, the contract (converted
from the Principled BSDF the importer builds), game data. Game data comes from
Maya-style game_* custom properties (parity_maya writes these and they survive
FBX); a single imported sun light becomes the lighting rig's sun.
"""
from __future__ import annotations

import os
import sys

import bpy

from parity.config import ProjectConfig, find_config
from parity.gamedata import canonical, from_dcc_properties

from . import gamedata, rig

IMPORTERS = {
    ".fbx": ("import_scene", "fbx", {"use_custom_props": True}),
    ".glb": ("import_scene", "gltf", {}),
    ".gltf": ("import_scene", "gltf", {}),
    ".obj": ("wm", "obj_import", {}),
    ".abc": ("wm", "alembic_import", {"as_background_job": False}),
    ".stl": ("wm", "stl_import", {}),
    ".ply": ("wm", "ply_import", {}),
}


def _game_properties(idblock) -> dict:
    if idblock is None:
        return {}
    return {k: idblock[k] for k in idblock.keys() if k.startswith(("game_", "game:"))}  # noqa: SIM118  ID blocks


def import_model(path: str, context=None, options: dict | None = None) -> list:
    """Import path with Blender's importer for its format (options override
    its settings); map game_* custom properties to Parity game data. Returns
    the new objects."""
    context = context or bpy.context
    ext = os.path.splitext(path)[1].lower()
    if ext not in IMPORTERS:
        raise ValueError(f"no importer for {ext} (supported: {', '.join(IMPORTERS)})")
    module, name, defaults = IMPORTERS[ext]
    operator = getattr(getattr(bpy.ops, module), name)
    props = operator.get_rna_type().properties
    before = set(bpy.data.objects)
    operator(filepath=path, **{k: v for k, v in {**defaults, **(options or {})}.items() if k in props})
    new = [o for o in bpy.data.objects if o not in before]
    for obj in new:
        found = {**_game_properties(getattr(obj, "data", None)), **_game_properties(obj)}
        if found:
            gamedata.apply_game_data(obj, canonical(from_dcc_properties(found)))
            for idblock in (obj, getattr(obj, "data", None)):
                for key in list(_game_properties(idblock)):
                    del idblock[key]
    suns = [o for o in new if o.type == "LIGHT" and o.data.type == "SUN"]
    if len(suns) == 1 and rig.find_sun(context.scene) is None:
        suns[0].data.parity.is_sun = True
    return new


def convert(path: str, out: str, config: ProjectConfig | None = None):
    """Import path into an empty scene and export it as Parity USD; returns
    the validation report."""
    from . import export
    cfg = config or ProjectConfig.load(find_config(os.path.dirname(os.path.abspath(out))))
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if not hasattr(bpy.types.Material, "parity"):
        import parity_blender
        parity_blender.register()
    scene = bpy.context.scene
    scene.render.fps, scene.render.fps_base = round(cfg.fps), round(cfg.fps) / cfg.fps
    rig.setup_color_management(scene)
    objects = import_model(path)
    if not objects:
        raise RuntimeError(f"{path}: the importer created nothing")
    print(f"[Parity] {os.path.basename(path)}: {len(objects)} object(s) imported")
    return export.export_usd(out, selection=False, config=cfg)


def main() -> None:
    args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if len(args) < 2:
        print("usage: ... -- MODEL OUT.usda [parity.toml]")
        sys.stdout.flush()
        os._exit(2)
    code = 0
    try:
        cfg = ProjectConfig.load(args[2]) if len(args) > 2 else None
        report = convert(args[0], args[1], cfg)
        print(f"[Parity] wrote {args[1]}: {report.summary()}")
    except Exception as exc:  # noqa: BLE001  report and exit non-zero
        import traceback
        traceback.print_exc()
        print(f"[Parity] conversion failed: {exc}")
        code = 1
    sys.stdout.flush()
    os._exit(code)
