import math
import random

import pytest
from pxr import Gf

from parity.cameras import unwrap_degrees
from parity.convert import (axes_to_rotator, basis, convert_point, lens_mm, rotator_to_axes,
                            usd_matrix_to_ue)


def close(a, b, tol=1e-6):
    return all(math.isclose(x, y, abs_tol=tol) for x, y in zip(a, b))


def mv(m, v):
    return tuple(sum(m[i][k] * v[k] for k in range(3)) for i in range(3))


def random_rotation(rng) -> Gf.Matrix4d:
    axis = Gf.Vec3d(rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-1, 1)).GetNormalized()
    return Gf.Matrix4d(1).SetRotate(Gf.Rotation(axis, rng.uniform(-180, 180)))


def test_points_follow_unreals_usd_importer():
    # Y-up: rotate to Z-up then mirror Y  ->  (x, z, y); scaled to centimetres
    assert convert_point((1, 2, 3), "Y", 0.01) == (1, 3, 2)
    assert convert_point((1, 2, 3), "Y", 1.0) == (100, 300, 200)
    assert convert_point((1, 2, 3), "Z", 0.01) == (1, -2, 3)


@pytest.mark.parametrize("up", ["Y", "Z"])
def test_basis_is_an_involution_with_negative_determinant(up):
    C = basis(up)
    for v in [(1, 0, 0), (0, 1, 0), (0, 0, 1)]:
        assert close(mv(C, mv(C, v)), v)
    det = (C[0][0] * (C[1][1] * C[2][2] - C[1][2] * C[2][1]) - C[0][1] * (C[1][0] * C[2][2] - C[1][2] * C[2][0])
           + C[0][2] * (C[1][0] * C[2][1] - C[1][1] * C[2][0]))
    assert det == -1


def test_rotator_round_trip():
    rng = random.Random(7)
    for _ in range(500):
        p, y, r = rng.uniform(-89, 89), rng.uniform(-180, 180), rng.uniform(-180, 180)
        assert close(axes_to_rotator(*rotator_to_axes(p, y, r)), (p, y, r), 1e-7)


def test_default_usd_camera_looks_down_unreal_minus_y():
    xf = usd_matrix_to_ue(Gf.Matrix4d(1), "Y", 0.01, camera=True)
    pitch, yaw, roll = xf.rotation
    assert close((pitch, yaw, roll), (0, -90, 0))


def test_camera_pointing_down():
    m = Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Vec3d(1, 0, 0), -90))  # USD camera looks at -Y
    assert math.isclose(usd_matrix_to_ue(m, "Y", 0.01, camera=True).rotation[0], -90, abs_tol=1e-6)


@pytest.mark.parametrize("up", ["Y", "Z"])
def test_camera_orientation_matches_for_random_rotations(up):
    rng = random.Random(1)
    C = basis(up)
    for _ in range(300):
        m = random_rotation(rng)
        m.SetTranslateOnly(Gf.Vec3d(rng.uniform(-50, 50), rng.uniform(-50, 50), rng.uniform(-50, 50)))
        xf = usd_matrix_to_ue(m, up, 0.01, camera=True)
        x, _, z = rotator_to_axes(*xf.rotation)
        forward = mv(C, (-m[2][0], -m[2][1], -m[2][2]))
        upv = mv(C, (m[1][0], m[1][1], m[1][2]))
        assert close(x, forward, 1e-6) and close(z, upv, 1e-6)
        assert close(xf.location, convert_point((m[3][0], m[3][1], m[3][2]), up, 0.01))


@pytest.mark.parametrize("up", ["Y", "Z"])
def test_object_rotation_conjugates_by_basis(up):
    rng = random.Random(3)
    C = basis(up)
    for _ in range(300):
        m = random_rotation(rng)
        xf = usd_matrix_to_ue(m, up, 0.01)
        axes = rotator_to_axes(*xf.rotation)
        # Unreal local axis i must be the converted image of USD local axis C(i)
        for i in range(3):
            j = [k for k in range(3) if C[k][i] != 0][0]
            sign = C[j][i]
            usd_axis = tuple(sign * m[j][c] for c in range(3))
            assert close(axes[i], mv(C, usd_axis), 1e-6)


def test_scale_and_mirror():
    m = Gf.Matrix4d(1).SetScale(Gf.Vec3d(2, 3, 4))
    assert close(usd_matrix_to_ue(m, "Y", 0.01).scale, (2, 4, 3))
    mirrored = Gf.Matrix4d(1).SetScale(Gf.Vec3d(-1, 1, 1))
    xf = usd_matrix_to_ue(mirrored, "Z", 0.01)
    assert xf.scale[0] < 0


def test_lens_units():
    assert lens_mm(50, 0.01) == pytest.approx(50)      # cm stage: tenths of a unit = mm
    assert lens_mm(0.5, 1.0) == pytest.approx(50)      # metre stage
    assert lens_mm(5, 0.1) == pytest.approx(50)        # decimetre stage


def test_unwrap_degrees():
    assert unwrap_degrees([170, 179, -179, -170]) == [170, 179, 181, 190]
    assert unwrap_degrees([-170, 175, 10]) == [-170, -185, -350]
    assert unwrap_degrees([0, 359, 0]) == [0, -1, 0]
