"""The pipeline's check cases, inside Maya: import each one with parity_maya,
export it again, and compare what Unreal would get from Maya's file with what
it gets from the case itself (its manifest).

Make the cases once (any Python with the parity package):

    parity checks D:/parity_checks

Then, headless:

    mayapy maya/tests/run_maya_checks.py --checks D:/parity_checks [--only blender_lights]

or in Maya's Script Editor (Python):

    import sys; sys.path.insert(0, r"<repo>/maya/tests")
    import run_maya_checks; run_maya_checks.run(r"D:/parity_checks")

Writes <checks>/maya_results.json and prints one PASS/FAIL line per case with
every difference. A case fails when the round trip through Maya changes what
Unreal receives; each difference names the actor or material and the value.
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
for p in (REPO, os.path.join(REPO, "maya")):
    if p not in sys.path:
        sys.path.insert(0, p)


def _maya():
    """maya.cmds, initializing Maya when run from mayapy. Returns (cmds, standalone)."""
    try:
        from maya import cmds
        cmds.about(version=True)
        return cmds, False
    except (ImportError, AttributeError, RuntimeError):
        import maya.standalone
        maya.standalone.initialize(name="python")
        from maya import cmds
        return cmds, True


def _fresh_scene(cmds) -> None:
    """An empty scene in the project's convention: Y-up, centimetres, 24 fps."""
    cmds.file(new=True, force=True)
    cmds.upAxis(axis="y", rotateView=True)
    cmds.currentUnit(linear="cm", time="film")


def run_case(cmds, name: str, usd: str, manifest: str, out_dir: str, cfg) -> dict:
    from parity_maya import export, importer
    from pxr import Usd

    from parity.checks import compare
    from parity.manifest import build_manifest
    _fresh_scene(cmds)
    imported = importer.import_usd(usd)
    out = os.path.join(out_dir, f"{name}_maya.usda")
    report = export.export_usd(out, selection=False, report_html=False, config=cfg)
    with open(manifest, encoding="utf-8") as f:
        want = json.load(f)
    got = build_manifest(Usd.Stage.Open(out), cfg)
    diffs = compare(want, got)
    return {"status": "PASS" if not diffs else "FAIL", "differences": diffs, "imported": imported,
            "validation": report.summary(), "export": out}


def _write(checks_dir: str, results: dict) -> str:
    path = os.path.join(checks_dir, "maya_results.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, default=str)
    return path


def run(checks_dir: str, only=(), out_dir: str | None = None) -> dict:
    """Every case (or those in only). A failure before the cases run is written
    to maya_results.json too, so a headless run always says what happened."""
    cmds, standalone = _maya()
    checks_dir = os.path.abspath(checks_dir)
    try:
        return _run_cases(cmds, checks_dir, only, out_dir)
    except Exception:  # noqa: BLE001
        results = {"maya": cmds.about(version=True), "cases": {}, "error": traceback.format_exc()}
        print(results["error"])
        _write(checks_dir, results)
        return results
    finally:
        if standalone:
            import maya.standalone
            maya.standalone.uninitialize()


def _run_cases(cmds, checks_dir: str, only, out_dir: str | None) -> dict:
    from parity.config import ProjectConfig
    cfg = ProjectConfig()
    out_dir = os.path.abspath(out_dir or os.path.join(checks_dir, "_maya"))
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(checks_dir, "checks.json"), encoding="utf-8") as f:
        cases = json.load(f)["cases"]
    results = {"maya": cmds.about(version=True), "mayaUSD": None, "cases": {}}
    for name, case in cases.items():
        if only and name not in only:
            continue
        usd = os.path.join(checks_dir, name, os.path.basename(case["usd"]))       # the folder may have moved
        manifest = os.path.join(checks_dir, name, os.path.basename(case["manifest"]))
        t0 = time.time()
        try:
            result = run_case(cmds, name, usd, manifest, out_dir, cfg)
        except Exception as exc:  # noqa: BLE001  one case's failure must not hide the others
            result = {"status": "ERROR", "error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()}
        result["seconds"] = round(time.time() - t0, 2)
        results["cases"][name] = result
        print(f"[{result['status']}] {name}")
        for line in result.get("differences", [])[:40]:
            print(f"    {line}")
        if result["status"] == "ERROR":
            print(result["trace"])
    try:
        results["mayaUSD"] = cmds.pluginInfo("mayaUsdPlugin", query=True, version=True)   # loaded by the imports
    except RuntimeError:
        pass
    path = _write(checks_dir, results)
    print(f"[Parity] Maya {results['maya']}, mayaUSD {results['mayaUSD']}: results in {path}")
    return results


def main(argv: list[str]) -> int:
    def arg(name, default=None):
        return argv[argv.index(name) + 1] if name in argv else default
    checks = arg("--checks") or os.environ.get("PARITY_CHECKS")
    if not checks:
        print(__doc__)
        return 2
    only = [argv[i + 1] for i, a in enumerate(argv) if a == "--only"]
    results = run(checks, only, arg("--out"))
    cases = results["cases"].values()
    return 0 if cases and not results.get("error") and all(r["status"] == "PASS" for r in cases) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
