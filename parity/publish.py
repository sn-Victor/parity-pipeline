"""The DCC-neutral publish step: raw DCC export -> Parity layer.

Every DCC writes geometry, skeletons and animation with its own USD plugin
(mayaUSD, Blender's exporter...), cleans up after that exporter, and describes
what the artist authored in a PublishSpec. This one function turns the result
into the Parity contract. Because Maya and Blender share this code, the
contract they produce is identical by construction; the DCC packages only
translate their scene into plain data.

  1. units and axes: bake to the project convention if the export differs
     (parity.rebase), then author fps and frame range; UVs as 'st'
  2. Parity materials under <defaultPrim>/Materials, bound per mesh or per
     GeomSubset (multi-material meshes keep their slots)
  3. game data in canonical form (parity.gamedata.canonical)
  4. shot metadata and the shot camera flag
  5. the lighting rig (converted with the stage), and where the file came from
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace

from pxr import Sdf, Tf, Usd, UsdGeom, UsdShade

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
    ensure_st(stage)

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


__all__ = ["PublishSpec", "PublishResult", "post_process", "material_prim_name", "is_static_group", "ensure_st",
           "PROVENANCE_KEY"]
