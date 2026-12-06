# PoS tool – biometan

Desktopová aplikace (Python + PySide6) pro evidenci a převod certifikátů PoS (Proof of Sustainability)
nad databází *Biomethane Register* (Excel, listy `Contracts`, `Tranches`, `PoS`).

## Spuštění

Windows: `run_pos_tool.bat`. Použije nainstalovaný Python (`py -3` nebo `python`) a chybějící balíčky doinstaluje do profilu uživatele (`pip install --user`). Virtuální prostředí se nepoužívá, protože firemní zásady blokují spouštění `python.exe` zkopírovaného do uživatelských složek.

Ručně:

```bash
pip install -r requirements.txt
```

```bash
python -m pos_tool
```

Volitelně lze jako argument předat cestu k databázi: `python -m pos_tool "C:\data\Biomethane Register.xlsb"`.

Po prvním spuštění se otevře karta **Settings**: zadejte cestu k databázi, složku pro certifikáty,
counterparty list a názvy vlastních entit (CEECZ, CEEHU) tak, jak jsou v counterparty listu.
Pro každou entitu je jedna sada polí a vždy jedna prázdná pro další entitu. Nastavení se uloží jen
celé: s chybným vzorem čísla PoS se neuloží nic.

## Karty

| Karta | Funkce |
|---|---|
| Import | Načtení příchozích PoS z dokumentů (tlačítko nebo přetažení souborů), náhled s kontrolou duplicit, volba nákupní smlouvy, zápis do listu PoS a vytvoření tranší (nahradí první preliminary). Dokumenty dodavatelů čte stávající kód napojený ze složky Settings → Certificate files → Import readers (návod `docs/IMPORT.md`, vzor `docs/examples/import_adapter.py`). Vestavěná je jen tabulka se sloupci listu PoS (.csv/.xlsx, vzor `docs/examples/import_table.csv`). |
| Export | Výběr měsíce → příchozí tranše (nákupní smlouvy). Výběr certifikátů a objemu HHV (i částečně), cílová smlouva (výchozí `Following_Contract`), převod: nové PoS řádky, nová tranše pod prodejní smlouvou, vyplněný certifikát ze šablony. |
| Certificates | List `PoS` 1:1 se zaškrtávacími poli, filtr, řazení, editace v panelu vpravo (Save / Refresh / Delete), vytvoření tranše z označených řádků (**Create tranche**), generování certifikátu, kontrola proti counterparty listu. |
| Tranches | List `Tranches` 1:1, editace, přidání, filtr, přepočet ceny ze smlouvy, otevření faktury. |
| Contracts | List `Contracts` 1:1, editace, přidání; vpravo seznam všech tranší smlouvy (skutečné i předběžné, dvojklik otevře tranši) a plán dodávek (měsíc, objem, CI) → předběžné tranše, tlačítko „Update plan“. |
| Month close | Otevřené body do zvoleného měsíce dodávky (nebo jen za něj): nepřevedené objemy příchozích PoS, převedeno víc, než má řádek (např. po opravě), preliminary tranše minulých měsíců, tranše bez čísla faktury, objem tranše jiný než součet jejích řádků PoS, `Previous PoS` mimo registr, volitelně příchozí PoS bez dokladu v archivu. Filtr podle druhu, dvojklik otevře záznam. |
| Overview | Objemy in/out, fakturace, počty PoS, tranší a smluv za rok nebo vlastní období; volitelně s předběžnými tranšemi. Tabulka po měsících a tabulka „By contract“: smlouvy v řádcích, měsíce ve sloupcích (podle měsíce dodávky tranše), přepínač In/Out/All a objem [MWh] / hodnota [EUR], součty (u All zvlášť in a out). |
| Prediction | Dodávky a peníze in/out po měsících z tranší, celkem nebo po smlouvách. |
| Settings | Kategorie vlevo: Database, Certificates, Own entities, Counterparty list, Prices and volumes (zaokrouhlení CI, slideru a ceny, koeficient HHV/LHV), Application (vzhled, rozvržení, diagnostika). |

## Pravidla

- **Historie změn**: každé uložení zapíše změny do `<název databáze>_changes.csv` vedle databáze
  (jiná cesta nebo vypnutí v Settings → Database). Jeden řádek = jedna změněná buňka (čas, uživatel,
  akce, list, záznam, sloupec, stará a nová hodnota); přidaný nebo smazaný záznam má jeden řádek se
  všemi hodnotami. Soubor se otevře tlačítkem „Open change log“ (Excel, oddělovač `;`).
- **Oprava příchozího řádku** (Certificates): po změně objemu, CI nebo tranše aplikace nabídne přepočet
  tranše a pak ukáže odchozí PoS, které z řádku vznikly, a objem převedený nad rámec řádku. Odchozí PoS
  ani navazující tranše se nemění; seznam slouží k ruční opravě.
- **Zkušební provoz**: kontrolní postup před ostrým nasazením je v `docs/ZKUSEBNI_PROVOZ.md`.
- **Čísla** se v celé aplikaci zobrazují s mezerou mezi tisíci a desetinnou čárkou (`1 234,567`).
  Při zadávání lze použít čárku i tečku.

- **Cena tranše**: `Price_Base + slider`, slider = `(CI_Base − CI) × Price_Step`; vážené CI se pro cenu
  zaokrouhlí na 1 desetinné místo, slider na 1 a cena na 2 (nastavitelné v Settings → Prices and volumes). Hodnota `Value = Unit price × Quantity`
  (v Excelu zůstává vzorec).
- **Předběžné tranše** (`Preliminary = yes`) se číslují za poslední skutečnou tranší smlouvy.
  Úprava plánu u smlouvy mění existující předběžné tranše na místě (zůstane `Id`, číslo faktury atd.);
  prázdné CI v plánu znamená tranši bez CI (cena `Price_Base`).
  Skutečná tranše (z exportu, později z importu) nahrazuje první předběžnou, v plánu pak zůstanou jen
  měsíce, které se ještě nedodaly. Plán lze kdykoli upravit a uložit tlačítkem „Update plan“ (uloží jen
  plán, rozpracované údaje smlouvy zůstanou v editoru) nebo spolu se smlouvou. Pokud objem nesedí
  v toleranci, aplikace se zeptá: *Ano* = nahradit, *Ne* = vložit před ni a předběžné tranše přečíslovat.
  Tolerance (Settings → Prices and volumes) je v MWh i v % plánovaného objemu; platí větší z obou,
  0 = nepoužívá se.
- **Vazba certifikátů**: odchozí řádek PoS má v `Previous PoS` hodnotu `<PoS_Number>#<Line>`,
  zdrojový řádek dostane v `Following PoS` nové číslo PoS (více hodnot odděleno `;`).
  Nepřevedený objem = HHV řádku − HHV všech řádků, které na něj odkazují.
- **Tranše z PoS** (Certificates → Create tranche): jedna tranše za každou smlouvu a měsíc dodávky
  označených řádků, vytvářejí se od nejstaršího měsíce. Objem = součet HHV, CI = vážený průměr podle HHV,
  měsíc = Delivery_Month (jinak měsíc vystavení), datum dodávky = nejpozdější datum vystavení.
  Předběžné tranše se nahrazují stejně jako u exportu, řádky dostanou číslo nové tranše.
- **Entita pro odchozí PoS**: `Entity` cílové smlouvy, jinak nákupní smlouvy, jinak výchozí entita ze Settings.
  Kód se porovnává bez ohledu na velikost písmen, mezery a interpunkci; uznává se i název entity.
- **Číslo PoS**: podle vzoru v Settings, např. `CZ{yyyy}{mm}{seq:02d}` → `CZ20261201`
  (měsíc podle data vystavení, pořadí = další volné číslo).
- **Vazby tranší**: volitelné sloupce v listu Tranches `Position` (Buy/Sell), `Source` (z jaké
  nákupní tranše certifikáty přišly) a `Destination` (na jaké prodejní tranše odešly). Odkaz má tvar
  `<číslo smlouvy>#<číslo tranše>`, více hodnot odděluje `;`. Vyplňuje je export; při přejmenování
  smlouvy se odkazy upraví.
- **Cílová smlouva v Exportu**: nabízejí se jen prodejní smlouvy platné ve zvoleném měsíci
  (`Start_Date` … `End_Date`; konec v 06:00 nebo o půlnoci 1. dne v měsíci patří k předchozímu
  měsíci; chybějící datum platnost neomezuje). Při „Add certificates“ z tranše se její smlouva
  nabídne i mimo platnost s poznámkou „not valid in this month“.
- **PoS = číslo + batch**: jeden PoS je dán dvojicí `PoS_Number` + `Batch` (prázdný batch = 1).
  Když dodavatel pošle jeden dokument s jedním číslem a v něm více PoS, odliší se číslem batch.
  V Exportu je každý batch samostatný PoS („LV-001 (batch 2)“; v seznamu PoS u tranše je batch vždy,
  v tabulce řádků sloupec `Batch`), převádí se zvlášť a vznikne z něj
  samostatný odchozí PoS. Odchozí PoS mají vždy batch 1 (posílají se po jednom).
- **Víceřádkový PoS v Exportu**: PoS se převádí vždy celý. Zaškrtnutí jednoho řádku zaškrtne
  i ostatní řádky téhož PoS (stejně odškrtnutí). Převáděný objem lze nastavit u každého řádku zvlášť,
  i 0 – řádek pak v odchozím PoS zůstane s nulovým množstvím. Dokud má aspoň jeden řádek nepřevedený
  objem, zobrazuje se PoS v Exportu se všemi řádky (u vyčerpaných je maximum 0).
- **Přidání certifikátů do existující tranše**: Export → „Into tranche“ (New tranche / Tranche N).
  Objem se přičte, CI se přepočte váženým průměrem a cena podle smlouvy. Z karty Tranches: detail
  tranše → „PoS list“ (rozbalí seznam certifikátů na polovinu výšky detailu) → „Add certificates“
  otevře Export s touto tranší. Dvojklik na řádek seznamu otevře kartu Certificates s detailem
  řádku (označené jsou všechny řádky stejného PoS; filtry, které by ho skryly, se zruší).
- **Příslušnost k tranši**: řádek PoS patří do tranše podle `Contract_Number` + `Tranche number`
  (pořadí tranše pod smlouvou). Když se v detailu tranše změní smlouva nebo pořadí, aplikace nabídne
  přesunout i řádky PoS a odkazy `Source`/`Destination`; při změně čísla smlouvy totéž pro všechny
  její řádky PoS. Přečíslování předběžných tranší posouvá jejich vazby také.
- **Odebrání certifikátů z tranše**: v „PoS list“ označit řádky → „Remove selected“. PoS se nikdy
  nerozděluje. U prodejní tranše: když jsou označené všechny řádky PoS, PoS se smaže; když jen
  některé řádky víceřádkového PoS, zůstanou v PoS s nulovým množstvím (`Quantity HHV/LHV/MJ` = 0),
  `Sn`, emise a CI se nemění. Když nezůstane žádný řádek s množstvím (ani po postupném odebírání),
  PoS zanikne jako celek. Objem se vždy vrátí do zdrojových (nákupních) řádků. Tranši se sníží
  množství a přepočte CI (CI každého PoS podle `Sn`, mezi PoS váženo objemem), cena a hodnota;
  odkazy `Source`/`Destination` bez zbývajících řádků se odstraní. U nákupní tranše jen celý PoS:
  řádkům se zruší číslo tranše (nejde u řádků, které už byly převedeny). Prázdnou tranši lze rovnou
  smazat. Vygenerované soubory certifikátů zůstávají ve výstupní složce.
- **Source / Destination / Position u tranše**: `Position` se vybírá (Buy / Sell, stejně `Entity_Position`
  u smlouvy). `Source` a `Destination` se vybírají tlačítkem „Select...“ ze seznamu tranší s hledáním
  (všechna slova musí sedět: smlouva, protistrana, měsíc, množství …). Přidaná nebo odebraná tranše
  dostane opačný odkaz (Source ↔ Destination) automaticky.
- **Create tranche** (Certificates): nová tranše dostane `Source` / `Destination` podle `Previous PoS`
  označených certifikátů (odkaz `<PoS>#<řádek>` i jen číslo PoS) a podle řádků, které z nich vznikly.
  Řádky protistrany, které ještě nemají tranši, souhrn vypíše.
- **Mazání řádků v Certificates** (Delete): řádek, který patří do tranše, se odebere stejně jako přes
  „Remove selected“ (objem se vrátí zdrojům, upraví se tranše a odkazy; řádky víceřádkového PoS
  mohou zůstat s nulovým množstvím). Příchozí řádek, který už byl převeden, smazat nejde. Při smazání
  tranše (Tranches nebo předběžné tranše se smlouvou) se odstraní i odkazy na ni v `Source`/`Destination`.
- **Změna množství řádků** (detail prodejní tranše → „PoS list“ → označit řádky → „Change quantity“;
  bez označení všechny řádky): nové HHV každého řádku v rozsahu 0 až aktuální množství + volný objem
  zdrojového řádku. Snížení vrátí rozdíl do zdrojové (nákupní) tranše, navýšení ho ze zdrojového
  řádku vezme – tak lze objem přesouvat i po řádcích. LHV a MJ se přepočtou, `Sn`, emise a CI
  zůstávají. Řádek s 0 zůstane v PoS; PoS bez řádku s množstvím zanikne. Množství, CI, cena a
  hodnota tranše se upraví. Certifikát je potom potřeba vygenerovat znovu.
- **Rozvržení okna** (Settings → Layout): „Save layout“ uloží velikost okna, šířky panelů, šířky
  sloupců a filtry (hledání, filtry sloupců, Direction, Show preliminary); použijí se při dalším
  spuštění. Při zavření se nic neukládá automaticky. „Reset layout“ vrátí výchozí šířky, zruší
  filtry a smaže uložené rozvržení.
- **Bez okna konzole**: `run_pos_tool.bat` spustí aplikaci přes `pythonw` a konzoli hned zavře.
  `run_pos_tool.bat console` nechá konzoli otevřenou (hlášky při spouštění, hledání chyb).
- **Tabulky**: nad každým sloupcem je filtr (`text` obsahuje, `!text` neobsahuje, `=text` rovná se,
  `>10`, `<=5`, `>1.11.2026` porovnání, `-` prázdné). Zaškrtávání oblasti: označit řádky (tažení,
  Shift, Ctrl) a tlačítko „Check marked“ / „Uncheck marked“ (také pravé tlačítko myši, mezerník nebo
  kliknutí na zaškrtávací pole jednoho z označených). „Uncheck all“ zruší všechna zaškrtnutí. Platí v Certificates/Tranches/Contracts i v tabulce řádků v Exportu.
- **Otevření dokladu PoS** (Certificates → Open certificate): hledá v adresáři ze Settings
  („Certificate documents“) ve složkách `<rok>/<měsíc>` a `<měsíc>` (podle data vystavení a měsíce
  dodávky; názvy jako `11`, `2026-11`, `listopad`), pak v celé složce. Soubor musí mít v názvu číslo
  PoS (na velikosti písmen, mezerách, pomlčkách a podtržítkách nezáleží). Více nálezů → výběr, nic → hláška.
- **Otevření faktury** (Tranches → Open invoice): faktury jsou uložené u PoS dokladů, hledá se stejně
  podle `Invoice number` tranše (více čísel oddělených `;` se hledá každé zvlášť) ve složkách měsíců
  jejích PoS a měsíce tranše.
- **Otevření smlouvy** (Contracts → Open contract): složka smluv ze Settings („Contracts (archive)“)
  s podsložkami po letech (`2026`, `Smlouvy 2026`); nejdřív roky z `Deal_Date`, `Start_Date` a
  `End_Date`, pak celá složka. V názvu souboru je naše číslo smlouvy nebo číslo protistrany.
- **Ruční úprava řádku PoS** (Certificates): když se změní objem, CI, Sn, koeficient, smlouva nebo
  tranše řádku, aplikace se zeptá, jestli přepočítat jeho tranši (objem = součet HHV řádků, CI, cena,
  hodnota). Navázané tranše (Source/Destination) ani odchozí PoS se nemění – ty je potřeba upravit ručně.
- **Chybějící údaje**: když při vystavení PoS (Export, Generate certificate) chybí entita, vzor čísla
  PoS, adresy, číslo certifikátu, surovina, země původu nebo CI, aplikace se na ně zeptá v jednom
  okně. Co zůstane prázdné, bude prázdné i na PoS (a objeví se v poznámkách). Adresy a číslo
  certifikátu lze zaškrtnutím „Remember“ uložit do Settings pro další PoS. Zrušení dialogu nic nezmění.
- **Certifikát**: vyplňuje se `templates/PoS_Template_4.0.xlsx` na úrovni XML, takže zůstanou
  zaškrtávací pole a rozbalovací seznamy. Volitelně se exportuje PDF (Excel nebo LibreOffice).
- **Ukládání**: před každým uložením se databáze zálohuje (`_backup_pos_tool` vedle databáze nebo
  složka ze Settings; promazávají se jen zálohy této databáze). Zapisují se jen buňky, které se změnily;
  buňka, kterou nikdo neměnil, si i při posunu řádku (smazání řádku nad ní) ponechá původní obsah,
  sloupce bez názvu se posouvají s řádkem. Po každém zápisu se zapsané buňky přečtou zpět; při chybě
  se soubor vrátí do stavu před uložením. Pokud soubor mezitím změnil někdo jiný (data, vložený sloupec
  nebo řádek nad hlavičkou), uložení se odmítne a data se načtou znovu. Vzorce v jiných sloupcích než
  `Value [EUR]` se při posunu řádku nahradí hodnotou.
- **`.xlsx` / `.xlsm` (doporučeno)**: změněné buňky se zapíšou přímo do XML listu v souboru, bez
  Excelu (uložení exportu kolem 0,2 s). Ostatní části souboru (styly, ostatní listy, ověření dat,
  makra) se zkopírují beze změny; nový řádek převezme formát řádku nad ním, rozsah automatického
  filtru se prodlouží, `Value [EUR]` zůstává vzorec a Excel sešit při otevření přepočítá. Zapsané
  buňky se po uložení načtou zpět a porovnají; při chybě se soubor vrátí ze zálohy a uloží se jinak.
  Je-li databáze otevřená v Excelu (soubor `~$…`), zapisuje se do otevřeného sešitu přes Excel.
  Převod: v Excelu „Uložit jako → Sešit Excelu (.xlsx)“ (s makry `.xlsm`) a v Settings vybrat nový
  soubor. Tabulky („Formátovat jako tabulku“) zápis nerozšiřuje – listy mají být obyčejné rozsahy.
- `.xlsb` se ukládá přes Excel (balíček `xlwings`, pouze Windows). Je-li databáze
  otevřená v Excelu, zapíše se do otevřeného sešitu a uloží. Po uložení se kontroluje, že se soubor změnil.
- **Ukládání SQL dotazy** (Settings → Save method = `sql`; výchozí `auto` ukládá přes Excel, který zůstává skrytě spuštěný – uložení pod 1 s): databáze se otevře jako
  databáze přes ovladač Microsoft ACE OLEDB (součást Office) a zapíšou se jen změněné buňky
  (`UPDATE [PoS$G15:G15] SET F1='…'`), i u nových řádků. Excel se nespouští. Po zápisu se
  buňky načtou zpět a porovnají; při chybě se soubor vrátí ze zálohy a použije se zápis přes Excel.
  Je-li databáze otevřená v Excelu, zapisuje se rovnou přes Excel. Omezení: nový řádek tranše dostane
  ve sloupci `Value [EUR]` hodnotu místo vzorce. Příkaz `DELETE` ovladač pro Excel nepodporuje, proto
  se při smazání následující řádky posunou nahoru a poslední řádek se vyprázdní (zůstane jen formát).
  Ovladač musí mít stejnou bitovou verzi jako Python (64bit). Když chybí, ve stavovém řádku je
  „fallback used“ a ukládá se přes Excel; doinstalovat jde „Microsoft Access Database Engine 2016
  Redistributable“ (x64).
- **Rychlost startu a exportu**: Overview a Prediction se počítají (a knihovna pandas načítá) až
  při otevření karty. Hned po startu se na pozadí spustí skrytý Excel, takže první uložení ani první
  PDF nečekají na jeho start (stav ve stavovém řádku: „Excel ready“). Při ukládání přes Excel okno
  nezamrzne, jen se nedá klikat. PDF certifikátů po exportu vzniká na pozadí – výsledek exportu se
  ukáže hned a stavový řádek oznámí „PDF ready“. Stavový řádek ukazuje i dobu startu aplikace.
- **Diagnostika** (Settings → Run diagnostics): na dočasné kopii databáze vyzkouší uložení přes SQL,
  Excel a openpyxl, certifikát a PDF a změří časy. Databáze se nemění. Zprávu jde zkopírovat
  (Copy report) a uloží se i do `pos_tool_diagnostics.txt` vedle aplikace.
- **Rychlost**: čtení přes `python-calamine` (cca 5× rychlejší než openpyxl). Ukládají se jen změněné
  listy a přes Excel jen změněné řádky. Bez Excelu (openpyxl) se `.xlsx` přepisuje celý, což je u velké
  databáze pomalé. Doba načtení a posledního uložení je ve stavovém řádku.
  Tipy: databázi mít na lokálním disku nebo rychlém síťovém disku (zálohy a zápis po síti trvají),
  nechat ji otevřenou v Excelu (zápis jde rovnou do otevřeného sešitu), smazat prázdné naformátované
  řádky pod daty, staré zálohy omezit v Settings (`keep_backups`).
- Změny v Settings se ukládají tlačítkem Save settings; při odchodu z karty se neuložené změny nabídnou k uložení.

## Testy

```bash
python -m pytest -q
```

Testy používají smyšlenou databázi (`tests/fixtures.py`) se stejnými sloupci jako skutečný registr.
