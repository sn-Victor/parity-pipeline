"""Unreal's measured display transform (parity.shading.display) and the
standard-library image helpers it relies on."""
import numpy as np
import pytest

from parity.hdr import srgb8
from parity.png import read_png_rgb8, write_png_rgb8
from parity.shading import brdf, display


def test_shipped_lut_is_a_display_transform():
    lut = display.load_lut()
    assert lut.shape == (33, 33, 33, 3) and lut.min() >= 0.0 and lut.max() <= 1.0
    grey = np.array([lut[i, i, i, 1] for i in range(33)])
    assert grey[0] == 0.0 and grey[-1] == 1.0 and (np.diff(grey) >= 0).all()


def test_lookup_hits_the_cells_exactly_and_interpolates_between_them():
    lut = display.load_lut()
    i = np.array([[5, 17, 30], [0, 0, 0], [32, 32, 32], [20, 3, 11]])
    x = 2.0 ** (i / 32.0 * display.LOG_RANGE + display.LOG_MIN) - 2.0 ** display.LOG_MIN
    got = display.apply_lut(lut, x.astype(np.float64))
    want = lut[i[:, 2], i[:, 1], i[:, 0]]
    assert np.allclose(got, want, atol=1e-9)
    # halfway (in the shaper's space) between two neighbouring cells: their average
    half = np.array([[5.5, 17, 30]])
    xh = 2.0 ** (half / 32.0 * display.LOG_RANGE + display.LOG_MIN) - 2.0 ** display.LOG_MIN
    assert np.allclose(display.apply_lut(lut, xh), (lut[30, 17, 5] + lut[30, 17, 6]) / 2, atol=1e-9)


def test_exposure_is_a_stop_per_ev():
    x = np.array([[0.05, 0.2, 0.7]])
    assert np.allclose(display.display(x, -1.0), display.display(x * 0.5, 0.0))
    assert np.allclose(brdf.tonemap(x, -2.0), display.display(x, -2.0))


def test_atlas_round_trip_and_frame_decoding(tmp_path):
    rng = np.random.default_rng(3)
    lut = rng.integers(0, 256, (33, 33, 33, 3)) / 255.0
    path = display.write_lut(lut, tmp_path / "lut.png")
    assert np.allclose(display.load_lut.__wrapped__(str(path)), lut)
    # a measurement frame: 198 x 198 cells of 4 px, slice b at (b // 6, b % 6)
    cell = 4
    frame = np.zeros((198 * cell, 198 * cell, 3), dtype=np.uint8)
    for b in range(33):
        for g in range(33):
            for r in range(33):
                cy, cx = (b // 6) * 33 + g, (b % 6) * 33 + r
                frame[cy * cell:(cy + 1) * cell, cx * cell:(cx + 1) * cell] = np.round(lut[b, g, r] * 255)
    assert np.allclose(display.lut_from_frame(frame), lut)


def test_png_reader_matches_pillow_for_every_filter(tmp_path):
    pil = pytest.importorskip("PIL.Image")
    rng = np.random.default_rng(7)
    img = (np.cumsum(rng.integers(0, 9, (37, 53, 3)), axis=1) % 256).astype(np.uint8)
    pil.fromarray(img).save(tmp_path / "a.png", optimize=True)      # Pillow picks filters per row
    w, h, rgb = read_png_rgb8(tmp_path / "a.png")
    assert (w, h) == (53, 37) and np.array_equal(np.frombuffer(rgb, np.uint8).reshape(h, w, 3), img)
    write_png_rgb8(tmp_path / "b.png", w, h, (img[y].tobytes() for y in range(h)))
    assert np.array_equal(np.asarray(pil.open(tmp_path / "b.png")), img)


def test_srgb8_matches_the_shading_library():
    v = np.linspace(-0.1, 1.2, 997)
    want = np.clip(np.round(brdf.linear_to_srgb(np.clip(v, 0, 1)) * 255), 0, 255)
    assert np.abs(np.frombuffer(srgb8(v.tolist()), np.uint8).astype(int) - want).max() <= 1


def test_reflections_keep_the_horizon_sharp_until_rough():
    up = np.array([0.0, 1.0, 0.0])
    sky, ground = np.array([1.0, 1.0, 1.0]), np.zeros(3)
    just_above = np.array([[0.0, 0.05, 1.0]]) / np.linalg.norm([0.0, 0.05, 1.0])
    smooth = brdf.hemi_specular(just_above, up, sky, ground, np.array([0.05]))
    rough = brdf.hemi_specular(just_above, up, sky, ground, np.array([1.0]))
    assert smooth[0, 0] > 0.95 and 0.5 < rough[0, 0] < 0.6
    # rough enough, it tends to the diffuse hemisphere's gradient
    assert abs(rough[0, 0] - brdf.hemi(just_above, up, sky, ground)[0, 0]) < 0.05
