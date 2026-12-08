"""Exercise the ParityTools C++ plugin (unreal/Plugins/ParityTools) inside
Unreal: its library validates a shot and checks a level, and its Shot
Validation panel is drawn off-screen to PNGs.

Build and install the plugin into a project first (README, "Unreal plugin"),
then:

    UnrealEditor-Cmd.exe <Project>.uproject -ExecCmds="py <repo>/unreal/tests/run_unreal_plugin.py --broken D:/demo/shots/sq01/sh020/sh020.usda --shot D:/demo/shots/sq01/sh010/sh010.usda --out D:/plugin --quit" -unattended -nosplash

Results: <out>/unreal_plugin.json; panels: <out>/panel_validate.png, <out>/panel_level.png.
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


def _arg(argv, name, default=None):
    return argv[argv.index(name) + 1] if name in argv else default


def _counts(report: dict) -> dict:
    out = {"error": 0, "warning": 0, "info": 0}
    for issue in report.get("issues", []):
        out[issue["severity"]] = out.get(issue["severity"], 0) + 1
    return out


def main(argv) -> None:
    broken, shot = _arg(argv, "--broken"), _arg(argv, "--shot")
    out = os.path.abspath(_arg(argv, "--out", "parity_plugin"))
    os.makedirs(out, exist_ok=True)
    results = {"unreal": unreal.SystemLibrary.get_engine_version()}
    try:
        lib = getattr(unreal, "ParityToolsLibrary", None)
        if lib is None:
            raise RuntimeError("unreal.ParityToolsLibrary is missing: the ParityTools plugin isn't loaded")
        report = json.loads(lib.validate_shot(broken))
        results["validate"] = {"summary": report.get("summary"), "error": report.get("error"),
                               "counts": _counts(report), "rules": sorted({i["rule"] for i in report.get("issues", [])})}
        results["panel_validate"] = lib.render_validation_panel(broken, os.path.join(out, "panel_validate.png"),
                                                                False, 1200, 560)

        import parity_unreal
        dest = f"/Game/ParityPlugin/{time.strftime('%Y%m%d_%H%M%S')}"
        levels = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
        levels.new_level(f"{dest}/L_Shot", False)
        parity_unreal.build_masters()
        parity_unreal.import_shot(shot, dest=dest, force=True)
        level = json.loads(lib.check_level(shot))
        results["level"] = {"summary": level.get("summary"), "ok": level.get("ok"), "counts": _counts(level)}
        results["panel_level"] = lib.render_validation_panel(shot, os.path.join(out, "panel_level.png"),
                                                             True, 1200, 360)
        results["opened"] = lib.open_validation_panel(broken)
    except Exception:  # noqa: BLE001
        results["error"] = traceback.format_exc()
        unreal.log_error(results["error"])
    with open(os.path.join(out, "unreal_plugin.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=1)
    if "--quit" in argv:
        unreal.SystemLibrary.quit_editor()


if __name__ == "__main__":
    main(sys.argv[1:])
