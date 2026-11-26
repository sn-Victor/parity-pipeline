"""The shared lighting rig in Maya.

A directional light tagged `paritySun` is the sun. Extra attributes on it hold
the hemisphere ambient and exposure. Every Parity shader gets these values
pushed into its rig uniforms, live, via a scriptJob, and the exporter writes
the same values to USD (parity.lighting), which Unreal reads into
MPC_ParityLighting and its directional light.
"""
from __future__ import annotations

from maya import cmds

from parity.schema import LightingRig

SUN_TAG = "paritySun"
_JOBS: list[int] = []


def create_rig(name: str = "parity_sun") -> str:
    shape = cmds.directionalLight(name=name, intensity=3.2, rgb=(1.0, 0.96, 0.9))
    xform = cmds.listRelatives(shape, parent=True)[0]
    cmds.setAttr(f"{xform}.rotate", -48.0, 42.0, 0.0)
    for attr, kind, default in ((SUN_TAG, "bool", True),):
        cmds.addAttr(shape, longName=attr, attributeType=kind, defaultValue=default)
    for attr, default in (("paritySkyColor", (0.35, 0.45, 0.65)), ("parityGroundColor", (0.15, 0.13, 0.12))):
        cmds.addAttr(shape, longName=attr, usedAsColor=True, attributeType="float3")
        for c in "RGB":
            cmds.addAttr(shape, longName=f"{attr}{c}", attributeType="float", parent=attr)
        cmds.setAttr(f"{shape}.{attr}", *default, type="float3")
    cmds.addAttr(shape, longName="parityExposure", attributeType="float", defaultValue=-1.0)
    install_sync()
    sync()
    return shape


def find_sun() -> str | None:
    for shape in cmds.ls(type="directionalLight") or []:
        if cmds.attributeQuery(SUN_TAG, node=shape, exists=True) and cmds.getAttr(f"{shape}.{SUN_TAG}"):
            return shape
    return None


def read_rig() -> LightingRig:
    """Rig values in Maya world space (Y-up, same as the exported USD)."""
    rig = LightingRig()
    shape = find_sun()
    if not shape:
        return rig
    xform = cmds.listRelatives(shape, parent=True, fullPath=True)[0]
    m = cmds.xform(xform, query=True, matrix=True, worldSpace=True)
    z = (m[8], m[9], m[10])                      # local +Z points at the light
    n = sum(c * c for c in z) ** 0.5
    rig.sun_direction = tuple(c / n for c in z)
    rig.sun_color = tuple(cmds.getAttr(f"{shape}.color")[0])
    rig.sun_intensity = float(cmds.getAttr(f"{shape}.intensity"))
    if cmds.attributeQuery("paritySkyColor", node=shape, exists=True):
        rig.sky_color = tuple(cmds.getAttr(f"{shape}.paritySkyColor")[0])
        rig.ground_color = tuple(cmds.getAttr(f"{shape}.parityGroundColor")[0])
        rig.exposure = float(cmds.getAttr(f"{shape}.parityExposure"))
    return rig


def push_rig_to(node: str, rig: LightingRig | None = None) -> None:
    rig = rig or read_rig()
    cmds.setAttr(f"{node}.sunDirection", *rig.sun_direction, type="double3")
    cmds.setAttr(f"{node}.sunColor", *rig.sun_color, type="double3")
    cmds.setAttr(f"{node}.sunIntensity", rig.sun_intensity)
    cmds.setAttr(f"{node}.skyColor", *rig.sky_color, type="double3")
    cmds.setAttr(f"{node}.groundColor", *rig.ground_color, type="double3")
    cmds.setAttr(f"{node}.exposure", rig.exposure)
    up = cmds.upAxis(query=True, axis=True)
    cmds.setAttr(f"{node}.worldUp", 0.0, 1.0 if up == "y" else 0.0, 1.0 if up == "z" else 0.0, type="double3")


def sync(*_args) -> None:
    from .shader import all_materials
    rig = read_rig()
    for node in all_materials():
        push_rig_to(node, rig)


def install_sync() -> None:
    """Re-push the rig whenever the sun moves or its attributes change."""
    remove_sync()
    shape = find_sun()
    if not shape:
        return
    xform = cmds.listRelatives(shape, parent=True)[0]
    for node, attrs in ((xform, ("rotate",)),
                        (shape, ("intensity", "color", "paritySkyColor", "parityGroundColor", "parityExposure"))):
        for attr in attrs:
            _JOBS.append(cmds.scriptJob(attributeChange=[f"{node}.{attr}", sync], killWithScene=True))


def remove_sync() -> None:
    while _JOBS:
        job = _JOBS.pop()
        if cmds.scriptJob(exists=job):
            cmds.scriptJob(kill=job, force=True)
