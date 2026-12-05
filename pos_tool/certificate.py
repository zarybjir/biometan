"""Filling the ISCC PoS template (PoS_Template_4.0.xlsx).

The template contains form-control checkboxes and extended data validations that
openpyxl would drop. The workbook is therefore edited at XML level: only the
input cells of the 'PoS form' sheet and the two unlinked checkboxes change,
everything else is copied byte for byte.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

from .config import Settings
from .schema import P
from .util import fmt_date, is_blank, norm_key, to_float, to_int, to_text

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
SHEET_NAME = "PoS form"
MAX_LINES = 15

# Line table (section 1) and GHG table (section 2): first row, step 2
LINE_ROW0, GHG_ROW0 = 41, 87

# Unlinked checkboxes in the template, by control name
CHECKBOX_SAME_AS_SUPPLIER = "Check Box 15"
CHECKBOX_SAME_AS_RECIPIENT = "Check Box 16"


@dataclass
class CertificateData:
    cells: dict[str, object] = field(default_factory=dict)
    checkboxes: dict[str, bool] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _yes_no(value, default: str) -> str:
    key = norm_key(value)
    if key in ("yes", "y", "true", "ano", "1"):
        return "yes"
    if key in ("no", "n", "false", "ne", "0"):
        return "no"
    return default


def _eec_method(value, default: str) -> str:
    key = norm_key(value)
    if key.startswith("act"):
        return "Actual"
    if key.startswith("def") or key == "ddv":
        return "DDV"
    if key.startswith("nuts"):
        return "NUTSII"
    return default


def build_certificate_data(lines: list[dict], settings: Settings) -> CertificateData:
    """Map the PoS lines (one PoS number) to template cells."""
    if not lines:
        raise ValueError("No PoS lines to print.")
    if len(lines) > MAX_LINES:
        raise ValueError(f"The template holds at most {MAX_LINES} lines, PoS has {len(lines)}.")
    lines = sorted(lines, key=lambda r: to_int(r.get(P.LINE)) or 0)
    first = lines[0]
    data = CertificateData()
    cells = data.cells
    d = settings.default

    cells.update({
        "J4": to_text(first.get(P.NUMBER)),
        "J6": fmt_date(first.get(P.ISSUANCE)),
        "C10": to_text(first.get(P.SUPPLIER)),
        "O10": to_text(first.get(P.RECIPIENT)),
        "C13": to_text(first.get(P.SUPPLIER_ADDRESS)),
        "O13": to_text(first.get(P.RECIPIENT_ADDRESS)),
        "C18": to_text(first.get(P.CERTIFICATE)),
        "O18": to_text(first.get(P.CONTRACT)),
        "L20": to_text(first.get(P.DISPATCH_ADDRESS)),
        "L24": to_text(first.get(P.RECEIPT_ADDRESS)),
        "L28": to_text(first.get(P.DISPATCH_DATE)),
        "Q30": to_text(first.get(P.PRODUCTION_COUNTRY)),
        "Q32": fmt_date(first.get(P.START_OF_OPERATION)) or None,
        "H38": d("product_type"),
        "P77": to_text(first.get(P.SUBSIDIES)),
        "L79": d("chain_of_custody"),
    })
    if not cells["C18"]:
        data.warnings.append("Certificate number is empty - the PoS is not valid without it.")

    basis = (settings.get("certificate_quantity") or "LHV").upper()
    coefficient_default = d("hhv_lhv_coefficient")
    sn_values = [to_float(r.get(P.SN)) for r in lines]
    sn_known = [v for v in sn_values if v is not None]
    sn_sum = sum(sn_known)
    normalise = bool(sn_known) and abs(sn_sum - 1.0) > 1e-4
    if normalise:
        data.warnings.append(f"Sn of the lines sums to {sn_sum:.4f}; shares were normalised to 1.")

    for i, row in enumerate(lines):
        r = LINE_ROW0 + 2 * i
        lhv, hhv = to_float(row.get(P.LHV)), to_float(row.get(P.HHV))
        coefficient = to_float(row.get(P.COEFFICIENT)) or coefficient_default
        if basis == "HHV":
            quantity = hhv if hhv is not None else (lhv * coefficient if lhv is not None else None)
        else:
            quantity = lhv if lhv is not None else (hhv / coefficient if hhv is not None else None)
        cells.update({
            f"D{r}": round(quantity, 3) if quantity is not None else None,
            f"F{r}": to_text(row.get(P.FEEDSTOCK)),
            f"M{r}": to_text(row.get(P.ORIGIN_COUNTRY)),
            f"R{r}": _eec_method(row.get(P.EEC_METHOD), d("eec_method")),
            f"T{r}": _yes_no(row.get(P.ART29), d("art29")),
            f"W{r}": _yes_no(row.get(P.WASTE), d("waste_residue")),
            f"Y{r}": _yes_no(row.get(P.LOW_ILUC), d("low_iluc")),
            f"AA{r}": d("intermediate_crop"),
        })
        g = GHG_ROW0 + 2 * i
        sn = sn_values[i]
        if normalise and sn is not None:
            sn = sn / sn_sum
        cells.update({
            f"D{g}": to_float(row.get(P.EEC)) or 0.0,
            f"F{g}": to_float(row.get(P.EL)) or 0.0,
            f"I{g}": to_float(row.get(P.ETD_FEEDS)) or 0.0,
            f"K{g}": to_float(row.get(P.ESCA)) or 0.0,
            f"M{g}": round(sn, 6) if sn is not None else (1.0 if len(lines) == 1 else None),
        })

    # Common GHG values (taken from the first line)
    cells.update({
        "V87": to_float(first.get(P.ECCS)) or 0.0,
        "V89": to_float(first.get(P.ECCR)) or 0.0,
        "V91": to_float(first.get(P.EU)) or 0.0,
        "V93": to_float(first.get(P.EP)) or 0.0,
        "V95": to_float(first.get(P.ETD_PROD)) or 0.0,
    })
    is_default = norm_key(first.get(P.DEFAULT_OR_CALCULATED)).startswith("def")
    cells["AF82"], cells["AG82"] = is_default, not is_default
    if is_default:
        cells["V85"] = to_float(first.get(P.DEFAULT_EMISSIONS)) or to_float(first.get(P.CI))
    compression = to_float(first.get(P.COMPRESSION))
    use_compression = compression is not None and compression > 0
    cells["AF83"], cells["AG83"] = use_compression, not use_compression
    if use_compression:
        cells["V97"] = compression

    cells["AF73"] = bool(d("eu_red_compliant"))
    cells["AF75"] = _yes_no(first.get(P.ISCC_COMPLIANT), "no") == "yes"

    data.checkboxes[CHECKBOX_SAME_AS_SUPPLIER] = (
        not is_blank(cells["L20"]) and norm_key(cells["L20"]) == norm_key(cells["C13"]))
    data.checkboxes[CHECKBOX_SAME_AS_RECIPIENT] = (
        not is_blank(cells["L24"]) and norm_key(cells["L24"]) == norm_key(cells["O13"]))

    # Compare the template total with the CI stored in the database
    expected = to_float(first.get(P.CI))
    if not is_default and expected is not None:
        total = 0.0
        for i, row in enumerate(lines):
            g = GHG_ROW0 + 2 * i
            sn = cells.get(f"M{g}") or 0.0
            total += (cells[f"D{g}"] + cells[f"F{g}"] + cells[f"I{g}"] - cells[f"K{g}"]) * sn
        total += cells["V91"] + cells["V93"] + cells["V95"] - cells["V87"] - cells["V89"]
        total += compression if use_compression else 0.0
        if abs(total - expected) > 0.05:
            data.warnings.append(
                f"GHG values on the form give {total:.2f} gCO2eq/MJ, database CI is {expected:.2f}.")
    return data


# --------------------------------------------------------------- XML level
_CELL_RE = re.compile(r"([A-Z]+)(\d+)")


def _col_index(letters: str) -> int:
    index = 0
    for ch in letters:
        index = index * 26 + ord(ch) - 64
    return index


def _split(ref: str) -> tuple[int, int]:
    match = _CELL_RE.fullmatch(ref)
    if not match:
        raise ValueError(f"Bad cell reference {ref}")
    return int(match.group(2)), _col_index(match.group(1))


def _q(tag: str) -> str:
    return f"{{{NS}}}{tag}"


def _get_cell(sheet_data, ref: str):
    row_no, col_no = _split(ref)
    row_el = None
    for candidate in sheet_data.findall(_q("row")):
        number = int(candidate.get("r"))
        if number == row_no:
            row_el = candidate
            break
        if number > row_no:
            row_el = etree.Element(_q("row"), r=str(row_no))
            candidate.addprevious(row_el)
            break
    if row_el is None:
        row_el = etree.SubElement(sheet_data, _q("row"), r=str(row_no))
    for cell in row_el.findall(_q("c")):
        cell_row, cell_col = _split(cell.get("r"))
        if cell_col == col_no:
            return cell
        if cell_col > col_no:
            new = etree.Element(_q("c"), r=ref)
            cell.addprevious(new)
            return new
    return etree.SubElement(row_el, _q("c"), r=ref)


def _set_value(cell, value) -> None:
    for child in list(cell):
        cell.remove(child)
    if "t" in cell.attrib:
        del cell.attrib["t"]
    if value is None or value == "":
        return
    if isinstance(value, bool):
        cell.set("t", "b")
        etree.SubElement(cell, _q("v")).text = "1" if value else "0"
    elif isinstance(value, (int, float)):
        etree.SubElement(cell, _q("v")).text = repr(float(value)) if isinstance(value, float) else str(value)
    else:
        cell.set("t", "inlineStr")
        is_el = etree.SubElement(cell, _q("is"))
        t_el = etree.SubElement(is_el, _q("t"))
        t_el.text = str(value)
        t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def _resolve(base: str, target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    parts = base.split("/")[:-1]
    for piece in target.split("/"):
        if piece == "..":
            parts.pop()
        elif piece != ".":
            parts.append(piece)
    return "/".join(parts)


def _rels_path(part: str) -> str:
    folder, name = part.rsplit("/", 1)
    return f"{folder}/_rels/{name}.rels"


def fill_template(template: Path, output: Path, data: CertificateData) -> Path:
    template, output = Path(template), Path(output)
    with zipfile.ZipFile(template) as src:
        parts = {info.filename: src.read(info.filename) for info in src.infolist()}
        infos = src.infolist()

    workbook = etree.fromstring(parts["xl/workbook.xml"])
    sheet_rid = None
    for sheet in workbook.iter(_q("sheet")):
        if sheet.get("name") == SHEET_NAME:
            sheet_rid = sheet.get(f"{{{REL_NS}}}id")
    if sheet_rid is None:
        raise ValueError(f"Sheet '{SHEET_NAME}' not found in the template.")
    wb_rels = etree.fromstring(parts["xl/_rels/workbook.xml.rels"])
    sheet_part = None
    for rel in wb_rels:
        if rel.get("Id") == sheet_rid:
            sheet_part = _resolve("xl/workbook.xml", rel.get("Target"))
    sheet_xml = etree.fromstring(parts[sheet_part])
    sheet_data = sheet_xml.find(_q("sheetData"))

    for ref, value in data.cells.items():
        _set_value(_get_cell(sheet_data, ref), value)
    # Drop cached results so that every formula is recalculated on open
    for f_el in sheet_data.iter(_q("f")):
        cell = f_el.getparent()
        for v_el in cell.findall(_q("v")):
            cell.remove(v_el)
        if cell.get("t") in ("str", "b", "e", "n"):
            del cell.attrib["t"]
    parts[sheet_part] = etree.tostring(sheet_xml, xml_declaration=True, encoding="UTF-8", standalone=True)

    # Full recalculation when the file is opened
    calc = workbook.find(_q("calcPr"))
    if calc is None:
        calc = etree.SubElement(workbook, _q("calcPr"))
    calc.set("fullCalcOnLoad", "1")
    parts["xl/workbook.xml"] = etree.tostring(workbook, xml_declaration=True, encoding="UTF-8", standalone=True)

    if data.checkboxes:
        _set_checkboxes(parts, sheet_part, sheet_xml, data.checkboxes)

    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(f"~tmp_{output.name}")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in infos:
            dst.writestr(info, parts[info.filename])
    tmp.replace(output)
    return output


def _set_checkboxes(parts: dict, sheet_part: str, sheet_xml, states: dict[str, bool]) -> None:
    rels = {}
    rels_part = _rels_path(sheet_part)
    if rels_part in parts:
        for rel in etree.fromstring(parts[rels_part]):
            rels[rel.get("Id")] = (rel.get("Type"), _resolve(sheet_part, rel.get("Target")))
    vml_part = next((target for kind, target in rels.values() if kind.endswith("/vmlDrawing")), None)
    for control in sheet_xml.iter(_q("control")):
        name = control.get("name")
        if name not in states:
            continue
        checked = states[name]
        rid = control.get(f"{{{REL_NS}}}id")
        if rid in rels:
            prop_part = rels[rid][1]
            prop = etree.fromstring(parts[prop_part])
            if checked:
                prop.set("checked", "Checked")
            elif "checked" in prop.attrib:
                del prop.attrib["checked"]
            parts[prop_part] = etree.tostring(prop, xml_declaration=True, encoding="UTF-8", standalone=True)
        if vml_part and vml_part in parts:
            parts[vml_part] = _vml_checked(parts[vml_part], control.get("shapeId"), checked)


def _vml_checked(vml: bytes, shape_id: str, checked: bool) -> bytes:
    text = vml.decode("utf-8", errors="replace")
    marker = f'id="_x0000_s{shape_id}"'
    start = text.find(marker)
    if start < 0:
        return vml
    end = text.find("</v:shape>", start)
    block = text[start:end]
    block = re.sub(r"\s*<x:Checked>\d</x:Checked>", "", block)
    if checked:
        block = block.replace("</x:ClientData>", "<x:Checked>1</x:Checked></x:ClientData>")
    return (text[:start] + block + text[end:]).encode("utf-8")


# ------------------------------------------------------------------ public
def safe_filename(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", text).strip() or "PoS"


def generate(lines: list[dict], settings: Settings, output_dir: str | Path | None = None,
             pdf_jobs: list | None = None) -> tuple[Path, list[str]]:
    """Fill the template. With ``pdf_jobs`` (a list) the Excel PDF export runs in the background:
    (path, future) is appended and the function returns right after the xlsx is written."""
    template = settings.template()
    if not template.exists():
        raise FileNotFoundError(f"Template not found: {template}")
    folder = Path(output_dir or settings["output_dir"] or ".")
    data = build_certificate_data(lines, settings)
    number = to_text(lines[0].get(P.NUMBER)) or "PoS"
    path = fill_template(template, folder / f"{safe_filename(number)}.xlsx", data)
    warnings = list(data.warnings)
    mode = settings.get("pdf_export", "none")
    if mode == "excel" and pdf_jobs is not None:
        from . import excel_thread
        pdf_jobs.append((path, excel_thread.submit(_export_pdf_excel, path, path.with_suffix(".pdf"))))
    elif mode and mode != "none":
        try:
            export_pdf(path, mode)
        except Exception as exc:  # PDF is optional, the xlsx is the result
            warnings.append(f"PDF export failed: {exc}")
    return path, warnings


_EXCEL = None


def _excel_app():  # pragma: no cover - Windows + Excel only
    """One hidden Excel for all PDF exports of the session (starting Excel takes seconds)."""
    global _EXCEL
    import xlwings as xw
    if _EXCEL is not None:
        try:
            _EXCEL.books.count  # still alive?
            return _EXCEL
        except Exception:
            _EXCEL = None
    _EXCEL = xw.App(visible=False, add_book=False)
    _EXCEL.display_alerts = False
    _EXCEL.screen_updating = False
    return _EXCEL                     # closed by excel_thread.shutdown when the app ends


def close_excel() -> None:  # pragma: no cover - Windows + Excel only
    global _EXCEL
    if _EXCEL is not None:
        try:
            _EXCEL.quit()
        except Exception:
            pass
        _EXCEL = None


def export_pdf(xlsx: Path, mode: str) -> Path:
    pdf = xlsx.with_suffix(".pdf")
    if mode == "libreoffice":
        binary = shutil.which("soffice") or shutil.which("libreoffice")
        if not binary:
            raise RuntimeError("LibreOffice (soffice) not found.")
        subprocess.run([binary, "--headless", "--convert-to", "pdf", "--outdir", str(xlsx.parent), str(xlsx)],
                       check=True, capture_output=True, timeout=180)
        return pdf
    if mode == "excel":  # pragma: no cover - Windows + Excel only
        from . import excel_thread
        return excel_thread.call(_export_pdf_excel, xlsx, pdf)
    raise ValueError(f"Unknown PDF export mode: {mode}")


def _export_pdf_excel(xlsx: Path, pdf: Path) -> Path:  # pragma: no cover - Windows + Excel only
    app = _excel_app()
    book = app.books.open(str(xlsx), update_links=False, read_only=True)
    try:
        # ExportAsFixedFormat on the form sheet only; xlwings' to_pdf hides the other sheets,
        # which Excel refuses ("Unable to set the Visible property of the Worksheet class")
        book.api.Worksheets(SHEET_NAME).ExportAsFixedFormat(0, str(pdf))
    finally:
        book.close()
    if not pdf.exists():
        raise RuntimeError("Excel did not create the PDF file.")
    return pdf
