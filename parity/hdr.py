"""Images with the standard library only (Unreal's Python has no NumPy or PIL).

  PFM            what parity_unreal.lookdev writes for its linear capture
  sRGB bytes     the game frame, from a capture of Unreal's linear display colour
  Radiance HDR   the look-dev hemisphere (sky above the horizon, ground
                 below), which Unreal imports as a cubemap for the sky light
"""
from __future__ import annotations

import array
import hashlib
import math
import sys
from collections.abc import Sequence
from pathlib import Path


def write_pfm(path: str | Path, width: int, height: int, values: Sequence[float]) -> None:
    """values: width * height RGB triples as a flat sequence, top row first
    (PFM stores the bottom row first)."""
    row = width * 3
    if len(values) != row * height:
        raise ValueError(f"{len(values)} values for a {width}x{height} RGB image")
    data = array.array("f")
    for y in range(height - 1, -1, -1):
        data.extend(values[y * row:(y + 1) * row])
    if sys.byteorder != "little":
        data.byteswap()
    with open(path, "wb") as f:
        f.write(f"PF\n{width} {height}\n-1.0\n".encode("ascii"))
        data.tofile(f)


def read_pfm(path: str | Path) -> tuple[int, int, array.array]:
    """(width, height, flat RGB floats top row first)."""
    with open(path, "rb") as f:
        if f.readline().strip() != b"PF":
            raise ValueError(f"{path}: not an RGB PFM")
        width, height = (int(v) for v in f.readline().split())
        little = float(f.readline()) < 0
        data = array.array("f")
        data.frombytes(f.read(width * height * 12))
    if little != (sys.byteorder == "little"):
        data.byteswap()
    row = width * 3
    flipped = array.array("f")
    for y in range(height - 1, -1, -1):
        flipped.extend(data[y * row:(y + 1) * row])
    return width, height, flipped


_SRGB_STEPS = 65535
_SRGB_TABLE: bytes | None = None


def _srgb_table() -> bytes:
    global _SRGB_TABLE
    if _SRGB_TABLE is None:
        out = bytearray(_SRGB_STEPS + 1)
        for i in range(_SRGB_STEPS + 1):
            c = i / _SRGB_STEPS
            v = c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1.0 / 2.4) - 0.055
            out[i] = int(v * 255.0 + 0.5)
        _SRGB_TABLE = bytes(out)
    return _SRGB_TABLE


def srgb8(values: Sequence[float]) -> bytes:
    """Linear display values (clamped to 0..1) -> sRGB-encoded bytes."""
    table, n = _srgb_table(), _SRGB_STEPS
    return bytes(table[int(min(max(v, 0.0), 1.0) * n + 0.5)] for v in values)


def rgbe(r: float, g: float, b: float) -> bytes:
    """One Radiance pixel: shared exponent, 8-bit mantissas."""
    v = max(r, g, b)
    if v < 1e-32:
        return bytes(4)
    m, e = math.frexp(v)
    k = m * 256.0 / v
    return bytes((int(r * k), int(g * k), int(b * k), e + 128))


def from_rgbe(pixel: bytes) -> tuple[float, float, float]:
    r, g, b, e = pixel
    if e == 0:
        return (0.0, 0.0, 0.0)
    k = math.ldexp(1.0, e - 136)                      # 2^(e - 128) / 256
    return ((r + 0.5) * k, (g + 0.5) * k, (b + 0.5) * k)


def write_hemisphere_hdr(path: str | Path, sky, ground, width: int = 512) -> Path:
    """A long-lat Radiance HDR (2:1): sky above the horizon, ground below. Its
    irradiance is exactly the shading library's hemi(N): for a normal at angle
    t from up, E/pi = lerp(ground, sky, 0.5 + 0.5 cos t). Scanlines are written
    flat (no run-length encoding), which every reader accepts."""
    height = width // 2
    path = Path(path)
    with open(path, "wb") as f:
        f.write(b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y %d +X %d\n" % (height, width))
        above, below = rgbe(*sky) * width, rgbe(*ground) * width
        f.writelines(above if y < height // 2 else below for y in range(height))
    return path


def hemisphere_name(sky, ground, prefix: str = "T_ParityHemisphere") -> str:
    """The asset name of a rig's hemisphere cubemap: the colours decide it, so
    shots with different rigs keep their own and the same rig reuses one."""
    key = ",".join(f"{c:.4f}" for c in (*sky, *ground))
    return f"{prefix}_{hashlib.sha1(key.encode('ascii')).hexdigest()[:8]}"


__all__ = ["from_rgbe", "hemisphere_name", "read_pfm", "rgbe", "write_hemisphere_hdr", "write_pfm"]
