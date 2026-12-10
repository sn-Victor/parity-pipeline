"""Editorial: an edit -> the cut list Unreal builds a master sequence from.
`parity edit EDIT.otio|EDIT.edl --shots DIR -o cut.json`.

An edit is read with OpenTimelineIO (pip install opentimelineio; EDLs need
otio-cmx3600-adapter too): the first video track's clips, in order, each
naming a shot (its media reference's file, or the clip name looked up as
<name>.usda under the shots folder) and the frames of it used. Source frames
are the shot's own frame numbers (an EDL's source timecode 00:00:41:17 at 24
fps is frame 1001); record frames count from the start of the edit. Gaps keep
their length; a transition is cut straight, with a note.

write_edl writes a CMX 3600 EDL with the standard library only (the sample's
edit is made with it).
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class Cut:
    index: int
    shot: str               # the shot's name (its file's stem)
    usd: str | None         # the shot file, if found
    source_in: int          # first shot frame shown
    source_out: int         # one past the last
    record_in: int          # where it starts in the edit (0 = the edit's first frame)
    record_out: int
    clip: str = ""

    @property
    def length(self) -> int:
        return self.source_out - self.source_in


@dataclass
class Edit:
    name: str
    fps: float
    cuts: list[Cut] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def length(self) -> int:
        return max((c.record_out for c in self.cuts), default=0)

    def shots(self) -> list[str]:
        """Each shot's file once, in the order the edit first uses it."""
        out = []
        for c in self.cuts:
            if c.usd and c.usd not in out:
                out.append(c.usd)
        return out

    def as_dict(self) -> dict:
        return {"name": self.name, "fps": self.fps, "length": self.length,
                "cuts": [asdict(c) for c in self.cuts], "problems": self.problems}

    def write(self, path) -> Path:
        path = Path(path)
        path.write_text(json.dumps(self.as_dict(), indent=1), encoding="utf-8")
        return path

    @classmethod
    def load(cls, path) -> Edit:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(data["name"], data["fps"], [Cut(**c) for c in data["cuts"]], data.get("problems", []))


# ------------------------------------------------------------------- timecode
def timecode(frame: int, fps: float) -> str:
    """Non-drop-frame timecode of a frame number."""
    rate = int(round(fps))
    f = int(frame)
    return f"{f // (3600 * rate):02d}:{f // (60 * rate) % 60:02d}:{f // rate % 60:02d}:{f % rate:02d}"


def frames(tc: str, fps: float) -> int:
    h, m, s, f = (int(v) for v in tc.replace(";", ":").split(":"))
    rate = int(round(fps))
    return ((h * 60 + m) * 60 + s) * rate + f


def write_edl(path, title: str, cuts: list[tuple[str, int, int]], fps: float, record_start: str = "01:00:00:00") -> Path:
    """A CMX 3600 EDL of straight cuts: (shot, source_in, source_out) each, laid end to end."""
    record = frames(record_start, fps)
    lines = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    for i, (shot, src_in, src_out) in enumerate(cuts, 1):
        length = src_out - src_in
        lines.append(f"{i:03d}  {shot[:8]:<8} V     C        {timecode(src_in, fps)} {timecode(src_out, fps)} "
                     f"{timecode(record, fps)} {timecode(record + length, fps)}")
        lines.append(f"* FROM CLIP NAME: {shot}")
        lines.append("")
        record += length
    path = Path(path)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ---------------------------------------------------------------- read an edit
def _find_shot(name: str, shots_dir) -> str | None:
    if not shots_dir:
        return None
    for ext in (".usda", ".usd", ".usdc"):
        for found in Path(shots_dir).rglob(f"{name}{ext}"):
            return str(found)
    return None


def _shot_range(usd: str) -> tuple[int, int] | None:
    from pxr import Usd
    try:
        stage = Usd.Stage.Open(usd)
    except Exception:  # noqa: BLE001  reported as a problem by the caller
        return None
    if stage is None or not stage.HasAuthoredTimeCodeRange():
        return None
    return int(stage.GetStartTimeCode()), int(stage.GetEndTimeCode()) + 1


def read_edit(path, shots_dir=None, fps: float | None = None) -> Edit:
    """The edit at path (anything OpenTimelineIO reads) as cuts on the shots."""
    try:
        import opentimelineio as otio
    except ImportError as exc:
        raise RuntimeError("reading an edit needs OpenTimelineIO: pip install opentimelineio "
                           "(and otio-cmx3600-adapter for EDLs)") from exc
    path = str(path)
    kwargs = {"rate": fps} if fps and path.lower().endswith(".edl") else {}
    if path.lower().endswith(".edl") and not kwargs:
        kwargs = {"rate": 24}
    timeline = otio.adapters.read_from_file(path, **kwargs)
    tracks = timeline.video_tracks()
    if not tracks:
        raise RuntimeError(f"{path}: no video track")
    rate = fps or (tracks[0].duration().rate if tracks[0].duration().rate else 24.0)
    edit = Edit(timeline.name or Path(path).stem, float(rate))
    record = 0
    for item in tracks[0]:
        if isinstance(item, otio.schema.Gap):
            record += int(round(item.duration().to_frames(rate)))
            continue
        if isinstance(item, otio.schema.Transition):
            edit.problems.append(f"transition {item.name or ''} at edit frame {record}: cut straight")
            continue
        if not isinstance(item, otio.schema.Clip):
            continue
        source = item.trimmed_range()
        src_in = int(round(source.start_time.to_frames(rate)))
        length = int(round(source.duration.to_frames(rate)))
        ref = item.media_reference
        usd = None
        if isinstance(ref, otio.schema.ExternalReference) and ref.target_url:
            target = ref.target_url.replace("file://", "")
            target = target[1:] if len(target) > 2 and target[0] == "/" and target[2] == ":" else target
            if os.path.isfile(target):
                usd = target
        name = Path(usd).stem if usd else (item.name or "").strip()
        usd = usd or _find_shot(name, shots_dir)
        if usd:     # Unreal reads cut.json from its own working folder
            usd = os.path.abspath(usd)
        cut = Cut(len(edit.cuts) + 1, name, usd, src_in, src_in + length, record, record + length, item.name or "")
        if usd is None:
            edit.problems.append(f"cut {cut.index}: no shot file for {name!r}")
        else:
            span = _shot_range(usd)
            if span and (cut.source_in < span[0] or cut.source_out > span[1]):
                edit.problems.append(f"cut {cut.index}: frames {cut.source_in}-{cut.source_out - 1} of {name} "
                                     f"are outside the shot ({span[0]}-{span[1] - 1})")
        edit.cuts.append(cut)
        record += length
    return edit


SHOT_COLOURS = [(86, 140, 255), (255, 170, 60), (90, 200, 140), (230, 90, 120), (170, 120, 255)]


def build_edit_video(out_dir, edit: Edit, record_start: str = "01:00:00:00", prefix: str = "edit") -> dict:
    """<out>/<prefix>.<frame>.png (Unreal's render of the edit) -> <out>/edit.mp4, each
    frame stamped with the record timecode, the cut, its shot and source frame,
    over a strip of the cuts with the playhead."""
    from PIL import Image, ImageDraw

    from .review import _font, encode
    out_dir = Path(out_dir)
    frames_dir = out_dir / "edit_review"
    frames_dir.mkdir(exist_ok=True)
    colours, start = {}, frames(record_start, edit.fps)
    for c in edit.cuts:
        colours.setdefault(c.shot, SHOT_COLOURS[len(colours) % len(SHOT_COLOURS)])
    for i in range(edit.length):
        cut = next((c for c in edit.cuts if c.record_in <= i < c.record_out), None)
        src = out_dir / f"{prefix}.{i}.png"
        img = Image.open(src).convert("RGB") if src.exists() else Image.new("RGB", (960, 540))
        w, h = img.size
        bar = max(40, h // 12)
        frame = Image.new("RGB", (w, h + 2 * bar), (16, 18, 24))
        frame.paste(img, (0, bar))
        d = ImageDraw.Draw(frame)
        big, small = _font(max(16, bar // 2)), _font(max(12, bar // 3))
        d.text((10, (bar - big.size) // 2), f"{edit.name}   {timecode(start + i, edit.fps)}", font=big, fill=(236, 238, 243))
        if cut:
            label = f"cut {cut.index}/{len(edit.cuts)}   {cut.shot}   frame {cut.source_in + i - cut.record_in}"
            box = d.textbbox((0, 0), label, font=small)
            d.text((w - box[2] - 10, (bar - small.size) // 2), label, font=small, fill=colours[cut.shot])
        y0, y1 = h + bar + 10, h + 2 * bar - 10
        for c in edit.cuts:
            x0, x1 = w * c.record_in / edit.length, w * c.record_out / edit.length
            d.rectangle((x0 + 1, y0, x1 - 1, y1), fill=colours[c.shot])
            d.text((x0 + 6, y0 + (y1 - y0 - small.size) // 2), c.shot, font=small, fill=(16, 18, 24))
        x = w * (i + 0.5) / edit.length
        d.line((x, y0 - 6, x, y1 + 4), fill=(255, 255, 255), width=2)
        frame.save(frames_dir / f"edit.{i + 1:04d}.png")
    video = encode(frames_dir, out_dir / "edit.mp4", edit.fps, "edit.%04d.png")
    return {"frames": edit.length, "video": str(video) if video else None}


__all__ = ["Cut", "Edit", "build_edit_video", "frames", "read_edit", "timecode", "write_edl"]
