"""Tools > Parity menu in the Unreal Editor."""
from __future__ import annotations

import unreal

ENTRIES = [
    ("BuildMasters", "Build Master Materials", "import parity_unreal; parity_unreal.build_masters(force=True)"),
    ("ImportShot", "Import Parity Shot...",
     "import parity_unreal.menu as m; m.import_dialog()"),
    ("CaptureSelected", "Look-dev Capture Selected Material",
     "import parity_unreal.menu as m; m.capture_selected()"),
]


def register():
    menus = unreal.ToolMenus.get()
    tools = menus.find_menu("LevelEditor.MainMenu.Tools")
    if tools is None:
        return
    section = "Parity"
    tools.add_section(section, "Parity")
    for name, label, command in ENTRIES:
        entry = unreal.ToolMenuEntry(name=f"Parity.{name}", type=unreal.MultiBlockType.MENU_ENTRY)
        entry.set_label(label)
        entry.set_string_command(unreal.ToolMenuStringCommandType.PYTHON, "", command)
        tools.add_menu_entry(section, entry)
    menus.refresh_all_widgets()


def import_dialog():
    import parity_unreal
    paths = unreal.DesktopPlatformLibrary.open_file_dialog("Parity USD shot", "", "", "USD|*.usd;*.usda;*.usdc") \
        if hasattr(unreal, "DesktopPlatformLibrary") else None
    if not paths:
        unreal.log_warning("[Parity] use parity_unreal.import_shot(r'<path to shot.usda>') from the Python console")
        return
    parity_unreal.import_shot(paths[0])


def capture_selected():
    from . import lookdev
    for asset in unreal.EditorUtilityLibrary.get_selected_assets():
        if isinstance(asset, unreal.MaterialInstance):
            lookdev.capture_material(asset.get_path_name())
