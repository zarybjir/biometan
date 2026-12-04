"""Certificates, Tranches and Contracts tabs (1:1 views of the database sheets)."""
from __future__ import annotations

import os
import subprocess
import sys
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QTableWidget, QVBoxLayout,
)

from .. import certificate, schema
from ..domain import register
from ..domain.counterparties import check_pos_row
from ..schema import C, P, T
from ..util import add_months, norm_key, to_float, to_int, to_text
from .widgets import SheetTab, button, month_edit, qdate_to_datetime


def open_folder(path: str | Path) -> None:
    path = str(path)
    if sys.platform.startswith("win"):
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


# ======================================================================= PoS
class CertificatesTab(SheetTab):
    sheet_name = schema.POS
    checkable = True

    def __init__(self, state, parent=None):
        super().__init__(state, parent)
        self.direction = QComboBox()
        self.direction.addItems(["All", "Incoming", "Outgoing"])
        self.direction.currentIndexChanged.connect(self._apply_direction)
        self.generate_btn = button("Generate certificate", tooltip="Fill the PoS template for the checked PoS")
        self.check_btn = button("Check counterparties", tooltip="Compare checked lines with the counterparty list")
        self.folder_btn = button("Open output folder")
        self.toolbar.insertWidget(3, self.generate_btn)
        self.toolbar.insertWidget(4, self.check_btn)
        self.toolbar.insertWidget(5, self.folder_btn)
        self.toolbar.insertWidget(6, QLabel("  Direction:"))
        self.toolbar.insertWidget(7, self.direction)
        self.generate_btn.clicked.connect(self.generate)
        self.check_btn.clicked.connect(self.check_counterparties)
        self.folder_btn.clicked.connect(self.open_output)

    def _apply_direction(self) -> None:
        choice = self.direction.currentText()
        if choice == "All" or self.state.db is None:
            self.proxy.set_extra(None)
            return
        wanted = "in" if choice == "Incoming" else "out"
        db = self.state.db
        cache: dict[str, str | None] = {}

        def predicate(row):
            key = norm_key(row.get(P.CONTRACT))
            if key not in cache:
                cache[key] = register.contract_direction(db, row.get(P.CONTRACT))
            return cache[key] == wanted
        self.proxy.set_extra(predicate)

    def on_data_changed(self) -> None:
        super().on_data_changed()
        if hasattr(self, "direction"):
            self._apply_direction()

    def _target_rows(self) -> list[dict]:
        return self.model.checked_rows() or self.selected_rows()

    def generate(self) -> None:
        rows = self._target_rows()
        if not rows:
            QMessageBox.information(self, "Generate certificate", "Check or select the PoS lines first.")
            return
        if not self.state.settings.get("output_dir"):
            QMessageBox.warning(self, "Generate certificate", "Set the output folder in Settings first.")
            return
        numbers = OrderedDict((norm_key(r.get(P.NUMBER)), to_text(r.get(P.NUMBER))) for r in rows)
        created, messages = [], []
        for key, number in numbers.items():
            lines = [r for r in self.sheet.rows if norm_key(r.get(P.NUMBER)) == key]
            try:
                path, warnings = certificate.generate(lines, self.state.settings)
                created.append(path.name)
                messages += [f"{number}: {w}" for w in warnings]
            except Exception as exc:
                messages.append(f"{number}: {exc}")
        text = f"Created {len(created)} file(s) in {self.state.settings['output_dir']}:\n" + "\n".join(created)
        if messages:
            text += "\n\nNotes:\n" + "\n".join(messages)
        QMessageBox.information(self, "Generate certificate", text)

    def check_counterparties(self) -> None:
        rows = self._target_rows()
        if not rows:
            QMessageBox.information(self, "Check counterparties", "Check or select the PoS lines first.")
            return
        if not len(self.state.parties):
            reason = self.state.parties_error or "No counterparty list is set in Settings."
            QMessageBox.warning(self, "Check counterparties", reason)
            return
        lines = []
        for row in rows:
            issues = check_pos_row(row, self.state.parties)
            label = f"{to_text(row.get(P.NUMBER))} / {to_int(row.get(P.LINE))}"
            lines.append(f"{label}: " + ("OK" if not issues else "; ".join(issues)))
        QMessageBox.information(self, "Check counterparties", "\n".join(lines))

    def open_output(self) -> None:
        folder = self.state.settings.get("output_dir")
        if folder and Path(folder).exists():
            open_folder(folder)
        else:
            QMessageBox.information(self, "Output folder", "The output folder is not set or does not exist.")


# ================================================================== Tranches
class TranchesTab(SheetTab):
    sheet_name = schema.TRANCHES

    def __init__(self, state, parent=None):
        super().__init__(state, parent)
        self.show_preliminary = QCheckBox("Show preliminary")
        self.show_preliminary.setChecked(True)
        self.show_preliminary.toggled.connect(self._apply_preliminary)
        self.price_btn = button("Recalculate price", tooltip="Unit price from the contract and CI")
        self.toolbar.insertWidget(3, self.price_btn)
        self.toolbar.insertWidget(4, self.show_preliminary)
        self.price_btn.clicked.connect(self.recalculate_price)

    def _apply_preliminary(self, show: bool) -> None:
        self.proxy.set_extra(None if show else (lambda row: not register.is_preliminary(row)))

    def prepare_new(self, row: dict) -> None:
        super().prepare_new(row)
        row[T.PRELIMINARY] = schema.NO

    def recalculate_price(self) -> None:
        if self.current is None:
            QMessageBox.information(self, "Recalculate price", "Open a tranche in the editor first.")
            return
        values, _ = self.editor.values()
        contract = register.find_contract(self.state.db, values.get(T.CONTRACT))
        if contract is None:
            QMessageBox.warning(self, "Recalculate price", "Contract not found.")
            return
        price = register.unit_price(contract, values.get(T.CI))
        self.editor.set_value(T.UNIT_PRICE, price)
        qty = to_float(values.get(T.QUANTITY))
        self.editor.set_value(T.VALUE, round(qty * price, 2) if qty is not None and price is not None else None)

    def before_save(self, row: dict, values: dict) -> bool:
        if values.get(T.UNIT_PRICE) is None:
            contract = register.find_contract(self.state.db, values.get(T.CONTRACT))
            values[T.UNIT_PRICE] = register.unit_price(contract, values.get(T.CI))
        if register.find_contract(self.state.db, values.get(T.CONTRACT)) is None:
            answer = QMessageBox.question(self, "Save", f"Contract '{values.get(T.CONTRACT)}' is not in Contracts. "
                                                        "Save anyway?")
            if answer != QMessageBox.Yes:
                return False
        return True

    def after_apply(self, row: dict) -> None:
        register.update_tranche_value(row)


# ================================================================= Contracts
class PlanPanel(QGroupBox):
    """Planned deliveries of a contract, saved as preliminary tranches."""

    def __init__(self, parent=None):
        super().__init__("Planned tranches (preliminary)", parent)
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Date", "Volume [MWh]", "CI"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        layout.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        self.add_btn = button("Add row")
        self.delete_btn = button("Delete row")
        buttons.addWidget(self.add_btn)
        buttons.addWidget(self.delete_btn)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        note = QLabel("Saved with the contract into 'Tranches' as preliminary tranches, numbered after the "
                      "last real tranche. Real tranches replace them in order.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        layout.addWidget(note)
        self.add_btn.clicked.connect(lambda: self.add_row())
        self.delete_btn.clicked.connect(self.delete_row)
        self.loaded: list[tuple] = []

    def add_row(self, month: datetime | None = None, volume: float | None = None, ci: float | None = None):
        if month is None:
            last = self.rows()
            today = datetime.today()
            month = add_months(last[-1].month, 1) if last else datetime(today.year, today.month, 1)
            if ci is None:
                ci = getattr(self, "default_ci", None)
        row = self.table.rowCount()
        self.table.insertRow(row)
        date = month_edit(month)
        vol = QDoubleSpinBox()
        vol.setRange(0, 1e9)
        vol.setDecimals(3)
        vol.setValue(volume or 0.0)
        ci_box = QDoubleSpinBox()
        ci_box.setRange(-1000, 1000)
        ci_box.setDecimals(2)
        ci_box.setValue(ci if ci is not None else 0.0)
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
                                        self.table.cellWidget(r, 2).value()))
        return out

    def snapshot(self) -> list[tuple]:
        return [(p.month, round(p.volume, 3), round(p.ci, 2)) for p in self.rows()]

    def changed(self) -> bool:
        return self.snapshot() != self.loaded


class ContractsTab(SheetTab):
    sheet_name = schema.CONTRACTS

    def __init__(self, state, parent=None):
        super().__init__(state, parent)
        self.plan = PlanPanel()
        self.plan.setMinimumWidth(320)
        self.editor_row.addWidget(self.plan)

    def on_editor_opened(self) -> None:
        number = self.current.get(C.NUMBER) if self.current else None
        tranches = register.tranches_of(self.state.db, number, preliminary=True) if number and not self.is_new else []
        self.plan.load(tranches, to_float(self.current.get(C.CI_BASE)) if self.current else None)

    def prepare_new(self, row: dict) -> None:
        super().prepare_new(row)
        row[C.POSITION] = schema.BUY

    def before_save(self, row: dict, values: dict) -> bool:
        position = norm_key(values.get(C.POSITION))
        if position not in (norm_key(schema.BUY), norm_key(schema.SELL)):
            QMessageBox.warning(self, "Check the values", "Entity_Position must be 'Buy' or 'Sell'.")
            return False
        if any(p.volume <= 0 for p in self.plan.rows()):
            QMessageBox.warning(self, "Check the values", "Every planned tranche needs a volume above 0.")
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
        return True

    def after_apply(self, row: dict) -> None:
        if self.plan.changed() or (self.is_new and self.plan.rows()):
            register.save_preliminary_plan(self.state.db, row.get(C.NUMBER), self.plan.rows())
        else:
            # keep prices of preliminary tranches in line with the contract
            for t in register.tranches_of(self.state.db, row.get(C.NUMBER), preliminary=True):
                t[T.UNIT_PRICE] = register.unit_price(row, t.get(T.CI))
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
