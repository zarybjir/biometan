"""Application settings stored as JSON in the user profile.

Location: %APPDATA%\\PosTool\\settings.json on Windows, ~/.config/pos_tool/settings.json
elsewhere. The environment variable POS_TOOL_SETTINGS overrides the path.
"""
from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
DEFAULT_TEMPLATE = APP_DIR / "templates" / "PoS_Template_4.0.xlsx"

DEFAULTS: dict = {
    "database_path": "",
    "template_path": str(DEFAULT_TEMPLATE),
    "output_dir": "",
    "layout": None,                  # Settings > Save layout (window, panels, columns, filters)
    "certificate_archive": "",       # folder with the PoS documents: <year>/<month>/ or <month>/
    "backup_dir": "",
    "keep_backups": 20,
    "save_method": "auto",
    "counterparty_info": {},         # addresses / certificate numbers entered when issuing a PoS           # auto | sql | excel | openpyxl
    "theme": "light",
    "report_email": "",
    "pdf_export": "none",            # none | excel | libreoffice
    "certificate_quantity": "LHV",   # quantity printed on the PoS: LHV or HHV
    "volume_tolerance": 0.001,       # MWh, preliminary tranche volume match
    # Entity used when a contract has no Entity filled in
    "default_entity": "CEECZ",
    # Our own entities: code used in Contracts.Entity -> details printed on outgoing PoS.
    # Name/address/certificate are taken from the counterparty list when available.
    "entities": {
        "CEECZ": {"name": "", "pos_number_pattern": "CZ{yyyy}{mm}{seq:02d}"},
        "CEEHU": {"name": "", "pos_number_pattern": "HU{yyyy}{mm}{seq:02d}"},
    },
    "counterparty_list": {
        "path": "",
        "sheet": "",
        "header_row": 1,
        "columns": {
            "name": "Name",
            "code": "Code",
            "address": "Address",
            "certificate": "Certificate_Number",
            "valid_to": "Certificate_Valid_To",
        },
    },
    # Values used when a field is missing on the source PoS.
    "defaults": {
        "hhv_lhv_coefficient": 1.1,
        "compression": 4.6,
        "product_type": "Biomethane",
        "chain_of_custody": "Mass balance",
        "eu_red_compliant": True,
        "eec_method": "Actual",
        "art29": "no",
        "waste_residue": "yes",
        "low_iluc": "no",
        "intermediate_crop": "no",
    },
}


def settings_path() -> Path:
    override = os.environ.get("POS_TOOL_SETTINGS")
    if override:
        return Path(override)
    base = os.environ.get("APPDATA")
    if base:
        return Path(base) / "PosTool" / "settings.json"
    return Path.home() / ".config" / "pos_tool" / "settings.json"


def _merge(base: dict, override: dict) -> dict:
    result = deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict) and key != "entities":
            result[key] = _merge(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


class Settings:
    def __init__(self, data: dict | None = None, path: Path | None = None):
        self.path = path or settings_path()
        self.data = _merge(DEFAULTS, data or {})

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        target = path or settings_path()
        data = {}
        if target.exists():
            try:
                data = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}
        return cls(data, target)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")

    def __getitem__(self, key):
        return self.data[key]

    def get(self, key, default=None):
        return self.data.get(key, default)

    def __setitem__(self, key, value):
        self.data[key] = value

    def default(self, key):
        return self.data["defaults"].get(key, DEFAULTS["defaults"].get(key))

    def template(self) -> Path:
        """Certificate template: the configured file, or the one shipped with the application
        (a stored path stops working when the application folder is moved or renamed)."""
        configured = Path(str(self.data.get("template_path") or "").strip().strip('"'))
        if str(configured) not in ("", ".") and configured.is_file():
            return configured
        return DEFAULT_TEMPLATE

    def backup_dir(self) -> str | None:
        if self.data.get("backup_dir"):
            return self.data["backup_dir"]
        db = self.data.get("database_path")
        return str(Path(db).parent / "_backup_pos_tool") if db else None
