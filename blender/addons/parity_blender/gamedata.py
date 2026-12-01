"""Gameplay data on Blender objects.

The fields are the Maya Game Data panel's, stored as a property group on the
object (obj.parity_game). read_game_data() returns full USD names and plain
values; parity.publish drops defaults (parity.gamedata.canonical), so Blender
and Maya write identical game:* attributes for the same tagging.

    from parity_blender import gamedata
    gamedata.set_game_data(obj, collision="box", tags=["Door.Locked"], bp_OpenAngle=95.0)
"""
from __future__ import annotations

from parity.gamedata import full_name, split_tags, suggest
from parity.schema import GAME_ATTRS, GAME_ATTRS_BY_NAME, GAME_BP_NS

from .props import game_prop_name


def read_game_data(obj) -> dict:
    """Object -> {usd attribute name: value} for parity.gamedata / parity.publish."""
    g = obj.parity_game
    out = {}
    for spec in GAME_ATTRS:
        value = getattr(g, game_prop_name(spec.name))
        out[spec.name] = split_tags(value) if spec.name == "game:tags" else value
    for o in g.bp_overrides:
        if o.name.strip():
            out[f"{GAME_BP_NS}:{o.name.strip()}"] = o.value()
    return out


def set_game_data(obj, **values) -> None:
    """set_game_data(obj, collision="box", tags=["Door.Locked"], bp_OpenAngle=95.0).
    Keys may be short (collision), full (game:collision) or bp_<Name> / game:bp:<Name>."""
    g = obj.parity_game
    for key, value in values.items():
        name = full_name(key)
        if name.startswith(GAME_BP_NS + ":"):
            prop = name[len(GAME_BP_NS) + 1:]
            item = next((o for o in g.bp_overrides if o.name == prop), None) or g.bp_overrides.add()
            item.name = prop
            item.set_value(value)
            continue
        if name not in GAME_ATTRS_BY_NAME:
            raise KeyError(f"unknown game attribute {name!r}{suggest(name)}")
        if name == "game:tags" and not isinstance(value, str):
            value = ", ".join(value)
        setattr(g, game_prop_name(name), value)


def apply_game_data(obj, data: dict) -> None:
    """USD game data (e.g. from a Maya file) -> the object's properties."""
    clear_game_data(obj)
    set_game_data(obj, **data)


def clear_game_data(obj) -> None:
    g = obj.parity_game
    for spec in GAME_ATTRS:
        default = spec.default
        setattr(g, game_prop_name(spec.name), ", ".join(default) if isinstance(default, list) else default)
    g.bp_overrides.clear()


def copy_game_data(src, targets) -> int:
    data = read_game_data(src)
    others = [t for t in targets if t is not src]
    for t in others:
        apply_game_data(t, data)
    return len(others)
