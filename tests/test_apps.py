"""`parity checks DIR --run`: finding Maya and Unreal, the throwaway Unreal
project, the command lines, and reading back what the in-app scripts write.
The applications themselves are stood in for by small Python scripts."""
import json
import os
import sys
from pathlib import Path

import pytest

from parity import apps
from parity.cli import main


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    return path


@pytest.fixture
def no_installs(monkeypatch):
    """Nothing from this machine: no registry, standard folders, PATH or overrides."""
    monkeypatch.setattr(apps, "_registry", lambda *a: [])
    monkeypatch.setattr(apps, "MAYA_GLOBS", [])
    monkeypatch.setattr(apps, "UNREAL_GLOBS", [])
    monkeypatch.setattr(apps.shutil, "which", lambda name: None)
    for var in ("PARITY_MAYAPY", "PARITY_UNREAL"):
        monkeypatch.delenv(var, raising=False)


def test_finds_the_newest_unreal_the_launcher_installed(tmp_path, monkeypatch, no_installs):
    for v in ("5.7", "5.8"):
        _touch(Path(apps.unreal_editor(str(tmp_path / f"UE_{v}"))))
    listing = {"InstallationList": [
        {"AppName": "UE_5.7", "InstallLocation": str(tmp_path / "UE_5.7")},
        {"AppName": "UE_5.8", "InstallLocation": str(tmp_path / "UE_5.8")},
        {"AppName": "UE_5.9", "InstallLocation": str(tmp_path / "half_installed")},
        {"AppName": "SomeGame", "InstallLocation": str(tmp_path / "game")},
    ]}
    dat = tmp_path / "ProgramData" / "Epic" / "UnrealEngineLauncher" / "LauncherInstalled.dat"
    dat.parent.mkdir(parents=True)
    dat.write_text(json.dumps(listing))
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "ProgramData"))
    assert apps.find_unreal() == apps.unreal_editor(str(tmp_path / "UE_5.8"))
    monkeypatch.setenv("PARITY_UNREAL", "D:/UE/UnrealEditor-Cmd.exe")
    assert apps.find_unreal() == "D:/UE/UnrealEditor-Cmd.exe"


def test_finds_an_engine_from_the_launchers_install_records(tmp_path, monkeypatch, no_installs):
    """The launcher now records installs in Data/Manifests/*.item and leaves
    LauncherInstalled.dat empty; an engine on another drive is found there."""
    data = tmp_path / "ProgramData" / "Epic"
    (data / "UnrealEngineLauncher").mkdir(parents=True)
    (data / "UnrealEngineLauncher" / "LauncherInstalled.dat").write_text(json.dumps({"InstallationList": []}))
    manifests = data / "EpicGamesLauncher" / "Data" / "Manifests"
    manifests.mkdir(parents=True)
    records = {"a": ("UE_5.8", "F_Apps/UE_5.8", False), "b": ("UE_5.9", "F_Apps/UE_5.9", True),
               "c": ("Fortnite", "Fortnite", False), "d": ("FabPlugin_5.8", "F_Apps/UE_5.8", False)}
    for name, (app, where, incomplete) in records.items():
        _touch(Path(apps.unreal_editor(str(tmp_path / where))))
        (manifests / f"{name}.item").write_text(json.dumps(
            {"AppName": app, "InstallLocation": str(tmp_path / where), "bIsIncompleteInstall": incomplete}))
    (manifests / "broken.item").write_text("{not json")
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "ProgramData"))
    assert apps.find_unreal() == apps.unreal_editor(str(tmp_path / "F_Apps" / "UE_5.8"))   # 5.9 is half installed


def test_finds_the_newest_mayapy_maya_registered(tmp_path, monkeypatch, no_installs):
    for v in ("2026", "2027"):
        _touch(tmp_path / f"Maya{v}" / "bin" / "mayapy.exe")
    monkeypatch.setattr(apps, "_registry", lambda *a: [(v, str(tmp_path / f"Maya{v}")) for v in ("2026", "2027", "2028")])
    assert apps.find_mayapy() == str(tmp_path / "Maya2027" / "bin" / "mayapy.exe")       # 2028 isn't on disk


def test_finds_mayapy_in_the_standard_folders(tmp_path, monkeypatch, no_installs):
    for v in ("2025", "2027"):
        _touch(tmp_path / f"Maya{v}" / "bin" / "mayapy.exe")
    monkeypatch.setattr(apps, "MAYA_GLOBS", [str(tmp_path / "Maya*" / "bin" / "mayapy.exe")])
    assert apps.find_mayapy() == str(tmp_path / "Maya2027" / "bin" / "mayapy.exe")
    monkeypatch.setattr(apps, "MAYA_GLOBS", [])
    assert apps.find_mayapy() is None


def test_the_unreal_project_has_the_plugins_and_keeps_its_cache(tmp_path):
    engine = tmp_path / "UE_5.8" / "Engine"
    (engine / "Build").mkdir(parents=True)
    (engine / "Build" / "Build.version").write_text(json.dumps({"MajorVersion": 5, "MinorVersion": 8,
                                                               "PatchVersion": 1}))
    assert apps.unreal_version(apps.unreal_editor(str(tmp_path / "UE_5.8"))) == "5.8"
    assert apps.unreal_version(str(tmp_path / "nowhere" / "UnrealEditor-Cmd.exe")) is None

    uproject = Path(apps.unreal_project(str(tmp_path / "proj"), "5.8"))
    data = json.loads(uproject.read_text())
    assert data["EngineAssociation"] == "5.8"
    plugins = {p["Name"]: p for p in data["Plugins"]}
    assert plugins["PythonScriptPlugin"]["Enabled"] and plugins["USDImporter"]["Enabled"]
    assert "Optional" not in plugins["USDImporter"] and plugins["EditorScriptingUtilities"]["Optional"]
    ini = (uproject.parent / "Config" / "DefaultEngine.ini").read_text()
    assert f"DataPath={(tmp_path / 'proj').as_posix()}/DerivedDataCache/Zen" in ini


def test_the_script_and_its_arguments_reach_unreal_as_one_value(monkeypatch):
    cmd = apps.unreal_command("C:/UE/UnrealEditor-Cmd.exe", "F:/p/ParityChecks.uproject", ["--quit", "--only", "omnipbr"])
    script = apps.UNREAL_SCRIPT.replace("\\", "/")
    assert cmd.startswith('"C:/UE/UnrealEditor-Cmd.exe" "F:/p/ParityChecks.uproject" ')
    assert f'-ExecutePythonScript="{script} --quit --only omnipbr"' in cmd and "-unattended" in cmd
    monkeypatch.setattr(apps, "UNREAL_SCRIPT", "C:/a folder/run_unreal_checks.py")
    with pytest.raises(RuntimeError, match="spaces"):
        apps.unreal_command("UnrealEditor-Cmd.exe", "p.uproject")


def test_the_applications_never_see_this_python(monkeypatch):
    for var in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__"):
        monkeypatch.setenv(var, "leak")
    env = apps.app_env({"PARITY_CHECKS": "D:/c"})
    assert not apps.PYTHON_ENV & {k.upper() for k in env} and env["PARITY_CHECKS"] == "D:/c"


FAKE_MAYA = """
import json, os, sys
checks = sys.argv[sys.argv.index("--checks") + 1]
only = [sys.argv[i + 1] for i, a in enumerate(sys.argv) if a == "--only"]
cases = {"materialx_painted": {"status": "PASS", "differences": []},
         "blender_lights": {"status": "FAIL", "differences": ["/Sun: angle 0.25 != 0.5"]}}
with open(os.path.join(checks, "maya_results.json"), "w") as f:
    json.dump({"maya": "2027", "pythonpath": os.environ.get("PYTHONPATH"),
               "cases": {k: v for k, v in cases.items() if not only or k in only}}, f)
"""


def _fake_maya(tmp_path, monkeypatch, body=FAKE_MAYA):
    script = tmp_path / "fake_maya.py"
    script.write_text(body)
    monkeypatch.setattr(apps, "MAYA_SCRIPT", str(script))
    checks = tmp_path / "checks"
    checks.mkdir(exist_ok=True)
    return checks


def test_a_run_reads_back_what_the_application_wrote(tmp_path, monkeypatch):
    checks = _fake_maya(tmp_path, monkeypatch)
    monkeypatch.setenv("PYTHONPATH", "leak")
    results = apps.run_maya(sys.executable, str(checks))
    assert results["exit_code"] == 0 and results["pythonpath"] is None
    assert results["cases"]["blender_lights"]["status"] == "FAIL" and not apps.passed(results)
    lines = apps.summary("Maya", results)
    assert lines[0].startswith("Maya 2027: 1 of 2 cases pass")
    assert "  [FAIL] blender_lights" in lines and "      /Sun: angle 0.25 != 0.5" in lines
    only = apps.run_maya(sys.executable, str(checks), only=["materialx_painted"])
    assert list(only["cases"]) == ["materialx_painted"] and apps.passed(only)
    assert os.path.isfile(results["log"])


def test_a_run_that_writes_nothing_fails_even_with_old_results_there(tmp_path, monkeypatch):
    checks = _fake_maya(tmp_path, monkeypatch, "import sys; print('license error'); sys.exit(3)")
    (checks / "maya_results.json").write_text(json.dumps({"cases": {"x": {"status": "PASS"}}}))
    results = apps.run_maya(sys.executable, str(checks))
    assert not apps.passed(results) and "exit code 3" in results["error"]
    assert not (checks / "maya_results.json").exists()
    assert "license error" in Path(results["log"]).read_text()
    assert apps.summary("Maya", results)[0].startswith("Maya: ERROR Maya wrote no results (exit code 3)")


def test_cli_runs_the_cases_in_the_applications(tmp_path, monkeypatch, capsys):
    _fake_maya(tmp_path, monkeypatch, FAKE_MAYA.replace('"FAIL", "differences": ["/Sun: angle 0.25 != 0.5"]',
                                                        '"PASS", "differences": []'))
    monkeypatch.setattr(apps, "find_unreal", lambda: None)
    out_dir = str(tmp_path / "checks")
    assert main(["checks", out_dir, "--maya", sys.executable, "--skip", "unreal"]) == 0
    out = capsys.readouterr().out
    assert "Maya 2027: 2 of 2 cases pass" in out and "Unreal" not in out.split("Maya:")[-1]
    assert main(["checks", out_dir, "--run", "--maya", sys.executable]) == 1          # no Unreal here
    assert "Unreal: not installed here" in capsys.readouterr().out


def test_a_script_that_needs_frames_starts_with_exec_cmds_so_the_editor_stays_open():
    cmd = apps.unreal_command("C:/UE/UnrealEditor-Cmd.exe", "F:/p/ParityChecks.uproject", ["--out", "F:/c/lookdev", "--quit"],
                              apps.UNREAL_LOOKDEV_SCRIPT, keep_open=True)
    script = apps.UNREAL_LOOKDEV_SCRIPT.replace("\\", "/")
    assert f'-ExecCmds="py {script} --out F:/c/lookdev --quit"' in cmd and "-ExecutePythonScript" not in cmd
    with pytest.raises(RuntimeError, match="spaces"):
        apps.unreal_command("UnrealEditor-Cmd.exe", "p.uproject", ["--out", "F:/a folder"], keep_open=True)


def test_measured_look_dev_materials_dont_fail_the_run():
    results = {"unreal": "5.8", "seconds": 1, "cases": {
        "toon": {"status": "PASS", "shading": {"mean_de": 0.1, "p99_de": 0.5}, "final": {"mean_de": 9.0}},
        "gold": {"status": "MEASURED", "shading": {"mean_de": 4.7, "p99_de": 10.1}, "final": None}}}
    assert apps.passed(results)
    lines = apps.summary("Unreal", results, "look-dev materials")
    assert lines[0] == "Unreal 5.8: 1 of 2 look-dev materials pass, 1 measured (1 s)"
    assert lines[1].startswith("  [PASS] toon  shading ΔE2000 mean 0.10 p99 0.50") and "game frame: mean 9.00" in lines[1]
    results["cases"]["toon"]["status"] = "FAIL"
    assert not apps.passed(results)
