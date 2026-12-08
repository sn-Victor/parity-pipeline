"""game:* USD attributes -> real Unreal game data.

Runs after Unreal's USD importer has created the mesh assets and actors. UE 5.8
spawns actors for root prims only and makes the prims below them scene
components of that actor, so a prim can be an actor or a component; which one
Unreal made for each prim is worked out by ActorIndex (rules in .matching).
"""
from __future__ import annotations

import re
from collections import defaultdict

import unreal
from pxr import Usd, UsdGeom, UsdLux, UsdSkel

from parity.cameras import is_aimed, stage_units
from parity.convert import usd_matrix_to_ue
from parity.gamedata import blueprint_overrides, read_game_data
from parity.manifest import sample_time, skinning_skeleton
from parity.materials import in_shading_network

from .compat import EAL, actor_subsystem, log, set_props, static_mesh_subsystem, warn
from .matching import Candidate, Wanted, assign

COLLISION_SHAPES = {"box": "BOX", "sphere": "SPHERE", "capsule": "CAPSULE"}
CONTAINER_ROOT = "DefaultSceneRoot"     # the root component of the actor UE 5.8 names after the file
HELPER_COMPONENTS = ("CameraProxyMeshComponent", "DrawFrustumComponent", "BillboardComponent", "ArrowComponent")


def prim_kind(prim: Usd.Prim) -> str | None:
    """What Unreal makes of a prim: the kinds of .matching ("skinned" meshes are
    drawn by their skeleton's component and get none of their own)."""
    if prim.IsA(UsdGeom.Mesh):
        return "skinned" if skinning_skeleton(prim) else "static"
    if prim.IsA(UsdSkel.Skeleton):
        return "skeletal"
    if prim.IsA(UsdGeom.Camera):
        return "camera"
    if prim.HasAPI(UsdLux.LightAPI):
        return "light"
    if prim.IsA(UsdGeom.Xformable) and not in_shading_network(prim):
        return "scene"
    return None


def component_kind(comp) -> str | None:
    if type(comp).__name__ in HELPER_COMPONENTS:
        return None
    if isinstance(comp, unreal.SkeletalMeshComponent):
        return "skeletal"
    if isinstance(comp, unreal.StaticMeshComponent):
        return "static"
    if isinstance(comp, unreal.LightComponentBase):    # sky lights too: they are no LightComponent
        return "light"
    if isinstance(comp, unreal.CameraComponent):
        return "camera"
    return "scene"


def is_container(actor) -> bool:
    """The actor UE 5.8 puts the import under, named after the file; it stands for no prim."""
    root = actor.get_editor_property("root_component")
    return (type(actor).__name__ == "Actor" and actor.get_attach_parent_actor() is None
            and root is not None and root.get_name() == CONTAINER_ROOT)


_SOURCE_PRIMS: dict[str, frozenset[str]] = {}


def source_prims(mesh) -> frozenset[str]:
    """The prims a mesh asset was made from, as the USD importer recorded them."""
    if mesh is None:
        return frozenset()
    key = mesh.get_path_name()
    if key not in _SOURCE_PRIMS:
        paths = set()
        try:
            for data in mesh.get_editor_property("asset_user_data") or []:
                if data is not None and hasattr(data, "get_editor_property"):
                    try:
                        paths.update(str(p) for p in data.get_editor_property("prim_paths") or [])
                    except Exception:  # noqa: BLE001, S112  user data of another kind
                        continue
        except Exception:  # noqa: BLE001, S110  no user data on this asset type
            pass
        _SOURCE_PRIMS[key] = frozenset(paths)
    return _SOURCE_PRIMS[key]


def drawn_mesh(comp):
    """The static or skeletal mesh asset a component draws, if any."""
    if isinstance(comp, unreal.SkeletalMeshComponent):
        for prop in ("skeletal_mesh_asset", "skeletal_mesh"):
            try:
                return comp.get_editor_property(prop)
            except Exception:  # noqa: BLE001, S112  renamed in 5.1
                continue
        return None
    if isinstance(comp, unreal.StaticMeshComponent):
        return comp.get_editor_property("static_mesh")
    return None


def _candidate(key, name: str, kind: str, transform_of) -> Candidate:
    loc, _, scale = world_transform(transform_of)
    mesh = drawn_mesh(transform_of) if is_component(transform_of) else None
    return Candidate(key, name, kind, (loc.x, loc.y, loc.z), (scale.x, scale.y, scale.z), source_prims(mesh))


def level_candidates() -> list[Candidate]:
    """Every actor and scene component that can stand for a prim."""
    out = []
    for actor in actor_subsystem().get_all_level_actors():
        if is_container(actor) or str(actor.get_actor_label()).startswith("Parity_"):
            continue
        root = actor.get_editor_property("root_component")
        if isinstance(actor, unreal.CameraActor):
            out.append(Candidate(actor, str(actor.get_actor_label()), "camera",
                                 *[(v.x, v.y, v.z) for v in (actor.get_actor_location(), actor.get_actor_scale3d())]))
            continue                       # its camera and helper components are part of it
        kind = component_kind(root) if root is not None else None
        if kind is None:
            continue
        out.append(_candidate(actor, str(actor.get_actor_label()), kind, root))
        for comp in actor.get_components_by_class(unreal.SceneComponent) or []:
            if comp == root:
                continue
            ckind = component_kind(comp)
            if ckind is not None:
                out.append(_candidate(comp, comp.get_name(), ckind, comp))
    return out


def wanted_prims(stage: Usd.Stage) -> list[Wanted]:
    """Every prim Unreal makes an actor or component for, where the file puts it."""
    up, mpu = stage_units(stage)
    cache = UsdGeom.XformCache(sample_time(stage))
    out = []
    for prim in stage.Traverse():
        kind = prim_kind(prim)
        if kind is None or kind == "skinned":
            continue
        xf = usd_matrix_to_ue(cache.GetLocalToWorldTransform(prim), up, mpu, camera=is_aimed(prim))
        out.append(Wanted(str(prim.GetPath()), kind, tuple(xf.location), tuple(xf.scale)))
    return out


class ActorIndex:
    """prim path -> the actor or component Unreal made for it. Given the stage,
    every prim is placed at once (one to one, see .matching); without it each
    lookup goes by name and kind alone."""

    def __init__(self, stage: Usd.Stage | None = None):
        self.stage = stage
        self.candidates = level_candidates()
        self.by_path = assign(wanted_prims(stage), self.candidates) if stage is not None else {}

    def find(self, prim_path) -> object | None:
        path = str(prim_path)
        if self.stage is not None:
            prim = self.stage.GetPrimAtPath(path)
            if prim and prim_kind(prim) == "skinned":
                return None                # drawn by its skeleton: see render_target
            return self.by_path.get(path)
        if path not in self.by_path:
            self.by_path.update(assign([Wanted(path, None)], self.candidates))
        return self.by_path.get(path)

    def render_target(self, prim: Usd.Prim):
        """The component that draws a mesh prim: its own, or for a skinned mesh
        its skeleton's skeletal mesh component."""
        skeleton = skinning_skeleton(prim) if prim.IsA(UsdGeom.Mesh) else None
        target = self.find(skeleton.GetPath() if skeleton else prim.GetPath())
        if target is not None and not is_component(target):
            target = target.get_editor_property("root_component")
        return target if isinstance(target, (unreal.StaticMeshComponent, unreal.SkeletalMeshComponent)) else None


_SUFFIX = re.compile(r"_\d+$")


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
    index = ActorIndex(stage)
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
