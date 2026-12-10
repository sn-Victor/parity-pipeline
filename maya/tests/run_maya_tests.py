"""Parity tests that run inside Maya (no pytest needed).

    mayapy maya/tests/run_maya_tests.py --out OUT_DIR [--only NAME ...]

Writes OUT_DIR/results.json and exits 1 if anything failed. tests/test_maya.py
runs this when Maya is installed (PARITY_MAYAPY, or the newest mayapy found).

What is proven here: a scene built the way a Maya artist builds it (Maya's own
materials, textures through file nodes, per-face assignments) reaches Unreal
looking the way Maya shows it. The check cases (run_maya_checks.py) prove the
other direction: Parity files survive a round trip through Maya.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
for p in (REPO, os.path.join(REPO, "maya")):
    if p not in sys.path:
        sys.path.insert(0, p)


def _maya():
    """maya.cmds, initializing Maya when run from mayapy. Returns (cmds, standalone)."""
    try:
        from maya import cmds
        cmds.about(version=True)
        return cmds, False
    except (ImportError, AttributeError, RuntimeError):
        # headless Maya makes a QGuiApplication, which can't hold widgets: a QApplication made
        # first (off-screen) is the one Maya uses, so the Qt panel can be tested here too
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        if os.name == "nt":                      # the off-screen platform has no fonts of its own
            os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))
        try:
            from PySide6 import QtWidgets
        except ImportError:
            QtWidgets = None
        if QtWidgets is not None and QtWidgets.QApplication.instance() is None:
            global _QT_APP
            _QT_APP = QtWidgets.QApplication(sys.argv[:1])
        import maya.standalone
        maya.standalone.initialize(name="python")
        from maya import cmds
        return cmds, True


cmds, STANDALONE = _maya()

import numpy as np
from parity_maya import export, shader
from pxr import Usd, UsdShade

from parity.config import ProjectConfig
from parity.images import ImageReadError, read_image, save_png
from parity.manifest import build_manifest
from parity.materials import bound_material, find_contract_shader, read_material

ARGS = sys.argv[1:]


def _arg(name, default=None):
    return ARGS[ARGS.index(name) + 1] if name in ARGS else default


OUT = os.path.abspath(_arg("--out", os.path.join(tempfile.gettempdir(), "parity_maya_tests")))
ONLY = [ARGS[i + 1] for i, a in enumerate(ARGS) if a == "--only"]
CFG = ProjectConfig()            # Y-up, cm, 24 fps: Maya's defaults

TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


class Skip(Exception):
    pass


def fresh_scene(rendering_space: str = "ACEScg") -> None:
    """An empty scene in the project's convention (Y-up, cm, 24 fps), colour
    managed in Maya's default rendering space unless told otherwise."""
    cmds.file(new=True, force=True)
    cmds.upAxis(axis="y", rotateView=True)
    cmds.currentUnit(linear="cm", time="film")
    cmds.colorManagementPrefs(edit=True, cmEnabled=True)
    cmds.colorManagementPrefs(edit=True, renderingSpaceName=rendering_space)


# ACEScg -> linear Rec.709, as published with ACES (the colour a swatch in Maya's
# default rendering space is in Unreal's)
ACESCG_TO_REC709 = ((1.70505, -0.62179, -0.08326), (-0.13026, 1.14080, -0.01055), (-0.02400, -0.12897, 1.15297))


def rec709(rgb, weight: float = 1.0) -> tuple:
    return tuple(weight * sum(m * c for m, c in zip(row, rgb)) for row in ACESCG_TO_REC709)


def texture(name: str, pixels) -> str:
    path = os.path.join(OUT, "tex", name).replace("\\", "/")
    save_png(path, np.asarray(pixels, np.float32), 8)
    return path


PLACE2D = ("coverage", "translateFrame", "rotateFrame", "mirrorU", "mirrorV", "stagger", "wrapU", "wrapV",
           "repeatUV", "offset", "rotateUV", "noiseUV", "vertexUvOne", "vertexUvTwo", "vertexUvThree",
           "vertexCameraOne")


def file_node(path: str, colour_space: str) -> str:
    """A file texture wired to its place2dTexture the way Hypershade wires it."""
    f = cmds.shadingNode("file", asTexture=True, isColorManaged=True)
    p = cmds.shadingNode("place2dTexture", asUtility=True)
    for a in PLACE2D:
        cmds.connectAttr(f"{p}.{a}", f"{f}.{a}", force=True)
    cmds.connectAttr(f"{p}.outUV", f"{f}.uv", force=True)
    cmds.connectAttr(f"{p}.outUvFilterSize", f"{f}.uvFilterSize", force=True)
    cmds.setAttr(f"{f}.fileTextureName", path, type="string")
    cmds.setAttr(f"{f}.ignoreColorSpaceFileRules", 1)
    cmds.setAttr(f"{f}.colorSpace", colour_space, type="string")
    return f


def assign(node: str, members) -> str:
    sg = cmds.sets(renderable=True, noSurfaceShader=True, empty=True, name=f"{node}SG")
    cmds.connectAttr(f"{node}.outColor", f"{sg}.surfaceShader", force=True)
    cmds.sets(members, edit=True, forceElement=sg)
    return sg


def close(a, b, tol=1e-3) -> bool:
    a, b = np.atleast_1d(np.asarray(a, float)), np.atleast_1d(np.asarray(b, float))
    return a.shape == b.shape and bool(np.all(np.abs(a - b) <= tol))


class Contract:
    """The Parity contract bound to one prim of an exported stage."""

    def __init__(self, stage: Usd.Stage, path: str):
        prim = stage.GetPrimAtPath(path)
        assert prim, f"{path} is not in the export"
        mat = bound_material(prim)
        self.name = mat.GetPrim().GetName() if mat else None
        assert mat is None or find_contract_shader(mat) is not None, f"{path}: {self.name} has no Parity contract"
        self.pm = read_material(mat) if mat else None

    def value(self, key):
        return self.pm.get(key)

    def expect(self, problems: list, label: str, **want) -> None:
        for key, value in want.items():
            got = self.value(key)
            same = close(got, value) if isinstance(value, (float, tuple)) else got == value
            if not same:
                problems.append(f"{label} {key}: {got!r}, Maya shows {value!r}")


# ------------------------------------------------------------------- tests
@test
def maya_materials_reach_unreal_as_maya_shows_them():
    """standardSurface with textures, lambert, blinn, a per-face split and an
    unassigned mesh: every material gets the contract with the values Maya
    renders (colours from ACEScg in Unreal's Rec.709), textures relative to
    the file, roughness packed into ORM, the bump2d normal map kept."""
    fresh_scene()
    ramp = np.linspace(0.2, 0.8, 16, dtype=np.float32).reshape(4, 4, 1)
    base = texture("crate_base.png", np.concatenate([ramp, 1.0 - ramp, np.full_like(ramp, 0.5)], axis=2))
    rough = texture("crate_rough.png", ramp)
    normal = texture("crate_normal.png", np.tile(np.array([0.5, 0.5, 1.0], np.float32), (4, 4, 1)))

    crate = cmds.polyCube(name="crate")[0]
    ss = cmds.shadingNode("standardSurface", asShader=True, name="M_Crate")
    cmds.setAttr(f"{ss}.base", 1.0)
    cmds.connectAttr(f"{file_node(base, 'sRGB')}.outColor", f"{ss}.baseColor", force=True)
    cmds.setAttr(f"{ss}.metalness", 0.25)
    cmds.connectAttr(f"{file_node(rough, 'Raw')}.outColorR", f"{ss}.specularRoughness", force=True)
    bump = cmds.shadingNode("bump2d", asUtility=True)
    cmds.setAttr(f"{bump}.bumpInterp", 1)                               # tangent-space normals
    cmds.connectAttr(f"{file_node(normal, 'Raw')}.outAlpha", f"{bump}.bumpValue", force=True)
    cmds.connectAttr(f"{bump}.outNormal", f"{ss}.normalCamera", force=True)
    assign(ss, crate)

    panel = cmds.polyPlane(name="panel", subdivisionsX=1, subdivisionsY=1)[0]
    cmds.move(300, 0, 0, panel)
    lam = cmds.shadingNode("lambert", asShader=True, name="M_Panel")
    cmds.setAttr(f"{lam}.color", 0.5, 0.4, 0.3, type="double3")       # colours inside both gamuts
    cmds.setAttr(f"{lam}.diffuse", 0.8)
    assign(lam, panel)

    split = cmds.polyCube(name="split")[0]
    cmds.move(-300, 0, 0, split)
    blinn = cmds.shadingNode("blinn", asShader=True, name="M_Blinn")
    cmds.setAttr(f"{blinn}.color", 0.6, 0.3, 0.2, type="double3")
    cmds.setAttr(f"{blinn}.diffuse", 0.8)
    paint = cmds.shadingNode("standardSurface", asShader=True, name="M_Paint")
    cmds.setAttr(f"{paint}.base", 0.8)
    cmds.setAttr(f"{paint}.baseColor", 0.3, 0.4, 0.6, type="double3")
    cmds.setAttr(f"{paint}.metalness", 1.0)
    cmds.setAttr(f"{paint}.specularRoughness", 0.3)
    assign(blinn, f"{split}.f[0:1]")
    assign(paint, f"{split}.f[2:5]")

    plain = cmds.polySphere(name="plain")[0]                            # lambert1: no material
    cmds.move(0, 300, 0, plain)

    out = os.path.join(OUT, "maya_materials.usda")
    export.export_usd(out, selection=False, report_html=False, config=CFG)
    stage = Usd.Stage.Open(out)
    problems = []

    crate_m = Contract(stage, "/crate")
    if crate_m.name != "M_Crate":
        problems.append(f"/crate is bound to {crate_m.name}, not M_Crate")
    if crate_m.pm:
        crate_m.expect(problems, "M_Crate", baseColorTexture="tex/crate_base.png", baseColor=(1.0, 1.0, 1.0),
                       metallic=0.25, normalTexture="tex/crate_normal.png", normalConvention="opengl")
        orm = crate_m.value("ormTexture") or ""
        packed = os.path.join(OUT, orm)
        if not orm or os.path.isabs(orm) or not os.path.isfile(packed):
            problems.append(f"M_Crate ormTexture {orm!r}: not a packed texture next to the file")
        else:
            try:
                pixels, _ = read_image(packed)
                g = pixels[:, :, 1] * (crate_m.value("roughness") or 1.0)
                if not close(g, ramp[:, :, 0], 1.0 / 255 + 1e-4):
                    problems.append("M_Crate: the ORM's roughness channel isn't the roughness texture")
            except ImageReadError as exc:
                problems.append(f"M_Crate: can't read the packed ORM back ({exc})")

    Contract(stage, "/panel").expect(problems, "M_Panel", baseColor=rec709((0.5, 0.4, 0.3), 0.8), specular=0.0)

    slots = {}
    for subset in UsdShade.MaterialBindingAPI(stage.GetPrimAtPath("/split")).GetMaterialBindSubsets():
        c = Contract(stage, str(subset.GetPath()))
        slots[c.name] = (c, len(subset.GetIndicesAttr().Get() or []))
    if sorted(slots) != ["M_Blinn", "M_Paint"]:
        problems.append(f"/split slots {sorted(slots)}, Maya assigns M_Blinn and M_Paint per face")
    else:
        if (slots["M_Blinn"][1], slots["M_Paint"][1]) != (2, 4):
            problems.append(f"/split faces per slot {slots['M_Blinn'][1]}/{slots['M_Paint'][1]}, Maya has 2/4")
        slots["M_Blinn"][0].expect(problems, "M_Blinn", baseColor=rec709((0.6, 0.3, 0.2), 0.8))
        slots["M_Paint"][0].expect(problems, "M_Paint", baseColor=rec709((0.3, 0.4, 0.6), 0.8), metallic=1.0,
                                   roughness=0.3)

    if Contract(stage, "/plain").name is not None:
        problems.append("/plain has only lambert1 (no material) but is bound to one")
    leftovers = [str(p.GetPath()) for p in stage.Traverse()
                 if p.GetName() in ("mtl", "Looks", "initialShadingGroup")
                 or (p.IsA(UsdShade.Material) and find_contract_shader(UsdShade.Material(p)) is None)]
    if leftovers:
        problems.append(f"mayaUSD's own materials left in the export: {leftovers}")

    slots_in_manifest = {k: v["mesh"].get("materials") for k, v in build_manifest(stage, CFG)["actors"].items()
                         if "mesh" in v}
    return problems, {"manifest_slots": slots_in_manifest, "export": out}


@test
def parity_materials_keep_their_per_face_assignments():
    """Two Parity materials on one mesh, per face: both reach Unreal as slots
    (the exporter used to bind only the mesh's first material)."""
    fresh_scene()
    tile = cmds.polyCube(name="tile")[0]
    shader.create_material("MI_Grout", assign_to=[f"{tile}.f[0:1]"], baseColor=(0.3, 0.3, 0.3), roughness=0.9)
    shader.create_material("MI_Tile", assign_to=[f"{tile}.f[2:5]"], baseColor=(0.8, 0.7, 0.5), roughness=0.4)
    out = os.path.join(OUT, "parity_per_face.usda")
    export.export_usd(out, selection=False, report_html=False, config=CFG)
    stage = Usd.Stage.Open(out)
    problems, slots = [], {}
    for subset in UsdShade.MaterialBindingAPI(stage.GetPrimAtPath("/tile")).GetMaterialBindSubsets():
        c = Contract(stage, str(subset.GetPath()))
        slots[c.name] = (c, len(subset.GetIndicesAttr().Get() or []))
    if sorted(slots) != ["MI_Grout", "MI_Tile"]:
        return [f"/tile slots {sorted(slots)}, Maya assigns MI_Grout and MI_Tile per face"], {"export": out}
    if (slots["MI_Grout"][1], slots["MI_Tile"][1]) != (2, 4):
        problems.append(f"/tile faces per slot {slots['MI_Grout'][1]}/{slots['MI_Tile'][1]}, Maya has 2/4")
    slots["MI_Grout"][0].expect(problems, "MI_Grout", baseColor=(0.3, 0.3, 0.3), roughness=0.9)
    slots["MI_Tile"][0].expect(problems, "MI_Tile", baseColor=(0.8, 0.7, 0.5), roughness=0.4)
    return problems, {"export": out}


@test
def arnold_and_openpbr_materials_reach_unreal_as_maya_shows_them():
    """aiStandardSurface (which mayaUSD writes no network for) with a textured
    base colour, a roughness map and a DirectX normal map through aiNormalMap;
    openPBRSurface (whose colour mayaUSD gamma-shifts) with plain values."""
    fresh_scene()
    try:
        cmds.loadPlugin("mtoa", quiet=True)
    except RuntimeError as exc:
        raise Skip(f"Arnold (mtoa) isn't installed: {exc}") from exc
    ramp = np.linspace(0.1, 0.9, 16, dtype=np.float32).reshape(4, 4, 1)
    base = texture("arnold_base.png", np.tile(np.array([0.7, 0.5, 0.3], np.float32), (4, 4, 1)))
    rough = texture("arnold_rough.png", ramp)
    normal = texture("arnold_normal.png", np.tile(np.array([0.5, 0.5, 1.0], np.float32), (4, 4, 1)))

    arnold = cmds.polyCube(name="arnold")[0]
    ai = cmds.shadingNode("aiStandardSurface", asShader=True, name="M_Arnold")
    cmds.setAttr(f"{ai}.base", 0.9)
    cmds.connectAttr(f"{file_node(base, 'sRGB')}.outColor", f"{ai}.baseColor", force=True)
    cmds.setAttr(f"{ai}.metalness", 0.6)
    cmds.connectAttr(f"{file_node(rough, 'Raw')}.outColorR", f"{ai}.specularRoughness", force=True)
    nmap = cmds.shadingNode("aiNormalMap", asUtility=True)
    cmds.setAttr(f"{nmap}.invertY", 1)                                   # a DirectX map
    cmds.connectAttr(f"{file_node(normal, 'Raw')}.outColor", f"{nmap}.input", force=True)
    cmds.connectAttr(f"{nmap}.outValue", f"{ai}.normalCamera", force=True)
    assign(ai, arnold)

    pbr = cmds.polyCube(name="openpbr")[0]
    cmds.move(300, 0, 0, pbr)
    op = cmds.shadingNode("openPBRSurface", asShader=True, name="M_OpenPBR")
    cmds.setAttr(f"{op}.baseWeight", 0.9)
    cmds.setAttr(f"{op}.baseColor", 0.5, 0.4, 0.3, type="double3")
    cmds.setAttr(f"{op}.baseMetalness", 0.4)
    cmds.setAttr(f"{op}.specularRoughness", 0.45)
    assign(op, pbr)

    out = os.path.join(OUT, "arnold_openpbr.usda")
    export.export_usd(out, selection=False, report_html=False, config=CFG)
    stage = Usd.Stage.Open(out)
    problems = []
    a = Contract(stage, "/arnold")
    if a.name != "M_Arnold":
        problems.append(f"/arnold is bound to {a.name}, not M_Arnold")
    else:
        a.expect(problems, "M_Arnold", baseColorTexture="tex/arnold_base.png", baseColor=(0.9, 0.9, 0.9),
                 metallic=0.6, normalTexture="tex/arnold_normal.png", normalConvention="directx")
        orm = a.value("ormTexture") or ""
        if not orm or os.path.isabs(orm) or not os.path.isfile(os.path.join(OUT, orm)):
            problems.append(f"M_Arnold ormTexture {orm!r}: not a packed texture next to the file")
    Contract(stage, "/openpbr").expect(problems, "M_OpenPBR", baseColor=rec709((0.5, 0.4, 0.3), 0.9),
                                       metallic=0.4, roughness=0.45)
    return problems, {"export": out}


@test
def colours_in_a_rec709_scene_reach_unreal_unchanged():
    """With Maya's rendering space set to linear Rec.709 (Unreal's), a colour
    swatch goes across as it is."""
    fresh_scene("scene-linear Rec.709-sRGB")
    cube = cmds.polyCube(name="cube")[0]
    ss = cmds.shadingNode("standardSurface", asShader=True, name="M_Linear")
    cmds.setAttr(f"{ss}.base", 1.0)
    cmds.setAttr(f"{ss}.baseColor", 0.9, 0.1, 0.1, type="double3")
    assign(ss, cube)
    out = os.path.join(OUT, "rec709.usda")
    export.export_usd(out, selection=False, report_html=False, config=CFG)
    problems = []
    Contract(Usd.Stage.Open(out), "/cube").expect(problems, "M_Linear", baseColor=(0.9, 0.1, 0.1))
    return problems, {"export": out}


@test
def rotation_keys_turn_the_way_the_file_does():
    """A hinge keyed 0 -> -95 degrees in the file: mayaUSD keys it 0 -> 265
    (the same pose) and Maya swung the door the long way round; halfway it must
    be at -47.5, as USD's linear interpolation and Unreal have it."""
    from pxr import Gf, UsdGeom

    from parity_maya import importer
    fresh_scene()
    path = os.path.join(OUT, "hinge.usda")
    stage = Usd.Stage.CreateNew(path)
    UsdGeom.SetStageUpAxis(stage, "Y")
    UsdGeom.SetStageMetersPerUnit(stage, 0.01)
    stage.SetStartTimeCode(1)
    stage.SetEndTimeCode(41)
    stage.SetDefaultPrim(UsdGeom.Xform.Define(stage, "/World").GetPrim())
    hinge = UsdGeom.Xform.Define(stage, "/World/Hinge")
    hinge.AddTranslateOp().Set(Gf.Vec3d(-55, 0, 0))
    rot = hinge.AddRotateYOp(opSuffix="open")
    for frame, angle in ((1, 0.0), (41, -95.0)):
        rot.Set(angle, frame)
    UsdGeom.Mesh.Define(stage, "/World/Hinge/Panel").CreatePointsAttr([(0, 0, 0), (110, 0, 0), (0, 210, 0)])
    stage.Save()
    result = importer.import_usd(path)
    node = importer.dag_path("/World/Hinge")
    problems = []
    for frame, want in ((1, 0.0), (21, -47.5), (41, -95.0)):
        cmds.currentTime(frame)
        got = cmds.getAttr(f"{node}.rotateY")
        if abs(got - want) > 1e-3:
            problems.append(f"frame {frame}: rotateY {got:.3f}, the file has {want}")
    return problems, {"rotation_keys_unwrapped": result["rotation_keys_unwrapped"]}


@test
def an_imported_shot_exports_again_as_the_same_shot():
    """Import a shot, export the scene with no options: the same shot name,
    sequence and camera reach Unreal (they ride on the imported camera). And a
    texture on another drive than the output keeps an absolute path instead of
    failing (Windows has no relative path across drives)."""
    from parity.config import ProjectConfig
    from parity.manifest import build_manifest, diff_manifests
    from parity_maya import export, importer, shader
    fresh_scene()
    cube = cmds.polyCube(name="Crate", width=100, height=100, depth=100)[0]
    shader.create_material("MI_Crate", assign_to=[cube], baseColor=(0.6, 0.4, 0.2))
    cam = cmds.camera(name="ShotCam")[0]
    cmds.setAttr(f"{cam}.translate", 0, 50, 600)
    first = os.path.join(OUT, "shot_first.usda")
    export.export_usd(first, selection=False, shot="sh042", sequence="sq09", camera=cam, frame_range=(1001, 1010))
    fresh_scene()
    importer.import_usd(first)
    again = os.path.join(OUT, "shot_again.usda")
    export.export_usd(again, selection=False, frame_range=(1001, 1010))
    a, b = Usd.Stage.Open(first), Usd.Stage.Open(again)
    problems = diff_manifests(build_manifest(a, ProjectConfig()), build_manifest(b, ProjectConfig()))
    shot = dict(b.GetRootLayer().customLayerData.get("parity", {}))
    if (shot.get("shot"), shot.get("sequence")) != ("sh042", "sq09"):
        problems.append(f"re-export's shot data {shot}")
    # another drive than the texture
    tex = texture("drive_check", [[(200, 100, 50)]])
    node = next(iter(shader.all_materials()), None)
    if node:
        shader.set_value(node, "baseColorTexture", tex)
        other = "Z:/" if os.path.splitdrive(tex)[0].upper() != "Z:" else "Y:/"
        got = shader.read_material(node, texture_root=other).get("baseColorTexture")
        if os.path.normcase(os.path.abspath(got)) != os.path.normcase(os.path.abspath(tex)):
            problems.append(f"texture on another drive: {got!r}, not {tex!r}")
    return problems, {"shot": shot}


@test
def qt_game_data_panel_writes_and_reads_the_contract():
    """Parity > Game Data in Qt: the form writes the selection's game data,
    reads it back, refuses a value the validator would reject, and its Validate
    tab lists the exported selection's issues. The panel is drawn to PNGs."""
    try:
        from PySide6 import QtWidgets
    except ImportError:
        try:
            from PySide2 import QtWidgets
        except ImportError as exc:
            raise Skip(f"no PySide: {exc}") from exc
    if not isinstance(QtWidgets.QApplication.instance(), QtWidgets.QApplication):
        raise Skip("no QApplication (headless Maya made a QGuiApplication)")
    from parity_maya import gamedata, qt_panel
    fresh_scene()
    crate = cmds.polyCube(name="Crate")[0]
    cmds.select(crate)
    panel = qt_panel.GameDataPanel()
    panel.resize(460, 620)
    want = {"game:collision": "box", "game:tags": ["Interactable", "Door.Locked"], "game:mass": 12.5,
            "game:blueprint": "/Game/BP/BP_Crate", "game:bp:OpenAngle": 95}
    panel.form.set_values(want)
    problems = []
    if panel.apply() != 1:
        problems.append(f"apply tagged nothing: {panel.status.text()}")
    got = gamedata.read_game_data(cmds.ls(crate, long=True)[0])
    for key, value in want.items():
        if got.get(key) != value:
            problems.append(f"{key}: Maya has {got.get(key)!r}, the panel set {value!r}")
    panel.grab().save(os.path.join(OUT, "qt_panel_game_data.png"))
    panel.form.set_values({})
    if panel.load() != got or panel.form.values() != want:
        problems.append(f"load didn't bring back what apply wrote: {panel.form.values()}")
    panel.form.fields["game:blueprint"].setText("BP_Crate")           # not an object path
    if "game:blueprint" not in panel.form.check() or panel.apply() != 0:
        problems.append("a Blueprint that isn't an Unreal object path was applied")
    report = panel.validate_selection()
    if not report.get("summary") or panel.issues.rowCount() != len(report["issues"]):
        problems.append(f"Validate tab: {report}")
    panel.grab().save(os.path.join(OUT, "qt_panel_validate.png"))
    return problems, {"issues": len(report.get("issues", [])), "summary": report.get("summary")}


@test
def area_lights_reach_unreal_at_their_size():
    """A Maya area light is 2 x 2 at scale 1: scaled (50, 25) it is a 100 x 50
    cm rect light in Unreal, and a 200 x 100 rect light imported comes back the
    same size."""
    from parity_maya import importer
    fresh_scene()
    xf = cmds.shadingNode("areaLight", asLight=True)
    cmds.rename(xf, "Panel")
    cmds.setAttr("Panel.scale", 50, 25, 1)
    out = os.path.join(OUT, "area_light.usda")
    export.export_usd(out, selection=False, report_html=False, config=CFG)
    stage = Usd.Stage.Open(out)
    problems = []
    light = stage.GetPrimAtPath("/Panel")
    size = (light.GetAttribute("inputs:width").Get(), light.GetAttribute("inputs:height").Get())
    if not close(size, (100.0, 50.0)):
        problems.append(f"exported area light is {size}, Maya shows 100 x 50")
    scale = build_manifest(stage, CFG)["actors"]["/Panel"]["scale"]
    if not close(scale, (1.0, 1.0, 1.0)):
        problems.append(f"exported area light keeps scale {scale}; its size belongs in width and height")

    fresh_scene()
    importer.import_usd(out)
    got = tuple(cmds.getAttr("|Panel.scale")[0])
    if not close(got, (50.0, 25.0, 1.0)):
        problems.append(f"imported 100 x 50 rect light has scale {got}, Maya needs (50, 25, 1)")
    return problems, {"export": out}


# ------------------------------------------------------------------- runner
def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    results, failed = [], 0
    for fn in TESTS:
        if ONLY and fn.__name__ not in ONLY:
            continue
        t0 = time.time()
        try:
            problems, info = fn()
            status, detail = ("FAIL", "\n".join(problems)) if problems else ("PASS", "")
        except Skip as exc:
            status, detail, info = "SKIP", str(exc), {}
        except Exception:  # noqa: BLE001  one test's failure must not hide the others
            status, detail, info = "FAIL", traceback.format_exc(), {}
        failed += status == "FAIL"
        results.append({"test": fn.__name__, "status": status, "detail": detail, "info": info,
                        "seconds": round(time.time() - t0, 2)})
        print(f"[{status}] {fn.__name__}" + (f"\n    {detail}" if detail else ""))
    try:
        mayausd = cmds.pluginInfo("mayaUsdPlugin", query=True, version=True)
    except RuntimeError:
        mayausd = None
    with open(os.path.join(OUT, "results.json"), "w", encoding="utf-8") as f:
        json.dump({"maya": cmds.about(version=True), "mayaUSD": mayausd, "results": results}, f, indent=2,
                  default=str)
    print(f"{len(results) - failed}/{len(results)} passed or skipped; results in {OUT}")
    return failed


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    if STANDALONE:
        import maya.standalone
        maya.standalone.uninitialize()
    os._exit(1 if code else 0)
