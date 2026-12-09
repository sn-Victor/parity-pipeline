"""Import the Maya and Unreal packages against stub `maya`/`unreal` modules.

This can't test behaviour (that needs the real applications), but it catches
syntax errors, bad imports and references to things the core doesn't export,
so DCC code can't silently rot in CI.
"""
import importlib
import json
import sys
import types
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]

MAYA_MODULES = ["parity_maya", "parity_maya.shader", "parity_maya.rig", "parity_maya.gamedata", "parity_maya.importer",
                "parity_maya.lights", "parity_maya.surfaces",
                "parity_maya.export", "parity_maya.lookdev", "parity_maya.playblast", "parity_maya.ui"]
UNREAL_MODULES = ["parity_unreal", "parity_unreal.compat", "parity_unreal.textures", "parity_unreal.masters",
                  "parity_unreal.materials", "parity_unreal.gameplay", "parity_unreal.lighting",
                  "parity_unreal.cinematics", "parity_unreal.importer", "parity_unreal.lookdev", "parity_unreal.playblast", "parity_unreal.editorial", "parity_unreal.panel",
                  "parity_unreal.verify", "parity_unreal.menu", "parity_unreal.matching"]


BLENDER_MODULES = ["parity_blender", "parity_blender.props", "parity_blender.gamedata", "parity_blender.materials",
                   "parity_blender.rig", "parity_blender.gpu", "parity_blender.engine", "parity_blender.export",
                   "parity_blender.importer", "parity_blender.lookdev", "parity_blender.ui"]


def _stub_blender():
    """Enough of bpy/gpu/mathutils for the add-on to import outside Blender."""
    def mod(name, **attrs):
        m = types.ModuleType(name)
        m.__dict__.update(attrs)
        sys.modules[name] = m
        return m
    base = {n: type(n, (), {}) for n in ("PropertyGroup", "Operator", "Panel", "UIList", "RenderEngine",
                                         "Material", "Object", "Light", "Scene", "Image", "Mesh", "SunLight")}
    bpy_types = mod("bpy.types", **base)
    bpy_props = mod("bpy.props", **{n: mock.MagicMock(name=n) for n in (
        "BoolProperty", "CollectionProperty", "EnumProperty", "FloatProperty", "FloatVectorProperty",
        "IntProperty", "PointerProperty", "StringProperty")})
    bpy = mod("bpy", types=bpy_types, props=bpy_props, utils=mock.MagicMock(), ops=mock.MagicMock(),
              data=mock.MagicMock(), context=mock.MagicMock(), path=mock.MagicMock(), app=mock.MagicMock())
    mod("bpy_extras")
    mod("bpy_extras.io_utils", ExportHelper=type("ExportHelper", (), {}), ImportHelper=type("ImportHelper", (), {}))
    mod("mathutils", Matrix=mock.MagicMock(), Vector=mock.MagicMock(), Quaternion=mock.MagicMock())
    mod("gpu", types=mock.MagicMock(), state=mock.MagicMock(), shader=mock.MagicMock(), platform=mock.MagicMock())
    mod("gpu_extras")
    mod("gpu_extras.batch", batch_for_shader=mock.MagicMock())
    mod("gpu_extras.presets", draw_texture_2d=mock.MagicMock())
    mod("bmesh")
    return bpy


@pytest.fixture
def isolated_modules():
    saved = dict(sys.modules)
    saved_path = list(sys.path)
    yield
    sys.modules.clear()
    sys.modules.update(saved)
    sys.path[:] = saved_path


@pytest.mark.parametrize("module", MAYA_MODULES)
def test_maya_package_imports(module, isolated_modules):
    maya = types.ModuleType("maya")
    maya.cmds = mock.MagicMock()
    maya.mel = mock.MagicMock()
    sys.modules.update({"maya": maya, "maya.cmds": maya.cmds, "maya.mel": maya.mel})
    sys.path.insert(0, str(ROOT / "maya"))
    importlib.import_module(module)


@pytest.mark.parametrize("module", UNREAL_MODULES)
def test_unreal_package_imports(module, isolated_modules):
    sys.modules["unreal"] = mock.MagicMock()
    sys.path.insert(0, str(ROOT / "unreal" / "Python"))
    importlib.import_module(module)


@pytest.mark.parametrize("module", BLENDER_MODULES)
def test_blender_package_imports(module, isolated_modules):
    _stub_blender()
    sys.path.insert(0, str(ROOT / "blender" / "addons"))
    importlib.import_module(module)


def test_blender_shader_interface_comes_from_the_generated_shader(isolated_modules):
    """The add-on builds its GPUShaderCreateInfo and packs its uniform buffers
    from the generated GLSL, so the Python side can't drift from the shader."""
    _stub_blender()
    sys.path.insert(0, str(ROOT / "blender" / "addons"))
    pgpu = importlib.import_module("parity_blender.gpu")
    from parity.schema import TEXTURE_INPUTS
    sec = pgpu.sections((ROOT / "shaders" / "build" / "parity_blender.glsl").read_text())
    assert set(sec) == {"interface", "typedef", "vertex", "fragment"}
    iface = pgpu.interface(sec["interface"])
    samplers = [args[-1] for kind, *args in iface if kind == "sampler"]
    # samplers bind in texture slot order: baseColorTex <-> baseColorTexture..., then the display LUT
    assert [s[:-3] + "Texture" for s in samplers[:-1]] == list(TEXTURE_INPUTS)
    assert samplers[-1] == "displayLut"
    assert [args[-1] for kind, *args in iface if kind == "vertex_in"] == ["pos", "nor", "uv", "tan"]
    frame = pgpu.struct_fields(sec["typedef"], "ParityFrame")
    mat = pgpu.struct_fields(sec["typedef"], "ParityMaterialParams")
    assert frame[0] == ("mat4", "viewProj") and len(frame) == 8
    assert [n for _, n in mat][:2] == ["baseColorMetallic", "surface"] and len(mat) == 7
    assert "Parity_Shade(" in sec["fragment"] and "Parity_Display(" in sec["fragment"]


def test_blender_material_properties_cover_the_contract(isolated_modules):
    _stub_blender()
    sys.path.insert(0, str(ROOT / "blender" / "addons"))
    props = importlib.import_module("parity_blender.props")
    from parity.schema import GAME_ATTRS, MATERIAL_INPUTS
    assert set(props.material_annotations()) == {i.name for i in MATERIAL_INPUTS} | {"enabled", "sync_preview"}
    assert set(props.game_annotations()) == {a.name.split(":", 1)[1] for a in GAME_ATTRS} | {"bp_overrides",
                                                                                             "bp_index"}


def test_maya_gamedata_name_mapping(isolated_modules):
    maya = types.ModuleType("maya")
    maya.cmds = mock.MagicMock()
    sys.modules.update({"maya": maya, "maya.cmds": maya.cmds})
    sys.path.insert(0, str(ROOT / "maya"))
    gd = importlib.import_module("parity_maya.gamedata")
    assert gd.maya_name("game:bp:OpenAngle") == "game_bp_OpenAngle"
    assert gd.usd_name("game_bp_OpenAngle") == "game:bp:OpenAngle"
    assert gd.usd_name("game_collision") == "game:collision"


def test_maya_prim_path_mapping(isolated_modules):
    maya = types.ModuleType("maya")
    maya.cmds = mock.MagicMock()
    sys.modules.update({"maya": maya, "maya.cmds": maya.cmds})
    sys.path.insert(0, str(ROOT / "maya"))
    export = importlib.import_module("parity_maya.export")
    assert str(export.prim_path("|World|set:Crate_01|Geo")) == "/World/Crate_01/Geo"


def test_unreal_png_writer_produces_valid_png(tmp_path, isolated_modules):
    sys.modules["unreal"] = mock.MagicMock()
    sys.path.insert(0, str(ROOT / "unreal" / "Python"))
    textures = importlib.import_module("parity_unreal.textures")
    path = tmp_path / "n.png"
    textures._write_png(str(path), (128, 128, 255), size=4)
    from PIL import Image
    img = Image.open(path)
    assert img.size == (4, 4) and img.getpixel((2, 2)) == (128, 128, 255)


def test_maya_importer_dag_paths(isolated_modules):
    maya = types.ModuleType("maya")
    maya.cmds = mock.MagicMock()
    sys.modules.update({"maya": maya, "maya.cmds": maya.cmds})
    sys.path.insert(0, str(ROOT / "maya"))
    importer = importlib.import_module("parity_maya.importer")
    export = importlib.import_module("parity_maya.export")
    # importing and exporting use the same prim <-> DAG mapping
    assert importer.dag_path("/World/Props/Crate") == "|World|Props|Crate"
    assert str(export.prim_path(importer.dag_path("/World/Props/Crate"))) == "/World/Props/Crate"
    # GeomSubset faces are assigned as runs, not one component per face
    assert importer.face_ranges([7, 0, 1, 2, 5, 8]) == ["f[0:2]", "f[5]", "f[7:8]"]
    assert importer.face_ranges([]) == []


def test_unreal_level_check_compares_what_the_level_can_hold(sample_dir, isolated_modules):
    """parity_unreal.verify: the manifest view checked against the level after
    import, and the diff it reports (actor reading itself needs Unreal)."""
    sys.modules["unreal"] = mock.MagicMock()
    sys.path.insert(0, str(ROOT / "unreal" / "Python"))
    verify = importlib.import_module("parity_unreal.verify")
    from pxr import Usd
    from parity.manifest import build_manifest, diff_manifests
    manifest = build_manifest(Usd.Stage.Open(str(sample_dir / "assets" / "crate.usda")), include_shot=False)
    view = verify.expected_view(manifest)
    crate = next(a for a in view["actors"].values() if "bounds_cm" in a)
    assert set(crate) >= {"location", "rotation", "scale", "bounds_cm", "materials"}
    assert all(m.startswith("MI_") for m in crate["materials"])
    assert not any("Light" in a.get("type", "") for a in view["actors"].values())
    level = json.loads(json.dumps(view))                         # a level that matches...
    assert diff_manifests(view, level) == []
    path = next(p for p, a in level["actors"].items() if "bounds_cm" in a)
    level["actors"][path]["scale"] = [100.0, 100.0, 100.0]        # ...and one with a scaled actor
    assert any("scale" in d for d in diff_manifests(view, level))


def _matching():
    sys.modules["unreal"] = mock.MagicMock()
    sys.path.insert(0, str(ROOT / "unreal" / "Python"))
    return importlib.import_module("parity_unreal.matching")


def test_unreal_names_are_hints_fname_renumbers_numbered_prims(isolated_modules):
    m = _matching()
    assert m.name_score("Box", "Box") == 3
    assert m.name_score("Box_0", "Box") == 2
    assert m.name_score("Node_1", "Node_0") == 1               # FName took _0 for an instance number
    assert m.name_score("Mesh_0_018_0", "Mesh_0_018") == 2     # a leading zero isn't a number to FName
    assert m.name_score("Mesh_0_3", "Mesh_0_018") == 0
    assert m.name_score("Lantern", "LanternPole") == 0


def test_renumbered_prims_are_paired_with_their_components_by_place(isolated_modules):
    """SimpleInstancing in UE 5.8: Mesh_0_100 ... Mesh_0_124 come out as
    Mesh_0_0 ... Mesh_0_24 in creation order and Mesh_0 as Mesh_1, so the
    names alone pair them wrongly."""
    import random
    m = _matching()
    wanted = [m.Wanted("/Node_0/Mesh_0", "static", (0.0, 0.0, 0.0))]
    wanted += [m.Wanted(f"/Node_0/Mesh_0_{100 + i}", "static", (10.0 * (i + 1), 0.0, 0.0)) for i in range(25)]
    order = list(range(25))
    random.Random(1).shuffle(order)
    cands = [m.Candidate("Mesh_0's", "Mesh_1", "static", (0.0, 0.0, 0.0))]
    cands += [m.Candidate(f"Mesh_0_{100 + i}'s", f"Mesh_0_{k}", "static", (10.0 * (i + 1), 0.0, 0.0))
              for k, i in enumerate(order)]
    got = m.assign(wanted, cands)
    assert got == {w.path: f"{w.name}'s" for w in wanted}


def test_a_group_is_never_given_a_mesh_and_the_asset_record_beats_the_name(isolated_modules):
    m = _matching()
    wanted = [m.Wanted("/Lamp", "scene", (0.0, 0.0, 0.0)), m.Wanted("/Lamp/Lamp", "static", (0.0, 0.0, 0.0)),
              m.Wanted("/A/Quad", "static", (0.0, 0.0, 0.0)), m.Wanted("/B/Quad", "static", (50.0, 0.0, 0.0))]
    cands = [m.Candidate("mesh", "Lamp_0", "static"), m.Candidate("group", "Lamp_1", "scene"),
             # identical quads share one asset that records both prims; B's sits where A should be
             m.Candidate("quadB", "Quad_0", "static", (50.0, 0.0, 0.0), source_prims=frozenset({"/A/Quad", "/B/Quad"})),
             m.Candidate("quadA", "Quad_1", "static", (0.0, 0.0, 0.0), source_prims=frozenset({"/A/Quad", "/B/Quad"})),
             m.Candidate("stray", "Quad", "static", (0.0, 0.0, 0.0))]          # same name, made from neither
    got = m.assign(wanted, cands)
    assert got == {"/Lamp": "group", "/Lamp/Lamp": "mesh", "/A/Quad": "quadA", "/B/Quad": "quadB"}
