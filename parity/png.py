"""Dependency-free PNG: a writer (8 or 16 bits, grey, grey + alpha, RGB or RGBA)
and a reader for 8-bit RGB / RGBA (what the display LUT is stored as).

Unreal's and Blender's Python have no imaging library, and parity_unreal
avoids NumPy, so this uses the standard library only.
"""
from __future__ import annotations

import struct
import zlib
from collections.abc import Iterable
from pathlib import Path

PNG_SIGNATURE = bytes((0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A))
_COLOR_TYPES = {1: 0, 2: 4, 3: 2, 4: 6}        # channels -> PNG colour type


def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def write_png(path: str | Path, width: int, height: int, rows: Iterable[bytes], channels: int = 3,
              bits: int = 8) -> None:
    """rows: height rows of width * channels samples, top row first. A sample
    is one byte (bits=8) or two big-endian bytes (bits=16)."""
    if channels not in _COLOR_TYPES or bits not in (8, 16):
        raise ValueError(f"unsupported PNG layout: {channels} channel(s) at {bits} bits")
    raw = b"".join(b"\x00" + bytes(row) for row in rows)
    header = struct.pack(">IIBBBBB", width, height, bits, _COLOR_TYPES[channels], 0, 0, 0)
    Path(path).write_bytes(PNG_SIGNATURE + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(raw))
                           + _chunk(b"IEND", b""))


def write_png_rgb8(path: str | Path, width: int, height: int, rows: Iterable[bytes]) -> None:
    """rows: height rows of width * 3 bytes (RGB), top row first."""
    write_png(path, width, height, rows, channels=3, bits=8)


def read_png_rgb8(path: str | Path) -> tuple[int, int, bytes]:
    """(width, height, RGB bytes top row first) of an 8-bit RGB or RGBA,
    non-interlaced PNG."""
    data = Path(path).read_bytes()
    if data[:8] != PNG_SIGNATURE:
        raise ValueError(f"{path}: not a PNG")
    pos, idat, header = 8, [], None
    while pos < len(data):
        length, tag = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if tag == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif tag == b"IDAT":
            idat.append(body)
        pos += 12 + length
    width, height, bits, color, _, _, interlace = header
    if bits != 8 or color not in (2, 6) or interlace:
        raise ValueError(f"{path}: only 8-bit RGB/RGBA non-interlaced PNGs are read")
    bpp = 3 if color == 2 else 4
    raw = zlib.decompress(b"".join(idat))
    stride = width * bpp
    out, prev = bytearray(), bytearray(stride)
    for y in range(height):
        kind = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if kind == 1:
                line[i] = (line[i] + a) & 255
            elif kind == 2:
                line[i] = (line[i] + b) & 255
            elif kind == 3:
                line[i] = (line[i] + ((a + b) >> 1)) & 255
            elif kind == 4:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        out += line if bpp == 3 else bytes(v for i, v in enumerate(line) if i % 4 != 3)
        prev = line
    return width, height, bytes(out)


__all__ = ["read_png_rgb8", "write_png", "write_png_rgb8"]
