"""Build an edit's master Level Sequence in Unreal (parity_unreal.editorial),
check it, and render it, for `parity edit --run`:

    UnrealEditor-Cmd.exe <Project>.uproject -ExecCmds="py <repo>/unreal/tests/run_unreal_edit.py --edit D:/edits/cut.json --out D:/edits/out [--size 960x540] --quit" -unattended -nosplash

The check: the master's shot sections read back as the cut list (shot,
record range, first source frame), and stepping the master in Sequencer puts
each cut's camera where the shot's own camera bake has it at the matching
source frame (first, middle and last frame of every cut). Then the edit is
rendered frame by frame through the camera of the cut each frame is in:
<out>/edit.<frame>.png. Results: <out>/unreal_edit.json.
"""
from __future__ import annotations

import json
import math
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
    out = os.path.abspath(_arg(argv, "--out", "parity_edit"))
    width, height = (int(v) for v in _arg(argv, "--size", "960x540").split("x"))
    os.makedirs(out, exist_ok=True)
    results = {"unreal": unreal.SystemLibrary.get_engine_version(), "problems": []}
    path = os.path.join(out, "unreal_edit.json")

    def finish(rendered=None):
        if rendered:
            results["render"] = {k: v for k, v in rendered.items() if k != "frames"}
            results["frames"] = rendered.get("frames", [])
            if rendered.get("error"):
                results["error"] = rendered["error"]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=1)
        if "--quit" in argv:
            unreal.SystemLibrary.quit_editor()

    try:
        from pxr import Usd

        from parity.cameras import bake_shot
        from parity.editorial import Edit
        from parity.lighting import read_rig
        from parity_unreal import editorial
        from parity_unreal.playblast import LSE, render_sequence

        edit = Edit.load(_arg(argv, "--edit"))
        dest = f"/Game/ParityEdit/{time.strftime('%Y%m%d_%H%M%S')}"
        levels = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
        levels.new_level(f"{dest}/L_{edit.name}", False)
        import parity_unreal
        parity_unreal.build_masters()
        imported = editorial.import_edit(edit, dest)
        results.update(master=imported["master"], shots=imported["shots"], sections=imported["sections"])
        want = [{"shot": c.shot, "record_in": c.record_in, "record_out": c.record_out, "source_in": c.source_in}
                for c in edit.cuts]
        if imported["sections"] != want:
            results["problems"].append(f"sections {imported['sections']} != the cut list {want}")

        master = unreal.EditorAssetLibrary.load_asset(imported["master"])
        cameras = {a.get_actor_label(): a for a in unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
                   .get_all_level_actors() if isinstance(a, unreal.CineCameraActor)}
        bakes = {os.path.splitext(os.path.basename(u))[0]: {f["frame"]: f for f in bake_shot(Usd.Stage.Open(u))["frames"]}
                 for u in edit.shots()}
        probes = []
        for c in edit.cuts:
            for rec in sorted({c.record_in, (c.record_in + c.record_out - 1) // 2, c.record_out - 1}):
                probes.append((c, rec, c.source_in + rec - c.record_in))
        results["camera_checks"] = []

        def cut_at(frame):
            return next(c for c in edit.cuts if c.record_in <= frame < c.record_out)

        def camera_at(frame):
            return cameras[f"{cut_at(frame).shot}_Camera"]

        LSE.open_level_sequence(master)
        state = {"i": 0, "phase": "set"}

        def tick(_dt):
            try:
                if state["i"] >= len(probes):
                    unreal.unregister_slate_post_tick_callback(state["handle"])
                    exposure = read_rig(Usd.Stage.Open(edit.shots()[0])).exposure
                    render_sequence(master, out, width, height, range(0, edit.length), exposure, on_done=finish,
                                    camera_at=camera_at, linear=False, prefix="edit")
                    return
                cut, rec, src = probes[state["i"]]
                if state["phase"] == "set":
                    LSE.set_current_time(rec)
                    state["phase"] = "read"
                    return
                loc = cameras[f"{cut.shot}_Camera"].get_actor_location()
                want_loc = bakes[cut.shot][src]["location"]
                off = math.dist((loc.x, loc.y, loc.z), want_loc)
                results["camera_checks"].append({"cut": cut.index, "record": rec, "source": src, "cm_off": round(off, 3)})
                if off > 0.5:
                    results["problems"].append(f"cut {cut.index} at edit frame {rec}: {cut.shot}'s camera is "
                                               f"{off:.2f} cm from its frame {src}")
                state["i"] += 1
                state["phase"] = "set"
            except Exception:  # noqa: BLE001
                unreal.unregister_slate_post_tick_callback(state["handle"])
                results["error"] = traceback.format_exc()
                finish()

        state["handle"] = unreal.register_slate_post_tick_callback(tick)
    except Exception:  # noqa: BLE001
        results["error"] = traceback.format_exc()
        unreal.log_error(results["error"])
        finish()


if __name__ == "__main__":
    main(sys.argv[1:])
