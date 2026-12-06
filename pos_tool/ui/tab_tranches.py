"""Tranches tab: the Tranches sheet with the PoS list of the open tranche."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import archive, schema
from ..domain import register, transfer
from ..schema import C, P, T
from ..sheet import tranche_value
from ..util import fmt_month, fmt_number, norm_key, to_int, to_text
from . import documents
from .ref_picker import RefsField, choice_field
from .theme import style_table
from .widgets import SheetTab, attempt, button


class TranchesTab(SheetTab):
    sheet_name = schema.TRANCHES
    QUANTITY_TIP = ("Change HHV of the selected lines: return part of the volume to the source tranche "
                    "or take more from it")

    def after_delete(self, rows: list[dict]) -> None:
        for tranche in rows:
            register.unlink_tranche(self.state.db, tranche)

    def pricing(self) -> register.Pricing:
        return register.Pricing.from_settings(self.state.settings)

    def open_invoice(self) -> None:
        rows = self.selected_rows() or ([self.current] if self.current is not None and not self.is_new else [])
        if not rows:
            QMessageBox.information(self, "Open invoice", "Select a tranche first.")
            return
        tranche = rows[0]
        if not to_text(tranche.get(T.INVOICE)):
            QMessageBox.information(self, "Open invoice", f"Tranche {register.tranche_ref(tranche)} has no "
                                                          "Invoice number.")
            return
        lines = register.pos_lines_of_tranche(self.state.db, tranche.get(T.CONTRACT), tranche.get(T.NUMBER))
        root = self.state.settings.get("certificate_archive")
        documents.open_document(self, "Open invoice", root, "Certificate documents (archive)",
                                f"invoice {to_text(tranche.get(T.INVOICE))}",
                                lambda: archive.find_invoices(root, tranche, lines))

    def custom_fields(self) -> dict:
        return {T.POSITION: lambda: choice_field([schema.BUY, schema.SELL]),
                T.SOURCE: lambda: RefsField("Source tranches", self.tranche_choices),
                T.DESTINATION: lambda: RefsField("Destination tranches", self.tranche_choices)}

    def tranche_choices(self) -> list[tuple[str, str]]:
        """All tranches except the open one: reference and a text to search in."""
        db = self.state.db
        if db is None:
            return []
        out = []
        for row in sorted(db.tranches.rows, key=lambda r: (norm_key(r.get(T.CONTRACT)), to_int(r.get(T.NUMBER)) or 0)):
            if row is self.current:
                continue
            ref = register.tranche_ref(row)
            parts = [ref, to_text(row.get(T.POSITION)), to_text(row.get(T.SUPPLIER)),
                     fmt_month(register.tranche_month(row)), f"{fmt_number(row.get(T.QUANTITY))} MWh",
                     "preliminary" if register.is_preliminary(row) else ""]
            contract = register.find_contract(db, row.get(T.CONTRACT))
            if contract is not None:
                parts.insert(2, to_text(contract.get(C.COUNTERPARTY)))
            out.append((ref, "  ·  ".join(dict.fromkeys(p for p in parts if p))))
        return out

    def __init__(self, state, parent=None):
        super().__init__(state, parent)
        self.show_preliminary = QCheckBox("Show preliminary")
        self.show_preliminary.setChecked(True)
        self.show_preliminary.toggled.connect(self._apply_preliminary)
        self.price_btn = button("Recalculate price", tooltip="Unit price from the contract and CI")
        self.invoice_btn = button("Open invoice", tooltip="Open the invoice of the selected tranche (Invoice number "
                                                          "in the file name) from the certificate folder (Settings)")
        self.toolbar.insertWidget(3, self.price_btn)
        self.toolbar.insertWidget(4, self.invoice_btn)
        self.toolbar.insertWidget(5, self.show_preliminary)
        self.price_btn.clicked.connect(self.recalculate_price)
        self.invoice_btn.clicked.connect(self.open_invoice)
        self.on_add_certificates = None     # set by the main window: callable(contract, tranche number)
        self.on_open_certificate = None     # set by the main window: callable(PoS line)

        # PoS list of the open tranche below the editor: collapsed to its title bar, expands to half height
        self.certs_box = QWidget()
        self.certs_box.setObjectName("panel")
        box = QVBoxLayout(self.certs_box)
        box.setContentsMargins(0, 4, 0, 0)
        head = QHBoxLayout()
        self.certs_toggle = button("PoS list", variant="ghost", tooltip="Show / hide the PoS of this tranche")
        self.certs_toggle.setCheckable(True)
        self.certs_toggle.toggled.connect(self._toggle_certs)
        self.certs_label = QLabel()
        self.certs_label.setObjectName("muted")
        self.add_certs_btn = button("Add certificates", variant="primary",
                                    tooltip="Open Export with this tranche as the target")
        self.add_certs_btn.clicked.connect(self.add_certificates)
        head.addWidget(self.certs_toggle)
        head.addWidget(self.certs_label, 1)
        self.remove_certs_btn = button("Remove selected", variant="danger",
                                       tooltip="Remove the selected PoS lines from this tranche")
        self.remove_certs_btn.clicked.connect(self.remove_certificates)
        self.quantity_btn = button("Change quantity", tooltip=self.QUANTITY_TIP)
        self.quantity_btn.clicked.connect(self.change_quantities)
        head.addWidget(self.quantity_btn)
        head.addWidget(self.remove_certs_btn)
        head.addWidget(self.add_certs_btn)
        box.addLayout(head)
        self.cert_lines: list[dict] = []
        self.certs = QTableWidget(0, len(self.CERT_COLUMNS))
        self.certs.setHorizontalHeaderLabels([c for c, _ in self.CERT_COLUMNS])
        self.certs.setEditTriggers(QAbstractItemView.NoEditTriggers)
        style_table(self.certs, row_height=28)
        self.certs.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.certs.horizontalHeader().setStretchLastSection(True)
        self.certs.hide()
        self.certs.setToolTip("Double-click: open the PoS line in Certificates")
        self.certs.cellDoubleClicked.connect(self._open_certificate)
        box.addWidget(self.certs, 1)
        self.side_layout.removeWidget(self.editor_row)
        self.certs_split = QSplitter(Qt.Vertical)
        self.certs_split.setChildrenCollapsible(False)
        self.certs_split.addWidget(self.editor_row)
        self.certs_split.addWidget(self.certs_box)
        self.certs_split.setStretchFactor(0, 1)
        self.certs_split.setStretchFactor(1, 0)
        self.certs_sizes: list[int] | None = None     # editor / PoS list heights set by the user
        self.certs_of: dict | None = None             # tranche whose PoS list is shown
        self.certs_split.splitterMoved.connect(self._remember_split)
        self.side_layout.insertWidget(0, self.certs_split, 1)
        self._toggle_certs(False)

    CERT_COLUMNS = [("PoS", P.NUMBER), ("Line", P.LINE), ("Feedstock", P.FEEDSTOCK), ("HHV [MWh]", P.HHV),
                    ("CI", P.CI), ("Previous PoS", P.PREVIOUS), ("Following PoS", P.FOLLOWING)]

    def _toggle_certs(self, expanded: bool) -> None:
        self.certs.setVisible(expanded)
        self.remove_certs_btn.setVisible(expanded)
        self.quantity_btn.setVisible(expanded)
        self.certs_toggle.setText(("▾ " if expanded else "▸ ") + "PoS list")
        if expanded:
            self.certs_box.setMaximumHeight(16777215)
            self._restore_split()
        else:
            self.certs_box.setMaximumHeight(self.certs_box.sizeHint().height())

    def _remember_split(self, *_) -> None:
        if self.certs_toggle.isChecked():
            self.certs_sizes = self.certs_split.sizes()

    def _restore_split(self) -> None:
        """The expanded PoS list keeps its height when another tranche is opened (half by default)."""
        if not self.certs_toggle.isChecked():
            return
        total = sum(self.certs_split.sizes()) or self.certs_split.height()
        share = self.certs_sizes[1] / sum(self.certs_sizes) if self.certs_sizes and sum(self.certs_sizes) else 0.5
        lower = round(total * share)
        self.certs_split.setSizes([total - lower, lower])

    def on_editor_opened(self) -> None:
        self.certs.setRowCount(0)
        row = self.current
        if row is not self.certs_of:           # another tranche: the PoS list starts collapsed
            self.certs_of = row
            self.certs_toggle.setChecked(False)
        self.cert_lines = []
        if row is None or self.is_new:
            self.certs_label.setText("")
            self.add_certs_btn.setEnabled(False)
            self.remove_certs_btn.setEnabled(False)
            self.quantity_btn.setEnabled(False)
            return
        lines = sorted(register.pos_lines_of_tranche(self.state.db, row.get(T.CONTRACT), row.get(T.NUMBER)),
                       key=lambda r: (norm_key(r.get(P.NUMBER)), transfer.batch_of(r), to_int(r.get(P.LINE)) or 0))
        self.cert_lines = lines
        for line in lines:
            r = self.certs.rowCount()
            self.certs.insertRow(r)
            for c, (_, column) in enumerate(self.CERT_COLUMNS):
                value = line.get(column)
                if column in (P.HHV, P.CI):
                    text = fmt_number(value, 3 if column == P.HHV else 2)
                else:
                    text = to_text(value) or ""
                item = QTableWidgetItem(text)
                if column in (P.LINE, P.HHV, P.CI):
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.certs.setItem(r, c, item)
        self.certs.resizeColumnsToContents()
        total = sum(transfer.line_hhv(line, self.state.settings.default("hhv_lhv_coefficient")) for line in lines)
        numbers = len({transfer.pos_key(line) for line in lines})
        self.certs_label.setText(f"{numbers} PoS, {len(lines)} lines, {fmt_number(total)} MWh")
        contract = register.find_contract(self.state.db, row.get(T.CONTRACT))
        outgoing = register.direction(contract) == "out"
        real = not register.is_preliminary(row)
        self.add_certs_btn.setEnabled(outgoing and real)
        self.remove_certs_btn.setEnabled(bool(lines))
        self.quantity_btn.setEnabled(bool(lines) and outgoing)
        self.quantity_btn.setToolTip(self.QUANTITY_TIP if outgoing else
                                     "Only for tranches of sales contracts (issued PoS)")
        self.add_certs_btn.setToolTip("Open Export with this tranche as the target" if outgoing and real else
                                      "Only for real tranches of sales contracts")

    def _open_certificate(self, row: int, _column: int = 0) -> None:
        if self.on_open_certificate is not None and 0 <= row < len(self.cert_lines):
            self.on_open_certificate(self.cert_lines[row])

    def selected_cert_lines(self) -> list[dict]:
        rows = sorted({i.row() for i in self.certs.selectedIndexes()})
        return [self.cert_lines[r] for r in rows if r < len(self.cert_lines)]

    def change_quantities(self) -> None:
        if self.current is None:
            return
        lines = self.selected_cert_lines() or list(self.cert_lines)
        if not lines:
            return
        dialog = QuantityDialog(self.state, lines, self)
        if dialog.exec() != QDialog.Accepted or not (changes := dialog.changes()):
            return
        tranche = self.current
        ok, result = attempt(self, self.state, "Change quantity", lambda: transfer.set_line_quantities(
            self.state.db, self.state.settings, tranche, changes))
        if not ok:
            return
        if result.volume > 0:
            text = [f"{fmt_number(result.volume)} MWh returned to the source tranches."]
        else:
            text = [f"{fmt_number(-result.volume)} MWh more taken from the source tranches."]
        if result.pos_numbers:
            text.append("PoS with no quantity left were removed: " + ", ".join(result.pos_numbers) + ".")
        text.append("Generate the certificate again to get the changed quantities into the document.")
        self._finish("Change quantity", tranche, result.empty, text)

    def remove_certificates(self) -> None:
        if self.current is None:
            return
        lines = self.selected_cert_lines()
        if not lines:
            QMessageBox.information(self, "Remove certificates", "Select PoS lines in the PoS list first.")
            return
        contract = register.find_contract(self.state.db, self.current.get(T.CONTRACT))
        outgoing = register.direction(contract) == "out"
        volume = sum(transfer.line_hhv(r, self.state.settings.default("hhv_lhv_coefficient")) for r in lines)
        numbers = ", ".join(dict.fromkeys(transfer.pos_label(r) for r in lines))
        what = ("A PoS is not split: a PoS with all lines selected is deleted, lines of a PoS with other "
                "lines with quantity left stay with zero quantity (Sn and CI unchanged). The volume returns to the "
                "source tranches." if outgoing else
                "Whole PoS only. The lines are removed from this tranche (they stay in the PoS sheet).")
        if QMessageBox.question(self, "Remove certificates",
                                f"Remove {len(lines)} line(s) of PoS {numbers} ({fmt_number(volume)} MWh) "
                                f"from tranche {register.tranche_ref(self.current)}?\n\n{what}") != QMessageBox.Yes:
            return
        tranche = self.current
        ok, result = attempt(self, self.state, "Remove certificates", lambda: transfer.remove_from_tranche(
            self.state.db, self.state.settings, tranche, lines))
        if not ok:
            return
        text = [f"{fmt_number(result.volume)} MWh taken off the tranche."]
        if result.removed:
            text.append(f"Lines deleted / unassigned: {result.removed}.")
        if result.zeroed:
            text.append(f"Lines kept with zero quantity: {result.zeroed}.")
        if result.source_tranches:
            text.append("Volume returned to: " + ", ".join(result.source_tranches))
        if result.pos_numbers:
            text.append("PoS no longer in the register: " + ", ".join(result.pos_numbers)
                        + ". Generated certificate files are not deleted.")
        self._finish("Remove certificates", tranche, result.empty, text)

    def _finish(self, title: str, tranche: dict, empty: bool, text: list[str]) -> None:
        """Common end of a change of the PoS list: offer to delete an empty tranche, save, report."""
        deleted = empty and QMessageBox.question(
            self, title, "The tranche has no PoS lines left. Delete the tranche too?") == QMessageBox.Yes
        if deleted:
            self.state.db.tranches.rows = [t for t in self.state.db.tranches.rows if t is not tranche]
            register.unlink_tranche(self.state.db, tranche)
        if not self.state.save(self, title):
            return
        if deleted:
            text.append("The tranche was deleted.")
            self.close_editor()
        elif self.current is not None:
            self.editor.load(self.current)
            self.on_editor_opened()
        QMessageBox.information(self, title, "\n".join(text))

    def add_certificates(self) -> None:
        if self.current is None or self.on_add_certificates is None:
            return
        self.on_add_certificates(self.current.get(T.CONTRACT), self.current.get(T.NUMBER))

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
        price = register.unit_price(contract, values.get(T.CI), self.pricing())
        self.editor.set_value(T.UNIT_PRICE, price)
        self.editor.set_value(T.VALUE, tranche_value({T.QUANTITY: values.get(T.QUANTITY), T.UNIT_PRICE: price}))

    def before_save(self, row: dict, values: dict) -> bool:
        if values.get(T.UNIT_PRICE) is None:
            contract = register.find_contract(self.state.db, values.get(T.CONTRACT))
            values[T.UNIT_PRICE] = register.unit_price(contract, values.get(T.CI), self.pricing())
        if register.find_contract(self.state.db, values.get(T.CONTRACT)) is None:
            answer = QMessageBox.question(self, "Save", f"Contract '{values.get(T.CONTRACT)}' is not in Contracts. "
                                                        "Save anyway?")
            if answer != QMessageBox.Yes:
                return False
        if not self.is_new:
            old_c, old_n = row.get(T.CONTRACT), row.get(T.NUMBER)
            new_c, new_n = values.get(T.CONTRACT), values.get(T.NUMBER)
            if (norm_key(old_c), to_int(old_n)) != (norm_key(new_c), to_int(new_n)):
                lines = register.pos_lines_of_tranche(self.state.db, old_c, old_n)
                if lines:
                    answer = QMessageBox.question(
                        self, "Tranche changed",
                        f"{len(lines)} PoS line(s) belong to {to_text(old_c)} / {to_int(old_n)}. "
                        f"Move them to {to_text(new_c)} / {to_int(new_n)} too?\n\n"
                        "No: the lines stay with the old contract and tranche number.",
                        QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
                    if answer == QMessageBox.Cancel:
                        return False
                    if answer == QMessageBox.Yes:
                        register.rename_tranche(self.state.db, old_c, old_n, new_c, new_n)
                # links of other tranches follow the tranche in any case (before the reverse links below)
                register.rename_tranche_refs(self.state.db, old_c, old_n, new_c, new_n)
        # the tranches added to / taken out of Source and Destination get the reverse link
        ref = register.tranche_ref(values)
        for column in (T.SOURCE, T.DESTINATION):
            if column in values:
                old = None if self.is_new else row.get(column)
                register.sync_links(self.state.db, ref, column, old, values.get(column))
        return True

    def after_apply(self, row: dict) -> None:
        register.update_tranche_value(row)


class QuantityDialog(QDialog):
    """New HHV per line; the range is 0 .. current + free volume of the source line."""

    def __init__(self, state, lines: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Change quantity")
        self.lines = lines
        self.spins: list[QDoubleSpinBox] = []
        layout = QVBoxLayout(self)
        note = QLabel("Sn, emissions and CI of the PoS stay. 0 keeps the line in the PoS with zero quantity; "
                      "a PoS with no quantity left is removed.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        layout.addWidget(note)
        table = QTableWidget(len(lines), 6)
        table.setHorizontalHeaderLabels(["PoS", "Line", "Feedstock", "HHV now", "Free in source", "New HHV"])
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        style_table(table, row_height=30)
        for r, line in enumerate(lines):
            current = transfer.line_hhv(line, state.settings.default("hhv_lhv_coefficient"))
            free = transfer.available_for(state.db, state.settings, line)
            values = [transfer.pos_label(line), to_text(line.get(P.LINE)) or "",
                      to_text(line.get(P.FEEDSTOCK)) or "", fmt_number(current, 3), fmt_number(free, 3)]
            for c, text in enumerate(values):
                item = QTableWidgetItem(text)
                if c in (1, 3, 4):
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                table.setItem(r, c, item)
            spin = QDoubleSpinBox()
            spin.setDecimals(3)
            spin.setRange(0, round(current + free, 3))
            spin.setValue(round(current, 3))
            spin.setButtonSymbols(QDoubleSpinBox.NoButtons)
            spin.setAlignment(Qt.AlignRight)
            spin.setObjectName("cellEditor")
            spin.valueChanged.connect(self._update)
            spin.setProperty("current", current)
            table.setCellWidget(r, 5, spin)
            self.spins.append(spin)
        table.resizeColumnsToContents()
        table.setColumnWidth(5, 130)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        layout.addWidget(table, 1)
        self.summary = QLabel()
        layout.addWidget(self.summary)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(820, min(160 + 34 * len(lines), 600))
        self._update()

    def changes(self) -> list:
        return [transfer.QuantityChange(line, spin.value()) for line, spin in zip(self.lines, self.spins)
                if abs(spin.value() - round(spin.property("current"), 3)) > 1e-9]

    def _update(self) -> None:
        delta = sum(spin.value() - round(spin.property("current"), 3) for spin in self.spins)
        if abs(delta) < 1e-9:
            self.summary.setText("No change.")
        elif delta < 0:
            self.summary.setText(f"{fmt_number(-delta, 3)} MWh return to the source tranches.")
        else:
            self.summary.setText(f"{fmt_number(delta, 3)} MWh more taken from the source tranches.")
