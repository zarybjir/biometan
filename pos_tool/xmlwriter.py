"""Write changed rows straight into the XML of an .xlsx/.xlsm workbook (no Excel, no openpyxl).

An .xlsx file is a zip of XML parts. Only the worksheet parts of the changed sheets are parsed and
rewritten, and only the rows whose content changed; every other part (styles, other sheets, shared
strings, drawings, validations, macros) is copied byte for byte.

- only the cells listed by ``Sheet.changes`` are written (``SheetOps``)
- a cell keeps its style; a new row takes the styles of the row above
- text is written as an inline string (the shared string table is not touched)
- dates are written as Excel serial numbers (the cell's number format shows them as dates)
- formula columns keep their formula; the cached value is updated, new rows get the formula
- the workbook is recalculated when Excel opens it (fullCalcOnLoad), calcChain.xml is dropped
- auto filter range, its defined name and the sheet dimension grow with the data

The new file is written next to the database and then replaces it (one rename).
"""
from __future__ import annotations

import math
import re
import zipfile

from lxml import etree

from .ooxml import (column_index, column_letter, full_calc_on_load, q, set_value,
                    sheet_parts, to_xml, write_zip)
from .writers import SheetOps

_C, _V, _F, _ROW = q("c"), q("v"), q("f"), q("row")
_REF = re.compile(r"^\$?([A-Z]+)\$?(\d+)$")


class XmlWriterError(Exception):
    """The workbook cannot be written safely this way; another writer is used."""


def _set_formula(cell, formula: str, cached) -> None:
    """Keep an existing formula (also a shared one), else write ``formula``; update the cached value."""
    f = cell.find(_F)
    for child in list(cell):
        if child is not f:
            cell.remove(child)
    cell.attrib.pop("t", None)
    if f is None:
        f = etree.SubElement(cell, _F)
        f.text = formula
    if isinstance(cached, (int, float)) and not isinstance(cached, bool) and math.isfinite(cached):
        etree.SubElement(cell, _V).text = repr(float(cached))


_LETTERS: dict[str, int] = {}


def _cell_column(cell) -> int:
    ref = cell.get("r") or ""
    letters = ref.rstrip("0123456789").lstrip("$")
    if not letters or not letters.isalpha() or len(letters) == len(ref):
        raise XmlWriterError("A cell without a reference was found; the file is written by Excel instead.")
    number = _LETTERS.get(letters)
    if number is None:
        number = _LETTERS[letters] = column_index(letters)
    return number


_ROW_START = re.compile(rb'<row\b[^>]*?\br="(\d+)"[^>]*?(/?)>')
_XMLNS = re.compile(rb'\sxmlns(?::[\w.-]+)?="[^"]*"')


class _Sheet:
    """A worksheet part. Only the rows that are written are parsed (lxml); every other row is
    kept as the original bytes, so a big sheet is not parsed or re-serialised as a whole."""

    def __init__(self, data: bytes):
        root = re.search(rb"<(?:\w+:)?worksheet\b[^>]*>", data)
        opening = re.search(rb"<sheetData\b[^>]*?(/?)>", data)
        if root is None or opening is None:
            raise XmlWriterError("Worksheet without sheetData.")
        if opening.group(1):                                   # <sheetData/>
            self.head = data[:opening.start()] + b"<sheetData>"
            body = b""
            self.tail = b"</sheetData>" + data[opening.end():]
        else:
            close = data.find(b"</sheetData>", opening.end())
            if close < 0:
                raise XmlWriterError("Worksheet XML is not complete.")
            self.head = data[:opening.end()]
            body = data[opening.end():close]
            self.tail = data[close:]
        if b"<x:" in data[:200] or re.match(rb"<\w+:worksheet", root.group(0)):
            raise XmlWriterError("Worksheet with prefixed element names; the file is written by Excel instead.")
        self.wrap_open = b"<wrap" + b"".join(_XMLNS.findall(root.group(0))) + b">"
        self.body = body
        self.spans: dict[int, tuple[int, int]] = {}            # row -> (start, end) in body
        position, previous = 0, 0
        while True:
            match = _ROW_START.search(body, position)
            if match is None:
                break
            number = int(match.group(1))
            if number <= previous:
                raise XmlWriterError("Rows of the worksheet are not in order.")
            previous = number
            if match.group(2):
                end = match.end()
            else:
                end = body.find(b"</row>", match.end())
                if end < 0:
                    raise XmlWriterError("Worksheet XML is not complete.")
                end += len(b"</row>")
            self.spans[number] = (match.start(), end)
            position = end
        if body.count(b"<row") != len(self.spans):
            raise XmlWriterError("A row without a number was found; the file is written by Excel instead.")
        self.parsed: dict[int, etree._Element] = {}            # row -> parsed wrapper element
        self._cells: dict[int, dict[int, etree._Element]] = {}

    # ------------------------------------------------------------ rows
    def has_row(self, number: int) -> bool:
        return number in self.spans or number in self.parsed

    def _parse(self, fragment: bytes) -> etree._Element:
        return etree.fromstring(self.wrap_open + fragment + b"</wrap>")

    def get_row(self, number: int):
        wrapper = self.parsed.get(number)
        if wrapper is None:
            if number not in self.spans:
                return None
            start, end = self.spans[number]
            wrapper = self.parsed[number] = self._parse(self.body[start:end])
        return wrapper[0]

    def cells_of(self, number: int) -> dict[int, etree._Element]:
        cells = self._cells.get(number)
        if cells is None:
            row = self.get_row(number)
            cells = {} if row is None else {_cell_column(c): c for c in row.findall(_C)}
            self._cells[number] = cells
        return cells

    def row(self, number: int, template: int | None) -> etree._Element:
        existing = self.get_row(number)
        if existing is not None:
            existing.attrib.pop("spans", None)        # column span hint; cells may be added
            return existing
        wrapper = self._parse(b"")
        row = etree.SubElement(wrapper, _ROW)
        source = self.get_row(template) if template else None
        if source is not None:
            for key, value in source.attrib.items():
                if key not in ("r", "spans"):
                    row.set(key, value)
        row.set("r", str(number))
        self.parsed[number] = wrapper
        self._cells[number] = {}
        return row

    def cell(self, row: etree._Element, number: int, column: int, template_row: int | None):
        cells = self.cells_of(number)
        found = cells.get(column)
        if found is not None:
            return found
        new = etree.Element(_C)
        later = [c for c in cells if c > column]
        if later:
            cells[min(later)].addprevious(new)
        else:
            row.append(new)
        new.set("r", f"{column_letter(column)}{number}")
        style = self._style_above(column, template_row)
        if style is not None:
            new.set("s", style)
        elif row.get("s") and row.get("customFormat") == "1":
            new.set("s", row.get("s"))
        cells[column] = new
        return new

    def _style_above(self, column: int, template_row: int | None) -> str | None:
        if not template_row or not self.has_row(template_row):
            return None
        cell = self.cells_of(template_row).get(column)
        return cell.get("s") if cell is not None else None

    def existing_cell(self, number: int, column: int):
        if not self.has_row(number):
            return None
        return self.cells_of(number).get(column)

    def check_shared(self, number: int, column: int, touched: set[tuple[int, int]]) -> None:
        """Overwriting the master of a shared formula breaks its other cells unless they go too."""
        if number not in self.spans:
            return
        start, end = self.spans[number]
        if b'ref="' not in self.body[start:end] or b'shared' not in self.body[start:end]:
            return                                             # quick test without parsing
        cell = self.existing_cell(number, column)
        f = cell.find(_F) if cell is not None else None
        if f is None or f.get("t") != "shared" or not f.get("ref"):
            return
        first, _, last = f.get("ref").partition(":")
        a, b = _REF.match(first), _REF.match(last or first)
        if a is None or b is None:
            raise XmlWriterError(f"Cell {column_letter(column)}{number}: unknown shared formula range.")
        for r in range(int(a.group(2)), int(b.group(2)) + 1):
            for c in range(column_index(a.group(1)), column_index(b.group(1)) + 1):
                if (r, c) not in touched and self.existing_cell(r, c) is not None:
                    raise XmlWriterError(f"Cell {column_letter(column)}{number} holds a shared formula used by "
                                         "other cells; the file is written by Excel instead.")

    def extend_refs(self, old_end: int, new_end: int, width: int) -> None:
        if new_end > old_end:
            def dimension(match):
                ref = match.group(1).decode()
                start = ref.split(":")[0] or "A1"
                end = ref.split(":")[1] if ":" in ref else ref
                m = _REF.match(end)
                last_col = m.group(1) if m else column_letter(width)
                last_row = max(int(m.group(2)) if m else 0, new_end)
                return f'<dimension ref="{start}:{last_col}{last_row}"'.encode()
            self.head = re.sub(rb'<dimension ref="([^"]*)"', dimension, self.head, count=1)

        def auto(match):
            return f'<autoFilter ref="{_move_end(match.group(1).decode(), old_end, new_end)}"'.encode()
        self.tail = re.sub(rb'<autoFilter ref="([^"]*)"', auto, self.tail, count=1)

    def _serialize(self, number: int) -> bytes:
        text = etree.tostring(self.parsed[number], encoding="UTF-8")
        text = text[text.index(b">") + 1:]                     # drop <wrap ...> (it holds the xmlns)
        return text[:text.rindex(b"</wrap>")] if text.endswith(b"</wrap>") else b""

    def to_bytes(self) -> bytes:
        if not self.parsed:
            return self.head + self.body + self.tail
        parts, position = [], 0
        numbers = sorted(set(self.spans) | set(self.parsed))
        for number in numbers:
            span = self.spans.get(number)
            if span is not None:
                parts.append(self.body[position:span[0]])
                position = span[1]
            if number in self.parsed:
                parts.append(self._serialize(number))
            else:
                parts.append(self.body[span[0]:span[1]])
        parts.append(self.body[position:])
        return self.head + b"".join(parts) + self.tail


def _move_end(ref: str, old_end: int, new_end: int) -> str:
    """A1:BA2598 -> A1:BA<new_end> when the range ended at the old data end."""
    if ":" not in ref:
        return ref
    start, end = ref.split(":", 1)
    match = re.match(r"^(\$?[A-Z]+\$?)(\d+)$", end)
    if match and int(match.group(2)) == old_end and new_end > 0:
        return f"{start}:{match.group(1)}{new_end}"
    return ref


def apply_ops(sheet: _Sheet, plan: SheetOps) -> None:
    """Carry out the cell operations of one sheet."""
    first = plan.header_row + 1
    # cells whose content is replaced (a formula cell that stays keeps its formula)
    touched = {(op.row, op.col + 1) for op in plan.ops if op.formula is None}
    for number, column in touched:
        sheet.check_shared(number, column, touched)
    for op in plan.ops:
        number, column = op.row, op.col + 1
        template = number - 1 if number > first else None
        if op.formula is None and op.value is None:
            cell = sheet.existing_cell(number, column)
            if cell is not None:
                set_value(cell, None)
            continue
        row = sheet.row(number, template)
        cell = sheet.cell(row, number, column, template)
        if op.formula is not None:
            _set_formula(cell, op.formula, op.value)
        else:
            set_value(cell, op.value)
    sheet.extend_refs(plan.old_end, plan.new_end, plan.width)


def write(path: str, plans: list[SheetOps]) -> None:
    """Apply the cell operations to the workbook at ``path`` (the new file replaces it)."""
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        workbook_xml = archive.read("xl/workbook.xml")
        rels_xml = archive.read("xl/_rels/workbook.xml.rels")
        parts = sheet_parts(workbook_xml, rels_xml)
        by_name = {n.casefold(): n for n in parts}
        changed: dict[str, bytes] = {}
        ends: dict[str, tuple[int, int]] = {}
        for plan in plans:
            actual = by_name.get(plan.sheet_name.casefold())
            if actual is None or parts[actual] not in names:
                raise XmlWriterError(f"Sheet '{plan.sheet_name}' not found in the workbook.")
            sheet = _Sheet(archive.read(parts[actual]))
            apply_ops(sheet, plan)
            changed[parts[actual]] = sheet.to_bytes()
            ends[actual] = (plan.old_end, plan.new_end)

        workbook = etree.fromstring(workbook_xml)
        full_calc_on_load(workbook)
        sheets = list(workbook.iter(q("sheet")))
        for name in workbook.iter(q("definedName")):
            if name.get("name") == "_xlnm._FilterDatabase" and name.get("localSheetId") is not None:
                index = int(name.get("localSheetId"))
                if index < len(sheets) and sheets[index].get("name") in ends:
                    old_end, new_end = ends[sheets[index].get("name")]
                    name.text = _move_end(name.text or "", old_end, new_end)
        changed["xl/workbook.xml"] = to_xml(workbook)
        drop = {"xl/calcChain.xml"} & names
        if drop:
            rels = etree.fromstring(rels_xml)
            for rel in list(rels):
                if rel.get("Target", "").endswith("calcChain.xml"):
                    rels.remove(rel)
            changed["xl/_rels/workbook.xml.rels"] = to_xml(rels)
            types = etree.fromstring(archive.read("[Content_Types].xml"))
            for override in list(types):
                if override.get("PartName") == "/xl/calcChain.xml":
                    types.remove(override)
            changed["[Content_Types].xml"] = to_xml(types)
    write_zip(path, path, changed, drop)
