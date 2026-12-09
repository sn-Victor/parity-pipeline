import numpy as np
import pytest

from parity.materials import ParityMaterial
from parity.shading import brdf
from parity.shading.compare import ball_mask, compare, delta_e2000, heatmap, ssim
from parity.shading.reference import ball_normals, render_ball, to_uint8
from parity.schema import LightingRig

# Sharma, Wu & Dalal (2005) CIEDE2000 test data (pairs 1, 2, 7, 17, 25)
SHARMA = [
    ((50.0, 2.6772, -79.7751), (50.0, 0.0, -82.7485), 2.0425),
    ((50.0, 3.1571, -77.2803), (50.0, 0.0, -82.7485), 2.8615),
    ((50.0, 0.0, 0.0), (50.0, -1.0, 2.0), 2.3669),
    ((50.0, 2.5, 0.0), (73.0, 25.0, -18.0), 27.1492),
    ((60.2574, -34.0099, 36.2677), (60.4626, -34.1751, 39.4387), 1.2644),
]


@pytest.mark.parametrize("lab1, lab2, expected", SHARMA)
def test_ciede2000_matches_published_data(lab1, lab2, expected):
    assert delta_e2000(np.array(lab1), np.array(lab2)) == pytest.approx(expected, abs=1e-4)


def test_identical_images():
    img = to_uint8(render_ball(ParityMaterial("m"), size=64))
    r = compare(img, img)
    assert r.passed and r.mean_de == 0 and r.ssim == pytest.approx(1.0) and r.psnr == float("inf")


def test_visible_difference_fails():
    a = to_uint8(render_ball(ParityMaterial("a", {"baseColor": (0.5, 0.2, 0.2)}), size=64))
    b = to_uint8(render_ball(ParityMaterial("b", {"baseColor": (0.2, 0.2, 0.5)}), size=64))
    r = compare(a, b)
    assert not r.passed and r.mean_de > 5
    assert heatmap(r.de_map).shape == a.shape


def test_ssim_drops_with_noise():
    img = to_uint8(render_ball(ParityMaterial("m"), size=64))
    noisy = np.clip(img.astype(int) + np.random.default_rng(0).integers(-40, 40, img.shape), 0, 255).astype(np.uint8)
    assert ssim(img, noisy) < 0.9


def test_ball_mask_excludes_rim():
    m = ball_mask(100, erode_px=2)
    assert m[50, 50] and not m[0, 0] and not m[50, 1]


def test_env_brdf_bounded():
    for spec in (0.04, 0.5, 1.0):
        sc = np.full((50, 3), spec)
        for r in np.linspace(0, 1, 6):
            out = brdf.env_brdf_approx(sc, np.full(50, r), np.linspace(0.01, 1, 50))
            assert (out >= -1e-6).all() and (out <= 1.0 + 1e-6).all()


def test_lit_model_is_energy_plausible():
    """A white Lambertian surface under 1.0 irradiance, no ambient, reflects at most 1/pi at normal incidence."""
    n = np.array([[0.0, 0.0, 1.0]])
    out = brdf.shade_lit(n, np.array([0, 0, 1.0]), np.array([0, 0, 1.0]), np.array([0, 1.0, 0]),
                         np.ones(3), np.zeros(3), np.zeros(3), np.ones(3), 0.0, 1.0, 0.0, 1.0, np.zeros(3))
    assert out[0, 0] == pytest.approx(1 / np.pi, rel=1e-6)


def test_metal_has_no_diffuse():
    n = np.array([[0.0, 0.0, 1.0]])
    grazing_light = np.array([1.0, 0.0, 0.05]) / np.linalg.norm([1.0, 0.0, 0.05])
    out = brdf.shade_lit(n, np.array([0, 0, 1.0]), grazing_light, np.array([0, 1.0, 0]), np.ones(3),
                         np.zeros(3), np.zeros(3), np.ones(3), 1.0, 1.0, 0.5, 1.0, np.zeros(3))
    dielectric = brdf.shade_lit(n, np.array([0, 0, 1.0]), grazing_light, np.array([0, 1.0, 0]), np.ones(3),
                                np.zeros(3), np.zeros(3), np.ones(3), 0.0, 1.0, 0.5, 1.0, np.zeros(3))
    assert out[0, 0] < dielectric[0, 0]


def test_stylized_band_is_continuous():
    t = np.linspace(0, 1, 20001)
    b = brdf.band(t, np.full_like(t, 3.0), np.full_like(t, 0.05))
    assert np.abs(np.diff(b)).max() < 0.01
    assert b[0] == pytest.approx(0, abs=1e-6) and b[-1] == pytest.approx(1)


def test_tonemap_monotonic_and_bounded():
    x = np.linspace(0, 50, 2000)[:, None] * np.ones(3)
    y = brdf.tonemap(x, 0.0)
    # the transform is measured: interpolating neighbouring cells can dip by
    # about 1e-6, far below one 8-bit step
    assert (np.diff(y, axis=0) >= -1e-4).all() and y.max() <= 1.0 and y.min() >= 0.0
    assert y[0].max() < 1 / 255 and y[-1].min() > 254 / 255


def test_sun_direction_lights_the_expected_side():
    rig = LightingRig(sun_direction=(1.0, 0.0, 0.3), sky_color=(0, 0, 0), ground_color=(0, 0, 0))
    img = render_ball(ParityMaterial("m", {"baseColor": (0.8, 0.8, 0.8)}), rig, size=64)
    left, right = img[32, 8].mean(), img[32, 56].mean()
    assert right > left


def test_z_up_rig_matches_y_up_rig():
    m = ParityMaterial("m")
    y = render_ball(m, LightingRig(sun_direction=(0.3, 0.8, 0.5)), 32, "Y")
    z = render_ball(m, LightingRig(sun_direction=(0.3, -0.5, 0.8)), 32, "Z")  # same direction, Z-up
    assert np.allclose(y, z)


def test_ball_normals_unit_length():
    n, mask = ball_normals(33)
    assert np.allclose(np.linalg.norm(n[mask], axis=-1), 1.0)


# ------------------------------------------------------------- Unreal look-dev
def _capture(tmp_path, name, mat, scale=1.0, size=64):
    """What parity_unreal.lookdev writes: the linear ball as a PFM, top row first."""
    from parity.hdr import write_pfm
    from parity.shading.reference import render_ball_hdr
    hdr, _mask = render_ball_hdr(mat, LightingRig(), size)
    path = tmp_path / f"{name}_unreal_hdr.pfm"
    write_pfm(path, size, size, (hdr * scale).astype(np.float32).ravel().tolist())
    return str(path)


def test_an_unreal_capture_of_the_reference_shading_passes_and_a_brighter_one_fails(tmp_path):
    from parity.shading.compare import compare_unreal
    mat = ParityMaterial("toon", {"shadingModel": "stylized", "baseColor": (0.85, 0.2, 0.15), "rampSteps": 2.0})
    shading, final = compare_unreal(mat, _capture(tmp_path, "same", mat))
    assert shading.passed and shading.mean_de < 0.05 and final is None
    shading, _ = compare_unreal(mat, _capture(tmp_path, "bright", mat, scale=1.3))
    assert not shading.passed


def test_the_linear_reference_tonemapped_is_the_reference_render():
    from parity.shading.reference import render_ball_hdr
    mat = ParityMaterial("m", {"baseColor": (0.3, 0.6, 0.2)})
    hdr, mask = render_ball_hdr(mat, size=32)
    assert np.allclose(brdf.tonemap(hdr, LightingRig().exposure)[mask], render_ball(mat, size=32)[mask])


def test_unreal_lookdev_gates_stylized_and_dielectrics_and_measures_metals(tmp_path):
    from parity.shading.compare import gates, judge_unreal_lookdev
    toon = {"shadingModel": "stylized", "baseColor": (0.3, 0.7, 0.4)}
    gold = {"baseColor": (1.0, 0.77, 0.34), "metallic": 1.0, "roughness": 0.3}
    clay = {"baseColor": (0.6, 0.45, 0.35), "roughness": 1.0}
    assert gates(ParityMaterial("t", toon)) and gates(ParityMaterial("c", clay)) and not gates(ParityMaterial("g", gold))
    entries = {
        "toon": {"values": toon, "hdr": _capture(tmp_path, "toon", ParityMaterial("toon", toon))},
        "clay": {"values": clay, "hdr": _capture(tmp_path, "clay", ParityMaterial("clay", clay), scale=1.5)},
        "gold": {"values": gold, "hdr": _capture(tmp_path, "gold", ParityMaterial("gold", gold), scale=1.5)},
        "lost": {"values": clay, "hdr": str(tmp_path / "nothing.pfm")},
    }
    out = judge_unreal_lookdev(entries)
    assert out["toon"]["status"] == "PASS" and out["toon"]["shading_model"] == "stylized"
    assert out["clay"]["status"] == "FAIL"           # a dielectric that's off fails
    assert out["gold"]["status"] == "MEASURED"       # a metal is reported, whatever it measures
    assert out["lost"]["status"] == "MISSING"
