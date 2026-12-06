"""Export: transfer certificates of incoming tranches to an outgoing contract."""
from __future__ import annotations

import time

from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout,
    QHeaderView, QLabel, QMenu, QMessageBox, QSplitter, QTableWidget, QTableWidgetItem, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .. import certificate
from ..domain import register, transfer
from ..schema import C, P, T
from ..util import fmt_month, fmt_number, norm_key, to_float, to_int, to_text
from .state import AppState
from .theme import style_table
from .column_filter import ColumnFilterRow, hide_rows, install_check_area_widget
from .dialogs import asker, replace_decision
from .widgets import attempt, button, date_edit, month_edit, qdate_to_datetime

LINE_COLUMNS = ["", "PoS", "Batch", "Line", "Feedstock", "Dispatch date", "CI", "LHV [MWh]", "HHV [MWh]",
                "Available HHV", "Transfer HHV"]
FEEDSTOCK_COL = LINE_COLUMNS.index("Feedstock")
TRANSFER_COL = LINE_COLUMNS.index("Transfer HHV")


def batch_label(row: dict) -> str:
    """PoS number with its batch, always shown in Export (one document can hold several batches)."""
    return f"{to_text(row.get(P.NUMBER)) or ''} (batch {transfer.batch_of(row)})"


def num_item(value, decimals=3) -> QTableWidgetItem:
    item = QTableWidgetItem(fmt_number(value, decimals))
    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
    return item


class ExportTab(QWidget):
    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.state = state
        self.tranches: list[transfer.IncomingTranche] = []
        self.index: transfer.TransferIndex | None = None
        self.pos_filter: str | None = None
        self.current: transfer.IncomingTranche | None = None
        self.line_rows: list[dict] = []
        self._bulk = False                    # checking many rows at once: sum once at the end

        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel("Delivery month:"))
        self.month = month_edit()
        top.addWidget(self.month)
        self.load_btn = button("Load")
        top.addWidget(self.load_btn)
        top.addStretch(1)
        layout.addLayout(top)

        splitter = QSplitter(Qt.Horizontal)
        # left: incoming tranches
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Contract", "Supplier", "No.", "PoS", "Total [MWh]", "Untransferred [MWh]"])
        style_table(self.tree)
        self.tree.setRootIsDecorated(True)      # a tranche expands to its PoS
        self.tree.setIndentation(14)
        self.tree.setToolTip("Expand a tranche to see its PoS; select a PoS to show only its lines.")
        self.tree.header().setSectionResizeMode(QHeaderView.Interactive)
        self.tree.itemSelectionChanged.connect(self.on_tranche_selected)
        self.tree.itemExpanded.connect(lambda *_: self._fit_tree())
        for col in (2, 3, 4, 5):
            self.tree.headerItem().setTextAlignment(col, Qt.AlignRight | Qt.AlignVCenter)
        splitter.addWidget(self.tree)

        # middle: certificates
        middle = QWidget()
        mid_layout = QVBoxLayout(middle)
        mid_layout.setContentsMargins(0, 0, 0, 0)
        self.lines = QTableWidget(0, len(LINE_COLUMNS))
        self.lines.setHorizontalHeaderLabels(LINE_COLUMNS)
        for col in (2, 3, 6, 7, 8, 9, TRANSFER_COL):
            self.lines.horizontalHeaderItem(col).setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lines.verticalHeader().setVisible(False)
        self.lines.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.lines.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.lines.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.lines.setToolTip("Mark rows (drag, Shift or Ctrl) and click a checkbox or press Space "
                              "to check or uncheck all marked rows.")
        style_table(self.lines)
        self.lines.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.lines.horizontalHeader().setStretchLastSection(True)
        self.lines.itemChanged.connect(self.on_check_changed)
        self.line_filters = ColumnFilterRow(self.lines, skip={0, TRANSFER_COL})
        self.line_filters.changed.connect(self.apply_line_filters)
        install_check_area_widget(self.lines)
        self.lines.setContextMenuPolicy(Qt.CustomContextMenu)
        self.lines.customContextMenuRequested.connect(self._lines_menu)
        mid_layout.addWidget(self.line_filters)
        mid_layout.addWidget(self.lines, 1)
        sums = QHBoxLayout()
        self.all_btn = button("Select all")
        self.none_btn = button("Uncheck all")
        self.marked_btn = button("Check marked", tooltip="Check all marked (selected) rows. "
                                 "Mark rows by dragging or with Shift / Ctrl + click.")
        self.unmarked_btn = button("Uncheck marked", variant="ghost")
        self.marked_btn.clicked.connect(lambda: self.check_marked(True))
        self.unmarked_btn.clicked.connect(lambda: self.check_marked(False))
        self.sum_label = QLabel("Selected: 0 MWh")
        self.sum_label.setObjectName("sectionTitle")
        sums.addWidget(self.all_btn)
        sums.addWidget(self.none_btn)
        sums.addWidget(self.marked_btn)
        sums.addWidget(self.unmarked_btn)
        sums.addStretch(1)
        sums.addWidget(self.sum_label)
        mid_layout.addLayout(sums)
        splitter.addWidget(middle)

        # right: tranche details
        right = QGroupBox("Tranche")
        form = QFormLayout(right)
        self.details = {}
        for key in ("Contract", "Supplier", "Tranche", "Delivery month", "Total volume", "Untransferred volume",
                    "Unit price", "Total price", "CI"):
            label = QLabel("-")
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.details[key] = label
            form.addRow(key + ":", label)
        self.target = QComboBox()
        self.target.setMinimumWidth(160)
        self.target.setToolTip("Sales contracts valid in the selected month (Start_Date .. End_Date)")
        self.target_info = QLabel("")
        self.target_info.setObjectName("muted")
        self.target_info.setWordWrap(True)
        self.target_tranche = QComboBox()
        self.target_tranche.setToolTip("New tranche, or add the certificates to an existing tranche "
                                       "of the contract (volume, CI and price are updated).")
        self.issue_date = date_edit()
        self.generate_box = QCheckBox("Generate certificate files")
        self.generate_box.setChecked(True)
        self.transfer_btn = button("Transfer certificates", variant="primary")
        form.addRow("Transfer to contract:", self.target)
        form.addRow("", self.target_info)
        form.addRow("Into tranche:", self.target_tranche)
        form.addRow("Date of issuance:", self.issue_date)
        form.addRow("", self.generate_box)
        form.addRow("", self.transfer_btn)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 6)
        splitter.setStretchFactor(2, 2)
        splitter.setSizes([520, 640, 340])
        layout.addWidget(splitter, 1)

        self.load_btn.clicked.connect(self.load)
        self.month.dateChanged.connect(lambda *_: self.load())
        self.all_btn.clicked.connect(lambda: self.check_all(True))
        self.none_btn.clicked.connect(lambda: self.check_all(False))
        self.target.currentIndexChanged.connect(self.update_target_info)
        self.target.currentIndexChanged.connect(lambda *_: self.fill_target_tranches())
        self.transfer_btn.clicked.connect(self.run_transfer)
        state.data_changed.connect(self.load)
        self.load()

    # ------------------------------------------------------------ loading
    @staticmethod
    def _tranche_key(t) -> tuple:
        return norm_key(t.tranche.get(T.CONTRACT)), to_int(t.tranche.get(T.NUMBER))

    def load(self) -> None:
        keep = None
        keep_pos = self.pos_filter
        if self.current is not None:
            keep = self._tranche_key(self.current)
        expanded = set()
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            if item.isExpanded() and item.data(0, Qt.UserRole) < len(self.tranches):
                expanded.add(self._tranche_key(self.tranches[item.data(0, Qt.UserRole)]))
        self.tree.clear()
        self.tranches = []
        self.current = None
        db = self.state.db
        self.fill_targets()
        self.fill_target_tranches()
        if db is None:
            self.show_lines()
            return
        month = qdate_to_datetime(self.month.date())
        index = self.index = transfer.TransferIndex(db, self.state.settings.default("hhv_lhv_coefficient"))
        self.tranches = transfer.incoming_tranches(db, month, self.state.settings, index)
        select = None
        muted = self.palette().placeholderText()
        for i, t in enumerate(self.tranches):
            supplier = to_text(t.tranche.get(T.SUPPLIER)) or (t.contract or {}).get(C.COUNTERPARTY) or ""
            item = QTreeWidgetItem([
                to_text(t.tranche.get(T.CONTRACT)) or "", supplier, str(to_int(t.tranche.get(T.NUMBER)) or ""),
                str(t.certificate_count), fmt_number(t.total), fmt_number(t.remaining)])
            for col in (2, 3, 4, 5):
                item.setTextAlignment(col, Qt.AlignRight | Qt.AlignVCenter)
            item.setData(0, Qt.UserRole, i)
            item.setData(0, Qt.UserRole + 1, None)
            if t.remaining <= transfer.EPS:
                for col in range(6):
                    item.setForeground(col, muted)
            self.tree.addTopLevelItem(item)
            if keep == self._tranche_key(t) and not keep_pos:
                select = item
            # one child per PoS of the tranche
            for key, lines in sorted(transfer.by_pos(t.lines).items()):
                total = sum(transfer.line_hhv(r, index.default_coefficient) for r in lines)
                remaining = sum(index.remaining(r) for r in lines)
                feedstocks = sorted({to_text(r.get(P.FEEDSTOCK)) or "" for r in lines} - {""})
                child = QTreeWidgetItem([
                    batch_label(lines[0]), ", ".join(feedstocks), "", "",
                    fmt_number(total), fmt_number(remaining)])
                child.setToolTip(0, f"{len(lines)} line(s)")
                for col in (3, 4, 5):
                    child.setTextAlignment(col, Qt.AlignRight | Qt.AlignVCenter)
                child.setData(0, Qt.UserRole, i)
                child.setData(0, Qt.UserRole + 1, key)
                if remaining <= transfer.EPS:
                    for col in range(6):
                        child.setForeground(col, muted)
                item.addChild(child)
                if keep == self._tranche_key(t) and keep_pos == key:
                    select = child
            if self._tranche_key(t) in expanded or (select is not None and select.parent() is item):
                item.setExpanded(True)
        self._fit_tree()
        if select is not None:
            self.tree.setCurrentItem(select)
        else:
            self.show_lines()

    def _fit_tree(self) -> None:
        for col in range(self.tree.columnCount()):
            self.tree.resizeColumnToContents(col)
        self.tree.setColumnWidth(1, min(self.tree.columnWidth(1), 160))

    def fill_target_tranches(self, keep: int | None = None) -> None:
        """'New tranche' and the real tranches of the target contract."""
        if keep is None:
            keep = self.target_tranche.currentData()
        self.target_tranche.blockSignals(True)
        self.target_tranche.clear()
        self.target_tranche.addItem("New tranche", None)
        db, contract = self.state.db, self.target.currentData()
        if db is not None and contract:
            for row in register.tranches_of(db, contract, preliminary=False):     # sorted by number
                number = to_int(row.get(T.NUMBER))
                self.target_tranche.addItem(
                    f"Tranche {number} - {fmt_month(register.tranche_month(row)) or 'no month'}, "
                    f"{fmt_number(row.get(T.QUANTITY))} MWh", number)
        index = self.target_tranche.findData(keep) if keep is not None else 0
        self.target_tranche.setCurrentIndex(max(index, 0))
        self.target_tranche.blockSignals(False)

    def preset(self, contract_number, tranche_number=None) -> None:
        """Open the export for adding certificates to a tranche (from the Tranches tab)."""
        db = self.state.db
        tranche = register.find_tranche(db, contract_number, tranche_number) if db and tranche_number else None
        month = register.tranche_month(tranche) if tranche else None
        if month is not None:
            self.month.blockSignals(True)
            self.month.setDate(QDate(month.year, month.month, 1))
            self.month.blockSignals(False)
            self.load()
        index = self.target_index(contract_number)
        if index < 0:
            # the tranche's contract is outside its validity in this month: offer it anyway
            contract = register.find_contract(db, contract_number) if db else None
            if contract is not None:
                self.target.addItem(f"{to_text(contract.get(C.NUMBER))} - "
                                    f"{to_text(contract.get(C.COUNTERPARTY)) or ''} (not valid in this month)",
                                    to_text(contract.get(C.NUMBER)))
                index = self.target.count() - 1
        if index >= 0:
            self.target.setCurrentIndex(index)
        self.fill_target_tranches(keep=to_int(tranche_number))

    def target_index(self, contract_number) -> int:
        key = norm_key(contract_number)
        return next((i for i in range(self.target.count()) if norm_key(self.target.itemData(i)) == key), -1)

    def fill_targets(self) -> None:
        current = self.target.currentData()
        self.target.blockSignals(True)
        self.target.clear()
        month = qdate_to_datetime(self.month.date())
        if self.state.db is not None:
            for row in sorted(self.state.db.contracts.rows, key=lambda r: norm_key(r.get(C.NUMBER))):
                if register.direction(row) == "out" and register.contract_valid(row, month):
                    label = f"{to_text(row.get(C.NUMBER))} - {to_text(row.get(C.COUNTERPARTY)) or ''}"
                    self.target.addItem(label, to_text(row.get(C.NUMBER)))
        index = self.target.findData(current)
        self.target.setCurrentIndex(max(index, 0))
        self.target.blockSignals(False)

    def on_tranche_selected(self) -> None:
        items = self.tree.selectedItems()
        self.current = self.tranches[items[0].data(0, Qt.UserRole)] if items else None
        self.pos_filter = items[0].data(0, Qt.UserRole + 1) if items else None   # PoS row selected
        self.show_lines()

    def show_lines(self) -> None:
        self.lines.setRowCount(0)
        self.line_rows = []
        t = self.current
        for label in self.details.values():
            label.setText("-")
        if t is None:
            self.update_sum()
            return
        index = self.index
        lines = sorted(t.lines, key=lambda r: (norm_key(r.get(P.NUMBER)), transfer.batch_of(r), to_int(r.get(P.LINE)) or 0))
        self.lines.blockSignals(True)
        pos_filter = self.pos_filter
        # a PoS (number + batch) moves as a whole: all its lines are shown while any of them has volume left
        open_pos = {key for key, group in transfer.by_pos(lines).items()
                    if sum(index.remaining(r) for r in group) > transfer.EPS}
        for line in lines:
            key = transfer.pos_key(line)
            if key not in open_pos or (pos_filter and key != pos_filter):
                continue
            available = index.remaining(line)
            r = self.lines.rowCount()
            self.lines.insertRow(r)
            self.line_rows.append(line)
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable)
            check.setCheckState(Qt.Unchecked)
            self.lines.setItem(r, 0, check)
            self.lines.setItem(r, 1, QTableWidgetItem(to_text(line.get(P.NUMBER)) or ""))
            self.lines.setItem(r, 2, num_item(transfer.batch_of(line), 0))
            self.lines.setItem(r, 3, num_item(to_int(line.get(P.LINE)), 0))
            self.lines.setItem(r, 4, QTableWidgetItem(to_text(line.get(P.FEEDSTOCK)) or ""))
            self.lines.setItem(r, 5, QTableWidgetItem(to_text(line.get(P.DISPATCH_DATE)) or ""))
            self.lines.setItem(r, 6, num_item(line.get(P.CI), 2))
            self.lines.setItem(r, 7, num_item(line.get(P.LHV)))
            self.lines.setItem(r, 8, num_item(transfer.line_hhv(line, index.default_coefficient)))
            self.lines.setItem(r, 9, num_item(available))
            spin = QDoubleSpinBox()
            spin.setButtonSymbols(QDoubleSpinBox.NoButtons)
            spin.setFrame(False)
            spin.setAlignment(Qt.AlignRight)
            spin.setObjectName("cellEditor")
            spin.setDecimals(3)
            spin.setRange(0, available)
            spin.setValue(0)
            spin.setEnabled(False)
            spin.valueChanged.connect(self.update_sum)
            self.lines.setCellWidget(r, TRANSFER_COL, spin)
        self.lines.blockSignals(False)
        self.apply_line_filters()
        self.lines.resizeColumnsToContents()
        self.lines.setColumnWidth(FEEDSTOCK_COL, min(max(self.lines.columnWidth(FEEDSTOCK_COL), 120), 220))
        self.lines.setColumnWidth(TRANSFER_COL, 120)

        contract = t.contract or {}
        self.details["Contract"].setText(to_text(t.tranche.get(T.CONTRACT)) or "")
        self.details["Supplier"].setText(to_text(t.tranche.get(T.SUPPLIER)) or to_text(contract.get(C.COUNTERPARTY)) or "")
        self.details["Tranche"].setText(str(to_int(t.tranche.get(T.NUMBER)) or ""))
        self.details["Delivery month"].setText(fmt_month(register.tranche_month(t.tranche)))
        self.details["Total volume"].setText(f"{fmt_number(t.total)} MWh")
        self.details["Untransferred volume"].setText(f"{fmt_number(t.remaining)} MWh")
        self.details["Unit price"].setText(f"{fmt_number(t.tranche.get(T.UNIT_PRICE), 2)} EUR/MWh")
        self.details["Total price"].setText(f"{fmt_number(t.tranche.get(T.VALUE), 2)} EUR")
        self.details["CI"].setText(fmt_number(t.tranche.get(T.CI), 2))
        following = to_text(contract.get(C.FOLLOWING))
        if following and self.target_tranche.currentData() is None:   # keep a preset target tranche
            index_target = self.target_index(following)
            if index_target >= 0:
                self.target.setCurrentIndex(index_target)
        self.update_sum()

    # ---------------------------------------------------------- selection
    def on_check_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        spin: QDoubleSpinBox = self.lines.cellWidget(item.row(), TRANSFER_COL)
        if spin is None:
            return
        checked = item.checkState() == Qt.Checked
        if spin.isEnabled() != checked:                 # a volume set by hand stays when checked again
            spin.setEnabled(checked)
            spin.setValue(spin.maximum() if checked else 0.0)
        if not self._bulk:
            self.set_checked([item.row()], checked)        # the other lines of the PoS follow

    def marked_rows(self) -> list[int]:
        return sorted({i.row() for i in self.lines.selectedIndexes() if not self.lines.isRowHidden(i.row())})

    def set_checked(self, rows, checked: bool) -> None:
        """Check / uncheck rows together with all lines of their PoS (a PoS moves as a whole);
        the sum is computed once at the end."""
        keys = {transfer.pos_key(self.line_rows[r]) for r in rows}
        rows = [r for r, line in enumerate(self.line_rows) if transfer.pos_key(line) in keys]
        self._bulk = True
        try:
            for row in rows:
                self.lines.item(row, 0).setCheckState(Qt.Checked if checked else Qt.Unchecked)
        finally:
            self._bulk = False
        self.update_sum()

    def check_marked(self, checked: bool) -> None:
        self.set_checked(self.marked_rows(), checked)

    def _lines_menu(self, pos) -> None:
        menu = QMenu(self)
        count = len(self.marked_rows())
        menu.addAction(f"Check marked ({count})", lambda: self.check_marked(True))
        menu.addAction(f"Uncheck marked ({count})", lambda: self.check_marked(False))
        menu.exec(self.lines.viewport().mapToGlobal(pos))

    def apply_line_filters(self, conditions: dict | None = None) -> None:
        hide_rows(self.lines, self.line_filters.conditions() if conditions is None else conditions)

    def check_all(self, checked: bool) -> None:
        """Select all / Clear: only the rows shown by the column filters are checked."""
        self.set_checked([r for r in range(self.lines.rowCount()) if not (checked and self.lines.isRowHidden(r))],
                         checked)

    def selections(self) -> list[transfer.Selection]:
        out = []
        for r, line in enumerate(self.line_rows):
            if self.lines.item(r, 0).checkState() == Qt.Checked:     # 0 too: the line stays in the PoS
                out.append(transfer.Selection(line, self.lines.cellWidget(r, TRANSFER_COL).value()))
        return out

    def update_sum(self, *_) -> None:
        selected = self.selections()
        total = sum(s.hhv for s in selected)
        self.sum_label.setText(f"Selected: {fmt_number(total)} MWh ({len(selected)} lines)")
        self.transfer_btn.setEnabled(total > transfer.EPS and self.target.count() > 0)
        self.update_target_info(selected=selected)

    def update_target_info(self, *_, selected: list[transfer.Selection] | None = None) -> None:
        if self.state.db is None:
            self.target_info.setText("")
            return
        contract = register.find_contract(self.state.db, self.target.currentData())
        if contract is None:
            self.target_info.setText("No sales contract available." if self.target.count() == 0 else "")
            return
        if selected is None:
            selected = self.selections()
        text = f"Counterparty: {to_text(contract.get(C.COUNTERPARTY)) or '-'}"
        source = self.current.contract if self.current else None
        try:
            code, label = transfer.resolve_entity_code(self.state.settings, contract, source)
            pattern = (self.state.settings["entities"].get(code) or {}).get("pos_number_pattern") or "-"
            text += f"\nEntity: {label}, PoS number pattern {pattern}"
        except transfer.TransferError as exc:
            text += f"\n{exc}"
        ci = register.weighted_ci([(to_float(s.line.get(P.CI)), s.hhv) for s in selected], None)
        if ci is not None:
            price = register.unit_price(contract, ci, register.Pricing.from_settings(self.state.settings))
            volume = sum(s.hhv for s in selected)
            if price is not None:
                text += (f"\nCI {fmt_number(ci, 2)} -> {fmt_number(price, 2)} EUR/MWh, "
                         f"{fmt_number(price * volume, 2)} EUR")
            if register.ci_out_of_range(contract, ci):
                text += "\nCI is outside the contract range."
        self.target_info.setText(text)

    # ----------------------------------------------------------- transfer
    def watch_pdf(self, jobs: list) -> None:
        """Report background PDF exports in the status bar (polled in the UI thread)."""
        timer = QTimer(self)
        window = self.window()

        def check() -> None:
            if not all(future.done() for _, future in jobs):
                return
            timer.stop()
            failed = [(path, future.exception()) for path, future in jobs if future.exception() is not None]
            if hasattr(window, "statusBar"):
                text = (f"PDF ready: {', '.join(p.with_suffix('.pdf').name for p, _ in jobs)}" if not failed
                        else f"PDF failed: {failed[0][0].name}")
                window.statusBar().showMessage(text, 15000)
            if failed:
                QMessageBox.warning(self, "PDF export",
                                    "\n".join(f"{path.name}: {exc}" for path, exc in failed)
                                    + "\n\nThe xlsx certificates were created.")
        timer.timeout.connect(check)
        timer.start(300)

    def run_transfer(self) -> None:
        if self.current is None or self.state.db is None:
            return
        selected = self.selections()
        target = self.target.currentData()
        if not selected or not target:
            return
        generate = self.generate_box.isChecked()
        if generate and not self.state.settings.get("output_dir"):
            QMessageBox.warning(self, "Transfer", "Set the output folder for certificates in Settings first.")
            return
        volume = sum(s.hhv for s in selected)
        tranche_number = self.target_tranche.currentData()
        into = f", tranche {tranche_number} (added to the existing volume)" if tranche_number else ", new tranche"
        answer = QMessageBox.question(
            self, "Transfer certificates",
            f"Transfer {fmt_number(volume)} MWh ({len(selected)} lines) to contract {target}{into}?")
        if answer != QMessageBox.Yes:
            return
        started = time.perf_counter()
        ok, result = attempt(self, self.state, "Transfer", lambda: transfer.transfer(
            self.state.db, self.state.settings, self.state.parties,
            source_tranche=self.current.tranche, selections=selected, target_contract_number=target,
            issue_date=qdate_to_datetime(self.issue_date.date()), decide=replace_decision(self),
            ask=asker(self),
            target_tranche=register.find_tranche(self.state.db, target, tranche_number) if tranche_number else None))
        if not ok:
            return
        # keep the new rows before saving (save may reload on conflict)
        by_number = {}
        for row in result.new_rows:
            by_number.setdefault(row[P.NUMBER], []).append(row)
        prepared = time.perf_counter()
        if not self.state.save(self, "Export"):
            return
        if transfer.apply_remembered(self.state.settings, result):    # values marked "Remember"
            self.state.settings.save()
            self.state.settings_changed.emit()
        saved = time.perf_counter()
        lines = [f"PoS issued: {', '.join(result.pos_numbers)}",
                 f"Tranche {to_int(result.tranche.get(T.NUMBER))} of contract {target} ({result.tranche_action})."]
        notes = list(result.warnings)
        pdf_jobs: list = []
        if generate:
            for number, rows in by_number.items():
                try:
                    path, warnings = certificate.generate(rows, self.state.settings, pdf_jobs=pdf_jobs)
                    lines.append(f"File: {path}")
                    notes += [f"{number}: {w}" for w in warnings]
                except Exception as exc:
                    notes.append(f"{number}: certificate not created: {exc}")
        done = time.perf_counter()
        db = self.state.db
        method = f", {db.save_method}" if db is not None and db.save_method else ""
        lines += ["", f"Time: preparation {fmt_number(prepared - started, 1)} s (includes your answers), "
                      f"saving {fmt_number(saved - prepared, 1)} s{method}, "
                      f"certificates {fmt_number(done - saved, 1)} s"]
        if pdf_jobs:
            lines.append(f"PDF ({len(pdf_jobs)}) is being created in the background; "
                         "the status bar shows when it is ready.")
            self.watch_pdf(pdf_jobs)
        if db is not None and db.save_note:
            notes.append(f"Saving: {db.save_note}")
        if notes:
            lines += ["", "Notes:"] + notes
        QMessageBox.information(self, "Transfer finished", "\n".join(lines))
