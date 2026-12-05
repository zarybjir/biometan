"""Import of incoming PoS documents into the PoS sheet.

The import has two parts:

1. A *reader* turns one document (PDF, Excel, e-mail ...) into ``ImportedPoS`` objects. Readers are the
   only format-specific code; they do not touch the database. See ``Reader``, ``register_reader`` and
   ``TableReader`` (a working example for .csv/.xlsx files with the PoS sheet column names).
   Existing parsing code (e.g. of an older tool) is connected with ``register_function``: it returns
   one record per PoS line with its own field names, ``records_to_pos`` maps them to the PoS columns.
   Such code can stay outside this repository, in the folder of the setting ``import_code_folder``.
2. ``check`` and ``import_pos`` do the rest: duplicates, purchase contract, missing values, quantities,
   new PoS rows and optionally the tranches (``transfer.create_tranches_from_pos``, which also replaces
   preliminary tranches).

Developer documentation (in Czech): docs/IMPORT.md.
"""
from __future__ import annotations

import csv
import importlib
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Mapping, Protocol

from ..config import Settings
from ..schema import C, P, POS_DEF
from ..sheet import coerce
from ..store import Database
from ..util import is_blank, month_start, norm_key, to_float, to_int, to_text
from ..workbook import read_sheets
from . import missing, register, transfer
from .missing import Ask

# PoS sheet columns a reader may fill. Columns set by the import itself are left out.
SET_BY_IMPORT = {P.NUMBER, P.BATCH, P.LINE, P.CONTRACT, P.TRANCHE, P.PREVIOUS, P.FOLLOWING, P.FILTER}


class ImportFailed(Exception):
    """A document or a PoS that cannot be imported (message for the user)."""


@dataclass
class ImportedPoS:
    """One incoming PoS (one batch of a supplier document) as read from the document.

    ``header`` holds values common to all lines, each item of ``lines`` the values of one feedstock
    line. Keys are column names of the PoS sheet (``schema.P``); a line value wins over the header.
    Values may be text or numbers/dates; texts are converted like values typed in the editor
    (decimal comma or point, dd.mm.yyyy dates). Quantities in MWh; HHV or LHV is enough (the other one
    and MJ are computed with the HHV/LHV coefficient)."""
    number: str                                   # PoS number as printed on the document
    batch: int = 1                                # PoS in one document with one number: 1, 2, 3 ...
    header: dict[str, object] = field(default_factory=dict)
    lines: list[dict[str, object]] = field(default_factory=list)
    source: Path | None = None                    # document the PoS was read from
    contract: str | None = None                   # purchase contract, when the reader knows it
    warnings: list[str] = field(default_factory=list)   # remarks of the reader for the user

    @property
    def label(self) -> str:
        return self.number if self.batch == 1 else f"{self.number} (batch {self.batch})"

    def key(self) -> str:
        """Same identity as ``transfer.pos_key`` of the PoS rows (number + batch)."""
        return transfer.pos_key({P.NUMBER: self.number, P.BATCH: self.batch})


class Reader(Protocol):
    """Reader of one document format. ``can_read`` must be fast (file name, extension, first bytes)."""
    name: str

    def can_read(self, path: Path) -> bool: ...

    def read(self, path: Path) -> list[ImportedPoS]: ...


READERS: list[Reader] = []


def register_reader(reader: Reader) -> Reader:
    """Add a reader; readers registered later are asked first (a specific one before a general one)."""
    READERS.insert(0, reader)
    return reader


_LOADED: dict[Path, str] = {}            # external reader file -> module name (loaded once)


def load_readers(folder: str | Path | None = None) -> list[str]:
    """Import the reader modules of the package ``pos_tool.readers`` and, when given, every ``*.py``
    file and package (folder with ``__init__.py``) of ``folder``: code kept outside the repository
    (setting ``import_code_folder``). The modules register their readers themselves. A module is loaded
    once per session. Returns errors of modules that could not be loaded (the others still work)."""
    importlib.import_module("pos_tool.readers")
    if not folder or not Path(folder).is_dir():
        return [f"Import code folder not found: {folder}"] if folder else []
    folder = Path(folder).resolve()
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))           # the modules may import each other and their packages
    errors = []
    for path in sorted(folder.iterdir()):
        if path.name.startswith(("_", ".")):
            continue
        init = path / "__init__.py"
        if not (path.suffix == ".py" or init.is_file()) or path in _LOADED:
            continue
        name = path.stem if path.suffix == ".py" else path.name
        try:
            importlib.import_module(name)
            _LOADED[path] = name
        except Exception as exc:
            errors.append(f"{path.name}: {type(exc).__name__}: {exc}")
    return errors


def reader_for(path: Path) -> Reader | None:
    return next((r for r in READERS if r.can_read(Path(path))), None)


def read_files(paths: Iterable[str | Path]) -> tuple[list[ImportedPoS], list[str]]:
    """All PoS of the documents; errors per file (the other files are still read)."""
    found: list[ImportedPoS] = []
    errors: list[str] = []
    for path in map(Path, paths):
        reader = reader_for(path)
        if reader is None:
            errors.append(f"{path.name}: no reader for this kind of document.")
            continue
        try:
            items = reader.read(path)
        except Exception as exc:
            errors.append(f"{path.name}: {exc}")
            continue
        if not items:
            errors.append(f"{path.name}: no PoS found.")
        for item in items:
            item.source = item.source or path
        found += items
    return found, errors


# ------------------------------------------------------------------ existing parsing code
def _column_names() -> dict[str, str]:
    """Normalised column name or ``schema.P`` attribute name -> PoS sheet column."""
    attributes = {k: v for k, v in vars(P).items() if k.isupper() and isinstance(v, str)}
    return ({norm_key(k): v for k, v in attributes.items()} | {norm_key(c): c for c in POS_DEF.types}
            | {norm_key(v): v for v in attributes.values()})


def records_to_pos(records, columns: Mapping[str, str] | None = None,
                   source: Path | None = None) -> list[ImportedPoS]:
    """PoS from records with one PoS line each (dicts, or a pandas DataFrame).

    ``columns`` maps field names of the records to PoS sheet columns (``{"pos_id": P.NUMBER,
    "energy_mwh": P.HHV, ...}``); fields named like a PoS column (or a ``schema.P`` attribute, e.g.
    ``HHV``) need no mapping, other fields are ignored. Records with the same number + batch make one
    PoS, in their order; batch missing = 1. The field mapped to ``P.CONTRACT`` sets
    ``ImportedPoS.contract``."""
    if hasattr(records, "to_dict"):                # pandas DataFrame
        records = records.to_dict("records")
    names = _column_names()
    mapping = {norm_key(k): v for k, v in (columns or {}).items()}
    items: dict[str, ImportedPoS] = {}
    for record in records:
        values = {}
        for field_name, value in record.items():
            column = mapping.get(norm_key(field_name)) or names.get(norm_key(field_name))
            if column and not is_blank(value) and value == value:      # value == value: not NaN
                values[column] = value
        number = to_text(values.get(P.NUMBER))
        if not number:
            continue
        batch = to_int(values.get(P.BATCH)) or 1
        item = items.setdefault(f"{norm_key(number)}#{batch}", ImportedPoS(number, batch, source=source))
        item.contract = item.contract or to_text(values.get(P.CONTRACT))
        item.lines.append({k: v for k, v in values.items() if k not in SET_BY_IMPORT or k == P.LINE})
    return list(items.values())


class FunctionReader:
    """Reader around a parsing function: ``parse(path)`` returns records for ``records_to_pos`` (dicts or
    a DataFrame, one per PoS line) or ready ``ImportedPoS``. ``accepts(path)`` decides which files it
    reads (default: the suffixes)."""

    def __init__(self, name: str, parse: Callable[[Path], object], suffixes: Iterable[str] = (),
                 columns: Mapping[str, str] | None = None, accepts: Callable[[Path], bool] | None = None):
        self.name = name
        self.parse = parse
        self.suffixes = {s.lower() if s.startswith(".") else f".{s.lower()}" for s in suffixes}
        self.columns = dict(columns or {})
        self.accepts = accepts

    def can_read(self, path: Path) -> bool:
        if self.accepts is not None:
            return bool(self.accepts(path))
        return path.suffix.lower() in self.suffixes

    def read(self, path: Path) -> list[ImportedPoS]:
        result = self.parse(path)
        if result is None:
            return []
        if hasattr(result, "to_dict"):
            return records_to_pos(result, self.columns, path)
        result = list(result)
        if all(isinstance(r, ImportedPoS) for r in result):
            return result
        return records_to_pos(result, self.columns, path)


def register_function(name: str, parse: Callable[[Path], object], suffixes: Iterable[str] = (),
                      columns: Mapping[str, str] | None = None,
                      accepts: Callable[[Path], bool] | None = None) -> FunctionReader:
    """Register an existing parsing function as a reader (see ``FunctionReader``)."""
    return register_reader(FunctionReader(name, parse, suffixes, columns, accepts))


# ------------------------------------------------------------------ example reader
class TableReader:
    """Table with one row per PoS line and the column names of the PoS sheet (PoS_Number, Batch, Line,
    Feedstock, Quantity HHV, ...): .csv (separator ; or ,) or the first sheet of .xlsx/.xlsm/.xls.
    Rows with the same PoS_Number + Batch make one PoS. Serves as a template for real readers and for
    entering several PoS at once."""
    name = "Table (PoS sheet columns)"
    SUFFIXES = {".csv", ".xlsx", ".xlsm", ".xls"}

    def can_read(self, path: Path) -> bool:
        return path.suffix.lower() in self.SUFFIXES

    def read(self, path: Path) -> list[ImportedPoS]:
        rows = self._rows(path)
        if not rows:
            return []
        header = [to_text(h) for h in rows[0]]
        known = _column_names()
        if P.NUMBER not in {known.get(norm_key(h)) for h in header}:
            raise ImportFailed(f"column {P.NUMBER} not found in the first row")
        return records_to_pos((dict(zip(header, raw)) for raw in rows[1:]), source=path)

    @staticmethod
    def _rows(path: Path) -> list[list]:
        if path.suffix.lower() == ".csv":
            text = path.read_text(encoding="utf-8-sig")
            dialect = csv.Sniffer().sniff(text.splitlines()[0] if text else ",", delimiters=";,\t")
            return [row for row in csv.reader(text.splitlines(), dialect)]
        _, rows = next(iter(read_sheets(path, [None]).values()))
        return [list(r) for r in rows]


register_reader(TableReader())


# ------------------------------------------------------------------ checks and import
@dataclass
class ImportCheck:
    item: ImportedPoS
    contracts: list[str]                  # purchase contracts that fit (the chosen one first)
    errors: list[str] = field(default_factory=list)      # the PoS cannot be imported
    notes: list[str] = field(default_factory=list)       # remarks, the import is possible

    @property
    def ok(self) -> bool:
        return not self.errors


def _value(column: str, value):
    """Value as stored in the PoS sheet (texts converted like editor input)."""
    if isinstance(value, str):
        return coerce(POS_DEF.type_of(column), value)
    return value


def lines_of(item: ImportedPoS) -> list[dict]:
    """Header + line values per line, converted to the sheet types (without database columns)."""
    out = []
    for line in item.lines or [{}]:
        values = {**item.header, **line}
        out.append({k: _value(k, v) for k, v in values.items() if k not in SET_BY_IMPORT or k == P.LINE})
    return out


def _month(lines: list[dict]) -> datetime | None:
    for line in lines:
        month = month_start(line.get(P.DELIVERY_MONTH) or line.get(P.ISSUANCE))
        if month is not None:
            return month
    return None


def candidate_contracts(db: Database, item: ImportedPoS) -> list[str]:
    """Purchase contracts for the PoS: the one named by the reader, else purchase contracts valid in
    the delivery month whose counterparty is the supplier of the PoS (all valid ones when none fits)."""
    lines = lines_of(item)
    if item.contract and register.find_contract(db, item.contract) is not None:
        return [to_text(register.find_contract(db, item.contract).get(C.NUMBER))]
    month = _month(lines)
    buying = [c for c in db.contracts.rows if register.direction(c) == "in"
              and (month is None or register.contract_valid(c, month))]
    supplier = norm_key(lines[0].get(P.SUPPLIER)) if lines else ""
    same = [c for c in buying if supplier and norm_key(c.get(C.COUNTERPARTY)) == supplier]
    return [to_text(c.get(C.NUMBER)) for c in (same or buying)]


def check(db: Database, items: list[ImportedPoS]) -> list[ImportCheck]:
    """What would happen with each PoS. Nothing is changed."""
    existing = {transfer.pos_key(r) for r in db.pos.rows}
    seen: set[str] = set()
    result = []
    for item in items:
        lines = lines_of(item)
        found = ImportCheck(item, candidate_contracts(db, item), notes=list(item.warnings))
        if not to_text(item.number):
            found.errors.append("No PoS number.")
        if item.key() in existing:
            found.errors.append(f"PoS {item.label} is already in the database.")
        elif item.key() in seen:
            found.errors.append(f"PoS {item.label} is twice in the selection.")
        seen.add(item.key())
        if not item.lines:
            found.errors.append("No lines.")
        if any(to_float(r.get(P.HHV)) is None and to_float(r.get(P.LHV)) is None for r in lines):
            found.errors.append("A line has no quantity (Quantity HHV or LHV).")
        if _month(lines) is None:
            found.errors.append("No Delivery_Month and no Date_of_issuance.")
        if not found.contracts:
            found.errors.append("No purchase contract valid in the delivery month.")
        elif len(found.contracts) > 1:
            found.notes.append("More purchase contracts fit; check the chosen one.")
        result.append(found)
    return result


@dataclass
class ImportResult:
    rows: list[dict]                                   # new rows of the PoS sheet
    imported: list[str]                                # PoS labels
    tranches: list[transfer.TrancheFromPos] = field(default_factory=list)


def import_pos(db: Database, settings: Settings, items: list[ImportedPoS], contracts: dict[str, str],
               *, create_tranches: bool = True, ask: Ask | None = None,
               decide: register.ReplaceDecision | None = None) -> ImportResult:
    """Add the PoS to the PoS sheet (and the tranches). ``contracts``: ``ImportedPoS.key()`` ->
    purchase contract number. Everything is checked and asked first; then the data change.
    Raises ``ImportFailed`` (nothing changed) or ``missing.Cancelled``."""
    checks = check(db, items)
    errors = [f"{c.item.label}: {e}" for c in checks for e in c.errors]
    if errors:
        raise ImportFailed("\n".join(errors))
    coefficient = settings.default("hhv_lhv_coefficient")
    prepared: list[tuple[ImportedPoS, list[dict]]] = []
    for item in items:
        contract = register.find_contract(db, contracts.get(item.key()))
        if contract is None:
            raise ImportFailed(f"{item.label}: choose the purchase contract.")
        rows = []
        for i, values in enumerate(lines_of(item), start=1):
            row = db.pos.new_row()
            row.update(values)
            row.update({P.NUMBER: item.number, P.BATCH: item.batch, P.LINE: to_int(values.get(P.LINE)) or i,
                        P.CONTRACT: contract.get(C.NUMBER), P.TRANCHE: None})
            _quantities(row, coefficient)
            row[P.DELIVERY_MONTH] = month_start(row.get(P.DELIVERY_MONTH) or row.get(P.ISSUANCE))
            rows.append(row)
        prepared.append((item, rows))
    for item, rows in prepared:                     # questions before any change
        answers, _ = missing.run(ask, f"Missing information - PoS {item.label}", missing.line_questions(rows))
        missing.apply_line_answers(rows, answers)
    new_rows = [row for _, rows in prepared for row in rows]
    db.pos.rows.extend(new_rows)
    result = ImportResult(new_rows, [item.label for item, _ in prepared])
    if create_tranches and new_rows:
        result.tranches = transfer.create_tranches_from_pos(db, settings, new_rows, decide=decide)
    return result


def _quantities(row: dict, default_coefficient: float) -> None:
    """HHV, LHV and MJ from whichever is known (MWh; MJ = LHV x 3600)."""
    coefficient = to_float(row.get(P.COEFFICIENT)) or default_coefficient
    hhv, lhv = to_float(row.get(P.HHV)), to_float(row.get(P.LHV))
    if hhv is None and lhv is not None:
        hhv = round(lhv * coefficient, 3)
    if lhv is None and hhv is not None:
        lhv = round(hhv / coefficient, 3)
    row[P.HHV], row[P.LHV] = hhv, lhv
    if to_float(row.get(P.MJ)) is None and lhv is not None:
        row[P.MJ] = round(lhv * 3600, 3)
    if is_blank(row.get(P.COEFFICIENT)):
        row[P.COEFFICIENT] = coefficient

