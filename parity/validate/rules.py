"""Validation rules. Ids are grouped by prefix:

  S  stage metadata (units, axes, frame rate, composition)
  N  naming (what becomes Unreal asset and actor names)
  G  geometry
  X  transforms
  M  materials (the Parity contract)
  D  gameplay data (game:*)
  C  cameras and shots
  K  skeletons and skinning
  L  lighting rig
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from pathlib import Path

from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdShade, UsdSkel

from .. import gamedata
from ..cameras import find_cameras, lens_at, shot_camera
from ..materials import binding_targets, bound_material, read_material
from ..materials import find_contract_shader
from ..schema import (GAME_ATTRS_BY_NAME, GAME_BP_NS, MATERIAL_INPUTS_BY_NAME, SHOT_LAYER_KEY, SUN_ATTR,
                      TEXTURE_INPUTS, TOKEN_CHOICES)
from ..rebase import rebase_stage, root_conversion, unwrap
from .engine import Context, Severity, rule

E, W, I = Severity.ERROR, Severity.WARNING, Severity.INFO


# ----------------------------------------------------------------------- helpers
def _animated_attrs(ctx: Context) -> list[Usd.Attribute]:
    if "animated" not in ctx._cache:
        ctx._cache["animated"] = [a for p in ctx.prims() for a in p.GetAttributes()
                                  if a.GetNumTimeSamples() > 0]
    return ctx._cache["animated"]


def _sample_range(ctx: Context) -> tuple[float, float] | None:
    lo, hi = math.inf, -math.inf
    for a in _animated_attrs(ctx):
        s = a.GetTimeSamples()
        lo, hi = min(lo, s[0]), max(hi, s[-1])
    return None if lo == math.inf else (lo, hi)


def _luminance(c) -> float:
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _bound_materials(ctx: Context) -> dict[str, tuple[UsdShade.Material, list[str]]]:
    """Every material bound to a mesh (or its material subsets) -> users."""
    if "bound" in ctx._cache:
        return ctx._cache["bound"]
    out: dict[str, tuple[UsdShade.Material, list[str]]] = {}
    for prim in ctx.prims_of(UsdGeom.Mesh):
        for t in binding_targets(prim):
            mat = bound_material(t)
            if mat:
                key = str(mat.GetPath())
                out.setdefault(key, (mat, []))[1].append(str(t.GetPath()))
    ctx._cache["bound"] = out
    return out


# ============================================================================ S
@rule("S001", "stage", E, "Stage has a default prim")
def default_prim(ctx: Context):
    if ctx.stage.GetDefaultPrim():
        return
    roots = [p for p in ctx.stage.GetPseudoRoot().GetChildren() if not p.IsAbstract()]
    fix = None
    if roots:
        def fix(prim=roots[0]):
            ctx.stage.SetDefaultPrim(prim)
    yield ctx.issue("S001", "/", "No defaultPrim: Unreal and USD references can't tell which prim is the asset root.",
                    fix, f"set defaultPrim to {roots[0].GetPath()}" if roots else None)


@rule("S002", "stage", E, "Up axis is authored and matches the project")
def up_axis(ctx: Context):
    want = ctx.config.up_axis.upper()
    if not ctx.stage.HasAuthoredMetadata("upAxis"):
        def fix():
            UsdGeom.SetStageUpAxis(ctx.stage, want)
        yield ctx.issue("S002", "/", f"upAxis is not authored; tools will guess. Project uses {want}-up.",
                        fix, f"author upAxis = {want}")
    elif UsdGeom.GetStageUpAxis(ctx.stage) != want:
        def fix():
            rebase_stage(ctx.stage, want, UsdGeom.GetStageMetersPerUnit(ctx.stage))
        yield ctx.issue("S002", "/", f"upAxis is {UsdGeom.GetStageUpAxis(ctx.stage)} but the project uses {want}. "
                        "Unreal will convert, but USD references don't, so mixing axes across files breaks "
                        "layout reuse.", fix, f"rebase to {want}-up (bakes points, transforms, cameras, skeletons)",
                        severity=W)


@rule("S003", "stage", E, "Units (metersPerUnit) are authored and match the project")
def units(ctx: Context):
    want = ctx.config.meters_per_unit
    if not ctx.stage.HasAuthoredMetadata("metersPerUnit"):
        def fix():
            UsdGeom.SetStageMetersPerUnit(ctx.stage, want)
        yield ctx.issue("S003", "/", f"metersPerUnit is not authored (USD assumes 0.01). Project uses {want}.",
                        fix, f"author metersPerUnit = {want}")
        return
    mpu = UsdGeom.GetStageMetersPerUnit(ctx.stage)
    if not math.isclose(mpu, want, rel_tol=1e-6):
        def fix():
            rebase_stage(ctx.stage, UsdGeom.GetStageUpAxis(ctx.stage), want)
        yield ctx.issue("S003", "/", f"metersPerUnit is {mpu} but the project uses {want}. Unreal converts the stage, "
                        f"but a reference to or from a {want} m/unit file comes in {mpu / want:g}x too "
                        f"{'big' if mpu > want else 'small'}. Changing the metadata alone would not rescale the data.",
                        fix, f"rebase to {want} m/unit (bakes the scale into the data)")


@rule("S004", "stage", E, "Frame rate matches the project")
def frame_rate(ctx: Context):
    if not _animated_attrs(ctx) and not ctx.stage.HasAuthoredTimeCodeRange():
        return
    want = ctx.config.fps
    tcps = ctx.stage.GetTimeCodesPerSecond()
    fps = ctx.stage.GetFramesPerSecond()
    if math.isclose(tcps, want) and math.isclose(fps, want):
        return

    def fix():
        ctx.stage.SetTimeCodesPerSecond(want)
        ctx.stage.SetFramesPerSecond(want)
    yield ctx.issue("S004", "/", f"timeCodesPerSecond={tcps:g}, framesPerSecond={fps:g}; project is {want:g} fps. "
                    "Sequencer would play the animation at the wrong speed or drift.",
                    fix, f"set both to {want:g}")


@rule("S005", "stage", W, "Animated stages author a frame range")
def frame_range(ctx: Context):
    rng = _sample_range(ctx)
    if rng is None or ctx.stage.HasAuthoredTimeCodeRange():
        return

    def fix(lo=rng[0], hi=rng[1]):
        ctx.stage.SetStartTimeCode(lo)
        ctx.stage.SetEndTimeCode(hi)
    yield ctx.issue("S005", "/", f"Stage is animated (samples {rng[0]:g}-{rng[1]:g}) but has no start/endTimeCode.",
                    fix, f"set range to {rng[0]:g}-{rng[1]:g}")


@rule("S006", "stage", E, "All sublayers and references resolve")
def composition(ctx: Context):
    for err in ctx.stage.GetCompositionErrors():
        yield ctx.issue("S006", err.GetRootSite().path if hasattr(err, "GetRootSite") else "/",
                        err.GetErrorType().displayName if hasattr(err, "GetErrorType") else str(err))
    layer = ctx.stage.GetRootLayer()
    for sub in layer.subLayerPaths:
        resolved = Sdf.ComputeAssetPathRelativeToLayer(layer, sub)
        if not Sdf.Layer.FindOrOpen(resolved):
            yield ctx.issue("S006", "/", f"Sublayer {sub!r} cannot be opened.")


# ============================================================================ N
@rule("N001", "naming", E, "Prim names are valid Unreal asset/actor names")
def prim_names(ctx: Context):
    pattern = re.compile(ctx.config.prim_name_regex)
    for p in ctx.prims():
        if not pattern.match(p.GetName()):
            yield ctx.issue("N001", p.GetPath(), f"Name {p.GetName()!r} doesn't match {ctx.config.prim_name_regex}.")


@rule("N002", "naming", W, "No sibling names that differ only by case")
def case_collisions(ctx: Context):
    seen: dict[tuple[str, str], str] = {}
    for p in ctx.prims():
        key = (str(p.GetParent().GetPath()), p.GetName().lower())
        if key in seen and seen[key] != p.GetName():
            yield ctx.issue("N002", p.GetPath(), f"{p.GetName()!r} and {seen[key]!r} collide on case-insensitive "
                            "file systems and in Unreal asset names.")
        seen.setdefault(key, p.GetName())


@rule("N003", "naming", W, "Prim names are not too long")
def name_length(ctx: Context):
    for p in ctx.prims():
        if len(p.GetName()) > ctx.config.max_name_length:
            yield ctx.issue("N003", p.GetPath(), f"Name is {len(p.GetName())} chars (max {ctx.config.max_name_length}); "
                            "long asset paths hit Windows' 260-char path limit in Unreal.")


# ============================================================================ G
def _samples_textures(mesh: Usd.Prim) -> bool:
    """Whether a material bound to the mesh (or one of its subsets) reads a texture."""
    for target in binding_targets(mesh):
        mat = bound_material(target)
        if mat is None:
            continue
        pm = read_material(mat)
        if pm is not None:
            if any(pm.get(k) for k in TEXTURE_INPUTS):
                return True
        elif any(p.HasAttribute("inputs:file") for p in Usd.PrimRange(mat.GetPrim())):
            return True                                  # a network Parity doesn't read: assume it needs UVs
    return False


@rule("G001", "geometry", E, "Textured meshes have a 'st' UV set")
def uvs(ctx: Context):
    for p in ctx.prims_of(UsdGeom.Mesh):
        pv = UsdGeom.PrimvarsAPI(p)
        st = pv.GetPrimvar("st")
        if st and st.HasValue():
            continue
        alt = [x.GetPrimvarName() for x in pv.GetPrimvarsWithValues()
               if x.GetTypeName() in (Sdf.ValueTypeNames.TexCoord2fArray, Sdf.ValueTypeNames.Float2Array)]
        hint = (f" Found {alt}: rename the main set to 'st' (mayaUSD does this for map1; Blender's exporter "
                f"with rename_uvmaps, which parity_blender enables)." if alt else "")
        if _samples_textures(p):
            yield ctx.issue("G001", p.GetPath(), "No 'st' UVs, but its material reads textures: they can't be "
                            "mapped in Unreal." + hint)
        else:            # it looks the same without UVs; only lightmap baking needs them (Lumen doesn't)
            yield ctx.issue("G001", p.GetPath(), "No 'st' UVs. Its material has no textures, so it looks the same "
                            "in Unreal, but baked lightmaps need UVs." + hint, severity=W)


@rule("G002", "geometry", W, "Meshes carry normals (hard edges survive)")
def normals(ctx: Context):
    for p in ctx.prims_of(UsdGeom.Mesh):
        mesh = UsdGeom.Mesh(p)
        has = mesh.GetNormalsAttr().HasAuthoredValue() or UsdGeom.PrimvarsAPI(p).HasPrimvar("normals")
        if has:
            continue
        scheme = mesh.GetSubdivisionSchemeAttr().Get()
        if scheme != UsdGeom.Tokens.none:
            msg = (f"subdivisionScheme is {scheme!r} and no normals are exported, so Unreal recomputes smooth "
                   "normals and hard edges are lost. Export with defaultMeshScheme = none for game meshes.")
        else:
            msg = "No normals: Unreal will recompute them and hard edges will be lost."
        yield ctx.issue("G002", p.GetPath(), msg)


@rule("G003", "geometry", W, "Triangle count is within budget")
def triangle_budget(ctx: Context):
    for p in ctx.prims_of(UsdGeom.Mesh):
        counts = UsdGeom.Mesh(p).GetFaceVertexCountsAttr().Get() or []
        tris = sum(max(c - 2, 0) for c in counts)
        if tris > ctx.config.max_triangles_per_mesh:
            yield ctx.issue("G003", p.GetPath(), f"{tris:,} triangles exceeds the budget of "
                            f"{ctx.config.max_triangles_per_mesh:,} (consider game:nanite).")


@rule("G004", "geometry", W, "Boundable prims author an extent")
def extents(ctx: Context):
    for p in ctx.prims_of(UsdGeom.Mesh):
        b = UsdGeom.Boundable(p)
        if b.GetExtentAttr().HasAuthoredValue():
            continue

        def fix(b=b):
            ext = UsdGeom.Boundable.ComputeExtentFromPlugins(b, Usd.TimeCode.Default())
            if ext:
                b.CreateExtentAttr(ext)
        yield ctx.issue("G004", p.GetPath(), "No extent: bounds must be computed on load (slow, and wrong for "
                        "culling in some tools).", fix, "compute and author extent")


@rule("G005", "geometry", E, "Mesh topology is valid")
def topology(ctx: Context):
    for p in ctx.prims_of(UsdGeom.Mesh):
        m = UsdGeom.Mesh(p)
        counts = list(m.GetFaceVertexCountsAttr().Get() or [])
        idx = m.GetFaceVertexIndicesAttr().Get() or []
        pts = m.GetPointsAttr().Get() or []
        if not pts:
            yield ctx.issue("G005", p.GetPath(), "Mesh has no points.", severity=W)
            continue
        if sum(counts) != len(idx):
            yield ctx.issue("G005", p.GetPath(), f"faceVertexCounts sum {sum(counts)} != {len(idx)} indices.")
        elif idx and (max(idx) >= len(pts) or min(idx) < 0):
            yield ctx.issue("G005", p.GetPath(), f"Face index out of range for {len(pts)} points.")
        bad = sum(1 for c in counts if c < 3)
        if bad:
            yield ctx.issue("G005", p.GetPath(), f"{bad} degenerate face(s) with fewer than 3 vertices.")


# ============================================================================ X
@rule("X001", "transform", W, "No mirrored (negative-scale) transforms")
def mirrored(ctx: Context):
    for p in ctx.prims_of(UsdGeom.Xformable):
        m = UsdGeom.Xformable(p).GetLocalTransformation(Usd.TimeCode.Default())
        if m.GetDeterminant3() < 0:
            yield ctx.issue("X001", p.GetPath(), "Negative scale: Unreal flips the winding, which can invert "
                            "normals and collision. Freeze the transform before export (Maya: Freeze "
                            "Transformations; Blender: Apply > Scale).")


@rule("X002", "transform", W, "Gameplay actors have uniform scale")
def gameplay_scale(ctx: Context):
    for p in ctx.prims_of(UsdGeom.Xformable):
        data = gamedata.read_game_data(p)
        if not data.get("game:blueprint") and data.get("game:collision") not in ("sphere", "capsule"):
            continue
        m = UsdGeom.Xformable(p).GetLocalTransformation(Usd.TimeCode.Default())
        s = [Gf.Vec3d(m[i][0], m[i][1], m[i][2]).GetLength() for i in range(3)]
        if max(s) - min(s) > 1e-4 * max(s):
            yield ctx.issue("X002", p.GetPath(), f"Non-uniform scale {tuple(round(v, 4) for v in s)} on a gameplay "
                            "actor: sphere/capsule collision and Blueprint components don't scale non-uniformly.")


@rule("X003", "transform", W, "Unit and axis conversion is baked, not left as a transform on the root")
def root_conversion_transform(ctx: Context):
    for p in ctx.stage.GetPseudoRoot().GetChildren():
        if not p.IsA(UsdGeom.Xformable) or not any(c.IsA(UsdGeom.Mesh) for c in Usd.PrimRange(p)):
            continue
        rb = root_conversion(p)
        if rb is None:
            continue
        what = []
        if not math.isclose(rb.s, 1.0, rel_tol=1e-6):
            what.append(f"scaled by {rb.s:g}: Unreal will import the meshes {rb.s:g}x too "
                        f"{'small' if rb.s > 1 else 'big'} on scaled actors, which breaks collision, physics mass "
                        "and Blueprint spawn scale")
        if rb.from_up.upper() != rb.to_up.upper():
            what.append(f"rotated from {rb.from_up}-up: the mesh assets come in lying on their side")

        def fix(prim=p):
            unwrap(prim)
        yield ctx.issue("X003", p.GetPath(), "Root prim converts units/axes with a transform instead of baking "
                        f"them; it is {' and '.join(what)}. Export in project units (parity_blender does this), "
                        "or let the fix bake it into the data.", fix,
                        f"bake the {rb.from_up}-up {rb.from_mpu:g} m/unit content into the stage's convention")


@rule("X004", "transform", E, "Transforms are authored only on transformable prims")
def transform_on_untyped_prim(ctx: Context):
    for p in ctx.prims():
        if p.IsA(UsdGeom.Xformable):
            continue
        ops = [a for a in p.GetAuthoredAttributes() if a.GetName().startswith("xformOp")]
        if not ops:
            continue
        moves = "never moves" if any(a.GetNumTimeSamples() > 1 for a in ops) else "isn't moved"
        kind = f"a {p.GetTypeName()}" if p.GetTypeName() else "an untyped prim"

        def fix(prim=p):
            prim.SetTypeName("Xform")
        yield ctx.issue("X004", p.GetPath(), f"Transform ops on {kind}: Maya, Blender and Unreal read transforms "
                        f"only on Xformable prims, so it {moves} and nor does anything under it. "
                        "Define it as an Xform.", fix if not p.GetTypeName() else None,
                        None if p.GetTypeName() else "make it an Xform")


# ============================================================================ M
@rule("M001", "material", W, "Every mesh has a material")
def mesh_has_material(ctx: Context):
    for p in ctx.prims_of(UsdGeom.Mesh):
        subsets = UsdShade.MaterialBindingAPI(p).GetMaterialBindSubsets()
        targets = [s.GetPrim() for s in subsets] if subsets else [p]
        for t in targets:
            if not bound_material(t):
                yield ctx.issue("M001", t.GetPath(), "No material bound: Unreal will show the default grid material.")


@rule("M002", "material", W, "Materials use the Parity contract")
def has_contract(ctx: Context):
    for path, (mat, users) in _bound_materials(ctx).items():
        pm = read_material(mat)
        if pm is None:
            yield ctx.issue("M002", path, f"No Parity contract or network Parity reads (used by {len(users)} "
                            "prim(s)): the material can't be reproduced in Unreal.", severity=E)
        elif pm.converted_from_preview:
            yield ctx.issue("M002", path, f"A {pm.source or 'third-party'} network instead of the Parity "
                            "contract: `parity ingest` converts it, textures included." +
                            (f" Not carried over: {'; '.join(pm.notes)}." if pm.notes else ""))


def _contract_materials(ctx: Context):
    for path, (mat, _) in _bound_materials(ctx).items():
        pm = read_material(mat)
        if pm is not None and not pm.converted_from_preview:
            yield path, mat, pm


@rule("M003", "material", E, "Material inputs are in range")
def material_ranges(ctx: Context):
    for path, _, pm in _contract_materials(ctx):
        for name, value in pm.values.items():
            spec = MATERIAL_INPUTS_BY_NAME[name]
            if name in TOKEN_CHOICES and value not in TOKEN_CHOICES[name]:
                yield ctx.issue("M003", path, f"{name} = {value!r}; expected one of {TOKEN_CHOICES[name]}.")
                continue
            if spec.lo is None or isinstance(value, str):
                continue
            vals = value if isinstance(value, tuple) else (value,)
            if any(v < spec.lo or v > spec.hi for v in vals):
                shown = ", ".join(f"{v:.4g}" for v in vals)
                yield ctx.issue("M003", path, f"{name} = {shown} is outside [{spec.lo:g}, {spec.hi:g}].")


@rule("M004", "material", E, "Textures exist on disk")
def textures_exist(ctx: Context):
    for path, _, pm in _contract_materials(ctx):
        for name, rel in pm.values.items():
            if MATERIAL_INPUTS_BY_NAME[name].color_space is None or not rel:
                continue
            resolved = pm.resolved_textures.get(name)
            found = resolved and Path(resolved).is_file()
            if not found:
                for root in ctx.config.texture_roots:
                    if (Path(root) / rel).is_file():
                        found = True
                        break
            if not found:
                yield ctx.issue("M004", path, f"{name}: {rel!r} not found.")


@rule("M005", "material", E, "Texture colour spaces are correct")
def texture_color_space(ctx: Context):
    for path, mat, pm in _contract_materials(ctx):
        shader = find_contract_shader(mat)
        for name, rel in pm.values.items():
            spec = MATERIAL_INPUTS_BY_NAME[name]
            if spec.color_space is None or not rel:
                continue
            want = spec.color_space
            have = pm.texture_color_spaces.get(name)
            if have == want:
                continue

            def fix(attr=shader.GetInput(name).GetAttr(), want=want):
                attr.SetColorSpace(want)
            what = ("data maps (ORM/normal) must be raw or lighting goes wrong"
                    if want == "raw" else "colour maps must be sRGB")
            yield ctx.issue("M005", path, f"{name} colorSpace is {have or 'unset'}, expected {want}: {what}.",
                            fix, f"set colorSpace = {want}")


@rule("M006", "material", W, "Base colour is physically plausible")
def albedo_range(ctx: Context):
    lo, hi = ctx.config.albedo_min, ctx.config.albedo_max
    for path, _, pm in _contract_materials(ctx):
        if pm.get("shadingModel") == "stylized" or pm.get("baseColorTexture"):
            continue
        base = pm.get("baseColor")
        lum = _luminance(base)
        if pm.get("metallic") >= 0.5:
            if lum < 0.45:
                yield ctx.issue("M006", path, f"Metal base colour luminance {lum:.3f} is too dark; real metals "
                                "reflect 50-100% (linear).")
        elif lum < lo or lum > hi:
            yield ctx.issue("M006", path, f"Base colour luminance {lum:.3f} is outside [{lo}, {hi}] (linear); it "
                            "will look wrong under physically based lighting.")


@rule("M007", "material", W, "Metallic is (close to) 0 or 1")
def metallic_binary(ctx: Context):
    for path, _, pm in _contract_materials(ctx):
        m = pm.get("metallic")
        if 0.1 < m < 0.9 and not pm.get("ormTexture"):
            yield ctx.issue("M007", path, f"metallic = {m}: in-between values are rarely physical (except "
                            "for blending in textures).")


# ============================================================================ D
@rule("D001", "gamedata", E, "game:* attributes are known")
def unknown_game_attrs(ctx: Context):
    for p in ctx.prims():
        for a in gamedata.game_attributes(p):
            name = a.GetName()
            if name in GAME_ATTRS_BY_NAME or name.startswith(GAME_BP_NS + ":"):
                continue
            yield ctx.issue("D001", p.GetPath(), f"Unknown attribute {name!r}{gamedata.suggest(name)}. Use "
                            f"{GAME_BP_NS}:<Property> for Blueprint properties.")


@rule("D002", "gamedata", E, "game:* values are valid")
def game_values(ctx: Context):
    for p in ctx.prims():
        for name, value in gamedata.read_game_data(p).items():
            err = gamedata.check_value(name, value)
            if err:
                yield ctx.issue("D002", p.GetPath(), f"{name} = {value!r}: {err}.")


@rule("D003", "gamedata", E, "game:* attributes have the right type")
def game_types(ctx: Context):
    for p in ctx.prims():
        for a in gamedata.game_attributes(p):
            spec = GAME_ATTRS_BY_NAME.get(a.GetName())
            if spec and a.GetTypeName() != spec.type:
                yield ctx.issue("D003", p.GetPath(), f"{a.GetName()} is {a.GetTypeName()}, expected {spec.type}.")


@rule("D004", "gamedata", W, "Mesh-only game data is on a mesh")
def mesh_only(ctx: Context):
    for p in ctx.prims():
        if p.IsA(UsdGeom.Mesh):
            continue
        has_mesh = any(c.IsA(UsdGeom.Mesh) for c in Usd.PrimRange(p))
        for name in gamedata.read_game_data(p):
            spec = GAME_ATTRS_BY_NAME.get(name)
            if spec and spec.applies_to == "mesh" and not has_mesh:
                yield ctx.issue("D004", p.GetPath(), f"{name} needs a mesh, but this prim has none below it.")


# ============================================================================ C
@rule("C001", "camera", E, "Animated shots have an unambiguous shot camera")
def has_shot_camera(ctx: Context):
    cams = find_cameras(ctx.stage)
    if not cams or shot_camera(ctx.stage):
        return
    if SHOT_LAYER_KEY in ctx.stage.GetRootLayer().customLayerData:
        yield ctx.issue("C001", "/", f"{len(cams)} cameras and none marked as the shot camera. Set "
                        "parity:shotCamera = true on one, or customLayerData parity.camera.")
    else:                # a model that has cameras isn't a shot: they import as cameras, just no Level Sequence
        yield ctx.issue("C001", "/", f"{len(cams)} cameras and none marked as the shot camera, so no Level Sequence "
                        "is built. For a shot, set parity:shotCamera = true on one.", severity=W)


@rule("C002", "camera", E, "Camera lenses are valid for a Cine Camera")
def lenses(ctx: Context):
    mpu = UsdGeom.GetStageMetersPerUnit(ctx.stage)
    for cam in find_cameras(ctx.stage):
        lens = lens_at(cam, Usd.TimeCode.EarliestTime(), mpu)
        path = cam.GetPath()
        if lens["projection"] != "perspective":
            yield ctx.issue("C002", path, "Orthographic camera: Unreal Cine Cameras are perspective only.", severity=W)
        if not 4.0 <= lens["focal_length_mm"] <= 1000.0:
            yield ctx.issue("C002", path, f"Focal length {lens['focal_length_mm']:.2f} mm is outside 4-1000 mm "
                            "(check the stage units: USD lens values are tenths of a scene unit).")
        if lens["sensor_width_mm"] <= 0 or lens["sensor_height_mm"] <= 0:
            yield ctx.issue("C002", path, "Film back (aperture) must be > 0.")
        if lens["fstop"] > 0 and lens["focus_distance_cm"] <= 0:
            yield ctx.issue("C002", path, "fStop is set (depth of field on) but focusDistance is 0.", severity=W)


@rule("C003", "camera", W, "Clipping range is sensible")
def clipping(ctx: Context):
    mpu = UsdGeom.GetStageMetersPerUnit(ctx.stage)
    for cam in find_cameras(ctx.stage):
        lens = lens_at(cam, Usd.TimeCode.EarliestTime(), mpu)
        near, far = lens["near_clip_cm"], lens["far_clip_cm"]
        if near <= 0 or near >= far:
            yield ctx.issue("C003", cam.GetPath(), f"Invalid clipping range {near}-{far} cm.", severity=E)
        elif near < 0.5:
            yield ctx.issue("C003", cam.GetPath(), f"Near clip {near} cm is very small; Unreal's default is 10 cm "
                            "and tiny values cause depth precision artifacts.")


@rule("C004", "camera", W, "Animation is keyed on whole frames")
def subframes(ctx: Context):
    per_prim = defaultdict(int)
    for a in _animated_attrs(ctx):
        n = sum(1 for t in a.GetTimeSamples() if abs(t - round(t)) > 1e-4)
        if n:
            per_prim[str(a.GetPrim().GetPath())] += n
    for path, n in per_prim.items():
        yield ctx.issue("C004", path, f"{n} sub-frame sample(s): Sequencer keys snap to frames, so motion blur "
                        "and fast moves can differ. Bake on whole frames unless sub-frames are intended.")


@rule("C005", "camera", W, "Samples lie inside the frame range")
def samples_in_range(ctx: Context):
    if not ctx.stage.HasAuthoredTimeCodeRange():
        return
    lo, hi = ctx.stage.GetStartTimeCode(), ctx.stage.GetEndTimeCode()
    per_prim = defaultdict(int)
    for a in _animated_attrs(ctx):
        per_prim[str(a.GetPrim().GetPath())] += sum(1 for t in a.GetTimeSamples() if t < lo - 1e-6 or t > hi + 1e-6)
    for path, n in per_prim.items():
        if n:
            yield ctx.issue("C005", path, f"{n} sample(s) outside the shot range {lo:g}-{hi:g} will be cut.",
                            severity=I if n < 3 else W)


# ============================================================================ K
@rule("K001", "skeleton", E, "Joint count is within budget")
def joint_count(ctx: Context):
    for p in ctx.prims_of(UsdSkel.Skeleton):
        joints = UsdSkel.Skeleton(p).GetJointsAttr().Get() or []
        if len(joints) > ctx.config.max_joints:
            yield ctx.issue("K001", p.GetPath(), f"{len(joints)} joints exceeds the budget of {ctx.config.max_joints}.")


@rule("K002", "skeleton", E, "Skinned meshes have complete skinning data")
def skinning(ctx: Context):
    for p in ctx.prims_of(UsdGeom.Mesh):
        if not p.HasAPI(UsdSkel.BindingAPI):
            continue
        b = UsdSkel.BindingAPI(p)
        idx, wts = b.GetJointIndicesPrimvar(), b.GetJointWeightsPrimvar()
        if not (idx and idx.HasValue() and wts and wts.HasValue()):
            yield ctx.issue("K002", p.GetPath(), "SkelBindingAPI applied but jointIndices/jointWeights are missing.")
            continue
        if idx.GetElementSize() != wts.GetElementSize():
            yield ctx.issue("K002", p.GetPath(), "jointIndices and jointWeights have different element sizes.")
        elif idx.GetElementSize() > ctx.config.max_influences:
            yield ctx.issue("K002", p.GetPath(), f"{idx.GetElementSize()} influences per vertex (max "
                            f"{ctx.config.max_influences}); Unreal will drop the smallest weights.", severity=W)


@rule("K003", "skeleton", E, "Animations target joints that exist")
def anim_joints(ctx: Context):
    for p in ctx.prims_of(UsdSkel.Skeleton):
        skel = UsdSkel.Skeleton(p)
        joints = set(skel.GetJointsAttr().Get() or [])
        src = UsdSkel.BindingAPI(p).GetAnimationSourceRel().GetTargets() if p.HasAPI(UsdSkel.BindingAPI) else []
        for target in src:
            anim = UsdSkel.Animation(ctx.stage.GetPrimAtPath(target))
            if not anim:
                yield ctx.issue("K003", p.GetPath(), f"animationSource {target} is not a SkelAnimation.")
                continue
            missing = set(anim.GetJointsAttr().Get() or []) - joints
            if missing:
                yield ctx.issue("K003", target, f"{len(missing)} animated joint(s) not in the skeleton, "
                                f"e.g. {sorted(missing)[0]}.")


# ============================================================================ L
@rule("L001", "lighting", I, "A Parity lighting rig is present")
def rig_present(ctx: Context):
    if not ctx.prims_of(UsdLux.DistantLight):
        yield ctx.issue("L001", "/", "No sun (DistantLight): viewport and look-dev use the default rig.")


@rule("L002", "lighting", W, "Only one sun")
def one_sun(ctx: Context):
    suns = [p for p in ctx.prims_of(UsdLux.DistantLight) if p.GetAttribute(SUN_ATTR).Get()]
    if len(suns) > 1:
        yield ctx.issue("L002", suns[1].GetPath(), f"{len(suns)} lights have parity:sun = true; only the first is used.")
