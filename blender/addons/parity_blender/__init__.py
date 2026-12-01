"""Parity for Blender: author in Blender exactly what the game will show.

The same contract as the Maya package, so a Blender artist and a Maya artist
hand Unreal identical data:

  props     material, game data, rig and shot properties, generated from parity.schema
  materials Parity materials <-> the USD contract (and Principled BSDF conversion)
  gamedata  game:* data on objects (the same fields as Maya's Game Data panel)
  rig       the shared lighting rig: a tagged Sun light
  gpu       the generated Parity GLSL on Blender's GPU module (viewport and look-dev)
  engine    the "Parity" render engine: the viewport runs the shader Unreal runs
  export    Blender -> USD -> parity.publish (the post-process Maya uses) -> validated
  importer  any Parity USD (e.g. from Maya) -> Blender, contract and game data intact
  lookdev   material-ball capture compared against the reference renderer
  ui        panels, operators and File menu entries

Install: add <repo>/blender to Preferences > File Paths > Script Directories,
restart, and enable "Parity" under Add-ons. Requires Blender 4.2+ (USD export
with axis/unit options); tested on 4.5 LTS and 5.3.
"""
from __future__ import annotations

import os
import sys

bl_info = {
    "name": "Parity",
    "author": "Parity pipeline",
    "version": (0, 2, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar > Parity, Properties > Material/Object, File > Import/Export",
    "description": "Blender -> USD -> Unreal with a shared shading model and game data contract",
    "category": "Pipeline",
}

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if REPO not in sys.path:
    sys.path.append(REPO)

SHADER_PATH = os.path.join(REPO, "shaders", "build", "parity_blender.glsl")

_MODULES = ("props", "engine", "ui")


def _modules():
    import importlib
    return [importlib.import_module(f"{__name__}.{m}") for m in _MODULES]


def register():
    for m in _modules():
        m.register()


def unregister():
    for m in reversed(_modules()):
        m.unregister()
