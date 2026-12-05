"""Counterparty list: names, addresses and certificate numbers of parties.

Outgoing PoS take the current certificate number and address from this list;
incoming PoS are checked against it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..schema import P
from ..util import fmt_date, is_blank, norm_key, to_datetime, to_text


@dataclass
class Party:
    name: str
    code: str | None = None
    address: str | None = None
    certificate: str | None = None
    valid_to: datetime | None = None


class CounterpartyList:
    def __init__(self, parties: list[Party] | None = None, source: str | None = None):
        self.parties = parties or []
        self.source = source

    @classmethod
    def load(cls, config: dict) -> "CounterpartyList":
        path = (config or {}).get("path")
        if not path:
            return cls()
        file = Path(path)
        if not file.exists():
            raise FileNotFoundError(f"Counterparty list not found: {file}")
        matrix = _read_matrix(file, config.get("sheet") or None)
        header_index = max(int(config.get("header_row") or 1), 1) - 1
        if len(matrix) <= header_index:
            return cls(source=str(file))
        headers = [norm_key(h) for h in matrix[header_index]]
        mapping = config.get("columns", {})

        def index_of(key):
            wanted = norm_key(mapping.get(key))
            return headers.index(wanted) if wanted and wanted in headers else None

        idx = {key: index_of(key) for key in ("name", "code", "address", "certificate", "valid_to")}
        if idx["name"] is None:
            raise ValueError(
                f"Counterparty list: column '{mapping.get('name')}' not found in the header row.")

        def value(row, key):
            i = idx[key]
            return row[i] if i is not None and i < len(row) else None

        parties = []
        for row in matrix[header_index + 1:]:
            name = to_text(value(row, "name"))
            if not name:
                continue
            parties.append(Party(
                name=name,
                code=to_text(value(row, "code")),
                address=to_text(value(row, "address")),
                certificate=to_text(value(row, "certificate")),
                valid_to=to_datetime(value(row, "valid_to")),
            ))
        return cls(parties, str(file))

    def find(self, name_or_code) -> Party | None:
        key = norm_key(name_or_code)
        if not key:
            return None
        for party in self.parties:
            if norm_key(party.name) == key or (party.code and norm_key(party.code) == key):
                return party
        return None

    def __len__(self) -> int:
        return len(self.parties)


def _read_matrix(file: Path, sheet: str | None) -> list[list]:
    if file.suffix.lower() in (".xlsx", ".xlsm", ".xlsb", ".xls"):
        try:                                  # fast reader (Rust), same as the database
            from python_calamine import CalamineWorkbook
            wb = CalamineWorkbook.from_path(str(file))
            try:
                ws = wb.get_sheet_by_name(sheet) if sheet else wb.get_sheet_by_index(0)
                return [[None if v == "" else v for v in row] for row in ws.to_python(skip_empty_area=False)]
            finally:
                getattr(wb, "close", lambda: None)()
        except ImportError:
            pass
    if file.suffix.lower() == ".xlsb":
        from pyxlsb import open_workbook
        with open_workbook(str(file)) as wb:
            with wb.get_sheet(sheet or wb.sheets[0]) as ws:
                matrix = []
                for row in ws.rows():
                    values = [None] * (max((c.c for c in row), default=-1) + 1)
                    for c in row:
                        values[c.c] = c.v
                    matrix.append(values)
                return matrix
    if file.suffix.lower() == ".csv":
        import csv
        with file.open(encoding="utf-8-sig", newline="") as handle:
            sample = handle.read(2048)
            handle.seek(0)
            dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
            return [row for row in csv.reader(handle, dialect)]
    import openpyxl
    wb = openpyxl.load_workbook(file, data_only=True, read_only=True)
    try:
        ws = wb[sheet] if sheet else wb.worksheets[0]
        return [list(r) for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()


def check_pos_row(row: dict, parties: CounterpartyList) -> list[str]:
    """Compare supplier/recipient data of one PoS line with the counterparty list."""
    if not len(parties):
        return []
    issues = []
    supplier = parties.find(row.get(P.SUPPLIER))
    if supplier is None:
        if not is_blank(row.get(P.SUPPLIER)):
            issues.append(f"Supplier '{row.get(P.SUPPLIER)}' is not in the counterparty list.")
    else:
        if supplier.certificate and norm_key(supplier.certificate) != norm_key(row.get(P.CERTIFICATE)):
            issues.append(f"Certificate number differs: PoS '{row.get(P.CERTIFICATE) or ''}', "
                          f"list '{supplier.certificate}'.")
        if supplier.address and norm_key(supplier.address) != norm_key(row.get(P.SUPPLIER_ADDRESS)):
            issues.append("Supplier address differs from the counterparty list.")
        issued = to_datetime(row.get(P.ISSUANCE))
        if supplier.valid_to and issued and issued > supplier.valid_to:
            issues.append(f"Supplier certificate valid to {fmt_date(supplier.valid_to)}, "
                          f"PoS issued {fmt_date(issued)}.")
    recipient = parties.find(row.get(P.RECIPIENT))
    if recipient and recipient.address and norm_key(recipient.address) != norm_key(row.get(P.RECIPIENT_ADDRESS)):
        issues.append("Recipient address differs from the counterparty list.")
    return issues
