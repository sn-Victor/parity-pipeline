"""NumPy port of shaders/src/parity_brdf.hlsli.

Every function mirrors the shader function of the same name, line for line,
operating on arrays of shape (..., 3) for vectors and (...) for scalars. It
renders the golden images that the Maya viewport, Unreal and WebGL outputs are
measured against; tests/test_shader_parity.py checks it matches the GPU code.
"""
from __future__ import annotations

import numpy as np

PI = 3.14159265358979
MIN_ROUGHNESS = 0.02


def _f3(x):
    return np.asarray(x, dtype=np.float64)


def saturate(x):
    return np.clip(x, 0.0, 1.0)


def dot(a, b):
    return np.sum(a * b, axis=-1)


def normalize(v):
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def lerp(a, b, t):
    return a + (b - a) * t


def step(edge, x):
    return (x >= edge).astype(np.float64)


def smoothstep(e0, e1, x):
    t = saturate((x - e0) / (e1 - e0))
    return t * t * (3.0 - 2.0 * t)


def reflect(i, n):
    return i - 2.0 * dot(n, i)[..., None] * n


def srgb_to_linear(c):
    c = _f3(c)
    return lerp(c / 12.92, ((c + 0.055) / 1.055) ** 2.4, step(0.04045, c))


def linear_to_srgb(c):
    c = np.maximum(_f3(c), 0.0)
    return lerp(c * 12.92, 1.055 * c ** 0.41666667 - 0.055, step(0.0031308, c))


def hemi(direction, up, sky, ground):
    t = saturate(dot(direction, up) * 0.5 + 0.5)[..., None]
    return lerp(ground, sky, t)


def hemi_specular(direction, up, sky, ground, roughness):
    """The hemisphere in a reflection: Parity_HemiSpecular."""
    a = roughness * roughness
    w = np.maximum(1.75 * a / (a + 0.33), 0.01)
    t = smoothstep(-w, w, dot(direction, up))[..., None]
    return lerp(ground, sky, t)


def env_brdf_approx(spec_color, roughness, NoV):
    c0 = np.array([-1.0, -0.0275, -0.572, 0.022])
    c1 = np.array([1.0, 0.0425, 1.04, -0.04])
    r = roughness[..., None] * c0 + c1
    a004 = np.minimum(r[..., 0] * r[..., 0], np.exp2(-9.28 * NoV)) * r[..., 0] + r[..., 1]
    A = -1.04 * a004 + r[..., 2]
    B = (1.04 * a004 + r[..., 3]) * saturate(50.0 * spec_color[..., 1])
    return spec_color * A[..., None] + B[..., None]


def d_ggx(a2, NoH):
    d = (NoH * a2 - NoH) * NoH + 1.0
    return a2 / (PI * d * d)


def vis_smith_joint_approx(a, NoV, NoL):
    vis_v = NoL * (NoV * (1.0 - a) + a)
    vis_l = NoV * (NoL * (1.0 - a) + a)
    return 0.5 / (vis_v + vis_l)


def f_schlick(spec_color, VoH):
    fc = ((1.0 - VoH) ** 5.0)[..., None]
    return saturate(50.0 * spec_color[..., 1:2]) * fc + (1.0 - fc) * spec_color


def _broadcast(shape, *values):
    """Broadcast material scalars/colours to the pixel grid."""
    out = []
    for v in values:
        v = _f3(v)
        if v.ndim and v.shape[-1] == 3:
            out.append(np.broadcast_to(v, shape + (3,)))
        else:
            out.append(np.broadcast_to(v, shape))
    return out


def shade_lit(N, V, L, up, light_color, sky, ground,
              base_color, metallic, roughness, specular, ao, emissive):
    shape = N.shape[:-1]
    V, L, up, light_color, sky, ground = _broadcast(shape, V, L, up, light_color, sky, ground)
    base_color, metallic, roughness, specular, ao, emissive = _broadcast(
        shape, base_color, metallic, roughness, specular, ao, emissive)

    roughness = np.maximum(roughness, MIN_ROUGHNESS)
    diffuse_color = base_color * (1.0 - metallic)[..., None]
    spec_color = lerp(0.08 * specular[..., None] * np.ones(3), base_color, metallic[..., None])

    H = normalize(V + L)
    NoL = saturate(dot(N, L))
    NoV = np.maximum(dot(N, V), 1e-4)
    NoH = saturate(dot(N, H))
    VoH = saturate(dot(V, H))

    a = roughness * roughness
    a2 = a * a
    spec_brdf = (d_ggx(a2, NoH) * vis_smith_joint_approx(a, NoV, NoL))[..., None] * f_schlick(spec_color, VoH)
    direct = (diffuse_color * (1.0 / PI) + spec_brdf) * light_color * NoL[..., None]

    R = reflect(-V, N)
    spec_dir = normalize(lerp(R, N, a[..., None]))
    ambient_diffuse = hemi(N, up, sky, ground) * diffuse_color
    ambient_spec = hemi_specular(spec_dir, up, sky, ground, roughness) * env_brdf_approx(spec_color, roughness, NoV)
    return direct + (ambient_diffuse + ambient_spec) * ao[..., None] + emissive


def band(t, steps, softness):
    s = np.maximum(steps, 1.0)
    k = np.clip(softness, 0.001, 0.499)
    x = t * s
    frac = x - np.floor(x)
    return saturate((np.floor(x) + smoothstep(0.5 - k, 0.5 + k, frac)) / s)


def shade_stylized(N, V, L, up, light_color, sky, ground,
                   base_color, metallic, roughness, specular, ao, emissive,
                   ramp_steps, ramp_softness, shadow_tint, rim_strength, rim_color):
    shape = N.shape[:-1]
    V, L, up, light_color, sky, ground = _broadcast(shape, V, L, up, light_color, sky, ground)
    (base_color, metallic, roughness, specular, ao, emissive, ramp_steps, ramp_softness,
     shadow_tint, rim_strength, rim_color) = _broadcast(
        shape, base_color, metallic, roughness, specular, ao, emissive, ramp_steps,
        ramp_softness, shadow_tint, rim_strength, rim_color)

    roughness = np.maximum(roughness, MIN_ROUGHNESS)
    spec_color = lerp(0.08 * specular[..., None] * np.ones(3), base_color, metallic[..., None])
    NoLw = dot(N, L)
    NoV = saturate(dot(N, V))
    H = normalize(V + L)
    NoH = saturate(dot(N, H))

    b = band(NoLw * 0.5 + 0.5, ramp_steps, ramp_softness)
    lit = lerp(shadow_tint, np.ones(3), b[..., None])
    diffuse = base_color * (1.0 - 0.5 * metallic)[..., None] * (
        light_color * lit * (1.0 / PI) + hemi(N, up, sky, ground) * ao[..., None])

    a = roughness * roughness
    spec_power = 2.0 / np.maximum(a * a, 1e-4) - 2.0
    highlight = NoH ** np.minimum(spec_power, 2048.0) * step(0.0, NoLw)
    k = np.clip(ramp_softness, 0.001, 0.499)
    spec = (smoothstep(0.5 - k, 0.5 + k, highlight))[..., None] * spec_color * light_color * (1.0 / PI) * 4.0

    rim = (1.0 - NoV) ** 3.0 * rim_strength
    return diffuse + spec + rim_color * rim[..., None] + emissive


def shade(shading_model, N, V, L, up, light_color, sky, ground,
          base_color, metallic, roughness, specular, ao, emissive,
          ramp_steps, ramp_softness, shadow_tint, rim_strength, rim_color):
    if shading_model > 0.5:
        return shade_stylized(N, V, L, up, light_color, sky, ground, base_color, metallic,
                              roughness, specular, ao, emissive, ramp_steps, ramp_softness,
                              shadow_tint, rim_strength, rim_color)
    return shade_lit(N, V, L, up, light_color, sky, ground, base_color, metallic,
                     roughness, specular, ao, emissive)


def tonemap(hdr, exposure_ev):
    """Linear colour -> sRGB display values: Unreal's display transform as
    measured from a game frame (parity.shading.display), at exposure EV."""
    from .display import display
    return display(hdr, exposure_ev)


def aces_fit(hdr, exposure_ev):
    """The ACES filmic fit (Narkowicz 2015) the viewports used before the
    measured transform. Kept for comparison: it is 5-6 dE2000 from Unreal's
    game frame on real shots."""
    x = np.maximum(hdr * np.exp2(exposure_ev), 0.0)
    mapped = saturate((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14))
    return linear_to_srgb(mapped)
