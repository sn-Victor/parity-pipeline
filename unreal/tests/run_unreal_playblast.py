"""Import a shot into a new level and render its Level Sequence frame by frame
through the shot camera (parity_unreal.playblast), for `parity review`:

    UnrealEditor-Cmd.exe <Project>.uproject -ExecCmds="py <repo>/unreal/tests/run_unreal_playblast.py --usd D:/shots/sh010/sh010.usda --out D:/review/sh010 [--size 960x540] [--frames 1001-1096] --quit" -unattended -nosplash

Started with -ExecCmds, not -ExecutePythonScript: the editor has to keep
running frames. Results: <out>/unreal_playblast.json.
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


def main(argv) -> None:
    usd, out = _arg(argv, "--usd"), os.path.abspath(_arg(argv, "--out", "parity_review"))
    width, height = (int(v) for v in _arg(argv, "--size", "960x540").split("x"))
    span = _arg(argv, "--frames")
    frames = None
    if span:
        first, _, last = span.partition("-")
        frames = range(int(first), int(last or first) + 1)
    os.makedirs(out, exist_ok=True)
    results = {"unreal": unreal.SystemLibrary.get_engine_version(), "usd": usd}
    path = os.path.join(out, "unreal_playblast.json")

    def finish(rendered=None):
        results.update(rendered or {})
        with open(path, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=1)
        if "--quit" in argv:
            unreal.SystemLibrary.quit_editor()

    try:
        import parity_unreal
        from pxr import Usd

        from parity.lighting import read_rig
        from parity_unreal.playblast import render_sequence

        dest = f"/Game/ParityReview/{time.strftime('%Y%m%d_%H%M%S')}"
        levels = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
        try:
            levels.new_level(f"{dest}/L_Review", False)
        except TypeError:
            levels.new_level(f"{dest}/L_Review")
        parity_unreal.build_masters()
        imported = parity_unreal.import_shot(usd, dest=dest, force=True)
        results["import"] = {k: str(v) for k, v in imported.items()}
        if not imported.get("sequence"):
            raise RuntimeError("the shot has no camera, so no Level Sequence to render")
        stage = Usd.Stage.Open(usd)
        results["camera_rest"] = camera_rest_problems(stage)
        rig = read_rig(stage)
        render_sequence(imported["sequence"], out, width, height, frames, rig.exposure, on_done=finish)
    except Exception:  # noqa: BLE001
        results["error"] = traceback.format_exc()
        unreal.log_error(results["error"])
        finish()


def camera_rest_problems(stage) -> list[str]:
    """Outside its sequence the shot camera rests at the first frame: the same
    location, rotation and lens (Unreal would default to rotation 0 and 35 mm)."""
    from parity.cameras import bake_shot
    shot = bake_shot(stage)
    first = shot["frames"][0]
    cams = [a for a in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors()
            if isinstance(a, unreal.CineCameraActor) and a.get_actor_label() == f"{shot['shot']}_Camera"]
    if not cams:
        return [f"no {shot['shot']}_Camera"]
    cam = cams[0]
    loc, rot = cam.get_actor_location(), cam.get_actor_rotation()
    comp = cam.get_cine_camera_component()
    problems = []
    if max(abs(a - b) for a, b in zip((loc.x, loc.y, loc.z), first["location"])) > 0.01:
        problems.append(f"location {(loc.x, loc.y, loc.z)} != {tuple(first['location'])}")
    want = unreal.Rotator(roll=first["rotation"][2], pitch=first["rotation"][0], yaw=first["rotation"][1])
    # compare as directions: equivalent Euler angles differ in numbers, not in where the camera looks
    for name, a, b in (("forward", rot.get_forward_vector(), want.get_forward_vector()),
                       ("up", rot.get_up_vector(), want.get_up_vector())):
        if (a - b).length() > 1e-4:
            problems.append(f"{name} {a} != {b}")
    if abs(comp.get_editor_property("current_focal_length") - first["focal_length_mm"]) > 1e-3:
        problems.append(f"focal length {comp.get_editor_property('current_focal_length')} != {first['focal_length_mm']}")
    return problems


if __name__ == "__main__":
    main(sys.argv[1:])
