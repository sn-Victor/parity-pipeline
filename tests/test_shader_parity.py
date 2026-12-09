"""The shader code itself (not just its Python port) must match the reference.

These tests run the *generated* GLSL in a headless browser's WebGL2 pipeline:
the same library text that is pasted into the Maya OGSFX and the Unreal
Custom node. They are skipped when no browser is available.
"""
import importlib.util
import shutil
import sys
from pathlib import Path

import pytest

from parity.materials import ParityMaterial
from parity.schema import LightingRig
from parity.shading.compare import compare
from parity.shading.reference import render_ball, to_uint8
from parity.testdata import MATERIAL_LIBRARY

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "shaders"))
import build_shaders  # noqa: E402


def test_generated_shaders_are_up_to_date(tmp_path):
    written = build_shaders.build(tmp_path)
    for name, path in written.items():
        committed = ROOT / "shaders" / "build" / name
        if name.endswith(".png"):           # the display LUT, copied next to the OGSFX
            assert committed.read_bytes() == path.read_bytes(), f"{name} is stale: run shaders/build_shaders.py"
        else:
            stale = committed.read_text(encoding="utf-8") != path.read_text(encoding="utf-8")
            assert not stale, f"{name} is stale: run shaders/build_shaders.py"


@pytest.mark.skipif(not shutil.which("glslangValidator"), reason="glslangValidator not installed")
def test_every_target_compiles():
    for name, ok, log in build_shaders.compile_checks():
        assert ok, f"{name}:\n{log}"


def test_ogsfx_exposes_every_viewport_contract_input():
    text = (ROOT / "shaders" / "build" / "parity_viewport.ogsfx").read_text()
    for name in ("baseColor", "metallic", "roughness", "specular", "emissiveColor", "emissiveIntensity",
                 "rampSteps", "rampSoftness", "shadowTint", "rimStrength", "rimColor", "uvTiling",
                 "baseColorTexture", "ormTexture", "normalTexture", "emissiveTexture", "shadingModel"):
        assert f" {name} " in text or f" {name}<" in text or f" {name} :" in text, name


def _have_browser():
    if importlib.util.find_spec("playwright") is None:
        return False
    try:
        from parity.shading.webgl import WebGLRenderer
        WebGLRenderer().close()
        return True
    except Exception:
        return False


HAVE_BROWSER = _have_browser()


@pytest.fixture(scope="module")
def gl():
    from parity.shading.webgl import WebGLRenderer
    r = WebGLRenderer()
    yield r
    r.close()


@pytest.mark.skipif(not HAVE_BROWSER, reason="no headless browser with WebGL2")
@pytest.mark.parametrize("name", sorted(MATERIAL_LIBRARY))
def test_gpu_shader_matches_reference(gl, name):
    pm = ParityMaterial(name, dict(MATERIAL_LIBRARY[name]))
    ref = to_uint8(render_ball(pm, size=128))
    gpu = gl.render_ball(pm, size=128)
    result = compare(ref, gpu)
    assert result.passed, result.summary()
    assert abs(ref.astype(int) - gpu).max() <= 2, "more than rounding-level disagreement"


@pytest.mark.skipif(not HAVE_BROWSER, reason="no headless browser with WebGL2")
def test_gpu_shader_matches_with_custom_rig(gl):
    rig = LightingRig(sun_direction=(-0.6, 0.3, 0.7), sun_color=(1.0, 0.8, 0.6), sun_intensity=5.0,
                      sky_color=(0.2, 0.3, 0.6), ground_color=(0.3, 0.2, 0.1), exposure=-0.5)
    pm = ParityMaterial("toon", dict(MATERIAL_LIBRARY["toon_3band"]))
    result = compare(to_uint8(render_ball(pm, rig, 128)), gl.render_ball(pm, rig, 128))
    assert result.passed, result.summary()
