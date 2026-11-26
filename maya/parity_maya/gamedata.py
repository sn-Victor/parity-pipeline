"""Gameplay data on Maya transforms.

Maya attribute names can't contain ':', so game:collision is stored as
`game_collision` and game:bp:OpenAngle as `game_bp_OpenAngle`. Token values
use enum attributes so artists pick from a list; tags are a comma-separated
string. The exporter converts these to typed USD attributes (parity.schema).
"""
from __future__ import annotations

from maya import cmds
from pxr import Sdf

from parity.schema import GAME_ATTRS, TOKEN_CHOICES  # noqa: F401
from parity.schema import COLLISION_TYPES, LOD_GROUPS, SPAWN_TYPES

ENUMS = {"game:collision": COLLISION_TYPES, "game:lodGroup": LOD_GROUPS, "game:spawnPoint": SPAWN_TYPES}


def maya_name(usd_name: str) -> str:
    return usd_name.replace(":", "_")


def usd_name(maya_attr: str) -> str:
    if maya_attr.startswith("game_bp_"):
        return "game:bp:" + maya_attr[len("game_bp_"):]
    return "game:" + maya_attr[len("game_"):]


def _add(node: str, spec) -> str:
    attr = maya_name(spec.name)
    if cmds.attributeQuery(attr, node=node, exists=True):
        return attr
    if spec.name in ENUMS:
        cmds.addAttr(node, longName=attr, attributeType="enum", enumName=":".join(ENUMS[spec.name]))
    elif spec.type == Sdf.ValueTypeNames.Bool:
        cmds.addAttr(node, longName=attr, attributeType="bool", defaultValue=spec.default)
    elif spec.type == Sdf.ValueTypeNames.Float:
        cmds.addAttr(node, longName=attr, attributeType="float", defaultValue=spec.default)
    else:  # string, string[]
        cmds.addAttr(node, longName=attr, dataType="string")
    return attr


def set_game_data(nodes, **values) -> None:
    """set_game_data(sel, collision="box", tags=["Door.Locked"], bp_OpenAngle=95.0)"""
    by_name = {s.name: s for s in GAME_ATTRS}
    for node in nodes:
        for key, value in values.items():
            name = "game:" + key.replace("bp_", "bp:", 1) if not key.startswith("game") else key
            spec = by_name.get(name)
            if spec is None:
                if not name.startswith("game:bp:"):
                    raise KeyError(f"unknown game attribute {name}")
                attr = maya_name(name)
                if not cmds.attributeQuery(attr, node=node, exists=True):
                    if isinstance(value, bool):
                        cmds.addAttr(node, longName=attr, attributeType="bool")
                    elif isinstance(value, (int, float)):
                        cmds.addAttr(node, longName=attr, attributeType="float")
                    else:
                        cmds.addAttr(node, longName=attr, dataType="string")
                if isinstance(value, str):
                    cmds.setAttr(f"{node}.{attr}", value, type="string")
                else:
                    cmds.setAttr(f"{node}.{attr}", value)
                continue
            attr = _add(node, spec)
            if name in ENUMS:
                cmds.setAttr(f"{node}.{attr}", ENUMS[name].index(value))
            elif isinstance(value, (list, tuple)):
                cmds.setAttr(f"{node}.{attr}", ",".join(value), type="string")
            elif isinstance(value, str):
                cmds.setAttr(f"{node}.{attr}", value, type="string")
            else:
                cmds.setAttr(f"{node}.{attr}", value)


def read_game_data(node: str) -> dict:
    """Maya attributes -> {usd attribute name: value} ready for parity.gamedata."""
    by_name = {s.name: s for s in GAME_ATTRS}
    out = {}
    for attr in cmds.listAttr(node, userDefined=True) or []:
        if not attr.startswith("game_"):
            continue
        name = usd_name(attr)
        value = cmds.getAttr(f"{node}.{attr}")
        if name in ENUMS:
            value = ENUMS[name][int(value)]
        elif name == "game:tags":
            value = [t.strip() for t in (value or "").split(",") if t.strip()]
        elif name in by_name and by_name[name].type == Sdf.ValueTypeNames.String:
            value = value or ""
        out[name] = value
    return out


def clear_game_data(nodes) -> None:
    for node in nodes:
        for attr in cmds.listAttr(node, userDefined=True) or []:
            if attr.startswith("game_"):
                cmds.deleteAttr(f"{node}.{attr}")
