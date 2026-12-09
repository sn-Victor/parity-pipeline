"""Running the check cases in the Maya and Unreal installed on this machine:
`parity checks DIR --run`.

Finds mayapy and UnrealEditor-Cmd (or takes their paths), runs
maya/tests/run_maya_checks.py and unreal/tests/run_unreal_checks.py on the
cases in DIR, and reads back the results each writes there. Then
unreal/tests/run_unreal_lookdev.py renders the material library on the
look-dev ball in Unreal, and the images are compared with the reference
renderer here (Unreal's Python has no NumPy). Unreal needs a
project to open, so a throwaway one is written to DIR/_unreal_project with the
plugins parity_unreal uses. Its derived-data cache stays inside it, which keeps
the shaders a first run compiles off the profile drive.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAYA_SCRIPT = os.path.join(REPO, "maya", "tests", "run_maya_checks.py")
UNREAL_SCRIPT = os.path.join(REPO, "unreal", "tests", "run_unreal_checks.py")
UNREAL_LOOKDEV_SCRIPT = os.path.join(REPO, "unreal", "tests", "run_unreal_lookdev.py")
UNREAL_PLAYBLAST_SCRIPT = os.path.join(REPO, "unreal", "tests", "run_unreal_playblast.py")
UNREAL_DISPLAY_LUT_SCRIPT = os.path.join(REPO, "unreal", "tests", "run_unreal_display_lut.py")
MAYA_PLAYBLAST_SCRIPT = os.path.join(REPO, "maya", "tests", "run_maya_playblast.py")
# Maya runs the Parity .ogsfx shader only on the OpenGL core profile
MAYA_CORE_PROFILE = {"MAYA_VP2_DEVICE_OVERRIDE": "VirtualDeviceGLCore"}

MAYA_GLOBS = [r"C:\Program Files\Autodesk\Maya*\bin\mayapy.exe",
              "/Applications/Autodesk/maya*/Maya.app/Contents/bin/mayapy",
              "/usr/autodesk/maya*/bin/mayapy"]
UNREAL_GLOBS = [r"C:\Program Files\Epic Games\UE_*"]
# (plugin, optional): a missing optional plugin is skipped instead of stopping the project from opening.
UNREAL_PLUGINS = (("PythonScriptPlugin", False), ("USDImporter", False), ("EditorScriptingUtilities", True))
# The Python running this must not leak into the applications' own interpreters.
PYTHON_ENV = {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__"}

MAYA_TIMEOUT = 30 * 60
UNREAL_TIMEOUT = 3 * 60 * 60          # a first run compiles the engine's shaders


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", text)) or (0,)


def _registry(root: str, subpath: str, value: str) -> list[tuple[str, str]]:
    """(subkey, value) for each subkey of HKLM\\root holding subpath\\value; [] off Windows."""
    try:
        import winreg
    except ImportError:
        return []
    found = []
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root)
    except OSError:
        return []
    with key:
        i = 0
        while True:
            try:
                name = winreg.EnumKey(key, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(key, f"{name}\\{subpath}" if subpath else name) as sub:
                    found.append((name, str(winreg.QueryValueEx(sub, value)[0])))
            except OSError:
                pass
    return found


def _newest(candidates: list[tuple[tuple[int, ...], str]]) -> str | None:
    existing = [(v, p) for v, p in candidates if os.path.isfile(p)]
    return max(existing)[1] if existing else None


def find_mayapy() -> str | None:
    """$PARITY_MAYAPY, else the newest mayapy: the installs Maya registers,
    the standard install folders, then PATH."""
    if os.environ.get("PARITY_MAYAPY"):
        return os.environ["PARITY_MAYAPY"]
    candidates = [(_version(v), os.path.join(loc, "bin", "mayapy.exe"))
                  for v, loc in _registry(r"SOFTWARE\Autodesk\Maya", r"Setup\InstallPath", "MAYA_INSTALL_LOCATION")]
    candidates += [(_version(p), p) for pattern in MAYA_GLOBS for p in glob.glob(pattern)]
    return _newest(candidates) or shutil.which("mayapy")


def unreal_editor(engine_root: str) -> str:
    return os.path.join(engine_root, "Engine", "Binaries", "Win64", "UnrealEditor-Cmd.exe")


def _launcher_engines() -> list[tuple[tuple[int, ...], str]]:
    """(version, folder) of each engine the Epic launcher installed: its
    install records (Data/Manifests/*.item, what the launcher writes now) and
    the older LauncherInstalled.dat list."""
    data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
    records = []
    for item in glob.glob(os.path.join(data, "Epic", "EpicGamesLauncher", "Data", "Manifests", "*.item")):
        try:
            with open(item, encoding="utf-8") as f:
                record = json.load(f)
            if not record.get("bIsIncompleteInstall"):
                records.append(record)
        except (OSError, ValueError):
            pass
    try:
        with open(os.path.join(data, "Epic", "UnrealEngineLauncher", "LauncherInstalled.dat"), encoding="utf-8") as f:
            records += json.load(f).get("InstallationList", [])
    except (OSError, ValueError, AttributeError):
        pass
    return [(_version(r["AppName"]), r["InstallLocation"]) for r in records
            if isinstance(r, dict) and str(r.get("AppName", "")).startswith("UE_") and r.get("InstallLocation")]


def find_unreal() -> str | None:
    """$PARITY_UNREAL, else the newest UnrealEditor-Cmd: engines the Epic
    launcher installed, engines in the registry, then the standard folder."""
    if os.environ.get("PARITY_UNREAL"):
        return os.environ["PARITY_UNREAL"]
    roots = _launcher_engines()
    roots += [(_version(v), loc) for v, loc in _registry(r"SOFTWARE\EpicGames\Unreal Engine", "", "InstalledDirectory")]
    roots += [(_version(p), p) for pattern in UNREAL_GLOBS for p in glob.glob(pattern)]
    return _newest([(v, unreal_editor(root)) for v, root in roots])


def unreal_version(editor: str) -> str | None:
    """"5.8" from the engine's Build.version, which is what a project names it by."""
    engine = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(editor))))
    try:
        with open(os.path.join(engine, "Build", "Build.version"), encoding="utf-8") as f:
            v = json.load(f)
        return f"{v['MajorVersion']}.{v['MinorVersion']}"
    except (OSError, ValueError, KeyError):
        return None


def unreal_project(folder: str, engine_version: str | None) -> str:
    """A Blueprint-only project with the plugins parity_unreal needs, its
    derived-data cache kept inside it. Returns the .uproject."""
    for sub in ("Config", "Content"):
        os.makedirs(os.path.join(folder, sub), exist_ok=True)
    uproject = os.path.join(folder, "ParityChecks.uproject")
    plugins = [{"Name": name, "Enabled": True, **({"Optional": True} if optional else {})}
               for name, optional in UNREAL_PLUGINS]
    with open(uproject, "w", encoding="utf-8") as f:
        json.dump({"FileVersion": 3, "EngineAssociation": engine_version or "", "Category": "",
                   "Description": "Parity in-app checks, written by `parity checks --run`",
                   "Plugins": plugins}, f, indent="\t")
    with open(os.path.join(folder, "Config", "DefaultEngine.ini"), "w", encoding="utf-8") as f:
        f.write(f"[Zen.AutoLaunch]\nDataPath={unreal_cache(folder)}/Zen\n")
    return uproject


def unreal_cache(project_folder: str) -> str:
    return os.path.join(project_folder, "DerivedDataCache").replace("\\", "/")


def unreal_command(editor: str, uproject: str, args=(), script: str | None = None, keep_open: bool = False) -> str:
    """The editor's command line. The script and its arguments go in as one
    quoted value, which list2cmdline can't write. -ExecutePythonScript closes
    the editor two frames after the script returns; a script that needs the
    editor to keep running frames (keep_open: shader compiles, the sky light)
    starts with -ExecCmds="py ..." instead and quits the editor itself."""
    script = (script or UNREAL_SCRIPT).replace("\\", "/")
    if " " in script or any(" " in a for a in args):
        raise RuntimeError(f"Unreal can't run a script from a path with spaces: {script} {' '.join(args)}")
    value = " ".join([script, *args])
    start = f'-ExecCmds="py {value}"' if keep_open else f'-ExecutePythonScript="{value}"'
    return f'"{editor}" "{uproject}" {start} -unattended -nosplash -nopause -nosound -stdout -FullStdOutLogOutput'


def app_env(extra: dict | None = None) -> dict:
    env = {k: v for k, v in os.environ.items() if k.upper() not in PYTHON_ENV}
    env.update(extra or {})
    return env


def _only(only) -> list[str]:
    return [arg for case in only for arg in ("--only", case)]


def _run(cmd, log: str, env: dict, timeout: float) -> tuple[int | None, float]:
    t0 = time.time()
    with open(log, "w", encoding="utf-8", errors="replace") as out:
        try:
            code = subprocess.run(cmd, stdout=out, stderr=subprocess.STDOUT, env=env, timeout=timeout,
                                  check=False).returncode
        except subprocess.TimeoutExpired:
            code = None
    return code, round(time.time() - t0, 1)


def _results(path: str, app: str, code: int | None, seconds: float, log: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            results = json.load(f)
    except (OSError, ValueError):
        why = "timed out" if code is None else f"exit code {code}"
        results = {"cases": {}, "error": f"{app} wrote no results ({why}); see {log}"}
    results.update(exit_code=code, seconds=seconds, log=log)
    return results


def _fresh(path: str) -> str:
    if os.path.exists(path):
        os.remove(path)             # a result left by an earlier run must not pass for this one
    return path


def run_maya(mayapy: str, checks_dir: str, only=(), timeout: float = MAYA_TIMEOUT) -> dict:
    checks_dir = os.path.abspath(checks_dir)
    results = _fresh(os.path.join(checks_dir, "maya_results.json"))
    log = os.path.join(checks_dir, "maya.log")
    code, seconds = _run([mayapy, MAYA_SCRIPT, "--checks", checks_dir, *_only(only)], log, app_env(), timeout)
    return _results(results, "Maya", code, seconds, log)


def run_unreal(editor: str, checks_dir: str, only=(), timeout: float = UNREAL_TIMEOUT) -> dict:
    checks_dir = os.path.abspath(checks_dir)
    results = _fresh(os.path.join(checks_dir, "unreal_results.json"))
    log = os.path.join(checks_dir, "unreal.log")
    folder = os.path.join(checks_dir, "_unreal_project")
    project = unreal_project(folder, unreal_version(editor))
    env = app_env({"PARITY_CHECKS": checks_dir, "UE-LocalDataCachePath": f"{unreal_cache(folder)}/Local"})
    code, seconds = _run(unreal_command(editor, project, ["--quit", *_only(only)]), log, env, timeout)
    return _results(results, "Unreal", code, seconds, log)


def run_unreal_lookdev(editor: str, checks_dir: str, timeout: float = UNREAL_TIMEOUT) -> dict:
    """Render the material library in Unreal (DIR/lookdev) and compare each
    image with the reference renderer: results in the same shape as the cases'
    ({"cases": {material: {"status", ...}}})."""
    from .shading.compare import judge_unreal_lookdev

    checks_dir = os.path.abspath(checks_dir)
    out = os.path.join(checks_dir, "lookdev")
    os.makedirs(out, exist_ok=True)
    path = _fresh(os.path.join(out, "unreal_lookdev.json"))
    log = os.path.join(checks_dir, "unreal_lookdev.log")
    folder = os.path.join(checks_dir, "_unreal_project")
    project = unreal_project(folder, unreal_version(editor))
    env = app_env({"UE-LocalDataCachePath": f"{unreal_cache(folder)}/Local"})
    cmd = unreal_command(editor, project, ["--out", out.replace("\\", "/"), "--quit"], UNREAL_LOOKDEV_SCRIPT,
                         keep_open=True)
    code, seconds = _run(cmd, log, env, timeout)
    results = _results(path, "Unreal", code, seconds, log)
    if results.get("materials") and not results.get("error"):
        results["cases"] = judge_unreal_lookdev(results["materials"])
    return results


def _render_args(usd: str, out: str, size: str, frames: str | None) -> list[str]:
    return ["--usd", usd.replace("\\", "/"), "--out", out.replace("\\", "/"), "--size", size,
            *(["--frames", frames] if frames else [])]


def run_maya_playblast(mayapy: str, usd: str, out: str, size: str = "960x540", frames: str | None = None,
                       timeout: float = MAYA_TIMEOUT) -> dict:
    """Render the shot through its camera in headless Maya: out/maya.<frame>.png."""
    os.makedirs(out, exist_ok=True)
    results = _fresh(os.path.join(out, "maya_playblast.json"))
    log = os.path.join(out, "maya_playblast.log")
    code, seconds = _run([mayapy, MAYA_PLAYBLAST_SCRIPT, *_render_args(usd, out, size, frames)], log,
                         app_env(MAYA_CORE_PROFILE), timeout)
    return _results(results, "Maya", code, seconds, log)


def run_unreal_playblast(editor: str, usd: str, out: str, project_dir: str, size: str = "960x540",
                         frames: str | None = None, timeout: float = UNREAL_TIMEOUT) -> dict:
    """Import the shot and render its Level Sequence in Unreal: out/unreal.<frame>.png and .pfm."""
    os.makedirs(out, exist_ok=True)
    results = _fresh(os.path.join(out, "unreal_playblast.json"))
    log = os.path.join(out, "unreal_playblast.log")
    project = unreal_project(project_dir, unreal_version(editor))
    env = app_env({"UE-LocalDataCachePath": f"{unreal_cache(project_dir)}/Local"})
    cmd = unreal_command(editor, project, [*_render_args(usd, out, size, frames), "--quit"],
                         UNREAL_PLAYBLAST_SCRIPT, keep_open=True)
    code, seconds = _run(cmd, log, env, timeout)
    return _results(results, "Unreal", code, seconds, log)


def run_unreal_display_lut(editor: str, out: str, project_dir: str, ev: float = 0.0,
                           timeout: float = UNREAL_TIMEOUT) -> dict:
    """Render the display-LUT measurement frame in Play-In-Editor: out/display_lut_frame.png."""
    os.makedirs(out, exist_ok=True)
    results = _fresh(os.path.join(out, "unreal_display_lut.json"))
    log = os.path.join(out, "unreal_display_lut.log")
    project = unreal_project(project_dir, unreal_version(editor))
    env = app_env({"UE-LocalDataCachePath": f"{unreal_cache(project_dir)}/Local"})
    cmd = unreal_command(editor, project, ["--out", out.replace("\\", "/"), "--ev", str(ev), "--quit"],
                         UNREAL_DISPLAY_LUT_SCRIPT, keep_open=True)
    code, seconds = _run(cmd, log, env, timeout)
    return _results(results, "Unreal", code, seconds, log)


UNREAL_EDIT_SCRIPT = os.path.join(REPO, "unreal", "tests", "run_unreal_edit.py")


def run_unreal_edit(editor: str, edit_json: str, out: str, project_dir: str, size: str = "960x540",
                    timeout: float = UNREAL_TIMEOUT) -> dict:
    """Build the edit's master sequence in Unreal, check it and render it: out/edit.<frame>.png."""
    os.makedirs(out, exist_ok=True)
    results = _fresh(os.path.join(out, "unreal_edit.json"))
    log = os.path.join(out, "unreal_edit.log")
    project = unreal_project(project_dir, unreal_version(editor))
    env = app_env({"UE-LocalDataCachePath": f"{unreal_cache(project_dir)}/Local"})
    cmd = unreal_command(editor, project, ["--edit", edit_json.replace("\\", "/"), "--out", out.replace("\\", "/"),
                                           "--size", size, "--quit"], UNREAL_EDIT_SCRIPT, keep_open=True)
    code, seconds = _run(cmd, log, env, timeout)
    return _results(results, "Unreal", code, seconds, log)


def passed(results: dict) -> bool:
    cases = results.get("cases") or {}
    return not results.get("error") and bool(cases) and all(c.get("status") in ("PASS", "MEASURED")
                                                            for c in cases.values())


def summary(app: str, results: dict, what: str = "cases") -> list[str]:
    """One line per case and a line per difference, under a heading with the version."""
    cases = results.get("cases") or {}
    version = results.get(app.lower()) or ""
    head = f"{app} {version}".strip()
    if results.get("error"):
        lines = [f"{head}: ERROR {results['error'].strip().splitlines()[-1]}"]
    else:
        ok = sum(c.get("status") == "PASS" for c in cases.values())
        measured = sum(c.get("status") == "MEASURED" for c in cases.values())
        lines = [f"{head}: {ok} of {len(cases)} {what} pass{f', {measured} measured' if measured else ''}"
                 f" ({results.get('seconds', '?')} s)"]
    for name, case in cases.items():
        line = f"  [{case.get('status')}] {name}"
        if case.get("shading"):                        # a look-dev material: how far from the reference
            line += f"  shading ΔE2000 mean {case['shading']['mean_de']:.2f} p99 {case['shading']['p99_de']:.2f}"
            if case.get("final"):
                line += f"  |  Unreal's game frame: mean {case['final']['mean_de']:.2f}"
        lines.append(line)
        lines += [f"      {d}" for d in case.get("differences", [])[:25]]
        if case.get("status") == "ERROR":
            lines.append(f"      {case.get('error')}")
    return lines


__all__ = ["find_mayapy", "find_unreal", "passed", "run_maya", "run_unreal", "summary", "unreal_command",
           "unreal_project"]
