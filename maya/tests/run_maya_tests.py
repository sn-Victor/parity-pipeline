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


def fresh_scene() -> None:
    cmds.file(new=True, force=True)
    cmds.upAxis(axis="y", rotateView=True)
    cmds.currentUnit(linear="cm", time="film")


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
    renders, textures relative to the file, roughness packed into ORM."""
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
    cmds.setAttr(f"{lam}.color", 0.2, 0.6, 0.3, type="double3")
    cmds.setAttr(f"{lam}.diffuse", 0.8)
    assign(lam, panel)

    split = cmds.polyCube(name="split")[0]
    cmds.move(-300, 0, 0, split)
    blinn = cmds.shadingNode("blinn", asShader=True, name="M_Blinn")
    cmds.setAttr(f"{blinn}.color", 0.9, 0.1, 0.1, type="double3")
    cmds.setAttr(f"{blinn}.diffuse", 0.8)
    paint = cmds.shadingNode("standardSurface", asShader=True, name="M_Paint")
    cmds.setAttr(f"{paint}.base", 0.8)
    cmds.setAttr(f"{paint}.baseColor", 0.1, 0.2, 0.9, type="double3")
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

    Contract(stage, "/panel").expect(problems, "M_Panel", baseColor=(0.16, 0.48, 0.24))

    slots = {}
    for subset in UsdShade.MaterialBindingAPI(stage.GetPrimAtPath("/split")).GetMaterialBindSubsets():
        c = Contract(stage, str(subset.GetPath()))
        slots[c.name] = (c, len(subset.GetIndicesAttr().Get() or []))
    if sorted(slots) != ["M_Blinn", "M_Paint"]:
        problems.append(f"/split slots {sorted(slots)}, Maya assigns M_Blinn and M_Paint per face")
    else:
        if (slots["M_Blinn"][1], slots["M_Paint"][1]) != (2, 4):
            problems.append(f"/split faces per slot {slots['M_Blinn'][1]}/{slots['M_Paint'][1]}, Maya has 2/4")
        slots["M_Blinn"][0].expect(problems, "M_Blinn", baseColor=(0.72, 0.08, 0.08))
        slots["M_Paint"][0].expect(problems, "M_Paint", baseColor=(0.08, 0.16, 0.72), metallic=1.0,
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
