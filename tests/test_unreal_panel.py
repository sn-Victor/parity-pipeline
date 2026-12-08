"""What the ParityTools plugin's Shot Validation panel reads
(unreal/Python/parity_unreal/panel.py): the validator's report as JSON. The
C++ side parses exactly these keys (ParityValidation.cpp)."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _panel():
    spec = importlib.util.spec_from_file_location("parity_unreal_panel",
                                                  ROOT / "unreal" / "Python" / "parity_unreal" / "panel.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)                 # no `unreal` needed for the validator half
    return module


def test_the_broken_shot_reports_its_issues_in_the_keys_the_plugin_reads(sample_dir, tmp_path):
    out = tmp_path / "report.json"
    _panel().validate_to_file(str(sample_dir / "shots" / "sq01" / "sh020" / "sh020.usda"), str(out))
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["ok"] is False and "error(s)" in data["summary"]
    issue = data["issues"][0]
    assert set(issue) >= {"rule", "severity", "path", "message", "fixable"}
    assert {"S001", "D001", "N001"} <= {i["rule"] for i in data["issues"]}
    assert {i["severity"] for i in data["issues"]} <= {"error", "warning", "info"}


def test_a_clean_shot_is_ok_and_a_missing_file_is_an_error(sample_dir, tmp_path):
    panel = _panel()
    clean = tmp_path / "clean.json"
    panel.validate_to_file(str(sample_dir / "shots" / "sq01" / "sh010" / "sh010.usda"), str(clean))
    assert json.loads(clean.read_text(encoding="utf-8"))["ok"] is True
    missing = tmp_path / "missing.json"
    panel.validate_to_file(str(tmp_path / "nope.usda"), str(missing))
    data = json.loads(missing.read_text(encoding="utf-8"))
    assert data["error"].startswith("cannot open") and data["issues"] == []
