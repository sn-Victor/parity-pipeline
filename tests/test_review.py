"""parity review's comparison and video (parity.review), on frames made here:
no Maya or Unreal needed."""
import json

import numpy as np
import pytest

from parity import apps
from parity.hdr import write_pfm
from parity.review import build_review, compare_frame, load_rgb
from parity.shading import brdf
from parity.shading.reference import save_png, to_uint8

W, H = 64, 36


def _scene(t: float) -> np.ndarray:
    """A linear-light frame: a lit square moving across a black background."""
    img = np.zeros((H, W, 3), np.float32)
    x = int(8 + 30 * t)
    img[10:26, x:x + 16] = (0.6, 0.3, 0.2)
    return img


def _frames(tmp_path, frames, drift=0.0):
    for i, f in enumerate(frames):
        hdr = _scene(i / max(1, len(frames) - 1))
        maya = to_uint8(brdf.tonemap(hdr * (1.0 + drift), -1.0))
        alpha = (maya.max(axis=-1) > 0).astype(np.uint8)[..., None] * 255     # Maya's background is transparent
        from PIL import Image
        Image.fromarray(np.dstack([maya, alpha]), "RGBA").save(tmp_path / f"maya.{f}.png")
        write_pfm(tmp_path / f"unreal_hdr.{f}.pfm", W, H, hdr.ravel().tolist())
        save_png(to_uint8(brdf.tonemap(hdr * 0.7, -1.0)), tmp_path / f"unreal.{f}.png")


def test_matching_frames_review_at_zero_and_the_final_frame_is_measured_apart(tmp_path):
    frames = range(1001, 1006)
    _frames(tmp_path, frames)
    summary = build_review(tmp_path, frames, "Maya", -1.0, 24.0, "test")
    assert summary["frames"] == 5 and summary["mean_de"] < 0.5
    assert summary["final_mean_de"] > 1.0                     # a different game frame is reported, not hidden
    assert (tmp_path / "review" / "review.0005.png").exists()
    data = json.loads((tmp_path / "review.json").read_text())
    assert [p["frame"] for p in data["per_frame"]] == list(frames)
    if apps.shutil.which("ffmpeg") or summary["video"]:
        assert (tmp_path / "review.mp4").stat().st_size > 0


def test_a_brighter_dcc_frame_shows_in_the_numbers(tmp_path):
    frames = range(1, 4)
    _frames(tmp_path, frames, drift=0.5)
    assert build_review(tmp_path, frames, "Maya", -1.0, 24.0)["mean_de"] > 2.0


def test_the_empty_background_is_left_out_of_the_comparison():
    a = np.zeros((10, 10, 3), np.uint8)
    b = a.copy()
    a[2:5, 2:5] = (200, 100, 50)
    b[2:5, 2:5] = (200, 100, 50)
    de, mean, p95, final = compare_frame(a, b, None)
    assert mean == 0 and final is None and de.shape == (10, 10)


def test_transparent_pixels_load_as_black(tmp_path):
    from PIL import Image
    rgba = np.zeros((2, 2, 4), np.uint8)
    rgba[0, 0] = (255, 255, 255, 255)
    rgba[1, 1] = (255, 0, 0, 0)
    Image.fromarray(rgba, "RGBA").save(tmp_path / "a.png")
    img = load_rgb(tmp_path / "a.png")
    assert img[0, 0].tolist() == [255, 255, 255] and img[1, 1].tolist() == [0, 0, 0]


def test_frame_sizes_must_agree(tmp_path):
    _frames(tmp_path, [1])
    from PIL import Image
    Image.new("RGB", (W // 2, H // 2)).save(tmp_path / "maya.1.png")
    with pytest.raises(ValueError, match="frame 1"):
        build_review(tmp_path, [1], "Maya")


def test_the_renders_start_the_way_each_application_needs(monkeypatch, tmp_path):
    seen = {}

    def fake_run(cmd, log, env, timeout):
        seen["cmd"], seen["env"] = cmd, env
        return 0, 1.0
    monkeypatch.setattr(apps, "_run", fake_run)
    apps.run_maya_playblast("mayapy", "D:/shots/sh010.usda", str(tmp_path), "480x270", "1001-1010")
    assert seen["env"]["MAYA_VP2_DEVICE_OVERRIDE"] == "VirtualDeviceGLCore"           # the .ogsfx shader
    assert seen["cmd"][1] == apps.MAYA_PLAYBLAST_SCRIPT and "--frames" in seen["cmd"]
    apps.run_unreal_playblast("C:/UE/UnrealEditor-Cmd.exe", "D:/shots/sh010.usda", str(tmp_path / "o"),
                              str(tmp_path / "proj"), "480x270")
    assert '-ExecCmds="py ' in seen["cmd"] and "run_unreal_playblast.py --usd D:/shots/sh010.usda" in seen["cmd"]
