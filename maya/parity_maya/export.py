"""One-click export: Maya -> USD with the Parity contract -> validated.

    from parity_maya import export
    report = export.export_usd("/proj/shots/sq01/sh010/anim.usda", selection=True,
                               shot="sh010", sequence="sq01", camera="|shotCam")

Steps
  1. mayaUSDExport with game-friendly options (no subdiv scheme, UVs as 'st',
     colour sets, skeletons and skin, namespaces stripped, cm, Y-up)
  2. describe the scene (build_spec) and hand it to parity.publish, the same
     post-process the Blender exporter uses:
       Parity materials -> contract + preview networks, bound per mesh
       game_* Maya attributes -> typed, canonical game:* USD attributes
       shot metadata, shot camera flag, frame rate and range
       the lighting rig
  3. run the validator and write an HTML report next to the file
"""
from __future__ import annotations

import os

from maya import cmds
from pxr import Sdf, Usd

from parity.config import ProjectConfig, find_config
from parity.publish import PublishSpec, post_process
from parity.validate import validate

from . import gamedata, rig, shader

MAYA_FPS = {"game": 15, "film": 24, "pal": 25, "ntsc": 30, "show": 48, "palf": 50, "ntscf": 60}

# Flags newer mayaUSD versions understand; dropped one at a time on older ones.
OPTIONAL_FLAGS = ("defaultPrim", "unit", "upAxis", "exportComponentTags", "exportMaterialCollections")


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
        exportColorSets=True, exportDisplayColor=False, defaultMeshScheme="none", shadingMode="none",
        stripNamespaces=True, mergeTransformAndShape=True, exportInstances=True, staticSingleSample=True,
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


def build_spec(stage, roots, shot, sequence, camera, frame_range, path) -> PublishSpec:
    """Describe the Maya scene for parity.publish: materials, bindings, game
    data, shot camera and rig, keyed by the prim paths mayaUSD wrote."""
    spec = PublishSpec(source=maya_source(), shot=shot, sequence=sequence, frame_range=frame_range)
    texture_root = os.path.dirname(os.path.abspath(path))

    meshes = cmds.listRelatives(roots, allDescendents=True, fullPath=True, type="mesh") or []
    for shape in meshes:
        if cmds.getAttr(f"{shape}.intermediateObject"):
            continue
        xform = cmds.listRelatives(shape, parent=True, fullPath=True)[0]
        node = shader.material_for_mesh(shape)
        if not node or not stage.GetPrimAtPath(prim_path(xform)):
            continue
        if node not in spec.materials:
            spec.materials[node] = shader.read_material(node, texture_root)
        spec.bindings.append((str(prim_path(xform)), node))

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
    return spec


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
    default = stage.GetDefaultPrim()
    if not default:
        default = next((stage.GetPrimAtPath(prim_path(r)) for r in roots if stage.GetPrimAtPath(prim_path(r))), None)
    if default:
        stage.SetDefaultPrim(default)
    spec = build_spec(stage, roots, shot, sequence, camera, frame_range, path)
    result = post_process(stage, spec, cfg, path)
    for w in result.warnings:
        cmds.warning(f"Parity: {w}")
    return result
