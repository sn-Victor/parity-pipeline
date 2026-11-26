"""Rule engine for USD validation.

A rule is a function decorated with @rule that yields Issues. Issues can carry
an autofix callable; `Report.apply_fixes()` runs them on the stage's current
edit target, so fixes can go into a separate override layer instead of
touching the artist's file.
"""
from __future__ import annotations

import html
import json
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Callable, Iterable, Iterator

from pxr import Usd

from ..config import ProjectConfig


class Severity(IntEnum):
    INFO = 0
    WARNING = 1
    ERROR = 2

    def __str__(self):
        return self.name.lower()


@dataclass
class Issue:
    rule: str
    severity: Severity
    path: str
    message: str
    fix: Callable[[], None] | None = field(default=None, repr=False)
    fix_description: str | None = None

    def as_dict(self) -> dict:
        return {"rule": self.rule, "severity": str(self.severity), "path": self.path,
                "message": self.message, "fixable": self.fix is not None,
                "fix": self.fix_description}


@dataclass
class Rule:
    id: str
    category: str
    severity: Severity
    title: str
    fn: Callable[["Context"], Iterable[Issue]]


RULES: dict[str, Rule] = {}


def rule(id: str, category: str, severity: Severity, title: str):
    def deco(fn):
        if id in RULES:
            raise ValueError(f"duplicate rule id {id}")
        RULES[id] = Rule(id, category, severity, title, fn)
        return fn
    return deco


@dataclass
class Context:
    stage: Usd.Stage
    config: ProjectConfig
    _cache: dict = field(default_factory=dict)

    def issue(self, rule_id: str, path, message: str, fix=None, fix_description=None,
              severity: Severity | None = None) -> Issue:
        r = RULES[rule_id]
        return Issue(rule_id, severity if severity is not None else r.severity, str(path),
                     message, fix, fix_description)

    def prims(self) -> list[Usd.Prim]:
        if "prims" not in self._cache:
            self._cache["prims"] = [p for p in self.stage.Traverse() if not p.IsAbstract()]
        return self._cache["prims"]

    def prims_of(self, schema) -> list[Usd.Prim]:
        key = ("type", schema)
        if key not in self._cache:
            self._cache[key] = [p for p in self.prims() if p.IsA(schema)]
        return self._cache[key]


@dataclass
class Report:
    stage_path: str
    issues: list[Issue]
    rules_run: list[str]

    def by_severity(self, sev: Severity) -> list[Issue]:
        return [i for i in self.issues if i.severity == sev]

    @property
    def errors(self) -> list[Issue]:
        return self.by_severity(Severity.ERROR)

    @property
    def warnings(self) -> list[Issue]:
        return self.by_severity(Severity.WARNING)

    @property
    def ok(self) -> bool:
        return not self.errors

    def fixable(self) -> list[Issue]:
        return [i for i in self.issues if i.fix is not None]

    def apply_fixes(self) -> list[Issue]:
        applied = []
        for issue in self.fixable():
            issue.fix()
            applied.append(issue)
        return applied

    # ---------------------------------------------------------------- output
    def summary(self) -> str:
        return (f"{len(self.errors)} error(s), {len(self.warnings)} warning(s), "
                f"{len(self.by_severity(Severity.INFO))} info, {len(self.fixable())} auto-fixable")

    def to_text(self, color: bool = False) -> str:
        colors = {Severity.ERROR: "\033[31m", Severity.WARNING: "\033[33m", Severity.INFO: "\033[36m"}
        reset = "\033[0m" if color else ""
        lines = [f"Parity validation: {self.stage_path}"]
        for issue in sorted(self.issues, key=lambda i: (-i.severity, i.rule, i.path)):
            c = colors[issue.severity] if color else ""
            fix = "  [fixable]" if issue.fix else ""
            lines.append(f"  {c}{str(issue.severity).upper():7}{reset} {issue.rule}  {issue.path}\n"
                         f"          {issue.message}{fix}")
        lines.append(("PASSED  " if self.ok else "FAILED  ") + self.summary())
        return "\n".join(lines)

    def to_json(self) -> str:
        return json.dumps({"stage": self.stage_path, "ok": self.ok, "summary": self.summary(),
                           "rules": self.rules_run,
                           "issues": [i.as_dict() for i in self.issues]}, indent=2)

    def to_html(self) -> str:
        sev_color = {"error": "#d64545", "warning": "#d99a1e", "info": "#3b82c4"}
        rows = []
        for i in sorted(self.issues, key=lambda i: (-i.severity, i.rule, i.path)):
            s = str(i.severity)
            rows.append(
                f"<tr><td><span class=pill style='background:{sev_color[s]}'>{s}</span></td>"
                f"<td><code>{html.escape(i.rule)}</code></td><td><code>{html.escape(i.path)}</code></td>"
                f"<td>{html.escape(i.message)}</td><td>{'yes' if i.fix else ''}</td></tr>")
        status = "PASSED" if self.ok else "FAILED"
        return f"""<!doctype html><meta charset=utf-8><title>Parity validation</title>
<style>
:root{{color-scheme:light dark;--bg:#fff;--fg:#1c1c1e;--mute:#6b6b70;--line:#e3e3e6}}
@media (prefers-color-scheme:dark){{:root{{--bg:#151517;--fg:#ececef;--mute:#9a9aa1;--line:#2c2c30}}}}
body{{font:14px/1.45 system-ui,sans-serif;background:var(--bg);color:var(--fg);margin:24px;max-width:1200px}}
h1{{font-size:20px;margin:0 0 4px}} .mute{{color:var(--mute)}}
table{{border-collapse:collapse;width:100%;margin-top:16px}}
td,th{{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}}
.pill{{color:#fff;border-radius:10px;padding:1px 8px;font-size:12px}}
.status{{font-weight:600;color:{'#2f9e5b' if self.ok else '#d64545'}}}
code{{font-size:12.5px}}
</style>
<h1>Parity validation</h1>
<div class=mute><code>{html.escape(self.stage_path)}</code></div>
<p><span class=status>{status}</span> &middot; {html.escape(self.summary())}</p>
<table><tr><th>Severity</th><th>Rule</th><th>Prim</th><th>Message</th><th>Fixable</th></tr>
{''.join(rows) or '<tr><td colspan=5>No issues.</td></tr>'}</table>"""


def validate(stage: Usd.Stage, config: ProjectConfig | None = None,
             select: Iterable[str] | None = None, ignore: Iterable[str] | None = None) -> Report:
    """Run rules (all by default; `select`/`ignore` take ids or id prefixes like 'M')."""
    from . import rules  # noqa: F401  (registers rules)

    config = config or ProjectConfig()
    ctx = Context(stage, config)
    select = list(select or [])
    ignore = list(ignore or [])

    def wanted(rid: str) -> bool:
        if select and not any(rid.startswith(s) for s in select):
            return False
        return not any(rid.startswith(s) for s in ignore)

    issues: list[Issue] = []
    run: list[str] = []
    for rid, r in RULES.items():
        if not wanted(rid):
            continue
        run.append(rid)
        try:
            issues.extend(r.fn(ctx))
        except Exception as exc:  # a crashing rule must not hide the others
            issues.append(Issue(rid, Severity.ERROR, "/", f"rule crashed: {exc!r}"))
    return Report(stage.GetRootLayer().identifier, issues, run)


def iter_rules() -> Iterator[Rule]:
    from . import rules  # noqa: F401
    return iter(RULES.values())
