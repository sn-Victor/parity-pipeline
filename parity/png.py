"""A dependency-free 8-bit RGB PNG writer.

Unreal's and Blender's Python have no imaging library, and parity_unreal
avoids NumPy, so this uses the standard library only.
"""
from __future__ import annotations

import struct
import zlib
from collections.abc import Iterable
from pathlib import Path


def write_png_rgb8(path: str | Path, width: int, height: int, rows: Iterable[bytes]) -> None:
    """rows: height rows of width * 3 bytes (RGB), top row first."""
    raw = b"".join(b"\x00" + bytes(row) for row in rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    Path(path).write_bytes(png)


__all__ = ["write_png_rgb8"]
