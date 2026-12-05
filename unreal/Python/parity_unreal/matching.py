"""Which actor or component Unreal's USD importer made for each prim: the rules,
with no Unreal calls (gameplay.ActorIndex reads the level and applies them).

UE 5.8 spawns an actor for each root prim, attached under an actor named after
the file (its root component is DefaultSceneRoot), and turns the prims below a
root into scene components of that actor. It names them after the prim, but
not reliably: FName reads a trailing _<number> (no leading zero) as an
instance number, so the prims Mesh_0_100 ... Mesh_0_124 come out as
Mesh_0_0 ... Mesh_0_24 in creation order, Node_0 as Node_1, Mesh_0 as Mesh_1.
A name is therefore only a hint. What decides, in order:

  1. the kind: a mesh prim is a static mesh component, a skeleton a skeletal
     mesh component, a light a light component...
  2. for a mesh, the mesh asset's own record of the prims it was made from
     (UsdMeshAssetUserData.prim_paths, exact; shared by identical prims)
  3. the name (exact, <prim>_N, or a renumbered FName)
  4. where it is: among the candidates still left, prims and components are
     paired one to one, nearest first. Identical meshes that traded places
     still leave an identical mesh at every place the file has one.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

_NUMBERED = re.compile(r"^(.*)_(0|[1-9]\d*)$")    # what FName takes for an instance number


def name_score(name: str, prim: str) -> int:
    """3: the prim's name; 2: the name with Unreal's _N suffix; 1: a
    renumbered FName (same base, another number); 0: not this prim."""
    if name == prim:
        return 3
    if name.startswith(prim + "_") and name[len(prim) + 1:].isdigit():
        return 2
    a, b = _NUMBERED.match(prim), _NUMBERED.match(name)
    if a and b and a.group(1) == b.group(1):
        return 1
    return 0


@dataclass
class Candidate:
    """An actor or a scene component, as read from the level."""
    key: object                          # the Unreal object (or anything hashable in tests)
    name: str                            # actor label or component name
    kind: str                            # "static", "skeletal", "light", "camera", "scene"
    location: tuple[float, float, float] = (0.0, 0.0, 0.0)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    source_prims: frozenset[str] = field(default_factory=frozenset)   # from the mesh asset's user data


@dataclass
class Wanted:
    """A prim, as the file has it (Unreal's units: the manifest's view)."""
    path: str
    kind: str | None                     # None: any kind (a lookup without the stage)
    location: tuple[float, float, float] | None = None
    scale: tuple[float, float, float] | None = None

    @property
    def name(self) -> str:
        return self.path.rstrip("/").rsplit("/", 1)[-1]


def compatible(want: Wanted, cand: Candidate) -> bool:
    """An actor counts as the kind of its root component (a root mesh prim's
    actor is a static mesh actor; a group's, a scene component)."""
    return want.kind is None or want.kind == cand.kind


def _distance(want: Wanted, cand: Candidate) -> float:
    if want.location is None:
        return 0.0
    d = math.dist(want.location, cand.location)
    if want.scale is not None:
        d += 100.0 * math.dist(want.scale, cand.scale)      # co-located candidates differ in size
    return d


def assign(wanted: list[Wanted], candidates: list[Candidate]) -> dict[str, object]:
    """prim path -> candidate key, one to one, by the rules in the module doc."""
    pairs = []
    for w in wanted:
        named = [(name_score(c.name, w.name), c) for c in candidates if compatible(w, c)]
        named = [(s, c) for s, c in named if s > 0 or w.path in c.source_prims]
        recorded = [(s, c) for s, c in named if w.path in c.source_prims]
        if recorded:                     # the asset says which mesh it is
            named = recorded
        for score, c in named:
            pairs.append((_distance(w, c), -score, len(pairs), w.path, c))
    pairs.sort(key=lambda p: p[:3])
    out, taken = {}, set()
    for _, _, _, path, cand in pairs:
        if path in out or id(cand) in taken:
            continue
        out[path] = cand.key
        taken.add(id(cand))
    return out


__all__ = ["Candidate", "Wanted", "assign", "compatible", "name_score"]
