"""Contracts tab: the Contracts sheet with its tranches and the plan of preliminary tranches."""
from __future__ import annotations

from datetime import datetime
from typing import Callable

from PySide6.QtCore import QDate, QRegularExpression, Qt
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QAbstractItemView, QDoubleSpinBox, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
    QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from .. import archive, schema
from ..domain import register
from ..schema import C, T
from ..util import add_months, fmt_month, fmt_number, norm_key, to_float, to_int, to_text
from . import documents
from .ref_picker import choice_field
from .theme import style_table
from .widgets import SheetTab, attempt, button, month_edit, qdate_to_datetime


class TranchesPanel(QGroupBox):
    """All tranches of a contract (real and preliminary), in tranche order."""

    COLUMNS = ["No.", "Month", "Volume [MWh]", "CI", "Price [EUR/MWh]", "Value [EUR]", "Status", "Invoice"]
    NUMERIC = (0, 2, 3, 4, 5)

    def __init__(self, parent=None):
        super().__init__("Tranches", parent)
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        for col in self.NUMERIC:
            self.table.horizontalHeaderItem(col).setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setToolTip("Double-click opens the tranche in Tranches.")
        style_table(self.table)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)
        self.summary = QLabel("")
        self.summary.setObjectName("muted")
        layout.addWidget(self.summary)
        self.tranches: list[dict] = []
        self.on_open: Callable[[dict], None] | None = None
        self.table.cellDoubleClicked.connect(self._open)

    def load(self, tranches: list[dict]) -> None:
        self.tranches = sorted(tranches, key=lambda t: to_int(t.get(T.NUMBER)) or 0)
        self.table.setRowCount(0)
        real = planned = 0.0
        for t in self.tranches:
            r = self.table.rowCount()
            self.table.insertRow(r)
            preliminary = register.is_preliminary(t)
            volume = to_float(t.get(T.QUANTITY)) or 0.0
            if preliminary:
                planned += volume
            else:
                real += volume
            values = [str(to_int(t.get(T.NUMBER)) or ""), fmt_month(t.get(T.DELIVERY_MONTH) or t.get(T.DELIVERY_DATE)),
                      fmt_number(t.get(T.QUANTITY)), fmt_number(t.get(T.CI), 2), fmt_number(t.get(T.UNIT_PRICE), 2),
                      fmt_number(t.get(T.VALUE), 2), "Preliminary" if preliminary else "Real",
                      to_text(t.get(T.INVOICE)) or ""]
            for c, text in enumerate(values):
                item = QTableWidgetItem(text)
                if c in self.NUMERIC:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if preliminary:
                    item.setForeground(self.palette().placeholderText())
                self.table.setItem(r, c, item)
        self.table.resizeColumnsToContents()
        self.summary.setText(f"Delivered {fmt_number(real)} MWh, planned {fmt_number(planned)} MWh"
                             if self.tranches else "No tranches.")

    def _open(self, row: int, _column: int) -> None:
        if self.on_open is not None and 0 <= row < len(self.tranches):
            self.on_open(self.tranches[row])


class PlanPanel(QGroupBox):
    """Planned deliveries of a contract, saved as preliminary tranches."""

    def __init__(self, parent=None):
        super().__init__("Planned tranches (preliminary)", parent)
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Date", "Volume [MWh]", "CI"])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 120)
        self.table.setColumnWidth(2, 90)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        style_table(self.table, 38)
        layout.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        self.add_btn = button("Add row")
        self.delete_btn = button("Delete row", variant="danger")
        self.update_btn = button("Update plan", variant="primary")
        self.update_btn.setToolTip("Save the plan into 'Tranches' now (the contract fields are not saved).")
        buttons.addWidget(self.add_btn)
        buttons.addWidget(self.delete_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.update_btn)
        layout.addLayout(buttons)
        note = QLabel("Preliminary tranches, numbered after the last real tranche. A delivered tranche replaces "
                      "the first preliminary tranche, so the plan shows the months still to be delivered. "
                      "Saved with the contract or with 'Update plan'.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        layout.addWidget(note)
        self.add_btn.clicked.connect(lambda: self.add_row())
        self.delete_btn.clicked.connect(self.delete_row)
        self.loaded: list[tuple] = []
        self.default_ci: float | None = None

    def add_row(self, month: datetime | None = None, volume: float | None = None, ci: float | None = None):
        if month is None:
            last = self.rows()
            today = datetime.today()
            month = add_months(last[-1].month, 1) if last else datetime(today.year, today.month, 1)
            if ci is None:
                ci = self.default_ci
        row = self.table.rowCount()
        self.table.insertRow(row)
        date = month_edit(month)
        date.setFrame(False)
        vol = QDoubleSpinBox()
        vol.setButtonSymbols(QDoubleSpinBox.NoButtons)
        vol.setFrame(False)
        vol.setRange(0, 1e9)
        vol.setDecimals(3)
        vol.setValue(volume or 0.0)
        ci_box = QLineEdit(fmt_number(ci, 2))
        ci_box.setFrame(False)
        ci_box.setPlaceholderText("none")
        ci_box.setValidator(QRegularExpressionValidator(QRegularExpression(r"^-?\d{0,4}([.,]\d{0,2})?$"), ci_box))
        for widget in (date, vol, ci_box):
            widget.setMinimumWidth(0)
            widget.setObjectName("cellEditor")
        self.table.setCellWidget(row, 0, date)
        self.table.setCellWidget(row, 1, vol)
        self.table.setCellWidget(row, 2, ci_box)

    def delete_row(self) -> None:
        rows = sorted({i.row() for i in self.table.selectionModel().selectedRows()}, reverse=True)
        if not rows and self.table.currentRow() >= 0:
            rows = [self.table.currentRow()]
        for row in rows:
            self.table.removeRow(row)

    def load(self, tranches: list[dict], default_ci: float | None) -> None:
        self.table.setRowCount(0)
        for t in tranches:
            self.add_row(t.get(T.DELIVERY_MONTH) or t.get(T.DELIVERY_DATE) or datetime.today(),
                         to_float(t.get(T.QUANTITY)), to_float(t.get(T.CI)))
        self.default_ci = default_ci
        self.loaded = self.snapshot()

    def rows(self) -> list[register.PlanRow]:
        out = []
        for r in range(self.table.rowCount()):
            date: QDate = self.table.cellWidget(r, 0).date()
            out.append(register.PlanRow(qdate_to_datetime(date).replace(day=1),
                                        self.table.cellWidget(r, 1).value(),
                                        to_float(self.table.cellWidget(r, 2).text())))
        return out

    def snapshot(self) -> list[tuple]:
        return [(p.month, round(p.volume, 3), None if p.ci is None else round(p.ci, 2)) for p in self.rows()]

    def changed(self) -> bool:
        return self.snapshot() != self.loaded


class ContractsTab(SheetTab):
    sheet_name = schema.CONTRACTS
    tranche_list: TranchesPanel | None = None     # created after the base class loads the data

    def custom_fields(self) -> dict:
        return {C.POSITION: lambda: choice_field([schema.BUY, schema.SELL])}

    def __init__(self, state, parent=None):
        super().__init__(state, parent)
        self.document_btn = button("Open contract", tooltip="Open the contract document of the selected contract "
                                                            "from the contract folder (Settings)")
        self.document_btn.clicked.connect(self.open_document)
        self.toolbar.insertWidget(3, self.document_btn)
        self.tranche_list = TranchesPanel()
        self.plan = PlanPanel()
        self.plan.update_btn.clicked.connect(self.update_plan)
        self.on_open_tranche: Callable[[dict], None] | None = None
        self.tranche_list.on_open = lambda t: self.on_open_tranche and self.on_open_tranche(t)
        side = QSplitter(Qt.Vertical)
        side.setChildrenCollapsible(False)
        side.addWidget(self.tranche_list)
        side.addWidget(self.plan)
        side.setMinimumWidth(300)
        self.editor_row.addWidget(side)

    def on_editor_opened(self) -> None:
        number = self.current.get(C.NUMBER) if self.current else None
        tranches = register.tranches_of(self.state.db, number) if number and not self.is_new else []
        self.tranche_list.load(tranches)
        self.plan.load([t for t in tranches if register.is_preliminary(t)],
                       to_float(self.current.get(C.CI_BASE)) if self.current else None)

    def on_data_changed(self) -> None:
        super().on_data_changed()
        if self.tranche_list is None or self.current is None or self.is_new or self.state.db is None:
            return
        # tranches may change elsewhere (export, Tranches tab): refresh the list, the plan only when not edited
        tranches = register.tranches_of(self.state.db, self.current.get(C.NUMBER))
        self.tranche_list.load(tranches)
        if not self.plan.changed():
            self.plan.load([t for t in tranches if register.is_preliminary(t)], self.plan.default_ci)

    def open_document(self) -> None:
        rows = self.selected_rows() or ([self.current] if self.current is not None and not self.is_new else [])
        if not rows:
            QMessageBox.information(self, "Open contract", "Select a contract first.")
            return
        contract = rows[0]
        root = self.state.settings.get("contract_archive")
        documents.open_document(self, "Open contract", root, "Contracts (archive)",
                                f"contract {to_text(contract.get(C.NUMBER)) or ''}",
                                lambda: archive.find_contract_documents(root, contract))

    def plan_errors(self) -> list[str]:
        return ["Every planned tranche needs a volume above 0."] if any(p.volume <= 0 for p in self.plan.rows()) else []

    def update_plan(self) -> None:
        """Save only the plan (preliminary tranches) of the open contract."""
        if self.current is None or self.is_new:
            QMessageBox.information(self, "Update plan", "Save the new contract first.")
            return
        if errors := self.plan_errors():
            QMessageBox.warning(self, "Check the values", "\n".join(errors))
            return
        number = self.current.get(C.NUMBER)
        ok, _ = attempt(self, self.state, "Update plan", lambda: register.save_preliminary_plan(
            self.state.db, number, self.plan.rows(), register.Pricing.from_settings(self.state.settings)))
        if ok and self.state.save(self, "Update plan"):
            row = register.find_contract(self.state.db, number)
            if row is not None:                    # unsaved contract fields stay in the editor
                self.current = row
                self.on_editor_opened()

    def prepare_new(self, row: dict) -> None:
        super().prepare_new(row)
        row[C.POSITION] = schema.BUY

    def before_save(self, row: dict, values: dict) -> bool:
        position = norm_key(values.get(C.POSITION))
        if position not in (norm_key(schema.BUY), norm_key(schema.SELL)):
            QMessageBox.warning(self, "Check the values", "Entity_Position must be 'Buy' or 'Sell'.")
            return False
        if errors := self.plan_errors():
            QMessageBox.warning(self, "Check the values", "\n".join(errors))
            return False
        old = row.get(C.NUMBER)
        if not self.is_new and old and norm_key(old) != norm_key(values.get(C.NUMBER)):
            linked = register.tranches_of(self.state.db, old)
            if linked:
                answer = QMessageBox.question(
                    self, "Contract number changed",
                    f"{len(linked)} tranche(s) reference '{old}'. Change the contract number on them too?")
                if answer == QMessageBox.Yes:
                    for t in linked:
                        t[T.CONTRACT] = values.get(C.NUMBER)
                    register.rename_contract_refs(self.state.db, old, values.get(C.NUMBER))
                    register.rename_contract_pos(self.state.db, old, values.get(C.NUMBER))
        return True

    def after_apply(self, row: dict) -> None:
        if self.plan.changed() or (self.is_new and self.plan.rows()):
            register.save_preliminary_plan(self.state.db, row.get(C.NUMBER), self.plan.rows(),
                                           register.Pricing.from_settings(self.state.settings))
        else:
            # keep prices of preliminary tranches in line with the contract
            pricing = register.Pricing.from_settings(self.state.settings)
            for t in register.tranches_of(self.state.db, row.get(C.NUMBER), preliminary=True):
                t[T.UNIT_PRICE] = register.unit_price(row, t.get(T.CI), pricing)
                register.update_tranche_value(t)

    def after_delete(self, rows: list[dict]) -> None:
        numbers = [r.get(C.NUMBER) for r in rows if r.get(C.NUMBER)]
        linked = [t for n in numbers for t in register.tranches_of(self.state.db, n, preliminary=True)]
        if linked:
            answer = QMessageBox.question(self, "Delete", f"Delete also {len(linked)} preliminary tranche(s) "
                                                          "of the deleted contract(s)?")
            if answer == QMessageBox.Yes:
                ids = {id(t) for t in linked}
                self.state.db.tranches.rows = [t for t in self.state.db.tranches.rows if id(t) not in ids]
                for tranche in linked:
                    register.unlink_tranche(self.state.db, tranche)
