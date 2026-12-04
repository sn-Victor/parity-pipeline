"""Bring a model from any DCC into the Parity contract, so Unreal gets it 1:1.

The Maya and Blender packages write Parity files directly. Everything else -
USD from Houdini, 3ds Max, Cinema 4D, Omniverse, or Blender's and Maya's own
USD exporters without the Parity packages - comes in through here:

    parity ingest model.usdz -o assets/model.usda

  1. flatten into one layer (texture paths stay valid, relative to the output)
  2. an Xform holding only an untransformed shape (how exporters write an
     object unless told to merge them) becomes one prim, as the Parity
     exporters and mayaUSD's mergeTransformAndShape write it: Unreal makes
     one actor, with the game data on the mesh itself
  3. bake exporter conversion wrappers (a root rotate(-90) / scale(100)) into
     the data: Unreal gets unscaled actors and assets in real units; a root
     the exporter generated just to hold them is dissolved
  4. prim names Unreal can't use (a leading underscore or digit) are fixed
  5. lights in the form Unreal reads: an exporter's own conventions undone
     (Blender's sun), normalize folded into the intensity (parity.lighting)
  6. bake the file's up axis and units into the project's (parity.rebase)
  7. every bound material gets the Parity contract, read from its MaterialX,
     UsdPreviewSurface or MDL OmniPBR network, textures included (the
     original networks stay for other tools); occlusion, roughness and
     metallic that aren't one ORM texture are packed into one
  8. game data: canonical game:* attributes, also from Maya-style game_*
     user properties (what parity_maya writes, and what survives FBX)
  9. 'st' UVs, a default prim

FBX, glTF, OBJ, Alembic, STL and PLY go through Blender first (Blender's
importers, then parity_blender's exporter), so they land on the same path.
The frame rate is left as authored: changing it would retime animation, so a
mismatch is reported by the validator instead.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from pxr import Sdf, Usd, UsdGeom, UsdLux

from .config import ProjectConfig
from .gamedata import canonical, from_dcc_properties, read_game_data, write_game_data
from .images import ImageReadError
from .lighting import blender_exporter_lights, denormalize_lights, exporter_of, find_sun, flag_sun
from .materials import (
    add_contract,
    binding_targets,
    bound_material,
    find_contract_shader,
    pack_orm,
    read_material,
    unreadable_network,
)
from .publish import ensure_display_color, ensure_st, retype_merged_prims
from .rebase import RebaseReport, rebase_stage, unwrap
from .schema import PROVENANCE_KEY

USD_FORMATS = (".usd", ".usda", ".usdc", ".usdz")
BLENDER_FORMATS = (".fbx", ".glb", ".gltf", ".obj", ".abc", ".stl", ".ply")
_DCC_GAME_PREFIXES = ("game_", "userProperties:game_", "userProperties:game:")


@dataclass
class IngestReport:
    source: str
    retyped: list[str] = field(default_factory=list)        # data written on a plain Xform, given its type
    merged: list[str] = field(default_factory=list)         # transform + shape pairs made one prim
    unwrapped: list[str] = field(default_factory=list)      # wrapper prims baked into the data
    dissolved: list[str] = field(default_factory=list)      # exporter-generated roots removed
    renamed: list[str] = field(default_factory=list)        # "old -> new"
    rebase: RebaseReport | None = None
    materials: list[str] = field(default_factory=list)      # materials given the contract
    textures: list[str] = field(default_factory=list)       # ORM textures packed for them
    lights: list[str] = field(default_factory=list)         # light conversions applied
    game_data: list[str] = field(default_factory=list)      # prims with game data
    notes: list[str] = field(default_factory=list)          # what couldn't be carried over

    def summary(self) -> str:
        parts = [f"{len(self.materials)} material(s) to the contract", f"{len(self.game_data)} with game data"]
        if self.textures:
            parts.insert(1, f"{len(self.textures)} ORM texture(s) packed")
        parts += self.lights
        for items, what in ((self.renamed, "renamed"), (self.dissolved, "generated root(s) dissolved"),
                            (self.unwrapped, "root conversion transform(s) baked"),
                            (self.merged, "transform+shape pair(s) merged"),
                            (self.retyped, "Xform(s) holding mesh/light/camera data retyped")):
            if items:
                parts.insert(0, f"{len(items)} {what}")
        if self.rebase is not None:
            parts.insert(0, self.rebase.summary())
        return "; ".join(parts)


# ------------------------------------------------------------ namespace edits
def _retarget(layer: Sdf.Layer, old: Sdf.Path, new: Sdf.Path) -> None:
    """Point relationship targets and attribute connections at old, or below
    it, to new (Sdf namespace edits don't)."""
    def visit(path):
        if not path.IsPropertyPath():
            return
        spec = layer.GetPropertyAtPath(path)
        if isinstance(spec, Sdf.RelationshipSpec):
            edits = spec.targetPathList
        elif isinstance(spec, Sdf.AttributeSpec):
            edits = spec.connectionPathList
        else:
            return
        items = {p for name in ("explicitItems", "prependedItems", "appendedItems", "addedItems", "deletedItems",
                                "orderedItems") for p in getattr(edits, name)}
        for item in items:
            if item.HasPrefix(old):
                edits.ReplaceItemEdits(item, item.ReplacePrefix(old, new))
    layer.Traverse(Sdf.Path.absoluteRootPath, visit)


def _move(layer: Sdf.Layer, path: Sdf.Path, parent: Sdf.Path, name: str | None = None) -> Sdf.Path | None:
    name = name or path.name
    edit = Sdf.BatchNamespaceEdit()
    edit.Add(Sdf.NamespaceEdit.ReparentAndRename(path, parent, name, Sdf.NamespaceEdit.atEnd))
    if not layer.CanApply(edit) or not layer.Apply(edit):
        return None
    new = parent.AppendChild(name)
    _retarget(layer, path, new)
    return new


def _remove(layer: Sdf.Layer, path: Sdf.Path) -> None:
    edit = Sdf.BatchNamespaceEdit()
    edit.Add(Sdf.NamespaceEdit.Remove(path))
    layer.Apply(edit)


# ------------------------------------------------------- structure clean-ups
def _is_shape(prim: Usd.Prim) -> bool:
    return prim.IsA(UsdGeom.Gprim) or prim.IsA(UsdGeom.Camera) or prim.HasAPI(UsdLux.LightAPI)


def _merge_transforms_and_shapes(stage: Usd.Stage, report: IngestReport) -> None:
    layer = stage.GetRootLayer()
    pairs = []
    for prim in stage.Traverse():
        kids = prim.GetAllChildren()
        if prim.GetTypeName() == "Xform" and len(kids) == 1 and _is_shape(kids[0]) and \
                not UsdGeom.Xformable(kids[0]).GetOrderedXformOps() and \
                not UsdGeom.Xformable(kids[0]).GetResetXformStack():
            pairs.append((prim.GetPath(), kids[0].GetPath()))
    for parent_path, child_path in pairs:
        parent, child = layer.GetPrimAtPath(parent_path), layer.GetPrimAtPath(child_path)
        parent.typeName = child.typeName
        for prop in list(child.properties):
            if prop.name not in parent.properties:
                Sdf.CopySpec(layer, prop.path, layer, parent_path.AppendProperty(prop.name))
        if child.HasInfo("apiSchemas"):
            ops = [child.GetInfo("apiSchemas")] + ([parent.GetInfo("apiSchemas")] if parent.HasInfo("apiSchemas")
                                                   else [])
            merged = Sdf.TokenListOp()
            merged.prependedItems = list(dict.fromkeys(
                s for op in ops for s in list(op.explicitItems) + list(op.prependedItems) + list(op.appendedItems)))
            parent.SetInfo("apiSchemas", merged)
        for grandchild in list(child.nameChildren):                  # GeomSubsets
            _move(layer, grandchild.path, parent_path)
        _remove(layer, child_path)
        _retarget(layer, child_path, parent_path)
        report.merged.append(str(parent_path))


def _dissolve_generated_roots(stage: Usd.Stage, report: IngestReport) -> None:
    """A root the exporter made only to hold the scene (Blender marks it
    customData Blender.generated), once it carries no transform."""
    layer = stage.GetRootLayer()
    for prim in list(stage.GetPseudoRoot().GetChildren()):
        generated = (prim.GetCustomData().get("Blender") or {}).get("generated")
        if not generated or UsdGeom.Xformable(prim).GetOrderedXformOps():
            continue
        taken = {p.GetName() for p in stage.GetPseudoRoot().GetChildren()} - {prim.GetName()}
        kids = [k.GetPath() for k in prim.GetAllChildren()]
        if any(k.name in taken for k in kids):
            continue
        was_default = stage.GetDefaultPrim() == prim
        root_path = prim.GetPath()
        for kid in kids:
            _move(layer, kid, Sdf.Path.absoluteRootPath)
        _remove(layer, root_path)
        if was_default:
            first = next((p for p in stage.GetPseudoRoot().GetChildren() if p.IsA(UsdGeom.Xformable)), None)
            if first is not None:
                stage.SetDefaultPrim(first)
            else:
                stage.ClearDefaultPrim()
        report.dissolved.append(str(root_path))


def fix_names(stage: Usd.Stage, pattern: str) -> list[str]:
    """Rename the prims whose names the project's rule (pattern) rejects,
    keeping relationships, connections and the default prim pointing at
    them. Returns "old -> new" for each."""
    rx = re.compile(pattern)
    layer = stage.GetRootLayer()
    default = stage.GetDefaultPrim().GetPath() if stage.GetDefaultPrim() else None
    renamed = []
    bad = sorted((p.GetPath() for p in stage.Traverse() if not rx.match(p.GetName())),
                 key=lambda path: -path.pathElementCount)              # children before parents
    for path in bad:
        siblings = {s.name for s in layer.GetPrimAtPath(path.GetParentPath()).nameChildren} \
            if path.GetParentPath() != Sdf.Path.absoluteRootPath else {p.GetName() for p in
                                                                        stage.GetPseudoRoot().GetChildren()}
        base = path.name.lstrip("_0123456789") or "Prim"
        name, n = base, 1
        while name in siblings or not rx.match(name):
            n += 1
            name = f"{base}_{n}" if rx.match(f"{base}_{n}") else f"P_{base}_{n}"
        if _move(layer, path, path.GetParentPath(), name) is not None:
            renamed.append(f"{path} -> {name}")
            if path == default:
                layer.defaultPrim = name
    return renamed


def relative_assets(layer: Sdf.Layer, out_dir: str) -> None:
    """Absolute texture paths (a flattened stage's, a packed ORM's, mayaUSD's)
    made relative to out_dir."""
    def visit(path):
        if not path.IsPropertyPath():
            return
        spec = layer.GetAttributeAtPath(path)
        if spec is None or spec.typeName != Sdf.ValueTypeNames.Asset:
            return
        value = spec.default
        if isinstance(value, Sdf.AssetPath) and os.path.isabs(value.path):
            try:
                spec.default = Sdf.AssetPath(os.path.relpath(value.path, out_dir).replace(os.sep, "/"))
            except ValueError:           # another drive on Windows: keep it absolute
                pass
    layer.Traverse(Sdf.Path.absoluteRootPath, visit)


def _lights(stage: Usd.Stage, exporter, report: IngestReport) -> None:
    if exporter and exporter[0] == "blender":
        version = ".".join(map(str, exporter[1]))
        if exporter[1] >= (4, 5):
            if blender_exporter_lights(stage):
                report.lights.append(f"Blender {version} suns back to Strength")
        elif any(p.HasAPI(UsdLux.LightAPI) for p in stage.Traverse()):
            report.notes.append(f"lights from Blender {version}'s exporter are taken as written "
                                "(its conventions are checked for 4.5 and later)")
    folded = denormalize_lights(stage)
    if folded:
        report.lights.append(f"{len(folded)} normalized light(s) folded into their intensity")
    if find_sun(stage, flagged_only=True) is None and flag_sun(stage) is not None:
        report.lights.append(f"{find_sun(stage).GetPath()} is the rig's sun")


def _contract_materials(stage: Usd.Stage, report: IngestReport, out_dir: str | None = None) -> None:
    seen, taken = set(), {}
    for prim in stage.Traverse():
        if not prim.IsA(UsdGeom.Mesh):
            continue
        for target in binding_targets(prim):
            mat = bound_material(target)
            if not mat or str(mat.GetPath()) in seen:
                continue
            seen.add(str(mat.GetPath()))
            if find_contract_shader(mat) is not None:
                continue
            pm = read_material(mat)
            if pm is None:
                report.notes.append(f"{mat.GetPath()}: {unreadable_network(mat)} isn't a network Parity reads "
                                    "(MaterialX open_pbr/standard_surface/gltf_pbr, UsdPreviewSurface, MDL "
                                    "OmniPBR), so Unreal gets the master's defaults")
                continue
            if pm.orm_sources and out_dir:
                try:
                    written = pack_orm(pm, out_dir, taken=taken)
                    if written and written not in report.textures:
                        report.textures.append(written)
                except ImageReadError as exc:
                    report.notes.append(f"{mat.GetPath()}: occlusion/roughness/metallic not packed into ORM ({exc})")
            add_contract(mat, pm)
            report.materials.append(str(mat.GetPath()))
            report.notes += [f"{mat.GetPath()}: {n}" for n in pm.notes]


def _game_data(stage: Usd.Stage, report: IngestReport) -> None:
    for prim in stage.Traverse():
        dcc = {a.GetName(): a.Get() for a in prim.GetAuthoredAttributes()
               if a.GetName().startswith(_DCC_GAME_PREFIXES)}
        existing = read_game_data(prim)
        if not dcc and not existing:
            continue
        data = canonical({**from_dcc_properties(dcc), **existing})
        for name in list(dcc) + list(existing):
            prim.RemoveProperty(name)
        if data:
            write_game_data(prim, data)
            report.game_data.append(str(prim.GetPath()))


def ingest_stage(src: Usd.Stage, cfg: ProjectConfig | None = None,
                 out_dir: str | None = None) -> tuple[Usd.Stage, IngestReport]:
    """A new in-memory stage holding src in the Parity contract (see the module
    doc). out_dir: where it will be written, for texture paths."""
    cfg = cfg or ProjectConfig()
    report = IngestReport(src.GetRootLayer().identifier)
    exporter = exporter_of(src.GetRootLayer())
    stage = Usd.Stage.Open(src.Flatten())
    report.retyped = retype_merged_prims(stage)
    _merge_transforms_and_shapes(stage, report)
    for prim in stage.GetPseudoRoot().GetChildren():
        rb = unwrap(prim)
        if rb is not None:
            report.unwrapped.append(f"{prim.GetPath()}: {rb.from_up}-up {rb.from_mpu:g} m/unit content")
    _dissolve_generated_roots(stage, report)
    report.renamed = fix_names(stage, cfg.prim_name_regex)
    _lights(stage, exporter, report)
    # files without units/axis metadata mean USD's fallbacks (Y-up, centimetres)
    rebase = rebase_stage(stage, cfg.up_axis, cfg.meters_per_unit)
    if rebase.transforms or rebase.point_attrs:
        report.rebase = rebase
    _contract_materials(stage, report, out_dir)
    _game_data(stage, report)
    ensure_st(stage)
    ensure_display_color(stage)
    if out_dir:              # flattening made texture paths absolute (packed ones are too)
        relative_assets(stage.GetRootLayer(), out_dir)
    # in Parity's conventions now: no tool may take it for the exporter's (Blender's sun units, say) again
    data = stage.GetRootLayer().customLayerData
    data[PROVENANCE_KEY] = f"parity ingest ({exporter[0] if exporter else 'USD'})"
    stage.GetRootLayer().customLayerData = data
    if not stage.GetDefaultPrim():
        roots = [p for p in stage.GetPseudoRoot().GetChildren() if p.IsA(UsdGeom.Imageable)]
        if roots:
            stage.SetDefaultPrim(roots[0])
    return stage, report


def blender_executable(explicit: str | None = None) -> str | None:
    return explicit or os.environ.get("PARITY_BLENDER") or shutil.which("blender")


def convert_with_blender(path: str, out: str, blender: str | None = None, config: str | None = None,
                         timeout: float = 900) -> subprocess.CompletedProcess:
    """FBX/glTF/OBJ/Alembic/STL/PLY -> Parity USD through Blender's importers
    and parity_blender's exporter (parity_blender.convert)."""
    exe = blender_executable(blender)
    if not exe:
        raise RuntimeError(f"{os.path.basename(path)}: converting this format needs Blender "
                           "(pass --blender, set PARITY_BLENDER, or put blender on PATH)")
    addons = Path(__file__).resolve().parents[1] / "blender" / "addons"
    if not (addons / "parity_blender").is_dir():
        raise RuntimeError(f"parity_blender not found next to the parity package ({addons})")
    script = ("import sys; sys.path[:0] = [{addons!r}, {repo!r}]; "
              "from parity_blender import convert; convert.main()").format(addons=str(addons),
                                                                          repo=str(addons.parents[1]))
    cmd = [exe, "-b", "--factory-startup", "--python-expr", script, "--", os.path.abspath(path),
           os.path.abspath(out)] + ([os.path.abspath(config)] if config else [])
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


__all__ = ["ingest_stage", "convert_with_blender", "blender_executable", "fix_names", "relative_assets", "IngestReport",
           "USD_FORMATS", "BLENDER_FORMATS"]
