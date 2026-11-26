"""game:* USD attributes -> real Unreal game data.

Runs after Unreal's USD importer has created the mesh assets and actors.
Actors are matched to prims by label and attach hierarchy (the importer
labels actors with prim names and mirrors the prim hierarchy).
"""
from __future__ import annotations

from collections import defaultdict

import unreal
from pxr import Usd, UsdGeom

from parity.gamedata import blueprint_overrides, read_game_data

from .compat import EAL, actor_subsystem, log, set_props, static_mesh_subsystem, warn

COLLISION_SHAPES = {"box": "BOX", "sphere": "SPHERE", "capsule": "CAPSULE"}


class ActorIndex:
    def __init__(self):
        self.by_label = defaultdict(list)
        for actor in actor_subsystem().get_all_level_actors():
            self.by_label[str(actor.get_actor_label())].append(actor)

    @staticmethod
    def _chain(actor) -> list[str]:
        chain = []
        while actor is not None:
            chain.append(str(actor.get_actor_label()))
            actor = actor.get_attach_parent_actor()
        return chain[::-1]

    def find(self, prim_path) -> object | None:
        parts = [p for p in str(prim_path).split("/") if p]
        candidates = self.by_label.get(parts[-1], [])
        if len(candidates) <= 1:
            return candidates[0] if candidates else None
        best, best_score = None, -1
        for actor in candidates:  # longest matching suffix of the prim path wins
            chain = self._chain(actor)
            score = 0
            for a, b in zip(reversed(chain), reversed(parts)):
                if a != b:
                    break
                score += 1
            if score > best_score:
                best, best_score = actor, score
        return best


def _descendant_actors(actor) -> list:
    out = [actor]
    for child in actor.get_attached_actors() or []:
        out += _descendant_actors(child)
    return out


def _mesh_components(actor) -> list:
    comps = []
    for a in _descendant_actors(actor):
        comps += list(a.get_components_by_class(unreal.StaticMeshComponent) or [])
    return comps


def _apply_mesh_settings(mesh, data: dict) -> None:
    sms = static_mesh_subsystem()
    collision = data.get("game:collision")
    if collision and collision != "none":
        sms.remove_collisions(mesh)
        if collision in COLLISION_SHAPES:
            sms.add_simple_collisions(mesh, getattr(unreal.ScriptingCollisionShapeType, COLLISION_SHAPES[collision]))
        elif collision == "convex":
            sms.set_convex_decomposition_collisions(mesh, 4, 16, 100000)
        elif collision == "complex":
            body = mesh.get_editor_property("body_setup")
            set_props(body, collision_trace_flag=unreal.CollisionTraceFlag.CTF_USE_COMPLEX_AS_SIMPLE)
    if "game:nanite" in data:
        settings = mesh.get_editor_property("nanite_settings")
        set_props(settings, enabled=bool(data["game:nanite"]))
        set_props(mesh, nanite_settings=settings)
    if data.get("game:lodGroup") and data["game:lodGroup"] != "None":
        set_props(mesh, lod_group=data["game:lodGroup"])
    EAL.save_loaded_asset(mesh)


def _spawn_blueprint(actor, data: dict):
    path = data["game:blueprint"]
    cls = EAL.load_blueprint_class(path)
    if cls is None:
        warn(f"Blueprint {path} not found; keeping {actor.get_actor_label()} as a mesh actor")
        return actor
    xf = actor.get_actor_transform()
    bp = actor_subsystem().spawn_actor_from_class(cls, xf.translation, xf.rotation.rotator())
    bp.set_actor_scale3d(xf.scale3d)
    bp.set_actor_label(str(actor.get_actor_label()))
    parent = actor.get_attach_parent_actor()
    if parent:
        bp.attach_to_actor(parent, "", unreal.AttachmentRule.KEEP_WORLD, unreal.AttachmentRule.KEEP_WORLD,
                           unreal.AttachmentRule.KEEP_WORLD, False)
    for prop, value in blueprint_overrides(data).items():
        try:
            bp.set_editor_property(prop, value)
        except Exception as exc:  # noqa: BLE001
            warn(f"{path}: can't set {prop} = {value!r} ({exc}); is the variable Instance Editable?")
    for a in reversed(_descendant_actors(actor)):  # the Blueprint owns its own visuals
        actor_subsystem().destroy_actor(a)
    return bp


def _spawn_point(actor, kind: str):
    xf = actor.get_actor_transform()
    cls = unreal.PlayerStart if kind == "player" else unreal.TargetPoint
    sp = actor_subsystem().spawn_actor_from_class(cls, xf.translation, xf.rotation.rotator())
    sp.set_actor_label(f"{actor.get_actor_label()}_{kind}")
    sp.set_editor_property("tags", [unreal.Name(f"Spawn.{kind}")])
    return sp


def apply_game_data(stage: Usd.Stage) -> dict:
    index = ActorIndex()
    done_meshes = set()
    stats = defaultdict(int)
    for prim in stage.Traverse():
        data = read_game_data(prim)
        if not data:
            continue
        actor = index.find(prim.GetPath())
        if actor is None:
            warn(f"no actor for {prim.GetPath()} (was it collapsed by the importer?)")
            stats["unmatched"] += 1
            continue
        for comp in _mesh_components(actor):
            mesh = comp.get_editor_property("static_mesh")
            if mesh and mesh.get_path_name() not in done_meshes and any(
                    k in data for k in ("game:collision", "game:nanite", "game:lodGroup")):
                _apply_mesh_settings(mesh, data)
                done_meshes.add(mesh.get_path_name())
                stats["meshes"] += 1
            if "game:castShadow" in data:
                comp.set_editor_property("cast_shadow", bool(data["game:castShadow"]))
        root = actor.get_editor_property("root_component")
        if data.get("game:simulatePhysics") and isinstance(root, unreal.PrimitiveComponent):
            root.set_simulate_physics(True)
            if data.get("game:mass"):
                root.set_mass_override_in_kg(unreal.Name("None"), float(data["game:mass"]), True)
        if data.get("game:tags"):
            actor.set_editor_property("tags", [unreal.Name(t) for t in data["game:tags"]])
            stats["tagged"] += 1
        if data.get("game:spawnPoint", "none") != "none":
            _spawn_point(actor, data["game:spawnPoint"])
            stats["spawn_points"] += 1
        if data.get("game:blueprint"):
            tags = actor.get_editor_property("tags")
            bp = _spawn_blueprint(actor, data)
            bp.set_editor_property("tags", tags)
            stats["blueprints"] += 1
    log(f"game data applied: {dict(stats)}")
    return dict(stats)


__all__ = ["apply_game_data", "ActorIndex", "UsdGeom"]
