"""Read and write gameplay data (game:* attributes) on USD prims."""
from __future__ import annotations

import difflib
from typing import Any

from pxr import Sdf, Usd, Vt

from .schema import GAME_ATTRS, GAME_ATTRS_BY_NAME, GAME_BP_NS, GAME_NS, GAME_TOKEN_CHOICES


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


def full_name(key: str) -> str:
    """The USD attribute name for a key the DCC panels accept: short
    ("collision"), full ("game:collision"), or a Blueprint override
    ("bp_OpenAngle" / "game:bp:OpenAngle")."""
    if key.startswith(GAME_NS + ":"):
        return key
    if key.startswith("bp_"):
        return f"{GAME_BP_NS}:{key[3:]}"
    return f"{GAME_NS}:{key}"


def split_tags(text: str | None) -> list[str]:
    """'Interactable, Door.Locked' -> ['Interactable', 'Door.Locked'] (how the panels edit game:tags)."""
    return [t.strip() for t in (text or "").split(",") if t.strip()]


def from_dcc_properties(props: dict[str, Any]) -> dict[str, Any]:
    """Game data from the custom properties other tools carry: Maya-style
    game_<attr> / game_bp_<Name> attributes (parity_maya writes these, and they
    survive FBX export), also under USD's userProperties: namespace, and plain
    game:* names. Menu values stored as their index become the token. Other
    keys are ignored."""
    out: dict[str, Any] = {}
    for key, value in props.items():
        name = key[len("userProperties:"):] if key.startswith("userProperties:") else key
        if name.startswith("game_bp_"):
            name = f"{GAME_BP_NS}:{name[len('game_bp_'):]}"
        elif name.startswith("game_"):
            name = f"{GAME_NS}:{name[len('game_'):]}"
        elif not name.startswith(GAME_NS + ":"):
            continue
        choices = GAME_TOKEN_CHOICES.get(name)
        if choices and isinstance(value, (int, float)) and not isinstance(value, bool) \
                and 0 <= int(value) < len(choices):
            value = choices[int(value)]
        out[name] = _plain(value)
    return out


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


def canonical(values: dict[str, Any]) -> dict[str, Any]:
    """The DCC-neutral form of an object's game data: full attribute names,
    plain Python values, and schema attributes left at their default dropped.

    "Unset" and "default" mean the same thing on the Unreal side (collision
    none, mass 0 = auto, no tags...), so dropping defaults makes two DCCs that
    expose the same panel differently (Maya writes every field it shows,
    Blender only what changed) produce identical USD. Blueprint overrides are
    always kept: their defaults live in the Blueprint, not here."""
    out = {}
    for key, value in values.items():
        name = full_name(key)
        value = _plain(value)
        spec = GAME_ATTRS_BY_NAME.get(name)
        if spec is not None:
            default = spec.default
            if isinstance(default, bool):
                value = bool(value)
            elif isinstance(default, float):
                value = float(value)
            elif isinstance(default, list):
                value = split_tags(value) if isinstance(value, str) else [str(v) for v in value]
            if value == default:
                continue
        out[name] = value
    return out


def check_value(name: str, value: Any) -> str | None:
    """Return an error message if value is invalid for a known game attribute."""
    spec = GAME_ATTRS_BY_NAME.get(name)
    if spec is None or spec.check is None:
        return None
    if spec.name == "game:mass" and value == 0:
        return None  # 0 means "let Unreal compute it"
    return spec.check(value)


__all__ = ["GAME_ATTRS", "read_game_data", "write_game_data", "blueprint_overrides",
           "check_value", "suggest", "game_attributes", "canonical", "full_name", "split_tags",
           "from_dcc_properties"]
