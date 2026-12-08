"""What the ParityTools editor plugin's Shot Validation panel shows, as JSON.

The panel (unreal/Plugins/ParityTools, C++/Slate) runs these through the
Python plugin and reads the file they write, so the rules stay the ones every
other Parity tool runs:

    validate_to_file(usd_path, json_path)      the validator on the shot
    level_check_to_file(usd_path, json_path)   the level against the shot's manifest
"""
from __future__ import annotations

import json
import os


def _write(path: str, data: dict) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    return path


def validate_to_file(usd_path: str, json_path: str) -> str:
    """{"usd", "summary", "ok", "issues": [{rule, severity, path, message, fixable, fix}]}"""
    from pxr import Usd

    from parity.config import ProjectConfig, find_config
    from parity.validate import validate
    try:
        stage = Usd.Stage.Open(usd_path) if os.path.isfile(usd_path) else None
    except Exception as exc:  # noqa: BLE001  pxr raises on a file it can't read: the panel shows why
        return _write(json_path, {"usd": usd_path, "error": f"cannot open {usd_path}: {exc}", "issues": []})
    if stage is None:
        return _write(json_path, {"usd": usd_path, "error": f"cannot open {usd_path}", "issues": []})
    cfg = ProjectConfig.load(find_config(os.path.dirname(os.path.abspath(usd_path))))
    report = validate(stage, cfg)
    return _write(json_path, {"usd": usd_path, "summary": report.summary(), "ok": report.ok,
                              "issues": [i.as_dict() for i in report.issues]})


def level_check_to_file(usd_path: str, json_path: str) -> str:
    """The level check (verify_level) as issues: each difference is an error."""
    from .verify import verify_level
    problems = verify_level(usd_path)
    issues = [{"rule": "LEVEL", "severity": "error", "path": p.split(":", 1)[0], "message": p,
               "fixable": False, "fix": None} for p in problems]
    return _write(json_path, {"usd": usd_path, "ok": not problems, "issues": issues,
                              "summary": "level matches the file" if not problems
                              else f"the level differs from the file in {len(problems)} place(s)"})


__all__ = ["level_check_to_file", "validate_to_file"]
