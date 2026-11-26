"""Semantic diff of two USD stages: what changed between two versions of a shot,
in terms an animator or lead understands (prims, values, keys, materials, game
data) rather than a text diff of .usda files.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

from pxr import Gf, Sdf, Usd

from .materials import _plain as _plain_value


@dataclass
class Change:
    kind: str          # added | removed | value | keys | binding | metadata
    path: str
    detail: str
    old: Any = None
    new: Any = None

    def as_dict(self):
        return {"kind": self.kind, "path": self.path, "detail": self.detail,
                "old": _jsonable(self.old), "new": _jsonable(self.new)}


def _jsonable(v):
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    return str(v)


def _close(a, b, tol: float) -> bool:
    a, b = _plain_value(a), _plain_value(b)
    if isinstance(a, float) and isinstance(b, float):
        return math.isclose(a, b, rel_tol=tol, abs_tol=tol)
    if isinstance(a, (Gf.Matrix4d, Gf.Matrix4f)) and isinstance(b, type(a)):
        return all(math.isclose(a[i][j], b[i][j], abs_tol=tol) for i in range(4) for j in range(4))
    if hasattr(a, "__len__") and hasattr(b, "__len__") and not isinstance(a, str):
        if len(a) != len(b):
            return False
        try:
            return all(_close(x, y, tol) for x, y in zip(a, b))
        except TypeError:
            return a == b
    try:
        return a == b
    except Exception:
        return str(a) == str(b)


def _short(v, limit=60) -> str:
    s = str(_plain_value(v))
    return s if len(s) <= limit else s[: limit - 3] + "..."


def diff_stages(a: Usd.Stage, b: Usd.Stage, tol: float = 1e-5) -> list[Change]:
    changes: list[Change] = []
    a_paths = {p.GetPath(): p for p in a.TraverseAll()}
    b_paths = {p.GetPath(): p for p in b.TraverseAll()}

    for path in sorted(set(b_paths) - set(a_paths)):
        if path.GetParentPath() in b_paths and path.GetParentPath() not in a_paths:
            continue  # only report the top of an added subtree
        changes.append(Change("added", str(path), f"{b_paths[path].GetTypeName() or 'prim'} added"))
    for path in sorted(set(a_paths) - set(b_paths)):
        if path.GetParentPath() in a_paths and path.GetParentPath() not in b_paths:
            continue
        changes.append(Change("removed", str(path), f"{a_paths[path].GetTypeName() or 'prim'} removed"))

    for path in sorted(set(a_paths) & set(b_paths)):
        pa, pb = a_paths[path], b_paths[path]
        if pa.GetTypeName() != pb.GetTypeName():
            changes.append(Change("metadata", str(path), "type changed", pa.GetTypeName(), pb.GetTypeName()))
        if pa.IsActive() != pb.IsActive():
            changes.append(Change("metadata", str(path), "active changed", pa.IsActive(), pb.IsActive()))
        changes += _diff_attributes(pa, pb, tol)
        changes += _diff_relationships(pa, pb)

    for key in ("upAxis", "metersPerUnit", "timeCodesPerSecond", "framesPerSecond",
                "startTimeCode", "endTimeCode"):
        va, vb = a.GetMetadata(key), b.GetMetadata(key)
        if va != vb:
            changes.append(Change("metadata", "/", f"stage {key}", va, vb))
    return changes


def _diff_attributes(pa: Usd.Prim, pb: Usd.Prim, tol: float) -> list[Change]:
    out = []
    names = {x.GetName() for x in pa.GetAuthoredAttributes()} | {x.GetName() for x in pb.GetAuthoredAttributes()}
    for name in sorted(names):
        aa, ab = pa.GetAttribute(name), pb.GetAttribute(name)
        path = str(pa.GetPath())
        ha, hb = bool(aa and aa.HasAuthoredValue()), bool(ab and ab.HasAuthoredValue())
        if ha != hb:
            kind = "added" if hb else "removed"
            out.append(Change(kind, path, f"attribute {name} {kind}",
                              _plain_value(aa.Get()) if ha else None, _plain_value(ab.Get()) if hb else None))
            continue
        if not ha:
            continue
        sa, sb = aa.GetTimeSamples(), ab.GetTimeSamples()
        if sa or sb:
            if [round(t, 4) for t in sa] != [round(t, 4) for t in sb]:
                out.append(Change("keys", path, f"{name}: {len(sa)} -> {len(sb)} keys"
                                  + (f", range {sa[0]:g}-{sa[-1]:g} -> {sb[0]:g}-{sb[-1]:g}" if sa and sb else ""),
                                  len(sa), len(sb)))
                continue
            moved = [t for t in sa if not _close(aa.Get(t), ab.Get(t), tol)]
            if moved:
                out.append(Change("keys", path, f"{name}: {len(moved)} key value(s) changed "
                                  f"(frames {moved[0]:g}-{moved[-1]:g})", len(moved), None))
            continue
        va, vb = aa.Get(), ab.Get()
        if not _close(va, vb, tol):
            out.append(Change("value", path, f"{name}: {_short(va)} -> {_short(vb)}",
                              _plain_value(va), _plain_value(vb)))
    return out


def _diff_relationships(pa: Usd.Prim, pb: Usd.Prim) -> list[Change]:
    out = []
    names = {r.GetName() for r in pa.GetAuthoredRelationships()} | {r.GetName() for r in pb.GetAuthoredRelationships()}
    for name in sorted(names):
        ra, rb = pa.GetRelationship(name), pb.GetRelationship(name)
        ta = [str(t) for t in ra.GetTargets()] if ra else []
        tb = [str(t) for t in rb.GetTargets()] if rb else []
        if ta != tb:
            kind = "binding" if name.startswith("material:binding") else "value"
            out.append(Change(kind, str(pa.GetPath()), f"{name}: {ta or 'none'} -> {tb or 'none'}", ta, tb))
    return out


def format_changes(changes: list[Change]) -> str:
    if not changes:
        return "No differences."
    symbols = {"added": "+", "removed": "-", "value": "~", "keys": "k", "binding": "m", "metadata": "*"}
    lines = [f"{symbols.get(c.kind, '?')} {c.path}  {c.detail}" for c in changes]
    counts: dict[str, int] = {}
    for c in changes:
        counts[c.kind] = counts.get(c.kind, 0) + 1
    lines.append("  ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
    return "\n".join(lines)


def changes_json(changes: list[Change]) -> str:
    return json.dumps([c.as_dict() for c in changes], indent=2)
