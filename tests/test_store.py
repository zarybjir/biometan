"""Loading and saving the workbook: what is written, conflicts, backups."""
from datetime import datetime
from pathlib import Path
import zipfile

import openpyxl
import pytest

from pos_tool import certificate
from pos_tool.config import Settings
from pos_tool.schema import P, T
from pos_tool.store import ConflictError, Database, StoreError

from .fixtures import build

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def db_path(tmp_path):
    return build(tmp_path / "register.xlsx")


def _edit(path, sheet, **cells):
    wb = openpyxl.load_workbook(path)
    for ref, value in cells.items():
        wb[sheet][ref] = value
    wb.save(path)


@pytest.mark.parametrize("method", ["xml", "openpyxl"])
def test_moved_row_keeps_file_values_and_unnamed_column(db_path, method):
    # row 3: text in a number column (S = Quantity HHV), a number in a text column (B = GO Batch),
    # a note in the column without header (AS = 45th)
    _edit(db_path, "PoS", S3="n/a", B3=4500012345, AS3="note")
    db = Database(db_path).load()
    assert db.pos.rows[1][P.HHV] is None and "_col45" in db.pos.headers
    db.pos.rows.pop(0)                       # row 3 moves up to row 2
    db.save(method=method)
    ws = openpyxl.load_workbook(db_path)["PoS"]
    assert ws["S2"].value == "n/a" and ws["B2"].value == 4500012345 and ws["AS2"].value == "note"
    assert ws["A3"].value is None and ws["AS3"].value is None


def test_only_changed_cells_are_written(db_path):
    _edit(db_path, "PoS", S2="n/a")
    db = Database(db_path).load()
    db.pos.rows[0][P.FOLLOWING] = "CZ1"
    plan = db.pos.changes()
    assert [(op.row, db.pos.headers[op.col]) for op in plan.ops] == [(2, P.FOLLOWING)]
    db.save()
    assert openpyxl.load_workbook(db_path)["PoS"]["S2"].value == "n/a"


def test_inserted_column_is_a_conflict(db_path):
    db = Database(db_path).load()
    wb = openpyxl.load_workbook(db_path)
    wb["PoS"].insert_cols(3)
    wb.save(db_path)
    db.pos.rows[0][P.FOLLOWING] = "X"
    with pytest.raises(ConflictError, match="PoS"):
        db.save()


def test_inserted_row_above_header_is_a_conflict(db_path):
    db = Database(db_path).load()
    wb = openpyxl.load_workbook(db_path)
    wb["Tranches"].insert_rows(1)
    wb.save(db_path)
    db.pos.rows[0][P.FOLLOWING] = "X"
    with pytest.raises(ConflictError, match="Tranches"):
        db.save()


def test_failed_writer_restores_the_file_without_backup(db_path, monkeypatch):
    from pos_tool import writers
    db = Database(db_path).load()
    before = db_path.read_bytes()

    def broken(path, plans):
        _edit(path, "PoS", A2="garbage")
        raise RuntimeError("disk full")
    monkeypatch.setattr(writers, "write_openpyxl", broken)
    db.pos.rows[0][P.FOLLOWING] = "X"
    with pytest.raises(RuntimeError, match="disk full"):
        db.save(method="openpyxl")
    assert db_path.read_bytes() == before
    assert not list(db_path.parent.glob("~*"))


def test_written_cells_are_verified(db_path, monkeypatch):
    from pos_tool import writers
    real = writers.write_openpyxl

    def shifted(path, plans):           # writes one column to the right
        from dataclasses import replace
        real(path, [replace(plan, ops=[replace(op, col=op.col + 1) for op in plan.ops]) for plan in plans])
    monkeypatch.setattr(writers, "write_openpyxl", shifted)
    db = Database(db_path).load()
    before = db_path.read_bytes()
    db.pos.rows[0][P.FOLLOWING] = "X"
    with pytest.raises(StoreError, match="expected 'X'"):
        db.save(method="openpyxl")
    assert db_path.read_bytes() == before


def test_backups_of_this_database_only(db_path, tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    for name in ("register_test.xlsx", "register_20200101_000000.xlsx", "register_20200102_000000.xlsx"):
        (folder / name).write_text("x")
    db = Database(db_path).load()
    first = db._backup(folder, keep=2)
    second = db._backup(folder, keep=2)          # same second: a new name, not overwritten
    names = sorted(p.name for p in folder.iterdir())
    assert first.exists() and second.exists() and first != second
    assert "register_test.xlsx" in names and len(names) == 3


def test_unnamed_header_cell_does_not_block_xml(db_path):
    _edit(db_path, "PoS", B1=None)
    db = Database(db_path).load()
    assert db.pos.headers[1] == "_col2"
    db.pos.rows[0][P.FOLLOWING] = "X"
    db.save()
    assert db.save_method == "xml" and not db.save_note


def test_duplicate_headers_are_kept_apart(db_path):
    _edit(db_path, "PoS", AS1="Feedstock", AS2="second")
    db = Database(db_path).load()
    assert "Feedstock (2)" in db.pos.headers and db.warnings
    assert db.pos.rows[0][P.FEEDSTOCK] == "Manure" and db.pos.rows[0]["Feedstock (2)"] == "second"


def test_low_iluc_read_from_register(db_path, tmp_path):
    db = Database(db_path).load()
    assert P.LOW_ILUC in db.pos.headers
    row = db.pos.rows[0]
    row[P.LOW_ILUC] = "yes"
    settings = Settings({"template_path": str(ROOT / "templates" / "PoS_Template_4.0.xlsx")},
                        path=tmp_path / "settings.json")
    assert "yes" in certificate.build_certificate_data([row], settings).cells.values()


def test_unreadable_file_and_links(tmp_path):
    bad = tmp_path / "broken.xlsx"
    bad.write_text("not a zip")
    with pytest.raises(StoreError, match="cannot be read"):
        Database(bad).load()
    with pytest.raises(StoreError, match="web link"):
        Database("https://example.sharepoint.com/x.xlsx").load()
    with pytest.raises(StoreError, match="not found"):
        Database(tmp_path / "sharepoint" / "register.xlsx").load()


def test_calc_pr_before_ext_lst():
    from lxml import etree
    from pos_tool.ooxml import NS, full_calc_on_load
    workbook = etree.fromstring(f'<workbook xmlns="{NS}"><sheets/><definedNames/><extLst/></workbook>'.encode())
    full_calc_on_load(workbook)
    assert [etree.QName(c).localname for c in workbook] == ["sheets", "definedNames", "calcPr", "extLst"]


def test_tranche_value_formula_on_new_row(db_path):
    db = Database(db_path).load()
    row = dict(db.tranches.rows[0])
    row[T.ID], row[T.NUMBER] = 9, 9
    db.tranches.rows.append(row)
    db.save()
    ws = openpyxl.load_workbook(db_path)["Tranches"]
    assert ws["K5"].value.upper() == "=J5*H5"
    assert "calcChain" not in " ".join(zipfile.ZipFile(db_path).namelist())
    assert Database(db_path).load().tranches.rows[-1][T.ID] == 9
    assert db.tranches.rows[-1][T.NUMBER] == 9 and isinstance(db.tranches.rows[-1][T.DELIVERY_DATE], datetime)


def test_excel_blocks():
    from pos_tool.writers import CellOp, SheetOps, blocks
    plan = SheetOps("PoS", 1, 8, 4, 4, formulas={5}, writable=set(range(7)),
                    planned={2: tuple("abcdefgh"), 3: tuple("ABCDEFGH"), 4: tuple("ijklmnop")})
    plan.ops = [CellOp(2, 0, "x"), CellOp(2, 2, "y"), CellOp(3, 0, "X"), CellOp(3, 2, "Y"),
                CellOp(4, 4, "z"), CellOp(4, 6, "w"), CellOp(4, 5, 1.0, "A4")]
    assert blocks(plan) == [(2, 3, 0, [["x", "b", "y"], ["X", "B", "Y"]]), (4, 4, 4, [["z", "=A4", "w"]])]
    plan.ops = [CellOp(2, 4, "z"), CellOp(2, 6, "w")]          # gap over a formula column: two calls
    assert blocks(plan) == [(2, 2, 4, [["z"]]), (2, 2, 6, [["w"]])]


def test_unreadable_settings_are_kept(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{broken", encoding="utf-8")
    settings = Settings.load(path)
    assert settings.load_error and (tmp_path / "settings.json.bad").read_text() == "{broken"
    settings["theme"] = "dark"
    settings.save()
    assert Settings.load(path).get("theme") == "dark" and not list(tmp_path.glob("*.tmp"))
