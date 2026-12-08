"""Render a shot through its camera in headless Maya (parity_maya.playblast),
for `parity review`:

    MAYA_VP2_DEVICE_OVERRIDE=VirtualDeviceGLCore mayapy maya/tests/run_maya_playblast.py --usd D:/shots/sh010/sh010.usda --out D:/review/sh010 [--size 960x540] [--frames 1001-1096]

Maya runs the Parity .ogsfx shader only on the OpenGL core profile, hence the
variable. Results: <out>/maya_playblast.json.
"""
from __future__ import annotations

import json
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [REPO, os.path.join(REPO, "maya")]


def _arg(argv, name, default=None):
    return argv[argv.index(name) + 1] if name in argv else default


def main(argv) -> int:
    usd, out = _arg(argv, "--usd"), os.path.abspath(_arg(argv, "--out", "parity_review"))
    width, height = (int(v) for v in _arg(argv, "--size", "960x540").split("x"))
    span = _arg(argv, "--frames")
    frames = None
    if span:
        first, _, last = span.partition("-")
        frames = range(int(first), int(last or first) + 1)
    os.makedirs(out, exist_ok=True)
    results = {"usd": usd, "device": os.environ.get("MAYA_VP2_DEVICE_OVERRIDE", "default")}
    try:
        import maya.standalone
        maya.standalone.initialize()
        from maya import cmds
        results["maya"] = cmds.about(version=True)
        for plugin in ("mayaUsdPlugin", "glslShader"):
            cmds.loadPlugin(plugin, quiet=True)
        from parity_maya import playblast
        results.update(playblast.render_shot(usd, out, width, height, frames))
    except Exception:  # noqa: BLE001
        results["error"] = traceback.format_exc()
    with open(os.path.join(out, "maya_playblast.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=1)
    print(json.dumps({k: v for k, v in results.items() if k != "frames"}))
    return 1 if "error" in results else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
