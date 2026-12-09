"""Unreal's display transform, measured: exposure-scaled linear colour -> sRGB.

What a game frame shows is the scene colour times 2^EV through Unreal's tone
curve, gamut handling and sRGB encode. Unreal's filmic tonemapper isn't a
per-channel curve (bright saturated colours bleed toward white), so rather
than fit or copy it, it is measured as a 33^3 LUT from a Play-In-Editor frame
(`parity display-lut --run`, unreal/tests/run_unreal_display_lut.py: one
unlit plane showing every LUT cell, manual exposure EV 0, no bloom, vignette
or temporal AA).

The LUT's input is log2-shaped, u = (log2(x + 2^-12) + 12) / 18 per channel
(x from 0 to 64), cell centres at u = i / 32. It is stored as an 8-bit sRGB
atlas, 1089 x 33: slice b (blue) at columns b*33 .. b*33+32, red across a
slice, green down the rows (row 0 = green 0). The DCC viewports sample the
same image with the same maths (shaders/build_shaders.py, Parity_Display),
so viewport, reference and game frame share one display transform.

Measured in UE 5.8.4 with default post-process settings, it predicts PIE
frames of a separate 256-patch chart to mean dE2000 0.13-0.16 (p99 0.85) at
EV 0, -1 and -3, and of a lit, textured shot to 1.86 (the rest is
antialiasing at edges). A project with its own post-process (grading, a
different tone curve) can measure its own LUT the same way.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np

SIZE = 33
LOG_MIN = -12.0
LOG_RANGE = 18.0
LUT_PATH = Path(__file__).resolve().parent.parent / "data" / "unreal_display_lut.png"


def shaper(x: np.ndarray) -> np.ndarray:
    """Exposed linear colour -> LUT coordinate in 0..1."""
    return np.clip((np.log2(np.maximum(x, 0.0) + 2.0 ** LOG_MIN) - LOG_MIN) / LOG_RANGE, 0.0, 1.0)


def atlas_to_lut(atlas: np.ndarray) -> np.ndarray:
    """(33, 1089, 3) atlas -> (b, g, r, 3) LUT."""
    return atlas.reshape(SIZE, SIZE, SIZE, 3).transpose(1, 0, 2, 3)


def lut_to_atlas(lut: np.ndarray) -> np.ndarray:
    """(b, g, r, 3) LUT -> (33, 1089, 3) atlas (rows = green, columns = blue slice * 33 + red)."""
    return lut.transpose(1, 0, 2, 3).reshape(SIZE, SIZE * SIZE, 3)


@lru_cache(maxsize=4)
def load_lut(path: str | None = None) -> np.ndarray:
    """The LUT as float (b, g, r, 3) display values in 0..1."""
    from ..png import read_png_rgb8          # standard library: Blender's Python has no PIL
    width, height, rgb = read_png_rgb8(path or LUT_PATH)
    atlas = np.frombuffer(rgb, dtype=np.uint8).reshape(height, width, 3).astype(np.float64) / 255.0
    if atlas.shape != (SIZE, SIZE * SIZE, 3):
        raise ValueError(f"{path or LUT_PATH}: expected a {SIZE * SIZE}x{SIZE} atlas, got {atlas.shape[1]}x{atlas.shape[0]}")
    return atlas_to_lut(atlas)


def apply_lut(lut: np.ndarray, x: np.ndarray) -> np.ndarray:
    """Trilinear lookup of exposed linear colour (..., 3) -> display (..., 3)."""
    shape = x.shape
    u = shaper(x.reshape(-1, 3)) * (SIZE - 1)
    i0 = np.minimum(np.floor(u).astype(np.int64), SIZE - 2)
    f = u - i0
    out = np.zeros_like(u)
    for db in (0, 1):
        wb = f[:, 2] if db else 1.0 - f[:, 2]
        for dg in (0, 1):
            wg = f[:, 1] if dg else 1.0 - f[:, 1]
            for dr in (0, 1):
                wr = f[:, 0] if dr else 1.0 - f[:, 0]
                out += (wb * wg * wr)[:, None] * lut[i0[:, 2] + db, i0[:, 1] + dg, i0[:, 0] + dr]
    return np.clip(out, 0.0, 1.0).reshape(shape)


def lut_from_frame(frame: np.ndarray, cells: int = 198) -> np.ndarray:
    """Decode the measurement frame (unreal/tests/run_unreal_display_lut.py:
    a cells x cells atlas of 6 x 6 slices) into a (b, g, r, 3) LUT in 0..1,
    averaging the middle of each cell (antialiasing softens its edges)."""
    size = frame.shape[0] / cells
    lut = np.zeros((SIZE, SIZE, SIZE, 3))
    for cy in range(cells):
        for cx in range(cells):
            slice_ = (cy // SIZE) * 6 + cx // SIZE
            if slice_ >= SIZE:
                continue
            y0, y1 = int(cy * size + size * 0.3), int(cy * size + size * 0.7)
            x0, x1 = int(cx * size + size * 0.3), int(cx * size + size * 0.7)
            lut[slice_, cy % SIZE, cx % SIZE] = frame[y0:y1, x0:x1, :3].reshape(-1, 3).mean(axis=0) / 255.0
    return lut


def write_lut(lut: np.ndarray, path: str | Path) -> Path:
    """Save a (b, g, r, 3) LUT in 0..1 as the 8-bit atlas PNG."""
    from ..png import write_png_rgb8
    atlas = np.clip(np.round(lut_to_atlas(lut) * 255.0), 0, 255).astype(np.uint8)
    write_png_rgb8(path, atlas.shape[1], atlas.shape[0], (row.tobytes() for row in atlas))
    return Path(path)


def display(hdr: np.ndarray, exposure_ev: float, lut: np.ndarray | None = None) -> np.ndarray:
    """Linear scene colour -> the game frame's sRGB display values (0..1)."""
    lut = load_lut() if lut is None else lut
    return apply_lut(lut, np.asarray(hdr, dtype=np.float64)[..., :3] * 2.0 ** exposure_ev)


__all__ = ["LOG_MIN", "LOG_RANGE", "LUT_PATH", "SIZE", "apply_lut", "atlas_to_lut", "display", "load_lut",
           "lut_from_frame", "lut_to_atlas", "shaper", "write_lut"]
