"""Parity for Maya: author in the viewport exactly what the game will show.

    import parity_maya
    parity_maya.install_menu()

Modules
  shader   create Parity materials (GLSLShader + parity_viewport.ogsfx), read them as the USD contract
  rig      the shared lighting rig: a tagged directional light, synced to every Parity shader
  gamedata tag objects with game:* data (stored as Maya attributes, exported as USD attributes)
  export   mayaUSD export + Parity post-process + validation, in one step
  lookdev  capture the material ball for parity comparison against the reference renderer
  importer Parity USD (e.g. from Blender) -> Maya: contract, game data, rig, shot
  ui       the Parity menu and Game Data panel

Requires Maya 2023+ with the mayaUsdPlugin and glslShader plugins. The parity core
package (repo root) must be importable: the .mod file in maya/ sets that up.
"""
from __future__ import annotations

import os
import sys

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _REPO not in sys.path:
    sys.path.append(_REPO)

SHADER_PATH = os.path.join(_REPO, "shaders", "build", "parity_viewport.ogsfx")
DISPLAY_LUT_PATH = os.path.join(_REPO, "shaders", "build", "unreal_display_lut.png")   # Unreal's, measured


def install_menu():
    from . import ui
    ui.install_menu()
