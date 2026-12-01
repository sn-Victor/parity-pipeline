"""Parity UI: material, object and light panels, the 3D View sidebar tab,
operators, and File > Import/Export entries."""
from __future__ import annotations

import os

import bpy
from bpy.props import BoolProperty, StringProperty
from bpy_extras.io_utils import ExportHelper, ImportHelper

from parity.schema import TEXTURE_INPUTS

from . import gamedata, materials, rig

GROUPS = (
    ("Surface", ("shadingModel", "baseColor", "baseColorTexture", "metallic", "roughness", "specular",
                 "ormTexture", "uvTiling")),
    ("Normal", ("normalTexture", "normalConvention")),
    ("Emission", ("emissiveColor", "emissiveIntensity", "emissiveTexture")),
    ("Opacity", ("opacityMode", "opacity", "opacityMaskClip")),
    ("Stylized", ("rampSteps", "rampSoftness", "shadowTint", "rimStrength", "rimColor")),
    ("Unreal", ("unrealMaster",)),
)


def _report_validation(op, report):
    if report.ok:
        op.report({"INFO"}, f"Parity export passed: {report.summary()}")
    else:
        op.report({"WARNING"}, f"Parity export needs fixes: {report.summary()} (see the .parity.html report)")


# ------------------------------------------------------------------ operators
class PARITY_OT_create_rig(bpy.types.Operator):
    bl_idname = "parity.create_rig"
    bl_label = "Create Lighting Rig"
    bl_description = "Create the Parity sun and set colour management to Standard (like Maya's Raw)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = rig.create_rig(context.scene)
        self.report({"INFO"}, f"Parity rig: {obj.name}")
        return {"FINISHED"}


class PARITY_OT_fix_color_management(bpy.types.Operator):
    bl_idname = "parity.fix_color_management"
    bl_label = "Use Standard View Transform"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        changed = rig.setup_color_management(context.scene)
        self.report({"INFO"}, f"changed: {', '.join(changed) or 'nothing'}")
        return {"FINISHED"}


class PARITY_OT_create_material(bpy.types.Operator):
    bl_idname = "parity.create_material"
    bl_label = "Create Parity Material on Selection"
    bl_options = {"REGISTER", "UNDO"}
    name: StringProperty(name="Name", default="MI_New")

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        mat = materials.create_material(self.name, [o for o in context.selected_objects if o.type == "MESH"])
        self.report({"INFO"}, f"created {mat.name}")
        return {"FINISHED"}


class PARITY_OT_from_principled(bpy.types.Operator):
    bl_idname = "parity.from_principled"
    bl_label = "Convert Principled BSDF"
    bl_description = "Copy this material's Principled BSDF (values and textures) into the Parity contract"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return getattr(context, "material", None) is not None

    def execute(self, context):
        materials.convert_to_parity(context.material)
        return {"FINISHED"}


class PARITY_OT_sync_preview(bpy.types.Operator):
    bl_idname = "parity.sync_preview"
    bl_label = "Rebuild EEVEE/Cycles Preview"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return materials.is_parity(getattr(context, "material", None))

    def execute(self, context):
        context.material[materials.MANAGED] = True
        materials.sync_preview(context.material)
        return {"FINISHED"}


class PARITY_OT_copy_game_data(bpy.types.Operator):
    bl_idname = "parity.copy_game_data"
    bl_label = "Copy to Selected"
    bl_description = "Copy the active object's game data to the other selected objects"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        n = gamedata.copy_game_data(context.active_object, context.selected_objects)
        self.report({"INFO"}, f"game data copied to {n} object(s)")
        return {"FINISHED"}


class PARITY_OT_clear_game_data(bpy.types.Operator):
    bl_idname = "parity.clear_game_data"
    bl_label = "Clear Game Data"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        for obj in context.selected_objects:
            gamedata.clear_game_data(obj)
        return {"FINISHED"}


class PARITY_OT_bp_override_add(bpy.types.Operator):
    bl_idname = "parity.bp_override_add"
    bl_label = "Add Blueprint Override"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        g = context.active_object.parity_game
        item = g.bp_overrides.add()
        item.name = "Property"
        g.bp_index = len(g.bp_overrides) - 1
        return {"FINISHED"}


class PARITY_OT_bp_override_remove(bpy.types.Operator):
    bl_idname = "parity.bp_override_remove"
    bl_label = "Remove Blueprint Override"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        g = context.active_object.parity_game
        if 0 <= g.bp_index < len(g.bp_overrides):
            g.bp_overrides.remove(g.bp_index)
            g.bp_index = max(0, g.bp_index - 1)
        return {"FINISHED"}


class PARITY_OT_export(bpy.types.Operator, ExportHelper):
    """Export to USD with the Parity contract and validate it"""
    bl_idname = "parity.export_usd"
    bl_label = "Export Parity USD"
    filename_ext = ".usda"
    filter_glob: StringProperty(default="*.usda;*.usd;*.usdc", options={"HIDDEN"})
    selection_only: BoolProperty(name="Selection Only", default=False)
    animation: BoolProperty(name="Animation", default=True)

    def execute(self, context):
        from . import export
        report = export.export_usd(self.filepath, selection=self.selection_only, animation=self.animation,
                                   context=context)
        context.scene.parity.export_path = self.filepath
        _report_validation(self, report)
        return {"FINISHED"}


class PARITY_OT_export_quick(bpy.types.Operator):
    bl_idname = "parity.export_quick"
    bl_label = "Export"
    bl_description = "Export to the scene's Parity export path and validate"

    def execute(self, context):
        from . import export
        sp = context.scene.parity
        report = export.export_usd(sp.export_path, selection=sp.selection_only, context=context)
        _report_validation(self, report)
        return {"FINISHED"}


class PARITY_OT_import(bpy.types.Operator, ImportHelper):
    """Import a Parity USD (Maya, Blender or sample data) with materials and game data"""
    bl_idname = "parity.import_usd"
    bl_label = "Import Parity USD"
    filename_ext = ".usda"
    filter_glob: StringProperty(default="*.usda;*.usd;*.usdc", options={"HIDDEN"})

    def execute(self, context):
        from . import importer
        r = importer.import_usd(self.filepath, context=context)
        self.report({"INFO"}, f"{r['objects']} objects, {r['materials']} Parity materials, {r['tagged']} tagged")
        return {"FINISHED"}


class PARITY_OT_lookdev(bpy.types.Operator):
    bl_idname = "parity.lookdev_check"
    bl_label = "Look-dev Check"
    bl_description = "Compare the active material's viewport shading with the reference renderer (ΔE2000)"

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.active_material is not None

    def execute(self, context):
        from . import lookdev
        result = lookdev.check_material(context.active_object.active_material)
        self.report({"INFO"} if result.passed else {"WARNING"}, result.summary())
        return {"FINISHED"}


# --------------------------------------------------------------------- panels
class PARITY_PT_material(bpy.types.Panel):
    bl_label = "Parity"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "material"

    @classmethod
    def poll(cls, context):
        return getattr(context, "material", None) is not None

    def draw_header(self, context):
        self.layout.prop(context.material.parity, "enabled", text="")

    def draw(self, context):
        mat = context.material
        p = mat.parity
        layout = self.layout
        layout.use_property_split = True
        if not p.enabled:
            layout.label(text="Exported by converting the Principled BSDF.", icon="INFO")
            layout.operator("parity.from_principled", icon="SHADING_TEXTURE")
            return
        for title, keys in GROUPS:
            if title == "Stylized" and p.shadingModel != "stylized":
                continue
            box = layout.box()
            box.label(text=title)
            for key in keys:
                if key in ("opacity", "opacityMaskClip") and p.opacityMode == "opaque":
                    continue
                if key in TEXTURE_INPUTS:
                    box.template_ID(p, key, open="image.open")
                else:
                    box.prop(p, key)
        row = layout.row()
        row.prop(p, "sync_preview")
        row.operator("parity.sync_preview", text="", icon="FILE_REFRESH")


class PARITY_UL_bp_overrides(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "name", text="", emboss=False)
        row.prop(item, "kind", text="")
        row.prop(item, item.VALUE_PROPS[item.kind], text="")


def draw_game_data(layout, obj):
    g = obj.parity_game
    layout.use_property_split = True
    layout.prop(g, "blueprint", text="Blueprint")
    if obj.type == "MESH":
        layout.prop(g, "collision")
        layout.prop(g, "lodGroup", text="LOD Group")
        layout.prop(g, "nanite")
    layout.prop(g, "spawnPoint", text="Spawn Point")
    col = layout.column(heading="Actor")
    col.prop(g, "castShadow", text="Cast Shadow")
    col.prop(g, "simulatePhysics", text="Simulate Physics")
    sub = col.column()
    sub.active = g.simulatePhysics
    sub.prop(g, "mass", text="Mass (kg)")
    layout.prop(g, "tags", text="Tags")
    layout.use_property_split = False
    layout.label(text="Blueprint overrides (game:bp:*)")
    row = layout.row()
    row.template_list("PARITY_UL_bp_overrides", "", g, "bp_overrides", g, "bp_index", rows=2)
    col = row.column(align=True)
    col.operator("parity.bp_override_add", text="", icon="ADD")
    col.operator("parity.bp_override_remove", text="", icon="REMOVE")
    row = layout.row(align=True)
    row.operator("parity.copy_game_data", icon="COPYDOWN")
    row.operator("parity.clear_game_data", icon="X")


class PARITY_PT_object_game(bpy.types.Panel):
    bl_label = "Parity Game Data"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "object"

    @classmethod
    def poll(cls, context):
        return context.object is not None

    def draw(self, context):
        draw_game_data(self.layout, context.object)


class PARITY_PT_light(bpy.types.Panel):
    bl_label = "Parity Rig"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "data"

    @classmethod
    def poll(cls, context):
        return isinstance(context.light, bpy.types.SunLight) if hasattr(context, "light") and context.light else False

    def draw_header(self, context):
        self.layout.prop(context.light.parity, "is_sun", text="")

    def draw(self, context):
        p = context.light.parity
        layout = self.layout
        layout.use_property_split = True
        layout.active = p.is_sun
        layout.label(text="Sun colour and Strength are the rig's sun colour and intensity.")
        layout.prop(p, "skyColor")
        layout.prop(p, "groundColor")
        layout.prop(p, "exposure")


class _SidebarPanel:
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Parity"


class PARITY_PT_sidebar(_SidebarPanel, bpy.types.Panel):
    bl_label = "Parity"

    def draw(self, context):
        scene = context.scene
        layout = self.layout
        col = layout.column(align=True)
        col.operator("parity.create_rig", icon="LIGHT_SUN")
        col.operator("parity.create_material", icon="MATERIAL")
        col.operator("parity.lookdev_check", icon="SHADING_RENDERED")
        if scene.render.engine != "PARITY":
            layout.label(text="Render engine Parity = Unreal's shader", icon="INFO")
        if not rig.color_management_ok(scene):
            layout.operator("parity.fix_color_management", icon="ERROR")


class PARITY_PT_sidebar_game(_SidebarPanel, bpy.types.Panel):
    bl_label = "Game Data"
    bl_parent_id = "PARITY_PT_sidebar"

    @classmethod
    def poll(cls, context):
        return context.active_object is not None

    def draw(self, context):
        draw_game_data(self.layout, context.active_object)


class PARITY_PT_sidebar_shot(_SidebarPanel, bpy.types.Panel):
    bl_label = "Shot and Export"
    bl_parent_id = "PARITY_PT_sidebar"

    def draw(self, context):
        sp = context.scene.parity
        layout = self.layout
        layout.use_property_split = True
        layout.prop(sp, "shot")
        layout.prop(sp, "sequence")
        layout.prop(sp, "camera")
        layout.prop(sp, "export_path", text="File")
        layout.prop(sp, "selection_only")
        layout.operator("parity.export_quick", icon="EXPORT")
        if sp.export_path:
            report = os.path.splitext(bpy.path.abspath(sp.export_path))[0] + ".parity.html"
            if os.path.isfile(report):
                layout.operator("wm.url_open", text="Open Validation Report", icon="HELP").url = \
                    "file:///" + report.replace(os.sep, "/")


def _menu_export(self, context):
    self.layout.operator(PARITY_OT_export.bl_idname, text="Parity USD (.usda)")


def _menu_import(self, context):
    self.layout.operator(PARITY_OT_import.bl_idname, text="Parity USD (.usda)")


CLASSES = (
    PARITY_OT_create_rig, PARITY_OT_fix_color_management, PARITY_OT_create_material, PARITY_OT_from_principled,
    PARITY_OT_sync_preview, PARITY_OT_copy_game_data, PARITY_OT_clear_game_data, PARITY_OT_bp_override_add,
    PARITY_OT_bp_override_remove, PARITY_OT_export, PARITY_OT_export_quick, PARITY_OT_import, PARITY_OT_lookdev,
    PARITY_PT_material, PARITY_UL_bp_overrides, PARITY_PT_object_game, PARITY_PT_light, PARITY_PT_sidebar,
    PARITY_PT_sidebar_game, PARITY_PT_sidebar_shot,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_file_export.append(_menu_export)
    bpy.types.TOPBAR_MT_file_import.append(_menu_import)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(_menu_import)
    bpy.types.TOPBAR_MT_file_export.remove(_menu_export)
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
