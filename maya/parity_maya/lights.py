"""Area light size through mayaUSD.

A Maya area light is a 2 x 2 square (-1..1) scaled by its transform, which is
the size Maya and Arnold light with. mayaUSD writes that scale as the RectLight
prim's scale and leaves width and height unauthored (1), so every USD reader
sees a light half the size; reading a RectLight, it ignores width and height,
so a 2 m panel arrives 2 cm wide. Unreal takes a rect light's size from width
and height, so Parity carries it there: from the transform's scale on export,
back onto the scale on import.
"""
from __future__ import annotations

from pxr import UsdGeom, UsdLux

from maya import cmds

AREA_LIGHT_SPAN = 2.0           # a Maya area light at scale 1 is 2 x 2 units


def _is_area_light(node: str) -> bool:
    return bool(cmds.listRelatives(node, shapes=True, type="areaLight"))


def scale_from_size(stage, node_of) -> list[str]:
    """After mayaUSDImport: each RectLight's width and height onto the scale of
    the area light it became. node_of: prim path -> Maya transform (or None).
    Returns the transforms changed."""
    changed = []
    for prim in stage.Traverse():
        if not prim.IsA(UsdLux.RectLight):
            continue
        node = node_of(str(prim.GetPath()))
        if not node or not _is_area_light(node):
            continue
        light = UsdLux.RectLight(prim)
        width, height = light.GetWidthAttr().Get(), light.GetHeightAttr().Get()
        sx, sy, sz = cmds.getAttr(f"{node}.scale")[0]
        cmds.setAttr(f"{node}.scale", sx * width / AREA_LIGHT_SPAN, sy * height / AREA_LIGHT_SPAN, sz)
        changed.append(node)
    return changed


def size_from_scale(stage, prim_of) -> tuple[list[str], list[str]]:
    """After mayaUSDExport: each area light's scale into its RectLight's width
    and height, and the prim's scale back to 1. prim_of: Maya transform ->
    prim path. Returns (prims changed, notes)."""
    changed, notes = [], []
    for shape in cmds.ls(type="areaLight", long=True) or []:
        node = cmds.listRelatives(shape, parent=True, fullPath=True)[0]
        prim = stage.GetPrimAtPath(prim_of(node))
        if not prim or not prim.IsA(UsdLux.RectLight):
            continue
        ops = [op for op in UsdGeom.Xformable(prim).GetOrderedXformOps()
               if op.GetOpType() == UsdGeom.XformOp.TypeScale]
        if any(op.GetNumTimeSamples() for op in ops):
            notes.append(f"{prim.GetPath()}: the area light's scale is animated, so its size stays in the scale, "
                         "which Unreal doesn't read as the light's size")
            continue
        sx, sy, sz = cmds.getAttr(f"{node}.scale")[0]
        light = UsdLux.RectLight(prim)
        light.CreateWidthAttr().Set(AREA_LIGHT_SPAN * abs(sx))
        light.CreateHeightAttr().Set(AREA_LIGHT_SPAN * abs(sy))
        for op in ops:
            value = op.Get()
            if value is not None:
                op.Set(type(value)(1.0, 1.0, -1.0 if sz < 0 else 1.0))
        changed.append(str(prim.GetPath()))
    return changed, notes
