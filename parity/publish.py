"""The DCC-neutral publish step: raw DCC export -> Parity layer.

Every DCC writes geometry, skeletons and animation with its own USD plugin
(mayaUSD, Blender's exporter...), cleans up after that exporter, and describes
what the artist authored in a PublishSpec. This one function turns the result
into the Parity contract. Because Maya and Blender share this code, the
contract they produce is identical by construction; the DCC packages only
translate their scene into plain data.

  1. units and axes: bake to the project convention if the export differs
     (parity.rebase), then author fps and frame range; UVs as 'st', vertex
     colours as displayColor
  2. Parity materials under <defaultPrim>/Materials, bound per mesh or per
     GeomSubset (multi-material meshes keep their slots)
  3. game data in canonical form (parity.gamedata.canonical)
  4. shot metadata and the shot camera flag
  5. the lighting rig (converted with the stage), and where the file came from
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace

import numpy as np
from pxr import Sdf, Tf, Usd, UsdGeom, UsdLux, UsdShade, Vt

from .config import ProjectConfig
from .gamedata import canonical, write_game_data
from .lighting import author_rig, denormalize_lights
from .materials import ParityMaterial, author_material, bind
from .rebase import Rebase, RebaseReport, rebase_stage
from .schema import (
    PROVENANCE_KEY,
    SCHEMA_VERSION,
    SHOT_CAMERA_ATTR,
    SHOT_LAYER_KEY,
    LightingRig,
)


@dataclass
class PublishSpec:
    """Everything a DCC adapter knows that a USD exporter doesn't write."""
    source: str = ""                                        # "maya 2025", "blender 5.3.0"
    materials: dict[str, ParityMaterial] = field(default_factory=dict)       # key -> contract
    bindings: list[tuple[str, str]] = field(default_factory=list)            # (mesh/subset path, key)
    game_data: dict[str, dict] = field(default_factory=dict)                 # prim path -> values
    shot: str | None = None
    sequence: str | None = None
    camera: str | None = None                               # prim path of the shot camera
    frame_range: tuple[float, float] | None = None
    rig: LightingRig | None = None
    rig_up_axis: str | None = None      # the DCC world the rig is in ("Z" for Blender); default: the export's


@dataclass
class PublishResult:
    bound: int = 0
    rebase: RebaseReport | None = None
    warnings: list[str] = field(default_factory=list)


def material_prim_name(name: str) -> str:
    """A material name that is a valid prim name and Unreal asset name."""
    name = name or "Material"
    out = Tf.MakeValidIdentifier(f"M_{name}" if not name[0].isalpha() else name)
    return out if out[0].isalpha() else f"M{out}"


def _apply_units(stage: Usd.Stage, cfg: ProjectConfig, result: PublishResult) -> str:
    """Bake the export into the project convention when it declares its own;
    otherwise it is taken to be in project units already. Returns the up axis
    the export was authored in."""
    if stage.HasAuthoredMetadata("upAxis") and stage.HasAuthoredMetadata("metersPerUnit"):
        export_up = UsdGeom.GetStageUpAxis(stage)
        report = rebase_stage(stage, cfg.up_axis, cfg.meters_per_unit)
        if report.transforms or report.point_attrs:
            result.rebase = report
        return export_up
    UsdGeom.SetStageUpAxis(stage, cfg.up_axis.upper())
    UsdGeom.SetStageMetersPerUnit(stage, cfg.meters_per_unit)
    return cfg.up_axis


_CAMERA_ATTRS = {"focalLength", "horizontalAperture", "verticalAperture", "projection", "clippingRange"}


def _holds_data(prim: Usd.Prim, kind: str) -> bool:
    """Whether the data of a kind of prim is authored on prim itself (rather
    than on a child, as when an object with children isn't merged)."""
    names = {a.GetName() for a in prim.GetAuthoredAttributes()}
    if kind == "Mesh":
        return "faceVertexCounts" in names or "points" in names
    if kind == "Camera":
        return bool(names & _CAMERA_ATTRS)
    return any(n.startswith("inputs:") for n in names)


def _flat(prim: Usd.Prim) -> bool | None:
    """Whether a light's extent is flat (disk, rect) or a box (sphere); None without one."""
    extent = prim.GetAttribute("extent").Get() if prim.HasAttribute("extent") else None
    if not extent or len(extent) != 2:
        return None
    return abs(extent[0][2]) < 1e-9 and abs(extent[1][2]) < 1e-9


def _type_from_attributes(prim: Usd.Prim) -> str | None:
    """The schema a prim's authored attributes belong to. Exporters leave out
    values at their defaults (a 1 x 1 rect light has no width or height), so
    a light's extent decides what its sizes don't."""
    names = {a.GetName() for a in prim.GetAuthoredAttributes()}
    if {"faceVertexCounts", "faceVertexIndices", "points"} <= names:
        return "Mesh"
    if "focalLength" in names and names & (_CAMERA_ATTRS - {"focalLength"}):
        return "Camera"
    if "inputs:intensity" not in names:
        return None
    if "inputs:texture:file" in names:
        return "DomeLight"
    if names & {"inputs:width", "inputs:height"}:
        return "RectLight"
    if "inputs:angle" in names:
        return "DistantLight"
    if "inputs:length" in names:
        return "CylinderLight"
    flat = _flat(prim)
    if "treatAsPoint" in names or prim.HasAPI(UsdLux.ShapingAPI):
        return "SphereLight"
    if "inputs:radius" in names:
        return "DiskLight" if flat else "SphereLight"
    if flat is not None:
        return "RectLight" if flat else "SphereLight"
    return "DistantLight"                       # no size and no extent


def retype_merged_prims(stage: Usd.Stage, types: dict[str, str] | None = None) -> list[str]:
    """Give back their type to prims written as a plain Xform that hold a
    mesh's, camera's or light's data. Blender's exporter (4.5 and 5.x) does
    this to every animated object when it merges the object into its data
    prim (merge_parent_xform), and an Xform is all Unreal would import.
    types: prim path -> type for the prims whose type the caller knows (an
    exporter knows each object's); the rest are read from their attributes.
    Returns what it changed."""
    changed = []
    for prim in stage.Traverse():
        if prim.GetTypeName() != "Xform":
            continue
        known = (types or {}).get(str(prim.GetPath()))
        kind = (known if _holds_data(prim, known) else None) if known else _type_from_attributes(prim)
        if kind and kind != "Xform":
            prim.SetTypeName(kind)
            changed.append(f"{prim.GetPath()}: Xform -> {kind}")
    return changed


def ensure_st(stage: Usd.Stage) -> None:
    """Rename a mesh's only UV set to 'st' (what Unreal and the contract read)."""
    for prim in stage.Traverse():
        if not prim.IsA(UsdGeom.Mesh):
            continue
        pv_api = UsdGeom.PrimvarsAPI(prim)
        if pv_api.HasPrimvar("st"):
            continue
        uv = [p for p in pv_api.GetPrimvarsWithValues()
              if p.GetTypeName() in (Sdf.ValueTypeNames.TexCoord2fArray, Sdf.ValueTypeNames.Float2Array)]
        if len(uv) != 1:
            continue
        src = uv[0]
        dst = pv_api.CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray, src.GetInterpolation())
        dst.Set(src.Get())
        if src.IsIndexed():
            dst.SetIndices(src.GetIndices())
        pv_api.RemovePrimvar(src.GetBaseName())


_COLOR_ARRAYS = (Sdf.ValueTypeNames.Color3fArray, Sdf.ValueTypeNames.Color4fArray)


def ensure_display_color(stage: Usd.Stage) -> list[str]:
    """Give a mesh's vertex colours to displayColor, and their alpha to
    displayOpacity when it isn't all 1: the primvars Unreal's USD importer
    reads into the mesh's vertex colours. Exporters write them under the
    colour set's name (Blender's colour attribute, Maya's colour set); a
    mesh with several gives its first. Returns the meshes changed."""
    changed = []
    for prim in stage.Traverse():
        if not prim.IsA(UsdGeom.Mesh):
            continue
        api = UsdGeom.PrimvarsAPI(prim)
        display = api.GetPrimvar("displayColor")
        if display and display.HasAuthoredValue() and display.GetInterpolation() != UsdGeom.Tokens.constant:
            continue                          # vertex colours already where Unreal reads them
        colors = [p for p in api.GetPrimvarsWithValues() if p.GetTypeName() in _COLOR_ARRAYS
                  and p.GetPrimvarName() != "displayColor" and p.GetInterpolation() != UsdGeom.Tokens.constant]
        if not colors:
            continue
        src = colors[0]
        values = np.asarray(src.Get(), dtype=np.float32)
        interpolation = src.GetInterpolation()
        dst = api.CreatePrimvar("displayColor", Sdf.ValueTypeNames.Color3fArray, interpolation)
        dst.Set(Vt.Vec3fArray.FromNumpy(np.ascontiguousarray(values[:, :3])))
        alpha = values[:, 3] if values.shape[1] == 4 else None
        opacity = api.CreatePrimvar("displayOpacity", Sdf.ValueTypeNames.FloatArray, interpolation) \
            if alpha is not None and (alpha < 1.0).any() else None
        if opacity is not None:
            opacity.Set(Vt.FloatArray.FromNumpy(np.ascontiguousarray(alpha)))
        if src.IsIndexed():
            for primvar in (dst, opacity):
                if primvar is not None:
                    primvar.SetIndices(src.GetIndices())
        api.RemovePrimvar(src.GetBaseName())
        changed.append(str(prim.GetPath()))
    return changed


def settle_time_samples(stage: Usd.Stage) -> list[str]:
    """Give transforms and visibility that exist only as animation samples a
    value of their own, the first frame's. Blender's exporter writes an
    animated object's transform (an armature's too) as samples alone, and
    Unreal's importer places actors from the value: without one the level
    shows the object untransformed, and only the Level Sequence moves it.
    Samples that never change become just the value. Returns what changed."""
    first = Usd.TimeCode(stage.GetStartTimeCode()) if stage.HasAuthoredTimeCodeRange() else None
    changed = []
    for prim in stage.Traverse():
        if not prim.IsA(UsdGeom.Imageable):
            continue
        for attr in prim.GetAttributes():
            name = attr.GetName()
            if not (name.startswith("xformOp:") or name == UsdGeom.Tokens.visibility):
                continue
            times = attr.GetTimeSamples()
            if not times or attr.GetResolveInfo(Usd.TimeCode.Default()).GetSource() == Usd.ResolveInfoSourceDefault:
                continue
            values = [attr.Get(t) for t in times]
            if all(v == values[0] for v in values[1:]):
                attr.Clear()
                attr.Set(values[0])
                changed.append(f"{attr.GetPath()}: constant samples -> value")
            else:
                attr.Set(attr.Get(first if first is not None else times[0]))
                changed.append(f"{attr.GetPath()}: value from the first frame")
    return changed


def is_static_group(prim: Usd.Prim) -> bool:
    """An untransformed Xform/Scope: children authored under it keep their world values."""
    if prim.GetTypeName() not in ("Xform", "Scope", ""):
        return False
    xf = UsdGeom.Xformable(prim)
    if not xf:
        return True
    if xf.TransformMightBeTimeVarying():
        return False
    m = xf.GetLocalTransformation(Usd.TimeCode.Default())
    return all(abs(m[i][j] - (1.0 if i == j else 0.0)) < 1e-9 for i in range(4) for j in range(4))


def post_process(stage: Usd.Stage, spec: PublishSpec, config: ProjectConfig,
                 path: str | None = None) -> PublishResult:
    cfg = config
    result = PublishResult()

    # 1. units, axes, time and UVs; lights in the one form Unreal reads (normalize folded in)
    export_up = _apply_units(stage, cfg, result)
    denormalize_lights(stage)
    stage.SetTimeCodesPerSecond(cfg.fps)
    stage.SetFramesPerSecond(cfg.fps)
    if spec.frame_range:
        stage.SetStartTimeCode(spec.frame_range[0])
        stage.SetEndTimeCode(spec.frame_range[1])
    settle_time_samples(stage)
    ensure_st(stage)
    ensure_display_color(stage)

    default = stage.GetDefaultPrim()
    if not default:
        roots = [p for p in stage.GetPseudoRoot().GetChildren() if p.IsA(UsdGeom.Imageable)]
        if not roots:
            raise RuntimeError("publish: the export has no root prim")
        default = roots[0]
        stage.SetDefaultPrim(default)

    # 2. materials (under the default prim, so a reference to the asset brings them)
    used: set[str] = set()
    authored: dict[str, UsdShade.Material] = {}
    if spec.materials:
        scope = default.GetPath().AppendChild("Materials")
        if not stage.GetPrimAtPath(scope):
            UsdGeom.Scope.Define(stage, scope)
    for key, pm in spec.materials.items():
        name = material_prim_name(pm.name)
        base, n = name, 1
        while name in used:
            n += 1
            name = f"{base}_{n}"
        used.add(name)
        pm = ParityMaterial(name, dict(pm.values))
        authored[key] = author_material(stage, default.GetPath().AppendPath(f"Materials/{name}"), pm)
    for prim_path, key in spec.bindings:
        prim = stage.GetPrimAtPath(prim_path)
        if not prim:
            result.warnings.append(f"binding target {prim_path} not in the export")
            continue
        if key not in authored:
            result.warnings.append(f"{prim_path}: material {key!r} was not described")
            continue
        bind(prim, authored[key])
        result.bound += 1

    # 3. game data
    for prim_path, values in spec.game_data.items():
        data = canonical(values)
        if not data:
            continue
        prim = stage.GetPrimAtPath(prim_path)
        if not prim:
            result.warnings.append(f"game data for {prim_path}, which is not in the export")
            continue
        write_game_data(prim, data)

    # 4. shot metadata and camera
    layer_data = dict(stage.GetRootLayer().customLayerData)
    if spec.shot or spec.camera:
        data = {"shot": spec.shot or (os.path.splitext(os.path.basename(path))[0] if path else "shot"),
                "schemaVersion": SCHEMA_VERSION}
        if spec.sequence:
            data["sequence"] = spec.sequence
        if spec.camera:
            cam = stage.GetPrimAtPath(spec.camera)
            if cam:
                cam.CreateAttribute(SHOT_CAMERA_ATTR, Sdf.ValueTypeNames.Bool, custom=True).Set(True)
                data["camera"] = str(cam.GetPath())
            else:
                result.warnings.append(f"shot camera {spec.camera} not in the export")
        layer_data[SHOT_LAYER_KEY] = data

    # 5. lighting rig and provenance
    if spec.rig is not None:
        rig, rig_up = spec.rig, (spec.rig_up_axis or export_up).upper()
        if rig_up != cfg.up_axis.upper():                   # into the project's world, like the stage
            rig = replace(rig, sun_direction=tuple(Rebase(rig_up, 1.0, cfg.up_axis, 1.0).direction(rig.sun_direction)))
        # under a transformed or animated root the sun would inherit that transform
        rig_root = default.GetPath().AppendChild("Lighting") if is_static_group(default) else Sdf.Path("/Lighting")
        author_rig(stage, rig, root=str(rig_root))
    if spec.source:
        layer_data[PROVENANCE_KEY] = spec.source
    stage.GetRootLayer().customLayerData = layer_data
    return result


__all__ = ["PROVENANCE_KEY", "PublishResult", "PublishSpec", "ensure_display_color", "ensure_st", "is_static_group",
           "material_prim_name", "post_process", "retype_merged_prims", "settle_time_samples"]
