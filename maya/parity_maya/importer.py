"""Import a Parity USD (from Blender, another Maya scene, or the sample data)
into Maya with the contract, game data, rig and shot intact.

    from parity_maya import importer
    importer.import_usd("/proj/assets/crate_from_blender.usda")

The counterpart of parity_blender.importer, so files move Maya <-> Blender in
both directions:
  1. a flattened copy of the stage baked into the Maya scene's convention (up
     axis, centimetres) with parity.rebase, so nothing arrives on a scaled root
  2. mayaUSDImport
  3. a Parity GLSLShader material per contract material, assigned per mesh or
     per face (GeomSubsets); game_* attributes from game:*; the rig; the camera
"""
from __future__ import annotations

import os

from maya import cmds
from pxr import Usd, UsdGeom

from parity.cameras import shot_camera, unwrap_degrees
from parity.gamedata import read_game_data
from parity.lighting import find_sun, read_rig
from parity.materials import binding_targets, bound_material, read_material
from parity.rebase import rebased_file
from parity.schema import SHOT_LAYER_KEY

from . import gamedata, lights, rig, shader


def dag_path(prim_path: str) -> str:
    """Prim path -> the long DAG path mayaUSD gives it (no namespaces)."""
    return "|" + "|".join(p for p in str(prim_path).split("/") if p)


def _node(prim_path: str) -> str | None:
    found = cmds.ls(dag_path(prim_path), long=True) or []
    return found[0] if found else None


def face_ranges(indices) -> list[str]:
    """[0, 1, 2, 5, 7, 8] -> ['f[0:2]', 'f[5]', 'f[7:8]'] (one Maya component per run)."""
    out = []
    run = []
    for i in sorted(set(int(i) for i in indices)):
        if run and i != run[-1] + 1:
            out.append(f"f[{run[0]}:{run[-1]}]" if len(run) > 1 else f"f[{run[0]}]")
            run = []
        run.append(i)
    if run:
        out.append(f"f[{run[0]}:{run[-1]}]" if len(run) > 1 else f"f[{run[0]}]")
    return out


def _assign(pm_node: str, prim: Usd.Prim) -> None:
    """Assign to the whole mesh, or to the faces of a GeomSubset."""
    sg = (cmds.listConnections(f"{pm_node}.outColor", type="shadingEngine") or [None])[0]
    if sg is None:
        return
    if prim.IsA(UsdGeom.Subset):
        mesh = _node(str(prim.GetParent().GetPath()))
        faces = UsdGeom.Subset(prim).GetIndicesAttr().Get() or []
        if mesh and faces:
            cmds.sets([f"{mesh}.{r}" for r in face_ranges(faces)], edit=True, forceElement=sg)
    else:
        node = _node(str(prim.GetPath()))
        if node:
            cmds.sets(node, edit=True, forceElement=sg)


def unwrap_rotation_curves(curves) -> int:
    """mayaUSD keys a rotation it decomposes from the matrix in 0..360, so a
    door keyed 0 -> -95 degrees comes in as 0 -> 265 and swings the long way
    round (it ends where it should, so a still frame can't tell). Each key is
    moved by whole turns to within 180 degrees of the one before, as the camera
    bake does. Returns the keys moved."""
    moved = 0
    for curve in curves:
        values = cmds.keyframe(curve, query=True, valueChange=True) or []
        for i, (old, new) in enumerate(zip(values, unwrap_degrees(values))):
            if abs(old - new) > 1e-6:
                cmds.keyframe(curve, edit=True, index=(i, i), absolute=True, valueChange=new)
                moved += 1
    return moved


SHOT_ATTRS = {"parityShot": "shot", "paritySequence": "sequence"}     # on the imported shot camera


def import_usd(path: str) -> dict:
    cmds.loadPlugin("mayaUsdPlugin", quiet=True)
    path = os.path.abspath(path)
    src = Usd.Stage.Open(path)
    if src is None:
        raise RuntimeError(f"cannot open {path}")
    up = cmds.upAxis(query=True, axis=True).upper()
    curves_before = set(cmds.ls(type="animCurveTA") or [])
    with rebased_file(src, path, up, 0.01) as (maya_stage, tmp):
        cmds.mayaUSDImport(file=tmp, primPath="/", readAnimData=True, shadingMode=[["none", "default"]])
    unwrapped = unwrap_rotation_curves([c for c in cmds.ls(type="animCurveTA") or [] if c not in curves_before])
    lights.scale_from_size(maya_stage, _node)          # mayaUSD drops a rect light's width and height
    result = {"materials": 0, "tagged": 0, "rig": False, "unmatched": [], "rotation_keys_unwrapped": unwrapped}

    # materials: one Parity shader per contract, assigned where the USD binds it
    created = {}                    # material path -> shader node (None: not a contract material)
    for prim in src.Traverse():
        if not prim.IsA(UsdGeom.Mesh):
            continue
        for t in binding_targets(prim):
            mat = bound_material(t)
            if not mat:
                continue
            key = str(mat.GetPath())
            if key not in created:
                pm = read_material(mat)
                if pm is not None:
                    values = dict(pm.values)
                    values.update({slot: f for slot, f in pm.resolved_textures.items() if f})
                    created[key] = shader.create_material(pm.name, **values)
                else:
                    created[key] = None
            if created[key] is not None:
                _assign(created[key], t)
    result["materials"] = sum(1 for n in created.values() if n is not None)

    for prim in src.Traverse():
        data = read_game_data(prim)
        if not data:
            continue
        node = _node(str(prim.GetPath()))
        if node is None:
            result["unmatched"].append(str(prim.GetPath()))
            continue
        gamedata.set_game_data([node], **data)
        result["tagged"] += 1

    sun_prim = find_sun(src, flagged_only=True)
    if sun_prim is not None:
        r = read_rig(maya_stage)                      # already in Maya's up axis
        imported = _node(str(sun_prim.GetPath()))     # the light mayaUSD made from the file's sun
        shape = rig.find_sun()
        if shape is None and imported:
            shape = rig.adopt_rig(imported)           # it becomes the rig's sun, not a second one
        elif imported and imported != cmds.listRelatives(shape, parent=True, fullPath=True)[0]:
            cmds.delete(imported)                     # the scene has a rig sun already
        shape = shape or rig.create_rig()
        rig.ensure_rig_attrs(shape)                   # a rig from an older version lacks the newer attributes
        xform = cmds.listRelatives(shape, parent=True, fullPath=True)[0]
        cmds.setAttr(f"{shape}.color", *r.sun_color, type="double3")
        cmds.setAttr(f"{shape}.intensity", r.sun_intensity)
        cmds.setAttr(f"{shape}.paritySkyColor", *r.sky_color, type="float3")
        cmds.setAttr(f"{shape}.parityGroundColor", *r.ground_color, type="float3")
        cmds.setAttr(f"{shape}.parityExposure", r.exposure)
        cmds.setAttr(f"{shape}.{rig.SUN_ANGLE_ATTR}", r.sun_angle)
        aim = cmds.angleBetween(euler=True, vector1=(0, 0, 1), vector2=r.sun_direction)
        cmds.xform(xform, rotation=aim, worldSpace=True)
        rig.sync()
        result["rig"] = True

    cam = shot_camera(src, allow_single=False)
    if cam is not None and _node(str(cam.GetPath())):
        result["camera"] = _node(str(cam.GetPath()))
        # the shot's name and sequence ride on its camera, so exporting the scene again keeps them
        shot_data = src.GetRootLayer().customLayerData.get(SHOT_LAYER_KEY, {})
        for attr, key in SHOT_ATTRS.items():
            if shot_data.get(key):
                if not cmds.attributeQuery(attr, node=result["camera"], exists=True):
                    cmds.addAttr(result["camera"], longName=attr, dataType="string")
                cmds.setAttr(f"{result['camera']}.{attr}", shot_data[key], type="string")
                result[key] = shot_data[key]
    if src.HasAuthoredTimeCodeRange():
        cmds.playbackOptions(minTime=src.GetStartTimeCode(), maxTime=src.GetEndTimeCode())
    print(f"[Parity] imported {path}: {result}")
    return result
