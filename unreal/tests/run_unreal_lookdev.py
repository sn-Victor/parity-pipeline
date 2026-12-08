"""The material library (parity.testdata.MATERIAL_LIBRARY) on the parity ball
in Unreal: the masters are rebuilt from the shared shader code, each material
becomes a Material Instance, and parity_unreal.lookdev renders it into --out
(<name>_unreal_hdr.pfm and <name>_unreal.png). The editor has to run frames
for shaders and the sky light, so start it with -ExecCmds, not
-ExecutePythonScript (which closes the editor right after the script):

    UnrealEditor-Cmd.exe <Project>.uproject -ExecCmds="py <repo>/unreal/tests/run_unreal_lookdev.py --out D:/lookdev --quit" -unattended -nosplash

`parity checks <dir> --run` does this and compares the images with the
reference renderer (parity.shading.compare.compare_unreal). Results:
<out>/unreal_lookdev.json.
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
for p in (REPO, os.path.join(REPO, "unreal", "Python")):
    if p not in sys.path:
        sys.path.insert(0, p)

import unreal  # noqa: E402

ROOT = "/Game/ParityLookdev"


def _arg(argv, name, default=None):
    return argv[argv.index(name) + 1] if name in argv else default


def main(argv) -> None:
    out = os.path.abspath(_arg(argv, "--out") or os.environ.get("PARITY_LOOKDEV") or "parity_lookdev")
    size = int(_arg(argv, "--size", "256"))
    os.makedirs(out, exist_ok=True)
    results = {"unreal": unreal.SystemLibrary.get_engine_version(), "size": size, "materials": {}}
    path = os.path.join(out, "unreal_lookdev.json")

    def finish(captured=None):
        if captured and "error" in captured:
            results["error"] = captured["error"]
        elif captured:
            for name, files in captured.items():
                results["materials"][name].update(files)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=1)
        if "--quit" in argv:
            unreal.SystemLibrary.quit_editor()

    try:
        import parity_unreal
        from parity.config import ProjectConfig
        from parity.materials import ParityMaterial
        from parity.testdata import MATERIAL_LIBRARY
        from parity_unreal.lookdev import capture_materials
        from parity_unreal.materials import create_instance

        run = f"{ROOT}/{time.strftime('%Y%m%d_%H%M%S')}"
        levels = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
        try:
            levels.new_level(f"{run}/L_Lookdev", False)        # blank, not the Open World template
        except TypeError:
            levels.new_level(f"{run}/L_Lookdev")
        cfg = ProjectConfig()
        parity_unreal.build_masters(force=True)
        instances, names = [], []
        for name, values in MATERIAL_LIBRARY.items():
            pm = ParityMaterial(name, dict(values))
            instances.append(create_instance(pm, f"{run}/Materials", f"{run}/Textures", cfg))
            names.append(name)
            results["materials"][name] = {"shading_model": pm.get("shadingModel"), "values": dict(values)}
        capture_materials(instances, out, size, names=names, on_done=finish)
    except Exception:  # noqa: BLE001
        results["error"] = traceback.format_exc()
        unreal.log_error(results["error"])
        finish()


if __name__ == "__main__":
    main(sys.argv[1:])
