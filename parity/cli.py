"""parity: command-line entry point.

  parity validate SHOT.usda [--fix [--fix-layer FILE]] [--json F] [--html F]
  parity diff OLD.usda NEW.usda [--json]
  parity inspect FILE.usda
  parity bake-shot SHOT.usda [-o shot.json]
  parity reference FILE.usda [-o DIR] [--size N]
  parity compare REFERENCE.png CAPTURE.png [--heatmap F] [--max-mean X]
  parity gpu-check [--size N]
  parity manifest FILE.usda [-o manifest.json]
  parity match A.usda B.usda [--json]
  parity rebase FILE.usda -o OUT.usda [--up Y] [--meters-per-unit 0.01]
  parity ingest MODEL.(usd|usdz|fbx|glb|obj|abc...) -o OUT.usda [--blender EXE]
  parity rules
  parity sample DIR
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from pxr import Sdf, Usd, UsdGeom


def _open(path: str) -> Usd.Stage:
    stage = Usd.Stage.Open(path)
    if stage is None:
        raise SystemExit(f"parity: cannot open {path}")
    return stage


def _config(args, stage_path: str | None = None):
    from .config import ProjectConfig, find_config
    if args.config:
        return ProjectConfig.load(args.config)
    start = Path(stage_path).resolve().parent if stage_path else None
    found = find_config(start)
    return ProjectConfig.load(found) if found else ProjectConfig()


# ------------------------------------------------------------------- commands
def cmd_validate(args) -> int:
    from .validate import validate
    stage = _open(args.file)
    cfg = _config(args, args.file)
    report = validate(stage, cfg, select=args.select, ignore=args.ignore)
    print(report.to_text(color=sys.stdout.isatty()))
    if args.fix and report.fixable():
        if args.fix_layer:
            # non-destructive: fixes go into an override layer sublayered on top
            fix_layer = Sdf.Layer.CreateNew(args.fix_layer)
            root = stage.GetRootLayer()
            # stage-level metadata is only read from the root layer, so carry it over
            for key in ("upAxis", "metersPerUnit", "timeCodesPerSecond", "framesPerSecond",
                        "startTimeCode", "endTimeCode", "defaultPrim", "customLayerData"):
                if root.pseudoRoot.HasInfo(key):
                    fix_layer.pseudoRoot.SetInfo(key, root.pseudoRoot.GetInfo(key))
            rel = os.path.relpath(root.realPath, Path(args.fix_layer).resolve().parent)
            fix_layer.subLayerPaths.append(Path(rel).as_posix())
            stage = Usd.Stage.Open(fix_layer)
            report = validate(stage, cfg, select=args.select, ignore=args.ignore)
            stage.SetEditTarget(fix_layer)
        applied = report.apply_fixes()
        stage.GetEditTarget().GetLayer().Save()
        stage.GetRootLayer().Save()
        print(f"\nApplied {len(applied)} fix(es):")
        for i in applied:
            print(f"  {i.rule} {i.path}: {i.fix_description}")
        report = validate(stage, cfg, select=args.select, ignore=args.ignore)
        print("\nAfter fixes: " + ("PASSED  " if report.ok else "FAILED  ") + report.summary())
    if args.json:
        Path(args.json).write_text(report.to_json(), encoding="utf-8")
    if args.html:
        Path(args.html).write_text(report.to_html(), encoding="utf-8")
    return 0 if report.ok else 1


def cmd_diff(args) -> int:
    from .diff import changes_json, diff_stages, format_changes
    changes = diff_stages(_open(args.old), _open(args.new), tol=args.tolerance)
    print(changes_json(changes) if args.json else format_changes(changes))
    return 0


def cmd_inspect(args) -> int:
    from .cameras import shot_info
    from .gamedata import read_game_data
    from .materials import bound_material, read_material
    stage = _open(args.file)
    print(f"{args.file}\n  upAxis={UsdGeom.GetStageUpAxis(stage)}  metersPerUnit={UsdGeom.GetStageMetersPerUnit(stage)}"
          f"  fps={stage.GetTimeCodesPerSecond():g}  range={stage.GetStartTimeCode():g}-{stage.GetEndTimeCode():g}")
    if stage.GetRootLayer().customLayerData:
        info = shot_info(stage)
        print(f"  shot={info.name} sequence={info.sequence} camera={info.camera}")
    for prim in stage.Traverse():
        depth = len(prim.GetPath().GetPrefixes()) - 1
        bits = [prim.GetTypeName() or "-"]
        if prim.IsA(UsdGeom.Mesh):
            mat = bound_material(prim)
            if mat:
                pm = read_material(mat)
                bits.append(f"mat={mat.GetPath().name}({pm.get('shadingModel') if pm else '?'})")
        data = read_game_data(prim)
        if data:
            bits.append(" ".join(f"{k.split(':', 1)[1]}={v}" for k, v in data.items()))
        print("  " + "  " * depth + f"{prim.GetName()}  [{'  '.join(bits)}]")
    return 0


def cmd_bake_shot(args) -> int:
    from .cameras import bake_shot
    data = bake_shot(_open(args.file))
    text = json.dumps(data, indent=1)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"wrote {args.output}: {len(data['frames'])} frames of {data['camera']}")
    else:
        print(text)
    return 0


def _materials_in(stage):
    from pxr import UsdShade
    from .materials import read_material
    seen = set()
    for prim in stage.Traverse():
        if prim.IsA(UsdShade.Material) and prim.GetName() not in seen:
            pm = read_material(UsdShade.Material(prim))
            if pm is not None:
                seen.add(prim.GetName())  # referenced assets repeat their materials
                yield pm


def cmd_reference(args) -> int:
    from .lighting import read_rig
    from .shading.reference import contact_sheet, render_ball, save_png
    stage = _open(args.file)
    rig = read_rig(stage)
    up = UsdGeom.GetStageUpAxis(stage)
    out = Path(args.output)
    images, names = [], []
    for pm in _materials_in(stage):
        img = render_ball(pm, rig, args.size, up)
        save_png(img, out / f"{pm.name}.png")
        images.append(img)
        names.append(pm.name)
        print(f"rendered {out / (pm.name + '.png')}")
    if images:
        save_png(contact_sheet(images), out / "contact_sheet.png")
        print(f"rendered {out / 'contact_sheet.png'}  ({', '.join(names)})")
    return 0


def cmd_compare(args) -> int:
    from .shading.compare import ball_mask, compare, heatmap
    from .shading.reference import load_png, save_png
    ref, cap = load_png(args.reference), load_png(args.capture)
    mask = ball_mask(ref.shape[0]) if args.mask_ball else None
    result = compare(ref, cap, args.max_mean, args.max_p99, mask=mask)
    print(result.summary())
    if args.heatmap:
        save_png(heatmap(result.de_map), args.heatmap)
        print(f"heatmap: {args.heatmap}")
    if args.json:
        Path(args.json).write_text(json.dumps(result.as_dict(), indent=2), encoding="utf-8")
    return 0 if result.passed else 1


def cmd_gpu_check(args) -> int:
    """Render the material library with the generated GLSL and compare against
    the NumPy reference: proves the shader the DCCs run matches the spec."""
    from .materials import ParityMaterial
    from .shading.compare import compare
    from .shading.reference import render_ball, to_uint8
    from .shading.webgl import WebGLRenderer
    from .testdata import MATERIAL_LIBRARY
    ok = True
    with WebGLRenderer() as gl:
        for name, values in MATERIAL_LIBRARY.items():
            pm = ParityMaterial(name, dict(values))
            r = compare(to_uint8(render_ball(pm, size=args.size)), gl.render_ball(pm, size=args.size))
            ok &= r.passed
            print(f"{name:14} {r.summary()}")
    return 0 if ok else 1


def cmd_rules(args) -> int:
    from .validate import iter_rules
    for r in iter_rules():
        print(f"{r.id}  {str(r.severity):7}  {r.category:9}  {r.title}")
    return 0


def cmd_manifest(args) -> int:
    from .manifest import build_manifest, manifest_json
    stage = _open(args.file)
    text = manifest_json(build_manifest(stage, _config(args, args.file), include_shot=not args.no_shot))
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"wrote {args.output}")
    else:
        print(text)
    return 0


def cmd_match(args) -> int:
    """Exit 0 when two exports give Unreal the same data, 1 otherwise."""
    from .manifest import build_manifest, diff_manifests
    a, b = _open(args.a), _open(args.b)
    cfg = _config(args, args.a)
    diffs = diff_manifests(build_manifest(a, cfg, include_shot=not args.no_shot),
                           build_manifest(b, cfg, include_shot=not args.no_shot))
    if args.json:
        print(json.dumps({"match": not diffs, "differences": diffs}, indent=2))
    elif diffs:
        print(f"MISMATCH: {len(diffs)} difference(s) in what Unreal would receive")
        for d in diffs:
            print(f"  {d}")
    else:
        print(f"MATCH: {args.a} and {args.b} give Unreal the same actors, materials, game data, "
              "lighting and camera")
    return 1 if diffs else 0


def cmd_rebase(args) -> int:
    """Bake a new up axis / unit into a copy of the file (or flatten it)."""
    from .rebase import rebase_stage
    cfg = _config(args, args.file)
    up = (args.up or cfg.up_axis).upper()
    mpu = args.meters_per_unit or cfg.meters_per_unit
    stage = _open(args.file)
    if len(stage.GetLayerStack(includeSessionLayers=False)) > 1 or stage.GetRootLayer().subLayerPaths:
        stage = Usd.Stage.Open(stage.Flatten())
    else:
        layer = Sdf.Layer.CreateAnonymous(".usda")
        layer.TransferContent(stage.GetRootLayer())
        stage = Usd.Stage.Open(layer)
    report = rebase_stage(stage, up, mpu)
    stage.GetRootLayer().Export(args.output)
    print(report.summary())
    print(f"wrote {args.output}")
    return 0


def cmd_ingest(args) -> int:
    """Any DCC's model -> the Parity contract (USD directly; other formats via Blender)."""
    from .ingest import BLENDER_FORMATS, USD_FORMATS, convert_with_blender, ingest_stage
    from .validate import validate
    ext = Path(args.file).suffix.lower()
    out = Path(args.output).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    cfg = _config(args, args.file)
    if ext in BLENDER_FORMATS:
        proc = convert_with_blender(args.file, str(out), args.blender, args.config)
        lines = [line for line in proc.stdout.splitlines() if line.startswith("[Parity]")]
        print("\n".join(lines) or proc.stdout[-2000:])
        if proc.returncode != 0 or not out.is_file():
            print(proc.stderr[-2000:], file=sys.stderr)
            raise SystemExit(f"parity: Blender could not convert {args.file}")
    elif ext in USD_FORMATS:
        stage, report = ingest_stage(_open(args.file), cfg, str(out.parent))
        stage.GetRootLayer().Export(str(out))
        print(f"ingested {args.file}: {report.summary()}")
        for item in report.unwrapped:
            print(f"  baked conversion: {item}")
        for item in report.textures:
            print(f"  packed: {item}")
        for note in report.notes:
            print(f"  note: {note}")
    else:
        raise SystemExit(f"parity: {ext} files aren't supported (USD: {', '.join(USD_FORMATS)}; "
                         f"through Blender: {', '.join(BLENDER_FORMATS)})")
    result = validate(_open(str(out)), cfg)
    print(result.to_text(color=sys.stdout.isatty()))
    if not args.no_report:
        out.with_suffix(".parity.html").write_text(result.to_html(), encoding="utf-8")
    print(f"wrote {out}")
    return 0 if result.ok else 1


def cmd_checks(args) -> int:
    """Cases for checking the pipeline inside Maya and Unreal (parity.checks)."""
    from .checks import build_checks
    for case, info in build_checks(args.output, _config(args, args.output)).items():
        print(f"{case:18} {info['usd']}")
        print(f"{'':18} {info['report']}")
    if not (args.run or args.maya or args.unreal):
        print("Maya:   mayapy maya/tests/run_maya_checks.py --checks", args.output)
        print("Unreal: UnrealEditor-Cmd <Project>.uproject -ExecutePythonScript=\"unreal/tests/run_unreal_checks.py"
              f" --checks {args.output}\" -unattended -nosplash")
        print(f"Both, with the applications installed here: parity checks {args.output} --run")
        return 0
    from . import apps
    ok = True
    for app, exe, find, run in (("Maya", args.maya, apps.find_mayapy, apps.run_maya),
                                ("Unreal", args.unreal, apps.find_unreal, apps.run_unreal)):
        if app.lower() in args.skip:
            continue
        exe = exe or find()
        if not exe:
            print(f"{app}: not installed here; pass --{app.lower()} PATH to use one elsewhere")
            ok = False
            continue
        print(f"{app}: running the cases with {exe}", flush=True)
        results = run(exe, args.output, args.only)
        print("\n".join(apps.summary(app, results)), flush=True)
        ok = ok and apps.passed(results)
        if app == "Unreal" and "lookdev" not in args.skip and not args.only:
            print("Unreal: rendering the material library on the look-dev ball", flush=True)
            results = apps.run_unreal_lookdev(exe, args.output)
            print("\n".join(apps.summary("Unreal", results, "look-dev materials")), flush=True)
            ok = ok and apps.passed(results)
    return 0 if ok else 1


def cmd_review(args) -> int:
    """Render a shot in Maya and in Unreal and make the side-by-side review video."""
    from pxr import Usd

    from . import apps
    from .lighting import read_rig
    from .review import build_review
    stage = _open(args.file)
    out = os.path.abspath(args.output)
    if args.frames:
        first, _, last = args.frames.partition("-")
        frames = range(int(first), int(last or first) + 1)
    else:
        frames = range(int(stage.GetStartTimeCode()), int(stage.GetEndTimeCode()) + 1)
    span = f"{frames.start}-{frames.stop - 1}"
    if not args.no_render:
        mayapy, editor = args.maya or apps.find_mayapy(), args.unreal or apps.find_unreal()
        if not mayapy or not editor:
            print(f"needs Maya and Unreal: mayapy {mayapy or 'not found'}, Unreal {editor or 'not found'}")
            return 1
        for app, run in (("Maya", lambda: apps.run_maya_playblast(mayapy, os.path.abspath(args.file), out,
                                                                  args.size, span)),
                         ("Unreal", lambda: apps.run_unreal_playblast(
                             editor, os.path.abspath(args.file), out,
                             args.unreal_project or os.path.join(out, "_unreal_project"), args.size, span))):
            print(f"{app}: rendering {len(frames)} frame(s)", flush=True)
            results = run()
            if results.get("error") or len(results.get("frames") or []) != len(frames):
                print(f"{app} failed: {str(results.get('error', 'missing frames')).strip().splitlines()[-1]}"
                      f" (log: {results.get('log')})")
                return 1
            print(f"{app}: {len(results['frames'])} frame(s) in {results.get('seconds')} s", flush=True)
            if results.get("camera_rest"):
                print(f"{app}: the shot camera outside its sequence: {'; '.join(results['camera_rest'])}")
                return 1
    rig = read_rig(stage)
    fps = stage.GetFramesPerSecond() or 24.0
    name = os.path.splitext(os.path.basename(args.file))[0]
    summary = build_review(out, frames, "Maya", rig.exposure, fps, f"{name}: Maya vs Unreal")
    print(f"ΔE2000, Maya viewport vs Unreal shading: mean {summary['mean_de']:.2f} over {summary['frames']} "
          f"frames, worst {summary['worst_mean_de']:.2f} (frame {summary['worst_frame']})")
    if summary["final_mean_de"] is not None:
        print(f"Unreal's game frame: mean {summary['final_mean_de']:.2f}")
    print(f"video: {summary['video'] or 'not written (no ffmpeg: pip install imageio-ffmpeg)'}")
    print(f"frames: {os.path.join(out, 'review')}")
    return 0


def cmd_display_lut(args) -> int:
    """Measure Unreal's display transform from a game frame and save it as the LUT atlas."""
    import numpy as np
    from PIL import Image

    from . import apps
    from .shading.display import load_lut, lut_from_frame, write_lut
    out_dir = os.path.abspath(args.work)
    frame = os.path.join(out_dir, "display_lut_frame.png")
    if args.run:
        editor = args.unreal or apps.find_unreal()
        if not editor:
            print("needs Unreal: UnrealEditor-Cmd not found")
            return 1
        print("Unreal: rendering the measurement frame in Play-In-Editor", flush=True)
        results = apps.run_unreal_display_lut(editor, out_dir, args.unreal_project or os.path.join(out_dir, "_unreal_project"),
                                              args.ev)
        if results.get("error") or not os.path.exists(frame):
            print(f"Unreal failed: {str(results.get('error', 'no frame')).strip().splitlines()[-1]} (log: {results.get('log')})")
            return 1
    lut = lut_from_frame(np.asarray(Image.open(frame).convert("RGB")))
    if args.ev:
        print(f"note: measured at EV {args.ev:g}; the viewports apply the rig's exposure before the LUT")
    write_lut(lut, args.output)
    shipped = load_lut()
    print(f"wrote {args.output}: 33^3 LUT; largest difference from the shipped one "
          f"{np.abs(load_lut.__wrapped__(args.output) - shipped).max() * 255:.1f}/255")
    return 0


def cmd_edit(args) -> int:
    """Read an edit (OTIO, EDL) into a cut list; with --run, build and check it in Unreal and render it."""
    from .editorial import build_edit_video, read_edit
    edit = read_edit(args.file, args.shots, args.fps)
    out = os.path.abspath(args.output)
    os.makedirs(out, exist_ok=True)
    cut_json = edit.write(os.path.join(out, "cut.json"))
    print(f"{edit.name}: {len(edit.cuts)} cut(s), {edit.length} frames at {edit.fps:g} fps -> {cut_json}")
    for c in edit.cuts:
        print(f"  {c.index:3d}  {c.shot:12} source {c.source_in}-{c.source_out - 1}  record {c.record_in}-{c.record_out - 1}"
              f"  {c.usd or 'NOT FOUND'}")
    for p in edit.problems:
        print(f"  ! {p}")
    if edit.problems or not args.run:
        return 1 if edit.problems else 0
    from . import apps
    editor = args.unreal or apps.find_unreal()
    if not editor:
        print("Unreal: not installed here; pass --unreal PATH")
        return 1
    print("Unreal: building the master sequence, checking it and rendering the edit", flush=True)
    results = apps.run_unreal_edit(editor, str(cut_json), out, args.unreal_project or os.path.join(out, "_unreal_project"),
                                   args.size)
    if results.get("error"):
        print(f"Unreal failed: {str(results['error']).strip().splitlines()[-1]} (log: {results.get('log')})")
        return 1
    checks = results.get("camera_checks", [])
    worst = max((c["cm_off"] for c in checks), default=0.0)
    print(f"Unreal {results.get('unreal', '')}: {results.get('master')}")
    print(f"  sections {'match the cut list' if not any('sections' in p for p in results['problems']) else 'DIFFER'}; "
          f"{len(checks)} camera checks, worst {worst:.2f} cm off; {len(results.get('frames', []))} frames rendered")
    for p in results.get("problems", []):
        print(f"  ! {p}")
    video = build_edit_video(out, edit)
    print(f"video: {video['video'] or 'not written (no ffmpeg: pip install imageio-ffmpeg)'}")
    return 1 if results.get("problems") else 0


def cmd_sample(args) -> int:
    from .sample import build_sample
    paths = build_sample(args.output)
    for k, v in paths.items():
        print(f"{k:7} {v}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="parity", description="Maya/Blender -> USD -> Unreal parity pipeline tools")
    ap.add_argument("--config", help="parity.toml (default: search upward from the file)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("validate", help="check a USD file is ready for Unreal")
    p.add_argument("file")
    p.add_argument("--fix", action="store_true", help="apply automatic fixes")
    p.add_argument("--fix-layer", help="write fixes to this new override layer instead of the file")
    p.add_argument("--select", nargs="*", help="only these rule ids/prefixes (e.g. M S004)")
    p.add_argument("--ignore", nargs="*", help="skip these rule ids/prefixes")
    p.add_argument("--json")
    p.add_argument("--html")
    p.set_defaults(fn=cmd_validate)

    p = sub.add_parser("diff", help="semantic diff of two stages")
    p.add_argument("old")
    p.add_argument("new")
    p.add_argument("--json", action="store_true")
    p.add_argument("--tolerance", type=float, default=1e-5)
    p.set_defaults(fn=cmd_diff)

    p = sub.add_parser("inspect", help="print the prim tree with materials and game data")
    p.add_argument("file")
    p.set_defaults(fn=cmd_inspect)

    p = sub.add_parser("bake-shot", help="bake the shot camera to per-frame Unreal Cine Camera data")
    p.add_argument("file")
    p.add_argument("-o", "--output")
    p.set_defaults(fn=cmd_bake_shot)

    p = sub.add_parser("reference", help="render golden material balls for every Parity material")
    p.add_argument("file")
    p.add_argument("-o", "--output", default="reference")
    p.add_argument("--size", type=int, default=256)
    p.set_defaults(fn=cmd_reference)

    p = sub.add_parser("compare", help="perceptual diff of a capture against a reference")
    p.add_argument("reference")
    p.add_argument("capture")
    p.add_argument("--heatmap")
    p.add_argument("--json")
    p.add_argument("--max-mean", type=float, default=1.0, help="max mean ΔE2000 (default 1.0)")
    p.add_argument("--max-p99", type=float, default=3.0, help="max 99th percentile ΔE2000 (default 3.0)")
    p.add_argument("--mask-ball", action="store_true",
                   help="only compare the ball interior (ignores silhouette tessellation/AA)")
    p.set_defaults(fn=cmd_compare)

    p = sub.add_parser("gpu-check", help="verify the generated GLSL matches the reference (headless WebGL2)")
    p.add_argument("--size", type=int, default=128)
    p.set_defaults(fn=cmd_gpu_check)

    p = sub.add_parser("manifest", help="what Unreal will receive: actors, materials, game data, rig, camera")
    p.add_argument("file")
    p.add_argument("-o", "--output")
    p.add_argument("--no-shot", action="store_true", help="leave out the per-frame camera bake")
    p.set_defaults(fn=cmd_manifest)

    p = sub.add_parser("match", help="check two exports (e.g. Maya and Blender) give Unreal the same data")
    p.add_argument("a")
    p.add_argument("b")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-shot", action="store_true")
    p.set_defaults(fn=cmd_match)

    p = sub.add_parser("rebase", help="bake a different up axis / units into a copy of a file")
    p.add_argument("file")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--up", choices=["Y", "Z", "y", "z"], help="target up axis (default: parity.toml)")
    p.add_argument("--meters-per-unit", type=float, help="target metersPerUnit (default: parity.toml)")
    p.set_defaults(fn=cmd_rebase)

    p = sub.add_parser("ingest", help="bring a model from any DCC into the Parity contract (USD, or "
                                      "FBX/glTF/OBJ/Alembic/STL/PLY through Blender)")
    p.add_argument("file")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--blender", help="Blender executable for non-USD formats (default: PARITY_BLENDER or PATH)")
    p.add_argument("--no-report", action="store_true", help="don't write the .parity.html validation report")
    p.set_defaults(fn=cmd_ingest)

    p = sub.add_parser("rules", help="list validation rules")
    p.set_defaults(fn=cmd_rules)

    p = sub.add_parser("checks", help="write the cases the Maya and Unreal check scripts run")
    p.add_argument("output")
    p.add_argument("--run", action="store_true", help="then run them in the Maya and Unreal installed here")
    p.add_argument("--maya", help="the mayapy to run them with (implies --run)")
    p.add_argument("--unreal", help="the UnrealEditor-Cmd to run them with (implies --run)")
    p.add_argument("--only", action="append", default=[], metavar="CASE", help="run only this case (repeatable)")
    p.add_argument("--skip", action="append", default=[], choices=("maya", "unreal", "lookdev"),
                   help="don't run in this one (lookdev: Unreal's material-ball renders)")
    p.set_defaults(fn=cmd_checks)

    p = sub.add_parser("review", help="render a shot in Maya and Unreal and make a side-by-side review video")
    p.add_argument("file", help="the shot's USD file")
    p.add_argument("--output", "-o", required=True, help="folder for the frames, review.mp4 and review.json")
    p.add_argument("--size", default="960x540", help="frame size, WIDTHxHEIGHT (default 960x540)")
    p.add_argument("--frames", help="FIRST-LAST (default: the shot's range)")
    p.add_argument("--maya", help="the mayapy to render with")
    p.add_argument("--unreal", help="the UnrealEditor-Cmd to render with")
    p.add_argument("--unreal-project", help="Unreal project folder to use (default OUTPUT/_unreal_project); "
                   "reusing one keeps its compiled shaders")
    p.add_argument("--no-render", action="store_true", help="only rebuild the review from frames already there")
    p.set_defaults(fn=cmd_review)

    p = sub.add_parser("display-lut", help="measure Unreal's display transform (exposure, tone curve, "
                       "sRGB) from a game frame as the viewports' LUT")
    p.add_argument("output", help="LUT atlas PNG to write (the shipped one: parity/data/unreal_display_lut.png)")
    p.add_argument("--work", default="parity_display_lut", help="folder for the frame, log and Unreal project")
    p.add_argument("--run", action="store_true", help="render the measurement frame in Unreal first")
    p.add_argument("--ev", type=float, default=0.0, help="manual exposure for the measurement (default 0)")
    p.add_argument("--unreal", help="the UnrealEditor-Cmd to render with")
    p.add_argument("--unreal-project", help="Unreal project folder (default WORK/_unreal_project); use your "
                   "game's project to measure its post-process settings")
    p.set_defaults(fn=cmd_display_lut)

    p = sub.add_parser("edit", help="read an edit (OTIO, EDL) into a cut list; --run builds it in Unreal")
    p.add_argument("file", help="the edit: .otio, .edl, or anything OpenTimelineIO reads")
    p.add_argument("--shots", help="folder searched for <clip name>.usda when a clip names no file")
    p.add_argument("--output", "-o", required=True, help="folder for cut.json (and, with --run, the frames and edit.mp4)")
    p.add_argument("--fps", type=float, help="the edit's frame rate (EDLs carry none; default 24)")
    p.add_argument("--run", action="store_true", help="build the master sequence in Unreal, check it, render the edit")
    p.add_argument("--unreal", help="the UnrealEditor-Cmd to use")
    p.add_argument("--unreal-project", help="Unreal project folder (default OUTPUT/_unreal_project)")
    p.add_argument("--size", default="960x540", help="render size, WIDTHxHEIGHT")
    p.set_defaults(fn=cmd_edit)

    p = sub.add_parser("sample", help="write the sample assets and shots")
    p.add_argument("output")
    p.set_defaults(fn=cmd_sample)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
