"""Read and write gameplay data (game:* attributes) on USD prims."""
from __future__ import annotations

import difflib
from typing import Any

from pxr import Sdf, Usd, Vt

from .schema import GAME_ATTRS, GAME_ATTRS_BY_NAME, GAME_BP_NS, GAME_NS


def _plain(v: Any) -> Any:
    if isinstance(v, Vt.StringArray) or (hasattr(v, "__len__") and type(v).__name__.endswith("Array")):
        return list(v)
    return v


def game_attributes(prim: Usd.Prim) -> list[Usd.Attribute]:
    return [a for a in prim.GetAttributes()
            if a.GetName().startswith(GAME_NS + ":") and a.HasAuthoredValue()]


def read_game_data(prim: Usd.Prim, time=Usd.TimeCode.Default()) -> dict[str, Any]:
    """All authored game:* values, including game:bp:* overrides, keyed by full name."""
    return {a.GetName(): _plain(a.Get(time)) for a in game_attributes(prim)}


def blueprint_overrides(data: dict[str, Any]) -> dict[str, Any]:
    prefix = GAME_BP_NS + ":"
    return {k[len(prefix):]: v for k, v in data.items() if k.startswith(prefix)}


def write_game_data(prim: Usd.Prim, values: dict[str, Any]) -> None:
    """Author game data. Known keys use their schema type; game:bp:* keys infer
    the type from the Python value."""
    for name, value in values.items():
        if not name.startswith(GAME_NS + ":"):
            name = f"{GAME_NS}:{name}"
        spec = GAME_ATTRS_BY_NAME.get(name)
        if spec is not None:
            type_name = spec.type
        elif name.startswith(GAME_BP_NS + ":"):
            type_name = _infer_type(value)
        else:
            raise KeyError(f"unknown game attribute {name!r}{suggest(name)}")
        prim.CreateAttribute(name, type_name, custom=True).Set(value)


def _infer_type(value: Any):
    if isinstance(value, bool):
        return Sdf.ValueTypeNames.Bool
    if isinstance(value, int):
        return Sdf.ValueTypeNames.Int
    if isinstance(value, float):
        return Sdf.ValueTypeNames.Float
    if isinstance(value, str):
        return Sdf.ValueTypeNames.String
    if isinstance(value, (list, tuple)) and len(value) == 3 and all(isinstance(v, (int, float)) for v in value):
        return Sdf.ValueTypeNames.Float3
    raise TypeError(f"can't store {type(value).__name__} as a Blueprint override")


def suggest(name: str) -> str:
    match = difflib.get_close_matches(name, list(GAME_ATTRS_BY_NAME), n=1, cutoff=0.6)
    return f" (did you mean {match[0]!r}?)" if match else ""


def check_value(name: str, value: Any) -> str | None:
    """Return an error message if value is invalid for a known game attribute."""
    spec = GAME_ATTRS_BY_NAME.get(name)
    if spec is None or spec.check is None:
        return None
    if spec.name == "game:mass" and value == 0:
        return None  # 0 means "let Unreal compute it"
    return spec.check(value)


__all__ = ["GAME_ATTRS", "read_game_data", "write_game_data", "blueprint_overrides",
           "check_value", "suggest", "game_attributes"]
