"""Parity for Unreal Engine 5: import Parity USD shots as real game data.

Add <repo>/unreal/Python to Project Settings > Plugins > Python > Additional
Paths (init_unreal.py there registers the Tools > Parity menu), enable the
"USD Importer" and "Python Editor Script Plugin" plugins, then:

    import parity_unreal
    parity_unreal.build_masters()                       # once per project
    parity_unreal.import_shot(r"D:/proj/shots/sq01/sh010/sh010.usda")

Modules
  masters     build M_Parity_Lit / M_Parity_Stylized / MPC_ParityLighting from the shared shader
  materials   Parity contract -> textures + Material Instances
  gameplay    game:* -> collision, Nanite, LOD groups, tags, physics, Blueprints, spawn points
  lighting    rig -> MPC + directional light + sky light (the rig's hemisphere) + manual exposure
  cinematics  shot camera -> Level Sequence (Cine Camera, lens, focus, camera cut), master sequence
  importer    the end-to-end shot import
  verify      check the level against the file's manifest (run at the end of every import)
  lookdev     capture the material ball for parity comparison
"""
from __future__ import annotations

import os
import sys

REPO = os.environ.get("PARITY_ROOT") or os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if REPO not in sys.path:
    sys.path.append(REPO)

CUSTOM_NODE_HLSL = os.path.join(REPO, "shaders", "build", "ParityShade.custom.hlsl")
CUSTOM_TONEMAP_HLSL = os.path.join(REPO, "shaders", "build", "ParityTonemap.custom.hlsl")


def build_masters(force: bool = False):
    from . import masters
    return masters.build_all(force=force)


def import_shot(usd_path: str, **kwargs):
    from . import importer
    return importer.import_shot(usd_path, **kwargs)


def verify_level(usd_path: str, **kwargs):
    """Check the current level against what usd_path should have given it."""
    from . import verify
    return verify.verify_level(usd_path, **kwargs)
