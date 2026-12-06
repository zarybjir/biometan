"""Certificates tab: the PoS sheet (certificate lines)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QItemSelectionModel
from PySide6.QtWidgets import QComboBox, QLabel, QMessageBox

from .. import archive, certificate, schema
from ..domain import checks, missing, register, transfer
from ..domain.counterparties import check_pos_row
from ..schema import P, T
from ..util import fmt_month, fmt_number, norm_key, to_int, to_text
from . import documents
from .dialogs import asker, replace_decision
from .widgets import SheetTab, attempt, button


class CertificatesTab(SheetTab):
    sheet_name = schema.POS
    checkable = True
    direction: QComboBox | None = None     # created after the base class loads the data
    # columns of a line that change the quantity, CI or membership of its tranche
    TRANCHE_COLUMNS = (P.HHV, P.LHV, P.MJ, P.COEFFICIENT, P.CI, P.SN, P.CONTRACT, P.TRANCHE)

    def __init__(self, state, parent=None):
        super().__init__(state, parent)
        self.direction = QComboBox()
        self.direction.addItems(["All", "Incoming", "Outgoing"])
        self.direction.currentIndexChanged.connect(self._apply_direction)
        self.affected_tranches: list[tuple] = []    # (contract, tranche number) of the edited line
        self.quantity_changed = False               # the saved edit changed quantity / CI / tranche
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
        number = transfer.pos_key(row)
        if norm_key(row.get(P.NUMBER)):
            selection = self.table.selectionModel()
            for r in range(self.proxy.rowCount()):
                source = self.model.row_at(self.proxy.mapToSource(self.proxy.index(r, 0)).row())
                if source is not row and transfer.pos_key(source) == number:
                    selection.select(self.proxy.index(r, 0),
                                     QItemSelectionModel.Select | QItemSelectionModel.Rows)

    def on_data_changed(self) -> None:
        super().on_data_changed()
        if self.direction is not None:
            self._apply_direction()

    def before_save(self, row: dict, values: dict) -> bool:
        """Remember the tranche(s) of the line when a value that matters for the tranche changes."""
        self.affected_tranches = []
        new = {**row, **values}
        self.quantity_changed = not self.is_new and any(
            c in values and values.get(c) != row.get(c) for c in self.TRANCHE_COLUMNS)
        if self.is_new or any(c in values and values.get(c) != row.get(c) for c in self.TRANCHE_COLUMNS):
            for line in ([] if self.is_new else [row]) + [new]:
                key = (line.get(P.CONTRACT), to_int(line.get(P.TRANCHE)))
                if key[1] is not None and key not in self.affected_tranches:
                    self.affected_tranches.append(key)
        return True

    def after_apply(self, row: dict) -> None:
        tranches = [t for key in self.affected_tranches
                    if (t := register.find_tranche(self.state.db, *key)) is not None]
        self.affected_tranches = []
        if not tranches:
            return
        refs = ", ".join(register.tranche_ref(t) for t in tranches)
        answer = QMessageBox.question(
            self, "Recalculate tranche",
            f"The PoS line belongs to tranche {refs}.\n\nRecalculate its quantity, CI, price and value from its "
            "PoS lines?\nLinked tranches (Source / Destination) are not changed.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if answer != QMessageBox.Yes:
            return
        for tranche in tranches:
            transfer.recalculate_tranche(self.state.db, self.state.settings, tranche)

    def after_save(self, row: dict) -> None:
        """A corrected incoming line: show the outgoing PoS made from it (they are not changed)."""
        if not self.quantity_changed or self.state.db is None:
            return
        self.quantity_changed = False
        report = checks.downstream(self.state.db, self.state.settings, [row])
        if not report.empty:
            QMessageBox.information(self, "Following PoS", report.text() + "\n\nCheck whether they have to be "
                                    "corrected and issued again.")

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
        """All lines of the PoS (number + batch) of ``row``."""
        key = transfer.pos_key(row)
        return [r for r in self.sheet.rows if transfer.pos_key(r) == key]

    def open_document(self) -> None:
        rows = self.selected_rows() or self.marked_rows()
        if not rows:
            QMessageBox.information(self, "Open certificate", "Select a PoS line first.")
            return
        lines = self.pos_lines(rows[0])
        root = self.state.settings.get("certificate_archive")
        documents.open_document(self, "Open certificate", root, "Certificate documents (archive)",
                                f"PoS {transfer.pos_label(rows[0])}", lambda: archive.find_documents(root, lines))

    def generate(self) -> None:
        rows = self.marked_rows()
        if not rows:
            QMessageBox.information(self, "Generate certificate", "Check or select the PoS lines first.")
            return
        if not self.state.settings.get("output_dir"):
            QMessageBox.warning(self, "Generate certificate", "Set the output folder in Settings first.")
            return
        first_rows = list({transfer.pos_key(r): r for r in reversed(rows)}.values())[::-1]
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
        if changed and not self.state.save(self, "Missing information"):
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
        if not ok or not self.state.save(self, "Create tranche"):
            return
        summary = []
        for g in result:
            summary.append(f"Contract {g.contract}: tranche {to_int(g.tranche.get(T.NUMBER))} ({g.action}), "
                           f"{fmt_number(g.tranche.get(T.QUANTITY))} MWh, unit price "
                           f"{fmt_number(g.tranche.get(T.UNIT_PRICE), 2) or '-'}")
            if g.linked:
                summary.append("    linked with " + ", ".join(g.linked))
            if g.unlinked:
                summary.append("    not linked, these lines have no tranche yet: " + ", ".join(g.unlinked))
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
            documents.open_path(folder)
        else:
            QMessageBox.information(self, "Output folder", "The output folder is not set or does not exist.")
