"""After import: does the level hold what the file says Unreal should get?

parity.manifest predicts the import result in Unreal's units (the same
parity.convert code the importer uses). This reads the level back - actor
transforms, tags, static mesh size and materials, collision, physics; skinned
meshes' materials on their skeleton's component; each Material Instance's
parent, parameters, textures and blend mode - and diffs the two with the
tolerances of `parity match`. import_shot runs it
at the end, so "the file is right" becomes "the level is right":

    import parity_unreal
    problems = parity_unreal.verify_level(r"D:/proj/shots/sq01/sh010/sh010.usda")

Cameras and lights are left to the cinematics and lighting steps, which build
their own actors (Cine Camera from the baked shot, the rig's directional
light), so they aren't compared here.
"""
from __future__ import annotations

from pxr import Usd

import unreal
from parity.config import ProjectConfig, find_config
from parity.manifest import build_manifest, diff_manifests

from .compat import log, static_mesh_subsystem, warn
from .gameplay import (
    ActorIndex,
    is_component,
    physics_body,
    tags_property,
    world_transform,
)
from .materials import instance_name


def _checked(actor: dict) -> bool:
    return actor["type"] != "Camera" and "Light" not in actor["type"]


def expected_view(manifest: dict) -> dict:
    """The part of a manifest the level can be checked against."""
    actors = {}
    for path, a in manifest["actors"].items():
        if not _checked(a):
            continue
        mesh = a.get("mesh") or {}
        if mesh.get("skeleton"):
            # part of its skeleton's skeletal mesh: drawn by that component, and a skinned mesh's own
            # transform doesn't move it (its points are placed by the skeleton)
            actors[path] = {"skeleton": mesh["skeleton"],
                            "materials": sorted(instance_name(m) for m in mesh["materials"] if m)}
            continue
        game = a.get("game", {})
        entry = {"location": a["location"], "rotation": a["rotation"], "scale": a["scale"]}
        if game.get("game:tags"):
            entry["tags"] = sorted(game["game:tags"])
        if "mesh" in a:
            entry["bounds_cm"] = a["mesh"].get("bounds_cm")
            entry["materials"] = sorted(instance_name(m) for m in a["mesh"]["materials"] if m)
            if game.get("game:collision", "none") != "none":
                # "complex" is complex-as-simple: the render mesh, no simple shapes
                entry["collision"] = "complex" if game["game:collision"] == "complex" else "simple"
            if game.get("game:simulatePhysics"):
                entry["physics"] = True
        actors[path] = entry
    return {"actors": actors}


FALLBACK_MATERIAL_ROOTS = ("/USDCore/", "/USDImporter/")


def _importer_fallback(material) -> bool:
    """Unreal's USD importer's own stand-in (an instance of its DisplayColor
    material, /USDCore/Materials in 5.8) on a mesh the file gives no material
    it can use: not a material from the file, so not compared."""
    m = material
    for _ in range(8):
        if m is None:
            return False
        if m.get_path_name().startswith(FALLBACK_MATERIAL_ROOTS):
            return True
        if not isinstance(m, unreal.MaterialInstance):
            return False
        m = m.get_editor_property("parent")
    return False


def _materials(comp, found: dict | None = None) -> list[str]:
    """The materials a component draws with that came from the file (not the
    importer's stand-ins); found collects them by name for the value check."""
    mats = [m for m in (comp.get_materials() or []) if m and not _importer_fallback(m)]
    if found is not None:
        found.update({m.get_name(): m for m in mats})
    return sorted({m.get_name() for m in mats})


def _close(a, b, tol: float = 1e-3) -> bool:
    return abs(float(a) - float(b)) <= tol


def material_problems(expected: dict, found: dict) -> list[str]:
    """Each Material Instance the level's meshes draw with, against the
    manifest's material: parent master, every scalar and colour, which texture
    each slot has, and the blend mode (with the mask cutoff). UE 5.8 ignores
    some writes without a word, so what was set is read back here."""
    from .compat import MEL
    from .materials import BLEND, SCALARS, TEXTURES, VECTORS

    problems = []
    for name, want in expected.items():
        mi = found.get(instance_name(name))
        if mi is None:
            continue                   # on no mesh in the level: the meshes' material lists report that
        where = f"/materials/{instance_name(name)}"
        parent = mi.get_editor_property("parent")
        if parent is None or parent.get_path_name().split(".")[0] != want["parent"].split(".")[0]:
            problems.append(f"{where}/parent: {want['parent']} != {parent.get_path_name() if parent else None}")
        values = want["values"]
        for key in SCALARS:
            if key in values:
                got = MEL.get_material_instance_scalar_parameter_value(mi, key)
                if not _close(got, values[key]):
                    problems.append(f"{where}/{key}: {values[key]} != {got}")
        for key in (*VECTORS, "uvTiling"):
            if key in values:
                c = MEL.get_material_instance_vector_parameter_value(mi, key)
                got = (c.r, c.g, c.b)[:len(values[key])]
                if not all(_close(a, b) for a, b in zip(values[key], got)):
                    problems.append(f"{where}/{key}: {list(values[key])} != {list(got)}")
        for key in TEXTURES:
            if values.get(key):
                tex = MEL.get_material_instance_texture_parameter_value(mi, key)
                stem = values[key].rsplit(".", 1)[0]
                if tex is None or tex.get_name() != stem:
                    problems.append(f"{where}/{key}: {stem} != {tex.get_name() if tex else None}")
        mode = values.get("opacityMode", "opaque")
        overrides = mi.get_editor_property("base_property_overrides")
        got_mode = (str(overrides.get_editor_property("blend_mode")) if overrides.get_editor_property(
            "override_blend_mode") else "parent's")
        if mode != "opaque" and BLEND[mode] not in got_mode:
            problems.append(f"{where}/blendMode: {BLEND[mode]} != {got_mode}")
        if mode == "masked" and not (overrides.get_editor_property("override_opacity_mask_clip_value") and _close(
                overrides.get_editor_property("opacity_mask_clip_value"), values["opacityMaskClip"])):
            problems.append(f"{where}/opacityMaskClipOverride: {values['opacityMaskClip']} != "
                            f"{overrides.get_editor_property('opacity_mask_clip_value')}")
    return problems


def _own_mesh_component(target):
    """The static mesh component a mesh prim became: the component itself, or the actor's root."""
    comp = target if is_component(target) else target.get_editor_property("root_component")
    return comp if isinstance(comp, unreal.StaticMeshComponent) else None


def _read(actor, want: dict, notes: list[str], path: str, found: dict) -> dict:
    """What the level holds for a prim: its actor, or the scene component UE 5.8 made it."""
    loc, rot, scale = world_transform(actor)
    got = {"location": [loc.x, loc.y, loc.z], "rotation": [rot.pitch, rot.yaw, rot.roll],
           "scale": [scale.x, scale.y, scale.z]}
    try:
        if "tags" in want:
            got["tags"] = sorted(str(t) for t in actor.get_editor_property(tags_property(actor)))
        comp = _own_mesh_component(actor) if "bounds_cm" in want else None
        mesh = comp.get_editor_property("static_mesh") if comp is not None else None
        if mesh is not None:
            box = mesh.get_bounding_box()
            got["bounds_cm"] = [[box.min.x, box.min.y, box.min.z], [box.max.x, box.max.y, box.max.z]]
            got["materials"] = _materials(comp, found)
            if "collision" in want:
                body = mesh.get_editor_property("body_setup")
                complex_ = body is not None and body.get_editor_property(
                    "collision_trace_flag") == unreal.CollisionTraceFlag.CTF_USE_COMPLEX_AS_SIMPLE
                got["collision"] = ("complex" if complex_ else "simple"
                                    if static_mesh_subsystem().get_simple_collision_count(mesh) > 0 else "none")
        if "physics" in want:
            root = physics_body(actor)
            got["physics"] = bool(root.get_editor_property("body_instance").get_editor_property("simulate_physics"))
    except Exception as exc:  # noqa: BLE001  an API difference shouldn't hide the transform check
        notes.append(f"{path}: could not read everything ({exc})")
    return got


def observed_view(expected: dict, stage: Usd.Stage | None = None,
                  found: dict | None = None) -> tuple[dict, list[str]]:
    """The same view read from the current level (prims placed by ActorIndex;
    with the stage, all at once); found collects the materials drawn with."""
    index = ActorIndex(stage)
    actors, notes, found = {}, [], found if found is not None else {}
    for path, want in expected["actors"].items():
        if "skeleton" in want:         # a skinned mesh: what its skeleton's component draws
            target = index.find(want["skeleton"])
            comp = target if target is None or is_component(target) else target.get_editor_property("root_component")
            if isinstance(comp, unreal.SkeletalMeshComponent):
                actors[path] = {"skeleton": want["skeleton"], "materials": _materials(comp, found)}
            continue
        actor = index.find(path)
        if actor is not None:          # a missing actor shows up in the diff
            actors[path] = _read(actor, want, notes, path, found)
    return {"actors": actors}, notes


def verify_stage(stage: Usd.Stage, cfg: ProjectConfig | None = None) -> list[str]:
    """Differences between the level and what stage should have given it."""
    manifest = build_manifest(stage, cfg or ProjectConfig(), include_shot=False)
    expected, found = expected_view(manifest), {}
    observed, notes = observed_view(expected, stage, found)
    problems = diff_manifests(expected, observed) + material_problems(manifest["materials"], found) + notes
    if problems:
        warn(f"the level differs from the file in {len(problems)} place(s):")
        for p in problems[:50]:
            warn(f"  {p}")
    else:
        log(f"level matches the file: {len(expected['actors'])} actor(s) checked")
    return problems


def verify_level(usd_path: str, config: ProjectConfig | None = None) -> list[str]:
    stage = Usd.Stage.Open(usd_path)
    if stage is None:
        raise RuntimeError(f"cannot open {usd_path}")
    import os
    cfg = config or ProjectConfig.load(find_config(os.path.dirname(os.path.abspath(usd_path))))
    return verify_stage(stage, cfg)


__all__ = ["expected_view", "material_problems", "observed_view", "verify_level", "verify_stage"]
