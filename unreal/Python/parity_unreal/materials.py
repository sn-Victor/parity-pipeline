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


def slot_prims(mesh) -> dict[int, list[str]]:
    """slot index -> the mesh and GeomSubset prims the USD importer made the
    slot from (UsdMeshAssetUserData.material_slot_to_prim_paths)."""
    out: dict[int, list[str]] = {}
    try:
        user_data = mesh.get_editor_property("asset_user_data") or []
    except Exception:  # noqa: BLE001
        return out
    for data in user_data:
        try:
            table = data.get_editor_property("material_slot_to_prim_paths")
        except Exception:  # noqa: BLE001, S112  user data of another kind
            continue
        for slot, paths in table.items():
            try:
                paths = paths.get_editor_property("prim_paths")
            except Exception:  # noqa: BLE001, S110  already a list
                pass
            out.setdefault(int(slot), []).extend(str(p) for p in paths)
    return out


def _slot_materials(paths: list[str], own: dict[str, str], sources: frozenset[str], prims) -> set[str]:
    """The materials the file binds to what a slot was made from. A mesh asset
    shared by identical prims may list another prim's mesh or subsets: those
    count by their place below the mesh (the subset of the same name here)."""
    wanted = {own[p] for p in paths if p in own}
    if wanted:
        return wanted
    for p in paths:
        src = next((s for s in sources if p == s or p.startswith(s + "/")), None)
        if src is None:
            continue
        for prim in prims:
            m = own.get(str(prim.GetPath()) + p[len(src):])
            if m:
                wanted.add(m)
    return wanted


def assign_materials(stage, instances: dict[str, object], index) -> int:
    """Put the Parity Material Instances on the components that draw each mesh,
    slot by slot: slot k gets the material the file binds to the prims the
    importer made slot k from. The importer shares one mesh asset between
    identical prims and folds identical materials together, so the material
    can't go on the asset alone; each component carries its own (a skinned
    mesh's, its skeleton's skeletal mesh component). The asset gets them as
    well where every component drawing it agrees. instances: material prim
    path -> Material Instance. Returns the slots assigned."""
    from pxr import UsdGeom

    from parity.materials import binding_targets, bound_material, in_shading_network

    from .gameplay import drawn_mesh, source_prims

    drawn: dict[str, tuple[object, list]] = {}
    for prim in stage.Traverse():
        if not prim.IsA(UsdGeom.Mesh) or in_shading_network(prim):
            continue
        comp = index.render_target(prim)
        if comp is None:
            warn(f"no component draws {prim.GetPath()}; its materials were not assigned")
            continue
        drawn.setdefault(comp.get_path_name(), (comp, []))[1].append(prim)

    count, agreed = 0, {}
    for comp, prims in drawn.values():
        mesh = drawn_mesh(comp)
        if mesh is None:
            continue
        own = {}
        for prim in prims:
            for target in binding_targets(prim):
                mat = bound_material(target)
                if mat:
                    own[str(target.GetPath())] = str(mat.GetPath())
        slots = slot_prims(mesh) or ({0: [str(prims[0].GetPath())]} if len(prims) == 1 else {})
        for slot, paths in sorted(slots.items()):
            wanted = _slot_materials(paths, own, source_prims(mesh), prims)
            if len(wanted) > 1:
                warn(f"{comp.get_name()} slot {slot}: the file binds {sorted(wanted)}; left as imported")
            mi = instances.get(next(iter(wanted))) if len(wanted) == 1 else None
            if mi is None:
                continue
            comp.set_material(slot, mi)
            if comp.get_material(slot) != mi:
                warn(f"{comp.get_name()} slot {slot}: {mi.get_name()} didn't take")
                continue
            count += 1
            agreed.setdefault(mesh.get_path_name(), (mesh, {}))[1].setdefault(slot, set()).add(mi.get_path_name())

    for mesh, slots in agreed.values():
        if not isinstance(mesh, unreal.StaticMesh):
            continue                       # UE 5.8 ignores writes to a skeletal mesh's material list
        changed = False
        for slot, names in slots.items():
            if len(names) == 1:
                mi = EAL.load_asset(next(iter(names)))
                if mesh.get_material(slot) != mi:
                    mesh.set_material(slot, mi)          # writing static_materials back is ignored in UE 5.8
                    changed = True
        if changed:
            EAL.save_loaded_asset(mesh, False)
    return count
