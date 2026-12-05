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
from .ooxml import REL_NS, full_calc_on_load, q, rels_path, resolve, set_value, sheet_parts, split_ref, to_xml, write_zip
from .schema import P
from .util import fmt_date, fmt_number, is_blank, norm_key, to_float, to_int, to_text, yes_no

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
    return {True: "yes", False: "no"}.get(yes_no(value), default)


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
        data.warnings.append(f"Sn of the lines sums to {fmt_number(sn_sum, 4)}; shares were normalised to 1.")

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
                f"GHG values on the form give {fmt_number(total, 2)} gCO2eq/MJ, "
                f"database CI is {fmt_number(expected, 2)}.")
    return data


# --------------------------------------------------------------- XML level
def _get_cell(sheet_data, ref: str):
    row_no, col_no = split_ref(ref)
    row_el = None
    for candidate in sheet_data.findall(q("row")):
        number = int(candidate.get("r"))
        if number == row_no:
            row_el = candidate
            break
        if number > row_no:
            row_el = etree.Element(q("row"), r=str(row_no))
            candidate.addprevious(row_el)
            break
    if row_el is None:
        row_el = etree.SubElement(sheet_data, q("row"), r=str(row_no))
    for cell in row_el.findall(q("c")):
        cell_col = split_ref(cell.get("r"))[1]
        if cell_col == col_no:
            return cell
        if cell_col > col_no:
            new = etree.Element(q("c"), r=ref)
            cell.addprevious(new)
            return new
    return etree.SubElement(row_el, q("c"), r=ref)


def fill_template(template: Path, output: Path, data: CertificateData) -> Path:
    template, output = Path(template), Path(output)
    with zipfile.ZipFile(template) as src:
        parts = {name: src.read(name) for name in src.namelist()}
    sheet_part = sheet_parts(parts["xl/workbook.xml"], parts["xl/_rels/workbook.xml.rels"]).get(SHEET_NAME)
    if not sheet_part or sheet_part not in parts:
        raise ValueError(f"Sheet '{SHEET_NAME}' not found in the template.")
    sheet_xml = etree.fromstring(parts[sheet_part])
    sheet_data = sheet_xml.find(q("sheetData"))

    for ref, value in data.cells.items():
        set_value(_get_cell(sheet_data, ref), value)
    # Drop cached results so that every formula is recalculated on open
    for f_el in sheet_data.iter(q("f")):
        cell = f_el.getparent()
        for v_el in cell.findall(q("v")):
            cell.remove(v_el)
        if cell.get("t") in ("str", "b", "e", "n"):
            del cell.attrib["t"]
    changed = {sheet_part: to_xml(sheet_xml)}
    workbook = etree.fromstring(parts["xl/workbook.xml"])
    full_calc_on_load(workbook)
    changed["xl/workbook.xml"] = to_xml(workbook)
    if data.checkboxes:
        changed.update(_set_checkboxes(parts, sheet_part, sheet_xml, data.checkboxes))
    output.parent.mkdir(parents=True, exist_ok=True)
    write_zip(template, output, changed)
    return output


def _set_checkboxes(parts: dict, sheet_part: str, sheet_xml, states: dict[str, bool]) -> dict[str, bytes]:
    """Changed parts (ctrlProps, VML) for the checkbox states."""
    changed: dict[str, bytes] = {}
    rels = {}
    if rels_path(sheet_part) in parts:
        for rel in etree.fromstring(parts[rels_path(sheet_part)]):
            rels[rel.get("Id")] = (rel.get("Type", ""), resolve(sheet_part, rel.get("Target", "")))
    vml_part = next((target for kind, target in rels.values() if kind.endswith("/vmlDrawing")), None)
    for control in sheet_xml.iter(q("control")):
        name = control.get("name")
        if name not in states:
            continue
        checked = states[name]
        rid = control.get(f"{{{REL_NS}}}id")
        if rid in rels and rels[rid][1] in parts:
            prop_part = rels[rid][1]
            prop = etree.fromstring(changed.get(prop_part, parts[prop_part]))
            if checked:
                prop.set("checked", "Checked")
            else:
                prop.attrib.pop("checked", None)
            changed[prop_part] = to_xml(prop)
        if vml_part and vml_part in parts:
            changed[vml_part] = _vml_checked(changed.get(vml_part, parts[vml_part]), control.get("shapeId"), checked)
    return changed


def _vml_checked(vml: bytes, shape_id: str, checked: bool) -> bytes:
    text = vml.decode("utf-8", errors="replace")
    start = text.find(f'id="_x0000_s{shape_id}"')
    if start < 0:
        return vml
    end = text.find("</v:shape>", start)
    if end < 0:
        raise ValueError(f"Checkbox shape {shape_id} in the template is not complete.")
    block = re.sub(r"\s*<x:Checked>\d</x:Checked>", "", text[start:end])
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
    from .excel_thread import excel_app
    book = excel_app().books.open(str(xlsx), update_links=False, read_only=True)
    try:
        # ExportAsFixedFormat on the form sheet only; xlwings' to_pdf hides the other sheets,
        # which Excel refuses ("Unable to set the Visible property of the Worksheet class")
        book.api.Worksheets(SHEET_NAME).ExportAsFixedFormat(0, str(pdf))
    finally:
        book.close()
    if not pdf.exists():
        raise RuntimeError("Excel did not create the PDF file.")
    return pdf
