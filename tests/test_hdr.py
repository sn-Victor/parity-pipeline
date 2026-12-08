"""Float images written without NumPy (parity.hdr), and the claim the Unreal
look-dev sky light rests on: a sky/ground hemisphere has hemi(N)'s irradiance."""
import array
import math

import numpy as np
import pytest

from parity.hdr import from_rgbe, read_pfm, rgbe, write_hemisphere_hdr, write_pfm
from parity.shading import brdf
from parity.shading.compare import load_pfm


def test_pfm_round_trips_top_row_first(tmp_path):
    w, h = 3, 2
    values = array.array("f", [float(i) for i in range(w * h * 3)])
    path = tmp_path / "a.pfm"
    write_pfm(path, w, h, values)
    assert path.read_bytes().startswith(b"PF\n3 2\n-1.0\n")
    assert read_pfm(path) == (w, h, values)
    img = load_pfm(path)                                     # the NumPy reader the comparison uses
    assert img.shape == (2, 3, 3) and img[0, 0].tolist() == [0.0, 1.0, 2.0] and img[1, 2, 2] == 17.0


def test_pfm_needs_a_full_image(tmp_path):
    with pytest.raises(ValueError, match="2x2"):
        write_pfm(tmp_path / "a.pfm", 2, 2, [0.0] * 9)


@pytest.mark.parametrize("rgb", [(0.35, 0.45, 0.65), (0.15, 0.13, 0.12), (4.0, 2.0, 0.4), (0.0, 0.0, 0.0)])
def test_rgbe_keeps_a_colour_to_its_8_bit_mantissa(rgb):
    back = from_rgbe(rgbe(*rgb))     # one shared exponent: precision is relative to the brightest channel
    assert back == pytest.approx(rgb, abs=max(rgb) / 128 + 1e-6)


def test_the_hemisphere_is_sky_above_the_horizon_and_ground_below(tmp_path):
    sky, ground = (0.35, 0.45, 0.65), (0.15, 0.13, 0.12)
    data = write_hemisphere_hdr(tmp_path / "h.hdr", sky, ground, width=16).read_bytes()
    header, pixels = data.split(b"-Y 8 +X 16\n")
    assert header.startswith(b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n")
    assert len(pixels) == 16 * 8 * 4
    assert from_rgbe(pixels[:4]) == pytest.approx(sky, rel=0.01)               # top row
    assert from_rgbe(pixels[16 * 4 * 3:16 * 4 * 3 + 4]) == pytest.approx(sky, rel=0.01)    # just above the horizon
    assert from_rgbe(pixels[16 * 4 * 4:16 * 4 * 4 + 4]) == pytest.approx(ground, rel=0.01)  # just below
    assert from_rgbe(pixels[-4:]) == pytest.approx(ground, rel=0.01)


@pytest.mark.parametrize("tilt", [0.0, 30.0, 75.0, 90.0, 120.0, 180.0])
def test_a_sky_ground_hemisphere_has_the_irradiance_of_hemi(tilt):
    """E/pi of an environment that is sky above the horizon and ground below,
    integrated numerically over the normal's hemisphere, is hemi(N): what the
    shared shading model's ambient diffuse uses, and why Unreal's look-dev sky
    light is that environment."""
    sky, ground, up = np.array([0.35, 0.45, 0.65]), np.array([0.15, 0.13, 0.12]), np.array([0.0, 0.0, 1.0])
    t = math.radians(tilt)
    n = np.array([math.sin(t), 0.0, math.cos(t)])
    # directions on the normal's hemisphere, cosine-weighted (a midpoint grid in disk coordinates)
    k = 400
    u = (np.arange(k) + 0.5) / k
    r, phi = np.sqrt(u)[:, None], 2 * np.pi * u[None, :]
    local = np.stack([r * np.cos(phi), r * np.sin(phi), np.sqrt(1 - r * r) + 0 * phi], -1).reshape(-1, 3)
    a = np.array([1.0, 0.0, 0.0]) if abs(n[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    tx = np.cross(n, a)
    tx /= np.linalg.norm(tx)
    ty = np.cross(n, tx)
    dirs = local[:, :1] * tx + local[:, 1:2] * ty + local[:, 2:] * n
    radiance = np.where((dirs @ up)[:, None] > 0, sky, ground)
    e_over_pi = radiance.mean(0)                       # cosine-weighted mean = E / pi
    assert e_over_pi == pytest.approx(brdf.hemi(n, up, sky, ground), abs=2e-3)


def test_a_rigs_hemisphere_cubemap_is_named_after_its_colours():
    from parity.hdr import hemisphere_name
    from parity.manifest import _rv
    from parity.schema import LightingRig
    rig = LightingRig()
    name = hemisphere_name(rig.sky_color, rig.ground_color)
    assert name.startswith("T_ParityHemisphere_") and len(name) == len("T_ParityHemisphere_") + 8
    # the Unreal check rebuilds the name from the manifest's rounded colours
    assert hemisphere_name(_rv(rig.sky_color), _rv(rig.ground_color)) == name
    assert hemisphere_name((0.4, 0.45, 0.65), rig.ground_color) != name
