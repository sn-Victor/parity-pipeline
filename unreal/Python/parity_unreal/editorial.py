"""An edit (parity.editorial's cut list) -> a master Level Sequence in Unreal.

    from parity.editorial import Edit
    from parity_unreal import editorial
    editorial.import_edit(Edit.load(r"D:/edits/sq01_cut.json"), "/Game/Edits/sq01")

The first shot of the edit is imported whole (set, materials, game data, rig,
its animation); every shot gets its camera sequence (cinematics). Shots in one
edit share the set, as an edit's angles on a scene do, so later shots bring
their cameras, not a second copy of the set. The master sequence has a
Cinematic Shot Track with a section per cut: at the cut's place in the edit,
playing the shot from the cut's first source frame. edit_sections reads it
back for the check.
"""
from __future__ import annotations

import os

import unreal
from pxr import Usd

from .compat import EAL, add_root_track, get_or_create, log
from . import cinematics


def _ticks_per_frame(sequence) -> float:
    tick, display = sequence.get_tick_resolution(), sequence.get_display_rate()
    return (tick.numerator / tick.denominator) / (display.numerator / display.denominator)


def build_edit_sequence(name: str, folder: str, cuts, sequences: dict, fps: float):
    """cuts: parity.editorial.Cut; sequences: shot name -> its LevelSequence."""
    master, _ = get_or_create(f"LS_{name}", folder, unreal.LevelSequence, unreal.LevelSequenceFactoryNew())
    for track in list(master.get_tracks()):
        master.remove_track(track)
    master.set_display_rate(unreal.FrameRate(int(round(fps)), 1))
    track = add_root_track(master, unreal.MovieSceneCinematicShotTrack)
    for cut in cuts:
        shot = sequences[cut.shot]
        section = track.add_section()
        section.set_sequence(shot)
        section.set_range(cut.record_in, cut.record_out)
        # the section plays the shot from its playback start plus this offset (in the shot's ticks)
        params = section.get_editor_property("parameters")
        offset = int(round((cut.source_in - shot.get_playback_start()) * _ticks_per_frame(shot)))
        params.set_editor_property("start_frame_offset", unreal.FrameNumber(offset))
        section.set_editor_property("parameters", params)
    master.set_playback_start(0)
    master.set_playback_end(max(c.record_out for c in cuts))
    EAL.save_loaded_asset(master)
    log(f"edit {master.get_path_name()}: {len(cuts)} cut(s), {master.get_playback_end()} frames")
    return master


def edit_sections(master) -> list[dict]:
    """The master's shot sections as cuts: shot, record range, first source frame."""
    out = []
    for track in master.get_tracks():
        if not isinstance(track, unreal.MovieSceneCinematicShotTrack):
            continue
        for section in sorted(track.get_sections(), key=lambda s: s.get_start_frame()):
            shot = section.get_sequence()
            offset = section.get_editor_property("parameters").get_editor_property("start_frame_offset").value
            out.append({"shot": shot.get_name()[3:] if shot.get_name().startswith("LS_") else shot.get_name(),
                        "record_in": section.get_start_frame(), "record_out": section.get_end_frame(),
                        "source_in": int(round(shot.get_playback_start() + offset / _ticks_per_frame(shot)))})
    return out


def import_edit(edit, dest: str, config=None) -> dict:
    """Import the edit's shots and build its master sequence under dest."""
    import parity_unreal

    shots = edit.shots()
    if not shots:
        raise RuntimeError("the edit names no shot file")
    result = {"first": parity_unreal.import_shot(shots[0], dest=dest, force=True, config=config)}
    sequences = {}
    for usd in shots:
        name = os.path.splitext(os.path.basename(usd))[0]
        path = f"{dest}/Cinematics/LS_{name}"
        seq = EAL.load_asset(path) if EAL.does_asset_exist(path) else None
        if seq is None:                     # a later shot: its camera, on the set already there
            seq = cinematics.build_shot_sequence(Usd.Stage.Open(usd), f"{dest}/Cinematics")
        sequences[name] = seq
    master = build_edit_sequence(edit.name, f"{dest}/Cinematics", edit.cuts, sequences, edit.fps)
    result.update(master=master.get_path_name(), shots={k: v.get_path_name() for k, v in sequences.items()},
                  sections=edit_sections(master))
    return result


__all__ = ["build_edit_sequence", "edit_sections", "import_edit"]
