"""The "Parity" render engine: Blender's viewport runs the shader Unreal runs.

Pick Render Engine > Parity and use Rendered (or Material Preview) shading.
Every mesh is drawn with the generated Parity GLSL, lit by the scene's Parity
sun, through the rig's exposure and Unreal's measured display transform
(parity.shading.display). This is the Blender
counterpart of Maya's GLSLShader/OGSFX viewport. F12 renders the same image
from the scene camera.

The engine outputs scene-linear values and lets Blender's display transform
encode them, so set the view transform to Standard (Create Lighting Rig does).
"""
from __future__ import annotations

import bpy
import gpu as _gpu
from gpu_extras.presets import draw_texture_2d

from parity.shading.brdf import srgb_to_linear
from parity.shading.reference import BACKGROUND

from . import gpu, rig

BACKGROUND_LINEAR = tuple(float(c) for c in srgb_to_linear(BACKGROUND))


class SceneCache:
    """What the engine draws, kept between redraws. view_update() reports the
    depsgraph changes; only the affected batches and uniform buffers are
    rebuilt, and orbiting or zooming the view (a redraw with no update)
    reuses the draw list as it is."""

    def __init__(self):
        self.meshes: dict[str, list] = {}               # object key -> [(material index, batch)]
        self.mesh_users: dict[str, set] = {}            # mesh name -> object keys drawn from it
        self.materials: dict[str, gpu.MaterialDraw] = {}
        self.image_users: dict[str, set] = {}           # image name -> materials sampling it
        self.draw_list: list | None = None
        self.rig = None

    def update(self, depsgraph) -> None:
        self.draw_list = None
        self.rig = None
        for u in depsgraph.updates:
            idb = u.id
            if isinstance(idb, bpy.types.Material):
                self.materials.pop(idb.name_full, None)
            elif isinstance(idb, bpy.types.Image):
                gpu.clear_texture_cache(idb.name_full)
                for name in self.image_users.pop(idb.name_full, ()):
                    self.materials.pop(name, None)
            elif isinstance(idb, bpy.types.Object) and u.is_updated_geometry:
                self.meshes.pop(idb.name_full, None)
            elif isinstance(idb, bpy.types.Mesh):
                for key in self.mesh_users.pop(idb.name_full, ()):
                    self.meshes.pop(key, None)

    def material(self, mat) -> gpu.MaterialDraw:
        key = mat.name_full if mat else ""
        md = self.materials.get(key)
        if md is None:
            md = self.materials[key] = gpu.material_draw(mat)
            for name in md.image_names:
                self.image_users.setdefault(name, set()).add(key)
        return md

    def _batches(self, inst) -> list:
        ob = inst.object
        key = ob.name_full if not inst.is_instance else f"{ob.name_full}#{ob.data.name_full}"
        batches = self.meshes.get(key)
        if batches is None:
            mesh = ob.to_mesh() if ob.type != "MESH" else ob.data
            try:
                batches = gpu.mesh_batches(mesh)
            finally:
                if ob.type != "MESH":
                    ob.to_mesh_clear()
            self.meshes[key] = batches
            if ob.type == "MESH":
                self.mesh_users.setdefault(ob.data.name_full, set()).add(key)
        return batches

    def items(self, depsgraph) -> list:
        """[(model matrix, [(MaterialDraw, batch)])] for every drawable instance."""
        if self.draw_list is None:
            out = []
            for inst in depsgraph.object_instances:
                ob = inst.object
                if ob.type not in ("MESH", "CURVE", "SURFACE", "FONT", "META"):
                    continue
                slots = [s.material for s in ob.material_slots]
                draws = [(self.material(slots[i] if i < len(slots) else None), b) for i, b in self._batches(inst)]
                out.append((inst.matrix_world.copy(), draws))
            self.draw_list = out
        return self.draw_list

    def scene_rig(self, scene):
        if self.rig is None:
            self.rig = rig.read_rig(scene)
        return self.rig


def draw_scene(cache: SceneCache, depsgraph, off, view_proj, cam_pos, perspective, forward, frame_ubo=None,
               transparent: bool = False):
    """Draw the scene into off; returns the frame uniform buffer (pass it back
    in next time to update it instead of allocating a new one). transparent:
    the background gets alpha 0 (Film > Transparent)."""
    data = gpu.frame_data(view_proj, cam_pos, perspective, forward, cache.scene_rig(depsgraph.scene),
                          output_linear=True)
    if frame_ubo is None:
        frame_ubo = _gpu.types.GPUUniformBuf(data)
    else:
        frame_ubo.update(data)
    gpu.draw_offscreen(off, BACKGROUND_LINEAR, cache.items(depsgraph), frame_ubo, 0.0 if transparent else 1.0)
    return frame_ubo


class ParityRenderEngine(bpy.types.RenderEngine):
    bl_idname = "PARITY"
    bl_label = "Parity"
    bl_use_preview = False
    bl_use_gpu_context = True
    bl_use_shading_nodes_custom = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cache = SceneCache()
        self.offscreen = None
        self.frame_ubo = None

    def __del__(self):
        off = getattr(self, "offscreen", None)
        if off is not None:
            try:
                off.free()
            except Exception:  # noqa: BLE001  the GPU context may already be gone
                pass

    # ------------------------------------------------------------ viewport
    def view_update(self, context, depsgraph):
        self.cache.update(depsgraph)

    def view_draw(self, context, depsgraph):
        region, rv3d = context.region, context.region_data
        w, h = region.width, region.height
        # Keep the offscreen alive between redraws: freeing it right after the
        # blit can release the texture before a deferred GPU backend draws it.
        if self.offscreen is None or (self.offscreen.width, self.offscreen.height) != (w, h):
            if self.offscreen is not None:
                self.offscreen.free()
            self.offscreen = _gpu.types.GPUOffScreen(w, h, format="RGBA16F")
        view_inv = rv3d.view_matrix.inverted()
        forward = -(view_inv.to_3x3().col[2]).normalized()
        self.frame_ubo = draw_scene(self.cache, depsgraph, self.offscreen, rv3d.window_matrix @ rv3d.view_matrix,
                                    view_inv.translation, rv3d.is_perspective, forward, self.frame_ubo)
        _gpu.state.depth_test_set("NONE")
        _gpu.state.depth_mask_set(False)
        _gpu.state.blend_set("ALPHA_PREMULT")
        self.bind_display_space_shader(depsgraph.scene)
        draw_texture_2d(self.offscreen.texture_color, (0, 0), w, h)
        self.unbind_display_space_shader()
        _gpu.state.blend_set("NONE")

    # ---------------------------------------------------------------- F12
    def render(self, depsgraph):
        scene = depsgraph.scene
        cam = scene.camera
        if cam is None:
            self.report({"ERROR"}, "Parity: the scene has no camera")
            return
        scale = scene.render.resolution_percentage / 100.0
        w, h = int(scene.render.resolution_x * scale), int(scene.render.resolution_y * scale)
        cam_eval = cam.evaluated_get(depsgraph)
        proj = cam_eval.calc_matrix_camera(depsgraph, x=w, y=h, scale_x=scene.render.pixel_aspect_x,
                                           scale_y=scene.render.pixel_aspect_y)
        world = cam_eval.matrix_world
        perspective = cam_eval.data.type != "ORTHO"
        forward = -(world.to_3x3().col[2]).normalized()
        off = _gpu.types.GPUOffScreen(w, h, format="RGBA16F")
        try:
            draw_scene(SceneCache(), depsgraph, off, proj @ world.inverted(), world.translation, perspective,
                       forward, transparent=scene.render.film_transparent)
            pixels = gpu.read_pixels(off)                  # bottom row first, as the result expects
        finally:
            off.free()
        result = self.begin_result(0, 0, w, h)
        result.layers[0].passes["Combined"].rect.foreach_set(pixels.ravel())
        self.end_result(result)


# Blender hides its own panels for engines they don't list; show the common ones.
_PANEL_ENGINES = ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE", "BLENDER_RENDER")
_patched: list = []


def _compat_panels():
    for name in dir(bpy.types):
        cls = getattr(bpy.types, name)
        engines = getattr(cls, "COMPAT_ENGINES", None)
        if isinstance(engines, set) and any(e in engines for e in _PANEL_ENGINES):
            yield cls


@bpy.app.handlers.persistent
def _on_load(*_args) -> None:
    gpu.clear_texture_cache()        # textures of the previous file's images


def register():
    bpy.utils.register_class(ParityRenderEngine)
    for cls in _compat_panels():
        if "PARITY" not in cls.COMPAT_ENGINES:
            cls.COMPAT_ENGINES.add("PARITY")
            _patched.append(cls)
    bpy.app.handlers.load_pre.append(_on_load)


def unregister():
    if _on_load in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_on_load)
    gpu.clear_texture_cache()
    for cls in _patched:
        cls.COMPAT_ENGINES.discard("PARITY")
    _patched.clear()
    bpy.utils.unregister_class(ParityRenderEngine)


__all__ = ["ParityRenderEngine", "SceneCache"]
