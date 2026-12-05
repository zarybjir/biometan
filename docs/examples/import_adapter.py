"""Napojení stávajícího kódu pro čtení PoS (vzor, viz docs/IMPORT.md, kapitola 3).

Zkopíruj tento soubor do složky z nastavení Settings → "Import readers (code folder)" a vedle něj dej
stávající kód (zde modul ``old_tool``). Karta Import načte při startu a před čtením souborů každý
``*.py`` soubor a balíček z té složky.

Stávající kód musí pro soubor vrátit záznamy, jeden na řádek PoS (seznam slovníků nebo pandas
DataFrame), s vlastními názvy polí. COLUMNS je převede na sloupce listu PoS. Pole pojmenovaná jako
sloupec listu PoS převod nepotřebují, ostatní pole se ignorují.
"""
from __future__ import annotations

from pathlib import Path

from pos_tool.domain.importer import register_function
from pos_tool.schema import P

import old_tool   # stávající kód: rozpozná šablonu dodavatele a vrátí řádky PoS

# pole ve výstupu stávajícího kódu -> sloupec listu PoS
COLUMNS = {
    "pos_id": P.NUMBER,
    "batch": P.BATCH,
    "line": P.LINE,
    "issue_date": P.ISSUANCE,
    "month": P.DELIVERY_MONTH,
    "supplier": P.SUPPLIER,
    "supplier_address": P.SUPPLIER_ADDRESS,
    "certificate": P.CERTIFICATE,
    "feedstock": P.FEEDSTOCK,
    "energy_mwh": P.HHV,
    "ghg": P.CI,
}


def parse(path: Path):
    return old_tool.read_pos(path)


register_function("PoS documents (old tool templates)", parse, suffixes=[".pdf"], columns=COLUMNS)
