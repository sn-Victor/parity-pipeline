"""Import a Parity USD (from Maya, Blender, or the sample data) into Blender
with the contract, game data, rig and shot intact.

    from parity_blender import importer
    importer.import_usd("/proj/assets/door.usda")

Steps
  1. a flattened copy of the stage rebased to Blender's convention (Z-up, the
     scene's unit scale) with parity.rebase, so objects come in with clean
     transforms and real sizes (Blender's importer would otherwise scale root
     objects); every prim tagged with its path, and typeless prims (which
     Blender's importer drops) made Scopes tagged with their real type
  2. Blender's USD importer reads the copy
  3. Parity materials from the contract (not the preview network), game data
     from game:* attributes, the rig onto the imported sun, the shot camera

Exporting the result again gives Unreal exactly what the original file did
(`parity match original.usda reexport.usda`), which is how the Maya -> Blender
hand-off is tested.
"""
from __future__ import annotations

import os
import re

import bpy
from pxr import Sdf, Usd, UsdGeom, UsdLux, UsdShade

from parity.cameras import shot_camera
from parity.gamedata import read_game_data
from parity.lighting import exporter_of, find_sun, read_rig, to_blender_importer
from parity.materials import in_shading_network, read_material
from parity.rebase import rebased_file
from parity.schema import SHOT_LAYER_KEY

from . import gamedata, materials, rig
from .export import TYPE_ATTR, TYPE_PROP, supported_options

PATH_PROP = "parity_path"
PATH_ATTR = f"userProperties:{PATH_PROP}"

IMPORT_OPTIONS = dict(
    import_cameras=True, import_curves=True, import_lights=True, import_materials=True, import_meshes=True,
    import_skeletons=True, import_blendshapes=True, import_subdiv=False, import_subdivision=False,
    set_frame_range=True, import_usd_preview=True, set_material_blend=True, create_world_material=False,
    merge_parent_xform=False, apply_unit_conversion_scale=False, scale=1.0, read_mesh_uvs=True,
    read_mesh_colors=False, attr_import_mode="USER", property_import_mode="USER", import_visible_only=True,
    import_textures_mode="IMPORT_NONE", mtl_name_collision_mode="MAKE_UNIQUE",
)


def _tag_prims(stage: Usd.Stage) -> None:
    """Tag prims so the objects Blender makes can be traced back to them."""
    for prim in list(stage.Traverse()):
        if in_shading_network(prim) or prim.IsA(UsdGeom.Subset):
            continue
        prim.CreateAttribute(PATH_ATTR, Sdf.ValueTypeNames.String, custom=True).Set(str(prim.GetPath()))
        if prim.GetTypeName() in ("", "Scope"):    # Blender makes empties for Scopes; the exporter restores the type
            prim.CreateAttribute(TYPE_ATTR, Sdf.ValueTypeNames.String, custom=True).Set(str(prim.GetTypeName()))
            prim.SetTypeName("Scope")


def _take_property(obj, prop: str):
    """Pop a property Blender imported from userProperties:<prop>. It lands on
    the object for Xform/Scope prims and on the object data for Mesh, Camera
    and Light prims, under a name that varies between Blender versions."""
    value = None
    for idblock in (obj, obj.data):
        if idblock is None:
            continue
        for key in [k for k in (prop, f"userProperties:{prop}", f"parity:{prop}") if k in idblock]:
            value = idblock[key] if value is None else value
            del idblock[key]
    return value


def _base_name(name: str) -> str:
    return re.sub(r"\.\d{3,}$", "", name)


def import_usd(path: str, context=None) -> dict:
    context = context or bpy.context
    scene = context.scene
    path = os.path.abspath(bpy.path.abspath(path))
    src = Usd.Stage.Open(path)
    if src is None:
        raise RuntimeError(f"cannot open {path}")

    before_objects = set(bpy.data.objects)
    before_materials = set(bpy.data.materials)
    exporter = exporter_of(src.GetRootLayer())
    blender_convention = exporter is not None and exporter[0] == "blender" and exporter[1] >= (4, 5)

    captured = {}

    def prepare(copy):
        _tag_prims(copy)
        captured["rig"] = read_rig(copy)                  # in Blender's axes, before the light units change
        to_blender_importer(copy, blender_convention)    # Blender's importer reads its exporter's light units
    with rebased_file(src, path, "Z", rig.blender_mpu(scene), edit=prepare) as (blender_stage, tmp):
        bpy.ops.wm.usd_import(filepath=tmp, **supported_options(bpy.ops.wm.usd_import, IMPORT_OPTIONS))
    new_objects = [o for o in bpy.data.objects if o not in before_objects]
    by_path = {}
    for obj in new_objects:
        prim_path = _take_property(obj, PATH_PROP)
        if prim_path:
            by_path[str(prim_path)] = obj
        type_name = _take_property(obj, TYPE_PROP)
        if type_name is not None:
            obj[TYPE_PROP] = str(type_name)
    # empties for prims that only held materials (Scopes) have nothing to carry
    parents = {o.parent for o in new_objects if o.parent is not None}
    for prim_path, obj in list(by_path.items()):
        prim = src.GetPrimAtPath(prim_path)
        if obj.type == "EMPTY" and obj not in parents and not (prim and prim.IsA(UsdGeom.Xformable)):
            del by_path[prim_path]
            bpy.data.objects.remove(obj)
    new_objects = [o for o in bpy.data.objects if o not in before_objects]
    result = {"objects": len(new_objects), "materials": 0, "tagged": 0, "rig": False, "unmatched": []}

    # --- Parity materials, from the contract of the original stage
    imported = {}                     # the material Blender made for each USD material name
    for m in bpy.data.materials:
        base = _base_name(m.name)
        if m not in before_materials and (base not in imported or m.name == base):
            imported[base] = m
    parity_mats = {}
    for prim in src.Traverse():
        pm = read_material(UsdShade.Material(prim)) if prim.IsA(UsdShade.Material) else None
        if pm is None:
            continue
        name = prim.GetName()
        mat = imported.get(name) or bpy.data.materials.new(name)
        mat.name = name
        materials.apply_contract(mat, pm, os.path.dirname(path))
        parity_mats[name] = mat
    for obj in new_objects:
        if obj.type != "MESH":
            continue
        for slot in obj.material_slots:
            if slot.material is not None:
                target = parity_mats.get(_base_name(slot.material.name))
                if target is not None and slot.material != target:
                    slot.material = target
    for m in [m for m in bpy.data.materials if m not in before_materials and m.users == 0]:
        bpy.data.materials.remove(m)
    result["materials"] = len(parity_mats)

    # --- game data
    for prim in src.Traverse():
        data = read_game_data(prim)
        if not data:
            continue
        obj = by_path.get(str(prim.GetPath()))
        if obj is None:
            result["unmatched"].append(str(prim.GetPath()))
            continue
        gamedata.apply_game_data(obj, data)
        result["tagged"] += 1

    # --- lighting rig: flag the imported sun, carry the dome's ambient values
    context.view_layer.update()        # parents' matrix_world, for aiming the sun
    sun_prim = find_sun(src, flagged_only=True)
    if sun_prim is not None:
        blender_rig = captured["rig"]                  # directions in Blender space
        obj = by_path.get(str(sun_prim.GetPath()))
        if obj is not None and obj.type == "LIGHT":
            obj.data.type = "SUN"
            rig.apply_rig(obj, blender_rig)
        else:
            rig.create_rig(scene, blender_rig, set_color_management=False)
        result["rig"] = True
        for prim in src.Traverse():
            if prim.IsA(UsdLux.DomeLight) and str(prim.GetPath()) in by_path:
                bpy.data.objects.remove(by_path.pop(str(prim.GetPath())))
        rig.setup_color_management(scene)

    # --- shot: only a camera the file names as its shot camera
    cam = shot_camera(src, allow_single=False)
    if cam is not None and str(cam.GetPath()) in by_path:
        scene.camera = by_path[str(cam.GetPath())]
        scene.parity.camera = scene.camera
    data = src.GetRootLayer().customLayerData.get(SHOT_LAYER_KEY, {})
    if data.get("shot"):
        scene.parity.shot = data["shot"]
    if data.get("sequence"):
        scene.parity.sequence = data["sequence"]
    fps = src.GetFramesPerSecond() or src.GetTimeCodesPerSecond()
    if fps:
        scene.render.fps, scene.render.fps_base = round(fps), round(fps) / fps
    context.view_layer.update()        # matrix_world of everything moved above
    print(f"[Parity] imported {path}: {result['objects']} objects, {result['materials']} Parity materials, "
          f"{result['tagged']} with game data{', rig' if result['rig'] else ''}")
    return result
