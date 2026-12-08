"""Golden reference renders of Parity materials.

The scene is fixed and trivial on purpose: an orthographic unit sphere seen
down -Z with +Y up, lit by the shared rig. Maya (parity_maya.lookdev), Unreal
(parity_unreal.lookdev) and WebGL render this exact scene, and
parity.shading.compare measures how far each is from the reference.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from ..materials import ParityMaterial
from ..schema import LightingRig
from . import brdf

BACKGROUND = (0.18, 0.18, 0.18)  # display-referred grey behind the ball


def rig_to_ball_space(rig: LightingRig, up_axis: str = "Y") -> np.ndarray:
    """The ball scene is Y-up; convert a Z-up stage's sun direction to it."""
    d = np.asarray(rig.sun_direction, dtype=np.float64)
    if up_axis.upper() == "Z":
        d = np.array([d[0], d[2], -d[1]])
    return d / np.linalg.norm(d)


def ball_normals(size: int) -> tuple[np.ndarray, np.ndarray]:
    """Per-pixel normals (top-down image order) and the sphere mask."""
    c = (np.arange(size) + 0.5) / size * 2.0 - 1.0
    x, y = np.meshgrid(c, -c)  # image row 0 is the top, +Y up
    r2 = x * x + y * y
    mask = r2 <= 1.0
    z = np.sqrt(np.clip(1.0 - r2, 0.0, 1.0))
    n = np.stack([x, y, z], axis=-1)
    n /= np.linalg.norm(n, axis=-1, keepdims=True)
    return n, mask


def shade_params(mat: ParityMaterial) -> dict:
    """Contract values -> shader arguments (textures are ignored: the ball test
    covers the shading model; textures are covered by the validator)."""
    g = mat.get
    return dict(
        shading_model=mat.shading_model_index,
        base_color=np.asarray(g("baseColor"), dtype=np.float64),
        metallic=float(g("metallic")),
        roughness=float(g("roughness")),
        specular=float(g("specular")),
        ao=1.0,
        emissive=np.asarray(g("emissiveColor"), dtype=np.float64) * float(g("emissiveIntensity")),
        ramp_steps=float(g("rampSteps")),
        ramp_softness=float(g("rampSoftness")),
        shadow_tint=np.asarray(g("shadowTint"), dtype=np.float64),
        rim_strength=float(g("rimStrength")),
        rim_color=np.asarray(g("rimColor"), dtype=np.float64),
    )


def render_ball_hdr(mat: ParityMaterial, rig: LightingRig | None = None, size: int = 256,
                    up_axis: str = "Y") -> tuple[np.ndarray, np.ndarray]:
    """The material ball in linear light, before exposure and tonemapping
    (what Unreal's scene colour holds), and the sphere mask."""
    rig = rig or LightingRig()
    n, mask = ball_normals(size)
    p = shade_params(mat)
    light = np.asarray(rig.sun_color, dtype=np.float64) * rig.sun_intensity
    hdr = brdf.shade(p["shading_model"], n, np.array([0.0, 0.0, 1.0]), rig_to_ball_space(rig, up_axis),
                     np.array([0.0, 1.0, 0.0]), light, np.asarray(rig.sky_color, dtype=np.float64),
                     np.asarray(rig.ground_color, dtype=np.float64), p["base_color"], p["metallic"],
                     p["roughness"], p["specular"], p["ao"], p["emissive"], p["ramp_steps"],
                     p["ramp_softness"], p["shadow_tint"], p["rim_strength"], p["rim_color"])
    return hdr, mask


def render_ball(mat: ParityMaterial, rig: LightingRig | None = None, size: int = 256,
                up_axis: str = "Y", background=BACKGROUND) -> np.ndarray:
    """Render the material ball; returns float display values in [0, 1], shape (size, size, 3)."""
    rig = rig or LightingRig()
    hdr, mask = render_ball_hdr(mat, rig, size, up_axis)
    img = brdf.tonemap(hdr, rig.exposure)
    img[~mask] = background
    return img


def to_uint8(img: np.ndarray) -> np.ndarray:
    return np.clip(np.round(img * 255.0), 0, 255).astype(np.uint8)


def save_png(img: np.ndarray, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = img if img.dtype == np.uint8 else to_uint8(img)
    try:
        from PIL import Image
    except ImportError:          # Blender's Python has NumPy but not Pillow
        from ..png import write_png_rgb8
        write_png_rgb8(path, data.shape[1], data.shape[0], (np.ascontiguousarray(row).tobytes() for row in data))
        return path
    Image.fromarray(data, "RGB").save(path)
    return path


def load_png(path: str | Path) -> np.ndarray:
    from PIL import Image
    return np.asarray(Image.open(path).convert("RGB"))


# Grid of material balls for reviews.
def contact_sheet(images: list[np.ndarray], labels: list[str] | None = None, cols: int = 4) -> np.ndarray:
    if not images:
        raise ValueError("no images")
    h, w, _ = images[0].shape
    rows = (len(images) + cols - 1) // cols
    sheet = np.full((rows * h, cols * w, 3), 0.1)
    for i, im in enumerate(images):
        r, c = divmod(i, cols)
        sheet[r * h:(r + 1) * h, c * w:(c + 1) * w] = im if im.dtype != np.uint8 else im / 255.0
    return sheet
