"""Shot and camera baking: USD cameras -> per-frame Unreal Cine Camera data.

The output is plain dictionaries, so the same baked data drives Unreal's
Sequencer (parity_unreal.cinematics), JSON hand-off and the tests.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from pxr import Usd, UsdGeom, UsdLux

from .convert import lens_mm, to_cm, usd_matrix_to_ue
from .schema import SHOT_CAMERA_ATTR, SHOT_LAYER_KEY


@dataclass
class ShotInfo:
    name: str
    start: float
    end: float
    fps: float
    camera: str | None
    sequence: str | None = None
    extra: dict = field(default_factory=dict)


def stage_units(stage: Usd.Stage) -> tuple[str, float]:
    return UsdGeom.GetStageUpAxis(stage), UsdGeom.GetStageMetersPerUnit(stage)


def find_cameras(stage: Usd.Stage) -> list[UsdGeom.Camera]:
    return [UsdGeom.Camera(p) for p in stage.Traverse() if p.IsA(UsdGeom.Camera)]


def is_aimed(prim: Usd.Prim) -> bool:
    """Cameras and lights (except dome lights): their local -Z is a physical
    direction in every convention, so axis changes must not re-interpret it."""
    if prim.IsA(UsdGeom.Camera):
        return True
    if prim.IsA(UsdLux.DomeLight):
        return False
    return prim.HasAPI(UsdLux.LightAPI) or prim.IsA(UsdLux.BoundableLightBase) or \
        prim.IsA(UsdLux.NonboundableLightBase)


def shot_camera(stage: Usd.Stage, allow_single: bool = True) -> UsdGeom.Camera | None:
    """The camera the cut uses: customLayerData camera, else the one flagged
    parity:shotCamera, else (allow_single) the only camera in the stage."""
    data = stage.GetRootLayer().customLayerData.get(SHOT_LAYER_KEY, {})
    if data.get("camera"):
        prim = stage.GetPrimAtPath(data["camera"])
        if prim and prim.IsA(UsdGeom.Camera):
            return UsdGeom.Camera(prim)
    cams = find_cameras(stage)
    flagged = [c for c in cams if c.GetPrim().GetAttribute(SHOT_CAMERA_ATTR).Get()]
    if flagged:
        return flagged[0]
    return cams[0] if allow_single and len(cams) == 1 else None


def shot_info(stage: Usd.Stage) -> ShotInfo:
    data = dict(stage.GetRootLayer().customLayerData.get(SHOT_LAYER_KEY, {}))
    cam = shot_camera(stage)
    name = data.pop("shot", None) or stage.GetRootLayer().GetDisplayName().split(".")[0]
    return ShotInfo(
        name=name,
        start=stage.GetStartTimeCode(),
        end=stage.GetEndTimeCode(),
        fps=stage.GetFramesPerSecond() or stage.GetTimeCodesPerSecond(),
        camera=str(cam.GetPath()) if cam else None,
        sequence=data.pop("sequence", None),
        extra=data,
    )


def lens_at(camera: UsdGeom.Camera, time: Usd.TimeCode, meters_per_unit: float) -> dict:
    g = camera.GetCamera(time)
    focus = camera.GetFocusDistanceAttr().Get(time)
    fstop = camera.GetFStopAttr().Get(time)
    near, far = camera.GetClippingRangeAttr().Get(time) or (1.0, 1e6)
    return {
        "projection": str(camera.GetProjectionAttr().Get(time) or "perspective"),
        "focal_length_mm": lens_mm(g.focalLength, meters_per_unit),
        "sensor_width_mm": lens_mm(g.horizontalAperture, meters_per_unit),
        "sensor_height_mm": lens_mm(g.verticalAperture, meters_per_unit),
        "fstop": float(fstop) if fstop else 0.0,          # 0 = depth of field off
        "focus_distance_cm": float(focus) * to_cm(meters_per_unit) if focus else 0.0,
        "near_clip_cm": float(near) * to_cm(meters_per_unit),
        "far_clip_cm": float(far) * to_cm(meters_per_unit),
    }


def horizontal_fov_deg(lens: dict) -> float:
    return math.degrees(2.0 * math.atan(lens["sensor_width_mm"] / (2.0 * lens["focal_length_mm"])))


def unwrap_degrees(values: list[float]) -> list[float]:
    """Make an angle curve continuous (no 360-degree jumps between frames), so
    keyframe interpolation turns the short way instead of spinning."""
    out: list[float] = []
    for v in values:
        if out:
            prev = out[-1]
            v = v + 360.0 * round((prev - v) / 360.0)
        out.append(v)
    return out


def unwrap_rotations(frames: list[dict]) -> list[dict]:
    for axis in range(3):
        curve = unwrap_degrees([f["rotation"][axis] for f in frames])
        for f, v in zip(frames, curve):
            f["rotation"][axis] = v
    return frames


def bake_camera(stage: Usd.Stage, camera_path: str, start: float | None = None,
                end: float | None = None, step: float = 1.0) -> list[dict]:
    """Sample a camera every frame: Unreal transform + lens per frame."""
    up, mpu = stage_units(stage)
    camera = UsdGeom.Camera(stage.GetPrimAtPath(camera_path))
    if not camera:
        raise ValueError(f"{camera_path} is not a Camera")
    start = stage.GetStartTimeCode() if start is None else start
    end = stage.GetEndTimeCode() if end is None else end
    cache = UsdGeom.XformCache()
    frames = []
    f = start
    while f <= end + 1e-6:
        t = Usd.TimeCode(f)
        cache.SetTime(t)
        xf = usd_matrix_to_ue(cache.GetLocalToWorldTransform(camera.GetPrim()), up, mpu, camera=True)
        frames.append({"frame": f, **xf.as_dict(), **lens_at(camera, t, mpu)})
        f += step
    return unwrap_rotations(frames)


def bake_shot(stage: Usd.Stage) -> dict:
    """Everything Sequencer needs for one shot, as JSON-able data."""
    info = shot_info(stage)
    return {
        "shot": info.name,
        "sequence": info.sequence,
        "fps": info.fps,
        "start": info.start,
        "end": info.end,
        "camera": info.camera,
        "frames": bake_camera(stage, info.camera, info.start, info.end) if info.camera else [],
    }
