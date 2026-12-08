"""End-to-end shot import: one call turns a Parity USD shot into game data.

    import parity_unreal
    parity_unreal.import_shot(r"D:/proj/shots/sq01/sh010/sh010.usda")

  1. validate with the same rules artists ran in Maya (stop on errors)
  2. Unreal's USD importer: static/skeletal meshes, actors, animation
  3. Parity materials: textures with correct settings + Material Instances,
     swapped into the imported mesh slots
  4. game:* data: collision, Nanite, LOD group, tags, physics, Blueprints, spawns
  5. lighting rig: MPC, directional light, manual exposure
  6. cinematics: Level Sequence with the shot camera, lens and focus
"""
from __future__ import annotations

import os

import unreal
from pxr import Usd, UsdGeom, UsdShade

from parity.config import ProjectConfig, find_config
from parity.materials import read_material
from parity.validate import validate

from . import cinematics, gameplay, lighting, materials, verify
from .compat import EAL, asset_tools, log, set_props, warn


def _usd_import(usd_path: str, folder: str, import_sequences: bool):
    options = unreal.UsdStageImportOptions()
    # one actor per prim, as the file has it (game data, transforms and material slots live on prims):
    # left alone, UE 5.8 collapses an Xform and the meshes under it into one static mesh and actor
    # and one material slot per material or GeomSubset as bound in the file: left alone, slots whose
    # importer materials look the same are merged, though their Parity materials may differ
    set_props(options, import_actors=True, import_geometry=True, import_skeletal_animations=True,
              import_level_sequences=import_sequences, import_materials=True,
              prim_path_folder_structure=False, use_prim_kinds_for_collapsing=True, kinds_to_collapse=0,
              merge_identical_material_slots=False)
    task = unreal.AssetImportTask()
    # the level import (actors and assets): left to choose, an import task takes the asset-only
    # UsdStageAssetImportFactory (UE 5.8), which brings in no actors whatever the options say
    set_props(task, filename=usd_path, destination_path=folder, automated=True, save=True,
              replace_existing=True, options=options, factory=unreal.UsdStageImportFactory())
    asset_tools().import_asset_tasks([task])
    return list(task.get_editor_property("imported_object_paths") or [])


def import_shot(usd_path: str, dest: str | None = None, force: bool = False,
                config: ProjectConfig | None = None, build_sequence: bool = True) -> dict:
    usd_path = os.path.abspath(usd_path)
    cfg = config or ProjectConfig.load(find_config(os.path.dirname(usd_path)))
    stage = Usd.Stage.Open(usd_path)
    if stage is None:
        raise RuntimeError(f"cannot open {usd_path}")

    report = validate(stage, cfg)
    log(report.to_text())
    if not report.ok and not force:
        raise RuntimeError(f"validation failed ({report.summary()}); fix in the DCC or pass force=True")

    shot_name = os.path.splitext(os.path.basename(usd_path))[0]
    dest = dest or f"{cfg.content_root}/Shots/{shot_name}"
    result = {"dest": dest, "validation": report.summary()}

    with unreal.ScopedSlowTask(5, f"Parity: importing {shot_name}") as task:
        task.make_dialog(True)

        task.enter_progress_frame(1, "USD geometry and actors")
        # Unreal's own sequence import would duplicate the shot camera; we build
        # the camera sequence ourselves but let it import other animation.
        result["imported"] = len(_usd_import(usd_path, f"{dest}/Assets", import_sequences=True))

        task.enter_progress_frame(1, "Parity materials")
        instances, by_name = {}, {}            # material prim path -> instance (one asset per name)
        for prim in stage.Traverse():
            if not prim.IsA(UsdShade.Material):
                continue
            if prim.GetName() not in by_name:
                pm = read_material(UsdShade.Material(prim))
                by_name[prim.GetName()] = materials.create_instance(
                    pm, f"{dest}/Materials", f"{dest}/Textures", cfg) if pm is not None else None
            if by_name[prim.GetName()] is not None:
                instances[str(prim.GetPath())] = by_name[prim.GetName()]
        result["materials"] = sum(mi is not None for mi in by_name.values())
        result["slots_assigned"] = materials.assign_materials(stage, instances, gameplay.ActorIndex(stage))

        task.enter_progress_frame(1, "Game data")
        result["gameplay"] = gameplay.apply_game_data(stage)

        task.enter_progress_frame(1, "Lighting rig")
        result["lighting"] = lighting.apply_rig(stage, cfg)

        task.enter_progress_frame(1, "Cinematics")
        if build_sequence:
            try:
                shot = cinematics.build_shot_sequence(stage, f"{dest}/Cinematics")
                animation = cinematics.imported_animation(f"{dest}/Assets", usd_path)
                if animation is not None:
                    cinematics.add_animation(shot, animation)
                result["sequence"] = shot.get_path_name()
            except RuntimeError as exc:
                warn(str(exc))

    # 1:1 check: does the level now hold what the file says Unreal should get?
    problems = verify.verify_stage(stage, cfg)
    result["verify"] = "level matches the file" if not problems else f"{len(problems)} difference(s), see the log"
    unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).save_current_level()
    EAL.save_directory(dest, only_if_is_dirty=True, recursive=True)
    log(f"import finished: {result}")
    return result


__all__ = ["import_shot", "UsdGeom"]
