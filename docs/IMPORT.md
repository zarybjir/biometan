# Import příchozích PoS – návod pro vývojáře

Tento dokument popisuje, jak do PoS toolu doplnit čtení dokumentů od dodavatelů (PDF, Excel, e-mail…).
Všechno kolem čtení je hotové a otestované. Nový kód má jen převést dokument na data v předepsaném
tvaru, tedy napsat **čtečku** (reader). Zbytek udělá aplikace.

Obecný popis projektu, pravidla a struktura kódu: `CLAUDE.md` a `README.md` v kořeni repozitáře.

## 1. Co je hotové a co chybí

| Část | Kde | Stav |
|---|---|---|
| Datový tvar načteného PoS (`ImportedPoS`) | `pos_tool/domain/importer.py` | hotovo |
| Rozhraní čtečky (`Reader`), registrace, výběr čtečky podle souboru | `importer.py` | hotovo |
| Kontroly (duplicita, množství, měsíc, nákupní smlouva) | `importer.check` | hotovo |
| Zápis do listu PoS, dopočet HHV/LHV/MJ, dotazy na chybějící údaje | `importer.import_pos` | hotovo |
| Vytvoření tranší a nahrazení preliminary | `transfer.create_tranches_from_pos` | hotovo |
| Karta Import (výběr/přetažení souborů, náhled, volba smlouvy, import) | `pos_tool/ui/tab_import.py` | hotovo |
| Ukázková čtečka tabulky (.csv/.xlsx se sloupci listu PoS) | `importer.TableReader` | hotovo |
| **Čtečky skutečných dokumentů dodavatelů** | `pos_tool/readers/` | **chybí – tohle je úkol** |

## 2. Jak import probíhá

```
soubory (karta Import: "Add documents..." nebo přetažení)
   │
   ▼
importer.read_files(paths)          ← pro každý soubor první čtečka, jejíž can_read(path) vrátí True
   │   Reader.read(path) -> list[ImportedPoS]
   ▼
importer.check(db, items)           ← nic nemění; pro každý PoS chyby / poznámky / vhodné smlouvy
   │   (karta zobrazí tabulku, uživatel zvolí nákupní smlouvu)
   ▼
importer.import_pos(db, settings, items, contracts, create_tranches=True, ask=..., decide=...)
   │   1. znovu check – při chybě ImportFailed, nic se nezmění
   │   2. řádky listu PoS: převod typů, Batch, Line, Contract_Number, HHV/LHV/MJ, Delivery_Month
   │   3. dotazy na chybějící údaje (missing.line_questions) – vše před první změnou dat
   │   4. přidání řádků do db.pos
   │   5. tranše: transfer.create_tranches_from_pos (jedna na smlouvu a měsíc, nahradí 1. preliminary)
   ▼
state.save()                        ← uložení do Excelu (karta Import to dělá sama)
```

## 3. Úkol: napsat čtečku

### 3.1 Rozhraní

Čtečka je libovolná třída se třemi členy (`importer.Reader`):

```python
class Reader(Protocol):
    name: str                                       # zobrazí se na kartě Import
    def can_read(self, path: Path) -> bool: ...     # rychlé: přípona, název souboru, první bajty
    def read(self, path: Path) -> list[ImportedPoS]: ...
```

- `read` nesmí sahat do databáze ani do UI. Vrací jen data.
- Jeden soubor může obsahovat více PoS, třeba několik batchů v jednom dokumentu.
- Nečitelný dokument: vyhoď výjimku se srozumitelnou anglickou zprávou (`importer.ImportFailed("...")`
  nebo jakoukoli jinou). Karta ji ukáže u souboru a ostatní soubory se načtou dál.
- Na drobnosti, které uživatel má vidět, ale import nebrání, slouží `ImportedPoS.warnings`.
  Příklad: „CI read from the summary, the lines have none“.

### 3.2 Kam soubor dát a jak ho zaregistrovat

1. Vytvoř `pos_tool/readers/<dodavatel_nebo_format>.py`:

```python
"""Reader of PoS documents of <supplier / format>."""
from __future__ import annotations

from pathlib import Path

from ..domain.importer import ImportedPoS, ImportFailed, register_reader
from ..schema import P


class ExampleSupplierReader:
    name = "Example supplier (PDF)"

    def can_read(self, path: Path) -> bool:
        return path.suffix.lower() == ".pdf" and "example" in path.name.lower()

    def read(self, path: Path) -> list[ImportedPoS]:
        text = _pdf_text(path)                     # vlastní funkce; knihovnu importuj až tady (rychlý start)
        if "Proof of Sustainability" not in text:
            raise ImportFailed("not a PoS document of Example supplier")
        return [ImportedPoS(
            number="EX-2026-0042",
            batch=1,
            header={
                P.ISSUANCE: "28.12.2026",
                P.DELIVERY_MONTH: "12/2026",
                P.SUPPLIER: "Example Biogas Ltd",
                P.SUPPLIER_ADDRESS: "...",
                P.CERTIFICATE: "EU-ISCC-Cert-...",
                P.RECIPIENT: "...",
                P.RECIPIENT_ADDRESS: "...",
            },
            lines=[
                {P.LINE: 1, P.FEEDSTOCK: "Manure", P.HHV: "400,5", P.SN: 0.8, P.CI: -72.84},
                {P.LINE: 2, P.FEEDSTOCK: "Straw", P.HHV: "99,5", P.SN: 0.2, P.CI: -30.1},
            ],
        )]


register_reader(ExampleSupplierReader())
```

2. Přidej import do `pos_tool/readers/__init__.py`:

```python
from . import example_supplier  # noqa: F401  (registers its reader)
```

Čtečka registrovaná později má přednost. Speciální čtečka konkrétního dodavatele proto předběhne
obecnou `TableReader`, pokud obě umí stejnou příponu.

### 3.3 Externí knihovny

- Knihovnu pro PDF (např. `pdfplumber`, `pypdf`) importuj **uvnitř funkce**, ne na začátku modulu.
  Aplikace má rychlý start a moduly se načítají při startu.
- Přidej ji do `requirements.txt`. Pokud je povinná, přidej ji i do kontroly balíčků v `run_pos_tool.bat`
  (proměnná `CHECK`, seznam modulů pro `find_spec`).
- `run_pos_tool.bat` **nesmí vytvářet virtuální prostředí**, zásady skupiny u uživatele to blokují.

## 4. Datový tvar `ImportedPoS`

```python
@dataclass
class ImportedPoS:
    number: str                    # číslo PoS z dokumentu
    batch: int = 1                 # více PoS v jednom dokumentu se stejným číslem: 1, 2, 3...
    header: dict[str, object]      # hodnoty společné všem řádkům
    lines: list[dict[str, object]] # jeden slovník = jeden řádek suroviny
    source: Path | None = None     # doplní read_files
    contract: str | None = None    # nákupní smlouva, pokud ji čtečka zná (jinak ji určí aplikace)
    warnings: list[str] = []
```

**Klíče** v `header` a `lines` jsou názvy sloupců listu PoS: konstanty `schema.P` (např. `P.HHV`
= `"Quantity HHV"`). Nepiš názvy ručně, překlepy jsou převzaté z Excelu (`P.CI = "Total emmissions"`,
`P.LOW_ILUC = "low ILUC risk "` s mezerou). Hodnota v řádku má přednost před hlavičkou.

**Identita PoS = `number` + `batch`.** Dodavatel někdy pošle jeden dokument s jedním číslem a v něm
víc PoS (i víceřádkových). Odlišují se číslem batch. Každý batch je samostatný `ImportedPoS`.
Stejné číslo a batch, které už jsou v databázi, se znovu neimportují (chyba „already in the database“).

**Sloupce, které čtečka nevyplňuje** (nastaví je import, hodnoty od čtečky se ignorují):
`PoS_Number`, `Batch` (berou se z `number`/`batch`), `Contract_Number`, `Tranche number`, `Previous PoS`,
`Following PoS`, `filter`. `Line` vyplnit lze. Když chybí, čísluje se 1, 2, 3… podle pořadí.

**Hodnoty:**
- Čísla: `float`/`int`, nebo text s desetinnou čárkou i tečkou a mezerami (`"1 234,5"`).
- Data: `datetime` nebo text `dd.mm.yyyy`. Měsíc (`Delivery_Month`): `datetime` nebo `mm/yyyy`.
  Převod dělá `sheet.coerce` podle typu sloupce v `schema.POS_DEF`.
- Množství v **MWh**. Stačí `Quantity HHV` **nebo** `Quantity LHV`. Druhé se dopočítá koeficientem
  (`HHV/LHV coefficient` z dokumentu, jinak z Settings), `Quantity MJ = LHV × 3600`.
- `Delivery_Month`: když chybí, vezme se měsíc z `Date_of_issuance`. Bez obou import odmítne.
- CI řádku = `Total emmissions` (gCO2eq/MJ), podíl řádku na PoS = `Sn`. CI PoS a tranše se počítají
  z nich (`transfer.pos_ci`, `tranche_ci`).

**Co se kontroluje** (`importer.check`, chyba = PoS se neimportuje):
číslo PoS, aspoň jeden řádek, množství na každém řádku, měsíc dodávky, duplicita v databázi i ve výběru
a existence platné nákupní smlouvy.

**Na co se aplikace zeptá** (okno „Missing information“, `domain/missing.py`), když chybí:
dodavatel, adresy, číslo certifikátu, odběratel, místo odeslání a příjmu, země výroby, surovina,
země původu nebo CI. Čím víc čtečka přečte, tím méně se ptá.

## 5. Nákupní smlouva a tranše

- Smlouvu určí `importer.candidate_contracts` v tomto pořadí:
  1. `ImportedPoS.contract`, pokud existuje v Contracts,
  2. nákupní smlouvy (`Entity_Position = Buy`) platné v měsíci dodávky s protistranou = `Supplier`,
  3. všechny platné nákupní smlouvy.
  Uživatel volbu na kartě Import potvrdí nebo změní.
- S „Create tranches“ vznikne jedna reálná tranše na smlouvu a měsíc (`create_tranches_from_pos`).
  Objem = součet HHV a CI = CI řádků vážené jejich HHV. Nahradí se **první** preliminary tranše smlouvy.
  Když objem nesedí v toleranci (Settings → Prices and volumes, MWh i %), aplikace se zeptá.
- Tranše se propojí se zdroji a cíli (Source/Destination), pokud na sebe PoS odkazují.

## 6. Testy

- **Do repozitáře nikdy nedávej skutečné dokumenty ani data.** Repozitář je veřejný. Pro testy
  vyrob smyšlený vzorek: malé PDF/xlsx s vymyšlenými jmény, nebo ho generuj v testu.
- Vzor: `docs/examples/import_table.csv` a testy `test_import_table_example`
  (`tests/test_domain.py`) a `test_import_tab` (`tests/test_ui_smoke.py`). Fixtures `db` a `settings`
  dávají smyšlenou databázi (`tests/fixtures.py`, nákupní smlouva `B-001`, dodavatel
  „Test Producer SIA“, platnost 2026).
- Minimální test čtečky:

```python
def test_example_supplier_reader(tmp_path, db, settings):
    from pos_tool.domain import importer
    from pos_tool.readers.example_supplier import ExampleSupplierReader
    path = make_sample_pdf(tmp_path)                 # smyšlený vzorek
    items = ExampleSupplierReader().read(path)
    assert [i.label for i in items] == ["EX-2026-0042"]
    assert all(c.ok for c in importer.check(db, items))
    result = importer.import_pos(db, settings, items, {i.key(): "B-001" for i in items})
    assert len(result.rows) == 2
```

- Spuštění: `python -m pytest -q` (UI testy offscreen: `QT_QPA_PLATFORM=offscreen`) a
  `python -m pyflakes pos_tool tests`.

## 7. Pravidla projektu, která se importu týkají

- Texty v aplikaci (hlášky, `name` čtečky, warnings) jsou **anglicky** a v neutrálním tónu.
- Čísla v UI se formátují jen přes `util.fmt_number` (mezera mezi tisíci, desetinná čárka).
- Data se mění jen přes doménové funkce. Dotazy na uživatele jdou před první změnou dat a zrušení
  dotazu = `missing.Cancelled`, karta pak změny zahodí.
- Číslo PoS se porovnává přes `util.norm_key` (velikost písmen a mezery nehrají roli).
- Odkazy mezi PoS (`Previous PoS`/`Following PoS`) u příchozích PoS nevyplňuj. Vyplňuje je export.

## 8. Kontrolní seznam

- [ ] `pos_tool/readers/<format>.py` s třídou čtečky a `register_reader(...)`
- [ ] import modulu v `pos_tool/readers/__init__.py`
- [ ] `can_read` rozliší jen „své“ soubory a je rychlé
- [ ] každý batch dokumentu = samostatný `ImportedPoS`, klíče z `schema.P`
- [ ] množství v MWh (HHV nebo LHV), `Delivery_Month` nebo `Date_of_issuance`
- [ ] smyšlený testovací vzorek a test (žádná skutečná data)
- [ ] nové knihovny v `requirements.txt` (a v `run_pos_tool.bat`, pokud jsou povinné), import uvnitř funkce
- [ ] `pytest` a `pyflakes` bez chyb
- [ ] krátká zmínka v README (karta Import → podporované formáty)
