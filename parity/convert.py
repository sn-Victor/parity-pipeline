"""USD -> Unreal coordinate conversion, in pure Python (no NumPy) so it runs
inside Unreal's and Maya's bundled interpreters.

USD is right-handed with Y-up or Z-up and arbitrary units. Unreal is
left-handed, Z-up, centimetres, with Rotators in degrees. These functions
reproduce the convention of Unreal's own USD importer (rotate Y-up to Z-up,
then mirror Y), so actors and cameras we create line up with geometry the
engine imports itself.

Matrices are plain nested lists. USD (Gf) matrices are row-vector:
p' = p * M, so the rows of the upper 3x3 are the images of the local axes.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

Vec3 = tuple[float, float, float]


def basis(up_axis: str) -> list[list[float]]:
    """3x3 change of basis from USD world axes to Unreal world axes (orthonormal,
    det = -1 because of the handedness flip; it is its own inverse)."""
    if up_axis.upper() == "Y":
        return [[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, 1.0, 0.0]]
    if up_axis.upper() == "Z":
        return [[1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, 1.0]]
    raise ValueError(f"unsupported up axis {up_axis!r}")


def to_cm(meters_per_unit: float) -> float:
    return meters_per_unit * 100.0


def _mv(m, v) -> Vec3:
    return (m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
            m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
            m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2])


def _len(v) -> float:
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def _norm(v) -> Vec3:
    n = _len(v)
    if n < 1e-12:
        raise ValueError("degenerate (zero-length) axis in transform")
    return (v[0] / n, v[1] / n, v[2] / n)


def _cross(a, b) -> Vec3:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a, b) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def convert_point(p: Vec3, up_axis: str, meters_per_unit: float) -> Vec3:
    s = to_cm(meters_per_unit)
    x, y, z = _mv(basis(up_axis), p)
    return (x * s, y * s, z * s)


def convert_direction(d: Vec3, up_axis: str) -> Vec3:
    return _mv(basis(up_axis), d)


# ---------------------------------------------------------------- Unreal rotators
def rotator_to_axes(pitch: float, yaw: float, roll: float) -> tuple[Vec3, Vec3, Vec3]:
    """Unreal FRotationMatrix: the X (forward), Y (right) and Z (up) axes."""
    p, y, r = math.radians(pitch), math.radians(yaw), math.radians(roll)
    sp, cp = math.sin(p), math.cos(p)
    sy, cy = math.sin(y), math.cos(y)
    sr, cr = math.sin(r), math.cos(r)
    x_axis = (cp * cy, cp * sy, sp)
    y_axis = (sr * sp * cy - cr * sy, sr * sp * sy + cr * cy, -sr * cp)
    z_axis = (-(cr * sp * cy + sr * sy), cy * sr - cr * sp * sy, cr * cp)
    return x_axis, y_axis, z_axis


def axes_to_rotator(x_axis: Vec3, y_axis: Vec3, z_axis: Vec3) -> tuple[float, float, float]:
    """Unreal FMatrix::Rotator(): (pitch, yaw, roll) in degrees."""
    pitch = math.degrees(math.atan2(x_axis[2], math.sqrt(x_axis[0] ** 2 + x_axis[1] ** 2)))
    yaw = math.degrees(math.atan2(x_axis[1], x_axis[0]))
    _, sy_axis, _ = rotator_to_axes(pitch, yaw, 0.0)
    roll = math.degrees(math.atan2(_dot(z_axis, sy_axis), _dot(y_axis, sy_axis)))
    return pitch, yaw, roll


# ------------------------------------------------------------------- transforms
@dataclass
class UETransform:
    location: Vec3          # cm
    rotation: tuple[float, float, float]  # (pitch, yaw, roll) degrees
    scale: Vec3

    def as_dict(self) -> dict:
        return {"location": list(self.location), "rotation": list(self.rotation),
                "scale": list(self.scale)}


def _rows(m) -> list[list[float]]:
    return [[float(m[i][j]) for j in range(4)] for i in range(4)]


def usd_matrix_to_ue(matrix, up_axis: str, meters_per_unit: float,
                     camera: bool = False) -> UETransform:
    """Convert a USD local-to-world matrix (Gf.Matrix4d or nested rows) to an
    Unreal transform. With camera=True the result orients an Unreal camera
    (looks down +X) the way the USD camera (looks down -Z, +Y up) is oriented."""
    m = _rows(matrix)
    C = basis(up_axis)
    location = convert_point((m[3][0], m[3][1], m[3][2]), up_axis, meters_per_unit)
    axes = [(m[i][0], m[i][1], m[i][2]) for i in range(3)]   # images of local X, Y, Z
    scales = [_len(a) for a in axes]
    n = [_norm(a) for a in axes]

    if camera:
        forward = _mv(C, (-n[2][0], -n[2][1], -n[2][2]))
        up = _mv(C, n[1])
        # re-orthogonalise in case of shear
        x = _norm(forward)
        z = _norm(tuple(u - _dot(up, x) * xx for u, xx in zip(up, x)))
        y = _cross(z, x)
        return UETransform(location, axes_to_rotator(x, y, z), (1.0, 1.0, 1.0))

    # mirrored transforms: fold the reflection into a negative X scale
    if _dot(_cross(n[0], n[1]), n[2]) < 0:
        n[0] = (-n[0][0], -n[0][1], -n[0][2])
        scales[0] = -scales[0]
    # R_ue = C * R * C: columns of R are the local axes; local axes are
    # permuted by C as well because the mesh data itself gets converted.
    R = [[n[j][i] for j in range(3)] for i in range(3)]  # column j = axis j
    CR = [[sum(C[i][k] * R[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
    RUE = [[sum(CR[i][k] * C[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
    x = (RUE[0][0], RUE[1][0], RUE[2][0])
    y = (RUE[0][1], RUE[1][1], RUE[2][1])
    z = (RUE[0][2], RUE[1][2], RUE[2][2])
    sx, sy, sz = scales
    scale = (sx, sz, sy) if up_axis.upper() == "Y" else (sx, sy, sz)
    return UETransform(location, axes_to_rotator(x, y, z), scale)


# ------------------------------------------------------------------------ lenses
def lens_mm(value: float, meters_per_unit: float) -> float:
    """USD focal length / apertures are in tenths of a scene unit (mm when the
    stage is in centimetres)."""
    return value * meters_per_unit * 100.0
