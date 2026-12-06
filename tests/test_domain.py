from datetime import datetime
import os
from pathlib import Path
import re
import time
import zipfile

import openpyxl
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import column_index_from_string
import pytest

from pos_tool import archive, certificate, diagnostics, sqlwriter, xmlwriter
import pos_tool.workbook as workbook
from pos_tool.config import DEFAULT_TEMPLATE, Settings
from pos_tool.domain import analytics, missing, register, transfer
from pos_tool.domain.counterparties import CounterpartyList, Party, check_pos_row
from pos_tool.schema import C, P, T
from pos_tool.sqlwriter import literal, statements
from pos_tool.store import ConflictError, Database
from pos_tool.writers import CellOp, SheetOps

from .fixtures import build

ROOT = Path(__file__).resolve().parent.parent
PRICING = register.Pricing()


@pytest.fixture
def db_path(tmp_path):
    return build(tmp_path / "register.xlsx")


@pytest.fixture
def settings(tmp_path):
    s = Settings({"output_dir": str(tmp_path / "out"),
                  "template_path": str(ROOT / "templates" / "PoS_Template_4.0.xlsx")},
                 path=tmp_path / "settings.json")
    s["entities"]["CEECZ"]["name"] = "Test Trading s.r.o."
    return s


@pytest.fixture
def db(db_path):
    return Database(db_path).load()


@pytest.fixture
def incoming(db, settings):
    """The incoming tranche of November 2026 of the fixture database."""
    return transfer.incoming_tranches(db, datetime(2026, 11, 1), settings)[0]


@pytest.fixture
def parties():
    return CounterpartyList([
        Party("Test Trading s.r.o.", "CEECZ", "Testovaci 1, 100 00 Praha, Czech Republic", "EU-ISCC-Cert-CZ-OWN"),
        Party("Test Customer GmbH", None, "Teststrasse 5, 10115 Berlin", "EU-ISCC-Cert-DE-CUST"),
        Party("Test Producer SIA", None, "Farm road 1, LV-0001 Testville, Latvia", "EU-ISCC-Cert-TEST-0001",
              datetime(2027, 6, 30)),
    ])


def test_load_types(db):
    assert len(db.contracts.rows) == 2
    tranche = db.tranches.rows[0]
    assert tranche[T.VALUE] == pytest.approx(131.56 * 1000)
    assert tranche[T.DELIVERY_MONTH] == datetime(2026, 11, 1)
    assert db.pos.rows[0][P.LINE] == 1
    assert "_col45" in db.pos.headers


def test_unit_price_matches_register_example():
    contract = {"Price_Base": 139.75, "Price_Step": 0.7, "CI_Base": -100.0}
    exact = register.Pricing(ci_decimals=2, slider_decimals=2)
    assert register.unit_price(contract, -88.3, exact) == pytest.approx(131.56)


def test_numbers_have_decimal_comma_and_spaces():
    from pos_tool.util import fmt_number
    assert fmt_number(1234567.891) == "1 234 567,891" and fmt_number(-0.0001, 2) == "0,00"
    assert fmt_number(1000.0, 4, trim=True) == "1 000" and fmt_number(-88.3, 2) == "-88,30"


def test_unit_price_rounds_ci_and_slider():
    contract = {"Price_Base": 139.75, "Price_Step": 0.7, "CI_Base": -100.0}
    # CI -88.26 -> -88.3; slider (-100 + 88.3) x 0.7 = -8.19 -> -8.2; price 131.55
    assert register.unit_price(contract, -88.26, PRICING) == pytest.approx(131.55)
    assert register.Pricing.from_settings(Settings({"pricing": {"ci_decimals": 0}}, path=Path("x"))) == \
        register.Pricing(ci_decimals=0)


def test_preliminary_plan_and_replacement(db):
    sell = register.find_contract(db, "S-001")
    register.save_preliminary_plan(db, "S-001", [
        register.PlanRow(datetime(2026, 11, 1), 300.0, -90.0),
        register.PlanRow(datetime(2026, 12, 1), 400.0, -90.0),
    ], PRICING)
    prelim = register.tranches_of(db, "S-001", preliminary=True)
    assert [r[T.NUMBER] for r in prelim] == [1, 2]
    assert prelim[0][T.UNIT_PRICE] == pytest.approx(150 + (-100 + 90) * 0.7)

    # same volume -> replaced without asking
    row, action = register.insert_real_tranche(db, sell, month=datetime(2026, 11, 1), volume=300.0, ci=-90.0, pricing=PRICING,
                                               decide=lambda *_: pytest.fail("should not ask"))
    assert action == "replaced" and row[T.NUMBER] == 1
    # different volume, user declines -> inserted, preliminary shifted
    row, action = register.insert_real_tranche(db, sell, month=datetime(2026, 12, 1), volume=150.0, ci=-90.0, pricing=PRICING,
                                               decide=lambda *_: False)
    assert action == "inserted" and row[T.NUMBER] == 2
    assert [r[T.NUMBER] for r in register.tranches_of(db, "S-001", preliminary=True)] == [3]


def test_transfer_creates_pos_and_tranche(db_path, db, settings, parties):
    month = datetime(2026, 11, 1)
    incoming = transfer.incoming_tranches(db, month, settings)
    assert len(incoming) == 1 and incoming[0].remaining == pytest.approx(1000)
    lines = incoming[0].lines
    result = transfer.transfer(
        db, settings, parties, source_tranche=incoming[0].tranche,
        selections=[transfer.Selection(lines[0], 500.0), transfer.Selection(lines[1], 200.0)],
        target_contract_number="S-001", issue_date=datetime(2026, 12, 3), decide=lambda *_: True)
    assert result.pos_numbers == ["CZ20261201"]
    assert result.tranche_action == "replaced"
    assert result.tranche[T.QUANTITY] == pytest.approx(700)
    out = result.new_rows
    assert out[0][P.PREVIOUS] == "LV-TEST-001#1" and out[0][P.LHV] == pytest.approx(454.545)
    assert out[0][P.CERTIFICATE] == "EU-ISCC-Cert-CZ-OWN"
    assert out[0][P.RECIPIENT_ADDRESS] == "Teststrasse 5, 10115 Berlin"
    assert lines[0][P.FOLLOWING] == "CZ20261201"

    index = transfer.TransferIndex(db, 1.1)
    assert index.remaining(lines[0]) == pytest.approx(300)
    assert index.remaining(lines[1]) == pytest.approx(0)
    with pytest.raises(transfer.TransferError):
        transfer.transfer(db, settings, parties, source_tranche=incoming[0].tranche,
                          selections=[transfer.Selection(lines[0], 301.0)],
                          target_contract_number="S-001", issue_date=datetime(2026, 12, 3))

    # round trip through the workbook
    db.save()
    again = Database(db_path).load()
    assert len(again.pos.rows) == 4
    assert transfer.next_pos_number(again, "CZ{yyyy}{mm}{seq:02d}", datetime(2026, 12, 5)) == "CZ20261202"
    ws = openpyxl.load_workbook(db_path)["Tranches"]
    assert ws.cell(row=2, column=11).value == "=J2*H2"


def test_conflict_detection(db_path):
    db = Database(db_path).load()
    db.pos.rows[0][P.FEEDSTOCK] = "Mine"
    os.utime(db_path, (time.time() + 5, time.time() + 5))   # file touched, data the same (OneDrive, AutoSave)
    db.save()
    db.pos.rows[0][P.FEEDSTOCK] = "Mine again"
    db.save()                                               # two saves in a row
    other = Database(db_path).load()
    other.pos.rows[1][P.FEEDSTOCK] = "Theirs"
    time.sleep(0.01)
    other.save()
    db.pos.rows[0][P.FEEDSTOCK] = "Third"
    with pytest.raises(ConflictError, match="PoS"):
        db.save()


def test_certificate_fill(db, settings, parties, tmp_path, incoming):
    result = transfer.transfer(
        db, settings, parties, source_tranche=incoming.tranche,
        selections=[transfer.Selection(r, transfer.line_hhv(r, 1.1)) for r in incoming.lines],
        target_contract_number="S-001", issue_date=datetime(2026, 12, 3), decide=lambda *_: True)
    path, warnings = certificate.generate(result.new_rows, settings)
    assert path.exists()
    assert not any("GHG" in w for w in warnings), warnings
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
        assert "xl/ctrlProps/ctrlProp3.xml" in names
        # dispatch address differs from the supplier address -> box stays unchecked
        assert 'checked="Checked"' not in z.read("xl/ctrlProps/ctrlProp3.xml").decode()
        assert "x14:dataValidation" in sheet
    ws = openpyxl.load_workbook(path)["PoS form"]
    assert ws["J4"].value == "CZ20261201"
    assert ws["F43"].value == "Unused feed/fodder from ley"
    assert ws["AG82"].value is True and ws["AF83"].value is True
    assert ws["C18"].value == "EU-ISCC-Cert-CZ-OWN"


def test_counterparty_check(db, parties):
    row = dict(db.pos.rows[0])
    assert check_pos_row(row, parties) == []
    row[P.CERTIFICATE] = "OTHER"
    assert any("Certificate number differs" in i for i in check_pos_row(row, parties))


def test_analytics(db):
    ov = analytics.overview(db, datetime(2026, 1, 1), datetime(2026, 12, 31))
    assert ov.metrics["Incoming volume [MWh]"] == pytest.approx(1000)
    assert ov.metrics["Outgoing volume [MWh]"] == 0
    ov2 = analytics.overview(db, datetime(2026, 1, 1), datetime(2026, 12, 31), include_preliminary=True)
    assert ov2.metrics["Outgoing volume [MWh]"] == pytest.approx(1000)
    pred = analytics.prediction(db, datetime(2026, 11, 1), datetime(2027, 1, 1))
    assert list(pred["Out [MWh]"]) == [500, 500, 0]
    per = analytics.prediction(db, datetime(2026, 11, 1), datetime(2027, 1, 1), per_contract=True)
    assert set(per["Contract"]) == {"B-001", "S-001"}


def test_unlinked_checkbox(tmp_path):
    data = certificate.CertificateData(cells={"J4": "X1"},
                                       checkboxes={certificate.CHECKBOX_SAME_AS_SUPPLIER: True})
    out = certificate.fill_template(ROOT / "templates" / "PoS_Template_4.0.xlsx", tmp_path / "x.xlsx", data)
    with zipfile.ZipFile(out) as z:
        assert 'checked="Checked"' in z.read("xl/ctrlProps/ctrlProp3.xml").decode()
        assert "<x:Checked>1</x:Checked>" in z.read("xl/drawings/vmlDrawing1.vml").decode()


def test_tolerant_loading(tmp_path):
    path = build(tmp_path / "register.xlsx")
    wb = openpyxl.load_workbook(path)
    wb["PoS"].title = "pos "
    wb["Tranches"]["H1"] = "quantity hhv  [MWh]"
    wb["Contracts"].insert_rows(1)  # header moved to row 2
    wb["Contracts"]["A1"] = "Register of contracts"
    wb.save(path)
    db = Database(f'  "{path}" ').load()
    assert db.contracts.header_row == 2 and len(db.contracts.rows) == 2
    assert db.tranches.rows[0][T.QUANTITY] == 1000.0
    db.contracts.rows[0]["Comment"] = "x"
    db.save()
    again = openpyxl.load_workbook(path)
    assert again["Contracts"]["A1"].value == "Register of contracts"
    assert Database(path).load().contracts.rows[0]["Comment"] == "x"


def test_entity_resolution(db, settings, parties):
    sell = register.find_contract(db, "S-001")
    buy = register.find_contract(db, "B-001")
    assert transfer.resolve_entity_code(settings, sell)[0] == "CEECZ"
    sell["Entity"] = "cee-cz"
    assert transfer.resolve_entity_code(settings, sell)[0] == "CEECZ"
    sell["Entity"] = "Test Trading s.r.o."          # entity name instead of code
    assert transfer.resolve_entity_code(settings, sell)[0] == "CEECZ"
    sell["Entity"], buy["Entity"] = None, None      # nothing on contracts -> default entity
    assert transfer.resolve_entity_code(settings, sell, buy)[0] == "CEECZ"
    sell["Entity"] = "XYZ"
    with pytest.raises(transfer.TransferError, match="XYZ"):
        transfer.resolve_entity_code(settings, sell)
    # transfer works with an empty Entity on the target contract
    sell["Entity"] = None
    incoming = transfer.incoming_tranches(db, datetime(2026, 11, 1), settings)[0]
    result = transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                               selections=[transfer.Selection(incoming.lines[0], 100.0)],
                               target_contract_number="S-001", issue_date=datetime(2026, 12, 3),
                               decide=lambda *_: True)
    assert result.pos_numbers == ["CZ20261201"]


def test_tranche_from_pos(db, settings):
    lines = db.pos.rows
    for line in lines:
        line[P.TRANCHE] = None
    db.tranches.rows = [t for t in db.tranches.rows if t[T.CONTRACT] != "B-001"]
    register.save_preliminary_plan(db, "B-001", [register.PlanRow(datetime(2026, 11, 1), 900.0, -90.0),
                                                 register.PlanRow(datetime(2026, 12, 1), 900.0, -90.0)], PRICING)
    asked = []
    groups = transfer.create_tranches_from_pos(db, settings, lines, decide=lambda p, v: asked.append(v) or True)
    assert len(groups) == 1 and asked == [1000.0]
    tranche = groups[0].tranche
    assert tranche[T.NUMBER] == 1 and tranche[T.QUANTITY] == 1000.0 and tranche[T.PRELIMINARY] == "no"
    assert tranche[T.CI] == pytest.approx(-72.84)
    assert tranche[T.SUPPLIER] == "Test Producer SIA" and tranche[T.RECIPIENT] == "Test Trading s.r.o."
    assert tranche[T.UNIT_PRICE] == register.unit_price(register.find_contract(db, "B-001"), -72.84, PRICING)
    assert all(line[P.TRANCHE] == 1 for line in lines)
    assert [t[T.NUMBER] for t in register.tranches_of(db, "B-001", preliminary=True)] == [2]


def test_tranche_from_pos_by_contract_and_month(db, settings):
    lines = db.pos.rows
    for line in lines:
        line[P.TRANCHE] = None
    db.tranches.rows = [t for t in db.tranches.rows if t[T.CONTRACT] != "B-001"]
    lines[0][P.DELIVERY_MONTH] = datetime(2026, 12, 1)   # selected newer month first
    lines[1][P.DELIVERY_MONTH] = datetime(2026, 11, 1)
    groups = transfer.group_lines_for_tranches(db, lines)
    assert [g.month for g in groups] == [datetime(2026, 11, 1), datetime(2026, 12, 1)]
    result = transfer.create_tranches_from_pos(db, settings, lines)
    assert [(g.tranche[T.NUMBER], g.tranche[T.QUANTITY]) for g in result] == [(1, 200.0), (2, 800.0)]
    assert lines[1][P.TRANCHE] == 1 and lines[0][P.TRANCHE] == 2


def test_save_only_changed_and_clear_gaps(db_path):
    wb = openpyxl.load_workbook(db_path)
    ws = wb["PoS"]
    ws.insert_rows(3, 2)        # two blank rows between the PoS lines
    wb.save(db_path)
    db = Database(db_path).load()
    assert db.pos.data_end == 5 and len(db.pos.rows) == 2
    mtime = db_path.stat().st_mtime
    db.save()                   # nothing changed -> file untouched
    assert db_path.stat().st_mtime == mtime
    db.pos.rows.pop()           # delete the last line -> row 5 must be cleared
    db.save()
    assert db.changed_sheets() == []
    again = Database(db_path).load()
    assert len(again.pos.rows) == 1
    assert openpyxl.load_workbook(db_path)["PoS"].cell(row=5, column=1).value is None


def test_readers_agree(db_path):
    fast = Database(db_path).load()
    original = workbook._read_calamine
    workbook._read_calamine = lambda path, names: None
    try:
        slow = Database(db_path).load()
    finally:
        workbook._read_calamine = original
    for name in fast.sheets:
        assert fast.sheets[name].rows == slow.sheets[name].rows, name


# --------------------------------------------------------------- SQL writer
def _fake_ace(path, sql):
    """Execute the writer's SQL subset with openpyxl, the way the ACE provider would."""
    token = re.compile(r"NULL|TRUE|FALSE|#[^#]*#|'(?:[^']|'')*'|-?[0-9.eE+-]+")

    def value(text):
        if text == "NULL":
            return None
        if text in ("TRUE", "FALSE"):
            return text == "TRUE"
        if text.startswith("#"):
            body = text.strip("#")
            return datetime.strptime(body, "%Y-%m-%d %H:%M:%S" if " " in body else "%Y-%m-%d")
        if text.startswith("'"):
            return text[1:-1].replace("''", "'")
        return float(text) if any(c in text for c in ".eE") else int(text)

    wb = openpyxl.load_workbook(path)
    for statement in sql:
        _fake_statement(wb, statement, token, value)
    wb.save(path)


def _fake_statement(wb, statement, token, value):
    m = re.match(r"UPDATE \[(.+)\$([A-Z]+)(\d+):[A-Z]+\d+\] SET (.*)$", statement)
    assert m, statement
    ws, first_col, row = wb[m.group(1)], column_index_from_string(m.group(2)), int(m.group(3))
    for col, lit in re.findall(r"F(\d+)=(" + token.pattern + ")", m.group(4)):
        ws.cell(row=row, column=first_col + int(col) - 1).value = value(lit)


def test_sql_statements_only_changed_cells():
    plan = SheetOps("PoS", 1, 3, 3, 4, [CellOp(2, 1, 7), CellOp(3, 0, "c"), CellOp(3, 2, 9.5, "A3*2"),
                                        CellOp(4, 0, "d"), CellOp(4, 2, 1, "A4*2", fresh=True)])
    assert statements(plan) == ["UPDATE [PoS$B2:B2] SET F1=7", "UPDATE [PoS$A3:A3] SET F1='c'",
                                "UPDATE [PoS$A4:A4] SET F1='d'", "UPDATE [PoS$C4:C4] SET F1=1"]
    assert literal("O'Neil") == "'O''Neil'"
    assert literal(datetime(2026, 3, 1)) == "#2026-03-01 00:00:00#"
    assert literal(float("nan")) == "NULL"


def test_save_with_sql(db_path, monkeypatch):
    executed = []
    monkeypatch.setattr(sqlwriter, "execute", lambda path, sql: (executed.extend(sql), _fake_ace(path, sql)))
    db = Database(db_path).load()
    first = db.pos.rows[0]
    first[P.FOLLOWING] = "CZ20260399"
    db.save(method="sql")
    assert db.save_method == "sql" and executed == ["UPDATE [PoS$AV2:AV2] SET F1='CZ20260399'"]
    # new and deleted rows
    executed.clear()
    new = dict(db.tranches.rows[0]); new[T.NUMBER] = 99
    db.tranches.rows.append(new)
    db.pos.rows.pop()
    db.save(method="sql")
    again = Database(db_path).load()
    assert len(again.pos.rows) == len(db.pos.rows)
    assert again.pos.rows[0][P.FOLLOWING] == "CZ20260399"
    assert any(r[T.NUMBER] == 99 for r in again.tranches.rows)
    assert db.changed_sheets() == []


def test_sql_failure_restores_file_and_falls_back(db_path, monkeypatch):

    def broken(path, sql):
        _fake_ace(path, ["UPDATE [PoS$A2:C2] SET F1='garbage'"])
        raise RuntimeError("Data type mismatch")
    monkeypatch.setattr(sqlwriter, "execute", broken)
    db = Database(db_path).load()
    original_number = db.pos.rows[0][P.NUMBER]
    db.pos.rows[1][P.FOLLOWING] = "X"
    monkeypatch.setattr(Database, "writers", lambda self, method="auto": ["sql", "openpyxl"])
    db.save()
    assert db.save_method == "openpyxl" and "Data type mismatch" in db.save_note
    again = Database(db_path).load()
    assert again.pos.rows[0][P.NUMBER] == original_number and again.pos.rows[1][P.FOLLOWING] == "X"


def test_sql_delete_moves_rows_up(db_path, monkeypatch):
    monkeypatch.setattr(sqlwriter, "execute", lambda path, sql: _fake_ace(path, sql))
    wb = openpyxl.load_workbook(db_path)
    ws = wb["Tranches"]
    assert ws.max_row >= 3
    wb.close()
    db = Database(db_path).load()
    before = [r[T.NUMBER] for r in db.tranches.rows]
    del db.tranches.rows[0]
    db.save(method="sql")
    again = Database(db_path).load()
    assert [r[T.NUMBER] for r in again.tranches.rows] == before[1:]
    ws = openpyxl.load_workbook(db_path)["Tranches"]
    last = len(before) + 1          # header in row 1
    assert all(ws.cell(row=last, column=c).value is None for c in range(1, ws.max_column + 1))
    assert again.tranches.row_numbers == list(range(2, last))


def test_transfer_asks_for_missing_information(db, settings):
    sell = register.find_contract(db, "S-001")
    sell["Entity"] = "Unknown s.r.o."              # entity not in Settings
    settings["entities"]["CEECZ"]["pos_number_pattern"] = ""
    incoming = transfer.incoming_tranches(db, datetime(2026, 11, 1), settings)[0]
    for line in incoming.lines:
        line[P.FEEDSTOCK] = None
    asked = []

    def ask(title, questions):
        asked.append((title, [q.key for q in questions]))
        answers = {q.key: q.default for q in questions}
        if title == "Missing information":
            answers[P.FEEDSTOCK] = "Manure"
            answers[P.RECIPIENT_ADDRESS] = "Somewhere 1"
            return answers, {P.RECIPIENT_ADDRESS}
        return answers, {"pattern"} if "pattern" in answers else set()

    result = transfer.transfer(
        db, settings, CounterpartyList(), source_tranche=incoming.tranche,
        selections=[transfer.Selection(incoming.lines[0], 100.0)],
        target_contract_number="S-001", issue_date=datetime(2026, 12, 3), decide=lambda *_: True, ask=ask)
    assert [t for t, _ in asked] == ["Own entity", "PoS number", "Missing information"]
    assert P.CERTIFICATE in asked[2][1] and P.FEEDSTOCK in asked[2][1]
    assert result.pos_numbers == ["CZ20261201"]
    row = result.new_rows[0]
    assert row[P.FEEDSTOCK] == "Manure" and row[P.RECIPIENT_ADDRESS] == "Somewhere 1"
    assert row[P.CERTIFICATE] is None and any("certificate number" in w for w in result.warnings)
    assert incoming.lines[0][P.FEEDSTOCK] is None                  # incoming line unchanged
    assert not settings["entities"]["CEECZ"].get("pos_number_pattern")   # "Remember": only after saving
    assert transfer.apply_remembered(settings, result)
    assert settings["entities"]["CEECZ"]["pos_number_pattern"] == "CZ{yyyy}{mm}{seq:02d}"
    assert settings["counterparty_info"][row[P.RECIPIENT]]["address"] == "Somewhere 1"
    # cancelling changes nothing
    before = len(db.pos.rows)
    with pytest.raises(missing.Cancelled):
        transfer.transfer(db, settings, CounterpartyList(), source_tranche=incoming.tranche,
                          selections=[transfer.Selection(incoming.lines[1], 10.0)],
                          target_contract_number="S-001", issue_date=datetime(2026, 12, 3),
                          ask=lambda *_: None)
    assert len(db.pos.rows) == before


def test_transfer_accepts_rounded_full_volume(db, settings, parties, incoming):
    line = incoming.lines[0]
    line[P.HHV] = 497.0299996                      # stored with more decimals than shown
    result = transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                               selections=[transfer.Selection(line, 497.030)],
                               target_contract_number="S-001", issue_date=datetime(2026, 12, 3),
                               decide=lambda *_: True)
    assert result.new_rows[0][P.HHV] == pytest.approx(497.03)
    assert transfer.TransferIndex(db, 1.1).remaining(line) == pytest.approx(0, abs=1e-9)


def test_diagnostics_does_not_touch_database(db_path, settings):
    settings["database_path"] = str(db_path)
    before = db_path.read_bytes()
    report = diagnostics.run(settings)
    assert "Save 'openpyxl': OK" in report and "data OK" in report and "Certificate (xlsx): OK" in report
    assert db_path.read_bytes() == before


def test_find_certificate_documents(tmp_path):
    root = tmp_path / "archive"
    (root / "2025" / "11").mkdir(parents=True)
    (root / "2026" / "2026-11").mkdir(parents=True)
    (root / "12").mkdir(parents=True)
    (root / "2025" / "11" / "PoS LV-TEST-001.pdf").write_text("old year")
    (root / "2026" / "2026-11" / "LV_TEST_001.pdf").write_text("x")
    (root / "2026" / "2026-11" / "LV-TEST-001 scan.jpg").write_text("x")
    (root / "12" / "CZ2026129.pdf").write_text("x")
    (root / "12" / "other.pdf").write_text("x")
    line = {P.NUMBER: "LV-TEST-001", P.ISSUANCE: datetime(2026, 11, 26), P.DELIVERY_MONTH: datetime(2026, 11, 1)}
    found = archive.find_documents(root, [line])
    assert [p.name for p in found] == ["LV_TEST_001.pdf", "LV-TEST-001 scan.jpg"]   # 2025 folder not used
    current = {P.NUMBER: "CZ2026129", P.ISSUANCE: datetime(2026, 12, 4)}
    assert [p.name for p in archive.find_documents(root, [current])] == ["CZ2026129.pdf"]
    elsewhere = {P.NUMBER: "LV-TEST-001", P.ISSUANCE: datetime(2025, 11, 2)}
    assert [p.name for p in archive.find_documents(root, [elsewhere])] == ["PoS LV-TEST-001.pdf"]
    assert archive.find_documents(root, [{P.NUMBER: "NOPE", P.ISSUANCE: datetime(2026, 11, 1)}]) == []
    assert archive._is_month_folder("listopad", 11) and archive._is_month_folder("11_2026", 11, 2026)
    assert not archive._is_month_folder("2025-11", 11, 2026)


def test_transfer_links_tranches_and_adds_to_existing(db_path, db, settings, parties, incoming):
    lines = incoming.lines
    first = transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                              selections=[transfer.Selection(lines[0], 300.0)],
                              target_contract_number="S-001", issue_date=datetime(2026, 12, 3),
                              decide=lambda *_: True)
    sale = first.tranche
    assert sale[T.POSITION] == "Sell" and sale[T.SOURCE] == "B-001#1"
    assert incoming.tranche[T.DESTINATION] == f"S-001#{sale[T.NUMBER]}"
    count = len(db.tranches.rows)
    # add more certificates to the same sales tranche
    second = transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                               selections=[transfer.Selection(lines[1], 100.0)],
                               target_contract_number="S-001", issue_date=datetime(2026, 12, 4),
                               decide=lambda *_: True, target_tranche=sale)
    assert second.tranche is sale and second.tranche_action == "extended"
    assert len(db.tranches.rows) == count
    assert sale[T.QUANTITY] == pytest.approx(400)
    assert sale[T.VALUE] == pytest.approx(round(sale[T.QUANTITY] * sale[T.UNIT_PRICE], 2))
    assert sale[T.SOURCE] == "B-001#1"                    # same source only once
    assert all(r[P.TRANCHE] == sale[T.NUMBER] for r in second.new_rows)
    assert len(second.new_rows) == 2                      # the whole PoS, the other line with 0
    assert len(register.pos_lines_of_tranche(db, "S-001", sale[T.NUMBER])) == \
        len(first.new_rows) + len(second.new_rows)
    # preliminary tranche cannot be a target
    prelim = register.tranches_of(db, "S-001", preliminary=True)
    if prelim:
        with pytest.raises(transfer.TransferError):
            transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                              selections=[transfer.Selection(lines[0], 1.0)], target_contract_number="S-001",
                              issue_date=datetime(2026, 12, 4), target_tranche=prelim[0])
    # round trip and rename of the contract
    db.save()
    again = Database(db_path).load()
    assert register.find_tranche(again, "B-001", 1)[T.DESTINATION] == f"S-001#{sale[T.NUMBER]}"
    assert register.rename_contract_refs(again, "S-001", "S-001A") == 1
    assert register.find_tranche(again, "B-001", 1)[T.DESTINATION] == f"S-001A#{sale[T.NUMBER]}"


def test_template_falls_back_to_bundled(tmp_path):
    s = Settings({"template_path": str(tmp_path / "old folder" / "PoS_Template_4.0.xlsx")}, path=tmp_path / "s.json")
    assert s.template() == DEFAULT_TEMPLATE and DEFAULT_TEMPLATE.is_file()
    own = tmp_path / "mine.xlsx"
    own.write_bytes(DEFAULT_TEMPLATE.read_bytes())
    s["template_path"] = str(own)
    assert s.template() == own


def test_remove_certificates_from_sales_tranche(db, settings, parties, incoming):
    lines = incoming.lines
    result = transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                               selections=[transfer.Selection(lines[0], 300.0), transfer.Selection(lines[1], 100.0)],
                               target_contract_number="S-001", issue_date=datetime(2026, 12, 3),
                               decide=lambda *_: True)
    sale = result.tranche
    assert sale[T.QUANTITY] == pytest.approx(400)
    out = result.new_rows
    ci_before = sale[T.CI]
    sn_before = out[1][P.SN]
    # one line of a two-line PoS: the line stays with zero quantity, the PoS is not split
    removed = transfer.remove_from_tranche(db, settings, sale, [out[1]])
    assert removed.removed == 0 and removed.zeroed == 1 and removed.volume == pytest.approx(100)
    assert any(r is out[1] for r in db.pos.rows) and out[1][P.HHV] == 0 and out[1][P.SN] == sn_before
    assert sale[T.QUANTITY] == pytest.approx(300) and sale[T.CI] == ci_before
    assert sale[T.VALUE] == pytest.approx(round(300 * sale[T.UNIT_PRICE], 2))
    assert lines[1][P.FOLLOWING] == "CZ20261201" and lines[0][P.FOLLOWING] == "CZ20261201"
    index = transfer.TransferIndex(db, 1.1)
    assert index.remaining(lines[1]) == pytest.approx(200) and index.remaining(lines[0]) == pytest.approx(500)
    assert sale[T.SOURCE] == "B-001#1"
    # the last line with quantity: the PoS ends as a whole (the zero line goes too)
    removed = transfer.remove_from_tranche(db, settings, sale, [out[0]])
    assert removed.empty and removed.pos_numbers == ["CZ20261201"] and removed.removed == 2
    assert not lines[0][P.FOLLOWING] and not lines[1][P.FOLLOWING]
    assert not sale[T.SOURCE] and not incoming.tranche[T.DESTINATION]
    assert transfer.TransferIndex(db, 1.1).remaining(lines[0]) == pytest.approx(800)
    # purchase tranche: whole PoS only, and not when transferred
    with pytest.raises(transfer.TransferError, match="cannot be split"):
        transfer.remove_from_tranche(db, settings, incoming.tranche, [lines[1]])
    transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                      selections=[transfer.Selection(lines[0], 10.0)], target_contract_number="S-001",
                      issue_date=datetime(2026, 12, 3), decide=lambda *_: True)
    with pytest.raises(transfer.TransferError, match="already transferred"):
        transfer.remove_from_tranche(db, settings, incoming.tranche, [lines[0], lines[1]])


def test_remove_whole_purchase_pos(db, settings, incoming):
    done = transfer.remove_from_tranche(db, settings, incoming.tranche, list(incoming.lines))
    assert done.removed == len(incoming.lines) and done.empty
    assert all(r[P.TRANCHE] is None for r in incoming.lines)


def test_rename_tranche_moves_pos_lines(db):
    lines = register.pos_lines_of_tranche(db, "B-001", 1)
    assert lines
    for t in db.tranches.rows:
        if t.get(T.CONTRACT) == "S-001":
            t[T.SOURCE] = "B-001#1;B-002#1"
    moved = register.rename_tranche(db, "B-001", 1, "B-001", 5)
    assert moved == len(lines) and register.pos_lines_of_tranche(db, "B-001", 5) == lines
    assert not register.pos_lines_of_tranche(db, "B-001", 1)
    assert any(t.get(T.SOURCE) == "B-001#5;B-002#1" for t in db.tranches.rows)
    assert register.rename_contract_pos(db, "B-001", "B-009") == len(lines)
    assert register.pos_lines_of_tranche(db, "B-009", 5) == lines


def test_change_line_quantities(db, settings, parties, incoming):
    lines = incoming.lines
    result = transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                               selections=[transfer.Selection(lines[0], 300.0), transfer.Selection(lines[1], 100.0)],
                               target_contract_number="S-001", issue_date=datetime(2026, 12, 3),
                               decide=lambda *_: True)
    sale, out = result.tranche, result.new_rows
    sn = out[0][P.SN]
    # return part of line 1, take more for line 2
    transfer.set_line_quantities(db, settings, sale, [transfer.QuantityChange(out[0], 250.0),
                                                      transfer.QuantityChange(out[1], 150.0)])
    assert out[0][P.HHV] == 250 and out[1][P.HHV] == 150 and out[0][P.SN] == sn
    assert out[0][P.LHV] == pytest.approx(250 / (out[0].get(P.COEFFICIENT) or 1.1), abs=1e-3)
    assert sale[T.QUANTITY] == pytest.approx(400)
    index = transfer.TransferIndex(db, 1.1)
    assert index.remaining(lines[0]) == pytest.approx(550) and index.remaining(lines[1]) == pytest.approx(50)
    with pytest.raises(transfer.TransferError, match="free in the source"):
        transfer.set_line_quantities(db, settings, sale, [transfer.QuantityChange(out[1], 300.0)])
    # all lines to zero: the PoS ends
    done = transfer.set_line_quantities(db, settings, sale, [transfer.QuantityChange(out[0], 0),
                                                             transfer.QuantityChange(out[1], 0)])
    assert done.pos_numbers == ["CZ20261201"] and done.empty and sale[T.QUANTITY] == pytest.approx(0)


def test_contract_valid():
    c = {C.START: datetime(2026, 1, 1, 6), C.END: datetime(2027, 1, 1, 6)}
    assert register.contract_valid(c, datetime(2026, 1, 1)) and register.contract_valid(c, datetime(2026, 12, 1))
    assert not register.contract_valid(c, datetime(2027, 1, 1)) and not register.contract_valid(c, datetime(2025, 12, 1))
    assert register.contract_valid({C.END: datetime(2026, 3, 31)}, datetime(2026, 3, 1))
    assert not register.contract_valid({C.END: datetime(2026, 4, 1)}, datetime(2026, 4, 1))
    assert register.contract_valid({}, datetime(2030, 1, 1))


def test_counterparty_list_from_xlsx(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Name", "Code", "Address", "Cert", "Valid"])
    ws.append(["Alpha s.r.o.", "ALP", "Street 1", "EU-ISCC-1", datetime(2027, 1, 31)])
    wb.save(tmp_path / "cp.xlsx")
    parties = CounterpartyList.load({"path": str(tmp_path / "cp.xlsx"), "header_row": 1,
                                     "columns": {"name": "Name", "code": "Code", "address": "Address",
                                                 "certificate": "Cert", "valid_to": "Valid"}})
    party = parties.find("alp")
    assert party is not None and party.certificate == "EU-ISCC-1" and party.address == "Street 1"


# ---------------------------------------------------------------- XML writer (.xlsx)
def _styled_copy(db_path, tmp_path):
    """The fixture with styles, an auto filter, a date format, an extra sheet and a calc chain."""
    wb = openpyxl.load_workbook(db_path)
    ws = wb["PoS"]
    for col in range(1, ws.max_column + 1):
        ws.cell(row=2, column=col).fill = PatternFill("solid", fgColor="FFFF00")
        ws.cell(row=3, column=col).fill = PatternFill("solid", fgColor="FFFF00")
    ws.auto_filter.ref = f"A1:{openpyxl.utils.get_column_letter(ws.max_column)}3"
    wb["Tranches"]["A1"].font = Font(bold=True)
    wb.create_sheet("Notes")["B2"] = "keep me"
    path = tmp_path / "styled.xlsx"
    wb.save(path)
    return path


def test_xml_writer_used_and_keeps_workbook(db_path, settings, parties, tmp_path):
    path = _styled_copy(db_path, tmp_path)
    before = {i.filename: zipfile.ZipFile(path).read(i.filename) for i in zipfile.ZipFile(path).infolist()}
    db = Database(path).load()
    incoming = transfer.incoming_tranches(db, datetime(2026, 11, 1), settings)[0]
    transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                      selections=[transfer.Selection(incoming.lines[0], 300.0)],
                      target_contract_number="S-001", issue_date=datetime(2026, 12, 3), decide=lambda *_: True)
    db.save()
    assert db.save_method == "xml" and not db.save_note
    after = zipfile.ZipFile(path)
    # untouched parts are byte-identical
    for name in ("xl/styles.xml", "xl/worksheets/sheet4.xml", "xl/worksheets/sheet5.xml", "xl/sharedStrings.xml"):
        if name in before:
            assert after.read(name) == before[name], name
    again = Database(path).load()
    assert len(again.pos.rows) == 4 and len(again.tranches.rows) == len(db.tranches.rows)
    new_line = again.pos.rows[-2]
    assert new_line[P.HHV] == 300 and isinstance(new_line[P.ISSUANCE], datetime)
    wb = openpyxl.load_workbook(path)
    ws = wb["PoS"]
    assert ws.cell(row=4, column=1).fill.fgColor.rgb.endswith("FFFF00")      # style of the row above
    assert ws.auto_filter.ref.endswith("5")                                    # filter grows
    assert wb["Notes"]["B2"].value == "keep me" and wb["Tranches"]["A1"].font.bold
    tranches = wb["Tranches"]
    last = tranches.max_row
    assert str(tranches.cell(row=last, column=11).value).upper() == f"=J{last}*H{last}"
    assert openpyxl.load_workbook(path, data_only=True)["Tranches"].cell(row=last, column=11).value \
        == pytest.approx(again.tranches.rows[-1][T.QUANTITY] * again.tranches.rows[-1][T.UNIT_PRICE])


def test_xml_writer_delete_rows_and_reload(db_path, db):
    db.pos.rows.pop(0)
    db.tranches.rows.pop(1)
    db.save()
    assert db.save_method == "xml"
    again = Database(db_path).load()
    assert len(again.pos.rows) == 1 and again.pos.rows[0][P.LINE] == 2
    assert [t[T.ID] for t in again.tranches.rows] == [1, 3]
    wb = openpyxl.load_workbook(db_path)
    assert wb["PoS"].cell(row=3, column=1).value is None
    # second save in the same session (positions refreshed after the first one)
    again.pos.rows[0][P.FOLLOWING] = "X1"
    again.save()
    assert Database(db_path).load().pos.rows[0][P.FOLLOWING] == "X1"


def test_xml_writer_falls_back_when_open_in_excel(db_path, db):
    lock = db_path.with_name("~$" + db_path.name)
    lock.write_text("x")
    try:
        db.pos.rows[0][P.FOLLOWING] = "Y"
        db.save()
        assert db.save_method == "openpyxl" and "open in Excel" in db.save_note
    finally:
        lock.unlink()


def test_xml_writer_refuses_shared_formula_master(db_path, tmp_path):
    # H2 (Quantity) holds a shared formula used by H3: rewriting only row 2 would break H3
    src = zipfile.ZipFile(db_path)
    sheet_name = "xl/worksheets/sheet2.xml"
    data = src.read(sheet_name).decode()
    data = re.sub(r'<c r="H2"([^>]*?)(?: t="n")?><v>[^<]*</v></c>', r'<c r="H2"\1><f t="shared" ref="H2:H3" si="5">1000+0*A2</f><v>1000</v></c>', data)
    data = re.sub(r'<c r="H3"([^>]*?)(?: t="n")?><v>[^<]*</v></c>', r'<c r="H3"\1><f t="shared" si="5"/><v>500</v></c>', data)
    assert 'si="5"' in data
    out = tmp_path / "shared.xlsx"
    with zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            dst.writestr(info.filename, data if info.filename == sheet_name else src.read(info.filename))
    db = Database(out).load()
    db.tranches.rows[0][T.QUANTITY] = 900.0
    with pytest.raises(xmlwriter.XmlWriterError):
        db._run_writer("xml", [db.tranches.changes()])
    # another cell of the row: H2 is not written, the xml writer is used
    db = Database(out).load()
    db.tranches.rows[0][T.SUPPLIER] = "Changed"
    db.save()
    assert db.save_method == "xml"
    # a shared formula in the Value column (filled down in Excel) does not block saving
    data2 = src.read(sheet_name).decode()
    data2 = re.sub(r'<c r="K2"([^>]*)><f>([^<]*)</f>', r'<c r="K2"\1><f t="shared" ref="K2:K4" si="0">\2</f>', data2)
    data2 = re.sub(r'<c r="K3"([^>]*)><f>[^<]*</f>', r'<c r="K3"\1><f t="shared" si="0"/>', data2)
    assert 'si="0"' in data2
    out2 = tmp_path / "shared2.xlsx"
    with zipfile.ZipFile(out2, "w") as dst:
        for info in src.infolist():
            dst.writestr(info.filename, data2 if info.filename == sheet_name else src.read(info.filename))
    db2 = Database(out2).load()
    db2.tranches.rows[0][T.QUANTITY] = 900.0
    db2.save()
    assert db2.save_method == "xml"
    ws = openpyxl.load_workbook(out2)["Tranches"]
    assert str(ws["K2"].value).upper() == "=J2*H2"


def test_xml_writer_on_excel_style_sheet(db_path, settings, parties, tmp_path):
    """Sheet XML the way Excel writes it: shared strings, spans, x14ac attributes, mc:Ignorable."""
    src = zipfile.ZipFile(db_path)
    name = "xl/worksheets/sheet3.xml"            # PoS
    data = src.read(name).decode()
    data = data.replace('<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
                        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
                        'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
                        'mc:Ignorable="x14ac" xmlns:x14ac="http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac">')
    assert 'mc:Ignorable' in data
    data = re.sub(r'<row r="(\d+)"', r'<row r="\1" spans="1:60" x14ac:dyDescent="0.25"', data)
    # first header cell as a shared string
    strings = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
               '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="1" uniqueCount="1">'
               '<si><t>PoS_Number</t></si></sst>')
    data = data.replace('<c r="A1" t="inlineStr"><is><t>PoS_Number</t></is></c>', '<c r="A1" t="s"><v>0</v></c>')
    assert '<c r="A1" t="s">' in data
    out = tmp_path / "excel_like.xlsx"
    names = src.namelist()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in names:
            content = src.read(item)
            if item == name:
                content = data.encode()
            elif item == "[Content_Types].xml" and "sharedStrings" not in content.decode():
                content = content.replace(b"</Types>", b'<Override PartName="/xl/sharedStrings.xml" '
                                          b'ContentType="application/vnd.openxmlformats-officedocument.'
                                          b'spreadsheetml.sharedStrings+xml"/></Types>')
            elif item == "xl/_rels/workbook.xml.rels" and b"sharedStrings" not in content:
                content = content.replace(b"</Relationships>", b'<Relationship Id="rIdSS" Type="http://schemas.'
                                          b'openxmlformats.org/officeDocument/2006/relationships/sharedStrings" '
                                          b'Target="sharedStrings.xml"/></Relationships>')
            dst.writestr(item, content)
        if "xl/sharedStrings.xml" not in names:
            dst.writestr("xl/sharedStrings.xml", strings)
    db = Database(out).load()
    incoming = transfer.incoming_tranches(db, datetime(2026, 11, 1), settings)[0]
    transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                      selections=[transfer.Selection(incoming.lines[1], 50.0)],
                      target_contract_number="S-001", issue_date=datetime(2026, 12, 3), decide=lambda *_: True)
    db.save()
    assert db.save_method == "xml"
    xml = zipfile.ZipFile(out).read(name).decode()
    assert xml.count("xmlns:x14ac") == 1 and 'x14ac:dyDescent' in xml and "<wrap" not in xml
    wb = openpyxl.load_workbook(out)                      # parses cleanly
    assert wb["PoS"]["A1"].value == "PoS_Number" and wb["PoS"].max_row == 5
    assert Database(out).load().pos.rows[-1][P.HHV] == 50


def test_preliminary_plan_updated_in_place(db):
    before = register.tranches_of(db, "S-001", preliminary=True)
    first, second = before
    first[T.INVOICE] = "INV-1"
    ids = [t[T.ID] for t in before]
    rows = register.save_preliminary_plan(db, "S-001", [
        register.PlanRow(datetime(2026, 12, 1), 600.0, None),        # December: the second tranche
        register.PlanRow(datetime(2027, 1, 1), 100.0, -95.0)], PRICING)       # new month: reuses the first one
    assert [t[T.ID] for t in rows] == [ids[1], ids[0]]
    assert rows[0][T.NUMBER] == 1 and rows[0][T.QUANTITY] == 600.0 and rows[0][T.CI] is None
    assert rows[0][T.UNIT_PRICE] == 150.0                             # no CI: base price, not CI 0
    assert rows[1][T.NUMBER] == 2 and rows[1][T.INVOICE] == "INV-1"
    rows = register.save_preliminary_plan(db, "S-001", [register.PlanRow(datetime(2026, 12, 1), 600.0, None)], PRICING)
    assert len(register.tranches_of(db, "S-001", preliminary=True)) == 1 and rows[0][T.ID] == ids[1]


def test_previous_pos_refs_are_compared_loosely(db, settings, parties, incoming):
    result = transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                               selections=[transfer.Selection(incoming.lines[0], 300.0)],
                               target_contract_number="S-001", issue_date=datetime(2026, 12, 3),
                               decide=lambda *_: True)
    result.new_rows[0][P.PREVIOUS] = " lv-test-001#1"
    assert transfer.TransferIndex(db, 1.1).remaining(incoming.lines[0]) == pytest.approx(500)


def test_quantities_checked_before_any_change(db, settings, parties, incoming):
    source = incoming.lines[0]                                         # 800 MWh
    result = transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                               selections=[transfer.Selection(source, 700.0)],
                               target_contract_number="S-001", issue_date=datetime(2026, 12, 3),
                               decide=lambda *_: True)
    first = result.new_rows[0]
    second = transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                               selections=[transfer.Selection(source, 100.0)],
                               target_contract_number="S-001", issue_date=datetime(2026, 12, 3),
                               target_tranche=result.tranche).new_rows[0]
    # +50 on one line and -50 on the other line of the same source: allowed in any order
    transfer.set_line_quantities(db, settings, result.tranche, [
        transfer.QuantityChange(first, 750.0), transfer.QuantityChange(second, 50.0)])
    assert first[P.HHV] == 750 and second[P.HHV] == 50
    # too much: nothing changes
    with pytest.raises(transfer.TransferError, match="free"):
        transfer.set_line_quantities(db, settings, result.tranche, [
            transfer.QuantityChange(second, 40.0), transfer.QuantityChange(first, 900.0)])
    assert first[P.HHV] == 750 and second[P.HHV] == 50


def test_pos_number_pattern_checked_before_changes(db_path, settings, parties):
    assert transfer.pattern_error("CZ{yyyy}{mm}{seq:02d}") is None
    assert "must contain" in transfer.pattern_error("CZ{yyyy}")
    assert "cannot be used" in transfer.pattern_error("CZ{YYYY}{seq}")
    settings["entities"]["CEECZ"]["pos_number_pattern"] = "CZ{dd}{seq}"
    db = Database(db_path).load()
    incoming = transfer.incoming_tranches(db, datetime(2026, 11, 1), settings)[0]
    tranches = len(db.tranches.rows)
    with pytest.raises(transfer.TransferError, match="cannot be used"):
        transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                          selections=[transfer.Selection(incoming.lines[0], 10.0)],
                          target_contract_number="S-001", issue_date=datetime(2026, 12, 3),
                          decide=lambda *_: True)
    assert len(db.tranches.rows) == tranches and not incoming.lines[0][P.FOLLOWING]


def test_analytics_with_empty_tranches(db):
    db.tranches.rows = []
    result = analytics.overview(db, datetime(2026, 1, 1), datetime(2026, 12, 1))
    assert result.metrics["Tranches in"] == 0
    assert analytics.prediction(db, datetime(2026, 1, 1), datetime(2026, 12, 1), include_real=False) is not None


def test_tranche_from_pos_links_sources(db, settings, incoming):
    source = incoming.lines[0]
    out = []
    for i, previous in enumerate([transfer.line_ref(source), source[P.NUMBER]], start=1):   # line ref / PoS number
        row = dict(source)
        row.update({P.NUMBER: "CZOUT1", P.LINE: i, P.CONTRACT: "S-001", P.TRANCHE: None, P.PREVIOUS: previous,
                    P.FOLLOWING: None})
        db.pos.rows.append(row)
        out.append(row)
    group = transfer.create_tranches_from_pos(db, settings, out)[0]
    ref = register.tranche_ref(incoming.tranche)
    assert group.tranche[T.SOURCE] == ref and group.linked == [ref]
    assert register.tranche_ref(group.tranche) in incoming.tranche[T.DESTINATION]


def test_sync_links_both_sides(db):
    sale = dict(db.tranches.rows[0], **{T.CONTRACT: "S-001", T.NUMBER: 7, T.SOURCE: None, T.DESTINATION: None})
    db.tranches.rows.append(sale)
    purchase = db.tranches.rows[0]
    purchase[T.DESTINATION] = None
    register.sync_links(db, "S-001#7", T.SOURCE, None, register.tranche_ref(purchase))
    assert purchase[T.DESTINATION] == "S-001#7"
    register.sync_links(db, "S-001#7", T.SOURCE, register.tranche_ref(purchase), None)
    assert not purchase[T.DESTINATION]


def test_transfer_moves_all_lines_of_a_pos(db, settings, parties, incoming):
    lines = incoming.lines
    result = transfer.transfer(
        db, settings, parties, source_tranche=incoming.tranche,
        selections=[transfer.Selection(lines[1], 0.0), transfer.Selection(lines[0], 500.0)],
        target_contract_number="S-001", issue_date=datetime(2026, 12, 3), decide=lambda *_: True)
    out = result.new_rows
    assert [r[P.LINE] for r in out] == [1, 2]
    assert [r[P.HHV] for r in out] == [500.0, 0.0]
    assert out[1][P.PREVIOUS] == "LV-TEST-001#2"
    assert result.tranche[T.QUANTITY] == pytest.approx(500)
    index = transfer.TransferIndex(db, 1.1)
    assert index.remaining(lines[1]) == pytest.approx(transfer.line_hhv(lines[1], 1.1))

    # a line left out is added with 0; volume 0 everywhere is refused
    lines_left = [transfer.Selection(lines[0], 100.0)]
    assert len(transfer.whole_pos(index, lines_left)) == 2
    with pytest.raises(transfer.TransferError):
        transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                          selections=[transfer.Selection(lines[0], 0.0)],
                          target_contract_number="S-001", issue_date=datetime(2026, 12, 3))


def test_batches_are_separate_pos(db, settings, parties, incoming):
    """One supplier document (one PoS number) with two PoS told apart by Batch."""
    lines = incoming.lines
    lines[1][P.BATCH], lines[1][P.LINE] = 2, 1
    assert transfer.pos_key(lines[0]) != transfer.pos_key(lines[1])
    assert transfer.line_ref(lines[1]) == "LV-TEST-001#B2#1"
    assert incoming.certificate_count == 2
    # one batch only: the other batch is not added
    first = transfer.transfer(
        db, settings, parties, source_tranche=incoming.tranche, selections=[transfer.Selection(lines[0], 100.0)],
        target_contract_number="S-001", issue_date=datetime(2026, 12, 3), decide=lambda *_: True)
    assert len(first.new_rows) == 1 and first.new_rows[0][P.BATCH] == 1
    # both batches: one outgoing PoS per batch, batch 1 each
    second = transfer.transfer(
        db, settings, parties, source_tranche=incoming.tranche,
        selections=[transfer.Selection(lines[0], 100.0), transfer.Selection(lines[1], 50.0)],
        target_contract_number="S-001", issue_date=datetime(2026, 12, 4), decide=lambda *_: True,
        target_tranche=first.tranche)
    assert len(second.pos_numbers) == 2 and all(r[P.BATCH] == 1 and r[P.LINE] == 1 for r in second.new_rows)
    assert [r[P.PREVIOUS] for r in second.new_rows] == ["LV-TEST-001#1", "LV-TEST-001#B2#1"]
    index = transfer.TransferIndex(db, 1.1)
    assert index.transferred(lines[1]) == pytest.approx(50)
    assert index.transferred(lines[0]) == pytest.approx(200)


def test_tolerance_in_mwh_and_percent(db):
    tol = register.Tolerance(mwh=1.0, percent=2.0)
    assert tol.matches(500, 509.9) and not tol.matches(500, 511)          # 2 % of 500 = 10 MWh
    assert tol.matches(20, 20.9) and not tol.matches(20, 21.5)            # 1 MWh is larger than 2 % of 20
    assert not register.Tolerance(0, 0).matches(500, 500.1)
    contract = register.find_contract(db, "S-001")
    asked = []
    row, action = register.insert_real_tranche(
        db, contract, month=datetime(2026, 11, 1), volume=495.0, ci=-90.0, pricing=register.Pricing(),
        decide=lambda *a: asked.append(a) or False, tolerance=register.Tolerance(0.001, 1.0))
    assert action == "replaced" and not asked
    row, action = register.insert_real_tranche(
        db, contract, month=datetime(2026, 12, 1), volume=400.0, ci=-90.0, pricing=register.Pricing(),
        decide=lambda *a: asked.append(a) or False, tolerance=register.Tolerance(0.001, 1.0))
    assert action == "inserted" and len(asked) == 1


def test_find_invoices_and_contracts(tmp_path):
    root = tmp_path / "archive"
    (root / "2026" / "11").mkdir(parents=True)
    (root / "2026" / "11" / "Invoice FV-2026-015.pdf").write_text("x")
    (root / "2026" / "11" / "LV-TEST-001.pdf").write_text("x")
    (root / "FV-2026-016.pdf").write_text("x")
    tranche = {T.INVOICE: "FV 2026 015; FV-2026-016", T.DELIVERY_MONTH: datetime(2026, 11, 1)}
    line = {P.NUMBER: "LV-TEST-001", P.DELIVERY_MONTH: datetime(2026, 11, 1)}
    assert [p.name for p in archive.find_invoices(root, tranche, [line])] == \
        ["FV-2026-016.pdf", "Invoice FV-2026-015.pdf"]                # each invoice number on its own
    assert archive.find_invoices(root, {T.INVOICE: None}, [line]) == []

    contracts = tmp_path / "contracts"
    for year in ("2025", "Contracts 2026"):
        (contracts / year).mkdir(parents=True)
    (contracts / "2025" / "S-001 old draft.pdf").write_text("x")
    (contracts / "Contracts 2026" / "S-001 signed.pdf").write_text("x")
    (contracts / "Contracts 2026" / "KS 77-2026.pdf").write_text("x")
    contract = {C.NUMBER: "S-001", C.CP_NUMBER: "KS 77/2026", C.START: datetime(2026, 1, 1, 6)}
    assert [p.name for p in archive.find_contract_documents(contracts, contract)] == \
        ["KS 77-2026.pdf", "S-001 signed.pdf"]
    with pytest.raises(FileNotFoundError):
        archive.find_contract_documents(tmp_path / "missing", contract)


def test_recalculate_tranche_after_manual_edit(db, settings, incoming):
    lines = incoming.lines
    lines[0][P.HHV] = transfer.line_hhv(lines[0], 1.1) - 100
    old, new = transfer.recalculate_tranche(db, settings, incoming.tranche)
    assert old == pytest.approx(1000) and new == pytest.approx(900)
    assert incoming.tranche[T.QUANTITY] == pytest.approx(900)
    assert incoming.tranche[T.VALUE] == pytest.approx(round(900 * incoming.tranche[T.UNIT_PRICE], 2))


def test_deliveries_by_contract(db):
    pytest.importorskip("pandas")
    table = analytics.deliveries_by_contract(db, datetime(2026, 10, 1), datetime(2026, 12, 1), "all", True)
    assert list(table.columns) == ["Contract", "Counterparty", "Direction", "10/2026", "11/2026", "12/2026", "Total"]
    assert list(table["Contract"]) == ["B-001", "S-001", "Total in", "Total out"]
    assert table.loc[1, "12/2026"] == 500 and table.loc[3, "Total"] == 1000
    real = analytics.deliveries_by_contract(db, datetime(2026, 10, 1), datetime(2026, 12, 1), "out")
    assert list(real["Contract"]) == ["Total"] and "Direction" not in real.columns      # preliminary only
    value = analytics.deliveries_by_contract(db, datetime(2026, 11, 1), datetime(2026, 11, 1), "in", measure="value")
    assert value.loc[0, "11/2026"] == pytest.approx(db.tranches.rows[0][T.VALUE])


def test_rounding_half_away_from_zero_like_excel():
    contract = {"Price_Base": 100.0, "Price_Step": 1.0, "CI_Base": -80.0}
    pricing = register.Pricing(ci_decimals=1, slider_decimals=1, price_decimals=2)
    assert register.unit_price(contract, -88.25, pricing) == pytest.approx(108.3)
    assert register.unit_price(contract, -88.35, pricing) == pytest.approx(108.4)
    assert register.weighted_ci([(-88.125, 1)]) == pytest.approx(-88.13)


def test_pos_with_no_volume_is_not_issued(db, settings, parties, incoming):
    lines = incoming.lines
    lines[1][P.BATCH], lines[1][P.LINE] = 2, 1
    result = transfer.transfer(
        db, settings, parties, source_tranche=incoming.tranche,
        selections=[transfer.Selection(lines[0], 100.0), transfer.Selection(lines[1], 0.0)],
        target_contract_number="S-001", issue_date=datetime(2026, 12, 3), decide=lambda *_: True)
    assert len(result.pos_numbers) == 1 and len(result.new_rows) == 1
    assert not lines[1].get(P.FOLLOWING)


def test_removing_a_line_keeps_following_of_older_pos_number_refs(db, settings, parties, incoming):
    lines = incoming.lines
    result = transfer.transfer(
        db, settings, parties, source_tranche=incoming.tranche,
        selections=[transfer.Selection(lines[0], 300.0), transfer.Selection(lines[1], 100.0)],
        target_contract_number="S-001", issue_date=datetime(2026, 12, 3), decide=lambda *_: True)
    for row in result.new_rows:                       # as written by hand before: PoS number only
        row[P.PREVIOUS] = "LV-TEST-001"
    removed = transfer.remove_from_tranche(db, settings, result.tranche, result.new_rows[:1])
    assert removed.zeroed == 1                        # the PoS stays (one line with quantity)
    assert all(result.pos_numbers[0] in (r.get(P.FOLLOWING) or "") for r in lines)


def test_tranche_refs_follow_a_renumbered_tranche(db):
    sale = register.tranches_of(db, "S-001")[0]
    register.link_tranches(db.tranches.rows[0], sale)
    old_ref = register.tranche_ref(sale)
    register.rename_tranche_refs(db, "S-001", sale[T.NUMBER], "S-001", 9)
    assert db.tranches.rows[0][T.DESTINATION] == "S-001#9" and old_ref == "S-001#1"


def test_number_in_file_name_not_part_of_longer_number():
    assert not archive.name_contains("S-12 Gasco", "S-1")
    assert archive.name_contains("Invoice FV-2026-015", "FV 2026 015")
    assert archive.name_contains("LV-001 2026", "LV-001")
    assert not archive.name_contains("x12345", "2345")


EXAMPLE_IMPORT = Path(__file__).resolve().parent.parent / "docs" / "examples" / "import_table.csv"


def test_import_table_example(db, settings):
    from pos_tool.domain import importer
    items, errors = importer.read_files([EXAMPLE_IMPORT, EXAMPLE_IMPORT.with_suffix(".pdf")])
    assert [i.label for i in items] == ["LV-TEST-002", "LV-TEST-002 (batch 2)"]
    assert len(errors) == 1 and "no reader" in errors[0]
    checks = importer.check(db, items)
    assert all(c.ok for c in checks) and checks[0].contracts == ["B-001"]
    result = importer.import_pos(db, settings, items, {i.key(): "B-001" for i in items})
    rows = result.rows
    assert [(r[P.BATCH], r[P.LINE]) for r in rows] == [(1, 1), (1, 2), (2, 1)]
    assert rows[0][P.HHV] == 400.5 and rows[0][P.LHV] == pytest.approx(364.091)
    assert rows[2][P.HHV] == pytest.approx(300.0) and rows[2][P.MJ] == pytest.approx(272.727 * 3600)
    assert rows[0][P.DELIVERY_MONTH] == datetime(2026, 12, 1) and rows[0][P.CONTRACT] == "B-001"
    assert len(result.tranches) == 1
    tranche = result.tranches[0].tranche
    assert tranche[T.QUANTITY] == pytest.approx(800) and all(r[P.TRANCHE] == tranche[T.NUMBER] for r in rows)
    # the same document again: already in the database, nothing changes
    again = importer.check(db, items)
    assert not any(c.ok for c in again) and "already in the database" in again[0].errors[0]
    with pytest.raises(importer.ImportFailed):
        importer.import_pos(db, settings, items, {i.key(): "B-001" for i in items})


def test_import_code_folder(tmp_path, db, settings):
    """Existing parsing code connected from a folder outside the repository (docs/examples/import_adapter.py)."""
    import json
    import shutil
    import sys
    from pos_tool.domain import importer
    code = tmp_path / "code"
    code.mkdir()
    shutil.copy(EXAMPLE_IMPORT.with_name("import_adapter.py"), code / "import_adapter.py")
    (code / "old_tool.py").write_text(
        "import json\n"
        "def read_pos(path):\n"
        "    return json.loads(path.read_text(encoding='utf-8'))\n", encoding="utf-8")
    (code / "broken.py").write_text("raise RuntimeError('template missing')\n", encoding="utf-8")
    doc = tmp_path / "supplier.pdf"
    doc.write_text(json.dumps([
        {"pos_id": "OLD-1", "line": 1, "issue_date": "20.12.2026", "supplier": "Test Producer SIA",
         "feedstock": "Manure", "energy_mwh": "120,5", "ghg": -50, "internal_note": "ignored"},
        {"pos_id": "OLD-1", "line": 2, "issue_date": "20.12.2026", "supplier": "Test Producer SIA",
         "feedstock": "Straw", "energy_mwh": 79.5, "ghg": -20},
    ]), encoding="utf-8")
    before = list(importer.READERS)
    try:
        errors = importer.load_readers(code)
        assert len(errors) == 1 and errors[0].startswith("broken.py") and "template missing" in errors[0]
        count = len(importer.READERS)
        importer.load_readers(code)                  # loaded modules are not imported (registered) again
        assert len(importer.READERS) == count
        assert importer.READERS[0].name == "PoS documents (old tool templates)"
        items, read_errors = importer.read_files([doc])
        assert read_errors == [] and [i.label for i in items] == ["OLD-1"]
        assert items[0].lines[0] == {P.LINE: 1, P.ISSUANCE: "20.12.2026", P.SUPPLIER: "Test Producer SIA",
                                     P.FEEDSTOCK: "Manure", P.HHV: "120,5", P.CI: -50}
        assert all(c.ok for c in importer.check(db, items))
        result = importer.import_pos(db, settings, items, {items[0].key(): "B-001"})
        assert [r[P.HHV] for r in result.rows] == [120.5, 79.5]
        assert result.rows[0][P.DELIVERY_MONTH] == datetime(2026, 12, 1)
    finally:
        importer.READERS[:] = before
        importer._LOADED.clear()
        for name in ("import_adapter", "old_tool", "broken"):
            sys.modules.pop(name, None)
        if str(code.resolve()) in sys.path:
            sys.path.remove(str(code.resolve()))


def test_records_to_pos_dataframe():
    import pandas as pd
    from pos_tool.domain import importer
    frame = pd.DataFrame([{"PoS": "X-1", "Batch": 2, "HHV": 10.0, "CI": float("nan")},
                          {"PoS": "X-1", "Batch": 2, "HHV": 5.0, "CI": -3.0},
                          {"PoS": "X-1", "Batch": None, "HHV": 1.0, "CI": 1.0}])
    items = importer.records_to_pos(frame, {"PoS": P.NUMBER})
    assert [i.label for i in items] == ["X-1 (batch 2)", "X-1"]
    assert items[0].lines == [{P.HHV: 10.0}, {P.HHV: 5.0, P.CI: -3.0}]


def test_downstream_and_month_close(db, settings, parties):
    from pos_tool.domain import checks
    month = datetime(2026, 11, 1)
    found = checks.month_close(db, settings, datetime(2026, 12, 1))
    assert [(f.area, f.reference) for f in found] == [
        ("Not transferred", "LV-TEST-001"), ("Preliminary", "S-001#1"), ("Preliminary", "S-001#2"),
        ("Invoice", "B-001#1")]
    assert [f.reference for f in checks.month_close(db, settings, month, since=month)] == \
        ["LV-TEST-001", "S-001#1", "B-001#1"]
    incoming = transfer.incoming_tranches(db, month, settings)[0]
    lines = incoming.lines
    transfer.transfer(db, settings, parties, source_tranche=incoming.tranche,
                      selections=[transfer.Selection(lines[0], 500.0), transfer.Selection(lines[1], 200.0)],
                      target_contract_number="S-001", issue_date=datetime(2026, 12, 3), decide=lambda *_: True)
    # the supplier lowers line 1 to 400 MWh: the outgoing PoS has 100 MWh too much
    lines[0][P.HHV], lines[0][P.LHV] = 400.0, None
    report = checks.downstream(db, settings, [lines[0]])
    assert [(f.pos, f.tranche, f.hhv) for f in report.followers] == [("CZ20261201", "S-001#1", pytest.approx(500))]
    assert report.over == [("LV-TEST-001#1", pytest.approx(100))]
    assert "CZ20261201" in report.text() and "100" in report.text()
    assert checks.downstream(db, settings, [lines[2]] if len(lines) > 2 else []).empty
    areas = {(f.area, f.reference) for f in checks.month_close(db, settings, datetime(2026, 12, 1))}
    assert ("Over-transferred", "LV-TEST-001 line 1") in areas
    assert ("Tranche volume", "B-001#1") in areas          # tranche 1000 MWh, its lines now 900
    assert ("Preliminary", "S-001#1") not in areas         # replaced by the export
    # an outgoing line pointing to a line that is not in the register
    out_line = next(r for r in db.pos.rows if r[P.PREVIOUS] == "LV-TEST-001#2")
    out_line[P.PREVIOUS] = "LV-TEST-999#1"
    assert any(f.area == "Source" and "LV-TEST-999#1" in f.detail
               for f in checks.month_close(db, settings, datetime(2026, 12, 1)))
    # documents: only with an archive
    seen = []
    found = checks.month_close(db, settings, month, since=month, archive_root="X",
                               find_documents=lambda root, ls: seen.append(ls) or [])
    assert seen and any(f.area == "Document" for f in found)


def test_change_log(db_path, tmp_path):
    from pos_tool import changelog
    db = Database(db_path).load()
    db.change_log = tmp_path / "log" / "changes.csv"
    tranche = db.tranches.rows[0]
    tranche[T.INVOICE] = "FA-2026-001"
    tranche[T.QUANTITY] = 1000.5
    new = db.contracts.new_row()
    new.update({C.NUMBER: "B-NEW", C.POSITION: "Buy"})
    db.contracts.rows.append(new)
    removed = db.pos.rows.pop()
    db.save(method="openpyxl", action="Test change")
    rows = changelog.read(db.change_log)
    ref = f"{tranche[T.CONTRACT]}#{tranche[T.NUMBER]}"
    assert [r[2:] for r in rows if r[3] == "Tranches"] == [
        ["Test change", "Tranches", ref, T.QUANTITY, "1000", "1000,5"],
        ["Test change", "Tranches", ref, T.INVOICE, "", "FA-2026-001"]]
    added = [r for r in rows if r[5] == "(added)"]
    assert added[0][3:5] == ["Contracts", "B-NEW"] and "Entity_Position=Buy" in added[0][7]
    deleted = [r for r in rows if r[5] == "(deleted)"]
    assert deleted[0][3] == "PoS" and deleted[0][4].startswith(removed[P.NUMBER])
    assert all(r[0] and r[2] == "Test change" for r in rows)
    # nothing changed: nothing logged; the next change is appended under the same header
    db.save(method="openpyxl")
    assert len(changelog.read(db.change_log)) == len(rows)
    tranche[T.INVOICE] = None
    db.save(method="openpyxl", action="Second")
    assert changelog.read(db.change_log)[-1][2:] == ["Second", "Tranches", ref, T.INVOICE, "FA-2026-001", ""]
    assert db.change_log.read_text(encoding="utf-8-sig").count("Time;User") == 1
