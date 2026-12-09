"""Side-by-side review of a shot rendered in a DCC and in Unreal: `parity review`.

Each frame of the review shows, in a 2x2 grid:

  the DCC's playblast            Unreal's shading (its linear scene colour
                                 through the viewport's exposure and tonemap)
  Unreal's game frame            ΔE2000 between the playblast and Unreal's shading

with the frame number and that frame's ΔE under a strip graph of every
frame's mean ΔE. The frames go to <out>/review/, the video to
<out>/review.mp4 (ffmpeg from imageio-ffmpeg, or ffmpeg on PATH or
$PARITY_FFMPEG), and the numbers to <out>/review.json.

Unreal's shading is its linear scene colour through the viewport's exposure
and display transform (Unreal's, measured: parity.shading.display), so it
isolates what the pipeline controls; the game frame (parity_unreal.capture)
adds the engine's own display transform, and should differ only by
rounding.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .shading import brdf
from .shading.compare import delta_e2000, heatmap, load_pfm, srgb8_to_lab
from .shading.reference import to_uint8

BG = (24, 26, 32)
INK = (236, 238, 243)
MUTED = (150, 156, 170)
ACCENT = (255, 214, 64)


def load_rgb(path) -> np.ndarray:
    """An 8-bit image as RGB; transparency (Maya's background) is composited over black."""
    from PIL import Image
    im = Image.open(path)
    if im.mode in ("RGBA", "LA") or "transparency" in im.info:
        a = np.asarray(im.convert("RGBA")).astype(np.float64) / 255.0
        return to_uint8(a[..., :3] * a[..., 3:])
    return np.asarray(im.convert("RGB"))


@dataclass
class FrameStats:
    frame: int
    mean_de: float
    p95_de: float
    final_mean_de: float | None

    def as_dict(self) -> dict:
        return {"frame": self.frame, "mean_de": round(self.mean_de, 3), "p95_de": round(self.p95_de, 3),
                "final_mean_de": None if self.final_mean_de is None else round(self.final_mean_de, 3)}


def compare_frame(dcc: np.ndarray, shading: np.ndarray, final: np.ndarray | None):
    """ΔE between the DCC frame and Unreal's shading, over pixels either draws
    (both backgrounds are black, and an empty sky says nothing)."""
    de = delta_e2000(srgb8_to_lab(dcc), srgb8_to_lab(shading))
    drawn = (dcc.max(axis=-1) > 2) | (shading.max(axis=-1) > 2)
    sample = de[drawn] if drawn.any() else de.ravel()
    final_de = None
    if final is not None:
        f = delta_e2000(srgb8_to_lab(dcc), srgb8_to_lab(final))
        final_de = float((f[drawn] if drawn.any() else f.ravel()).mean())
    return np.where(drawn, de, 0.0), float(sample.mean()), float(np.percentile(sample, 95)), final_de


def _font(size: int):
    from PIL import ImageFont
    for name in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _panel(img: np.ndarray, label: str, w: int, h: int):
    from PIL import Image, ImageDraw
    p = Image.fromarray(img).resize((w, h), Image.LANCZOS) if img.shape[:2] != (h, w) else Image.fromarray(img)
    d = ImageDraw.Draw(p)
    f = _font(max(14, h // 22))
    box = d.textbbox((0, 0), label, font=f)
    d.rectangle((0, 0, box[2] + 20, box[3] + 14), fill=(0, 0, 0))
    d.text((10, 6), label, font=f, fill=INK)
    return p


def compose_frame(dcc, shading, final, de_map, stats: FrameStats, series: list[float], index: int,
                  dcc_name: str, title: str, cell: tuple[int, int]):
    """One review frame (PIL image)."""
    from PIL import Image, ImageDraw
    w, h = cell
    head, foot, gap = max(44, h // 9), max(70, h // 6), 4
    out = Image.new("RGB", (2 * w + gap, head + 2 * h + gap + foot), BG)
    out.paste(_panel(dcc, f"{dcc_name} viewport", w, h), (0, head))
    out.paste(_panel(shading, "Unreal 5.8 shading (display LUT)", w, h), (w + gap, head))
    out.paste(_panel(final if final is not None else np.zeros_like(dcc), "Unreal 5.8 game frame", w, h),
              (0, head + h + gap))
    out.paste(_panel(heatmap(de_map), "ΔE2000, viewport vs Unreal shading (yellow ≥ 5)", w, h),
              (w + gap, head + h + gap))
    d = ImageDraw.Draw(out)
    big, small = _font(max(18, head // 2)), _font(max(13, head // 3))
    d.text((12, (head - big.size) // 2), title, font=big, fill=INK)
    figures = f"frame {stats.frame}   ΔE mean {stats.mean_de:.2f}   p95 {stats.p95_de:.2f}"
    if stats.final_mean_de is not None:
        figures += f"   game frame {stats.final_mean_de:.2f}"
    box = d.textbbox((0, 0), figures, font=small)
    d.text((out.width - box[2] - 12, (head - small.size) // 2), figures, font=small, fill=MUTED)
    # every frame's mean ΔE, this one marked
    top, bottom = head + 2 * h + gap + 18, out.height - 14
    left, right = 12, out.width - 12
    hi = max(5.0, max(series) * 1.1)
    d.line((left, bottom, right, bottom), fill=MUTED, width=1)
    d.text((left, top - 16), f"mean ΔE per frame (0 to {hi:.0f})", font=_font(12), fill=MUTED)
    n = len(series)
    pts = [(left + (right - left) * i / max(1, n - 1), bottom - (bottom - top) * v / hi) for i, v in enumerate(series)]
    if len(pts) > 1:
        d.line(pts, fill=INK, width=2)
    x, y = pts[index]
    d.line((x, top, x, bottom), fill=ACCENT, width=1)
    d.ellipse((x - 4, y - 4, x + 4, y + 4), fill=ACCENT)
    return out


def ffmpeg() -> str | None:
    if os.environ.get("PARITY_FFMPEG"):
        return os.environ["PARITY_FFMPEG"]
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        return shutil.which("ffmpeg")


def encode(frames_dir: Path, out: Path, fps: float, pattern: str = "review.%04d.png") -> Path | None:
    exe = ffmpeg()
    if not exe:
        return None
    cmd = [exe, "-y", "-loglevel", "error", "-framerate", f"{fps:g}", "-i", str(frames_dir / pattern),
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "16", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
           str(out)]
    subprocess.run(cmd, check=True)
    return out


def build_review(out_dir, frames, dcc_name: str = "Maya", exposure: float = -1.0, fps: float = 24.0,
                 title: str = "", cell: tuple[int, int] | None = None) -> dict:
    """Review out_dir/<dcc>.<frame>.png against out_dir/unreal_hdr.<frame>.pfm
    (and unreal.<frame>.png). Returns the summary written to review.json."""
    out_dir = Path(out_dir)
    prefix = dcc_name.lower()
    stats, cached = [], []
    for frame in frames:
        dcc = load_rgb(out_dir / f"{prefix}.{frame}.png")
        shading = to_uint8(brdf.tonemap(load_pfm(out_dir / f"unreal_hdr.{frame}.pfm"), exposure))
        final_path = out_dir / f"unreal.{frame}.png"
        final = load_rgb(final_path) if final_path.exists() else None
        if dcc.shape != shading.shape:
            raise ValueError(f"frame {frame}: {dcc_name} is {dcc.shape[1]}x{dcc.shape[0]}, "
                             f"Unreal {shading.shape[1]}x{shading.shape[0]}")
        de_map, mean, p95, final_de = compare_frame(dcc, shading, final)
        stats.append(FrameStats(frame, mean, p95, final_de))
        cached.append((dcc, shading, final, de_map))
    h, w = cached[0][0].shape[:2]
    cell = cell or (w, h)
    frames_dir = out_dir / "review"
    frames_dir.mkdir(exist_ok=True)
    series = [s.mean_de for s in stats]
    for i, ((dcc, shading, final, de_map), s) in enumerate(zip(cached, stats)):
        compose_frame(dcc, shading, final, de_map, s, series, i, dcc_name, title, cell).save(
            frames_dir / f"review.{i + 1:04d}.png")
    video = encode(frames_dir, out_dir / "review.mp4", fps)
    summary = {
        "dcc": dcc_name, "frames": len(stats), "fps": fps, "size": [w, h],
        "mean_de": round(float(np.mean(series)), 3), "worst_frame": max(stats, key=lambda s: s.mean_de).frame,
        "worst_mean_de": round(max(series), 3),
        "final_mean_de": None if stats[0].final_mean_de is None else round(
            float(np.mean([s.final_mean_de for s in stats])), 3),
        "video": str(video) if video else None, "per_frame": [s.as_dict() for s in stats],
    }
    (out_dir / "review.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary


__all__ = ["FrameStats", "build_review", "compare_frame", "compose_frame", "encode", "ffmpeg", "load_rgb"]
