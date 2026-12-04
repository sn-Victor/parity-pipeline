"""Change a stage's up axis and units by baking the conversion into the data.

USD does not convert between layers with different upAxis/metersPerUnit, and
Unreal's importer only converts the stage as a whole. A Z-up, metre file from
Blender (or Houdini) next to Y-up, centimetre files from Maya therefore breaks
layout reuse, and fixing the metadata alone would only relabel the numbers.

Some exporters "convert" by putting rotate(-90)/scale(100) on the root prims.
That looks right in a viewer, but Unreal then imports meshes in the old units
on actors scaled by 100, which breaks collision, physics mass and Blueprint
spawn scale. This module bakes the change instead, so the result is
indistinguishable from a file authored natively in the target convention:

  points, normals, velocities, extents, role-typed primvars   p' = p . C
  every transform                     L' = E . C^-1 . L . C . E_parent^-1
  cameras: lens, apertures, clipping, focus distance (scene-unit values)
  lights: sizes;  skeletons: bind/rest transforms, animation, blend shapes

C is the change of basis (axis rotation R times uniform scale s, row-vector
convention like Gf). E is R for cameras and lights (which look down their local
-Z in every convention, so their local frame must not be re-interpreted) and
the identity for everything else. R is always a signed axis permutation with
determinant +1, which keeps the vectorised maths below exact.

It writes through the stage's edit target, so it can rebase a file in place or
author the change into an override layer (the validator's --fix-layer mode).
DCC importers use rebased_file() to hand their USD reader a copy that is
already in the scene's convention.
"""
from __future__ import annotations

import contextlib
import math
import os
from dataclasses import dataclass
from functools import cached_property

from pxr import Gf, Usd, UsdGeom, UsdSkel

try:
    import numpy as np
except ImportError:          # Unreal's Python: the validator finds conversions; rebasing them needs NumPy
    np = None

from .cameras import is_aimed

_UP = {"Y": (0.0, 1.0, 0.0), "Z": (0.0, 0.0, 1.0)}


def axis_rotation(from_up: str, to_up: str) -> Gf.Matrix3d:
    """Row-vector rotation taking from_up's world axes to to_up's.

    Z-up -> Y-up is (x, y, z) -> (x, z, -y): Blender's front view (looking
    down +Y) lands on Maya's front view (looking down -Z)."""
    f, t = from_up.upper(), to_up.upper()
    if f not in _UP or t not in _UP:
        raise ValueError(f"unsupported up axis {from_up!r} -> {to_up!r}")
    if f == t:
        return Gf.Matrix3d(1.0)
    if (f, t) == ("Z", "Y"):
        return Gf.Matrix3d(1, 0, 0, 0, 0, -1, 0, 1, 0)
    return Gf.Matrix3d(1, 0, 0, 0, 0, 1, 0, -1, 0)      # Y -> Z


def _vt_like(v, a: np.ndarray):
    """A Vt array of v's type and element precision holding a."""
    return type(v).FromNumpy(np.ascontiguousarray(a, dtype=np.asarray(v).dtype))


@dataclass
class Rebase:
    """The change of basis between two (up axis, metersPerUnit) conventions."""
    from_up: str
    from_mpu: float
    to_up: str
    to_mpu: float

    def __post_init__(self):
        self.R3 = axis_rotation(self.from_up, self.to_up)
        self.s = float(self.from_mpu) / float(self.to_mpu)
        self.R = _m4_from_m3(self.R3)
        self.R_inv = self.R.GetInverse()
        self.C = self.R * Gf.Matrix4d(1.0).SetScale(self.s)
        self.C_inv = self.C.GetInverse()

    @cached_property
    def Rn(self):
        """R3 as a NumPy array (rows = images of the basis vectors), for whole arrays of values."""
        return np.array(self.R3, dtype=np.float64)

    @property
    def identity(self) -> bool:
        return self.from_up.upper() == self.to_up.upper() and math.isclose(self.s, 1.0, rel_tol=1e-12)

    # -- values
    def point(self, v):
        return Gf.Vec3d(*v) * self.R3 * self.s

    def direction(self, v):
        return Gf.Vec3d(*v) * self.R3

    def conj(self, m: Gf.Matrix4d) -> Gf.Matrix4d:
        """C^-1 . m . C: a transform expressed in the new basis."""
        return self.C_inv * Gf.Matrix4d(m) * self.C

    def points(self, arr, scale: bool = True):
        a = np.asarray(arr, dtype=np.float64).reshape(-1, 3) @ self.Rn
        return a * self.s if scale else a

    def quats(self, v):
        """Rotations (a Vt quaternion array) in the new basis, R^-1 . M(q) . R.
        R is a proper rotation, so that is the same angle about the rotated
        axis: (xyz, w) -> (xyz . R, w), with w's sign kept (no flips between
        animation samples)."""
        q = np.asarray(v, dtype=np.float64).reshape(-1, 4)    # Gf stores x, y, z, w
        out = q.copy()
        out[:, :3] = q[:, :3] @ self.Rn
        return _vt_like(v, out)

    def scales(self, v):
        """Per-axis scales (a Vt vec3 array): the axes swap, signs don't apply."""
        return _vt_like(v, np.asarray(v, dtype=np.float64).reshape(-1, 3) @ np.abs(self.Rn))


def _m4_from_m3(m3: Gf.Matrix3d) -> Gf.Matrix4d:
    # (indexing a Gf matrix returns a copy of the row, so build it in one go)
    return Gf.Matrix4d(m3[0][0], m3[0][1], m3[0][2], 0.0,
                       m3[1][0], m3[1][1], m3[1][2], 0.0,
                       m3[2][0], m3[2][1], m3[2][2], 0.0,
                       0.0, 0.0, 0.0, 1.0)


@dataclass
class RebaseReport:
    from_up: str
    from_mpu: float
    to_up: str
    to_mpu: float
    transforms: int = 0
    point_attrs: int = 0
    cameras: int = 0
    lights: int = 0
    skeletons: int = 0

    def summary(self) -> str:
        return (f"rebased {self.from_up}-up {self.from_mpu:g} m/unit -> {self.to_up}-up {self.to_mpu:g} m/unit: "
                f"{self.transforms} transforms, {self.point_attrs} point attributes, {self.cameras} cameras, "
                f"{self.lights} lights, {self.skeletons} skeletons")


# ----------------------------------------------------------------------- helpers
def _times(attr: Usd.Attribute) -> list:
    samples = attr.GetTimeSamples()
    return list(samples) if samples else [Usd.TimeCode.Default()]


def _authored(attr) -> bool:
    return bool(attr) and attr.HasAuthoredValue()


def _map_attr(attr: Usd.Attribute, fn, fallback: bool = False) -> bool:
    """Rewrite every sample (or the default) of attr through fn. fallback=True
    also authors fn(schema fallback) when the attribute isn't authored: for
    values in scene units, whose fallback means something else in new units."""
    if not _authored(attr):
        if fallback and attr and attr.Get() is not None:
            attr.Set(fn(attr.Get()))
            return True
        return False
    values = [(t, attr.Get(t)) for t in _times(attr)]
    for t, v in values:
        if v is not None:
            attr.Set(fn(v), t)
    return True


def _scale_attrs(prim: Usd.Prim, names, s: float) -> None:
    """Multiply length-valued attributes (floats or Gf vectors) by s, including
    unauthored ones: a camera's fallback 50 (tenths of a unit) is 50 mm at
    centimetres but 5 m at metres."""
    for name in names:
        _map_attr(prim.GetAttribute(name), lambda v: type(v)(v * s), fallback=True)


def _rebase_vec3_attr(attr, rb: Rebase, scale: bool, normalize: bool = False) -> bool:
    is_array = attr.GetTypeName().isArray

    def fn(v):
        if not is_array:
            return type(v)(*rb.points([v], scale)[0])
        a = rb.points(v, scale)
        if normalize:
            n = np.linalg.norm(a, axis=1, keepdims=True)
            a = np.divide(a, n, out=np.zeros_like(a), where=n > 1e-12)
        return _vt_like(v, a)
    return _map_attr(attr, fn)


def _xform_parent(prim: Usd.Prim) -> Usd.Prim | None:
    p = prim.GetParent()
    while p and not p.IsPseudoRoot():
        if p.IsA(UsdGeom.Xformable):
            return p
        p = p.GetParent()
    return None


# ---------------------------------------------------------------- transforms
def _rebase_transform(prim: Usd.Prim, rb: Rebase, aimed: bool) -> bool:
    xf = UsdGeom.Xformable(prim)
    ops = xf.GetOrderedXformOps()
    resets = xf.GetResetXformStack()
    E = rb.R if aimed else Gf.Matrix4d(1.0)
    parent = None if resets else _xform_parent(prim)
    Ep_inv = rb.R_inv if parent is not None and is_aimed(parent) else Gf.Matrix4d(1.0)
    if not ops and E * Ep_inv == Gf.Matrix4d(1.0):
        return False          # untransformed, and stays so (a camera under an Xform needs E: below)

    times = xf.GetTimeSamples() or [Usd.TimeCode.Default()]
    new = [(t, E * rb.conj(xf.GetLocalTransformation(t)) * Ep_inv) for t in times]

    layer = prim.GetStage().GetEditTarget().GetLayer()
    spec = layer.GetPrimAtPath(prim.GetPath())
    for op in ops:                       # drop the old ops this layer authored
        if spec and op.GetAttr().GetName() in spec.properties:
            prim.RemoveProperty(op.GetAttr().GetName())
    xf.ClearXformOpOrder()
    suffix = "rebased" if prim.HasAttribute("xformOp:transform") and \
        prim.GetAttribute("xformOp:transform").HasAuthoredValue() else ""
    op = xf.AddTransformOp(UsdGeom.XformOp.PrecisionDouble, suffix)
    xf.SetResetXformStack(resets)
    for t, m in new:
        op.Set(m, t)
    return True


# ----------------------------------------------------------------- geometry
_POINT_ATTRS = (("points", True, False), ("velocities", True, False), ("accelerations", True, False),
                ("normals", False, True), ("positions", True, False))
_IMPLICIT_LENGTHS = ("size", "radius", "height", "length")       # cubes, spheres, cylinders...


def _rebase_geometry(prim: Usd.Prim, rb: Rebase, report: RebaseReport) -> None:
    for name, scale, normalize in _POINT_ATTRS:
        a = prim.GetAttribute(name)
        if "3" in str(a.GetTypeName()) and _rebase_vec3_attr(a, rb, scale, normalize):
            report.point_attrs += 1
    widths = prim.GetAttribute("widths")
    if prim.IsA(UsdGeom.PointBased) and _map_attr(widths, lambda v: _vt_like(v, np.asarray(v, np.float64) * rb.s)):
        report.point_attrs += 1
    for pv in UsdGeom.PrimvarsAPI(prim).GetPrimvars():
        if pv.GetPrimvarName() == "normals" or not _authored(pv.GetAttr()):
            continue
        role = pv.GetTypeName().role
        if role in ("Point", "Vector", "Normal") and "3" in str(pv.GetTypeName()):
            if _rebase_vec3_attr(pv.GetAttr(), rb, scale=role != "Normal", normalize=role == "Normal"):
                report.point_attrs += 1
        elif pv.GetPrimvarName() == "skel:geomBindTransform":
            _map_attr(pv.GetAttr(), rb.conj)
    if prim.IsA(UsdGeom.PointInstancer):
        inst = UsdGeom.PointInstancer(prim)
        _map_attr(inst.GetOrientationsAttr(), rb.quats)
        _map_attr(inst.GetScalesAttr(), rb.scales)
    if prim.IsA(UsdGeom.Gprim) and not prim.IsA(UsdGeom.PointBased):
        _scale_attrs(prim, _IMPLICIT_LENGTHS, rb.s)
        axis = prim.GetAttribute("axis")
        if _authored(axis):
            def remap(token):
                d = rb.direction({"X": (1, 0, 0), "Y": (0, 1, 0), "Z": (0, 0, 1)}[str(token)])
                return "XYZ"[max(range(3), key=lambda i: abs(d[i]))]
            _map_attr(axis, remap)
    _rebase_extent(prim, rb)


def _rebase_extent(prim: Usd.Prim, rb: Rebase) -> None:
    def fn(ext):
        # a signed axis permutation maps the box corners lo/hi to opposite corners
        c = rb.points([ext[0], ext[1]])
        return _vt_like(ext, np.stack([c.min(axis=0), c.max(axis=0)]))
    _map_attr(prim.GetAttribute("extent"), fn)


# -------------------------------------------------------- cameras and lights
# focal length / apertures are in tenths of a scene unit (parity.convert.lens_mm)
_CAMERA_LENGTHS = ("focalLength", "horizontalAperture", "verticalAperture", "horizontalApertureOffset",
                   "verticalApertureOffset", "focusDistance", "clippingRange")
_LIGHT_LENGTHS = ("inputs:radius", "inputs:width", "inputs:height", "inputs:length", "radius", "width",
                  "height", "length")


# ------------------------------------------------------------------ skeletons
def _rebase_skeleton(prim: Usd.Prim, rb: Rebase) -> None:
    skel = UsdSkel.Skeleton(prim)
    for attr in (skel.GetBindTransformsAttr(), skel.GetRestTransformsAttr()):
        _map_attr(attr, lambda v: type(v)([rb.conj(m) for m in v]))


def _rebase_skel_animation(prim: Usd.Prim, rb: Rebase) -> None:
    anim = UsdSkel.Animation(prim)
    _rebase_vec3_attr(anim.GetTranslationsAttr(), rb, scale=True)
    _map_attr(anim.GetRotationsAttr(), rb.quats)
    _map_attr(anim.GetScalesAttr(), rb.scales)


def _rebase_blendshape(prim: Usd.Prim, rb: Rebase) -> None:
    shape = UsdSkel.BlendShape(prim)
    _rebase_vec3_attr(shape.GetOffsetsAttr(), rb, scale=True)
    _rebase_vec3_attr(shape.GetNormalOffsetsAttr(), rb, scale=False)


# ------------------------------------------------------------------- driver
def _rebase_prims(prims, rb: Rebase, report: RebaseReport, lens: bool = True) -> None:
    """lens=False leaves camera lens values alone (they are defined in the
    stage's units, so a conversion inside the stage doesn't touch them)."""
    # no Sdf.ChangeBlock: the Usd reads below need composed data, which a
    # change block defers (and each prim only depends on its own local values)
    for prim in prims:
        aimed = is_aimed(prim)
        if prim.IsA(UsdGeom.Xformable) and _rebase_transform(prim, rb, aimed):
            report.transforms += 1
        if prim.IsA(UsdGeom.Gprim) or prim.IsA(UsdGeom.PointInstancer):
            _rebase_geometry(prim, rb, report)
        if prim.IsA(UsdGeom.Camera):
            if lens:
                _scale_attrs(prim, _CAMERA_LENGTHS, rb.s)
            report.cameras += 1
        elif aimed:
            _scale_attrs(prim, _LIGHT_LENGTHS, rb.s)
            report.lights += 1
        if prim.IsA(UsdSkel.Skeleton):
            _rebase_skeleton(prim, rb)
            report.skeletons += 1
        if prim.IsA(UsdSkel.Animation):
            _rebase_skel_animation(prim, rb)
        if prim.IsA(UsdSkel.BlendShape):
            _rebase_blendshape(prim, rb)


def rebase_stage(stage: Usd.Stage, up_axis: str, meters_per_unit: float) -> RebaseReport:
    """Bake a change to (up_axis, meters_per_unit) into every prim, then author
    the new stage metadata. Edits go to the stage's current edit target."""
    from_up = UsdGeom.GetStageUpAxis(stage)
    from_mpu = UsdGeom.GetStageMetersPerUnit(stage)
    rb = Rebase(from_up, from_mpu, up_axis.upper(), meters_per_unit)
    report = RebaseReport(from_up, from_mpu, up_axis.upper(), meters_per_unit)
    if not rb.identity:
        _rebase_prims([p for p in stage.Traverse() if not p.IsInstanceProxy()], rb, report)
    UsdGeom.SetStageUpAxis(stage, up_axis.upper())
    UsdGeom.SetStageMetersPerUnit(stage, meters_per_unit)
    return report


# ------------------------------------------------- exporter conversion wrappers
_UNIT_MANTISSAS = (1.0, 2.54, 3.048, 9.144)     # metric, inch, foot, yard (x 10^k)


def _unit_ratio(s: float) -> bool:
    """Is s a ratio between two length units (cm/m = 100, in/cm = 2.54...)?"""
    if s <= 0:
        return False
    for value in (s, 1.0 / s):
        mantissa = value / 10.0 ** math.floor(math.log10(value) + 1e-9)
        if any(math.isclose(mantissa, m, rel_tol=1e-4) for m in _UNIT_MANTISSAS):
            return True
    return False


def root_conversion(prim: Usd.Prim) -> Rebase | None:
    """When prim's own transform is just an up-axis and/or unit conversion -
    the rotate(-90) / scale(100) some exporters wrap a scene in - the Rebase it
    amounts to: from the convention its children are authored in to the
    stage's. None for any other transform (or none), and for prims that can't
    be wrappers: a mesh, camera or light places itself (a light's or camera's
    axis rotation is its aim), and a group with nothing transformable below it
    has nothing to carry the conversion."""
    xf = UsdGeom.Xformable(prim)
    if not xf or not xf.GetOrderedXformOps() or xf.GetResetXformStack() or xf.TransformMightBeTimeVarying():
        return None
    if prim.IsA(UsdGeom.Gprim) or is_aimed(prim) or not any(c.IsA(UsdGeom.Xformable) for c in prim.GetAllChildren()):
        return None
    m = xf.GetLocalTransformation(Usd.TimeCode.Default())
    rows = [Gf.Vec3d(m[i][0], m[i][1], m[i][2]) for i in range(3)]
    s = rows[0].GetLength()
    if s <= 0 or m.ExtractTranslation().GetLength() > 1e-6 * max(1.0, s) or \
            any(abs(r.GetLength() - s) > 1e-6 * s for r in rows):
        return None
    to_up = UsdGeom.GetStageUpAxis(prim.GetStage())
    to_mpu = UsdGeom.GetStageMetersPerUnit(prim.GetStage())
    for from_up in ("Y", "Z"):
        axes = axis_rotation(from_up, to_up)
        if all(abs(rows[i][j] / s - axes[i][j]) < 1e-5 for i in range(3) for j in range(3)):
            if from_up == to_up.upper() and not _unit_ratio(s):
                return None                   # an ordinary scale, not a unit conversion
            rb = Rebase(from_up, s * to_mpu, to_up, to_mpu)
            return None if rb.identity else rb
    return None


def unwrap(prim: Usd.Prim, report: RebaseReport | None = None) -> Rebase | None:
    """Bake a conversion transform on prim (see root_conversion) into
    everything below it, and drop it. A viewer shows the same thing; Unreal
    gets meshes in the stage's units on unscaled actors. Camera lens values are
    left as authored: USD defines them in the stage's units already."""
    rb = root_conversion(prim)
    if rb is None:
        return None
    report = report or RebaseReport(rb.from_up, rb.from_mpu, rb.to_up, rb.to_mpu)
    _rebase_prims([p for p in Usd.PrimRange(prim) if p != prim and not p.IsInstanceProxy()], rb, report,
                  lens=False)
    xf = UsdGeom.Xformable(prim)
    spec = prim.GetStage().GetEditTarget().GetLayer().GetPrimAtPath(prim.GetPath())
    for op in xf.GetOrderedXformOps():
        if spec and op.GetAttr().GetName() in spec.properties:
            prim.RemoveProperty(op.GetAttr().GetName())
    xf.ClearXformOpOrder()
    return rb


def rebased_copy(stage: Usd.Stage, up_axis: str, meters_per_unit: float) -> Usd.Stage:
    """A flattened, in-memory copy of stage baked into (up_axis, meters_per_unit)."""
    copy = Usd.Stage.Open(stage.Flatten())
    rebase_stage(copy, up_axis, meters_per_unit)
    return copy


@contextlib.contextmanager
def rebased_file(stage: Usd.Stage, source_path: str, up_axis: str, meters_per_unit: float, edit=None):
    """For DCC importers: write a rebased copy of stage beside source_path (so
    relative asset paths still resolve), yield (copy, path), then delete the
    file. edit(copy) may adjust the copy before it is written."""
    copy = rebased_copy(stage, up_axis, meters_per_unit)
    if edit is not None:
        edit(copy)
    stem = os.path.splitext(os.path.basename(source_path))[0]
    path = os.path.join(os.path.dirname(os.path.abspath(source_path)), f".{stem}.parity_import.usdc")
    copy.GetRootLayer().Export(path)
    try:
        yield copy, path
    finally:
        with contextlib.suppress(OSError):
            os.remove(path)


__all__ = [
    "Rebase",
    "RebaseReport",
    "axis_rotation",
    "rebase_stage",
    "rebased_copy",
    "rebased_file",
    "root_conversion",
    "unwrap",
]
