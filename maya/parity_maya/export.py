"""One-click export: Maya -> USD with the Parity contract -> validated.

    from parity_maya import export
    report = export.export_usd("/proj/shots/sq01/sh010/anim.usda", selection=True,
                               shot="sh010", sequence="sq01", camera="|shotCam")

Steps
  1. mayaUSDExport with game-friendly options (no subdiv scheme, UVs as 'st',
     colour sets, skeletons and skin, namespaces stripped, cm, Y-up), and every
     Maya material as a UsdPreviewSurface network, assigned per mesh or per
     face (GeomSubsets)
  2. describe the scene (build_spec) and hand it to parity.publish, the same
     post-process the Blender exporter uses:
       Parity materials -> contract + preview networks; any other material
       (standardSurface, lambert, blinn...) read into the contract from the
       network mayaUSD wrote, occlusion/roughness/metallic packed into an ORM
       texture; bound where Maya assigned it
       game_* Maya attributes -> typed, canonical game:* USD attributes
       shot metadata, shot camera flag, frame rate and range
       the lighting rig
  3. run the validator and write an HTML report next to the file
"""
from __future__ import annotations

import os

from pxr import Sdf, Tf, Usd, UsdShade

from maya import cmds
from parity.config import ProjectConfig, find_config
from parity.images import ImageReadError
from parity.ingest import relative_assets
from parity.materials import (
    material_bindings,
    pack_orm,
    read_material,
    remove_materials,
    unreadable_network,
)
from parity.publish import PublishSpec, post_process
from parity.validate import validate

from . import gamedata, lights, rig, shader, surfaces

MAYA_FPS = {"game": 15, "film": 24, "pal": 25, "ntsc": 30, "show": 48, "palf": 50, "ntscf": 60}

# Flags newer mayaUSD versions understand; dropped one at a time on older ones.
OPTIONAL_FLAGS = ("defaultPrim", "unit", "upAxis", "exportComponentTags", "exportMaterialCollections",
                  "convertMaterialsTo", "exportRelativeTextures")
DEFAULT_SHADING_GROUP = "initialShadingGroup"       # lambert1: Maya's "no material"


def maya_fps() -> float:
    unit = cmds.currentUnit(query=True, time=True)
    if unit in MAYA_FPS:
        return float(MAYA_FPS[unit])
    if unit.endswith("fps"):
        return float(unit[:-3])
    raise ValueError(f"unsupported Maya time unit {unit}")


def prim_path(dag: str) -> Sdf.Path:
    """DAG path -> prim path, matching mayaUSD with stripNamespaces and
    mergeTransformAndShape."""
    parts = [p.split(":")[-1] for p in dag.strip("|").split("|") if p]
    return Sdf.Path("/" + "/".join(parts))


def preflight(cfg: ProjectConfig) -> list[str]:
    problems = []
    if cmds.currentUnit(query=True, linear=True) != "cm":
        problems.append("Scene linear unit is not centimetres.")
    if abs(maya_fps() - cfg.fps) > 1e-3:
        problems.append(f"Scene frame rate {maya_fps():g} != project {cfg.fps:g} fps.")
    if cmds.upAxis(query=True, axis=True).upper() != cfg.up_axis.upper():
        problems.append(f"Scene up axis is not {cfg.up_axis}.")
    return problems


def _run_mayausd_export(path: str, flags: dict) -> None:
    flags = dict(flags)
    while True:
        try:
            cmds.mayaUSDExport(file=path, **flags)
            return
        except TypeError as exc:  # "Invalid flag 'unit'" on older mayaUSD
            bad = next((f for f in OPTIONAL_FLAGS if f in flags and f in str(exc)), None)
            if bad is None:
                raise
            cmds.warning(f"mayaUSD doesn't support -{bad}; exporting without it")
            flags.pop(bad)


def export_usd(path: str, selection: bool = True, shot: str | None = None, sequence: str | None = None,
               camera: str | None = None, frame_range: tuple[float, float] | None = None,
               animation: bool = True, config: ProjectConfig | None = None, report_html: bool = True):
    cmds.loadPlugin("mayaUsdPlugin", quiet=True)
    cfg = config or ProjectConfig.load(find_config(os.path.dirname(os.path.abspath(path))))
    for p in preflight(cfg):
        cmds.warning(f"Parity preflight: {p}")

    if not selection and not (shot or sequence or camera):
        # a shot imported with parity_maya.importer: its camera carries the shot's name and sequence
        tagged = sorted(set(cmds.ls("*.parityShot", objectsOnly=True, long=True) or []))
        if tagged:
            camera = tagged[0]
            shot = cmds.getAttr(f"{camera}.parityShot")
            if cmds.attributeQuery("paritySequence", node=camera, exists=True):
                sequence = cmds.getAttr(f"{camera}.paritySequence")
    roots = cmds.ls(selection=True, long=True, type="transform") if selection else \
        cmds.ls(assemblies=True, long=True, type="transform")
    # never export Maya's persp/top/front/side cameras
    roots = [r for r in roots if not (cmds.listRelatives(r, shapes=True, type="camera")
                                      and cmds.camera(r, query=True, startupCamera=True))]
    if camera and cmds.ls(camera, long=True)[0] not in roots:
        roots.append(cmds.ls(camera, long=True)[0])
    if not roots:
        raise RuntimeError("Nothing to export")
    if frame_range is None:
        frame_range = (cmds.playbackOptions(query=True, minTime=True), cmds.playbackOptions(query=True, maxTime=True))

    flags = dict(
        selection=True, exportUVs=True, exportSkels="auto", exportSkin="auto", exportBlendShapes=True,
        exportColorSets=True, exportDisplayColor=False, defaultMeshScheme="none", shadingMode="useRegistry",
        convertMaterialsTo=["UsdPreviewSurface"], exportRelativeTextures="absolute", stripNamespaces=True, mergeTransformAndShape=True, exportInstances=True, staticSingleSample=True,
        defaultUSDFormat="usda", defaultPrim=prim_path(roots[0]).name, unit="cm", upAxis="y",
    )
    if animation:
        flags.update(frameRange=frame_range, frameStride=1.0)

    previous = cmds.ls(selection=True, long=True)
    cmds.select(roots, replace=True)
    try:
        _run_mayausd_export(path, flags)
    finally:
        if previous:
            cmds.select(previous, replace=True)
        else:
            cmds.select(clear=True)

    stage = Usd.Stage.Open(path)
    _post_process(stage, roots, cfg, shot, sequence, camera, frame_range if animation else None, path)
    stage.GetRootLayer().Save()

    report = validate(stage, cfg)
    if report_html:
        with open(os.path.splitext(path)[0] + ".parity.html", "w") as f:
            f.write(report.to_html())
    print(report.to_text())
    return report


def maya_source() -> str:
    try:
        usd = cmds.pluginInfo("mayaUsdPlugin", query=True, version=True)
    except Exception:  # noqa: BLE001
        usd = "?"
    return f"maya {cmds.about(version=True)} / mayaUSD {usd}"


def _surface_shader(sg: str) -> str | None:
    return next(iter(cmds.listConnections(f"{sg}.surfaceShader", source=True, destination=False) or []), None)


def _shading_groups(roots) -> dict[str, tuple[str, str | None]]:
    """The name mayaUSD gives each shading group's material (the group's own,
    or failing that its surface shader's, without namespaces) -> (shading
    group, surface shader)."""
    shapes = [s for s in cmds.listRelatives(roots, allDescendents=True, fullPath=True, type="mesh") or []
              if not cmds.getAttr(f"{s}.intermediateObject")]
    groups = {sg: _surface_shader(sg) for s in shapes for sg in cmds.listConnections(s, type="shadingEngine") or []}
    names = {}
    for use_shader in (False, True):
        for sg, node in groups.items():
            name = node if use_shader else sg
            if name:
                names.setdefault(Tf.MakeValidIdentifier(name.split(":")[-1]), (sg, node))
    return names


def _material(stage, mat_path: str, node: str | None, texture_root: str, taken: dict, notes: list):
    """The contract for one material mayaUSD exported: a Parity shader's own
    values; standardSurface, aiStandardSurface, openPBRSurface and lambert read
    from Maya (surfaces); any other shader from the network mayaUSD wrote, read
    like another tool's (parity ingest). Its ORM texture is packed."""
    if node and shader.is_parity_material(node):
        return shader.read_material(node, texture_root)
    name = (node or Sdf.Path(mat_path).name).split(":")[-1]
    pm = surfaces.read_surface(node) if node else None
    if pm is None:
        material = UsdShade.Material(stage.GetPrimAtPath(mat_path))
        surfaces.convert_network_colours(material)
        pm = read_material(material)
        if pm is None:
            notes.append(f"{name}: mayaUSD wrote {unreadable_network(material)} for it, which Parity doesn't read, "
                         "so it reaches Unreal without a material")
            return None
        if node:
            surfaces.add_normal_map(pm, node)
    pm.name = name
    if pm.orm_sources:
        try:
            pack_orm(pm, texture_root, taken=taken)
        except ImageReadError as exc:
            notes.append(f"{name}: occlusion/roughness/metallic not packed into ORM ({exc})")
    notes.extend(f"{name}: {n}" for n in pm.notes)
    return pm


def build_spec(stage, roots, shot, sequence, camera, frame_range, path,
               exported: dict[str, list[str]]) -> tuple[PublishSpec, list[str]]:
    """Describe the Maya scene for parity.publish: materials, bindings, game
    data, shot camera and rig, keyed by the prim paths mayaUSD wrote.
    exported: mayaUSD's materials -> the meshes and GeomSubsets it bound them
    to (material_bindings). Returns the spec and notes for the artist."""
    spec = PublishSpec(source=maya_source(), shot=shot, sequence=sequence, frame_range=frame_range)
    notes: list[str] = []
    texture_root = os.path.dirname(os.path.abspath(path))

    groups, taken = _shading_groups(roots), {}
    for mat_path, targets in exported.items():
        name = Sdf.Path(mat_path).name
        sg, node = groups.get(name, (None, None))
        if DEFAULT_SHADING_GROUP in (sg, name):
            continue
        pm = _material(stage, mat_path, node, texture_root, taken, notes)
        if pm is not None:
            spec.materials[sg or mat_path] = pm
            spec.bindings += [(t, sg or mat_path) for t in targets]

    transforms = (cmds.listRelatives(roots, allDescendents=True, fullPath=True, type="transform") or []) + roots
    for node in transforms:
        data = gamedata.read_game_data(node)
        if data:
            spec.game_data[str(prim_path(node))] = data

    if camera:
        cam_xform = cmds.ls(camera, long=True)[0]
        if cmds.nodeType(cam_xform) == "camera":
            cam_xform = cmds.listRelatives(cam_xform, parent=True, fullPath=True)[0]
        spec.camera = str(prim_path(cam_xform))

    # lighting usually lives in its own layer, so only export a rig the scene has
    if rig.find_sun():
        spec.rig = rig.read_rig()                   # Maya's world: publish turns it into the project's
        spec.rig_up_axis = cmds.upAxis(query=True, axis=True).upper()
    return spec, notes


def _drop_rig_sun(stage) -> None:
    """publish writes the rig's own sun; the light mayaUSD exported for it
    would be a second sun in Unreal (the Blender exporter does the same)."""
    sun = rig.find_sun()
    if not sun:
        return
    path = prim_path(cmds.listRelatives(sun, parent=True, fullPath=True)[0])
    if stage.GetPrimAtPath(path):
        stage.RemovePrim(path)


def _post_process(stage, roots, cfg, shot, sequence, camera, frame_range, path):
    _drop_rig_sun(stage)
    _, light_notes = lights.size_from_scale(stage, prim_path)     # before publish folds normalize by area
    default = stage.GetDefaultPrim()
    if not default:
        default = next((stage.GetPrimAtPath(prim_path(r)) for r in roots if stage.GetPrimAtPath(prim_path(r))), None)
    if default:
        stage.SetDefaultPrim(default)
    exported = material_bindings(stage)
    spec, notes = build_spec(stage, roots, shot, sequence, camera, frame_range, path, exported)
    remove_materials(stage, exported)              # publish authors every material, the contract's way
    result = post_process(stage, spec, cfg, path)
    relative_assets(stage.GetRootLayer(), os.path.dirname(os.path.abspath(path)))
    for w in light_notes + notes + result.warnings:
        cmds.warning(f"Parity: {w}")
    return result
