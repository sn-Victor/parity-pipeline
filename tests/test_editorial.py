"""parity.editorial: reading an edit (OpenTimelineIO, EDL) into the cut list
Unreal's master sequence is built from, and the edit video."""
import os

import pytest

from parity import apps
from parity.editorial import Cut, Edit, build_edit_video, frames, read_edit, timecode, write_edl
from parity.sample import SAMPLE_CUT

otio = pytest.importorskip("opentimelineio")


@pytest.mark.parametrize("frame", [0, 1, 23, 24, 1001, 86399, 24 * 3600])
def test_timecode_round_trips(frame):
    assert frames(timecode(frame, 24), 24) == frame
    assert timecode(1001, 24) == "00:00:41:17"


def test_the_sample_edl_reads_as_the_sample_cut(sample_dir):
    edit = read_edit(sample_dir / "edit" / "sq01_cut.edl", sample_dir / "shots", 24)
    assert not edit.problems and edit.length == 115
    assert [(c.shot, c.source_in, c.source_out) for c in edit.cuts] == list(SAMPLE_CUT)
    assert [(c.record_in, c.record_out) for c in edit.cuts] == [(0, 36), (36, 66), (66, 115)]
    assert all(c.usd and c.usd.endswith(f"{c.shot}.usda") for c in edit.cuts)
    assert [p.rsplit("\\", 1)[-1].rsplit("/", 1)[-1] for p in edit.shots()] == ["sh010.usda", "sh030.usda"]


def test_a_relative_shots_folder_gives_absolute_shot_paths(sample_dir, monkeypatch):
    """Unreal opens the cut list's shot files from its own working folder."""
    monkeypatch.chdir(sample_dir)
    edit = read_edit("edit/sq01_cut.edl", "shots", 24)
    assert edit.cuts and all(os.path.isabs(c.usd) and os.path.isfile(c.usd) for c in edit.cuts)


def test_a_missing_shot_and_frames_outside_a_shot_are_problems(sample_dir, tmp_path):
    edl = write_edl(tmp_path / "bad.edl", "bad", [("sh010", 1090, 1120), ("sh999", 1001, 1010)], 24)
    edit = read_edit(edl, sample_dir / "shots", 24)
    assert any("outside the shot (1001-1096)" in p for p in edit.problems)
    assert any("no shot file for 'sh999'" in p for p in edit.problems)


def test_an_otio_timeline_with_a_gap_and_a_transition(sample_dir, tmp_path):
    rate = 24
    track = otio.schema.Track(kind=otio.schema.TrackKind.Video)
    shot = sample_dir / "shots" / "sq01" / "sh030" / "sh030.usda"
    track.append(otio.schema.Clip(name="a", media_reference=otio.schema.ExternalReference(target_url=str(shot)),
                                  source_range=otio.opentime.TimeRange(otio.opentime.RationalTime(1005, rate),
                                                                       otio.opentime.RationalTime(10, rate))))
    track.append(otio.schema.Gap(source_range=otio.opentime.TimeRange(duration=otio.opentime.RationalTime(4, rate))))
    track.append(otio.schema.Transition(name="dissolve"))
    track.append(otio.schema.Clip(name="sh010", source_range=otio.opentime.TimeRange(
        otio.opentime.RationalTime(1001, rate), otio.opentime.RationalTime(6, rate))))
    timeline = otio.schema.Timeline(name="t", tracks=[track])
    path = tmp_path / "t.otio"
    otio.adapters.write_to_file(timeline, str(path))
    edit = read_edit(path, sample_dir / "shots")
    assert [(c.shot, c.source_in, c.record_in, c.record_out) for c in edit.cuts] == [
        ("sh030", 1005, 0, 10), ("sh010", 1001, 14, 20)]        # the media reference names the first; the gap holds
    assert any("transition dissolve" in p for p in edit.problems)


def test_the_cut_list_round_trips_through_json(tmp_path):
    edit = Edit("e", 24.0, [Cut(1, "sh010", "D:/s.usda", 1001, 1011, 0, 10)])
    loaded = Edit.load(edit.write(tmp_path / "cut.json"))
    assert loaded.as_dict() == edit.as_dict() and loaded.cuts[0].length == 10


def test_the_edit_video_stamps_every_frame(tmp_path):
    from PIL import Image
    edit = Edit("e", 24.0, [Cut(1, "sh010", None, 1001, 1004, 0, 3), Cut(2, "sh030", None, 1001, 1003, 3, 5)])
    for i in range(5):
        Image.new("RGB", (64, 36), (i * 40, 0, 0)).save(tmp_path / f"edit.{i}.png")
    result = build_edit_video(tmp_path, edit)
    assert result["frames"] == 5 and (tmp_path / "edit_review" / "edit.0005.png").exists()


def test_the_edit_runs_in_unreal_with_the_editor_kept_open(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(apps, "_run", lambda cmd, log, env, timeout: (seen.update(cmd=cmd), (0, 1.0))[1])
    apps.run_unreal_edit("C:/UE/UnrealEditor-Cmd.exe", "D:/edits/cut.json", str(tmp_path / "o"), str(tmp_path / "p"))
    assert '-ExecCmds="py ' in seen["cmd"] and "run_unreal_edit.py --edit D:/edits/cut.json" in seen["cmd"]
