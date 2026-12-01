"""Texture pixels for the contract: the PNG writer, reading, and packing
channels from several maps into one texture (what ORM packing is built on)."""
import numpy as np
import pytest

from parity.images import (
    ChannelSource,
    channel_values,
    is_constant,
    pack_channels,
    packed_name,
    read_image,
    resize,
    rgba,
    save_png,
    srgb_to_linear,
)

PIL = pytest.importorskip("PIL.Image")


@pytest.mark.parametrize("channels", [1, 2, 3, 4])
@pytest.mark.parametrize("bits", [8, 16])
def test_png_writer_round_trips_every_layout(tmp_path, channels, bits):
    rng = np.random.default_rng(channels * bits)
    levels = 65535 if bits == 16 else 255
    pixels = rng.integers(0, levels + 1, (5, 7, channels)) / levels
    path = str(tmp_path / f"t{channels}_{bits}.png")
    save_png(path, pixels.astype(np.float32), bits)
    back, got_bits = read_image(path)
    if bits == 16 and channels > 1:              # Pillow reads 16-bit colour as 8-bit (grey + alpha as RGBA)
        assert np.allclose(rgba(back), rgba(pixels), atol=1 / 255 + 1e-6)
    else:
        assert got_bits == bits and np.allclose(back, pixels, atol=0.5 / levels)
    with PIL.open(path) as im:
        assert im.size == (7, 5)


def test_channels_follow_usd_rules_for_fewer_channels():
    grey = np.full((2, 2, 1), 0.25, np.float32)
    assert np.allclose(channel_values(grey, ChannelSource("x", "g")), 0.25)      # grey fills r, g, b
    assert np.allclose(channel_values(grey, ChannelSource("x", "a")), 1.0)       # no alpha reads 1
    rgb = np.array([[[0.2, 0.6, 1.0]]], np.float32)
    assert channel_values(rgb, ChannelSource("x", "luminance"))[0, 0] == pytest.approx(
        0.2126 * 0.2 + 0.7152 * 0.6 + 0.0722 * 1.0, abs=1e-6)
    assert channel_values(rgb, ChannelSource("x", "average"))[0, 0] == pytest.approx(0.6)
    srgb = channel_values(rgb, ChannelSource("x", "g", srgb=True))[0, 0]
    assert srgb == pytest.approx(float(srgb_to_linear(np.float32(0.6))), abs=1e-6)


def test_resize_is_what_a_repeating_bilinear_sampler_returns():
    tex = np.array([[0.0, 1.0]], np.float32)       # 2x1, sampled at 4 texel centres with wrap-around
    assert np.allclose(resize(tex, 1, 4), [[0.25, 0.25, 0.75, 0.75]])
    assert np.allclose(resize(np.eye(3, dtype=np.float32), 3, 3), np.eye(3))


def test_pack_channels_builds_one_texture_from_maps_and_constants():
    maps = {"rough": (np.full((4, 4, 1), 0.5, np.float32), 8),
            "metal": (np.tile(np.array([0.0, 1.0], np.float32), (2, 1))[:, :, None], 16)}
    packed, bits = pack_channels([ChannelSource(value=1.0), ChannelSource("rough", "r", -1.0, 1.0),
                                  ChannelSource("metal", "r")], read=maps.__getitem__)
    assert packed.shape == (4, 4, 3) and bits == 16          # the largest map sets the size; 16-bit wins
    assert np.allclose(packed[:, :, 0], 1.0) and np.allclose(packed[:, :, 1], 0.5)   # 1 - 0.5
    assert np.allclose(packed[0, :, 2], [0.25, 0.25, 0.75, 0.75])                     # resampled
    assert is_constant(packed, ChannelSource("p", "r"), 1.0) and not is_constant(packed, ChannelSource("p", "b"), 1.0)


@pytest.mark.parametrize("files, name", [
    (["tex/T_Crate_Roughness.png", "tex/T_Crate_Metallic.png"], "T_Crate_ORM.png"),
    (["Wood_rough.jpg", "Wood_metal.jpg", "Wood_AO.jpg"], "Wood_ORM.png"),
    (["CrateRoughness.png"], "Crate_ORM.png"),
    (["T_Door_R.png", "T_Door_M.png"], "T_Door_ORM.png"),
    (["color.png"], "color_ORM.png"),                         # a word ending in r/m/o is kept
    (["T_Box_Metallic-T_Box_Roughness.png"], "T_Box_ORM.png"),   # what glTF exporters name a packed map
    (["a.png", "b.png"], "MI_Fallback_ORM.png"),
])
def test_packed_textures_are_named_after_their_maps(files, name):
    assert packed_name(files, "MI_Fallback") == name
