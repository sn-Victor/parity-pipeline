"""Parity's Maya panel in Qt (PySide6 in Maya 2025+, PySide2 before): Parity >
Game Data. Two tabs:

  Game data   one field per attribute of the contract (parity.schema.GAME_ATTRS:
              menus for tokens, check boxes, a mass spin box, tags, a Blueprint
              path), each checked as you type with the check the validator runs,
              plus a table of Blueprint overrides. Apply / Load / Clear work on
              the selected transforms (parity_maya.gamedata).
  Validate    exports the selection to a scratch USD the way Export does and
              lists the validator's issues by severity, rule, prim and message;
              double-click a row to select the node the prim came from.

The fields are built from the schema, so a game attribute added there shows
up here with its widget, default, tooltip and check.

    from parity_maya import qt_panel
    qt_panel.show()
"""
from __future__ import annotations

import os
import tempfile

from maya import cmds

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:  # Maya 2024 and before
    from PySide2 import QtCore, QtGui, QtWidgets

from parity.gamedata import split_tags
from parity.schema import GAME_ATTRS, GAME_TOKEN_CHOICES

from . import gamedata

OBJECT_NAME = "ParityGameDataPanel"
SEVERITY_COLOURS = {"error": "#e8453c", "warning": "#f5b52a", "info": "#8b95a8"}


def _short(name: str) -> str:
    return name.split(":", 1)[1]


def _label(name: str) -> str:
    words = _short(name)
    out = "".join(" " + c.lower() if c.isupper() else c for c in words)
    out = (out[:1].upper() + out[1:]).replace("Lod ", "LOD ")
    return out


class GameDataForm(QtWidgets.QWidget):
    """The contract's game attributes as a form; values() / set_values() speak
    USD attribute names, as parity_maya.gamedata does."""

    changed = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.fields, self.errors = {}, {}
        form = QtWidgets.QFormLayout(self)
        form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        for spec in GAME_ATTRS:
            widget = self._widget(spec)
            widget.setToolTip(spec.doc + (f" ({spec.applies_to} only)" if spec.applies_to != "any" else ""))
            widget.setObjectName(_short(spec.name))
            error = QtWidgets.QLabel()
            error.setStyleSheet(f"color: {SEVERITY_COLOURS['error']};")
            error.setWordWrap(True)
            error.hide()
            box = QtWidgets.QVBoxLayout()
            box.setContentsMargins(0, 0, 0, 0)
            box.addWidget(widget)
            box.addWidget(error)
            form.addRow(_label(spec.name), box)
            self.fields[spec.name], self.errors[spec.name] = widget, error
        self.overrides = QtWidgets.QTableWidget(0, 2)
        self.overrides.setObjectName("bpOverrides")
        self.overrides.setHorizontalHeaderLabels(["Blueprint variable", "Value"])
        self.overrides.horizontalHeader().setStretchLastSection(True)
        self.overrides.verticalHeader().hide()
        self.overrides.setMinimumHeight(90)
        self.overrides.setToolTip("Instance Editable Blueprint variables: game:bp:<Name>")
        add, remove = QtWidgets.QPushButton("Add"), QtWidgets.QPushButton("Remove")
        add.clicked.connect(lambda: self.add_override("", ""))
        remove.clicked.connect(lambda: self.overrides.removeRow(max(0, self.overrides.currentRow())))
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(add)
        buttons.addWidget(remove)
        buttons.addStretch(1)
        box = QtWidgets.QVBoxLayout()
        box.addWidget(self.overrides)
        box.addLayout(buttons)
        form.addRow("Blueprint overrides", box)
        self.check()

    def _widget(self, spec):
        default = spec.default
        if spec.name in GAME_TOKEN_CHOICES:
            w = QtWidgets.QComboBox()
            w.addItems(list(GAME_TOKEN_CHOICES[spec.name]))
            w.setCurrentText(default)
            w.currentTextChanged.connect(self._edited)
        elif isinstance(default, bool):
            w = QtWidgets.QCheckBox()
            w.setChecked(default)
            w.toggled.connect(self._edited)
        elif isinstance(default, float):
            w = QtWidgets.QDoubleSpinBox()
            w.setRange(0.0, 1.0e6)
            w.setDecimals(2)
            w.setSpecialValueText("auto")       # 0 kg: Unreal computes the mass
            w.setValue(default)
            w.valueChanged.connect(self._edited)
        else:
            w = QtWidgets.QLineEdit()
            w.setPlaceholderText("Interactable, Door.Locked" if isinstance(default, list) else "/Game/BP/BP_Door")
            w.textChanged.connect(self._edited)
        return w

    def _edited(self, *_):
        self.check()
        self.changed.emit()

    def add_override(self, name: str, value) -> None:
        row = self.overrides.rowCount()
        self.overrides.insertRow(row)
        self.overrides.setItem(row, 0, QtWidgets.QTableWidgetItem(name))
        self.overrides.setItem(row, 1, QtWidgets.QTableWidgetItem(str(value)))

    def values(self) -> dict:
        """{USD name: value} for what differs from the schema default, Blueprint overrides included."""
        out = {}
        for spec in GAME_ATTRS:
            w = self.fields[spec.name]
            if isinstance(w, QtWidgets.QComboBox):
                value = w.currentText()
            elif isinstance(w, QtWidgets.QCheckBox):
                value = w.isChecked()
            elif isinstance(w, QtWidgets.QDoubleSpinBox):
                value = float(w.value())
            elif isinstance(spec.default, list):
                value = split_tags(w.text())
            else:
                value = w.text().strip()
            if value != spec.default:
                out[spec.name] = value
        for row in range(self.overrides.rowCount()):
            name, value = (self.overrides.item(row, c) for c in (0, 1))
            if name and name.text().strip():
                out[f"game:bp:{name.text().strip()}"] = _parse(value.text() if value else "")
        return out

    def set_values(self, data: dict) -> None:
        for spec in GAME_ATTRS:
            w, value = self.fields[spec.name], data.get(spec.name, spec.default)
            w.blockSignals(True)
            if isinstance(w, QtWidgets.QComboBox):
                w.setCurrentText(value)
            elif isinstance(w, QtWidgets.QCheckBox):
                w.setChecked(bool(value))
            elif isinstance(w, QtWidgets.QDoubleSpinBox):
                w.setValue(float(value))
            else:
                w.setText(", ".join(value) if isinstance(value, list) else str(value or ""))
            w.blockSignals(False)
        self.overrides.setRowCount(0)
        for key, value in data.items():
            if key.startswith("game:bp:"):
                self.add_override(key[len("game:bp:"):], value)
        self.check()

    def check(self) -> dict[str, str]:
        """Each field through the schema's own check (what the validator's D-rules run)."""
        problems = {}
        values = self.values()
        for spec in GAME_ATTRS:
            message = spec.check(values[spec.name]) if spec.check and spec.name in values else None
            label = self.errors[spec.name]
            label.setText(message or "")
            label.setVisible(bool(message))
            if message:
                problems[spec.name] = message
        return problems


def _parse(text: str):
    for cast in (int, float):
        try:
            return cast(text)
        except ValueError:
            pass
    return text.lower() == "true" if text.lower() in ("true", "false") else text


class IssueTable(QtWidgets.QTableWidget):
    """The validator's issues, coloured by severity."""

    def __init__(self, parent=None):
        super().__init__(0, 4, parent)
        self.setObjectName("issues")
        self.setHorizontalHeaderLabels(["Severity", "Rule", "Prim", "Message"])
        self.horizontalHeader().setStretchLastSection(True)
        self.verticalHeader().hide()
        self.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.setWordWrap(True)

    def show_issues(self, issues: list[dict]) -> None:
        order = {"error": 0, "warning": 1, "info": 2}
        issues = sorted(issues, key=lambda i: (order.get(i["severity"], 3), i["rule"]))
        self.setRowCount(len(issues))
        for row, issue in enumerate(issues):
            severity = issue["severity"] + (" (fix)" if issue.get("fixable") else "")
            for col, text in enumerate((severity, issue["rule"], issue["path"], issue["message"])):
                item = QtWidgets.QTableWidgetItem(text)
                item.setToolTip(issue["message"])
                if col == 0:
                    item.setForeground(QtGui.QBrush(QtGui.QColor(SEVERITY_COLOURS.get(issue["severity"], "#cccccc"))))
                self.setItem(row, col, item)
        self.resizeColumnsToContents()
        self.horizontalHeader().setStretchLastSection(True)
        self.resizeRowsToContents()


class GameDataPanel(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName(OBJECT_NAME)
        self.setWindowTitle("Parity Game Data")
        tabs = QtWidgets.QTabWidget()
        # --- game data
        page = QtWidgets.QWidget()
        self.form = GameDataForm()
        self.status = QtWidgets.QLabel("Applies to the selected transforms.")
        self.status.setObjectName("status")
        apply_, load, clear = (QtWidgets.QPushButton(t) for t in ("Apply to selection", "Load from selection", "Clear"))
        apply_.clicked.connect(self.apply)
        load.clicked.connect(self.load)
        clear.clicked.connect(self.clear)
        row = QtWidgets.QHBoxLayout()
        for b in (apply_, load, clear):
            row.addWidget(b)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.form)
        layout = QtWidgets.QVBoxLayout(page)
        layout.addWidget(self.status)
        layout.addWidget(scroll, 1)
        layout.addLayout(row)
        tabs.addTab(page, "Game data")
        # --- validate
        page = QtWidgets.QWidget()
        self.summary = QtWidgets.QLabel("Export the selection to a scratch file and validate it.")
        self.summary.setObjectName("summary")
        run = QtWidgets.QPushButton("Validate selection")
        run.clicked.connect(self.validate_selection)
        self.issues = IssueTable()
        self.issues.itemDoubleClicked.connect(self._select_prim)
        layout = QtWidgets.QVBoxLayout(page)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(self.summary, 1)
        top.addWidget(run)
        layout.addLayout(top)
        layout.addWidget(self.issues, 1)
        tabs.addTab(page, "Validate")
        self.tabs = tabs
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.addWidget(tabs)

    def _selection(self) -> list[str]:
        return cmds.ls(selection=True, type="transform", long=True) or []

    def apply(self) -> int:
        nodes = self._selection()
        problems = self.form.check()
        if not nodes:
            self.status.setText("Select transforms to tag.")
            return 0
        if problems:
            self.status.setText(f"Not applied: {len(problems)} field(s) need fixing.")
            return 0
        gamedata.clear_game_data(nodes)
        values = self.form.values()
        if values:
            gamedata.set_game_data(nodes, **values)
        self.status.setText(f"Tagged {len(nodes)} object(s) with {len(values)} attribute(s).")
        return len(nodes)

    def load(self) -> dict:
        nodes = self._selection()
        data = gamedata.read_game_data(nodes[0]) if nodes else {}
        self.form.set_values(data)
        self.status.setText(f"Loaded from {nodes[0].rsplit('|', 1)[-1]}." if nodes else "Nothing selected.")
        return data

    def clear(self) -> None:
        nodes = self._selection()
        gamedata.clear_game_data(nodes)
        self.form.set_values({})
        self.status.setText(f"Cleared {len(nodes)} object(s).")

    def validate_selection(self) -> dict:
        from . import export
        path = os.path.join(tempfile.mkdtemp(prefix="parity_validate_"), "selection.usda")
        try:
            report = export.export_usd(path, selection=True, report_html=False)
        except RuntimeError as exc:
            self.summary.setText(str(exc))
            self.issues.setRowCount(0)
            return {"error": str(exc), "issues": []}
        issues = [i.as_dict() for i in report.issues]
        self.issues.show_issues(issues)
        self.summary.setText(report.summary())
        self.tabs.setCurrentIndex(1)
        return {"summary": report.summary(), "issues": issues}

    def _select_prim(self, item) -> None:
        name = self.issues.item(item.row(), 2).text().rstrip("/").rsplit("/", 1)[-1]
        nodes = cmds.ls(name, long=True, type="transform") if name else []
        if nodes:
            cmds.select(nodes[0], replace=True)


_panel = None


def show():
    """Opens the panel, docked as a workspace control where Maya's mixin is available."""
    global _panel
    try:
        from maya.app.general.mayaMixin import MayaQWidgetDockableMixin

        class DockablePanel(MayaQWidgetDockableMixin, GameDataPanel):
            pass
        if cmds.workspaceControl(f"{OBJECT_NAME}WorkspaceControl", exists=True):
            cmds.deleteUI(f"{OBJECT_NAME}WorkspaceControl")
        _panel = DockablePanel()
        _panel.show(dockable=True, floating=True, width=420, height=560)
    except ImportError:
        _panel = GameDataPanel()
        _panel.resize(420, 560)
        _panel.show()
    return _panel


__all__ = ["GameDataForm", "GameDataPanel", "IssueTable", "show"]
