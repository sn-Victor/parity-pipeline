"""Small helpers that smooth over Unreal Python API differences between 5.x versions."""
from __future__ import annotations

import unreal

MEL = unreal.MaterialEditingLibrary
EAL = unreal.EditorAssetLibrary
# UKismetMaterialLibrary: Python strips the Kismet prefix (unreal.MaterialLibrary in 5.8)
MATERIAL_LIBRARY = getattr(unreal, "MaterialLibrary", None) or getattr(unreal, "KismetMaterialLibrary", None)


def log(msg: str) -> None:
    unreal.log(f"[Parity] {msg}")


def warn(msg: str) -> None:
    unreal.log_warning(f"[Parity] {msg}")


def asset_tools():
    return unreal.AssetToolsHelpers.get_asset_tools()


def set_props(obj, **props) -> None:
    """set_editor_property for each item; unknown properties are logged, not fatal,
    so one renamed property in a new engine version doesn't break the import."""
    for key, value in props.items():
        try:
            obj.set_editor_property(key, value)
        except Exception as exc:  # noqa: BLE001
            warn(f"{type(obj).__name__}.{key} not set: {exc}")


def get_or_create(name: str, folder: str, cls, factory):
    path = f"{folder}/{name}"
    if EAL.does_asset_exist(path):
        asset = EAL.load_asset(path)
        if isinstance(asset, cls):
            return asset, False
    EAL.make_directory(folder)
    return asset_tools().create_asset(name, folder, cls, factory), True


def actor_subsystem():
    return unreal.get_editor_subsystem(unreal.EditorActorSubsystem)


def static_mesh_subsystem():
    try:
        return unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    except Exception:  # noqa: BLE001  (UE < 5.1)
        return unreal.EditorStaticMeshLibrary


def add_root_track(sequence, track_class):
    """UE 5.2 renamed add_master_track -> add_track."""
    if hasattr(sequence, "add_track"):
        return sequence.add_track(track_class)
    return sequence.add_master_track(track_class)


def section_channels(section):
    if hasattr(section, "get_all_channels"):
        return list(section.get_all_channels())
    channels = []
    for cls in ("MovieSceneScriptingDoubleChannel", "MovieSceneScriptingFloatChannel"):
        if hasattr(unreal, cls):
            channels += list(section.get_channels_by_type(getattr(unreal, cls)))
    return channels


def binding_id(sequence, binding):
    if hasattr(sequence, "get_portable_binding_id"):
        return sequence.get_portable_binding_id(sequence, binding)
    return sequence.get_binding_id(binding)


def add_key(channel, frame: float, value: float) -> None:
    channel.add_key(unreal.FrameNumber(int(round(frame))), float(value), 0.0,
                    unreal.MovieSceneTimeUnit.DISPLAY_RATE)


def linear_color(rgb, a: float = 1.0):
    return unreal.LinearColor(float(rgb[0]), float(rgb[1]), float(rgb[2]), float(a))
