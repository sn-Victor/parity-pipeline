"""The Parity shading library on Blender's GPU module.

shaders/build/parity_blender.glsl is generated from the same parity_brdf.hlsli
as Maya's OGSFX and Unreal's Custom node. Its interface section (uniform
buffers, vertex inputs, varyings, samplers) and struct definitions drive the
GPUShaderCreateInfo and the uniform buffer packing here, so this module can't
drift from the shader, and the shader builder's glslang check compiles the
same declarations. It runs on OpenGL, Vulkan and Metal. The render engine
(engine.py), look-dev (lookdev.py) and the automated GPU test use it.

No bpy.types are registered here, so it also works from scripts and tests.
"""
from __future__ import annotations

import re
import struct

import bpy
import gpu
import numpy as np
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Vector

from parity.materials import ParityMaterial
from parity.schema import TEXTURE_INPUTS, LightingRig
from parity.shading.reference import BACKGROUND, to_uint8

from . import SHADER_PATH

_shader = None
_fields: dict = {}          # UBO layouts parsed from the generated shader
_samplers: list = []        # sampler names, in TEXTURE_INPUTS order
_white = None
_display_lut = None
_textures: dict = {}


# ----------------------------------------------------------------------- shader
def sections(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    name = None
    for line in text.splitlines(keepends=True):
        if line.startswith("//@@ "):
            name = line[5:].strip()
            out[name] = ""
        elif name:
            out[name] += line
    return out


def interface(section: str) -> list[list[str]]:
    """The '// <kind> <args...>' declarations of the interface section."""
    return [line[3:].split() for line in section.splitlines() if line.startswith("// ")]


def struct_fields(typedef: str, name: str) -> list[tuple[str, str]]:
    """[(type, member)] of a struct in the generated typedef section. The UBO
    packing below is driven by this, so it can't drift from the shader."""
    body = re.search(r"struct\s+" + name + r"\s*\{(.*?)\};", typedef, re.S).group(1)
    return re.findall(r"^\s*(vec4|mat4)\s+(\w+);", body, re.M)


def ensure_gpu() -> None:
    """Blender 5 initialises the GPU lazily in background mode."""
    if bpy.app.background and hasattr(gpu, "init"):
        try:
            gpu.init()
        except Exception:  # noqa: BLE001  already initialised
            pass


# Blender 5.x textures can repeat; 4.5's always clamp, so wrap the UVs in the shader there
CAN_REPEAT = hasattr(gpu.types.GPUTexture, "extend_mode")
UV_LINE = "vec2 uv = texCoord * mat.tilingRamp.xy;"


def wrap_uvs(fragment: str) -> str:
    if UV_LINE not in fragment:
        raise RuntimeError("parity_blender.glsl: the UV line changed; update gpu.wrap_uvs")
    return fragment.replace(UV_LINE, "vec2 uv = fract(texCoord * mat.tilingRamp.xy);")


def shader():
    global _shader
    if _shader is not None:
        return _shader
    ensure_gpu()
    with open(SHADER_PATH, encoding="utf-8") as f:
        sec = sections(f.read())
    info = gpu.types.GPUShaderCreateInfo()
    info.typedef_source(sec["typedef"])
    varyings = gpu.types.GPUStageInterfaceInfo("parity_varyings")
    samplers = []
    for kind, *args in interface(sec["interface"]):
        if kind == "uniform_buf":
            info.uniform_buf(int(args[0]), args[1], args[2])
        elif kind == "push_constant":
            info.push_constant(args[0], args[1])
        elif kind == "vertex_in":
            info.vertex_in(int(args[0]), args[1], args[2])
        elif kind == "varying":
            varyings.smooth(args[0], args[1])
        elif kind == "sampler":
            info.sampler(int(args[0]), args[1], args[2])
            samplers.append(args[2])
        elif kind == "fragment_out":
            info.fragment_out(int(args[0]), args[1], args[2])
    info.vertex_out(varyings)
    info.vertex_source(sec["vertex"])
    info.fragment_source(sec["fragment"] if CAN_REPEAT else wrap_uvs(sec["fragment"]))
    _fields.update({n: struct_fields(sec["typedef"], n) for n in ("ParityFrame", "ParityMaterialParams")})
    _samplers[:] = samplers
    _shader = gpu.shader.create_from_info(info)
    return _shader


# ----------------------------------------------------------------------- packing
def _pack(fields, values: dict) -> bytes:
    out = b""
    for kind, name in fields:
        v = values[name]
        if kind == "mat4":
            m = Matrix(v)
            out += struct.pack("16f", *[m[r][c] for c in range(4) for r in range(4)])   # column-major
        else:
            v = list(v) + [0.0] * (4 - len(v))
            out += struct.pack("4f", *v[:4])
    return out


def frame_data(view_proj, cam_pos, perspective: bool, cam_forward, rig: LightingRig, output_linear: bool) -> bytes:
    """The per-view uniform buffer contents. rig must be in Blender world space."""
    shader()
    sun = Vector(rig.sun_direction).normalized()
    color = Vector(rig.sun_color) * rig.sun_intensity
    values = {
        "viewProj": view_proj,
        "camPos": (*cam_pos, 1.0 if perspective else 0.0),
        "camForward": (*cam_forward, 0.0),
        "sunDirection": (*sun, rig.exposure),
        "sunColor": (*color, 1.0 if output_linear else 0.0),
        "skyColor": (*rig.sky_color, 0.0),
        "groundColor": (*rig.ground_color, 0.0),
        "worldUp": (0.0, 0.0, 1.0, 0.0),                  # Blender is Z-up
    }
    return _pack(_fields["ParityFrame"], values)


def material_buffer(pm: ParityMaterial, has_texture: dict[str, bool]):
    shader()
    g = pm.get
    values = {
        "baseColorMetallic": (*g("baseColor"), g("metallic")),
        "surface": (g("roughness"), g("specular"), pm.shading_model_index, g("emissiveIntensity")),
        "emissive": (*g("emissiveColor"), g("opacity")),
        "tilingRamp": (*g("uvTiling"), g("rampSteps"), g("rampSoftness")),
        "shadowTintRim": (*g("shadowTint"), g("rimStrength")),
        "rimColorFlip": (*g("rimColor"), 1.0 if g("normalConvention") == "directx" else 0.0),
        "useTextures": tuple(1.0 if has_texture.get(k) else 0.0 for k in TEXTURE_INPUTS),
    }
    return gpu.types.GPUUniformBuf(_pack(_fields["ParityMaterialParams"], values))


# ---------------------------------------------------------------------- textures
def white_texture():
    global _white
    if _white is None:
        _white = gpu.types.GPUTexture((1, 1), format="RGBA8", data=gpu.types.Buffer("FLOAT", 4, [1, 1, 1, 1]))
    return _white


def display_lut_texture():
    """Unreal's measured display LUT (parity.shading.display) as the shader's
    displayLut: the atlas's first row at v = 0, clamped, bilinear."""
    global _display_lut
    if _display_lut is None:
        from parity.shading.display import load_lut, lut_to_atlas
        atlas = lut_to_atlas(load_lut())                                   # (33, 1089, 3)
        h, w = atlas.shape[:2]
        rgba = np.concatenate([atlas, np.ones((h, w, 1))], axis=2).astype(np.float32).ravel()
        _display_lut = gpu.types.GPUTexture((w, h), format="RGBA16F", data=gpu.types.Buffer("FLOAT", rgba.size, rgba))
    return _display_lut


def image_texture(image):
    """A GPU texture with the image's stored values, not colour managed: the
    shader decodes sRGB itself (as the Maya viewport and Unreal do), so the
    maths is identical everywhere."""
    if image is None:
        return None
    key = (image.name_full, image.filepath_raw, tuple(image.size))
    tex = _textures.get(key)
    if tex is not None:
        return tex
    w, h = image.size
    if w == 0 or h == 0:
        return None
    px = np.empty(w * h * 4, dtype=np.float32)
    image.pixels.foreach_get(px)
    tex = gpu.types.GPUTexture((w, h), format="RGBA16F", data=gpu.types.Buffer("FLOAT", w * h * 4, px))
    if CAN_REPEAT:
        tex.extend_mode("REPEAT")      # UVs outside 0..1 wrap, as in Unreal and Maya (glTF imports give V in -1..0)
    _textures[key] = tex
    return tex


def clear_texture_cache(image_name: str | None = None) -> None:
    for key in [k for k in _textures if image_name is None or k[0] == image_name]:
        del _textures[key]


def image_rgb8(image) -> np.ndarray:
    """A Blender image's pixels as uint8 RGB, top row first (what
    parity.shading.compare reads)."""
    w, h = image.size
    px = np.empty(w * h * 4, dtype=np.float32)
    image.pixels.foreach_get(px)
    return to_uint8(px.reshape(h, w, 4)[::-1, :, :3])


class MaterialDraw:
    """Uniform buffer + textures for one material, built once per change."""

    def __init__(self, pm: ParityMaterial, images: dict):
        self.textures = {k: image_texture(images.get(k)) for k in TEXTURE_INPUTS}
        self.image_names = {img.name_full for img in images.values() if img is not None}
        self.ubo = material_buffer(pm, {k: t is not None for k, t in self.textures.items()})

    def bind(self, sh) -> None:
        sh.uniform_block("mat", self.ubo)
        for name, key in zip(_samplers, TEXTURE_INPUTS):
            sh.uniform_sampler(name, self.textures[key] or white_texture())
        sh.uniform_sampler("displayLut", display_lut_texture())


def material_draw(mat) -> MaterialDraw:
    from . import materials
    if mat is None:
        return MaterialDraw(ParityMaterial("default", {}), {})
    images = {k: getattr(mat.parity, k) for k in TEXTURE_INPUTS} if materials.is_parity(mat) else {}
    return MaterialDraw(materials.read_material(mat, textures=False), images)


# ------------------------------------------------------------------------ meshes
def mesh_arrays(mesh) -> dict:
    """Per-corner vertex arrays and per-material triangle index arrays."""
    mesh.calc_loop_triangles()
    n_loops = len(mesh.loops)
    vidx = np.empty(n_loops, dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", vidx)
    co = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", co)
    pos = co.reshape(-1, 3)[vidx]
    nor = np.empty(n_loops * 3, dtype=np.float32)
    if hasattr(mesh, "corner_normals"):                    # Blender 4.1+
        mesh.corner_normals.foreach_get("vector", nor)
    else:
        mesh.calc_normals_split()
        mesh.loops.foreach_get("normal", nor)
    uv = np.zeros(n_loops * 2, dtype=np.float32)
    tan = np.tile(np.array([1.0, 0.0, 0.0, 1.0], dtype=np.float32), n_loops)
    layer = mesh.uv_layers.active
    if layer is not None:
        layer.data.foreach_get("uv", uv)
        try:
            mesh.calc_tangents(uvmap=layer.name)           # MikkTSpace; tris/quads only
            t = np.empty(n_loops * 3, dtype=np.float32)
            sign = np.empty(n_loops, dtype=np.float32)
            mesh.loops.foreach_get("tangent", t)
            mesh.loops.foreach_get("bitangent_sign", sign)
            tan = np.column_stack([t.reshape(-1, 3), sign]).ravel()
        except RuntimeError:
            pass                                           # n-gons: normal maps fall back to flat
    tris = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
    mesh.loop_triangles.foreach_get("loops", tris)
    mat_idx = np.empty(len(mesh.loop_triangles), dtype=np.int32)
    mesh.loop_triangles.foreach_get("material_index", mat_idx)
    tris = tris.reshape(-1, 3)
    groups = {int(i): np.ascontiguousarray(tris[mat_idx == i]) for i in np.unique(mat_idx)}
    return {"pos": pos, "nor": nor.reshape(-1, 3), "uv": uv.reshape(-1, 2), "tan": tan.reshape(-1, 4),
            "groups": groups}


def mesh_batches(mesh) -> list[tuple[int, object]]:
    a = mesh_arrays(mesh)
    if not len(a["pos"]):
        return []
    sh = shader()
    content = {k: np.ascontiguousarray(a[k], dtype=np.float32) for k in ("pos", "nor", "uv", "tan")}
    return [(i, batch_for_shader(sh, "TRIS", content, indices=idx)) for i, idx in a["groups"].items()]


def draw(batches_by_object, frame_ubo) -> None:
    """batches_by_object: iterable of (model matrix, [(MaterialDraw, batch)])."""
    sh = shader()
    sh.bind()
    sh.uniform_block("frame", frame_ubo)
    bound = None
    for model, items in batches_by_object:
        sh.uniform_float("model", model)
        for md, batch in items:
            if md is not bound:
                md.bind(sh)
                bound = md
            batch.draw(sh)


def draw_offscreen(off, background, batches_by_object, frame_ubo, alpha: float = 1.0) -> None:
    """Clear an offscreen to background (with alpha: 0 for a transparent
    film) and draw into it with depth testing."""
    with off.bind():
        fb = gpu.state.active_framebuffer_get()
        fb.clear(color=(*background, alpha), depth=1.0)
        gpu.state.depth_test_set("LESS_EQUAL")
        gpu.state.depth_mask_set(True)
        draw(batches_by_object, frame_ubo)
        gpu.state.depth_test_set("NONE")


def read_pixels(off) -> np.ndarray:
    """An offscreen's colour as float32 RGBA, shape (height, width, 4), bottom row first."""
    w, h = off.width, off.height
    with off.bind():
        buf = gpu.state.active_framebuffer_get().read_color(0, 0, w, h, 4, 0, "FLOAT")
    buf.dimensions = w * h * 4
    return np.array(buf, dtype=np.float32).reshape(h, w, 4)


# --------------------------------------------------------------- material ball
def ortho_ball_view():
    """The reference scene in Blender's Z-up world: an orthographic camera on
    -Y looking down +Y (the front view), width 2, framing the unit sphere."""
    view = Matrix(((1, 0, 0, 0), (0, 0, 1, 0), (0, -1, 0, -10), (0, 0, 0, 1)))    # world -> camera
    proj = Matrix(((1, 0, 0, 0), (0, 1, 0, 0), (0, 0, -2 / 99.9, -(100 + 0.1) / 99.9), (0, 0, 0, 1)))
    return proj @ view, Vector((0, -10, 0)), Vector((0, 1, 0))


def sphere_mesh(name: str = "parity_ball", segments: int = 180, rings: int = 120):
    import bmesh
    mesh = bpy.data.meshes.get(name)
    if mesh is not None:
        return mesh
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=segments, v_segments=rings, radius=1.0, calc_uvs=True)
    for f in bm.faces:
        f.smooth = True
    bm.to_mesh(mesh)
    bm.free()
    return mesh


def render_ball(pm: ParityMaterial, rig: LightingRig, size: int = 256) -> np.ndarray:
    """Render the reference material-ball scene with the viewport shader.
    Returns uint8 RGB (top row first), the format parity.shading.compare reads.
    rig is in Blender world space."""
    ensure_gpu()
    view_proj, cam_pos, forward = ortho_ball_view()
    batches = mesh_batches(sphere_mesh())
    md = MaterialDraw(pm, {})
    frame = gpu.types.GPUUniformBuf(frame_data(view_proj, cam_pos, False, forward, rig, output_linear=False))
    off = gpu.types.GPUOffScreen(size, size, format="RGBA16F")
    try:
        draw_offscreen(off, BACKGROUND, [(Matrix.Identity(4), [(md, b) for _, b in batches])], frame)
        img = read_pixels(off)
    finally:
        off.free()
    return to_uint8(img[::-1, :, :3])
