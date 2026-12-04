"""game:* USD attributes -> real Unreal game data.

Runs after Unreal's USD importer has created the mesh assets and actors.
Prims are matched by label and attach hierarchy: the importer labels actors
with prim names and mirrors the prim hierarchy. UE 5.8 spawns actors for root
prims only and makes the prims below them scene components of that actor,
named <prim>_N, so a prim can be an actor or a component.
"""
from __future__ import annotations

import re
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
        """The actor Unreal made for a prim, or else the scene component it made
        the prim into under an ancestor's actor (see the module doc)."""
        parts = [p for p in str(prim_path).split("/") if p]
        actor = self._actor(parts)
        if actor is not None:
            return actor
        for i in range(len(parts) - 1, 0, -1):
            owner = self._actor(parts[:i])
            if owner is not None:
                return _component(owner, parts)
        return None

    def _actor(self, parts: list[str]):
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


_SUFFIX = re.compile(r"_\d+$")


def _is(name: str, prim: str) -> bool:
    return name == prim or _SUFFIX.sub("", name) == prim


def _component(owner, parts: list[str]):
    """The scene component of owner standing for the prim at parts: named for
    it, with the longest run of the prim path in its attach chain."""
    best, best_score = None, 0
    for comp in owner.get_components_by_class(unreal.SceneComponent) or []:
        if not _is(comp.get_name(), parts[-1]):
            continue
        score, c = 0, comp
        for part in reversed(parts):
            if c is None or not _is(c.get_name(), part):
                break
            score, c = score + 1, c.get_attach_parent()
        if score > best_score:
            best, best_score = comp, score
    return best


def is_component(target) -> bool:
    return isinstance(target, unreal.ActorComponent)


def label(target) -> str:
    return f"{target.get_owner().get_actor_label()}.{target.get_name()}" if is_component(target) else \
        str(target.get_actor_label())


def world_transform(target):
    """(location, rotation, scale) of an actor or a scene component."""
    if is_component(target):
        return target.get_world_location(), target.get_world_rotation(), target.get_world_scale()
    return target.get_actor_location(), target.get_actor_rotation(), target.get_actor_scale3d()


def tags_property(target) -> str:
    return "component_tags" if is_component(target) else "tags"


def mesh_components(target) -> list:
    """The static mesh components an actor (and the actors attached to it) or a
    scene component (and the components below it) draws with."""
    if not is_component(target):
        return _mesh_components(target)
    below = list(target.get_children_components(True) or []) if isinstance(target, unreal.SceneComponent) else []
    return [c for c in [target, *below] if isinstance(c, unreal.StaticMeshComponent)]


def physics_body(target):
    return target if is_component(target) else target.get_editor_property("root_component")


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
        warn(f"Blueprint {path} not found; keeping {label(actor)} as a mesh actor")
        return actor
    loc, rot, scale = world_transform(actor)
    bp = actor_subsystem().spawn_actor_from_class(cls, loc, rot)
    bp.set_actor_scale3d(scale)
    if is_component(actor):            # it replaces the component: attached where it was, the component hidden
        bp.set_actor_label(_SUFFIX.sub("", actor.get_name()))
        bp.attach_to_actor(actor.get_owner(), "", unreal.AttachmentRule.KEEP_WORLD, unreal.AttachmentRule.KEEP_WORLD,
                           unreal.AttachmentRule.KEEP_WORLD, False)
        for comp in mesh_components(actor):
            comp.set_visibility(False, True)
            comp.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
        _blueprint_overrides(bp, path, data)
        return bp
    bp.set_actor_label(str(actor.get_actor_label()))
    parent = actor.get_attach_parent_actor()
    if parent:
        bp.attach_to_actor(parent, "", unreal.AttachmentRule.KEEP_WORLD, unreal.AttachmentRule.KEEP_WORLD,
                           unreal.AttachmentRule.KEEP_WORLD, False)
    _blueprint_overrides(bp, path, data)
    for a in reversed(_descendant_actors(actor)):  # the Blueprint owns its own visuals
        actor_subsystem().destroy_actor(a)
    return bp


def _blueprint_overrides(bp, path: str, data: dict) -> None:
    for prop, value in blueprint_overrides(data).items():
        try:
            bp.set_editor_property(prop, value)
        except Exception as exc:  # noqa: BLE001
            warn(f"{path}: can't set {prop} = {value!r} ({exc}); is the variable Instance Editable?")


def _spawn_point(actor, kind: str):
    loc, rot, _ = world_transform(actor)
    cls = unreal.PlayerStart if kind == "player" else unreal.TargetPoint
    sp = actor_subsystem().spawn_actor_from_class(cls, loc, rot)
    sp.set_actor_label(f"{_SUFFIX.sub('', actor.get_name()) if is_component(actor) else label(actor)}_{kind}")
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
        for comp in mesh_components(actor):
            mesh = comp.get_editor_property("static_mesh")
            if mesh and mesh.get_path_name() not in done_meshes and any(
                    k in data for k in ("game:collision", "game:nanite", "game:lodGroup")):
                _apply_mesh_settings(mesh, data)
                done_meshes.add(mesh.get_path_name())
                stats["meshes"] += 1
            if "game:castShadow" in data:
                comp.set_editor_property("cast_shadow", bool(data["game:castShadow"]))
        root = physics_body(actor)
        if data.get("game:simulatePhysics") and isinstance(root, unreal.PrimitiveComponent):
            root.set_simulate_physics(True)
            if data.get("game:mass"):
                root.set_mass_override_in_kg(unreal.Name("None"), float(data["game:mass"]), True)
        if data.get("game:tags"):
            actor.set_editor_property(tags_property(actor), [unreal.Name(t) for t in data["game:tags"]])
            stats["tagged"] += 1
        if data.get("game:spawnPoint", "none") != "none":
            _spawn_point(actor, data["game:spawnPoint"])
            stats["spawn_points"] += 1
        if data.get("game:blueprint"):
            tags = actor.get_editor_property(tags_property(actor))
            bp = _spawn_blueprint(actor, data)
            bp.set_editor_property(tags_property(bp), tags)
            stats["blueprints"] += 1
    log(f"game data applied: {dict(stats)}")
    return dict(stats)


__all__ = ["apply_game_data", "ActorIndex", "is_component", "label", "mesh_components", "physics_body",
           "tags_property", "world_transform", "UsdGeom"]
