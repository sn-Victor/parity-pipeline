"""After import: does the level hold what the file says Unreal should get?

parity.manifest predicts the import result in Unreal's units (the same
parity.convert code the importer uses). This reads the level back - actor
transforms, tags, static mesh size and material slots, collision, physics -
and diffs the two with the tolerances of `parity match`. import_shot runs it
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
    mesh_components,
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
        game = a.get("game", {})
        entry = {"location": a["location"], "rotation": a["rotation"], "scale": a["scale"]}
        if game.get("game:tags"):
            entry["tags"] = sorted(game["game:tags"])
        if "mesh" in a:
            entry["bounds_cm"] = a["mesh"].get("bounds_cm")
            entry["materials"] = sorted(instance_name(m) for m in a["mesh"]["materials"] if m)
            if game.get("game:collision", "none") != "none":
                entry["collision"] = True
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


def _read(actor, want: dict, notes: list[str], path: str) -> dict:
    """What the level holds for a prim: its actor, or the scene component UE 5.8 made it."""
    loc, rot, scale = world_transform(actor)
    got = {"location": [loc.x, loc.y, loc.z], "rotation": [rot.pitch, rot.yaw, rot.roll],
           "scale": [scale.x, scale.y, scale.z]}
    try:
        if "tags" in want:
            got["tags"] = sorted(str(t) for t in actor.get_editor_property(tags_property(actor)))
        comps = mesh_components(actor) if "bounds_cm" in want else []
        mesh = comps[0].get_editor_property("static_mesh") if comps else None
        if mesh is not None:
            box = mesh.get_bounding_box()
            got["bounds_cm"] = [[box.min.x, box.min.y, box.min.z], [box.max.x, box.max.y, box.max.z]]
            got["materials"] = sorted({m.get_name() for c in comps for m in (c.get_materials() or [])
                                       if m and not _importer_fallback(m)})
            if "collision" in want:
                got["collision"] = static_mesh_subsystem().get_simple_collision_count(mesh) > 0
        if "physics" in want:
            root = physics_body(actor)
            got["physics"] = bool(root.get_editor_property("body_instance").get_editor_property("simulate_physics"))
    except Exception as exc:  # noqa: BLE001  an API difference shouldn't hide the transform check
        notes.append(f"{path}: could not read everything ({exc})")
    return got


def observed_view(expected: dict) -> tuple[dict, list[str]]:
    """The same view read from the current level."""
    index = ActorIndex()
    actors, notes = {}, []
    for path, want in expected["actors"].items():
        actor = index.find(path)
        if actor is not None:          # a missing actor shows up in the diff
            actors[path] = _read(actor, want, notes, path)
    return {"actors": actors}, notes


def verify_stage(stage: Usd.Stage, cfg: ProjectConfig | None = None) -> list[str]:
    """Differences between the level and what stage should have given it."""
    expected = expected_view(build_manifest(stage, cfg or ProjectConfig(), include_shot=False))
    observed, notes = observed_view(expected)
    problems = diff_manifests(expected, observed) + notes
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


__all__ = ["verify_level", "verify_stage", "expected_view", "observed_view"]
