"""What Unreal will receive from a stage, independent of the DCC that wrote it.

A manifest is the import result expressed as plain data, in Unreal's own units
and axes (centimetres, Z-up, left-handed, Rotators in degrees):

  actors     every transformable prim: Unreal transform, game data, for
             meshes the asset size in cm, triangle count, material slots
             and whether it carries vertex colours,
             for lights what the light gets (intensity in one form whatever
             the exporter wrote, colour, size in cm, cone)
  materials  every bound Parity material: resolved contract values and the
             master it will be parented to
  lighting   the shared rig, with the sun direction in Unreal space
  shot       the baked Cine Camera (per-frame transform and lens) when present

Two exports give Unreal the same game data exactly when their manifests match,
whatever up axis, units, exporter or DCC produced them:

    parity match exports/crate_maya.usda exports/crate_blender.usda

This is how the pipeline proves "what you do in Blender lands 1:1 in Unreal,
the same as from Maya" without needing either application or the engine.
"""
from __future__ import annotations

import json
import math
import os
from typing import Any

from pxr import Usd, UsdGeom, UsdLux, UsdShade, UsdSkel

from .cameras import bake_shot, is_aimed, shot_camera, stage_units
from .config import ProjectConfig
from .convert import convert_direction, convert_point, rotator_to_axes, usd_matrix_to_ue
from .gamedata import canonical, read_game_data
from .lighting import find_sun, light_values, read_rig
from .materials import binding_targets, bound_material, in_shading_network, master_path, read_material
from .schema import SHOT_LAYER_KEY, SKY_COLOR_ATTR, SUN_ATTR, TEXTURE_INPUTS

MANIFEST_VERSION = 1


def _r(v: float, nd: int = 4) -> float:
    v = round(float(v), nd)
    return 0.0 if v == 0 else v          # no "-0.0" noise in JSON


def _rv(v, nd: int = 4) -> list[float]:
    return [_r(x, nd) for x in v]


def sample_time(stage: Usd.Stage) -> Usd.TimeCode:
    """The time a manifest reads the stage at: the first frame."""
    # without a frame range, EarliestTime still finds values that only exist as samples
    return Usd.TimeCode(stage.GetStartTimeCode()) if stage.HasAuthoredTimeCodeRange() else Usd.TimeCode.EarliestTime()


def skinning_skeleton(prim: Usd.Prim) -> Usd.Prim | None:
    """The skeleton a mesh is skinned to, when Unreal will make it part of a
    skeletal mesh: bound to a skeleton (on itself or inherited) under a SkelRoot."""
    if not prim.IsA(UsdGeom.Mesh):
        return None
    parent = prim.GetParent()
    while parent and not parent.IsPseudoRoot() and not parent.IsA(UsdSkel.Root):
        parent = parent.GetParent()
    if not parent or parent.IsPseudoRoot():
        return None
    skel = UsdSkel.BindingAPI(prim).GetInheritedSkeleton()
    return skel.GetPrim() if skel else None


def _mesh_entry(prim: Usd.Prim, up: str, mpu: float, time, bound: list) -> dict:
    """bound: [(target prim, material)] for the mesh and its material subsets."""
    mesh = UsdGeom.Mesh(prim)
    counts = mesh.GetFaceVertexCountsAttr().Get(time) or []
    pts = mesh.GetPointsAttr().Get(time) or []
    entry: dict[str, Any] = {"triangles": int(sum(max(c - 2, 0) for c in counts))}
    if pts:
        # the conversion swaps, flips and scales axes, so the bounds are the
        # converted corners of the USD bounds
        lo, hi = UsdGeom.PointBased.ComputeExtent(pts)
        conv = [convert_point((x, y, z), up, mpu) for x in (lo[0], hi[0]) for y in (lo[1], hi[1])
                for z in (lo[2], hi[2])]
        entry["bounds_cm"] = [_rv([min(c[i] for c in conv) for i in range(3)], 3),
                              _rv([max(c[i] for c in conv) for i in range(3)], 3)]
    # material name -> triangles (what Unreal draws, however the DCC split its polygons)
    slots: dict[str, int] = {}
    subsets = bound[1:]
    if subsets:
        for s, mat in subsets:
            name = mat.GetPrim().GetName() if mat else ""
            faces = UsdGeom.Subset(s).GetIndicesAttr().Get() or []
            tris = sum(max(counts[i] - 2, 0) for i in faces if 0 <= i < len(counts))
            slots[name] = slots.get(name, 0) + tris
    else:
        mat = bound[0][1]
        slots[mat.GetPrim().GetName() if mat else ""] = entry["triangles"]
    entry["materials"] = {k: slots[k] for k in sorted(slots)}
    colors = UsdGeom.PrimvarsAPI(prim).GetPrimvar("displayColor")
    if colors and colors.HasAuthoredValue() and colors.GetInterpolation() != UsdGeom.Tokens.constant:
        entry["vertexColors"] = True            # Unreal's importer puts them on the mesh
    return entry


def _material_entry(mat: UsdShade.Material, cfg: ProjectConfig) -> dict | None:
    pm = read_material(mat)
    if pm is None:
        return None
    values = pm.resolved()
    for key, value in list(values.items()):
        if key in TEXTURE_INPUTS:
            values[key] = os.path.basename(value) if value else ""
        elif isinstance(value, float):
            values[key] = _r(value)
        elif isinstance(value, tuple):
            values[key] = _rv(value)
    return {"parent": master_path(pm, cfg), "values": values, "fromPreviewSurface": pm.converted_from_preview}


def build_manifest(stage: Usd.Stage, config: ProjectConfig | None = None, include_shot: bool = True) -> dict:
    cfg = config or ProjectConfig()
    up, mpu = stage_units(stage)
    time = sample_time(stage)
    cache = UsdGeom.XformCache(time)
    actors: dict[str, dict] = {}
    materials: dict[str, dict] = {}

    for prim in stage.Traverse():
        if not prim.IsA(UsdGeom.Xformable) or in_shading_network(prim):
            continue
        # cameras and lights look down their local -Z; Unreal's look down +X
        xf = usd_matrix_to_ue(cache.GetLocalToWorldTransform(prim), up, mpu, camera=is_aimed(prim))
        entry: dict[str, Any] = {
            "type": str(prim.GetTypeName()),
            "location": _rv(xf.location, 2),
            "rotation": _rv(xf.rotation, 3),
            "scale": _rv(xf.scale, 4),
        }
        game = canonical(read_game_data(prim, time))
        if game:
            entry["game"] = {k: (_r(v) if isinstance(v, float) else v) for k, v in sorted(game.items())}
        if prim.HasAPI(UsdLux.LightAPI):
            entry["light"] = {k: (_rv(v) if isinstance(v, list) else _r(v) if isinstance(v, float) else v)
                              for k, v in sorted(light_values(prim, time, mpu).items())}
            sky = prim.GetAttribute(SKY_COLOR_ATTR)
            if prim.GetAttribute(SUN_ATTR).Get() or (prim.IsA(UsdLux.DomeLight) and sky and sky.HasAuthoredValue()):
                entry["light"]["rig"] = True       # the rig's sun or sky: Parity exporters author it in one place
        if prim.IsA(UsdGeom.Mesh):
            bound = [(t, bound_material(t)) for t in binding_targets(prim)]
            entry["mesh"] = _mesh_entry(prim, up, mpu, time, bound)
            skeleton = skinning_skeleton(prim)
            if skeleton:                       # part of that skeleton's skeletal mesh in Unreal
                entry["mesh"]["skeleton"] = str(skeleton.GetPath())
            for _, mat in bound:
                if mat and mat.GetPrim().GetName() not in materials:
                    m = _material_entry(mat, cfg)
                    if m is not None:
                        materials[mat.GetPrim().GetName()] = m
        actors[str(prim.GetPath())] = entry

    manifest: dict[str, Any] = {"manifest": MANIFEST_VERSION, "actors": actors, "materials": materials}
    if find_sun(stage) is not None:
        rig = read_rig(stage, time)
        manifest["lighting"] = {
            "sunDirection": _rv(convert_direction(rig.sun_direction, up), 4),
            "sunColor": _rv(rig.sun_color), "sunIntensity": _r(rig.sun_intensity),
            "skyColor": _rv(rig.sky_color), "groundColor": _rv(rig.ground_color), "exposure": _r(rig.exposure),
        }
    if include_shot and shot_camera(stage) is not None:
        shot = bake_shot(stage)
        # without an authored name the shot is named after the file, which isn't scene data
        if not stage.GetRootLayer().customLayerData.get(SHOT_LAYER_KEY, {}).get("shot"):
            shot["shot"] = None
        for f in shot["frames"]:
            for k, v in list(f.items()):
                if isinstance(v, float):
                    f[k] = _r(v, 3)
                elif isinstance(v, list):
                    f[k] = _rv(v, 3)
        manifest["shot"] = shot
    return manifest


# ------------------------------------------------------------------------ diff
def _rot_close(a, b, tol_deg: float) -> bool:
    """Rotators are compared as orientations: (90, 0, 0) and (90, 45, 45) can be
    the same rotation at gimbal lock, so compare the axes they produce."""
    ax, bx = rotator_to_axes(*a), rotator_to_axes(*b)
    tol = math.radians(tol_deg)
    return all(abs(ax[i][j] - bx[i][j]) <= tol for i in range(3) for j in range(3))


TOLERANCES = {"location": 0.05, "bounds_cm": 0.05, "scale": 1e-3, "rotation": 0.05}
REL_TOL = 1e-3          # everything else (lens values, colours, intensities...)


def diff_manifests(a: dict, b: dict) -> list[str]:
    """Human-readable differences between two manifests ([] when they match)."""
    out: list[str] = []

    def walk(x, y, path: str, key: str = ""):
        if key == "rotation" and isinstance(x, list) and isinstance(y, list):
            if not _rot_close(x, y, TOLERANCES["rotation"]):
                out.append(f"{path}: {x} != {y}")
            return
        if isinstance(x, dict) and isinstance(y, dict):
            for k in sorted(set(x) | set(y)):
                if k == "manifest":
                    continue
                if k not in x:
                    out.append(f"{path}/{k}: only in B")
                elif k not in y:
                    out.append(f"{path}/{k}: only in A")
                else:
                    walk(x[k], y[k], f"{path}/{k}", k)
            return
        if isinstance(x, list) and isinstance(y, list):
            if len(x) != len(y):
                out.append(f"{path}: {len(x)} items != {len(y)}")
                return
            before = len(out)
            for i, (xi, yi) in enumerate(zip(x, y)):
                walk(xi, yi, f"{path}[{i}]", key)
            if len(out) - before > 3:          # one line per list, not per element
                del out[before:]
                out.append(f"{path}: {_short(x)} != {_short(y)}")
            return
        if isinstance(x, (int, float)) and isinstance(y, (int, float)) and not isinstance(x, bool):
            t = TOLERANCES.get(key, REL_TOL)
            if not math.isclose(float(x), float(y), rel_tol=REL_TOL, abs_tol=t):
                out.append(f"{path}: {x} != {y}")
            return
        if x != y:
            out.append(f"{path}: {x!r} != {y!r}")

    walk(a, b, "")
    return out


def _short(v, limit: int = 70) -> str:
    s = json.dumps(v)
    return s if len(s) <= limit else s[: limit - 3] + "..."


def manifest_json(manifest: dict) -> str:
    return json.dumps(manifest, indent=2, sort_keys=True)


__all__ = ["MANIFEST_VERSION", "build_manifest", "diff_manifests", "manifest_json", "sample_time", "skinning_skeleton"]
