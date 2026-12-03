"""One-click export: Blender -> USD with the Parity contract -> validated.

    from parity_blender import export
    report = export.export_usd("/proj/shots/sq01/sh010/anim.usda", selection=True,
                               shot="sh010", sequence="sq01", camera=bpy.data.objects["shotCam"])

Steps
  1. Blender's USD exporter in its *native* convention (Z-up, Blender units,
     matrix xform ops, transform and shape merged like mayaUSD's
     mergeTransformAndShape, UVs as 'st', no subdivision scheme, no root prim).
     Blender's own unit/axis "conversion" is deliberately not used: it puts
     rotate(-90)/scale(100) on the root prims, which Unreal imports as tiny
     meshes on scaled actors.
  2. describe the scene (build_spec): Parity materials per mesh or GeomSubset,
     game data per object, shot camera, the rig (in Blender's world). Before
     that, animated objects get their type back: the exporter writes each one
     (mesh, light or camera) as an Xform holding its data
  3. clean up after Blender's exporter (_clean_export): its material prims, the
     sun's light (the rig replaces it), its sun intensity convention (Strength
     / 4) on other suns, empties that stand in for typeless/Scope prims of an
     imported file, its bookkeeping attributes
  4. parity.publish.post_process - the exact post-process the Maya exporter
     uses - bakes units/axes into the data (parity.rebase) and authors the
     contract, game data and rig; then the validator writes an HTML report
"""
from __future__ import annotations

import os

import bpy
from pxr import Usd, UsdGeom, UsdShade

from parity.config import ProjectConfig, find_config
from parity.ingest import fix_names
from parity.lighting import blender_exporter_lights
from parity.materials import binding_targets
from parity.publish import (
    PublishSpec,
    is_static_group,
    post_process,
    retype_merged_prims,
)
from parity.validate import validate

from . import gamedata, materials, rig

NAME_ATTR = "userProperties:blender:object_name"
DATA_ATTR = "userProperties:blender:data_name"
BLENDER_PREFIX = "userProperties:blender:"
PARITY_PREFIX = "userProperties:parity_"     # the add-on's own bookkeeping properties
# the original type of a typeless/Scope prim that an imported file's empty stands in for
TYPE_PROP = "parity_prim_type"
TYPE_ATTR = f"userProperties:{TYPE_PROP}"

# What we ask Blender's exporter for. Options a given Blender version doesn't
# have are dropped (and the post-process covers for them where it matters).
EXPORT_OPTIONS = dict(
    export_animation=True, export_uvmaps=True, rename_uvmaps=True, export_normals=True,
    export_materials=True, generate_preview_surface=False, generate_materialx_network=False,
    export_textures=False, export_textures_mode="KEEP", relative_paths=True,
    export_subdivision="TESSELLATE", evaluation_mode="VIEWPORT", export_mesh_colors=False,
    export_armatures=True, only_deform_bones=True, export_shapekeys=True, use_instancing=False,
    convert_orientation=False, convert_scene_units="METERS", xform_op_mode="MAT", merge_parent_xform=True,
    root_prim_path="", export_custom_properties=True, author_blender_name=True, convert_world_material=False,
    allow_unicode=False, export_meshes=True, export_lights=True, export_cameras=True, export_curves=False,
    export_points=False, export_volumes=False, export_hair=False, triangulate_meshes=False,
)


def supported_options(operator, wanted: dict) -> dict:
    """The entries of wanted that this Blender version's operator accepts."""
    props = operator.get_rna_type().properties
    out = {}
    for key, value in wanted.items():
        if key not in props:
            continue
        p = props[key]
        if p.type == "ENUM" and value not in {i.identifier for i in p.enum_items}:
            continue
        out[key] = value
    return out


def preflight(scene, cfg: ProjectConfig) -> list[str]:
    problems = []
    fps = scene.render.fps / scene.render.fps_base
    if abs(fps - cfg.fps) > 1e-3:
        problems.append(f"Scene frame rate {fps:g} != project {cfg.fps:g} fps.")
    if scene.unit_settings.system == "NONE":
        problems.append("Scene unit system is None; Parity assumes 1 Blender unit = Unit Scale metres.")
    if not rig.color_management_ok(scene):
        problems.append("View transform is not 'Standard': the Parity viewport won't match Unreal "
                        "(Parity > Create Lighting Rig fixes it).")
    return problems


def _root_objects(objects) -> list:
    chosen = set(objects)
    return [o for o in objects if o.parent is None or o.parent not in chosen]


def usd_type(obj) -> str | None:
    """The prim type Blender's exporter gives an object's data."""
    if obj is None:
        return None
    if obj.type in ("MESH", "CAMERA"):
        return {"MESH": "Mesh", "CAMERA": "Camera"}[obj.type]
    if obj.type == "LIGHT":
        light = obj.data
        if light.type == "AREA":
            return "DiskLight" if light.shape in ("DISK", "ELLIPSE") else "RectLight"
        return {"POINT": "SphereLight", "SPOT": "SphereLight", "SUN": "DistantLight"}.get(light.type)
    return None


def object_prims(stage) -> dict[str, str]:
    """Blender object name -> prim path, from the names Blender authors."""
    out = {}
    for prim in stage.Traverse():
        a = prim.GetAttribute(NAME_ATTR)
        if a and a.HasAuthoredValue() and not prim.IsA(UsdShade.Material):
            out.setdefault(a.Get(), str(prim.GetPath()))
    return out


def build_spec(stage, objects, scene, prims: dict[str, str], shot=None, sequence=None, camera=None,
               frame_range=None, path=None) -> PublishSpec:
    """Describe the Blender scene for parity.publish, keyed by the prim paths
    Blender's exporter wrote (prims: object_prims(stage))."""
    spec = PublishSpec(source=f"blender {bpy.app.version_string}", shot=shot, sequence=sequence,
                       frame_range=frame_range)
    texture_root = os.path.dirname(os.path.abspath(path)) if path else None

    # materials: each mesh/subset Blender bound gets the contract of its Blender material
    usd_to_blender = {}
    for prim in stage.Traverse():
        if prim.IsA(UsdShade.Material):
            a = prim.GetAttribute(DATA_ATTR)
            usd_to_blender[str(prim.GetPath())] = a.Get() if a and a.HasAuthoredValue() else prim.GetName()
    for prim in stage.Traverse():
        if not prim.IsA(UsdGeom.Mesh):
            continue
        for t in binding_targets(prim):
            rel = UsdShade.MaterialBindingAPI(t).GetDirectBindingRel()
            bound = rel.GetTargets() if rel else []
            mat_name = usd_to_blender.get(str(bound[0])) if bound else None
            mat = bpy.data.materials.get(mat_name) if mat_name else None
            if mat is None:
                continue
            if mat.name not in spec.materials:
                spec.materials[mat.name] = materials.read_material(mat, texture_root)
            spec.bindings.append((str(t.GetPath()), mat.name))

    # game data (publish drops what is left at the defaults), the shot camera, the rig
    for obj in objects:
        if obj.name in prims:
            spec.game_data[prims[obj.name]] = gamedata.read_game_data(obj)
    if camera is not None and camera.name in prims:
        spec.camera = prims[camera.name]
    if rig.find_sun(scene) is not None:
        spec.rig, spec.rig_up_axis = rig.read_rig(scene), "Z"     # publish turns it into the project's world
    return spec


def _clean_export(stage, prims: dict[str, str], sun) -> list[str]:
    """Remove what Blender's exporter writes that isn't scene data (after
    build_spec has read it). Returns warnings."""
    warnings = []
    remove = set()
    for prim in list(stage.Traverse()):
        if prim.IsA(UsdShade.Material):           # publish binds Parity materials instead
            parent = prim.GetParent()
            remove.add(str(parent.GetPath() if parent.GetTypeName() == "Scope" else prim.GetPath()))
    if sun is not None and sun.name in prims:   # publish writes the rig's own sun
        remove.add(prims[sun.name])
    for path in sorted(remove):
        if stage.GetPrimAtPath(path):
            stage.RemovePrim(path)
    blender_exporter_lights(stage)              # other suns: Strength, as the rig's sun has it
    for prim in list(stage.Traverse()):
        type_attr = prim.GetAttribute(TYPE_ATTR)
        if type_attr and type_attr.HasAuthoredValue():
            type_name = type_attr.Get()
            if is_static_group(prim):           # only an identity transform can be dropped
                for op in UsdGeom.Xformable(prim).GetOrderedXformOps():
                    prim.RemoveProperty(op.GetAttr().GetName())
                if prim.HasAttribute("xformOpOrder"):
                    prim.RemoveProperty("xformOpOrder")
                prim.SetTypeName(type_name)
            else:
                warnings.append(f"{prim.GetPath()} was a {type_name or 'typeless'} prim but now has a transform")
        for attr in prim.GetAuthoredAttributes():
            if attr.GetName().startswith((BLENDER_PREFIX, PARITY_PREFIX)):
                prim.RemoveProperty(attr.GetName())
    return warnings


def export_usd(path: str, selection: bool = True, shot: str | None = None, sequence: str | None = None,
               camera=None, frame_range: tuple[float, float] | None = None, animation: bool = True,
               config: ProjectConfig | None = None, report_html: bool = True, context=None,
               rename_invalid: bool = False):
    """rename_invalid: give prims the project's naming rule rejects a valid
    name instead of failing validation (parity ingest does, for files made
    elsewhere)."""
    context = context or bpy.context
    scene = context.scene
    context.view_layer.update()        # matrix_world (the rig, cameras) must be current
    path = os.path.abspath(bpy.path.abspath(path))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cfg = config or ProjectConfig.load(find_config(os.path.dirname(path)))
    for p in preflight(scene, cfg):
        print(f"[Parity] preflight: {p}")

    camera = camera or scene.parity.camera or (scene.camera if shot or scene.parity.shot else None)
    view_layer = context.view_layer
    if selection:
        objects = list(context.selected_objects)
        if camera is not None and camera not in objects:
            objects.append(camera)
    else:
        objects = [o for o in scene.objects if o.visible_get(view_layer=view_layer)]
    if not objects:
        raise RuntimeError("Nothing to export")
    if frame_range is None:
        frame_range = (float(scene.frame_start), float(scene.frame_end))
    shot = shot or scene.parity.shot or None
    sequence = sequence or scene.parity.sequence or None

    chosen = set(objects)
    saved_sel = {o: o.select_get(view_layer=view_layer) for o in scene.objects}
    saved_range = (scene.frame_start, scene.frame_end)
    try:
        for o in scene.objects:
            o.select_set(o in chosen, view_layer=view_layer)
        scene.frame_start, scene.frame_end = int(frame_range[0]), int(frame_range[1])
        options = supported_options(bpy.ops.wm.usd_export, dict(EXPORT_OPTIONS, export_animation=animation))
        with context.temp_override(scene=scene, view_layer=view_layer):
            bpy.ops.wm.usd_export(filepath=path, selected_objects_only=True, **options)
    finally:
        scene.frame_start, scene.frame_end = saved_range
        for o, sel in saved_sel.items():
            try:
                o.select_set(sel, view_layer=view_layer)
            except RuntimeError:
                pass

    stage = Usd.Stage.Open(path)
    # Blender units are scale_length metres; what the exporter calls "metres"
    UsdGeom.SetStageMetersPerUnit(stage, rig.blender_mpu(scene))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    prims = object_prims(stage)
    # its exporter writes every animated object as an Xform holding the object's data
    retype_merged_prims(stage, {path: kind for name, path in prims.items()
                                if (kind := usd_type(bpy.data.objects.get(name)))})
    sun = rig.find_sun(scene)
    default = next((prims[o.name] for o in _root_objects([o for o in objects if o is not sun]) if o.name in prims),
                   None)
    if default:
        stage.SetDefaultPrim(stage.GetPrimAtPath(default))
    spec = build_spec(stage, objects, scene, prims, shot, sequence, camera, frame_range if animation else None, path)
    warnings = _clean_export(stage, prims, sun)
    result = post_process(stage, spec, cfg, path)
    if rename_invalid:
        warnings += [f"renamed {r}" for r in fix_names(stage, cfg.prim_name_regex)]
    for w in warnings + result.warnings:
        print(f"[Parity] {w}")
    stage.GetRootLayer().Save()

    report = validate(stage, cfg)
    if report_html:
        with open(os.path.splitext(path)[0] + ".parity.html", "w", encoding="utf-8") as f:
            f.write(report.to_html())
    print(report.to_text())
    return report
