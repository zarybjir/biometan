# Import příchozích PoS – návod pro vývojáře

Tento dokument popisuje, jak do PoS toolu napojit čtení dokumentů od dodavatelů (PDF, Excel, e-mail…).
Dodavatelé posílají PoS v různých šablonách a stávající nástroj je už umí číst. Ten kód se proto
nepřepisuje, jen se **napojí**: pro soubor vrátí řádky PoS a tabulka názvů polí je převede na sloupce
listu PoS. Kontroly, volbu smlouvy, zápis do databáze a tranše už dělá aplikace.

Nejkratší cesta: kapitola 3.1 a vzor `docs/examples/import_adapter.py`.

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
| Napojení existující funkce (`register_function`, `records_to_pos`) | `importer.py` | hotovo |
| Načtení kódu ze složky mimo repozitář (Settings → Import readers) | `importer.load_readers` | hotovo |
| **Napojení stávajícího kódu pro šablony dodavatelů** | složka z Settings | **chybí – tohle je úkol** |

## 2. Jak import probíhá

```
soubory (karta Import: "Add documents..." nebo přetažení)
   │
   ▼
importer.load_readers(folder)       ← moduly z pos_tool/readers a ze složky Settings → Import readers
   │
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

## 3. Úkol: napojit stávající kód

### 3.1 Napojení přes funkci (doporučeno)

Stávající kód stačí obalit jednou funkcí `parse(path)`. Ta pro soubor vrátí **záznamy, jeden na řádek
PoS**, s libovolnými názvy polí:

- seznam slovníků (`[{"pos_id": "LV-1", "line": 1, "energy_mwh": 400.5, ...}, ...]`), nebo
- pandas `DataFrame` se stejným významem (řádek = řádek PoS), nebo
- rovnou seznam `ImportedPoS` (kapitola 4), pokud se to hodí víc.

Pak ji zaregistruj:

```python
from pos_tool.domain.importer import register_function
from pos_tool.schema import P

COLUMNS = {"pos_id": P.NUMBER, "batch": P.BATCH, "energy_mwh": P.HHV, "ghg": P.CI, ...}

register_function("PoS documents (old tool templates)", parse, suffixes=[".pdf"], columns=COLUMNS)
```

- `COLUMNS` mapuje pole stávajícího výstupu na sloupce listu PoS (konstanty `schema.P`, kapitola 4).
  Pole pojmenované stejně jako sloupec listu PoS (`"Quantity HHV"`) nebo jako konstanta `P` (`"HHV"`)
  mapovat nemusíš. Velikost písmen a mezery nehrají roli. Pole bez mapování se ignorují.
- Záznamy se stejným číslem PoS a batchem tvoří jeden PoS, v pořadí, v jakém přišly. Chybějící batch
  znamená 1. Prázdné hodnoty (`None`, `""`, NaN) se přeskočí.
- Které soubory čtečka bere: `suffixes` (přípony), nebo `accepts=lambda path: ...`, když se má
  rozhodnout jinak (název souboru, první bajty). Pozor, `.csv`/`.xlsx` čte i vzorová `TableReader`.
  Čtečka registrovaná později má přednost, takže externí kód ji u stejné přípony předběhne.
- Šablonu dodavatele rozpoznává stávající kód sám, celé napojení je tedy jedna registrace. Několik
  registrací (třeba jedna na formát) je také v pořádku.
- Když dokument nejde přečíst, `parse` vyhodí výjimku se srozumitelnou anglickou zprávou. Karta Import
  ji ukáže u souboru a ostatní soubory načte dál. Když `parse` vrátí `None` nebo prázdný seznam,
  karta hlásí „no PoS found“.

Celý vzor je v `docs/examples/import_adapter.py` a test `test_import_code_folder` ho spouští.

### 3.2 Kam kód dát

**A) Mimo repozitář (doporučeno pro stávající kód).** Repozitář je veřejný, ale šablony a kód
mohou obsahovat názvy dodavatelů a jiné interní údaje.

1. Vytvoř složku, např. `\\server\pos\import_code` nebo `C:\pos_import`.
2. Dej do ní stávající kód (moduly `.py` nebo balíček = složka s `__init__.py`) a soubor s registrací
   podle `docs/examples/import_adapter.py`.
3. V aplikaci nastav cestu: Settings → Certificate files → **Import readers (code folder)**.

Karta Import při startu a před každým čtením souborů naimportuje z té složky každý `*.py` soubor
a balíček. Soubory a složky začínající `_` nebo `.` vynechá. Složka se přidá do `sys.path`, takže se
moduly mohou importovat navzájem (`import old_tool`). Každý modul se načte jednou za běh aplikace.
Po změně kódu proto aplikaci restartuj. Chyba při načtení modulu se ukáže pod tabulkou karty Import
a ostatní čtečky fungují dál.

**B) V repozitáři.** Modul `pos_tool/readers/<nazev>.py` a jeho import v `pos_tool/readers/__init__.py`
(`from . import nazev  # noqa: F401`). Jen pro kód bez skutečných dat.

### 3.3 Vlastní třída čtečky (volitelné)

Když je potřeba víc kontroly než u `register_function`, čtečka je libovolná třída se třemi členy
(`importer.Reader`):

```python
class Reader(Protocol):
    name: str                                       # zobrazí se na kartě Import
    def can_read(self, path: Path) -> bool: ...     # rychlé: přípona, název souboru, první bajty
    def read(self, path: Path) -> list[ImportedPoS]: ...
```

Registruje se `importer.register_reader(MyReader())`. Funkce `importer.records_to_pos(records,
columns, source)` převede záznamy na `ImportedPoS` stejně jako `register_function`.

Pro všechny čtečky platí:

- `read` / `parse` nesahá do databáze ani do UI. Jen vrací data.
- Jeden soubor může obsahovat více PoS, třeba několik batchů v jednom dokumentu.
- Na drobnosti, které uživatel má vidět, ale import nebrání, slouží `ImportedPoS.warnings`.
  Příklad: „CI read from the summary, the lines have none“.

### 3.4 Externí knihovny

- Aplikace běží v Pythonu, který má uživatel nainstalovaný. Knihovny, které stávající kód potřebuje
  (např. `pdfplumber`, `pypdf`, `extract_msg`), musí být nainstalované tam. Přidej je do
  `requirements.txt`. Pokud jsou povinné, přidej je i do kontroly balíčků v `run_pos_tool.bat`
  (proměnná `CHECK`, seznam modulů pro `find_spec`).
- `run_pos_tool.bat` **nesmí vytvářet virtuální prostředí**, zásady skupiny u uživatele to blokují.
- Kód v repozitáři (varianta B) importuje velké knihovny **uvnitř funkcí**, kvůli rychlému startu.
  U kódu ze složky (varianta A) se moduly načítají až s kartou Import, takže to není nutné.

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

Při napojení přes `register_function` se `ImportedPoS` skládá automaticky: co záznam, to jeden
slovník v `lines`, `header` zůstane prázdný. Podstatné jsou hlavně **klíče a hodnoty** níže, tedy
na co mapovat v `COLUMNS` a v jakém tvaru mají být hodnoty.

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
  (`tests/test_domain.py`) a `test_import_tab` (`tests/test_ui_smoke.py`). Napojení stávajícího kódu
  ze složky: `test_import_code_folder` (falešný `old_tool` vrací smyšlené záznamy).
- Kód mimo repozitář (varianta A) se testuje tam, kde leží, se skutečnými vzory. Pro rychlou kontrolu
  bez UI:

```python
from pos_tool.domain import importer
print(importer.load_readers(r"C:\pos_import"))        # chyby načtení modulů
items, errors = importer.read_files([r"C:\pos\2026\12\LV-TEST-002.pdf"])
for item in items:
    print(item.label, item.lines)
```

- Fixtures `db` a `settings` (v `tests/test_domain.py`, nový test patří tam) dávají smyšlenou databázi (`tests/fixtures.py`, nákupní smlouva `B-001`, dodavatel
  „Test Producer SIA“, platnost 2026).
- Minimální test čtečky v repozitáři (varianta B):

```python
def test_example_reader(db, settings):
    from pos_tool.domain import importer
    from pos_tool.schema import P
    records = [{"pos_id": "EX-2026-0042", "line": 1, "issue_date": "28.12.2026",
                "supplier": "Test Producer SIA", "energy_mwh": "400,5"},
               {"pos_id": "EX-2026-0042", "line": 2, "issue_date": "28.12.2026",
                "supplier": "Test Producer SIA", "energy_mwh": 99.5}]       # smyšlené hodnoty
    items = importer.records_to_pos(records, {"pos_id": P.NUMBER, "issue_date": P.ISSUANCE,
                                              "supplier": P.SUPPLIER, "energy_mwh": P.HHV})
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

- [ ] funkce `parse(path)` nad stávajícím kódem: záznamy, jeden na řádek PoS
- [ ] `COLUMNS`: pole stávajícího výstupu → `schema.P`; každý batch má vlastní číslo batch
- [ ] množství v MWh (HHV nebo LHV), `Delivery_Month` nebo `Date_of_issuance`
- [ ] `register_function(...)` se správnými příponami nebo `accepts`
- [ ] kód ve složce z Settings → Import readers (nebo v `pos_tool/readers/` bez skutečných dat)
- [ ] potřebné knihovny nainstalované, v `requirements.txt` (a v `run_pos_tool.bat`, pokud jsou povinné)
- [ ] vyzkoušeno na vzorech všech šablon: karta Import ukáže „Ready“ a správné objemy
- [ ] v repozitáři jen smyšlené vzorky, `pytest` a `pyflakes` bez chyb
