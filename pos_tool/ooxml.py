"""Helpers for the XML inside .xlsx/.xlsm files, shared by the database writer and the PoS template."""
from __future__ import annotations

import math
import os
import posixpath
import re
import zipfile
from datetime import date, datetime, time, timedelta

from lxml import etree

from .util import EXCEL_EPOCH

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_REF = re.compile(r"^\$?([A-Z]+)\$?(\d+)$")


def q(tag: str) -> str:
    return f"{{{NS}}}{tag}"


def column_letter(index: int) -> str:
    """1-based column index -> letters."""
    letters = ""
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def column_index(letters: str) -> int:
    """Letters -> 1-based column index."""
    number = 0
    for char in letters.lstrip("$"):
        number = number * 26 + ord(char) - 64
    return number


def split_ref(ref: str) -> tuple[int, int]:
    """'B12' -> (row 12, column 2)."""
    match = _REF.match(ref)
    if match is None:
        raise ValueError(f"Bad cell reference {ref}")
    return int(match.group(2)), column_index(match.group(1))


def serial(value) -> float:
    """Excel serial number of a date, datetime, time or duration."""
    if isinstance(value, timedelta):
        return value.total_seconds() / 86400
    if isinstance(value, time):
        return (value.hour * 3600 + value.minute * 60 + value.second) / 86400
    if not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day)
    delta = value - EXCEL_EPOCH
    return delta.days + delta.seconds / 86400 + delta.microseconds / 86400e6


def set_value(cell, value) -> None:
    """Value of a cell element, keeping its style (s) and nothing else."""
    for child in list(cell):
        cell.remove(child)
    cell.attrib.pop("t", None)
    if value is None or (isinstance(value, str) and value == ""):
        return
    if isinstance(value, bool):
        cell.set("t", "b")
        etree.SubElement(cell, q("v")).text = "1" if value else "0"
    elif isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return
        etree.SubElement(cell, q("v")).text = repr(value) if isinstance(value, float) else str(value)
    elif isinstance(value, (datetime, date, time, timedelta)):
        etree.SubElement(cell, q("v")).text = repr(serial(value))
    else:
        text = str(value)
        cell.set("t", "inlineStr")
        node = etree.SubElement(etree.SubElement(cell, q("is")), q("t"))
        node.text = text
        if text != text.strip() or "\n" in text:
            node.set(XML_SPACE, "preserve")


def resolve(base: str, target: str) -> str:
    """Target of a relationship of part ``base`` -> path inside the zip."""
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(posixpath.dirname(base), target))


def rels_path(part: str) -> str:
    folder, name = posixpath.split(part)
    return f"{folder}/_rels/{name}.rels"


def sheet_parts(workbook_xml: bytes, rels_xml: bytes) -> dict[str, str]:
    """Sheet name -> worksheet part path."""
    targets = {rel.get("Id"): resolve("xl/workbook.xml", rel.get("Target", ""))
               for rel in etree.fromstring(rels_xml).findall(f"{{{PKG_REL_NS}}}Relationship")}
    return {sheet.get("name"): targets.get(sheet.get(f"{{{REL_NS}}}id"), "")
            for sheet in etree.fromstring(workbook_xml).iter(q("sheet"))}


# Children of <workbook> that the schema puts after <calcPr>
_AFTER_CALC = ("oleSize", "customWorkbookViews", "pivotCaches", "smartTagPr", "smartTagTypes",
               "webPublishing", "fileRecoveryPr", "webPublishObjects", "extLst")


def full_calc_on_load(workbook) -> None:
    """Excel recalculates every formula when it opens the file."""
    calc = workbook.find(q("calcPr"))
    if calc is None:
        calc = etree.Element(q("calcPr"))
        later = next((child for child in workbook if etree.QName(child).localname in _AFTER_CALC), None)
        if later is None:
            workbook.append(calc)
        else:
            later.addprevious(calc)
    calc.set("fullCalcOnLoad", "1")


def to_xml(element) -> bytes:
    return etree.tostring(element, xml_declaration=True, encoding="UTF-8", standalone=True)


def write_zip(source: str | os.PathLike, output: str | os.PathLike, changed: dict[str, bytes],
              drop=frozenset()) -> None:
    """Copy the zip ``source`` with some parts replaced or dropped. The copy is written next to
    ``output`` and then renamed to it (``output`` may be ``source``)."""
    output = os.fspath(output)
    tmp = os.path.join(os.path.dirname(output) or ".", f"~tmp_{os.path.basename(output)}")
    try:
        with zipfile.ZipFile(source) as archive, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as result:
            for info in archive.infolist():
                if info.filename in drop:
                    continue
                if info.filename in changed:
                    new = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                    new.compress_type = zipfile.ZIP_DEFLATED
                    result.writestr(new, changed[info.filename])
                else:
                    result.writestr(info, archive.read(info.filename))
        os.replace(tmp, output)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
