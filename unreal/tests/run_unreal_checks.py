"""The pipeline's check cases, inside Unreal: import each one with import_shot
into a new level, then check the level against the case's manifest, plus what
the level check doesn't cover yet: the ORM texture's settings and binding, the
rig sun's intensity and angle, and every imported light's values.

Make the cases once (any Python with the parity package):

    parity checks D:/parity_checks

Then, in the editor (Output Log, Python):

    py "<repo>/unreal/tests/run_unreal_checks.py" --checks "D:/parity_checks"

or headless (it quits the editor when done):

    UnrealEditor-Cmd.exe <Project>.uproject -ExecutePythonScript="<repo>/unreal/tests/run_unreal_checks.py --checks D:/parity_checks --quit" -unattended -nosplash

(PARITY_CHECKS=D:/parity_checks works instead of --checks.) Each run goes to
/Game/ParityChecks/<date_time>/<case>, a level per case, so nothing from an
earlier run is reused or deleted (remove old runs when done). Results go to
<checks>/unreal_results.json. Light values Unreal's own USD importer computes
are reported next to what the file asks for, not failed: the level check
doesn't model Unreal's light units yet.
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

ROOT = "/Game/ParityChecks"


def _actors():
    return unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors()


def _new_level(folder: str, name: str) -> None:
    """An empty level. UE 5.8's default new level is the Open World template
    (landscape, sky, its own directional light), which is not what a case brings."""
    levels = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    try:
        made = levels.new_level(f"{folder}/L_{name}", False)          # is_partitioned_world (5.3+)
    except TypeError:
        made = levels.new_level(f"{folder}/L_{name}")
    if not made:
        raise RuntimeError(f"could not create the level {folder}/L_{name}")


def _texture_checks(manifest: dict, case_folder: str) -> list[str]:
    """Each ORM texture: imported as data (sRGB off, masks compression) and
    bound to its Material Instance."""
    from parity_unreal.materials import instance_name
    problems = []
    for name, material in manifest.get("materials", {}).items():
        orm = material["values"].get("ormTexture")
        if not orm:
            continue
        tex_path = f"{case_folder}/Textures/{os.path.splitext(orm)[0]}"
        tex = unreal.EditorAssetLibrary.load_asset(tex_path)
        if tex is None:
            problems.append(f"{name}: no texture {tex_path}")
            continue
        if tex.get_editor_property("srgb"):
            problems.append(f"{tex_path}: sRGB is on (ORM is data)")
        if tex.get_editor_property("compression_settings") != unreal.TextureCompressionSettings.TC_MASKS:
            problems.append(f"{tex_path}: compression {tex.get_editor_property('compression_settings')}, not masks")
        mi = unreal.EditorAssetLibrary.load_asset(f"{case_folder}/Materials/{instance_name(name)}")
        bound = unreal.MaterialEditingLibrary.get_material_instance_texture_parameter_value(mi, "ormTexture") \
            if mi is not None else None
        if bound is None or bound.get_path_name() != tex.get_path_name():
            problems.append(f"{instance_name(name)}: ormTexture is {bound.get_path_name() if bound else None}, "
                            f"not {tex_path}")
    return problems


def _rig_checks(manifest: dict) -> list[str]:
    """The rig's directional light gets the sun's intensity and angle."""
    lighting = manifest.get("lighting")
    if not lighting:
        return []
    sun = next((a for a in manifest["actors"].values() if a["type"] == "DistantLight"
                and abs(a["light"]["intensity"] - lighting["sunIntensity"]) < 1e-3), None)
    actor = next((a for a in _actors() if a.get_actor_label() == "Parity_Sun"), None)
    if actor is None:
        return ["no Parity_Sun directional light"]
    comp = actor.get_component_by_class(unreal.DirectionalLightComponent)
    problems = []
    if not math.isclose(comp.get_editor_property("intensity"), lighting["sunIntensity"], rel_tol=1e-3):
        problems.append(f"Parity_Sun intensity {comp.get_editor_property('intensity')} != {lighting['sunIntensity']}")
    if sun is not None and not math.isclose(comp.get_editor_property("light_source_angle"), sun["light"]["angle"],
                                            rel_tol=1e-3):
        problems.append(f"Parity_Sun angle {comp.get_editor_property('light_source_angle')} != "
                        f"{sun['light']['angle']}")
    return problems + _sky_checks(lighting) + _light_count_checks(manifest)


def _active(cls) -> list:
    return [c for a in _actors() for c in a.get_components_by_class(cls)
            if c.get_editor_property("affects_world") and c.is_visible()]


def _light_count_checks(manifest: dict) -> list[str]:
    """The level lights with the file's distant lights (the rig's sun as
    Parity_Sun) and one sky light, not the importer's copies of the rig's too."""
    distant = sum(1 for a in manifest["actors"].values() if a["type"] == "DistantLight")
    suns, skies = _active(unreal.DirectionalLightComponent), _active(unreal.SkyLightComponent)
    problems = []
    if len(suns) != max(distant, 1):
        problems.append(f"{len(suns)} directional lights light the level ({', '.join(sorted(c.get_owner().get_actor_label() for c in suns))}), "
                        f"the file has {distant} distant light(s)")
    if len(skies) != 1:
        problems.append(f"{len(skies)} sky lights light the level ({', '.join(sorted(c.get_owner().get_actor_label() for c in skies))})")
    return problems


def _sky_checks(lighting: dict) -> list[str]:
    """The rig's hemisphere becomes a sky light whose cubemap is the rig's sky
    over its ground (the asset is named after the two colours)."""
    from parity.hdr import hemisphere_name
    actor = next((a for a in _actors() if a.get_actor_label() == "Parity_Sky"), None)
    if actor is None:
        return ["no Parity_Sky sky light"]
    comp = actor.get_component_by_class(unreal.SkyLightComponent)
    problems = []
    cube = comp.get_editor_property("cubemap")
    want = hemisphere_name(lighting["skyColor"], lighting["groundColor"])
    if cube is None or cube.get_name() != want:
        problems.append(f"Parity_Sky cubemap {cube.get_name() if cube else None} != {want}")
    if comp.get_editor_property("source_type") != unreal.SkyLightSourceType.SLS_SPECIFIED_CUBEMAP:
        problems.append(f"Parity_Sky source {comp.get_editor_property('source_type')} isn't its cubemap")
    if comp.get_editor_property("lower_hemisphere_is_black"):
        problems.append("Parity_Sky blacks out the ground half of the rig")
    if not math.isclose(comp.get_editor_property("intensity"), 1.0, rel_tol=1e-6):
        problems.append(f"Parity_Sky intensity {comp.get_editor_property('intensity')} != 1")
    return problems


def _lights_report(manifest: dict, usd: str) -> dict:
    """What Unreal's USD importer made of each light, next to the file's values
    (radiance in nits for area lights, lux for distant ones; the flux a
    Lambertian emitter of that radiance gives is radiance * pi * area)."""
    from parity_unreal.gameplay import ActorIndex
    from pxr import Usd
    index = ActorIndex(Usd.Stage.Open(usd))
    report = {}
    for path, a in manifest["actors"].items():
        light = a.get("light")
        if light is None:
            continue
        entry = {"file": light}
        r_m = light.get("radius_cm", 0.0) / 100.0
        if "width_cm" in light:
            entry["flux_lm_if_lambertian"] = light["intensity"] * math.pi * light["width_cm"] * light["height_cm"] / 1e4
        elif "radius_cm" in light and a["type"] == "SphereLight":
            entry["flux_lm_if_lambertian"] = light["intensity"] * math.pi * 4 * math.pi * r_m * r_m
            entry["candela_if_lambertian"] = light["intensity"] * math.pi * r_m * r_m
        actor = index.find(path)
        comp = actor.get_component_by_class(unreal.LightComponent) if actor is not None else None
        if comp is None:
            entry["unreal"] = None
        else:
            got = {"class": type(comp).__name__}
            for prop in ("intensity", "intensity_units", "source_radius", "source_width", "source_height",
                         "outer_cone_angle", "inner_cone_angle", "light_source_angle", "use_temperature",
                         "temperature"):
                try:
                    got[prop] = str(comp.get_editor_property(prop)) if prop == "intensity_units" else \
                        comp.get_editor_property(prop)
                except Exception:  # noqa: BLE001  not every light class has every property
                    pass
            entry["unreal"] = got
        report[path] = entry
    return report


def run_case(name: str, usd: str, manifest_path: str, folder: str) -> dict:
    import parity_unreal
    with open(manifest_path, encoding="utf-8") as f:
        manifest = json.load(f)
    _new_level(folder, name)
    imported = parity_unreal.import_shot(usd, dest=folder, force=True, build_sequence=False)
    problems = parity_unreal.verify_level(usd)
    problems += _texture_checks(manifest, folder)
    problems += _rig_checks(manifest)
    return {"status": "PASS" if not problems else "FAIL", "differences": problems,
            "import": {k: str(v) for k, v in imported.items()}, "lights": _lights_report(manifest, usd)}


def _write(checks_dir: str, results: dict) -> str:
    path = os.path.join(checks_dir, "unreal_results.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, default=str)
    return path


def run(checks_dir: str, only=(), quit_when_done: bool = False) -> dict:
    """Every case (or those in only). A failure before the cases run is written
    to unreal_results.json too, and with quit_when_done the editor quits either
    way, so a headless editor is never left open."""
    checks_dir = os.path.abspath(checks_dir)
    try:
        return _run_cases(checks_dir, only)
    except Exception:  # noqa: BLE001
        results = {"unreal": unreal.SystemLibrary.get_engine_version(), "cases": {}, "error": traceback.format_exc()}
        unreal.log_error(results["error"])
        _write(checks_dir, results)
        return results
    finally:
        if quit_when_done:
            unreal.SystemLibrary.quit_editor()


def _run_cases(checks_dir: str, only) -> dict:
    import parity_unreal
    with open(os.path.join(checks_dir, "checks.json"), encoding="utf-8") as f:
        cases = json.load(f)["cases"]
    run_root = f"{ROOT}/{time.strftime('%Y%m%d_%H%M%S')}"
    results = {"unreal": unreal.SystemLibrary.get_engine_version(), "content": run_root, "cases": {}}
    parity_unreal.build_masters(force=True)
    for name, case in cases.items():
        if only and name not in only:
            continue
        usd = os.path.join(checks_dir, name, os.path.basename(case["usd"]))      # the folder may have moved
        manifest = os.path.join(checks_dir, name, os.path.basename(case["manifest"]))
        t0 = time.time()
        try:
            result = run_case(name, usd, manifest, f"{run_root}/{name}")
        except Exception as exc:  # noqa: BLE001  one case's failure must not hide the others
            result = {"status": "ERROR", "error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()}
        result["seconds"] = round(time.time() - t0, 2)
        results["cases"][name] = result
        unreal.log(f"[{result['status']}] {name}")
        for line in result.get("differences", [])[:40]:
            unreal.log_warning(f"    {line}")
        if result["status"] == "ERROR":
            unreal.log_error(result["trace"])
    path = _write(checks_dir, results)
    unreal.log(f"[Parity] Unreal {results['unreal']}: results in {path}")
    return results


def main(argv: list[str]) -> int:
    def arg(name, default=None):
        return argv[argv.index(name) + 1] if name in argv else default
    checks = arg("--checks") or os.environ.get("PARITY_CHECKS")
    if not checks:
        unreal.log_warning(__doc__)
        return 2
    only = [argv[i + 1] for i, a in enumerate(argv) if a == "--only"]
    results = run(checks, only, "--quit" in argv)
    cases = results["cases"].values()
    return 0 if cases and not results.get("error") and all(r["status"] == "PASS" for r in cases) else 1


if __name__ == "__main__":
    main(sys.argv[1:])
