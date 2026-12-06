"""Settings tab."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QScrollArea, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from ..domain import register, transfer
from ..util import clean_path
from . import layout as window_layout
from .dialogs import DiagnosticsDialog
from .documents import open_path
from .state import AppState
from .widgets import button


class PathField(QWidget):
    picked = Signal(str)

    def __init__(self, mode: str, file_filter: str = "", parent=None):
        super().__init__(parent)
        self.mode = mode
        self.file_filter = file_filter
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit()
        browse = button("Browse...")
        layout.addWidget(self.edit, 1)
        layout.addWidget(browse)
        browse.clicked.connect(self.browse)

    def browse(self) -> None:
        start = self.edit.text() or str(Path.home())
        if self.mode == "dir":
            path = QFileDialog.getExistingDirectory(self, "Select folder", start)
        else:
            path, _ = QFileDialog.getOpenFileName(self, "Select file", start, self.file_filter)
        if path:
            self.edit.setText(path)
            self.picked.emit(path)

    def text(self) -> str:
        return clean_path(self.edit.text())

    def setText(self, text: str) -> None:
        self.edit.setText(text or "")


EXCEL_FILTER = "Excel (*.xlsb *.xlsx *.xlsm);;All files (*)"


class SettingsTab(QWidget):
    def __init__(self, state: AppState, on_theme=None, parent=None):
        super().__init__(parent)
        self.state = state
        self.on_theme = on_theme
        outer = QVBoxLayout(self)
        body = QHBoxLayout()
        outer.addLayout(body, 1)
        # categories on the left, one page per category on the right
        self.nav = QListWidget()
        self.nav.setObjectName("settingsNav")
        self.nav.setFixedWidth(220)
        self.pages = QStackedWidget()
        body.addWidget(self.nav)
        body.addWidget(self.pages, 1)
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)

        database = QGroupBox("Database")
        f = QFormLayout(database)
        self.database = PathField("file", EXCEL_FILTER)
        self.template = PathField("file", "Excel (*.xlsx)")
        self.output = PathField("dir")
        self.archive = PathField("dir")
        self.archive.setToolTip("Folder with the PoS documents and invoices. Searched in <year>/<month> and "
                                "<month> subfolders by the PoS or invoice number in the file name.")
        self.contract_archive = PathField("dir")
        self.contract_archive.setToolTip("Folder with the contracts. Searched in <year> subfolders by the "
                                         "contract number (ours or the counterparty's) in the file name.")
        self.import_code = PathField("dir")
        self.import_code.setToolTip("Folder with the code reading incoming PoS documents (Python modules "
                                    "that register readers). Loaded by the Import tab; see docs/IMPORT.md.")
        self.backup = PathField("dir")
        self.keep = QSpinBox()
        self.keep.setRange(0, 1000)
        self.keep.setMaximumWidth(120)
        self.save_method = QComboBox()
        self.save_method.addItems(["auto", "xml", "sql", "excel", "openpyxl"])
        self.save_method.setToolTip(
            "auto: .xlsx/.xlsm directly in the file XML (Excel through Excel when the file is open there);\n"
            "      .xlsb through Excel (changed rows, hidden Excel kept running), SQL if Excel is not available.\n"
            "xml: changed rows straight into the .xlsx/.xlsm file, no Excel needed.\n"
            "sql: ACE OLEDB provider (part of Office).\nexcel: through Excel (xlwings).\n"
            "openpyxl: rewrites the whole file, .xlsx only.")
        f.addRow("Database (Biomethane Register):", self.database)
        self.db_status = QLabel()
        self.db_status.setWordWrap(True)
        self.db_status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        load_db = button("Load database", variant="primary")
        load_db.setToolTip("Save the path and load the database now")
        status_row = QHBoxLayout()
        status_row.addWidget(self.db_status, 1)
        status_row.addWidget(load_db)
        f.addRow("", status_row)
        load_db.clicked.connect(self.load_database)
        self.database.picked.connect(lambda *_: self.load_database())
        self.database.edit.returnPressed.connect(self.load_database)
        f.addRow("Backup folder:", self.backup)
        f.addRow("Backups to keep:", self.keep)
        f.addRow("Save method:", self.save_method)
        self.change_log = QCheckBox("Record every saved change (time, user, action, old and new value)")
        self.change_log_path = PathField("file", "CSV (*.csv);;All files (*)")
        self.change_log_path.edit.setPlaceholderText("<database name>_changes.csv next to the database")
        open_log = button("Open change log", tooltip="Open the change log (CSV, e.g. in Excel)")
        open_log.clicked.connect(self.open_change_log)
        hint = QLabel("Without a backup folder, backups go to '_backup_pos_tool' next to the database. "
                      "Saving .xlsb needs Excel and xlwings; .xlsx/.xlsm is saved directly into the file "
                      "(fastest, Excel not needed).")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        f.addRow("", hint)
        f.addRow("Change log:", self.change_log)
        f.addRow("Change log file:", self.change_log_path)
        log_row = QHBoxLayout()
        log_row.addWidget(open_log)
        log_row.addStretch(1)
        f.addRow("", log_row)

        files = QGroupBox("Certificate files")
        ff = QFormLayout(files)
        ff.addRow("PoS template:", self.template)
        ff.addRow("Output folder for certificates:", self.output)
        ff.addRow("Certificate documents (archive):", self.archive)
        ff.addRow("Contracts (archive):", self.contract_archive)
        ff.addRow("Import readers (code folder):", self.import_code)

        parties = QGroupBox("Counterparty list")
        p = QFormLayout(parties)
        self.cp_path = PathField("file", EXCEL_FILTER + ";;CSV (*.csv)")
        self.cp_sheet = QLineEdit()
        self.cp_sheet.setPlaceholderText("first sheet")
        self.cp_header = QSpinBox()
        self.cp_header.setRange(1, 100)
        self.cp_header.setMaximumWidth(120)
        self.cp_columns = {key: QLineEdit() for key in ("name", "code", "address", "certificate", "valid_to")}
        p.addRow("File:", self.cp_path)
        p.addRow("Sheet:", self.cp_sheet)
        p.addRow("Header row:", self.cp_header)
        labels = {"name": "Column - name", "code": "Column - code / short name", "address": "Column - address",
                  "certificate": "Column - certificate number", "valid_to": "Column - certificate valid to"}
        for key, widget in self.cp_columns.items():
            p.addRow(labels[key] + ":", widget)
        self.cp_status = QLabel()
        self.cp_status.setObjectName("muted")
        self.cp_status.setWordWrap(True)
        p.addRow("", self.cp_status)

        entities = QGroupBox("Own entities (outgoing PoS)")
        self.entity_form = e = QFormLayout(entities)
        self.entity_fields: list[tuple[QLineEdit, QLineEdit, QLineEdit]] = []
        self.default_entity = QComboBox()
        self.default_entity.setEditable(True)
        e.addRow("Entity for contracts without Entity:", self.default_entity)
        note = QLabel("The code is compared with Contracts.Entity ignoring case, spaces and punctuation; "
                      "the name is accepted as well. Pattern fields: {yyyy}, {yy}, {mm} from the date of "
                      "issuance, {seq} = next free number.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        e.addRow("", note)

        output = QGroupBox("Outgoing PoS")
        o = QFormLayout(output)
        missing_values = QGroupBox("Defaults for values missing on the PoS")
        m = QFormLayout(missing_values)
        prices = QGroupBox("Price calculation")
        pr = QFormLayout(prices)
        volumes = QGroupBox("Volumes")
        v = QFormLayout(volumes)
        self.pricing = {}
        for key, label, tip in (
                ("ci_decimals", "Weighted CI rounded to [decimals]:", "CI of the tranche as used for the price"),
                ("slider_decimals", "Slider rounded to [decimals]:",
                 "Slider = (CI_Base - CI) x Price_Step, the price change in EUR/MWh"),
                ("price_decimals", "Unit price rounded to [decimals]:", "")):
            spin = QSpinBox()
            spin.setRange(0, 6)
            spin.setMaximumWidth(120)
            spin.setToolTip(tip)
            self.pricing[key] = spin
            pr.addRow(label, spin)
        formula = QLabel("Unit price = Price_Base + slider, slider = (CI_Base - CI) x Price_Step.")
        formula.setObjectName("muted")
        formula.setWordWrap(True)
        pr.addRow("", formula)
        self.quantity = QComboBox()
        self.quantity.addItems(["LHV", "HHV"])
        self.pdf = QComboBox()
        self.pdf.addItems(["none", "excel", "libreoffice"])
        self.coefficient = QDoubleSpinBox()
        self.coefficient.setDecimals(4)
        self.coefficient.setRange(0.5, 2)
        self.tolerance = QDoubleSpinBox()
        self.tolerance.setDecimals(3)
        self.tolerance.setRange(0, 1000)
        self.tolerance_pct = QDoubleSpinBox()
        self.tolerance_pct.setDecimals(2)
        self.tolerance_pct.setRange(0, 100)
        self.tolerance_pct.setSuffix(" %")
        for spin in (self.coefficient, self.tolerance, self.tolerance_pct):
            spin.setMaximumWidth(160)
        self.product = QLineEdit()
        self.custody = QLineEdit()
        self.eu_red = QCheckBox("EU RED compliant material")
        self.eec_method = QComboBox()
        self.eec_method.addItems(["Actual", "DDV", "NUTSII"])
        self.yes_no = {}
        for key in ("art29", "waste_residue", "low_iluc", "intermediate_crop"):
            combo = QComboBox()
            combo.addItems(["yes", "no"])
            self.yes_no[key] = combo
        o.addRow("Quantity printed on PoS:", self.quantity)
        o.addRow("PDF export:", self.pdf)
        v.addRow("HHV/LHV coefficient:", self.coefficient)
        v.addRow("Preliminary tranche volume tolerance [MWh]:", self.tolerance)
        v.addRow("Preliminary tranche volume tolerance [%]:", self.tolerance_pct)
        tolerance_note = QLabel("A real tranche replaces the first preliminary tranche without asking when the "
                                "volumes differ by up to the larger of the two tolerances (0 = not used).")
        tolerance_note.setWordWrap(True)
        tolerance_note.setObjectName("muted")
        v.addRow("", tolerance_note)
        m.addRow("Type of product:", self.product)
        m.addRow("Chain of custody:", self.custody)
        m.addRow("", self.eu_red)
        m.addRow("Eec GHG method:", self.eec_method)
        m.addRow("Fulfils Art. 29 RED:", self.yes_no["art29"])
        m.addRow("Waste / residue:", self.yes_no["waste_residue"])
        m.addRow("Low ILUC risk:", self.yes_no["low_iluc"])
        m.addRow("Intermediate crop:", self.yes_no["intermediate_crop"])

        general = QGroupBox("Application")
        g = QFormLayout(general)
        self.theme = QComboBox()
        self.theme.addItems(["light", "dark"])
        self.email = QLineEdit()
        self.email.setPlaceholderText("for reports (not used yet)")
        g.addRow("Appearance:", self.theme)
        g.addRow("Report e-mail:", self.email)
        self.settings_file = QLabel()
        self.settings_file.setObjectName("muted")
        g.addRow("Settings file:", self.settings_file)
        diag = button("Run diagnostics", tooltip="Tests saving, certificate and PDF on a temporary copy "
                                                 "of the database and shows a report with times")
        diag.clicked.connect(self.run_diagnostics)
        g.addRow("Self-test:", diag)
        layout_row = QHBoxLayout()
        save_layout = button("Save layout", tooltip="Remember window size, panel widths, column widths "
                                                    "and filters; used at the next start")
        reset_layout = button("Reset layout", tooltip="Default panel widths, no filters; "
                                                      "the saved layout is removed")
        save_layout.clicked.connect(self.save_layout)
        reset_layout.clicked.connect(self.reset_layout)
        layout_row.addWidget(save_layout)
        layout_row.addWidget(reset_layout)
        layout_row.addStretch(1)
        self.layout_label = QLabel()
        self.layout_label.setObjectName("muted")
        layout_row.addWidget(self.layout_label)
        g.addRow("Layout:", layout_row)
        self._show_layout_state()

        for title, groups in (("Database", [database]),
                              ("Certificates", [files, output, missing_values]),
                              ("Own entities", [entities]),
                              ("Counterparty list", [parties]),
                              ("Prices and volumes", [prices, volumes]),
                              ("Application", [general])):
            self._add_page(title, groups)
        self.nav.setCurrentRow(0)

        buttons = QHBoxLayout()
        self.save_btn = button("Save settings", variant="primary")
        self.revert_btn = button("Revert")
        self.reload_btn = button("Reload data")
        buttons.addWidget(self.save_btn)
        buttons.addWidget(self.revert_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.reload_btn)
        outer.addLayout(buttons)
        self.save_btn.clicked.connect(lambda: self.save())
        self.revert_btn.clicked.connect(self.load)
        self.reload_btn.clicked.connect(self.state.reload)
        state.data_changed.connect(self.update_status)
        self._loading = False
        self.load()                     # also creates the entity fields (connected there)
        entity_edits = {id(w) for fields in self.entity_fields for w in fields}
        for widget in self.findChildren(QLineEdit):
            if id(widget) not in entity_edits:
                widget.textEdited.connect(self._mark_dirty)
        for widget in self.findChildren(QComboBox):
            widget.activated.connect(self._mark_dirty)
            if widget.isEditable():
                widget.editTextChanged.connect(self._mark_dirty)
        for widget in self.findChildren(QSpinBox) + self.findChildren(QDoubleSpinBox):
            widget.valueChanged.connect(self._mark_dirty)
        for widget in self.findChildren(QCheckBox):
            widget.toggled.connect(self._mark_dirty)

    def _add_page(self, title: str, groups: list[QGroupBox]) -> None:
        host = QWidget()
        column = QVBoxLayout(host)
        for group in groups:
            column.addWidget(group)
        column.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(host)
        self.pages.addWidget(scroll)
        item = QListWidgetItem(title)
        item.setSizeHint(QSize(0, 38))
        self.nav.addItem(item)

    def show_page(self, title: str) -> None:
        items = self.nav.findItems(title, Qt.MatchExactly)
        if items:
            self.nav.setCurrentItem(items[0])

    def _mark_dirty(self, *_):
        if not self._loading:
            self.dirty = True

    def _entity_rows(self, count: int) -> None:
        """Fields for ``count`` entities (all configured ones plus one empty)."""
        while len(self.entity_fields) < count:
            index = len(self.entity_fields)
            code_edit = QLineEdit()
            code_edit.setPlaceholderText("value in Contracts.Entity, e.g. CEECZ")
            name = QLineEdit()
            name.setPlaceholderText("name as in the counterparty list")
            pattern = QLineEdit()
            pattern.setPlaceholderText("e.g. CZ{yyyy}{mm}{seq:02d}")
            for widget in (code_edit, name, pattern):
                widget.textEdited.connect(self._mark_dirty)
            self.entity_fields.append((code_edit, name, pattern))
            row = 3 * index
            self.entity_form.insertRow(row, f"Entity {index + 1} - code:", code_edit)
            self.entity_form.insertRow(row + 1, "    name:", name)
            self.entity_form.insertRow(row + 2, "    PoS number pattern:", pattern)

    def load(self) -> None:
        self._loading = True
        try:
            self._load()
        finally:
            self._loading = False
            self.dirty = False

    def _load(self) -> None:
        s = self.state.settings
        self.database.setText(s["database_path"])
        self.template.setText(s["template_path"])
        self.output.setText(s["output_dir"])
        self.archive.setText(s.get("certificate_archive", ""))
        self.contract_archive.setText(s.get("contract_archive", ""))
        self.import_code.setText(s.get("import_code_folder", ""))
        self.backup.setText(s["backup_dir"])
        self.keep.setValue(int(s.get("keep_backups", 20)))
        self.change_log.setChecked(bool(s.get("change_log", True)))
        self.change_log_path.setText(s.get("change_log_path", ""))
        self.save_method.setCurrentText(s.get("save_method", "auto"))
        cp = s["counterparty_list"]
        self.cp_path.setText(cp.get("path", ""))
        self.cp_sheet.setText(cp.get("sheet", ""))
        self.cp_header.setValue(int(cp.get("header_row") or 1))
        for key, widget in self.cp_columns.items():
            widget.setText(cp.get("columns", {}).get(key, ""))
        items = list(s["entities"].items())
        self._entity_rows(len(items) + 1)
        for index, (code_edit, name, pattern) in enumerate(self.entity_fields):
            code, cfg = items[index] if index < len(items) else ("", {})
            code_edit.setText(code)
            name.setText(cfg.get("name", ""))
            pattern.setText(cfg.get("pos_number_pattern", ""))
        self.default_entity.clear()
        self.default_entity.addItems([code for code, _ in items])
        self.default_entity.setCurrentText(s.get("default_entity", ""))
        self.quantity.setCurrentText(s.get("certificate_quantity", "LHV"))
        self.pdf.setCurrentText(s.get("pdf_export", "none"))
        self.coefficient.setValue(float(s.default("hhv_lhv_coefficient")))
        self.tolerance.setValue(float(s.get("volume_tolerance", 0.001)))
        self.tolerance_pct.setValue(float(s.get("volume_tolerance_pct", 0.0)))
        pricing = register.Pricing.from_settings(s)
        for key, spin in self.pricing.items():
            spin.setValue(getattr(pricing, key))
        self.product.setText(s.default("product_type"))
        self.custody.setText(s.default("chain_of_custody"))
        self.eu_red.setChecked(bool(s.default("eu_red_compliant")))
        self.eec_method.setCurrentText(s.default("eec_method"))
        for key, combo in self.yes_no.items():
            combo.setCurrentText(s.default(key))
        self.theme.setCurrentText(s.get("theme", "light"))
        self.email.setText(s.get("report_email", ""))
        self.settings_file.setText(str(s.path))
        self.update_status()

    def load_database(self) -> None:
        """Store the database path and load it immediately."""
        path = self.database.text()
        self.database.setText(path)
        self.state.settings["database_path"] = path
        try:
            self.state.settings.save()
        except OSError as exc:
            QMessageBox.critical(self, "Settings", f"Settings could not be saved: {exc}")
        if self.state.reload():
            db = self.state.db
            QMessageBox.information(
                self, "Database loaded",
                f"{db.path}\n\nContracts: {len(db.contracts.rows)} rows\n"
                f"Tranches: {len(db.tranches.rows)} rows\nPoS: {len(db.pos.rows)} rows")
        else:
            QMessageBox.warning(self, "Database not loaded", self.state.load_error or "Unknown error.")

    def update_status(self) -> None:
        state = self.state
        if state.db is not None:
            db = state.db
            self.db_status.setText(f"Loaded: contracts {len(db.contracts.rows)}, tranches "
                                   f"{len(db.tranches.rows)}, PoS lines {len(db.pos.rows)}.")
            self.db_status.setObjectName("muted")
        else:
            self.db_status.setText(f"Not loaded: {state.load_error}")
            self.db_status.setObjectName("error")
        self.db_status.style().unpolish(self.db_status)
        self.db_status.style().polish(self.db_status)
        if state.parties_error:
            self.cp_status.setText(f"Not loaded: {state.parties_error}")
        elif len(state.parties):
            self.cp_status.setText(f"Loaded {len(state.parties)} counterparties.")
        else:
            self.cp_status.setText("No counterparty list loaded.")

    def _show_layout_state(self) -> None:
        self.layout_label.setText("saved layout in use" if self.state.settings.get("layout") else "default layout")

    def save_layout(self) -> None:
        self.state.settings["layout"] = window_layout.capture(self.window())
        self.state.settings.save()
        self._show_layout_state()
        QMessageBox.information(self, "Layout", "Layout and filters saved. They are used at the next start.")

    def reset_layout(self) -> None:
        window_layout.reset(self.window())
        if self.state.settings.get("layout"):
            self.state.settings["layout"] = None
            self.state.settings.save()
        self._show_layout_state()

    def open_change_log(self) -> None:
        path = self.state.change_log_path()
        if path is None:
            QMessageBox.information(self, "Change log", "The change log is off or no database is loaded.")
            return
        if not path.exists():
            QMessageBox.information(self, "Change log", f"No change has been recorded yet.\n{path}")
            return
        try:
            open_path(path)
        except OSError as exc:
            QMessageBox.warning(self, "Change log", str(exc))

    def run_diagnostics(self) -> None:
        DiagnosticsDialog(self.state.settings, self).exec()

    def save(self, quiet: bool = False) -> bool:
        s = self.state.settings
        entities = {}
        for code_edit, name, pattern in self.entity_fields:
            code = code_edit.text().strip()
            if code:
                entities[code] = {**s["entities"].get(code, {}), "name": name.text().strip(),
                                  "pos_number_pattern": pattern.text().strip()}
        bad = [f"{code}: {error}" for code, cfg in entities.items()
               if (error := transfer.pattern_error(cfg["pos_number_pattern"]))]
        if bad:
            self.show_page("Own entities")
            QMessageBox.warning(self, "Settings", "\n".join(bad))
            return False
        old_db, old_cp = s["database_path"], dict(s["counterparty_list"])
        s["database_path"] = self.database.text()
        s["template_path"] = self.template.text()
        s["output_dir"] = self.output.text()
        s["certificate_archive"] = clean_path(self.archive.text())
        s["contract_archive"] = clean_path(self.contract_archive.text())
        s["import_code_folder"] = clean_path(self.import_code.text())
        s["backup_dir"] = self.backup.text()
        s["keep_backups"] = self.keep.value()
        s["change_log"] = self.change_log.isChecked()
        s["change_log_path"] = clean_path(self.change_log_path.text())
        s["counterparty_list"] = {
            "path": self.cp_path.text(), "sheet": self.cp_sheet.text().strip(),
            "header_row": self.cp_header.value(),
            "columns": {key: w.text().strip() for key, w in self.cp_columns.items()},
        }
        s["entities"] = entities
        s["default_entity"] = self.default_entity.currentText().strip()
        s["certificate_quantity"] = self.quantity.currentText()
        s["pdf_export"] = self.pdf.currentText()
        s["save_method"] = self.save_method.currentText()
        s["volume_tolerance"] = self.tolerance.value()
        s["volume_tolerance_pct"] = self.tolerance_pct.value()
        s["pricing"] = {key: spin.value() for key, spin in self.pricing.items()}
        d = s["defaults"]
        d["hhv_lhv_coefficient"] = self.coefficient.value()
        d["product_type"] = self.product.text().strip()
        d["chain_of_custody"] = self.custody.text().strip()
        d["eu_red_compliant"] = self.eu_red.isChecked()
        d["eec_method"] = self.eec_method.currentText()
        for key, combo in self.yes_no.items():
            d[key] = combo.currentText()
        theme_changed = s.get("theme") != self.theme.currentText()
        s["theme"] = self.theme.currentText()
        s["report_email"] = self.email.text().strip()
        try:
            s.save()
        except OSError as exc:
            QMessageBox.critical(self, "Settings", f"Settings could not be saved: {exc}")
            return False
        self.dirty = False
        self._entity_rows(len(entities) + 1)
        if theme_changed and self.on_theme:
            self.on_theme(s["theme"])
        if old_db != s["database_path"] or old_cp != s["counterparty_list"]:
            self.state.reload()
        self.state.settings_changed.emit()
        if not quiet:
            QMessageBox.information(self, "Settings", "Settings saved.")
        return True
