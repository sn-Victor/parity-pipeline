"""The Parity menu and the Game Data panel (maya.cmds, no Qt dependency)."""
from __future__ import annotations

from maya import cmds, mel

from parity.schema import COLLISION_TYPES, LOD_GROUPS, SPAWN_TYPES

from . import gamedata, rig, shader

MENU = "parityMenu"
PANEL = "parityGameDataWindow"


def install_menu():
    if cmds.about(batch=True):          # mayapy / batch: no main window to hang a menu on
        return
    if cmds.menu(MENU, exists=True):
        cmds.deleteUI(MENU)
    main = mel.eval("$tmp = $gMainWindow")
    cmds.menu(MENU, parent=main, label="Parity", tearOff=True)
    cmds.menuItem(label="Create Parity Material on Selection", command=lambda *_: _create_material())
    cmds.menuItem(label="Create Lighting Rig", command=lambda *_: rig.create_rig())
    cmds.menuItem(label="Sync Viewport Rig", command=lambda *_: (rig.install_sync(), rig.sync()))
    cmds.menuItem(divider=True)
    cmds.menuItem(label="Game Data...", command=lambda *_: open_game_data())
    cmds.menuItem(divider=True)
    cmds.menuItem(label="Export Selection to USD...", command=lambda *_: _export_dialog())
    cmds.menuItem(label="Import Parity USD (e.g. from Blender)...", command=lambda *_: _import_dialog())
    cmds.menuItem(label="Look-dev Check Selected Material", command=lambda *_: _lookdev_selected())


def open_game_data():
    """The Qt panel (parity_maya.qt_panel); the cmds one where Qt can't load."""
    try:
        from . import qt_panel
    except ImportError as exc:
        cmds.warning(f"Parity: Qt panel unavailable ({exc}); opening the basic one")
        return game_data_panel()
    return qt_panel.show()


def _create_material():
    sel = cmds.ls(selection=True)
    name = cmds.promptDialog(title="Parity Material", message="Name:", text="MI_New",
                             button=["OK", "Cancel"], defaultButton="OK", cancelButton="Cancel")
    if name != "OK":
        return
    shader.create_material(cmds.promptDialog(query=True, text=True), assign_to=sel or None)


def _lookdev_selected():
    from . import lookdev
    sel = cmds.ls(selection=True)
    nodes = [n for n in sel if shader.is_parity_material(n)]
    if not nodes:
        for obj in sel:
            for shape in cmds.listRelatives(obj, shapes=True, fullPath=True) or []:
                m = shader.material_for_mesh(shape)
                if m:
                    nodes.append(m)
    if not nodes:
        cmds.warning("Select a Parity material or a mesh using one")
        return
    for n in dict.fromkeys(nodes):
        lookdev.check_material(n)


def _import_dialog():
    from . import importer
    files = cmds.fileDialog2(fileFilter="USD (*.usda *.usd *.usdc)", dialogStyle=2, fileMode=1)
    if files:
        importer.import_usd(files[0])


def _export_dialog():
    from . import export
    files = cmds.fileDialog2(fileFilter="USD ASCII (*.usda);;USD (*.usd)", dialogStyle=2, fileMode=0)
    if not files:
        return
    cams = [c for c in cmds.ls(selection=True, long=True)
            if cmds.listRelatives(c, shapes=True, type="camera")]
    report = export.export_usd(files[0], selection=True, camera=cams[0] if cams else None)
    title = "Parity export: passed" if report.ok else "Parity export: needs fixes"
    cmds.confirmDialog(title=title, message=report.summary() + "\n\nSee the Script Editor and the .parity.html report.",
                       button=["OK"])


# --------------------------------------------------------------------- panel
def game_data_panel():
    if cmds.window(PANEL, exists=True):
        cmds.deleteUI(PANEL)
    cmds.window(PANEL, title="Parity Game Data", widthHeight=(360, 380))
    cmds.columnLayout(adjustableColumn=True, rowSpacing=6, columnOffset=("both", 8))
    cmds.text(label="Applies to the selected transforms.", align="left")
    cmds.textFieldGrp("pgdBlueprint", label="Blueprint", placeholderText="/Game/Blueprints/BP_Door",
                      columnWidth2=(90, 250))
    cmds.optionMenuGrp("pgdCollision", label="Collision", columnWidth2=(90, 200))
    for c in COLLISION_TYPES:
        cmds.menuItem(label=c)
    cmds.optionMenuGrp("pgdLod", label="LOD Group", columnWidth2=(90, 200))
    for c in LOD_GROUPS:
        cmds.menuItem(label=c)
    cmds.optionMenuGrp("pgdSpawn", label="Spawn Point", columnWidth2=(90, 200))
    for c in SPAWN_TYPES:
        cmds.menuItem(label=c)
    cmds.checkBoxGrp("pgdFlags", numberOfCheckBoxes=3, label="", labelArray3=("Nanite", "Physics", "Shadow"),
                     valueArray3=(False, False, True), columnWidth4=(90, 80, 80, 80))
    cmds.floatFieldGrp("pgdMass", label="Mass (kg)", value1=0.0, columnWidth2=(90, 100))
    cmds.textFieldGrp("pgdTags", label="Tags", placeholderText="Interactable, Door.Locked", columnWidth2=(90, 250))
    cmds.textFieldGrp("pgdBp", label="BP overrides", placeholderText="OpenAngle=95, RequiredKey=Key_Vault",
                      columnWidth2=(90, 250))
    cmds.rowLayout(numberOfColumns=3)
    cmds.button(label="Apply", width=110, command=lambda *_: _apply_panel())
    cmds.button(label="Load from selected", width=130, command=lambda *_: _load_panel())
    cmds.button(label="Clear", width=80, command=lambda *_: gamedata.clear_game_data(cmds.ls(selection=True)))
    cmds.showWindow(PANEL)


def _parse_value(text: str):
    for cast in (int, float):
        try:
            return cast(text)
        except ValueError:
            pass
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    return text


def _apply_panel():
    sel = cmds.ls(selection=True, type="transform")
    if not sel:
        cmds.warning("Select transforms to tag")
        return
    nanite, physics, shadow = cmds.checkBoxGrp("pgdFlags", query=True, valueArray3=True)
    values = {
        "collision": cmds.optionMenuGrp("pgdCollision", query=True, value=True),
        "lodGroup": cmds.optionMenuGrp("pgdLod", query=True, value=True),
        "spawnPoint": cmds.optionMenuGrp("pgdSpawn", query=True, value=True),
        "nanite": nanite, "simulatePhysics": physics, "castShadow": shadow,
        "mass": cmds.floatFieldGrp("pgdMass", query=True, value1=True),
    }
    bp = cmds.textFieldGrp("pgdBlueprint", query=True, text=True).strip()
    if bp:
        values["blueprint"] = bp
    tags = [t.strip() for t in cmds.textFieldGrp("pgdTags", query=True, text=True).split(",") if t.strip()]
    if tags:
        values["tags"] = tags
    for pair in cmds.textFieldGrp("pgdBp", query=True, text=True).split(","):
        if "=" in pair:
            k, v = (x.strip() for x in pair.split("=", 1))
            values[f"bp_{k}"] = _parse_value(v)
    gamedata.set_game_data(sel, **values)
    print(f"[Parity] tagged {len(sel)} object(s)")


def _load_panel():
    sel = cmds.ls(selection=True, type="transform")
    if not sel:
        return
    data = gamedata.read_game_data(sel[0])
    cmds.textFieldGrp("pgdBlueprint", edit=True, text=data.get("game:blueprint", ""))
    for ctrl, key, default in (("pgdCollision", "game:collision", "none"), ("pgdLod", "game:lodGroup", "None"),
                               ("pgdSpawn", "game:spawnPoint", "none")):
        cmds.optionMenuGrp(ctrl, edit=True, value=data.get(key, default))
    cmds.checkBoxGrp("pgdFlags", edit=True, valueArray3=(
        bool(data.get("game:nanite", False)), bool(data.get("game:simulatePhysics", False)),
        bool(data.get("game:castShadow", True))))
    cmds.floatFieldGrp("pgdMass", edit=True, value1=float(data.get("game:mass", 0.0)))
    cmds.textFieldGrp("pgdTags", edit=True, text=", ".join(data.get("game:tags", [])))
    bp = {k[len("game:bp:"):]: v for k, v in data.items() if k.startswith("game:bp:")}
    cmds.textFieldGrp("pgdBp", edit=True, text=", ".join(f"{k}={v}" for k, v in bp.items()))
