from datetime import datetime
from pathlib import Path
import zipfile

import openpyxl
import pytest

from pos_tool import certificate
from pos_tool.config import Settings
from pos_tool.domain import analytics, register, transfer
from pos_tool.domain.counterparties import CounterpartyList, Party, check_pos_row
from pos_tool.schema import P, T
from pos_tool.store import ConflictError, Database

from .fixtures import build

ROOT = Path(__file__).resolve().parent.parent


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
def parties():
    return CounterpartyList([
        Party("Test Trading s.r.o.", "CEECZ", "Testovaci 1, 100 00 Praha, Czech Republic", "EU-ISCC-Cert-CZ-OWN"),
        Party("Test Customer GmbH", None, "Teststrasse 5, 10115 Berlin", "EU-ISCC-Cert-DE-CUST"),
        Party("Test Producer SIA", None, "Farm road 1, LV-0001 Testville, Latvia", "EU-ISCC-Cert-TEST-0001",
              datetime(2027, 6, 30)),
    ])


def test_load_types(db_path):
    db = Database(db_path).load()
    assert len(db.contracts.rows) == 2
    tranche = db.tranches.rows[0]
    assert tranche[T.VALUE] == pytest.approx(131.56 * 1000)
    assert tranche[T.DELIVERY_MONTH] == datetime(2026, 11, 1)
    assert db.pos.rows[0][P.LINE] == 1
    assert "_col45" in db.pos.headers


def test_unit_price_matches_register_example():
    contract = {"Price_Base": 139.75, "Price_Step": 0.7, "CI_Base": -100.0}
    assert register.unit_price(contract, -88.3) == pytest.approx(131.56)


def test_preliminary_plan_and_replacement(db_path):
    db = Database(db_path).load()
    sell = register.find_contract(db, "S-001")
    register.save_preliminary_plan(db, "S-001", [
        register.PlanRow(datetime(2026, 11, 1), 300.0, -90.0),
        register.PlanRow(datetime(2026, 12, 1), 400.0, -90.0),
    ])
    prelim = register.tranches_of(db, "S-001", preliminary=True)
    assert [r[T.NUMBER] for r in prelim] == [1, 2]
    assert prelim[0][T.UNIT_PRICE] == pytest.approx(150 + (-100 + 90) * 0.7)

    # same volume -> replaced without asking
    row, action = register.insert_real_tranche(db, sell, month=datetime(2026, 11, 1), volume=300.0, ci=-90.0,
                                               decide=lambda *_: pytest.fail("should not ask"))
    assert action == "replaced" and row[T.NUMBER] == 1
    # different volume, user declines -> inserted, preliminary shifted
    row, action = register.insert_real_tranche(db, sell, month=datetime(2026, 12, 1), volume=150.0, ci=-90.0,
                                               decide=lambda *_: False)
    assert action == "inserted" and row[T.NUMBER] == 2
    assert [r[T.NUMBER] for r in register.tranches_of(db, "S-001", preliminary=True)] == [3]


def test_transfer_creates_pos_and_tranche(db_path, settings, parties):
    db = Database(db_path).load()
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

    index = transfer.TransferIndex(db)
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
    other = Database(db_path).load()
    other.save()
    import os, time
    os.utime(db_path, (time.time() + 5, time.time() + 5))
    with pytest.raises(ConflictError):
        db.save()


def test_certificate_fill(db_path, settings, parties, tmp_path):
    db = Database(db_path).load()
    incoming = transfer.incoming_tranches(db, datetime(2026, 11, 1), settings)[0]
    result = transfer.transfer(
        db, settings, parties, source_tranche=incoming.tranche,
        selections=[transfer.Selection(r, transfer.line_hhv(r)) for r in incoming.lines],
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


def test_counterparty_check(db_path, parties):
    db = Database(db_path).load()
    row = dict(db.pos.rows[0])
    assert check_pos_row(row, parties) == []
    row[P.CERTIFICATE] = "OTHER"
    assert any("Certificate number differs" in i for i in check_pos_row(row, parties))


def test_analytics(db_path):
    db = Database(db_path).load()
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
