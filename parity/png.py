"""A dependency-free PNG writer: 8 or 16 bits, grey, grey + alpha, RGB or RGBA.

Unreal's and Blender's Python have no imaging library, and parity_unreal
avoids NumPy, so this uses the standard library only.
"""
from __future__ import annotations

import struct
import zlib
from collections.abc import Iterable
from pathlib import Path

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
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(raw))
                           + _chunk(b"IEND", b""))


def write_png_rgb8(path: str | Path, width: int, height: int, rows: Iterable[bytes]) -> None:
    """rows: height rows of width * 3 bytes (RGB), top row first."""
    write_png(path, width, height, rows, channels=3, bits=8)


__all__ = ["write_png", "write_png_rgb8"]
