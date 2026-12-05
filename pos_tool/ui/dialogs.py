"""Dialog asking for information missing when a PoS is issued."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QDoubleValidator
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QScrollArea, QVBoxLayout, QWidget,
)

from ..domain.missing import CHOICE, NUMBER, Question
from ..schema import T
from ..util import fmt_number, to_int, to_text
from .widgets import button


class MissingInfoDialog(QDialog):
    def __init__(self, title: str, questions: list[Question], parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(560)
        self.questions = questions
        self.inputs: dict[str, QLineEdit | QComboBox] = {}
        self.remember: dict[str, QCheckBox] = {}

        layout = QVBoxLayout(self)
        intro = QLabel("Some information for the PoS is missing. Fill in what is known; "
                       "fields left empty stay empty on the PoS.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        body = QWidget()
        grid = QGridLayout(body)
        grid.setColumnStretch(1, 1)
        for row, q in enumerate(questions):
            label = QLabel(q.label + (" *" if q.required else ""))
            if q.note:
                label.setToolTip(q.note)
            grid.addWidget(label, row * 2, 0)
            if q.kind == CHOICE:
                widget = QComboBox()
                widget.addItems(q.choices)
                if q.default in q.choices:
                    widget.setCurrentText(q.default)
            else:
                widget = QLineEdit(q.default)
                if q.kind == NUMBER:
                    validator = QDoubleValidator()
                    validator.setNotation(QDoubleValidator.StandardNotation)
                    widget.setValidator(validator)
                    widget.setPlaceholderText("number")
                widget.textChanged.connect(self._update)
            self.inputs[q.key] = widget
            grid.addWidget(widget, row * 2, 1)
            if q.can_remember:
                box = QCheckBox("Remember")
                box.setToolTip("Store the value in Settings for the next PoS")
                self.remember[q.key] = box
                grid.addWidget(box, row * 2, 2)
            if q.note:
                note = QLabel(q.note)
                note.setObjectName("muted")
                note.setWordWrap(True)
                grid.addWidget(note, row * 2 + 1, 1, 1, 2)
        grid.setRowStretch(len(questions) * 2, 1)   # rows keep their height, space goes below
        grid.setVerticalSpacing(6)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = button("Cancel", variant="ghost")
        cancel.clicked.connect(self.reject)
        self.ok = button("Issue PoS", variant="primary")
        self.ok.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(self.ok)
        layout.addLayout(buttons)
        self._update()

    def _update(self, *_):
        values = self.values()
        self.ok.setEnabled(all(values[q.key].strip() for q in self.questions if q.required))

    def values(self) -> dict[str, str]:
        out = {}
        for key, widget in self.inputs.items():
            text = widget.currentText() if isinstance(widget, QComboBox) else widget.text()
            out[key] = text.replace(",", ".") if self._kind(key) == NUMBER else text
        return out

    def _kind(self, key: str) -> str:
        return next(q.kind for q in self.questions if q.key == key)

    def remembered(self) -> set[str]:
        return {key for key, box in self.remember.items() if box.isChecked()}


def replace_decision(parent):
    """register.ReplaceDecision asking whether a real tranche replaces a preliminary one."""
    def decide(preliminary: dict, volume: float) -> bool:
        answer = QMessageBox.question(
            parent, "Preliminary tranche",
            f"Preliminary tranche {to_int(preliminary.get(T.NUMBER))} of contract "
            f"{to_text(preliminary.get(T.CONTRACT))} has {fmt_number(preliminary.get(T.QUANTITY))} MWh, "
            f"the new tranche has {fmt_number(volume)} MWh.\n\n"
            "Yes: replace the preliminary tranche.\n"
            "No: keep it and insert the new tranche before it (preliminary tranches are renumbered).",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        return answer == QMessageBox.Yes
    return decide


def asker(parent):
    """missing.Ask implementation showing MissingInfoDialog."""
    def ask(title: str, questions: list[Question]):
        dialog = MissingInfoDialog(title, questions, parent)
        if dialog.exec() != QDialog.Accepted:
            return None
        return dialog.values(), dialog.remembered()
    return ask


class DiagnosticsDialog(QDialog):
    """Runs pos_tool.diagnostics and shows the report (copy / saved next to the logs)."""

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Diagnostics")
        self.resize(820, 520)
        self.settings = settings
        layout = QVBoxLayout(self)
        intro = QLabel("Tests saving (SQL, Excel), certificate and PDF on a temporary copy of the database. "
                       "The database itself is not changed. This takes up to a minute.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        layout.addWidget(self.text, 1)
        buttons = QHBoxLayout()
        self.saved = QLabel()
        self.saved.setObjectName("muted")
        buttons.addWidget(self.saved, 1)
        close = button("Close", variant="ghost")
        close.clicked.connect(self.accept)
        self.copy = button("Copy report")
        self.copy.clicked.connect(lambda: QApplication.clipboard().setText(self.text.toPlainText()))
        self.start = button("Run", variant="primary")
        self.start.clicked.connect(self.run)
        for widget in (close, self.copy, self.start):
            buttons.addWidget(widget)
        layout.addLayout(buttons)

    def _progress(self, line: str) -> None:
        self.text.appendPlainText(line)
        QApplication.processEvents()

    def run(self) -> None:
        from pathlib import Path

        from .. import diagnostics
        self.text.clear()
        self.start.setEnabled(False)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            report = diagnostics.run(self.settings, self._progress)
        finally:
            QApplication.restoreOverrideCursor()
            self.start.setEnabled(True)
        target = Path(__file__).resolve().parents[2] / "pos_tool_diagnostics.txt"
        try:
            target.write_text(report, encoding="utf-8")
            self.saved.setText(f"Saved to {target}")
        except OSError:
            self.saved.setText("")
