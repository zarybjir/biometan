"""Reading cell values of workbook sheets (database and counterparty list).

python-calamine (fast, all formats), else pyxlsb (.xlsb) or openpyxl; both imported only when needed.
"""
from __future__ import annotations

from pathlib import Path


class StoreError(Exception):
    pass


def read_sheets(path: Path, names: list[str | None]) -> dict:
    """Cell values of workbook sheets: name (None = first sheet) -> (name in the file, rows).
    python-calamine (fast, all formats), else pyxlsb (.xlsb) or openpyxl."""
    path = Path(path)
    result = _read_calamine(path, names)
    if result is None:
        result = _read_xlsb(path, names) if path.suffix.lower() == ".xlsb" else _read_openpyxl(path, names)
    return result


def _pick(name: str | None, available: list[str], file_name: str) -> str:
    if name is None:
        if not available:
            raise StoreError(f"{file_name} has no sheets.")
        return available[0]
    return _match_sheet(name, available, file_name)


def _read_calamine(path: Path, names) -> dict | None:
    try:
        from python_calamine import CalamineWorkbook
    except ImportError:
        return None
    workbook = CalamineWorkbook.from_path(str(path))
    try:
        out = {}
        for name in names:
            actual = _pick(name, workbook.sheet_names, path.name)
            out[name] = (actual, workbook.get_sheet_by_name(actual).to_python(skip_empty_area=False))
        return out
    finally:
        getattr(workbook, "close", lambda: None)()


def _read_openpyxl(path: Path, names) -> dict:
    import openpyxl
    workbook = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        out = {}
        for name in names:
            actual = _pick(name, workbook.sheetnames, path.name)
            out[name] = (actual, [list(r) for r in workbook[actual].iter_rows(values_only=True)])
        return out
    finally:
        workbook.close()


def _read_xlsb(path: Path, names) -> dict:
    try:
        from pyxlsb import open_workbook
    except ImportError as exc:  # pragma: no cover
        raise StoreError("Reading .xlsb needs the 'pyxlsb' package.") from exc
    out = {}
    with open_workbook(str(path)) as workbook:
        for name in names:
            actual = _pick(name, workbook.sheets, path.name)
            matrix = []
            with workbook.get_sheet(actual) as sheet:
                for row in sheet.rows():
                    values = [None] * (max((c.c for c in row), default=-1) + 1)
                    for cell in row:
                        values[cell.c] = cell.v
                    matrix.append(values)
            out[name] = (actual, matrix)
    return out


def _match_sheet(name: str, available: list[str], file_name: str) -> str:
    if name in available:
        return name
    for candidate in available:
        if candidate.strip().casefold() == name.casefold():
            return candidate
    raise StoreError(f"Sheet '{name}' not found in {file_name}. "
                     f"Sheets in the file: {', '.join(available)}")
