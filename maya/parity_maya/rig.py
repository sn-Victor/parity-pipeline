"""The shared lighting rig in Maya.

A directional light tagged `paritySun` is the sun. Extra attributes on it hold
the hemisphere ambient, exposure and the sun's angle (Maya lights have none). Every Parity shader gets these values
pushed into its rig uniforms, live, via a scriptJob, and the exporter writes
the same values to USD (parity.lighting), which Unreal reads into
MPC_ParityLighting and its directional light.
"""
from __future__ import annotations

from maya import cmds

from parity.schema import LightingRig

SUN_TAG = "paritySun"
SUN_ANGLE_ATTR = "paritySunAngle"         # degrees, the sun disk's diameter (UsdLux angle)
_JOBS: list[int] = []


def _has(shape: str, attr: str) -> bool:
    return bool(cmds.attributeQuery(attr, node=shape, exists=True))


def ensure_rig_attrs(shape: str) -> None:
    """The Parity attributes on a directional light shape (missing ones only,
    so a rig made by an older version gains the new ones)."""
    if not _has(shape, SUN_TAG):
        cmds.addAttr(shape, longName=SUN_TAG, attributeType="bool", defaultValue=True)
    cmds.setAttr(f"{shape}.{SUN_TAG}", True)
    for attr, default in (("paritySkyColor", (0.35, 0.45, 0.65)), ("parityGroundColor", (0.15, 0.13, 0.12))):
        if _has(shape, attr):
            continue
        cmds.addAttr(shape, longName=attr, usedAsColor=True, attributeType="float3")
        for c in "RGB":
            cmds.addAttr(shape, longName=f"{attr}{c}", attributeType="float", parent=attr)
        cmds.setAttr(f"{shape}.{attr}", *default, type="float3")
    if not _has(shape, "parityExposure"):
        cmds.addAttr(shape, longName="parityExposure", attributeType="float", defaultValue=-1.0)
    if not _has(shape, SUN_ANGLE_ATTR):
        cmds.addAttr(shape, longName=SUN_ANGLE_ATTR, attributeType="float", defaultValue=LightingRig().sun_angle)


def create_rig(name: str = "parity_sun") -> str:
    shape = cmds.directionalLight(name=name, intensity=3.2, rgb=(1.0, 0.96, 0.9))
    xform = cmds.listRelatives(shape, parent=True)[0]
    cmds.setAttr(f"{xform}.rotate", -48.0, 42.0, 0.0)
    ensure_rig_attrs(shape)
    install_sync()
    sync()
    return shape


def adopt_rig(node: str) -> str | None:
    """Make an existing directional light (a transform or its shape) the rig's
    sun, e.g. the light mayaUSD imported for a file's sun. Returns the shape."""
    shapes = [node] if cmds.nodeType(node) == "directionalLight" else         (cmds.listRelatives(node, shapes=True, fullPath=True, type="directionalLight") or [])
    if not shapes:
        return None
    ensure_rig_attrs(shapes[0])
    install_sync()
    sync()
    return shapes[0]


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
    if _has(shape, SUN_ANGLE_ATTR):
        rig.sun_angle = float(cmds.getAttr(f"{shape}.{SUN_ANGLE_ATTR}"))
    return rig


def set_direction(node: str, attr: str, direction) -> None:
    """A direction uniform. Under the OpenGL core profile GLSLShader makes a
    vec3 named *Direction a light-direction matrix and passes the shader its
    negated Z row; elsewhere it is the float compound ensure_uniform_attrs made."""
    if cmds.getAttr(f"{node}.{attr}", type=True) == "matrix":
        x, y, z = direction
        cmds.setAttr(f"{node}.{attr}", [1, 0, 0, 0, 0, 1, 0, 0, -x, -y, -z, 0, 0, 0, 0, 1], type="matrix")
    else:
        cmds.setAttr(f"{node}.{attr}", *direction)


def push_rig_to(node: str, rig: LightingRig | None = None) -> None:
    rig = rig or read_rig()
    set_direction(node, "sunDirection", rig.sun_direction)
    cmds.setAttr(f"{node}.sunColor", *rig.sun_color)
    cmds.setAttr(f"{node}.sunIntensity", rig.sun_intensity)
    cmds.setAttr(f"{node}.skyColor", *rig.sky_color)
    cmds.setAttr(f"{node}.groundColor", *rig.ground_color)
    cmds.setAttr(f"{node}.exposure", rig.exposure)
    up = cmds.upAxis(query=True, axis=True)
    cmds.setAttr(f"{node}.worldUp", 0.0, 1.0 if up == "y" else 0.0, 1.0 if up == "z" else 0.0)
    from .shader import ensure_display_lut
    ensure_display_lut(node)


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
            job = cmds.scriptJob(attributeChange=[f"{node}.{attr}", sync], killWithScene=True)
            if job is not None:          # batch Maya (mayapy) makes no script jobs
                _JOBS.append(job)


def remove_sync() -> None:
    while _JOBS:
        job = _JOBS.pop()
        if cmds.scriptJob(exists=job):
            cmds.scriptJob(kill=job, force=True)
