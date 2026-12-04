"""Parity contract -> Material Instance Constant parented to the right master."""
from __future__ import annotations

import unreal

from parity.config import ProjectConfig
from parity.materials import ParityMaterial, master_path
from parity.schema import TEXTURE_INPUTS

from .compat import EAL, MEL, get_or_create, linear_color, log, set_props, warn
from .textures import import_texture

SCALARS = ("metallic", "roughness", "specular", "emissiveIntensity", "opacity", "opacityMaskClip",
           "rampSteps", "rampSoftness", "rimStrength")
VECTORS = ("baseColor", "emissiveColor", "shadowTint", "rimColor")
TEXTURES = TEXTURE_INPUTS
BLEND = {"opaque": "BLEND_OPAQUE", "masked": "BLEND_MASKED", "translucent": "BLEND_TRANSLUCENT"}


def master_for(pm: ParityMaterial, cfg: ProjectConfig):
    path = master_path(pm, cfg)            # the same rule parity.manifest predicts with
    master = EAL.load_asset(path)
    if master is None:
        raise RuntimeError(f"master material {path} missing: run parity_unreal.build_masters()")
    return master


def instance_name(material_name: str) -> str:
    """The Material Instance asset a contract material becomes."""
    return material_name if material_name.startswith("MI_") else f"MI_{material_name}"


def create_instance(pm: ParityMaterial, folder: str, texture_folder: str, cfg: ProjectConfig):
    name = instance_name(pm.name)
    mi, _ = get_or_create(name, folder, unreal.MaterialInstanceConstant,
                          unreal.MaterialInstanceConstantFactoryNew())
    MEL.set_material_instance_parent(mi, master_for(pm, cfg))
    for key in SCALARS:
        MEL.set_material_instance_scalar_parameter_value(mi, key, float(pm.get(key)))
    for key in VECTORS:
        MEL.set_material_instance_vector_parameter_value(mi, key, linear_color(pm.get(key)))
    u, v = pm.get("uvTiling")
    MEL.set_material_instance_vector_parameter_value(mi, "uvTiling", unreal.LinearColor(u, v, 0.0, 0.0))
    for slot in TEXTURES:
        if not pm.get(slot):
            continue
        resolved = pm.resolved_textures.get(slot)
        if not resolved:
            warn(f"{pm.name}: {slot} {pm.get(slot)!r} did not resolve; left at default")
            continue
        tex = import_texture(resolved, texture_folder, slot, pm.get("normalConvention"))
        MEL.set_material_instance_texture_parameter_value(mi, slot, tex)

    mode = pm.get("opacityMode")
    if mode != "opaque":
        overrides = mi.get_editor_property("base_property_overrides")
        set_props(overrides, override_blend_mode=True,
                  blend_mode=getattr(unreal.BlendMode, BLEND[mode]))
        if mode == "masked":
            set_props(overrides, override_opacity_mask_clip_value=True,
                      opacity_mask_clip_value=float(pm.get("opacityMaskClip")))
        set_props(mi, base_property_overrides=overrides)
    MEL.update_material_instance(mi)
    EAL.save_loaded_asset(mi)
    log(f"material {mi.get_path_name()} <- {pm.prim_path}")
    return mi


def assign_by_slot_name(asset_folder: str, instances: dict[str, object]) -> int:
    """Swap the importer's UsdPreviewSurface materials for Parity instances.
    Unreal names imported material slots/assets after the USD material prim,
    so the match is by name."""
    count = 0
    for path in EAL.list_assets(asset_folder, recursive=True, include_folder=False):
        asset = EAL.load_asset(path)
        if isinstance(asset, unreal.StaticMesh):
            slots = asset.get_editor_property("static_materials")
        elif isinstance(asset, unreal.SkeletalMesh):
            slots = asset.get_editor_property("materials")
        else:
            continue
        changed = False
        for i, slot in enumerate(slots):
            current = slot.get_editor_property("material_interface")
            # UE 5.8 names a USD mesh's slots by index ("0"); the importer's material keeps the prim's name
            names = {str(slot.get_editor_property("material_slot_name"))}
            if current:
                names.add(current.get_name())
            match = next((mi for key, mi in instances.items() if key in names or f"MI_{key}" in names), None)
            if not match or current == match:
                continue
            if isinstance(asset, unreal.StaticMesh):
                asset.set_material(i, match)       # writing static_materials back is ignored in UE 5.8
                if asset.get_material(i) != match:
                    warn(f"{asset.get_name()} slot {i}: {match.get_name()} didn't take")
                    continue
            else:
                slot.set_editor_property("material_interface", match)
            changed = True
            count += 1
        if changed:
            if isinstance(asset, unreal.SkeletalMesh):
                asset.set_editor_property("materials", slots)
            EAL.save_loaded_asset(asset, False)
    return count
