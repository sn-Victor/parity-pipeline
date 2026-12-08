"""Render Material Instances on the parity material ball in Unreal.

The scene is parity.shading.reference's: a sphere filling an orthographic view,
seen down the camera axis, lit by the rig. The sun is a directional light and
the rig's hemisphere is a sky light with a cubemap that is SkyColor above the
horizon and GroundColor below: that environment has exactly the irradiance the
shading library's hemi(N) term gives. (UE 5.8's captured-scene sky light
captured nothing from a sky dome here, so the cubemap is written as a long-lat
HDR and imported.) The scene is built far above the level, and the ball and
the sun use their own lighting channel, so the level's lights don't reach the
ball (its sky lights still would: they have no channels).

Two images per material, both compared with the reference by
`parity compare-unreal` (parity.shading.compare.compare_unreal):

  <name>_unreal_hdr.pfm   linear scene colour, before exposure and tonemapping:
                          the shading itself, through the reference's tonemap
  <name>_unreal.png       Unreal's final image: adds the engine's tonemapper

The stylized master runs the shared shader code, so its linear image should
match the reference to rounding. The lit master uses Unreal's own lighting,
so its residual measures how far the DCC viewports' approximation of Default
Lit is from the engine.

Shaders, the cubemap and the sky light need the editor to run frames, so
capture_materials renders from a Slate tick callback and returns at once:

    from parity_unreal import lookdev
    lookdev.capture_materials(["/Game/Materials/MI_Crate"], "D:/lookdev")
"""
from __future__ import annotations

import array
import math
import os
import time

import unreal

from parity.config import ProjectConfig
from parity.convert import convert_direction
from parity.hdr import write_hemisphere_hdr, write_pfm
from parity.schema import LightingRig

from .compat import EAL, MATERIAL_LIBRARY, actor_subsystem, asset_tools, linear_color, log, set_props, warn
from .lighting import set_mpc_values, sun_rotation

ORIGIN = unreal.Vector(0.0, 0.0, 100000.0)   # 1 km above the level
BALL_RADIUS = 50.0                           # cm; the orthographic view is one ball wide
CAMERA_DISTANCE = 5000.0
HEMISPHERE = "T_ParityHemisphere"
_BALL = {}


def _world():
    return unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()


def ball_mesh(rings: int = 128, segments: int = 256):
    """A transient UV sphere of BALL_RADIUS, fine enough that interpolated
    normals are the analytic ones to well under a pixel (the engine's
    /Engine/BasicShapes/Sphere has 559 vertices, which bends the bands of the
    stylized model)."""
    key = (rings, segments)
    if key in _BALL:
        return _BALL[key]
    mesh = unreal.StaticMesh()
    desc = mesh.create_static_mesh_description()
    group = desc.create_polygon_group()
    desc.reserve_new_vertices((rings - 1) * segments + 2)
    desc.reserve_new_vertex_instances((rings - 1) * segments + 2)

    def vertex(x, y, z):
        v = desc.create_vertex()
        desc.set_vertex_position(v, unreal.Vector(x * BALL_RADIUS, y * BALL_RADIUS, z * BALL_RADIUS))
        return desc.create_vertex_instance(v)

    top = vertex(0.0, 0.0, 1.0)
    grid = []
    for i in range(1, rings):
        theta = math.pi * i / rings
        st, ct = math.sin(theta), math.cos(theta)
        grid.append([vertex(st * math.cos(2 * math.pi * j / segments), st * math.sin(2 * math.pi * j / segments), ct)
                     for j in range(segments)])
    bottom = vertex(0.0, 0.0, -1.0)
    # counter-clockwise seen from outside, which is what Unreal treats as front-facing
    for j in range(segments):
        k = (j + 1) % segments
        desc.create_triangle(group, [top, grid[0][k], grid[0][j]])
        desc.create_triangle(group, [bottom, grid[-1][j], grid[-1][k]])
        for r in range(rings - 2):
            a, b, c, d = grid[r][j], grid[r][k], grid[r + 1][k], grid[r + 1][j]
            desc.create_triangle(group, [a, b, c])
            desc.create_triangle(group, [a, c, d])
    mesh.build_from_static_mesh_descriptions([desc], False, False)   # a full build computes the normals
    _BALL[key] = mesh
    return mesh


def hemisphere_cubemap(rig: LightingRig, cfg: ProjectConfig):
    """The rig's sky/ground hemisphere as a TextureCube (re-imported each time,
    so it follows the rig)."""
    folder = cfg.lighting_mpc.rsplit("/", 1)[0]
    hdr = write_hemisphere_hdr(os.path.join(unreal.Paths.project_saved_dir(), f"{HEMISPHERE}.hdr"),
                               rig.sky_color, rig.ground_color)
    task = unreal.AssetImportTask()
    set_props(task, filename=hdr, destination_path=folder, automated=True, replace_existing=True, save=True)
    asset_tools().import_asset_tasks([task])
    cube = EAL.load_asset(f"{folder}/{HEMISPHERE}")
    if not isinstance(cube, unreal.TextureCube):
        raise RuntimeError(f"importing {hdr} gave {cube}, not a TextureCube")
    return cube


def _channel(comp) -> None:
    """Lighting channel 2 only: the look-dev sun lights the ball and nothing else."""
    channels = unreal.LightingChannels()
    set_props(channels, channel0=False, channel1=False, channel2=True)
    set_props(comp, lighting_channels=channels)


def _post_process(comp, exposure: float) -> None:
    """Manual exposure at the rig's EV; nothing on top of the shading that the
    reference doesn't have (no Lumen, AO, bloom, vignette, lens flares)."""
    pps = comp.get_editor_property("post_process_settings")
    values = dict(auto_exposure_method=unreal.AutoExposureMethod.AEM_MANUAL, auto_exposure_bias=exposure,
                  auto_exposure_apply_physical_camera_exposure=False,
                  dynamic_global_illumination_method=unreal.DynamicGlobalIlluminationMethod.NONE,
                  reflection_method=unreal.ReflectionMethod.NONE, ambient_occlusion_intensity=0.0,
                  bloom_intensity=0.0, vignette_intensity=0.0, lens_flare_intensity=0.0, motion_blur_amount=0.0)
    for key, value in values.items():
        set_props(pps, **{f"override_{key}": True, key: value})
    set_props(comp, post_process_settings=pps)


class LookdevScene:
    """The ball, the rig's sun and hemisphere, and an orthographic capture.
    rig is in the coordinates of a stage with up_axis (the reference's ball
    scene is Y-up: a Y-up rig is used as it is)."""

    def __init__(self, rig: LightingRig | None = None, up_axis: str = "Y", cfg: ProjectConfig | None = None):
        self.rig = rig or LightingRig()
        self.up_axis = up_axis
        self.cfg = cfg or ProjectConfig()
        self.actors = []
        self.saved = None

    def _spawn(self, cls, location, rotation=None):
        actor = actor_subsystem().spawn_actor_from_class(cls, location, rotation or unreal.Rotator(0.0, 0.0, 0.0))
        self.actors.append(actor)
        return actor

    def build(self) -> LookdevScene:
        rig = self.rig
        to_light = convert_direction(rig.sun_direction, self.up_axis)
        mpc = EAL.load_asset(self.cfg.lighting_mpc)
        if mpc is None:
            raise RuntimeError(f"{self.cfg.lighting_mpc} missing: run parity_unreal.build_masters()")
        # the level's own values come back in destroy(): the stylized master reads them
        world = _world()
        self.saved = (mpc, {n: MATERIAL_LIBRARY.get_vector_parameter_value(world, mpc, n)
                            for n in ("SunDirection", "SunColor", "SkyColor", "GroundColor")},
                      MATERIAL_LIBRARY.get_scalar_parameter_value(world, mpc, "SunIntensity"))
        set_mpc_values(mpc, rig, to_light)

        sun = self._spawn(unreal.DirectionalLight, ORIGIN, sun_rotation(to_light))
        light = sun.get_component_by_class(unreal.DirectionalLightComponent)
        light.set_mobility(unreal.ComponentMobility.MOVABLE)
        light.set_intensity(rig.sun_intensity)
        light.set_light_color(linear_color(rig.sun_color))
        light.set_cast_shadows(False)      # a convex ball shadows itself exactly where N.L < 0
        set_props(light, light_source_angle=rig.sun_angle)
        _channel(light)

        sky = self._spawn(unreal.SkyLight, ORIGIN)
        self.sky = sky.get_component_by_class(unreal.SkyLightComponent)
        self.sky.set_mobility(unreal.ComponentMobility.MOVABLE)
        set_props(self.sky, source_type=unreal.SkyLightSourceType.SLS_SPECIFIED_CUBEMAP,
                  lower_hemisphere_is_black=False, real_time_capture=False, intensity=1.0)
        self.sky.set_cubemap(hemisphere_cubemap(rig, self.cfg))
        self.sky.set_cast_shadows(False)

        ball = self._spawn(unreal.StaticMeshActor, ORIGIN)
        self.ball = ball.static_mesh_component
        self.ball.set_mobility(unreal.ComponentMobility.MOVABLE)
        self.ball.set_static_mesh(ball_mesh())
        self.ball.set_cast_shadow(False)
        _channel(self.ball)

        # The reference camera looks down ball -Z with +Y up and +X right; through
        # the Y-up axis conversion that is Unreal -Y with +Z up and +X right.
        cap = self._spawn(unreal.SceneCapture2D, ORIGIN + unreal.Vector(0.0, CAMERA_DISTANCE, 0.0),
                          unreal.Rotator(roll=0.0, pitch=0.0, yaw=-90.0))
        self.camera = cap.capture_component2d
        set_props(self.camera, projection_type=unreal.CameraProjectionMode.ORTHOGRAPHIC,
                  ortho_width=2.0 * BALL_RADIUS, capture_every_frame=False, capture_on_movement=False,
                  primitive_render_mode=unreal.SceneCapturePrimitiveRenderMode.PRM_USE_SHOW_ONLY_LIST)
        # show_only_actors can't be set from Python (template-only property): use the function
        self.camera.show_only_actor_components(ball)
        _post_process(self.camera, rig.exposure)
        self.recapture()
        return self

    def recapture(self) -> None:
        """The sky light processes its cubemap on a later frame."""
        self.sky.recapture_sky()

    def capture(self, material, out_dir: str, name: str, size: int = 256) -> dict:
        os.makedirs(out_dir, exist_ok=True)
        self.ball.set_material(0, material)
        world = _world()
        hdr = unreal.RenderingLibrary.create_render_target2d(world, size, size,
                                                             unreal.TextureRenderTargetFormat.RTF_RGBA32F)
        set_props(self.camera, texture_target=hdr, capture_source=unreal.SceneCaptureSource.SCS_SCENE_COLOR_HDR)
        self.camera.capture_scene()
        hdr_path = os.path.join(out_dir, f"{name}_unreal_hdr.pfm")
        values = array.array("f")
        for c in unreal.RenderingLibrary.read_render_target_raw(world, hdr, False):   # top row first
            values.extend((c.r, c.g, c.b))
        write_pfm(hdr_path, size, size, values)
        ldr = unreal.RenderingLibrary.create_render_target2d(world, size, size,
                                                             unreal.TextureRenderTargetFormat.RTF_RGBA8)
        set_props(self.camera, texture_target=ldr, capture_source=unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR)
        self.camera.capture_scene()
        unreal.RenderingLibrary.export_render_target(world, ldr, out_dir, f"{name}_unreal.png")
        return {"hdr": hdr_path, "png": os.path.join(out_dir, f"{name}_unreal.png")}

    def destroy(self) -> None:
        for actor in self.actors:
            actor_subsystem().destroy_actor(actor)
        self.actors = []
        if self.saved:
            mpc, vectors, intensity = self.saved
            for name, value in vectors.items():
                MATERIAL_LIBRARY.set_vector_parameter_value(_world(), mpc, name, value)
            MATERIAL_LIBRARY.set_scalar_parameter_value(_world(), mpc, "SunIntensity", intensity)
            self.saved = None


def capture_materials(materials, out_dir: str, size: int = 256, rig: LightingRig | None = None,
                      up_axis: str = "Y", on_done=None, settle_seconds: float = 2.0, names=None):
    """Render each Material Instance (asset or path) on the ball into out_dir,
    from a Slate tick callback: shaders and the cubemap compile and the sky
    light processes it before the first image. on_done(results) gets
    {name: {"hdr", "png"}}, or {"error": traceback}. Returns at once."""
    import traceback
    materials = [EAL.load_asset(m) if isinstance(m, str) else m for m in materials]
    names = names or [m.get_name() for m in materials]
    scene = LookdevScene(rig, up_axis).build()
    state = {"t0": time.time(), "ticks": 0, "ready": False}

    def tick(_dt):
        state["ticks"] += 1
        if time.time() - state["t0"] < settle_seconds or state["ticks"] < 30:
            return
        if not state["ready"]:
            # shaders and the cubemap's texture are compiled; give the sky light frames to process it
            unreal.AutomationLibrary.finish_loading_before_screenshot()
            scene.recapture()
            state.update(ready=True, t0=time.time(), ticks=0)
            return
        unreal.unregister_slate_post_tick_callback(state["handle"])
        try:
            results = {name: scene.capture(m, out_dir, name, size) for name, m in zip(names, materials)}
            log(f"look-dev: {len(results)} material(s) captured in {out_dir}")
        except Exception:  # noqa: BLE001  reported to the caller
            results = {"error": traceback.format_exc()}
            warn(results["error"])
        finally:
            scene.destroy()
        if on_done:
            on_done(results)

    state["handle"] = unreal.register_slate_post_tick_callback(tick)
    return scene


def capture_material(mi_path: str, out_dir: str | None = None, size: int = 256) -> str:
    """Capture one Material Instance (Tools > Parity > Look-dev capture); the
    images arrive a couple of seconds later. Returns the folder."""
    out_dir = out_dir or os.path.join(unreal.Paths.project_saved_dir(), "Parity")
    capture_materials([mi_path], out_dir, size)
    return out_dir


__all__ = ["LookdevScene", "ball_mesh", "capture_material", "capture_materials", "hemisphere_cubemap"]
