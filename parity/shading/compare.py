"""Perceptual image comparison for look-dev parity.

Given a reference render and a capture (Maya viewport, Unreal lookdev level,
WebGL...), report how visible the difference is:

  ΔE2000   CIEDE2000 colour difference per pixel. ~1 is the threshold of a
           just-noticeable difference; under 2 is hard to see side by side.
  SSIM     structural similarity on luminance (1.0 = identical structure).
  PSNR     classic signal-to-noise, for comparison with other tools.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import numpy as np


# ------------------------------------------------------------------ colour maths
def srgb8_to_lab(img: np.ndarray) -> np.ndarray:
    c = img.astype(np.float64) / 255.0
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    m = np.array([[0.4124564, 0.3575761, 0.1804375],
                  [0.2126729, 0.7151522, 0.0721750],
                  [0.0193339, 0.1191920, 0.9503041]])
    xyz = lin @ m.T / np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > (6 / 29) ** 3, np.cbrt(xyz), xyz / (3 * (6 / 29) ** 2) + 4 / 29)
    L = 116 * f[..., 1] - 16
    a = 500 * (f[..., 0] - f[..., 1])
    b = 200 * (f[..., 1] - f[..., 2])
    return np.stack([L, a, b], axis=-1)


def delta_e2000(lab1: np.ndarray, lab2: np.ndarray) -> np.ndarray:
    """CIEDE2000 (Sharma, Wu, Dalal 2005), vectorised."""
    L1, a1, b1 = np.moveaxis(lab1, -1, 0)
    L2, a2, b2 = np.moveaxis(lab2, -1, 0)
    C1 = np.hypot(a1, b1)
    C2 = np.hypot(a2, b2)
    Cbar = (C1 + C2) / 2
    G = 0.5 * (1 - np.sqrt(Cbar ** 7 / (Cbar ** 7 + 25.0 ** 7)))
    a1p, a2p = (1 + G) * a1, (1 + G) * a2
    C1p, C2p = np.hypot(a1p, b1), np.hypot(a2p, b2)
    h1p = np.degrees(np.arctan2(b1, a1p)) % 360
    h2p = np.degrees(np.arctan2(b2, a2p)) % 360
    dLp = L2 - L1
    dCp = C2p - C1p
    dh = h2p - h1p
    dh = np.where(dh > 180, dh - 360, np.where(dh < -180, dh + 360, dh))
    dh = np.where(C1p * C2p == 0, 0, dh)
    dHp = 2 * np.sqrt(C1p * C2p) * np.sin(np.radians(dh) / 2)
    Lbp = (L1 + L2) / 2
    Cbp = (C1p + C2p) / 2
    hsum = h1p + h2p
    hbp = np.where(np.abs(h1p - h2p) > 180,
                   np.where(hsum < 360, (hsum + 360) / 2, (hsum - 360) / 2), hsum / 2)
    hbp = np.where(C1p * C2p == 0, hsum, hbp)
    T = (1 - 0.17 * np.cos(np.radians(hbp - 30)) + 0.24 * np.cos(np.radians(2 * hbp))
         + 0.32 * np.cos(np.radians(3 * hbp + 6)) - 0.20 * np.cos(np.radians(4 * hbp - 63)))
    dtheta = 30 * np.exp(-(((hbp - 275) / 25) ** 2))
    Rc = 2 * np.sqrt(Cbp ** 7 / (Cbp ** 7 + 25.0 ** 7))
    Sl = 1 + 0.015 * (Lbp - 50) ** 2 / np.sqrt(20 + (Lbp - 50) ** 2)
    Sc = 1 + 0.045 * Cbp
    Sh = 1 + 0.015 * Cbp * T
    Rt = -np.sin(np.radians(2 * dtheta)) * Rc
    return np.sqrt((dLp / Sl) ** 2 + (dCp / Sc) ** 2 + (dHp / Sh) ** 2
                   + Rt * (dCp / Sc) * (dHp / Sh))


def _box(img: np.ndarray, r: int) -> np.ndarray:
    """Mean filter with a (2r+1)^2 window via summed-area tables (edge-padded)."""
    p = np.pad(img, r + 1, mode="edge")
    s = p.cumsum(0).cumsum(1)
    k = 2 * r + 1
    out = s[k:, k:] - s[:-k, k:] - s[k:, :-k] + s[:-k, :-k]
    return out[: img.shape[0], : img.shape[1]] / (k * k)


def ssim(a: np.ndarray, b: np.ndarray, r: int = 3) -> float:
    ya = (a.astype(np.float64) @ [0.2126, 0.7152, 0.0722]) / 255.0
    yb = (b.astype(np.float64) @ [0.2126, 0.7152, 0.0722]) / 255.0
    c1, c2 = 0.01 ** 2, 0.03 ** 2
    ma, mb = _box(ya, r), _box(yb, r)
    va = _box(ya * ya, r) - ma * ma
    vb = _box(yb * yb, r) - mb * mb
    cov = _box(ya * yb, r) - ma * mb
    s = ((2 * ma * mb + c1) * (2 * cov + c2)) / ((ma ** 2 + mb ** 2 + c1) * (va + vb + c2))
    return float(s.mean())


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    mse = np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2)
    return float("inf") if mse == 0 else float(10 * np.log10(255.0 ** 2 / mse))


# ------------------------------------------------------------------------ report
@dataclass
class CompareResult:
    mean_de: float
    p95_de: float
    p99_de: float
    max_de: float
    ssim: float
    psnr: float
    de_map: np.ndarray
    threshold_mean: float = 1.0
    threshold_p99: float = 3.0

    @property
    def passed(self) -> bool:
        return self.mean_de <= self.threshold_mean and self.p99_de <= self.threshold_p99

    def summary(self) -> str:
        verdict = "PASS" if self.passed else "FAIL"
        return (f"{verdict}  ΔE2000 mean {self.mean_de:.3f}  p95 {self.p95_de:.3f}  "
                f"p99 {self.p99_de:.3f}  max {self.max_de:.2f}  |  SSIM {self.ssim:.4f}  "
                f"PSNR {self.psnr:.1f} dB  (limits: mean ≤ {self.threshold_mean}, p99 ≤ {self.threshold_p99})")

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in
                ("mean_de", "p95_de", "p99_de", "max_de", "ssim", "psnr", "passed")}


def ball_mask(size: int, erode_px: float = 2.0) -> np.ndarray:
    """Interior of the material ball, minus a rim of erode_px pixels: tessellated
    spheres and anti-aliasing make silhouettes differ between renderers in ways
    that say nothing about the shading."""
    c = (np.arange(size) + 0.5) - size / 2.0
    x, y = np.meshgrid(c, c)
    return np.hypot(x, y) <= size / 2.0 - erode_px


def compare(reference: np.ndarray, capture: np.ndarray, threshold_mean: float = 1.0,
            threshold_p99: float = 3.0, mask: np.ndarray | None = None) -> CompareResult:
    if reference.shape != capture.shape:
        raise ValueError(f"image sizes differ: {reference.shape} vs {capture.shape}")
    de = delta_e2000(srgb8_to_lab(reference), srgb8_to_lab(capture))
    sample = de[mask] if mask is not None else de.ravel()
    if mask is not None:
        de = np.where(mask, de, 0.0)
    return CompareResult(
        mean_de=float(sample.mean()), p95_de=float(np.percentile(sample, 95)),
        p99_de=float(np.percentile(sample, 99)), max_de=float(sample.max()),
        ssim=ssim(reference, capture), psnr=psnr(reference, capture), de_map=de,
        threshold_mean=threshold_mean, threshold_p99=threshold_p99,
    )


def heatmap(de: np.ndarray, vmax: float = 5.0) -> np.ndarray:
    """ΔE map -> uint8 RGB: black (0) through blue, magenta, to yellow (≥ vmax)."""
    t = np.clip(de / vmax, 0, 1)[..., None]
    stops = np.array([[0.0, 0.0, 0.0], [0.1, 0.2, 0.9], [0.9, 0.1, 0.6], [1.0, 0.9, 0.2]])
    x = t * (len(stops) - 1)
    i = np.clip(np.floor(x).astype(int), 0, len(stops) - 2)[..., 0]
    f = x[..., 0] - i
    rgb = stops[i] * (1 - f[..., None]) + stops[i + 1] * f[..., None]
    return np.round(rgb * 255).astype(np.uint8)


# ---------------------------------------------------------------- Unreal look-dev
def load_pfm(path) -> np.ndarray:
    """A PFM (parity_unreal.lookdev's linear capture) as (height, width, 3)
    float64, top row first."""
    with open(path, "rb") as f:
        if f.readline().strip() != b"PF":
            raise ValueError(f"{path}: not an RGB PFM")
        width, height = (int(v) for v in f.readline().split())
        order = "<f4" if float(f.readline()) < 0 else ">f4"
        data = np.frombuffer(f.read(width * height * 12), dtype=order)
    return data.reshape(height, width, 3)[::-1].astype(np.float64)


def compare_unreal(mat, hdr_path, png_path=None, rig=None, up_axis: str = "Y",
                   erode_px: float = 2.0) -> tuple[CompareResult, CompareResult | None]:
    """A material's Unreal look-dev capture against the reference render:
    (shading, final). shading takes Unreal's linear scene colour through the
    reference's own exposure and tonemap, so it measures the shading alone;
    final is Unreal's game frame (parity_unreal.capture)."""
    from ..schema import LightingRig
    from . import brdf
    from .reference import load_png, render_ball, to_uint8

    rig = rig or LightingRig()
    hdr = load_pfm(hdr_path)
    size = hdr.shape[0]
    reference = to_uint8(render_ball(mat, rig, size, up_axis))
    outside = ~ball_mask(size, 0.0)                # the background isn't compared: keep it out of SSIM/PSNR
    mask = ball_mask(size, erode_px)

    def against(capture):
        capture = capture.copy()
        capture[outside] = reference[outside]
        return compare(reference, capture, mask=mask)

    shading = against(to_uint8(brdf.tonemap(hdr, rig.exposure)))
    final = against(load_png(png_path)) if png_path and os.path.exists(png_path) else None
    return shading, final


def gates(mat) -> bool:
    """Whether a material's Unreal shading must match the reference. The
    stylized master runs the shared shader code, so it must. The lit master
    uses the engine's lighting; the shared Lit model reproduces it for
    dielectrics, but reflects the rig's hemisphere as a smooth sky-to-ground
    gradient where Unreal's sky light reflects its horizon, so metals (whose
    look is that reflection) are measured, not failed."""
    return mat.shading_model_index > 0.5 or float(mat.get("metallic")) < 0.5


def judge_unreal_lookdev(materials: dict, rig=None) -> dict:
    """{name: {"values", "hdr", "png"}} as run_unreal_lookdev.py writes them ->
    {name: {"status", "shading", "final"}}: PASS / FAIL where gates(), else
    MEASURED; MISSING when Unreal wrote no image."""
    from ..materials import ParityMaterial

    out = {}
    for name, entry in materials.items():
        mat = ParityMaterial(name, dict(entry.get("values", {})))
        if not entry.get("hdr") or not os.path.exists(entry["hdr"]):
            out[name] = {"status": "MISSING"}
            continue
        shading, final = compare_unreal(mat, entry["hdr"], entry.get("png"), rig)
        status = ("PASS" if shading.passed else "FAIL") if gates(mat) else "MEASURED"
        out[name] = {"status": status, "shading_model": "stylized" if mat.shading_model_index > 0.5 else "lit",
                     "shading": shading.as_dict(), "final": final.as_dict() if final else None}
    return out
