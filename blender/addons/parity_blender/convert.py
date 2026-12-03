"""Any format Blender reads -> a Parity USD file (what `parity ingest` runs
for FBX, glTF, OBJ, Alembic, STL and PLY).

    blender -b --factory-startup --python-expr "...; from parity_blender import convert; convert.main()" \
        -- model.fbx out.usda [parity.toml]

Blender's own importer reads the file, then the Parity exporter writes it, so a
model from 3ds Max, Cinema 4D, ZBrush, Substance or SketchUp lands on the same
path as one authored in Blender: baked units and axes, the contract (converted
from the Principled BSDF the importer builds, separate roughness/metallic maps
packed into ORM), game data. Game data comes from Maya-style game_* custom
properties (parity_maya writes these and they survive FBX); a single imported
sun light becomes the lighting rig's sun. glTF stores a camera's field of view
and aspect ratio but no lens: the lens is rebuilt on the project's sensor
width (sensor_width_mm), and the render aspect set to the camera's.
"""
from __future__ import annotations

import json
import math
import os
import struct
import sys

import bpy

from parity.config import ProjectConfig, find_config
from parity.gamedata import canonical, from_dcc_properties
from parity.schema import LightingRig

from . import gamedata, rig

IMPORTERS = {
    ".fbx": ("import_scene", "fbx", {"use_custom_props": True}),
    ".glb": ("import_scene", "gltf", {}),
    ".gltf": ("import_scene", "gltf", {}),
    ".obj": ("wm", "obj_import", {"import_pbr_extensions": True}),
    ".abc": ("wm", "alembic_import", {"as_background_job": False}),
    ".stl": ("wm", "stl_import", {}),
    ".ply": ("wm", "ply_import", {}),
}


def _game_properties(idblock) -> dict:
    if idblock is None:
        return {}
    return {k: idblock[k] for k in idblock.keys() if k.startswith(("game_", "game:"))}  # noqa: SIM118  ID blocks


def read_gltf_json(path: str) -> dict:
    """The JSON part of a .gltf or .glb file."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:4] != b"glTF":
        return json.loads(data.decode("utf-8"))
    length, kind = struct.unpack_from("<II", data, 12)        # the first chunk of a GLB is its JSON
    if kind != 0x4E4F534A:
        raise ValueError(f"{path}: no JSON chunk")
    return json.loads(data[20:20 + length].decode("utf-8"))


def gltf_cameras(path: str, objects: list, scene, sensor_width_mm: float) -> list[str]:
    """Give the cameras Blender imported from a glTF file a lens: glTF keeps
    only the vertical field of view and the aspect ratio, and Blender's
    importer drops the aspect. The lens is rebuilt on sensor_width_mm, and the
    render aspect (which sets Blender's other film dimension) taken from the
    camera, so a camera made on that sensor comes back with its own lens.
    Returns notes."""
    try:
        cameras = read_gltf_json(path).get("cameras", [])
    except (OSError, ValueError) as exc:
        return [f"camera lens left as imported: {exc}"]
    notes, aspects = [], []
    for obj in objects:
        if obj.type != "CAMERA":
            continue
        cam = obj.data
        if cam.animation_data is not None:
            notes.append(f"{obj.name}: an animated field of view is left as imported")
            continue
        if cam.type == "ORTHO":
            match = [c for c in cameras if c.get("type") == "orthographic" and c.get("name", "Camera") == cam.name]
            o = (match or [{}])[0].get("orthographic", {})
            if o.get("ymag"):
                aspects.append((obj, o["xmag"] / o["ymag"]))
            continue
        match = [c for c in cameras if c.get("type") == "perspective"
                 and abs(c["perspective"]["yfov"] - cam.angle_y) < 1e-5]
        if len(match) > 1:
            match = [c for c in match if c.get("name", "Camera") == cam.name.split(".")[0]] or match
        if not match:
            continue
        persp = match[0]["perspective"]
        render = scene.render
        aspect = persp.get("aspectRatio") or (render.resolution_x * render.pixel_aspect_x) /             (render.resolution_y * render.pixel_aspect_y)
        height = sensor_width_mm / aspect
        cam.lens_unit = "MILLIMETERS"
        cam.sensor_fit = "HORIZONTAL"
        cam.sensor_width, cam.sensor_height = sensor_width_mm, height
        cam.lens = (height / 2.0) / math.tan(persp["yfov"] / 2.0)
        if persp.get("aspectRatio"):
            aspects.append((obj, persp["aspectRatio"]))
    if aspects:
        shot = next((a for o, a in aspects if o == scene.camera), aspects[0][1])
        render = scene.render
        render.pixel_aspect_x = render.pixel_aspect_y = 1.0
        render.resolution_y = max(1, round(render.resolution_x / shot))
        if any(abs(a - shot) > 1e-4 for _, a in aspects):
            notes.append(f"cameras have different aspect ratios; the render uses {shot:.4g}")
    return notes


# Principled inputs that read data, not colour; formats without colour spaces
# (OBJ, FBX) leave the importer guessing, and Blender's OBJ importer guesses sRGB
DATA_SOCKETS = ("Roughness", "Metallic", "Normal", "Specular IOR Level", "IOR", "Coat Weight")
COLOUR_SOCKETS = ("Base Color", "Emission Color", "Subsurface Color", "Specular Tint", "Coat Tint", "Sheen Tint")


def _upstream_images(socket) -> set:
    found, stack = set(), [socket] if socket is not None and socket.is_linked else []
    while stack:
        for link in stack.pop().links:
            node = link.from_node
            if node.type == "TEX_IMAGE" and node.image is not None:
                found.add(node.image)
            stack += [i for i in node.inputs if i.is_linked]
    return found


def raw_data_maps(materials) -> list[str]:
    """Images feeding only data inputs of these materials' Principled BSDFs
    read as data (Non-Color): a roughness map is not a colour. Returns their
    names."""
    data, colour = set(), set()
    for mat in materials:
        tree = getattr(mat, "node_tree", None)
        for node in (tree.nodes if tree is not None else ()):
            if node.type == "BSDF_PRINCIPLED":
                for name in DATA_SOCKETS:
                    data |= _upstream_images(node.inputs.get(name))
                for name in COLOUR_SOCKETS:
                    colour |= _upstream_images(node.inputs.get(name))
    changed = []
    for image in data - colour:
        cs = image.colorspace_settings
        if not cs.is_data and not image.is_float:
            cs.name = "Non-Color"
            changed.append(image.name)
    return sorted(changed)


def import_model(path: str, context=None, options: dict | None = None, config: ProjectConfig | None = None) -> list:
    """Import path with Blender's importer for its format (options override
    its settings); map game_* custom properties to Parity game data; give
    glTF cameras a lens. Returns the new objects."""
    context = context or bpy.context
    cfg = config or ProjectConfig()
    ext = os.path.splitext(path)[1].lower()
    if ext not in IMPORTERS:
        raise ValueError(f"no importer for {ext} (supported: {', '.join(IMPORTERS)})")
    module, name, defaults = IMPORTERS[ext]
    operator = getattr(getattr(bpy.ops, module), name)
    props = operator.get_rna_type().properties
    before, before_mats = set(bpy.data.objects), set(bpy.data.materials)
    operator(filepath=path, **{k: v for k, v in {**defaults, **(options or {})}.items() if k in props})
    new = [o for o in bpy.data.objects if o not in before]
    raw_data_maps([m for m in bpy.data.materials if m not in before_mats])
    for obj in new:
        found = {**_game_properties(getattr(obj, "data", None)), **_game_properties(obj)}
        if found:
            gamedata.apply_game_data(obj, canonical(from_dcc_properties(found)))
            for idblock in (obj, getattr(obj, "data", None)):
                for key in list(_game_properties(idblock)):
                    del idblock[key]
    suns = [o for o in new if o.type == "LIGHT" and o.data.type == "SUN"]
    for sun in suns:               # no format here stores a sun's disk size: the project's, not Blender's default
        sun.data.angle = math.radians(LightingRig().sun_angle)
    if suns and rig.find_sun(context.scene) is None:
        max(suns, key=lambda o: o.data.energy).data.parity.is_sun = True     # the key light, as parity.lighting
    if ext in (".gltf", ".glb"):
        for note in gltf_cameras(path, new, context.scene, cfg.sensor_width_mm):
            print(f"[Parity] {note}")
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
    objects = import_model(path, config=cfg)
    if not objects:
        raise RuntimeError(f"{path}: the importer created nothing")
    print(f"[Parity] {os.path.basename(path)}: {len(objects)} object(s) imported")
    return export.export_usd(out, selection=False, config=cfg, rename_invalid=True)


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
