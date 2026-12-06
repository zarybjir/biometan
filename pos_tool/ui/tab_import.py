"""Import tab: incoming PoS documents -> PoS sheet (and tranches).

Reading documents is done by the readers in ``domain/importer.py``; this tab only shows what was read,
lets the user choose the purchase contract and starts ``importer.import_pos``. See docs/IMPORT.md.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..domain import importer, transfer
from ..schema import P, T
from ..util import fmt_date, fmt_number, to_int, to_text
from .dialogs import asker, replace_decision
from .theme import style_table
from .widgets import attempt, button

COLUMNS = ["File", "PoS", "Batch", "Supplier", "Issued", "Lines", "HHV [MWh]", "Purchase contract", "Status"]
CONTRACT_COL = COLUMNS.index("Purchase contract")


class ImportTab(QWidget):
    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self.items: list[importer.ImportedPoS] = []
        self.checks: list[importer.ImportCheck] = []
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.add_btn = button("Add documents...", tooltip="Read incoming PoS documents (files can also be dropped here)")
        self.clear_btn = button("Clear list", variant="ghost")
        self.tranches_box = QCheckBox("Create tranches")
        self.tranches_box.setChecked(True)
        self.tranches_box.setToolTip("One real tranche per purchase contract and delivery month; the first "
                                     "preliminary tranche is replaced as in the export.")
        self.import_btn = button("Import", variant="primary", tooltip="Add the PoS marked 'Ready' to the database")
        for widget in (self.add_btn, self.clear_btn):
            bar.addWidget(widget)
        bar.addStretch(1)
        bar.addWidget(self.tranches_box)
        bar.addWidget(self.import_btn)
        layout.addLayout(bar)
        self.note = QLabel()
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.load_errors = self.load_readers()
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        style_table(self.table)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)
        self.messages = QLabel("\n".join(self.load_errors))
        self.messages.setObjectName("muted")
        self.messages.setWordWrap(True)
        layout.addWidget(self.messages)
        self.add_btn.clicked.connect(self.choose_files)
        self.clear_btn.clicked.connect(self.clear)
        self.import_btn.clicked.connect(self.run_import)
        state.data_changed.connect(self.refresh)
        self.refresh()

    # ----------------------------------------------------------------- files
    def load_readers(self) -> list[str]:
        """Readers of the application and of the folder in Settings (a new folder is loaded on the next
        reading, already loaded modules stay)."""
        errors = importer.load_readers(self.state.settings.get("import_code_folder") or None)
        readers = ", ".join(r.name for r in importer.READERS) or "none"
        self.note.setText(f"Readers: {readers}. A PoS already in the database (PoS_Number + Batch) "
                          "is not imported again.")
        return errors

    def choose_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Incoming PoS documents")
        if paths:
            self.add_files(paths)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.add_files(paths)

    def add_files(self, paths) -> None:
        errors = self.load_readers()
        found, read_errors = importer.read_files(paths)
        errors += read_errors
        self.items += found
        self.messages.setText("\n".join(errors))
        self.refresh()

    def clear(self) -> None:
        self.items = []
        self.messages.setText("")
        self.refresh()

    # ----------------------------------------------------------------- table
    def refresh(self, *_) -> None:
        db = self.state.db
        self.checks = importer.check(db, self.items) if db is not None else []
        self.table.setRowCount(0)
        coefficient = self.state.settings.default("hhv_lhv_coefficient")
        for found in self.checks:
            item, lines = found.item, importer.lines_of(found.item)
            r = self.table.rowCount()
            self.table.insertRow(r)
            first = lines[0] if lines else {}
            hhv = sum(transfer.line_hhv(line, coefficient) for line in lines)
            values = [item.source.name if item.source else "", item.number, str(item.batch),
                      to_text(first.get(P.SUPPLIER)) or "", fmt_date(first.get(P.ISSUANCE)),
                      str(len(item.lines)), fmt_number(hhv)]
            for c, text in enumerate(values):
                cell = QTableWidgetItem(text)
                if c in (2, 5, 6):
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if item.source:
                    cell.setToolTip(str(item.source))
                self.table.setItem(r, c, cell)
            if found.ok:
                combo = QComboBox()
                combo.addItems(found.contracts)
                self.table.setCellWidget(r, CONTRACT_COL, combo)
            status = "; ".join(found.errors) if found.errors else ("Ready" + (": " + "; ".join(found.notes)
                                                                               if found.notes else ""))
            cell = QTableWidgetItem(status)
            cell.setToolTip("\n".join(found.errors + found.notes))
            if found.errors:
                cell.setForeground(self.palette().placeholderText())
            self.table.setItem(r, CONTRACT_COL + 1, cell)
        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(CONTRACT_COL, max(self.table.columnWidth(CONTRACT_COL), 140))
        self.import_btn.setEnabled(any(c.ok for c in self.checks))

    def chosen_contracts(self) -> dict[str, str]:
        out = {}
        for r, found in enumerate(self.checks):
            combo = self.table.cellWidget(r, CONTRACT_COL)
            if found.ok and isinstance(combo, QComboBox) and combo.currentText():
                out[found.item.key()] = combo.currentText()
        return out

    # ----------------------------------------------------------------- import
    def run_import(self) -> None:
        if self.state.db is None:
            return
        ready = [c.item for c in self.checks if c.ok]
        if not ready:
            return
        contracts = self.chosen_contracts()
        tranches = self.tranches_box.isChecked()
        text = f"Import {len(ready)} PoS ({sum(len(i.lines) for i in ready)} lines)"
        text += " and create the tranches?" if tranches else " without tranches?"
        if QMessageBox.question(self, "Import", text) != QMessageBox.Yes:
            return
        ok, result = attempt(self, self.state, "Import", lambda: importer.import_pos(
            self.state.db, self.state.settings, ready, contracts, create_tranches=tranches,
            ask=asker(self), decide=replace_decision(self)))
        if not ok or not self.state.save(self, "Import"):
            return
        done = {i.key() for i in ready}
        self.items = [i for i in self.items if i.key() not in done]
        summary = [f"Imported: {', '.join(result.imported)}"]
        for g in result.tranches:
            summary.append(f"Contract {g.contract}: tranche {to_int(g.tranche.get(T.NUMBER))} ({g.action}), "
                           f"{fmt_number(g.tranche.get(T.QUANTITY))} MWh")
        self.messages.setText("\n".join(summary))
        self.refresh()
