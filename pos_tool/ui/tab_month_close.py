"""Month close tab: open points of the register up to a delivery month (``domain/checks.month_close``)."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import archive
from ..domain import checks
from ..util import add_months, fmt_month
from .theme import style_table
from .widgets import button, month_edit, qdate_to_datetime

COLUMNS = ["Area", "Month", "PoS / tranche", "Detail"]


class MonthCloseTab(QWidget):
    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self.findings: list[checks.Finding] = []
        self.on_open_certificate = None      # set by MainWindow: callable(line)
        self.on_open_tranche = None          # set by MainWindow: callable(tranche)
        self.done_once = False
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Delivery month:"))
        today = datetime.today()
        self.month = month_edit(add_months(datetime(today.year, today.month, 1), -1))
        bar.addWidget(self.month)
        self.only_month = QCheckBox("Only this month")
        self.only_month.setToolTip("Without it, all months up to the selected one are checked "
                                   "(older open points included)")
        self.documents = QCheckBox("Look for PoS documents in the archive")
        self.documents.setToolTip("Incoming PoS without a document in the certificate archive (Settings). "
                                  "Can take a while on a network drive.")
        self.area = QComboBox()
        self.area.setToolTip("Show one kind of open point")
        self.run_btn = button("Check", variant="primary", tooltip="Find the open points")
        for widget in (self.only_month, self.documents):
            bar.addWidget(widget)
        bar.addStretch(1)
        bar.addWidget(QLabel("Show:"))
        bar.addWidget(self.area)
        bar.addWidget(self.run_btn)
        layout.addLayout(bar)
        note = QLabel(
            "Not transferred: incoming PoS with volume left. Over-transferred: more volume issued than the "
            "incoming line has (e.g. after a correction). Preliminary: planned tranche of a past month not "
            "replaced by a delivery. Invoice: real tranche without an invoice number. Tranche volume: tranche "
            "quantity differs from its PoS lines. Source: Previous PoS not found. Double-click opens the record.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        style_table(self.table)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)
        self.summary = QLabel()
        self.summary.setObjectName("muted")
        layout.addWidget(self.summary)
        self.run_btn.clicked.connect(self.run)
        self.area.currentIndexChanged.connect(self.show_findings)
        self.table.cellDoubleClicked.connect(self.open_row)
        state.data_changed.connect(self.on_data_changed)

    def on_data_changed(self) -> None:
        if self.done_once and self.isVisible():
            self.run()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.done_once:
            self.run()

    def run(self) -> None:
        db = self.state.db
        if db is None:
            self.findings = []
            self.show_findings()
            self.summary.setText("No database loaded.")
            return
        month = qdate_to_datetime(self.month.date())
        root = self.state.settings.get("certificate_archive") if self.documents.isChecked() else None
        try:                                 # nothing is changed: no attempt() / discard needed
            self.findings = checks.month_close(
                db, self.state.settings, month, since=month if self.only_month.isChecked() else None,
                archive_root=root or None, find_documents=archive.find_documents)
        except Exception as exc:
            self.findings = []
            QMessageBox.warning(self, "Month close", str(exc))
        self.done_once = True
        current = self.area.currentData()
        self.area.blockSignals(True)
        self.area.clear()
        self.area.addItem(f"All ({len(self.findings)})", None)
        for area in checks.AREAS:
            count = sum(f.area == area for f in self.findings)
            if count:
                self.area.addItem(f"{area} ({count})", area)
        index = self.area.findData(current)
        self.area.setCurrentIndex(max(index, 0))
        self.area.blockSignals(False)
        self.show_findings()
        scope = fmt_month(month) if self.only_month.isChecked() else f"up to {fmt_month(month)}"
        self.summary.setText(f"{len(self.findings)} open point(s), delivery months {scope}."
                             if self.findings else f"No open points, delivery months {scope}.")

    def visible_findings(self) -> list[checks.Finding]:
        area = self.area.currentData()
        return [f for f in self.findings if area is None or f.area == area]

    def show_findings(self, *_) -> None:
        shown = self.visible_findings()
        self.table.setRowCount(len(shown))
        for r, finding in enumerate(shown):
            for c, text in enumerate([finding.area, fmt_month(finding.month), finding.reference, finding.detail]):
                cell = QTableWidgetItem(text)
                if c == 1:
                    cell.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(r, c, cell)
        self.table.resizeColumnsToContents()
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)          # stretch again after the resize to contents
        header.setStretchLastSection(True)

    def open_row(self, r: int, _column: int = 0) -> None:
        shown = self.visible_findings()
        if not 0 <= r < len(shown) or shown[r].row is None:
            return
        finding = shown[r]
        target = self.on_open_tranche if finding.kind == "tranche" else self.on_open_certificate
        if target is not None:
            target(finding.row)
