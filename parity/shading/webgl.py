"""Run the generated GLSL on a GPU pipeline (WebGL2 in headless Chromium).

This is how the test suite proves the *shader code* (not just the Python
port) produces the reference image: it is the same library source that goes
into the Maya OGSFX and the Unreal Custom node.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import numpy as np

from ..materials import ParityMaterial
from ..schema import LightingRig
from .reference import BACKGROUND, rig_to_ball_space, shade_params

SHADER = Path(__file__).resolve().parents[2] / "shaders" / "build" / "parity_webgl.frag"
CHROMIUM_CANDIDATES = [os.environ.get("PARITY_CHROMIUM"), "/opt/pw-browsers/chromium"]

_PAGE = """<!doctype html><html><body><canvas id=c></canvas><script>
window.render = function(fragSrc, size, u) {
  const c = document.getElementById('c'); c.width = size; c.height = size;
  const gl = c.getContext('webgl2', {antialias: false, preserveDrawingBuffer: true});
  if (!gl) throw new Error('WebGL2 unavailable');
  const vs = `#version 300 es
  in vec2 p; void main() { gl_Position = vec4(p, 0.0, 1.0); }`;
  function sh(type, src) {
    const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
    return s;
  }
  const prog = gl.createProgram();
  gl.attachShader(prog, sh(gl.VERTEX_SHADER, vs));
  gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, fragSrc));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
  gl.useProgram(prog);
  const buf = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1, 3,-1, -1,3]), gl.STATIC_DRAW);
  const loc = gl.getAttribLocation(prog, 'p');
  gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
  for (const [name, v] of Object.entries(u)) {
    const l = gl.getUniformLocation(prog, name);
    if (l === null) continue;
    if (typeof v === 'number') gl.uniform1f(l, v);
    else if (v.length === 2) gl.uniform2fv(l, v);
    else gl.uniform3fv(l, v);
  }
  gl.viewport(0, 0, size, size);
  gl.drawArrays(gl.TRIANGLES, 0, 3);
  const px = new Uint8Array(size * size * 4);
  gl.readPixels(0, 0, size, size, gl.RGBA, gl.UNSIGNED_BYTE, px);
  let s = ''; for (let i = 0; i < px.length; i += 0x8000) s += String.fromCharCode.apply(null, px.subarray(i, i + 0x8000));
  return btoa(s);
};
</script></body></html>"""


def _uniforms(mat: ParityMaterial, rig: LightingRig, size: int, up_axis: str) -> dict:
    p = shade_params(mat)
    light = [c * rig.sun_intensity for c in rig.sun_color]
    return {
        "uResolution": [size, size],
        "uShadingModel": p["shading_model"],
        "uBaseColor": list(p["base_color"]), "uMetallic": p["metallic"],
        "uRoughness": p["roughness"], "uSpecular": p["specular"], "uAO": p["ao"],
        "uEmissive": list(p["emissive"]), "uRampSteps": p["ramp_steps"],
        "uRampSoftness": p["ramp_softness"], "uShadowTint": list(p["shadow_tint"]),
        "uRimStrength": p["rim_strength"], "uRimColor": list(p["rim_color"]),
        "uSunDirection": list(rig_to_ball_space(rig, up_axis)), "uSunColor": light,
        "uSkyColor": list(rig.sky_color), "uGroundColor": list(rig.ground_color),
        "uExposure": rig.exposure, "uBackground": list(BACKGROUND),
    }


class WebGLRenderer:
    """Keeps one headless browser open for many renders."""

    def __init__(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        args = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
        exe = next((c for c in CHROMIUM_CANDIDATES if c and Path(c).exists()), None)
        self._browser = self._pw.chromium.launch(executable_path=exe, args=args)
        self._page = self._browser.new_page()
        self._page.set_content(_PAGE)
        self._src = SHADER.read_text()

    def render_ball(self, mat: ParityMaterial, rig: LightingRig | None = None,
                    size: int = 256, up_axis: str = "Y") -> np.ndarray:
        rig = rig or LightingRig()
        u = _uniforms(mat, rig, size, up_axis)
        b64 = self._page.evaluate(
            f"() => window.render({json.dumps(self._src)}, {size}, {json.dumps(u)})")
        px = np.frombuffer(base64.b64decode(b64), dtype=np.uint8).reshape(size, size, 4)
        return np.ascontiguousarray(px[::-1, :, :3])  # GL rows are bottom-up

    def close(self):
        self._browser.close()
        self._pw.stop()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
