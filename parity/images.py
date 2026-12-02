"""Texture pixels, for building the textures the contract needs.

The contract keeps occlusion, roughness and metallic in one ORM texture (R, G,
B), as Unreal materials do. Other tools often keep them in separate maps, in
other channels, or inverted (smoothness). pack_channels builds the texture
the contract wants from any of those, so they come across exactly instead of
falling back to a slider value.

Pixels are float32 arrays, rows top first, values in [0, 1]. Files are read
with Pillow (the `imaging` extra). Inside Blender, the add-on passes a reader
that uses Blender's image loading instead, so any format Blender opens works.
"""
from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

try:
    import numpy as np
except ImportError:          # Maya's or Unreal's Python without NumPy: materials still read, packing doesn't
    np = None

from .png import write_png

# Rec. 709 luminance weights: what Blender uses when a colour output feeds a float input
LUMA = (0.2126, 0.7152, 0.0722)
CHANNELS = ("r", "g", "b", "a")
Reader = Callable[[Any], "tuple[np.ndarray, int]"]


@dataclass(frozen=True)
class ChannelSource:
    """One channel of a packed texture: a channel of an image, or a constant.
    The packed value is decode(image[channel]) * scale + bias, clamped to [0, 1]."""
    image: Any = None            # what the reader takes (a file path, a Blender image); None = constant
    channel: str = "r"           # r, g, b, a; "luminance" or "average" of rgb (a colour feeding a float input)
    scale: float = 1.0
    bias: float = 0.0
    srgb: bool = False           # the image stores sRGB-encoded values: decode them to linear first
    value: float = 1.0           # the constant when image is None

    @property
    def constant(self) -> bool:
        return self.image is None


class ImageReadError(RuntimeError):
    """A texture couldn't be read (missing file, unknown format, no Pillow)."""


def blender_pixels(image) -> tuple[np.ndarray, int]:
    """(pixels HxWxC float32, rows top first, bits) of a Blender image as
    stored (Image.pixels: byte images unconverted, float images in linear)."""
    width, height = image.size
    if not (width and height):
        raise ImageReadError(f"{image.name}: no pixels (is the file missing?)")
    buf = np.empty(width * height * image.channels, np.float32)
    image.pixels.foreach_get(buf)
    return buf.reshape(height, width, image.channels)[::-1].copy(), 16 if image.is_float else 8


def _read_with_blender(path: str) -> tuple[np.ndarray, int]:
    try:
        import bpy
    except ImportError as exc:
        raise ImageReadError("reading textures needs Pillow: pip install 'parity-pipeline[imaging]'") from exc
    try:
        image = bpy.data.images.load(path, check_existing=False)
    except RuntimeError as exc:
        raise ImageReadError(f"{path}: {exc}") from exc
    try:
        image.colorspace_settings.name = "Non-Color"     # data: keep float buffers as stored too
        return blender_pixels(image)
    finally:
        bpy.data.images.remove(image)


def read_image(path: str) -> tuple[np.ndarray, int]:
    """(pixels HxWxC float32, bits per sample) of an image file, with Pillow
    (inside Blender, whose Python has no Pillow, with Blender's loader)."""
    try:
        from PIL import Image
    except ImportError:
        return _read_with_blender(path)
    try:
        with Image.open(path) as im:
            im.load()
            mode = im.mode
            if mode in ("I;16", "I;16B", "I;16L", "I"):      # 16-bit grey (Pillow opens it as I;16 or I)
                arr, bits = np.asarray(im).astype(np.float32) / 65535.0, 16
            elif mode == "F":
                arr, bits = np.asarray(im).astype(np.float32), 16
            else:
                if mode not in ("L", "LA", "RGB", "RGBA"):
                    im = im.convert("RGBA" if ("A" in mode or "transparency" in im.info) else "RGB")
                arr, bits = np.asarray(im).astype(np.float32) / 255.0, 8
    except (OSError, ValueError, SyntaxError) as exc:
        raise ImageReadError(f"{path}: {exc}") from exc
    return (arr[:, :, None] if arr.ndim == 2 else arr), bits


def rgba(pixels: np.ndarray) -> np.ndarray:
    """Any channel count as RGBA: grey fills r, g and b, a missing alpha is 1
    (how UsdUVTexture and Blender expose fewer channels)."""
    c = pixels.shape[2]
    if c == 4:
        return pixels
    grey = pixels[:, :, :1]
    rgb = np.repeat(grey, 3, axis=2) if c <= 2 else pixels[:, :, :3]
    alpha = pixels[:, :, 1:2] if c == 2 else np.ones_like(grey)
    return np.concatenate([rgb, alpha], axis=2)


def srgb_to_linear(x: np.ndarray) -> np.ndarray:
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4).astype(np.float32)


def channel_values(pixels: np.ndarray, source: ChannelSource) -> np.ndarray:
    """The HxW values one source channel contributes, before scale and bias."""
    px = rgba(pixels)
    rgb = srgb_to_linear(px[:, :, :3]) if source.srgb else px[:, :, :3]     # alpha is always linear
    if source.channel == "luminance":
        return rgb @ np.array(LUMA, np.float32)
    if source.channel == "average":
        return rgb.mean(axis=2)
    if source.channel == "a":
        return px[:, :, 3]
    return rgb[:, :, CHANNELS.index(source.channel)]


def resize(values: np.ndarray, height: int, width: int) -> np.ndarray:
    """Bilinear resampling that wraps at the edges, i.e. what a GPU sampling
    the texture with repeat addressing returns at the new texel centres."""
    h, w = values.shape
    if (h, w) == (height, width):
        return values
    ys = (np.arange(height) + 0.5) * (h / height) - 0.5
    xs = (np.arange(width) + 0.5) * (w / width) - 0.5
    y0, x0 = np.floor(ys).astype(int), np.floor(xs).astype(int)
    fy, fx = (ys - y0)[:, None], (xs - x0)[None, :]
    rows0, rows1 = values[y0 % h], values[(y0 + 1) % h]
    top = rows0[:, x0 % w] * (1 - fx) + rows0[:, (x0 + 1) % w] * fx
    bottom = rows1[:, x0 % w] * (1 - fx) + rows1[:, (x0 + 1) % w] * fx
    return (top * (1 - fy) + bottom * fy).astype(np.float32)


def load_sources(sources: Sequence[ChannelSource], read: Reader = read_image) -> dict:
    """image -> (pixels, bits) for every textured source, each read once."""
    if np is None:
        raise ImageReadError("packing textures needs NumPy")
    loaded: dict = {}
    for s in sources:
        if not s.constant and s.image not in loaded:
            loaded[s.image] = read(s.image)
    return loaded


def pack_channels(sources: Sequence[ChannelSource], read: Reader = read_image,
                  loaded: dict | None = None) -> tuple[np.ndarray, int]:
    """An HxWxN texture with one channel per source. The largest source image
    sets the size (smaller ones are resampled); it is 16-bit if any source is."""
    loaded = loaded if loaded is not None else load_sources(sources, read)
    h = max((p.shape[0] for p, _ in loaded.values()), default=1)
    w = max((p.shape[1] for p, _ in loaded.values()), default=1)
    bits = max((b for _, b in loaded.values()), default=8)
    out = np.empty((h, w, len(sources)), np.float32)
    for i, s in enumerate(sources):
        if s.constant:
            out[:, :, i] = s.value
        else:
            out[:, :, i] = resize(channel_values(loaded[s.image][0], s), h, w) * s.scale + s.bias
    return np.clip(out, 0.0, 1.0), bits


def is_constant(pixels: np.ndarray, source: ChannelSource, value: float, tol: float = 0.5 / 255) -> bool:
    """True if a channel of an image holds value everywhere."""
    return bool(np.all(np.abs(channel_values(pixels, source) - value) <= tol))


def save_png(path: str, pixels: np.ndarray, bits: int = 8) -> None:
    """Write HxWxC float pixels (C = 1..4) as an 8- or 16-bit PNG."""
    h, w, c = pixels.shape
    scale, dtype = (65535.0, ">u2") if bits == 16 else (255.0, np.uint8)
    rows = np.round(np.clip(pixels, 0.0, 1.0) * scale).astype(dtype).reshape(h, w * c)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    write_png(path, w, h, (row.tobytes() for row in rows), channels=c, bits=bits)


_MAP_WORDS = (r"roughness|rough|glossiness|gloss|smoothness|metallic|metalness|metal|ambient[ _]?occlusion|"
              r"occlusion|ao|orm|arm|rma|mask|[rmo]")
# a map word after a separator (Crate_Roughness, crate-ao) or a camelCase boundary (CrateRoughness)
_MAP_SUFFIX = re.compile(rf"(?:[ _.\-]+(?i:{_MAP_WORDS})|(?<=[a-z0-9])(?:Roughness|Rough|Gloss|Smoothness|Metallic|"
                         rf"Metalness|Metal|AmbientOcclusion|Occlusion|AO|ORM|ARM|RMA|Mask))$")


def packed_name(files: Sequence[str], fallback: str, suffix: str = "ORM") -> str:
    """A file name for a texture packed from files: their shared stem
    (T_Crate_Roughness + T_Crate_Metallic -> T_Crate_ORM), else fallback_ORM."""
    stems = [os.path.splitext(os.path.basename(f))[0] for f in files if f]
    parts = [p for s in stems for p in s.split("-")]        # glTF exporters name packed maps "A-B"
    stem = os.path.commonprefix(parts).rstrip(" _.-") if len(parts) > len(stems) else ""
    stem = stem or (os.path.commonprefix(stems) if stems else "")
    while True:
        trimmed = _MAP_SUFFIX.sub("", stem).rstrip(" _.-")
        if trimmed == stem:
            break
        stem = trimmed
    stem = re.sub(r"[^A-Za-z0-9_\-]", "_", stem or fallback).strip("_") or "Material"
    return f"{stem}_{suffix}.png"


__all__ = [
    "LUMA",
    "ChannelSource",
    "ImageReadError",
    "channel_values",
    "is_constant",
    "load_sources",
    "pack_channels",
    "packed_name",
    "read_image",
    "resize",
    "rgba",
    "save_png",
    "srgb_to_linear",
]
