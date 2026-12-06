"""Start the main window offscreen and run a transfer through the Export tab."""
import os
from datetime import datetime

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QDate, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from pos_tool.config import Settings  # noqa: E402
from pos_tool.store import Database  # noqa: E402
from pos_tool.ui.main_window import MainWindow  # noqa: E402
from pos_tool.ui.state import AppState  # noqa: E402
from pos_tool.ui.tab_export import TRANSFER_COL  # noqa: E402

from pos_tool.ui.dialogs import MissingInfoDialog  # noqa: E402

from .fixtures import build  # noqa: E402

ASKED: list = []


def _answer(self):
    """Fill the first empty text field and remember it, then accept."""
    from PySide6.QtWidgets import QDialog, QLineEdit
    ASKED.append([q.key for q in self.questions])
    for q in self.questions:
        widget = self.inputs[q.key]
        if isinstance(widget, QLineEdit) and not widget.text() and q.can_remember:
            widget.setText("Answered address")
            self.remember[q.key].setChecked(True)
            break
    return QDialog.Accepted


@pytest.fixture
def window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: pytest.fail(str(a[2]))))
    monkeypatch.setattr(MissingInfoDialog, "exec", _answer)
    ASKED.clear()
    db = build(tmp_path / "register.xlsx")
    settings = Settings({"database_path": str(db), "output_dir": str(tmp_path / "out")},
                        path=tmp_path / "settings.json")
    state = AppState(settings)
    state.reload()
    win = MainWindow(state)
    win.show()
    app.processEvents()
    yield win, db, tmp_path
    win.close()


def test_export_transfer(window):
    win, db, tmp_path = window
    tab = win.export_tab
    tab.month.setDate(QDate(2026, 11, 1))
    tab.tree.setCurrentItem(tab.tree.topLevelItem(0))
    tab.check_all(True)
    tab.issue_date.setDate(QDate(2026, 12, 3))
    tab.run_transfer()
    saved = Database(db).load()
    assert [r["PoS_Number"] for r in saved.pos.rows].count("CZ20261201") == 2
    assert (tmp_path / "out" / "CZ20261201.xlsx").exists()
    assert tab.tree.topLevelItem(0).text(5) == "0,000"
    assert ASKED == [["Supplier_Address", "Certificate_Number", "Recipient_Address"]]
    issued = [r for r in saved.pos.rows if r["PoS_Number"] == "CZ20261201"]
    assert all(r["Supplier_Address"] == "Answered address" for r in issued)
    assert win.state.settings["entities"]["CEECZ"]["address"] == "Answered address"


def test_contract_plan(window):
    win, db, _ = window
    tab = win.contracts_tab
    tab.add_new()
    for name, value in {"Contract_Number": "S-002", "Entity": "CEECZ", "Counterparty": "Buyer",
                        "Entity_Position": "Sell", "CI_Base": "-100", "Price_Base": "145", "Price_Step": "0.5"}.items():
        tab.editor.set_value(name, value)
    tab.plan.add_row(datetime(2027, 1, 1), 100, -95)
    tab.save_current()
    rows = [t for t in Database(db).load().tranches.rows if t["Contract number"] == "S-002"]
    assert len(rows) == 1 and rows[0]["Preliminary"] == "yes" and rows[0]["Unit price [EUR/MWh]"] == 142.5


def test_create_tranche_and_unsaved_settings(window, monkeypatch):
    win, db, _ = window
    tab = win.certificates_tab
    tab.model.set_all_checked(tab.sheet.rows, True)
    tab.create_tranche()
    saved = Database(db).load()
    numbers = sorted(t["Tranche number"] for t in saved.tranches.rows if t["Contract number"] == "B-001")
    assert numbers == [1, 2] and all(r["Tranche number"] == 2 for r in saved.pos.rows)

    # unsaved settings are offered for saving when leaving the tab
    win.tabs.setCurrentWidget(win.settings_tab)
    code, name, pattern = win.settings_tab.entity_fields[0]
    pattern.setText("CZX{yyyy}{seq:03d}")
    pattern.textEdited.emit(pattern.text())
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Save))
    win.tabs.setCurrentWidget(win.export_tab)
    assert win.state.settings["entities"]["CEECZ"]["pos_number_pattern"] == "CZX{yyyy}{seq:03d}"


def test_export_tranche_expands_to_pos(window):
    win, _, _ = window
    tab = win.export_tab
    tab.month.setDate(QDate(2026, 11, 1))
    tab.load()
    top = tab.tree.topLevelItem(0)
    assert top.childCount() == 1 and top.child(0).text(0) == "LV-TEST-001 (batch 1)"
    top.setExpanded(True)
    tab.tree.setCurrentItem(top.child(0))
    assert tab.current is not None and tab.pos_filter == "lv-test-001#b1"
    assert tab.lines.rowCount() == 2


def test_check_marked_area_and_column_filters(window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    win, _, _ = window
    tab = win.tabs.widget(2)               # Certificates
    tab.table.selectAll()
    rect = tab.table.visualRect(tab.proxy.index(0, 0))
    QTest.mouseClick(tab.table.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
    assert len(tab.model.checked_rows()) == 2               # both marked rows checked by one click
    assert len(tab.table.selectionModel().selectedRows()) == 2
    QTest.keyClick(tab.table, Qt.Key_Space)
    assert tab.model.checked_rows() == []
    column = 1 + tab.model.columns.index("Line")
    tab.column_filters.edits[column].setText(">1")
    tab._column_filter(tab.column_filters.conditions())
    assert tab.proxy.rowCount() == 1
    tab._column_filter({})
    assert tab.proxy.rowCount() == 2

    export = win.export_tab
    export.month.setDate(QDate(2026, 11, 1))
    export.load()
    export.tree.setCurrentItem(export.tree.topLevelItem(0))
    export.lines.selectAll()
    rect = export.lines.visualRect(export.lines.model().index(1, 0))
    QTest.mouseClick(export.lines.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
    assert len(export.selections()) == 2
    export.apply_line_filters({4: "manure"})          # Feedstock
    assert [export.lines.isRowHidden(r) for r in range(2)] == [False, True]


def test_filter_conditions():
    from datetime import datetime as dt
    from pos_tool.ui.column_filter import matches
    assert matches("lv test", "LV-TEST-001")
    assert matches("!cz", "LV-1") and not matches("!lv", "LV-1")
    assert matches(">100", "1 000.000") and not matches("<100", "1 000.000")
    assert matches(">=1.11.2026", "26.11.2026", dt(2026, 11, 26)) and not matches("<1.11.2026", "26.11.2026")
    assert matches("-", "") and not matches("-", "x")
    assert matches("=b-001", "B-001") and not matches("=b-00", "B-001")


def test_tranche_certificates_and_add(window):
    win, db, _ = window
    export = win.export_tab
    export.month.setDate(QDate(2026, 11, 1))
    export.load()
    export.tree.setCurrentItem(export.tree.topLevelItem(0))
    export.lines.item(0, 0).setCheckState(Qt.Checked)
    export.lines.cellWidget(1, TRANSFER_COL).setValue(0.0)             # the second line later
    export.run_transfer()                                   # creates sales tranche 1 of S-001
    saved = Database(db).load()
    sale = next(t for t in saved.tranches.rows if t["Contract number"] == "S-001" and t["Preliminary"] == "no")
    tab = win.tranches_tab
    row = next(r for r in tab.sheet.rows if r is not None and r["Contract number"] == "S-001"
               and r["Tranche number"] == sale["Tranche number"])
    tab.open_editor(row, False)
    assert tab.certs.rowCount() == 2 and tab.add_certs_btn.isEnabled()
    tab.add_certificates()
    assert win.tabs.currentWidget() is export
    assert export.target.currentData() == "S-001" and export.target_tranche.currentData() == sale["Tranche number"]
    export.tree.setCurrentItem(export.tree.topLevelItem(0))
    assert export.target_tranche.currentData() == sale["Tranche number"]   # not reset by the tranche choice
    export.lines.item(0, 0).setCheckState(Qt.Checked)
    before = len(Database(db).load().tranches.rows)
    export.run_transfer()
    again = Database(db).load()
    assert len(again.tranches.rows) == before
    extended = next(t for t in again.tranches.rows if t["Contract number"] == "S-001"
                    and t["Tranche number"] == sale["Tranche number"])
    assert extended["Quantity HHV [MWh]"] > sale["Quantity HHV [MWh]"] and extended["Source"] == "B-001#1"

    # double-click in the PoS list opens the line in Certificates
    tab = win.tranches_tab
    row = next(r for r in tab.sheet.rows if r["Contract number"] == "S-001"
               and r["Tranche number"] == sale["Tranche number"])
    tab.open_editor(row, False)
    assert tab.certs.rowCount() == 4
    win.certificates_tab.filter_bar.search.setText("nothing matches this")
    tab.certs.cellDoubleClicked.emit(0, 0)
    certs = win.certificates_tab
    assert win.tabs.currentWidget() is certs and certs.current is tab.cert_lines[0]
    assert certs.side.isVisible() and certs.selected_rows()[0] is tab.cert_lines[0]
    # removing all lines returns the volume and deletes the empty tranche
    win.tabs.setCurrentWidget(tab)
    tab.open_editor(row, False)
    tab.certs.selectAll()
    tab.remove_certificates()
    again = Database(db).load()
    assert len(again.tranches.rows) == before - 1
    assert not any(r.get("Contract number") == "S-001" for r in again.pos.rows)


def test_check_marked_buttons(window):
    win, _, _ = window
    tab = win.tabs.widget(2)
    tab.table.selectAll()
    tab.check_marked_btn.click()
    assert len(tab.model.checked_rows()) == 2
    tab.uncheck_marked_btn.click()
    assert tab.model.checked_rows() == []
    tab.check_marked_btn.click()
    tab.table.clearSelection()
    tab.uncheck_all_btn.click()
    assert tab.model.checked_rows() == []
    export = win.export_tab
    export.month.setDate(QDate(2026, 11, 1))
    export.load()
    export.tree.setCurrentItem(export.tree.topLevelItem(0))
    export.lines.selectAll()
    export.marked_btn.click()
    assert len(export.selections()) == 2


def test_save_and_reset_layout(window):
    from pos_tool.ui import layout
    win, _, _ = window
    win.resize(1400, 900)
    win.show()
    QApplication.processEvents()
    certs = win.certificates_tab
    certs.filter_bar.search.setText("CZ")
    certs.direction.setCurrentIndex(2)
    certs.column_filters.edits[3].setText(">5")
    win.tranches_tab.show_preliminary.setChecked(False)
    win.settings_tab.save_layout()
    saved = win.state.settings["layout"]
    assert saved["tabs"]["PoS"]["search"] == "CZ" and any("3" in c or 3 in c for c in saved["column_filters"])
    win.settings_tab.reset_layout()
    assert certs.filter_bar.search.text() == "" and certs.direction.currentIndex() == 0
    assert certs.column_filters.conditions() == {} and win.tranches_tab.show_preliminary.isChecked()
    assert win.state.settings["layout"] is None
    import json
    layout.apply(win, json.loads(json.dumps(saved)))        # as read from settings.json
    assert certs.filter_bar.search.text() == "CZ" and certs.direction.currentIndex() == 2
    assert certs.column_filters.edits[3].text() == ">5" and not win.tranches_tab.show_preliminary.isChecked()
    win.close()


def test_change_quantity_dialog(window, monkeypatch):
    from pos_tool.ui.tab_tranches import QuantityDialog
    from PySide6.QtWidgets import QDialog
    win, db, _ = window
    export = win.export_tab
    export.month.setDate(QDate(2026, 11, 1))
    export.load()
    export.tree.setCurrentItem(export.tree.topLevelItem(0))
    export.lines.item(0, 0).setCheckState(Qt.Checked)
    export.run_transfer()
    tab = win.tranches_tab
    row = next(r for r in tab.sheet.rows if r.get("Contract number") == "S-001" and r.get("Preliminary") == "no")
    tab.open_editor(row, False)
    assert tab.quantity_btn.isEnabled()
    before = tab.cert_lines[0]["Quantity HHV"]

    def exec_(dialog):
        dialog.spins[0].setValue(before - 100)
        return QDialog.Accepted
    monkeypatch.setattr(QuantityDialog, "exec", exec_)
    tab.certs.selectRow(0)
    tab.change_quantities()
    saved = Database(db).load()
    line = next(r for r in saved.pos.rows if r.get("Contract_Number") == "S-001")
    assert line["Quantity HHV"] == pytest.approx(before - 100)


def test_analytics_computed_when_shown(window):
    import sys
    win, _, _ = window
    win.tabs.setCurrentWidget(win.overview_tab)
    QApplication.processEvents()
    assert win.overview_tab.model.rowCount() > 0 and "pandas" in sys.modules
    assert win.overview_tab.contract_model.rowCount() > 0
    win.tabs.setCurrentWidget(win.prediction_tab)
    QApplication.processEvents()
    assert win.prediction_tab.model.rowCount() > 0


def test_editor_keeps_exact_values_of_untouched_fields(tmp_path):
    from pos_tool.schema import P
    from pos_tool.ui.widgets import RecordEditor
    QApplication.instance() or QApplication([])
    db = Database(build(tmp_path / "register.xlsx")).load()
    row = db.pos.rows[0]
    row[P.LHV] = 727.2727272727273
    editor = RecordEditor(db.pos)
    editor.load(row)
    editor.fields[P.FEEDSTOCK].setText("Straw")
    values, errors = editor.values()
    assert not errors and values[P.LHV] == 727.2727272727273 and values[P.FEEDSTOCK] == "Straw"
    assert editor.fields[P.LHV].text() == "727,2727272727"            # decimal comma
    editor.fields[P.LHV].setText("727.5")                                # a dot is accepted too
    assert editor.values()[0][P.LHV] == 727.5
    editor.fields[P.LHV].setText("1 727,5")
    assert editor.values()[0][P.LHV] == 1727.5


def test_frame_model_blank_values():
    pd = pytest.importorskip("pandas")
    from pos_tool.ui.models import FrameModel
    model = FrameModel(pd.DataFrame({"a": [float("nan"), 1.5], "b": [pd.NaT, "x"]}))
    assert model.data(model.index(0, 0)) == "" and model.data(model.index(0, 1)) == ""
    assert model.data(model.index(1, 0)) == "1,50"


def test_delete_issued_pos_and_tranche_keeps_links_consistent(window, monkeypatch):
    win, db, _ = window
    export = win.export_tab
    export.month.setDate(QDate(2026, 11, 1))
    export.load()
    export.tree.setCurrentItem(export.tree.topLevelItem(0))
    export.lines.item(0, 0).setCheckState(Qt.Checked)
    export.run_transfer()
    state = win.state
    issued = [r for r in state.db.pos.rows if r["PoS_Number"] == "CZ20261201"]
    source = next(r for r in state.db.pos.rows if r.get("Following PoS") == "CZ20261201")

    # an incoming line that was already transferred cannot be deleted
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: warnings.append(a[2])))
    certs = win.certificates_tab
    certs._delete(certs.pos_lines(source))
    assert warnings and "already transferred" in warnings[0]

    # deleting the issued line returns the volume and drops the links
    certs._delete([r for r in state.db.pos.rows if r["PoS_Number"] == "CZ20261201"])   # data reloaded
    saved = Database(db).load()
    assert not any(r["PoS_Number"] == "CZ20261201" for r in saved.pos.rows)
    assert not any(r.get("Following PoS") for r in saved.pos.rows if r["PoS_Number"] == source["PoS_Number"])
    sale = next(t for t in saved.tranches.rows if t["Contract number"] == "S-001" and t["Preliminary"] == "no")
    assert not sale.get("Source") and len(issued) == 2

    # deleting the sales tranche removes the reference from the purchase tranche
    tranches = win.tranches_tab
    row = next(t for t in tranches.sheet.rows if t["Contract number"] == "S-001" and t["Preliminary"] == "no")
    tranches._delete([row])
    saved = Database(db).load()
    purchase = next(t for t in saved.tranches.rows if t["Contract number"] == "B-001")
    assert not purchase.get("Destination")


def test_settings_validate_first_and_keep_all_entities(window, monkeypatch):
    win, _, _ = window
    tab, settings = win.settings_tab, win.state.settings
    settings["entities"] = {f"E{i}": {"name": f"Entity {i}", "pos_number_pattern": f"E{i}{{seq}}"} for i in range(5)}
    tab.load()
    assert len(tab.entity_fields) == 6
    old_output = settings["output_dir"]
    tab.output.setText("changed")
    tab.entity_fields[0][2].setText("no sequence")
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: warnings.append(a[2])))
    assert not tab.save() and warnings
    assert settings["output_dir"] == old_output          # nothing assigned before the check
    tab.entity_fields[0][2].setText("E0{seq}")
    assert tab.save()
    assert len(settings["entities"]) == 5 and settings["output_dir"] == "changed"


def test_tranche_fields_are_choices(window):
    from PySide6.QtWidgets import QComboBox
    from pos_tool.ui.ref_picker import RefPicker, RefsField
    win, db, _ = window
    tab = win.tranches_tab
    row = tab.sheet.rows[0]
    tab.open_editor(row, False)
    assert isinstance(tab.editor.fields["Position"], QComboBox)
    field = tab.editor.fields["Source"]
    assert isinstance(field, RefsField)
    choices = tab.tranche_choices()
    assert all(ref != "B-001#1" for ref, _ in choices) and any(ref.startswith("S-001#") for ref, _ in choices)
    picker = RefPicker("Source tranches", choices, ["X#9"], tab)
    picker.search.setText("s-001 preliminary")
    shown = [picker.list.item(i) for i in range(picker.list.count()) if not picker.list.item(i).isHidden()]
    assert shown and all("S-001" in item.text() for item in shown)
    shown[0].setCheckState(Qt.Checked)
    assert picker.selected()[0] == "X#9" and len(picker.selected()) == 2


def test_pos_list_collapses_when_another_tranche_opens(window):
    win, _, _ = window
    tab = win.tranches_tab
    win.tabs.setCurrentWidget(tab)
    first, second = tab.sheet.rows[:2]
    tab.open_editor(first, False)
    tab.certs_toggle.setChecked(True)
    total = sum(tab.certs_split.sizes())
    tab.certs_split.setSizes([total // 4, total - total // 4])
    tab.certs_split.splitterMoved.emit(total // 4, 1)
    tab.open_editor(first, False)                    # the same tranche again (e.g. after Save): stays open
    assert tab.certs_toggle.isChecked()
    tab.open_editor(second, False)
    QApplication.processEvents()
    assert not tab.certs_toggle.isChecked() and not tab.certs.isVisible()
    tab.certs_toggle.setChecked(True)                # expanded again: the height set before
    assert abs(tab.certs_split.sizes()[1] - (total - total // 4)) <= 2


def test_tables_scroll_by_pixels(window):
    from PySide6.QtWidgets import QAbstractItemView
    win, _, _ = window
    views = [win.certificates_tab.table, win.tranches_tab.certs, win.export_tab.tree, win.export_tab.lines]
    for view in views:
        assert view.verticalScrollMode() == QAbstractItemView.ScrollPerPixel
        assert view.horizontalScrollMode() == QAbstractItemView.ScrollPerPixel


def test_export_checks_whole_pos(window):
    from PySide6.QtCore import Qt
    win, db, _ = window
    tab = win.export_tab
    tab.month.setDate(QDate(2026, 11, 1))
    tab.tree.setCurrentItem(tab.tree.topLevelItem(0))
    assert tab.lines.rowCount() == 2
    tab.lines.item(0, 0).setCheckState(Qt.Checked)             # one line checks the whole PoS
    assert all(tab.lines.item(r, 0).checkState() == Qt.Checked for r in range(2))
    tab.lines.cellWidget(1, TRANSFER_COL).setValue(0.0)                   # nothing from the second line
    assert [s.hhv for s in tab.selections()][1] == 0.0
    tab.issue_date.setDate(QDate(2026, 12, 3))
    tab.run_transfer()
    issued = [r for r in Database(db).load().pos.rows if r["PoS_Number"] == "CZ20261201"]
    assert [r["Quantity HHV"] for r in issued][1] == 0
    # the second line still has volume: the PoS stays in the list with both lines
    tab.tree.setCurrentItem(tab.tree.topLevelItem(0))
    assert tab.lines.rowCount() == 2
    assert not tab.lines.cellWidget(0, TRANSFER_COL).isEnabled()
    tab.lines.item(0, 0).setCheckState(Qt.Unchecked)
    assert tab.lines.item(1, 0).checkState() == Qt.Unchecked


def test_export_batches_are_separate_pos(window):
    from PySide6.QtCore import Qt
    win, _, _ = window
    db = win.state.db
    second = [r for r in db.pos.rows if r["PoS_Number"] == "LV-TEST-001"][1]
    second["Batch"] = 2
    tab = win.export_tab
    tab.month.setDate(QDate(2026, 11, 1))
    tab.load()
    top = tab.tree.topLevelItem(0)
    assert [top.child(i).text(0) for i in range(top.childCount())] == ["LV-TEST-001 (batch 1)", "LV-TEST-001 (batch 2)"]
    tab.tree.setCurrentItem(top)
    assert [tab.lines.item(r, 2).text() for r in range(2)] == ["1", "2"]      # Batch column
    tab.lines.item(0, 0).setCheckState(Qt.Checked)
    assert tab.lines.item(1, 0).checkState() == Qt.Unchecked     # another batch = another PoS


def test_contract_tranche_list_and_update_plan(window):
    win, db, _ = window
    tab = win.contracts_tab
    row = next(r for r in tab.sheet.rows if r["Contract_Number"] == "S-001")
    tab.open_editor(row, False)
    statuses = [tab.tranche_list.table.item(r, 6).text() for r in range(tab.tranche_list.table.rowCount())]
    assert statuses and set(statuses) == {"Preliminary"}
    assert tab.plan.table.rowCount() == len(statuses)
    tab.editor.set_value("Counterparty", "Not saved")
    tab.plan.add_row(datetime(2027, 1, 1), 300, -95)
    tab.update_plan()
    saved = Database(db).load()
    planned = [t for t in saved.tranches.rows if t["Contract number"] == "S-001" and t["Preliminary"] == "yes"]
    assert len(planned) == len(statuses) + 1
    assert tab.tranche_list.table.rowCount() == len(statuses) + 1
    assert tab.editor.values()[0]["Counterparty"] == "Not saved"          # contract fields untouched
    assert next(r for r in saved.contracts.rows if r["Contract_Number"] == "S-001")["Counterparty"] != "Not saved"
    opened = []
    win.tranches_tab.show_record = opened.append
    tab.tranche_list.table.cellDoubleClicked.emit(0, 0)
    assert opened and opened[0]["Contract number"] == "S-001"


def test_edit_pos_line_recalculates_tranche_when_confirmed(window, monkeypatch):
    win, db, _ = window
    tab = win.certificates_tab
    asked = []
    answer = {"value": QMessageBox.No}
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: asked.append(a[2]) or answer["value"]))
    row = next(r for r in tab.sheet.rows if r["PoS_Number"] == "LV-TEST-001" and r["Line"] == 1)
    old = row["Quantity HHV"]
    tab.open_editor(row, False)
    tab.editor.set_value("Quantity HHV", str(old - 100))
    tab.save_current()                                      # No: the tranche stays
    tranche = lambda: next(t for t in Database(db).load().tranches.rows  # noqa: E731
                           if t["Contract number"] == "B-001" and t["Tranche number"] == 1)
    assert asked and "B-001#1" in asked[0] and tranche()["Quantity HHV [MWh]"] == 1000
    answer["value"] = QMessageBox.Yes
    tab.editor.set_value("Quantity HHV", str(old - 50))
    tab.save_current()
    assert tranche()["Quantity HHV [MWh]"] == 950
    asked.clear()
    tab.editor.set_value("Feedstock", "Other")              # nothing that matters for the tranche
    tab.save_current()
    assert not asked


def test_choice_field_drops_extra_value_of_previous_record(window):
    win, _, _ = window
    tab = win.tranches_tab
    rows = [r for r in tab.sheet.rows if r is not None]
    rows[0]["Position"] = "purchase"
    tab.open_editor(rows[0], False)
    combo = tab.editor.fields["Position"]
    assert combo.findText("purchase") >= 0
    tab.open_editor(rows[1], False)
    assert combo.findText("purchase") < 0 and combo.count() == 3


def test_saved_column_filters_follow_header_names(window):
    from pos_tool.ui import layout
    from pos_tool.ui.column_filter import ColumnFilterRow
    win, _, _ = window
    data = layout.capture(win)
    rows = win.findChildren(ColumnFilterRow)
    i = rows.index(win.export_tab.line_filters)
    headers = data["column_filter_headers"][i]
    old = [h for h in headers if h != "Batch"]          # saved before the Batch column existed
    data["column_filter_headers"][i] = old
    data["column_filters"][i] = {str(old.index("Line")): ">1"}
    layout.apply(win, data)
    assert win.export_tab.line_filters.conditions() == {headers.index("Line"): ">1"}


def test_import_tab(window):
    from pathlib import Path
    win, db, _ = window
    tab = win.import_tab
    example = Path(__file__).resolve().parent.parent / "docs" / "examples" / "import_table.csv"
    tab.add_files([str(example)])
    assert tab.table.rowCount() == 2 and tab.import_btn.isEnabled()
    assert tab.table.item(0, 8).text() == "Ready"
    tab.run_import()
    saved = Database(db).load()
    assert sum(1 for r in saved.pos.rows if r["PoS_Number"] == "LV-TEST-002") == 3
    assert tab.table.rowCount() == 0 and "Imported" in tab.messages.text()
    tab.add_files([str(example)])                       # second time: already in the database
    assert not tab.import_btn.isEnabled()


def test_correction_shows_following_pos_month_close_and_change_log(window, monkeypatch):
    from pos_tool import changelog
    win, db, _ = window
    export = win.export_tab
    export.month.setDate(QDate(2026, 11, 1))
    export.tree.setCurrentItem(export.tree.topLevelItem(0))
    export.check_all(True)
    export.issue_date.setDate(QDate(2026, 12, 3))
    export.run_transfer()
    infos = []
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: infos.append(a[2])))
    certs = win.certificates_tab
    row = next(r for r in certs.sheet.rows if r["PoS_Number"] == "LV-TEST-001" and r["Line"] == 1)
    certs.open_editor(row, False)
    certs.editor.set_value("Quantity HHV", str(row["Quantity HHV"] - 100))
    certs.save_current()
    assert infos and "CZ20261201" in infos[-1] and "100,000 MWh more transferred" in infos[-1]
    infos.clear()
    certs.editor.set_value("Feedstock", "Other")
    certs.save_current()
    assert not infos                                   # nothing that matters for the following PoS
    # month close
    tab = win.month_close_tab
    win.tabs.setCurrentWidget(tab)
    tab.month.setDate(QDate(2026, 12, 1))
    tab.run()
    areas = {f.area for f in tab.findings}
    assert {"Over-transferred", "Preliminary", "Invoice"} <= areas
    assert tab.table.rowCount() == len(tab.findings)
    tab.area.setCurrentIndex(tab.area.findData("Over-transferred"))
    assert tab.table.rowCount() == 1 and tab.table.item(0, 2).text() == "LV-TEST-001 line 1"
    opened = []
    win.certificates_tab.show_record = opened.append
    tab.table.cellDoubleClicked.emit(0, 0)
    assert opened and opened[0] is not None and opened[0]["PoS_Number"] == "LV-TEST-001"
    # change log next to the database: export, correction and the feedstock edit
    log = changelog.read(changelog.default_path(db))
    actions = {r[2] for r in log}
    assert {"Export", "Edit PoS"} <= actions
    assert any(r[2] == "Edit PoS" and r[5] == "Feedstock" and r[7] == "Other" for r in log)
    assert win.state.change_log_path() == changelog.default_path(db)
    win.state.settings["change_log"] = False
    assert win.state.change_log_path() is None
