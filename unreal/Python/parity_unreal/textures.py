"""Texture import with the right settings per contract slot, and the default
textures the master materials sample when a slot is empty.

Texture settings are where engine imports most often break parity:
  baseColor / emissive  sRGB on, default compression
  ORM                   sRGB off, TC_Masks (linear channels)
  normal                sRGB off, TC_Normalmap, flip green for OpenGL (Maya) maps
"""
from __future__ import annotations

import os
import struct
import tempfile
import zlib

import unreal

from .compat import EAL, asset_tools, log, set_props

DEFAULTS_FOLDER = "/Game/Parity/Textures/Defaults"

SLOT_SETTINGS = {
    "baseColorTexture": dict(srgb=True, compression_settings=unreal.TextureCompressionSettings.TC_DEFAULT),
    "emissiveTexture": dict(srgb=True, compression_settings=unreal.TextureCompressionSettings.TC_DEFAULT),
    "ormTexture": dict(srgb=False, compression_settings=unreal.TextureCompressionSettings.TC_MASKS),
    "normalTexture": dict(srgb=False, compression_settings=unreal.TextureCompressionSettings.TC_NORMALMAP),
}


def _write_png(path: str, rgb: tuple[int, int, int], size: int = 4) -> None:
    """Minimal PNG writer (Unreal's Python has no imaging library)."""
    raw = b"".join(b"\x00" + bytes(rgb) * size for _ in range(size))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(png)


def import_texture(file_path: str, folder: str, slot: str, normal_convention: str = "opengl", name=None):
    name = name or os.path.splitext(os.path.basename(file_path))[0]
    asset_path = f"{folder}/{name}"
    if not EAL.does_asset_exist(asset_path):
        task = unreal.AssetImportTask()
        set_props(task, filename=file_path, destination_path=folder, destination_name=name,
                  automated=True, save=False, replace_existing=True)
        asset_tools().import_asset_tasks([task])
    tex = EAL.load_asset(asset_path)
    if tex is None:
        raise RuntimeError(f"texture import failed: {file_path}")
    settings = dict(SLOT_SETTINGS[slot])
    if slot == "normalTexture":
        settings["flip_green_channel"] = normal_convention == "opengl"  # UE expects DirectX (Y-)
    set_props(tex, **settings)
    EAL.save_loaded_asset(tex)
    return tex


_CACHE: dict = {}


def default_textures() -> dict:
    """White (sRGB), white (linear, for ORM) and flat normal, created once."""
    if _CACHE:
        return _CACHE
    tmp = tempfile.mkdtemp(prefix="parity_")
    specs = {"white_srgb": ((255, 255, 255), "baseColorTexture"),
             "white_linear": ((255, 255, 255), "ormTexture"),
             "flat_normal": ((128, 128, 255), "normalTexture")}
    for key, (rgb, slot) in specs.items():
        path = os.path.join(tmp, f"T_Parity_{key}.png")
        _write_png(path, rgb)
        _CACHE[key] = import_texture(path, DEFAULTS_FOLDER, slot, normal_convention="directx",
                                     name=f"T_Parity_{key}")
    log("default textures ready")
    return _CACHE
