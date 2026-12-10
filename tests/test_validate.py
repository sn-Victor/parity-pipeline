import json

import pytest
from pxr import Sdf, Usd, UsdGeom

from parity.cli import main
from parity.config import ProjectConfig
from parity.validate import RULES, Severity, validate

SHOT = "shots/sq01/sh010/sh010.usda"
BROKEN = "shots/sq01/sh020/sh020.usda"


def run(path, **kw):
    cfg = ProjectConfig.load(path.parents[3] / "parity.toml") if "shots" in str(path) else ProjectConfig()
    return validate(Usd.Stage.Open(str(path)), cfg, **kw)


def test_rule_ids_are_unique_and_documented():
    validate(Usd.Stage.CreateInMemory())  # registers rules
    assert len(RULES) >= 35
    for rid, rule in RULES.items():
        assert rid[0] in "SNGXMDCKL" and rule.title


def test_clean_shot_passes_with_no_warnings(sample_dir):
    report = run(sample_dir / SHOT)
    assert report.ok, report.to_text()
    assert not report.warnings, report.to_text()


def test_assets_pass(sample_dir):
    for asset in ("crate", "door", "lamp", "banner"):
        report = run(sample_dir / "assets" / f"{asset}.usda")
        assert report.ok, report.to_text()


def test_broken_shot_reports_each_planted_problem(sample_dir):
    report = run(sample_dir / BROKEN)
    found = {i.rule for i in report.issues}
    expected = {"S001", "S002", "S003", "S004", "S005", "N001", "G001", "G002", "G004", "G005", "X001",
                "M001", "M003", "M004", "M005", "M006", "D001", "D002", "C001", "C004"}
    assert expected <= found, expected - found
    assert not report.ok
    typo = next(i for i in report.issues if i.rule == "D001")
    assert "did you mean 'game:collision'" in typo.message


def test_select_and_ignore(sample_dir):
    only_m = run(sample_dir / BROKEN, select=["M"])
    assert only_m.issues and all(i.rule.startswith("M") for i in only_m.issues)
    no_s = run(sample_dir / BROKEN, ignore=["S"])
    assert not any(i.rule.startswith("S") for i in no_s.issues)


def test_autofix_resolves_fixable_issues(sample):
    cfg = ProjectConfig.load(sample / "parity.toml")
    stage = Usd.Stage.Open(str(sample / BROKEN))
    report = validate(stage, cfg)
    fixable = {i.rule for i in report.fixable()}
    assert {"S001", "S002", "S003", "S004", "S005", "G004", "M005"} <= fixable
    report.apply_fixes()
    after = validate(stage, cfg)
    assert not after.fixable()
    assert not {"S001", "S002", "S003", "S004", "G004", "M005"} & {i.rule for i in after.issues}


def test_cli_fix_layer_is_non_destructive(sample):
    path = sample / BROKEN
    before = path.read_text()
    fix_layer = path.with_name("sh020_fixes.usda")
    code = main(["validate", str(path), "--fix", "--fix-layer", str(fix_layer)])
    assert code == 1                      # unfixable errors remain
    assert path.read_text() == before     # artist's file untouched
    stage = Usd.Stage.Open(str(fix_layer))
    assert UsdGeom.GetStageMetersPerUnit(stage) == 0.01
    assert stage.GetDefaultPrim().GetPath() == Sdf.Path("/World")
    assert stage.GetTimeCodesPerSecond() == 24


def test_cli_exit_codes_and_reports(sample_dir, tmp_path):
    assert main(["validate", str(sample_dir / SHOT), "--html", str(tmp_path / "r.html"),
                 "--json", str(tmp_path / "r.json")]) == 0
    assert "PASSED" in (tmp_path / "r.html").read_text()
    assert main(["validate", str(sample_dir / BROKEN)]) == 1


def test_reports_are_utf8_as_the_html_declares(sample_dir, tmp_path):
    """The broken shot's prim Pièce_01: on Windows the default encoding garbled it."""
    main(["validate", str(sample_dir / BROKEN), "--html", str(tmp_path / "r.html"), "--json", str(tmp_path / "r.json")])
    html = (tmp_path / "r.html").read_bytes().decode("utf-8")
    assert 'charset="utf-8"' in html.lower() or "charset=utf-8" in html.lower()
    assert "Pièce_01" in html
    issues = json.loads((tmp_path / "r.json").read_bytes().decode("utf-8"))["issues"]
    assert any("Pièce_01" in str(i) for i in issues)


def test_wrong_units_are_an_error_and_the_fix_rescales_the_data(tmp_path):
    stage = Usd.Stage.CreateNew(str(tmp_path / "m.usda"))
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    UsdGeom.SetStageUpAxis(stage, "Y")
    stage.SetDefaultPrim(UsdGeom.Xform.Define(stage, "/World").GetPrim())
    mesh = UsdGeom.Mesh.Define(stage, "/World/Tri")
    mesh.CreatePointsAttr([(0, 0, 0), (1, 0, 0), (0, 2, 0)])
    UsdGeom.XformCommonAPI(mesh).SetTranslate((3, 0, 0))
    issues = [i for i in validate(stage).issues if i.rule == "S003"]
    assert issues and issues[0].severity == Severity.ERROR and issues[0].fix is not None
    assert "100x too big" in issues[0].message
    issues[0].fix()
    # metadata AND data change: the triangle is still 1 m x 2 m, 3 m from the origin
    assert UsdGeom.GetStageMetersPerUnit(stage) == pytest.approx(0.01)
    assert [tuple(p) for p in mesh.GetPointsAttr().Get()] == [(0, 0, 0), (100, 0, 0), (0, 200, 0)]
    world = UsdGeom.Xformable(mesh).ComputeLocalToWorldTransform(Usd.TimeCode.Default())
    assert tuple(world.ExtractTranslation()) == pytest.approx((300, 0, 0))
    assert not [i for i in validate(stage).issues if i.rule == "S003"]


def test_root_unit_scale_is_flagged(tmp_path):
    """Exporters that 'convert' units with a scale on the root (Blender's own
    USD exporter, many others) are caught before Unreal imports tiny meshes."""
    stage = Usd.Stage.CreateInMemory()
    root = UsdGeom.Xform.Define(stage, "/Props")
    UsdGeom.XformCommonAPI(root).SetScale((100, 100, 100))
    UsdGeom.Mesh.Define(stage, "/Props/Crate").CreatePointsAttr([(0, 0, 0)])
    issues = [i for i in validate(stage).issues if i.rule == "X003"]
    assert issues and "100x too small" in issues[0].message


def test_subdiv_without_normals_warns_about_hard_edges(tmp_path):
    stage = Usd.Stage.CreateInMemory()
    m = UsdGeom.Mesh.Define(stage, "/Mesh")
    m.CreatePointsAttr([(0, 0, 0), (1, 0, 0), (0, 1, 0)])
    m.CreateFaceVertexCountsAttr([3])
    m.CreateFaceVertexIndicesAttr([0, 1, 2])
    msg = next(i.message for i in validate(stage).issues if i.rule == "G002")
    assert "catmullClark" in msg and "hard edges" in msg


def test_layer_offset_retimes_asset_animation(sample_dir):
    """The banner animates on frames 1-48 in its asset file; the shot retimes it
    with a layer offset, so its samples land in shot frames 1001-1048."""
    stage = Usd.Stage.Open(str(sample_dir / SHOT))
    rot = stage.GetPrimAtPath("/World/Set/Banner_01/Rig/Sway").GetAttribute("rotations")
    samples = rot.GetTimeSamples()
    assert samples[0] == 1001 and samples[-1] == 1048


def _triangle(stage, path):
    m = UsdGeom.Mesh.Define(stage, path)
    m.CreatePointsAttr([(0, 0, 0), (1, 0, 0), (0, 1, 0)])
    m.CreateFaceVertexCountsAttr([3])
    m.CreateFaceVertexIndicesAttr([0, 1, 2])
    return m


def test_missing_uvs_fail_only_a_textured_mesh():
    """A model without UVs looks the same in Unreal unless its material reads
    a texture, so only that stops the import."""
    from parity.materials import ParityMaterial, author_material, bind
    stage = Usd.Stage.CreateInMemory()
    for name, values in (("Plain", {"baseColor": (0.5, 0.5, 0.5)}),
                         ("Painted", {"baseColorTexture": "albedo.png"})):
        mesh = _triangle(stage, f"/{name}")
        bind(mesh.GetPrim(), author_material(stage, f"/Materials/MI_{name}", ParityMaterial(f"MI_{name}", values)))
    g001 = {i.path: i.severity for i in validate(stage).issues if i.rule == "G001"}
    assert g001 == {"/Plain": Severity.WARNING, "/Painted": Severity.ERROR}


def test_cameras_in_a_model_warn_but_a_shot_needs_its_camera():
    stage = Usd.Stage.CreateInMemory()
    for name in ("CamA", "CamB"):
        UsdGeom.Camera.Define(stage, f"/{name}")

    def c001():
        return [i.severity for i in validate(stage).issues if i.rule == "C001"]
    assert c001() == [Severity.WARNING]
    stage.GetRootLayer().customLayerData = {"parity": {"shot": "sh010"}}
    assert c001() == [Severity.ERROR]


def test_transform_ops_on_an_untyped_prim_are_an_error_and_the_fix_makes_it_an_xform(tmp_path):
    """The sample door's hinge was an untyped prim with transform ops (it became
    one by being a mesh's parent): Maya and Unreal read none of it, so the door
    never opened."""
    stage = Usd.Stage.CreateNew(str(tmp_path / "door.usda"))
    UsdGeom.SetStageMetersPerUnit(stage, 0.01)
    UsdGeom.SetStageUpAxis(stage, "Y")
    stage.SetDefaultPrim(UsdGeom.Xform.Define(stage, "/Door").GetPrim())
    UsdGeom.Mesh.Define(stage, "/Door/Hinge/Panel")              # makes Hinge an untyped parent
    hinge = stage.GetPrimAtPath("/Door/Hinge")
    rot = UsdGeom.Xformable(hinge).AddRotateYOp(opSuffix="open")
    rot.Set(0.0, 1)
    rot.Set(-95.0, 40)
    scope = UsdGeom.Scope.Define(stage, "/Door/Looks").GetPrim()
    UsdGeom.Xformable(scope).AddTranslateOp().Set((1, 0, 0))
    issues = {i.path: i for i in validate(stage, select=["X004"]).issues}
    assert issues["/Door/Hinge"].severity == Severity.ERROR and "never moves" in issues["/Door/Hinge"].message
    assert "a Scope" in issues["/Door/Looks"].message and issues["/Door/Looks"].fix is None
    issues["/Door/Hinge"].fix()
    assert hinge.IsA(UsdGeom.Xform) and UsdGeom.Xformable(hinge).GetLocalTransformation(40) != \
        UsdGeom.Xformable(hinge).GetLocalTransformation(1)
    assert [i.path for i in validate(stage, select=["X004"]).issues] == ["/Door/Looks"]
