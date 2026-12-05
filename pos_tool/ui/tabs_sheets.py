"""Certificates, Tranches and Contracts tabs (1:1 views of the database sheets)."""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDate, QItemSelectionModel, QRegularExpression, Qt
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QGroupBox,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QSplitter, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import archive, certificate, schema
from ..domain import missing, register, transfer
from ..domain.counterparties import check_pos_row
from ..schema import C, P, T
from ..store import tranche_value
from ..util import add_months, fmt_month, fmt_number, norm_key, to_float, to_int, to_text
from .dialogs import asker, replace_decision
from .theme import style_table
from .widgets import SheetTab, attempt, button, month_edit, qdate_to_datetime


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
    direction: QComboBox | None = None     # created after the base class loads the data

    def __init__(self, state, parent=None):
        super().__init__(state, parent)
        self.direction = QComboBox()
        self.direction.addItems(["All", "Incoming", "Outgoing"])
        self.direction.currentIndexChanged.connect(self._apply_direction)
        self.generate_btn = button("Generate certificate", tooltip="Fill the PoS template for the checked PoS")
        self.check_btn = button("Check counterparties", tooltip="Compare checked lines with the counterparty list")
        self.folder_btn = button("Open output folder")
        self.document_btn = button("Open certificate", tooltip="Open the document of the selected PoS "
                                                              "from the certificate folder (Settings)")
        self.document_btn.clicked.connect(self.open_document)
        self.tranche_btn = button("Create tranche", tooltip="Create a tranche from the checked PoS lines "
                                                             "(one per contract and delivery month, oldest month first)")
        self.toolbar.insertWidget(3, self.tranche_btn)
        self.toolbar.insertWidget(4, self.generate_btn)
        self.toolbar.insertWidget(5, self.check_btn)
        self.toolbar.insertWidget(6, self.document_btn)
        self.toolbar.insertWidget(7, self.folder_btn)
        self.toolbar.insertWidget(8, QLabel("  Direction:"))
        self.toolbar.insertWidget(9, self.direction)
        self.tranche_btn.clicked.connect(self.create_tranche)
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
                cache[key] = register.direction(register.find_contract(db, row.get(P.CONTRACT)))
            return cache[key] == wanted
        self.proxy.set_extra(predicate)

    def clear_filters(self) -> None:
        super().clear_filters()
        self.direction.setCurrentIndex(0)

    def show_record(self, row: dict) -> None:
        super().show_record(row)
        # the other lines of the same PoS are marked too
        number = norm_key(row.get(P.NUMBER))
        if number:
            selection = self.table.selectionModel()
            for r in range(self.proxy.rowCount()):
                source = self.model.row_at(self.proxy.mapToSource(self.proxy.index(r, 0)).row())
                if source is not row and norm_key(source.get(P.NUMBER)) == number:
                    selection.select(self.proxy.index(r, 0),
                                     QItemSelectionModel.Select | QItemSelectionModel.Rows)

    def on_data_changed(self) -> None:
        super().on_data_changed()
        if self.direction is not None:
            self._apply_direction()

    def remove(self, rows: list[dict]) -> bool:
        """Lines in a tranche leave it through ``transfer.remove_from_tranche`` (volume back to the
        sources, links, tranche quantity and price); the rest is deleted as it is."""
        db, groups, plain = self.state.db, {}, []
        for row in rows:
            tranche = register.find_tranche(db, row.get(P.CONTRACT), row.get(P.TRANCHE))
            if tranche is None:
                plain.append(row)
            else:
                groups.setdefault(id(tranche), (tranche, []))[1].append(row)
        try:
            for tranche, lines in groups.values():
                result = transfer.remove_from_tranche(db, self.state.settings, tranche, lines)
                if result.zeroed:
                    QMessageBox.information(
                        self, "Delete", f"{result.zeroed} line(s) of a multi-line PoS stay with zero quantity "
                                        "(a PoS is not split).")
        except Exception as exc:
            QMessageBox.warning(self, "Delete", str(exc))
            return False
        # incoming lines were only unassigned from their tranche: delete them now
        ids = {id(r) for r in plain} | {id(r) for _, lines in groups.values() for r in lines
                                        if to_int(r.get(P.TRANCHE)) is None}
        db.pos.rows = [r for r in db.pos.rows if id(r) not in ids]
        return True

    def pos_lines(self, row: dict) -> list[dict]:
        """All lines of the PoS of ``row``."""
        key = norm_key(row.get(P.NUMBER))
        return [r for r in self.sheet.rows if norm_key(r.get(P.NUMBER)) == key]

    def open_document(self) -> None:
        rows = self.selected_rows() or self.marked_rows()
        if not rows:
            QMessageBox.information(self, "Open certificate", "Select a PoS line first.")
            return
        root = self.state.settings.get("certificate_archive")
        if not root:
            QMessageBox.information(self, "Open certificate",
                                    "Set the folder with certificate documents in Settings first.")
            return
        number = to_text(rows[0].get(P.NUMBER)) or ""
        lines = self.pos_lines(rows[0])
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            found = archive.find_documents(root, lines)
        except Exception as exc:
            found, error = [], str(exc)
        else:
            error = None
        finally:
            QApplication.restoreOverrideCursor()
        if error:
            QMessageBox.information(self, "Open certificate", error)
            return
        if not found:
            QMessageBox.information(self, "Open certificate", f"No document for PoS {number} found in {root}.")
            return
        path = found[0]
        if len(found) > 1:
            names = [str(p.relative_to(root)) if p.is_relative_to(root) else str(p) for p in found]
            choice, ok = QInputDialog.getItem(self, "Open certificate",
                                              f"{len(found)} documents found for PoS {number}:", names, 0, False)
            if not ok:
                return
            path = found[names.index(choice)]
        try:
            open_folder(path)
        except Exception as exc:
            QMessageBox.warning(self, "Open certificate", f"The file could not be opened:\n{path}\n{exc}")

    def generate(self) -> None:
        rows = self.marked_rows()
        if not rows:
            QMessageBox.information(self, "Generate certificate", "Check or select the PoS lines first.")
            return
        if not self.state.settings.get("output_dir"):
            QMessageBox.warning(self, "Generate certificate", "Set the output folder in Settings first.")
            return
        first_rows = list({norm_key(r.get(P.NUMBER)): r for r in reversed(rows)}.values())[::-1]
        # ask for missing data first; answers are stored in the PoS lines
        ask, changed = asker(self), 0
        for row in first_rows:
            number, lines = to_text(row.get(P.NUMBER)), self.pos_lines(row)
            questions = missing.line_questions(lines)
            if not questions:
                continue
            result = ask(f"Missing information - PoS {number}", questions)
            if result is None:
                self.state.discard()
                return
            changed += missing.apply_line_answers(lines, result[0])
        if changed and not self.state.save(self):
            return
        created, messages = [], []
        for row in first_rows:
            number, lines = to_text(row.get(P.NUMBER)), self.pos_lines(row)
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

    def create_tranche(self) -> None:
        rows = self.marked_rows()
        if not rows:
            QMessageBox.information(self, "Create tranche", "Check or select the PoS lines first.")
            return
        db = self.state.db
        groups = transfer.group_lines_for_tranches(db, rows)
        lines = []
        for g in groups:
            volume = sum(transfer.line_hhv(r, self.state.settings.default("hhv_lhv_coefficient")) for r in g.lines)
            month = fmt_month(g.month) or "no month"
            lines.append(f"Contract {g.contract or '-'}: {len(g.lines)} lines, {fmt_number(volume)} MWh, "
                         f"delivery month {month}")
        assigned = [r for r in rows if to_int(r.get(P.TRANCHE))]
        text = "Create the following tranche(s)?\n\n" + "\n".join(lines)
        if assigned:
            text += (f"\n\n{len(assigned)} line(s) already have a tranche number; it will be replaced "
                     "by the new tranche. The old tranche is not changed.")
        if QMessageBox.question(self, "Create tranche", text) != QMessageBox.Yes:
            return
        ok, result = attempt(self, self.state, "Create tranche", lambda: transfer.create_tranches_from_pos(
            db, self.state.settings, rows, decide=replace_decision(self)))
        if not ok or not self.state.save(self):
            return
        summary = [f"Contract {g.contract}: tranche {to_int(g.tranche.get(T.NUMBER))} ({g.action}), "
                   f"{fmt_number(g.tranche.get(T.QUANTITY))} MWh, unit price "
                   f"{fmt_number(g.tranche.get(T.UNIT_PRICE), 2) or '-'}" for g in result]
        QMessageBox.information(self, "Create tranche", "\n".join(summary))

    def check_counterparties(self) -> None:
        rows = self.marked_rows()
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

    def after_delete(self, rows: list[dict]) -> None:
        for tranche in rows:
            register.unlink_tranche(self.state.db, tranche)

    def __init__(self, state, parent=None):
        super().__init__(state, parent)
        self.show_preliminary = QCheckBox("Show preliminary")
        self.show_preliminary.setChecked(True)
        self.show_preliminary.toggled.connect(self._apply_preliminary)
        self.price_btn = button("Recalculate price", tooltip="Unit price from the contract and CI")
        self.toolbar.insertWidget(3, self.price_btn)
        self.toolbar.insertWidget(4, self.show_preliminary)
        self.price_btn.clicked.connect(self.recalculate_price)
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
        self.quantity_btn = button("Change quantity",
                                   tooltip="Change HHV of the selected lines: return part of the volume to "
                                           "the source tranche or take more from it")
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
            total = sum(self.certs_split.sizes()) or self.certs_split.height()
            self.certs_split.setSizes([total // 2, total - total // 2])
        else:
            self.certs_box.setMaximumHeight(self.certs_box.sizeHint().height())

    def on_editor_opened(self) -> None:
        self.certs.setRowCount(0)
        row = self.current
        self.cert_lines = []
        if row is None or self.is_new:
            self.certs_label.setText("")
            self.add_certs_btn.setEnabled(False)
            self.remove_certs_btn.setEnabled(False)
            self.quantity_btn.setEnabled(False)
            return
        lines = sorted(register.pos_lines_of_tranche(self.state.db, row.get(T.CONTRACT), row.get(T.NUMBER)),
                       key=lambda r: (norm_key(r.get(P.NUMBER)), to_int(r.get(P.LINE)) or 0))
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
        numbers = len({norm_key(line.get(P.NUMBER)) for line in lines})
        self.certs_label.setText(f"{numbers} PoS, {len(lines)} lines, {fmt_number(total)} MWh")
        contract = register.find_contract(self.state.db, row.get(T.CONTRACT))
        outgoing = register.direction(contract) == "out"
        real = not register.is_preliminary(row)
        self.add_certs_btn.setEnabled(outgoing and real)
        self.remove_certs_btn.setEnabled(bool(lines))
        self.quantity_btn.setEnabled(bool(lines) and outgoing)
        self.quantity_btn.setToolTip(self.quantity_btn.toolTip() if outgoing else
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
        numbers = ", ".join(dict.fromkeys(to_text(r.get(P.NUMBER)) or "" for r in lines))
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
        if not self.state.save(self):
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
        price = register.unit_price(contract, values.get(T.CI))
        self.editor.set_value(T.UNIT_PRICE, price)
        self.editor.set_value(T.VALUE, tranche_value({T.QUANTITY: values.get(T.QUANTITY), T.UNIT_PRICE: price}))

    def before_save(self, row: dict, values: dict) -> bool:
        if values.get(T.UNIT_PRICE) is None:
            contract = register.find_contract(self.state.db, values.get(T.CONTRACT))
            values[T.UNIT_PRICE] = register.unit_price(contract, values.get(T.CI))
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
            values = [to_text(line.get(P.NUMBER)) or "", to_text(line.get(P.LINE)) or "",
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


# ================================================================= Contracts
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
        ci_box = QLineEdit("" if ci is None else f"{ci:.2f}")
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

    def __init__(self, state, parent=None):
        super().__init__(state, parent)
        self.plan = PlanPanel()
        self.plan.setMinimumWidth(260)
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
                    register.rename_contract_refs(self.state.db, old, values.get(C.NUMBER))
                    register.rename_contract_pos(self.state.db, old, values.get(C.NUMBER))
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
                for tranche in linked:
                    register.unlink_tranche(self.state.db, tranche)
