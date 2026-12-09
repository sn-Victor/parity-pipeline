"""Shot camera -> Level Sequence.

The camera is baked in pure Python (parity.cameras.bake_shot: USD -> Unreal
axes, cm, unwrapped Euler angles, lens in mm), then keyed onto a Cine Camera:

  transform track       location / rotation every frame
  CurrentFocalLength    animated lens
  CurrentAperture       f-stop
  ManualFocusDistance   focus pulls
  filmback              sensor size from the USD aperture
  camera cut track      bound to the camera
  subsequence           the animation Unreal's USD import made (add_animation), so
                        playing the shot plays everything that moves in it
Shots can be gathered into a master sequence with a Cinematic Shot Track.
"""
from __future__ import annotations

import os

import unreal
from pxr import Usd

from parity.cameras import bake_shot

from .compat import (EAL, actor_subsystem, add_key, add_root_track, binding_id, get_or_create, log,
                     section_channels, set_props)


def build_shot_sequence(stage: Usd.Stage, folder: str) -> unreal.LevelSequence:
    shot = bake_shot(stage)
    if not shot["frames"]:
        raise RuntimeError("shot has no camera to bake")
    fps, start, end = shot["fps"], int(shot["start"]), int(shot["end"])
    seq, _ = get_or_create(f"LS_{shot['shot']}", folder, unreal.LevelSequence, unreal.LevelSequenceFactoryNew())
    seq.set_display_rate(unreal.FrameRate(int(round(fps)), 1))
    seq.set_playback_start(start)
    seq.set_playback_end(end + 1)

    # The camera rests at the shot's first frame (transform and lens), so it frames
    # the shot outside the sequence too: piloted in the editor, or in a game
    # that hasn't started the sequence. Unreal's defaults would be rotation 0
    # and a 35 mm lens.
    first = shot["frames"][0]
    pitch, yaw, roll = first["rotation"]
    cam = actor_subsystem().spawn_actor_from_class(unreal.CineCameraActor, unreal.Vector(*first["location"]),
                                                   unreal.Rotator(roll=roll, pitch=pitch, yaw=yaw))
    cam.set_actor_label(f"{shot['shot']}_Camera")
    comp = cam.get_cine_camera_component()
    filmback = comp.get_editor_property("filmback")
    set_props(filmback, sensor_width=first["sensor_width_mm"], sensor_height=first["sensor_height_mm"])
    set_props(comp, filmback=filmback, current_focal_length=first["focal_length_mm"])
    focus = comp.get_editor_property("focus_settings")
    set_props(focus, focus_method=unreal.CameraFocusMethod.MANUAL if first["fstop"] > 0
              else unreal.CameraFocusMethod.DISABLE)
    if first["fstop"] > 0:
        set_props(focus, manual_focus_distance=first["focus_distance_cm"])
        set_props(comp, current_aperture=first["fstop"])
    set_props(comp, focus_settings=focus)

    cam_binding = seq.add_possessable(cam)
    xform_track = cam_binding.add_track(unreal.MovieScene3DTransformTrack)
    xform = xform_track.add_section()
    xform.set_range(start, end + 1)
    # channel order: Location XYZ, Rotation X(roll) Y(pitch) Z(yaw), Scale XYZ
    ch = section_channels(xform)
    for f in shot["frames"]:
        frame = f["frame"]
        (x, y, z), (pitch, yaw, roll) = f["location"], f["rotation"]
        for channel, value in zip(ch[:6], (x, y, z, roll, pitch, yaw)):
            add_key(channel, frame, value)

    comp_binding = seq.add_possessable(comp)
    lens_tracks = (("CurrentFocalLength", "CurrentFocalLength", "focal_length_mm"),
                   ("CurrentAperture", "CurrentAperture", "fstop"),
                   ("ManualFocusDistance", "FocusSettings.ManualFocusDistance", "focus_distance_cm"))
    for name, path, key in lens_tracks:
        if key == "fstop" and first["fstop"] <= 0:
            continue
        track = comp_binding.add_track(unreal.MovieSceneFloatTrack)
        track.set_property_name_and_path(name, path)
        section = track.add_section()
        section.set_range(start, end + 1)
        channel = section_channels(section)[0]
        values = [f[key] for f in shot["frames"]]
        if max(values) - min(values) < 1e-6:  # constant: one key
            add_key(channel, start, values[0])
        else:
            for f in shot["frames"]:
                add_key(channel, f["frame"], f[key])

    cut_track = add_root_track(seq, unreal.MovieSceneCameraCutTrack)
    cut = cut_track.add_section()
    cut.set_range(start, end + 1)
    cut.set_camera_binding_id(binding_id(seq, cam_binding))
    EAL.save_loaded_asset(seq)
    log(f"sequence {seq.get_path_name()}: {len(shot['frames'])} frames @ {fps:g} fps")
    return seq


def imported_animation(folder: str, usd_path: str):
    """The root Level Sequence Unreal's USD import made for usd_path under folder
    (LS_<file name>, holding a subsequence per layer), or None."""
    name = f"LS_{os.path.splitext(os.path.basename(usd_path))[0]}"
    for path in EAL.list_assets(folder, recursive=True, include_folder=False):
        if path.rsplit("/", 1)[-1].split(".")[0] == name:
            asset = EAL.load_asset(path)
            if isinstance(asset, unreal.LevelSequence):
                return asset
    return None


def add_animation(shot, animation) -> None:
    """Play animation (the USD import's sequence, on the same frame numbers) as
    a subsequence of the shot over the shot's range."""
    track = add_root_track(shot, unreal.MovieSceneSubTrack)
    section = track.add_section()
    section.set_sequence(animation)
    section.set_range(shot.get_playback_start(), shot.get_playback_end())
    EAL.save_loaded_asset(shot)
    log(f"{shot.get_name()} plays {animation.get_path_name()}")


def build_master_sequence(name: str, folder: str, shots: list[unreal.LevelSequence]) -> unreal.LevelSequence:
    """Lay shots end to end on a Cinematic Shot Track."""
    master, _ = get_or_create(name, folder, unreal.LevelSequence, unreal.LevelSequenceFactoryNew())
    track = add_root_track(master, unreal.MovieSceneCinematicShotTrack)
    cursor = 0
    for shot in shots:
        length = shot.get_playback_end() - shot.get_playback_start()
        section = track.add_section()
        section.set_sequence(shot)
        section.set_range(cursor, cursor + length)
        cursor += length
    master.set_display_rate(shots[0].get_display_rate())
    master.set_playback_start(0)
    master.set_playback_end(cursor)
    EAL.save_loaded_asset(master)
    return master
