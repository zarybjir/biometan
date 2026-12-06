# CLAUDE.md

Pokyny pro práci v tomto repozitáři.

## Projekt

PoS tool: desktopová aplikace v Pythonu (PySide6) pro správu certifikátů PoS (Proof of Sustainability)
pro biometan. Data jsou v excelové databázi *Biomethane Register* (listy `Contracts`, `Tranches`,
`PoS`, `INFO`), výstupem jsou certifikáty vyplněné do šablony ISCC `templates/PoS_Template_4.0.xlsx`.
Zadání a popis karet: `README.md`.

## Příkazy

- Spuštění: `python -m pos_tool [cesta_k_databázi]`; na Windows `run_pos_tool.bat`.
- Testy: `python -m pytest -q` (UI testy běží offscreen; v Linuxu je potřeba `libegl1`).
- Kontrola vzhledu bez displeje: `QT_QPA_PLATFORM=offscreen`, okno uložit přes `window.grab().save(...)`.

## Struktura

- `pos_tool/schema.py` – názvy sloupců 1:1 podle hlavičky v Excelu (včetně překlepů jako
  `Total emmissions`, `low ILUC risk ` s mezerou na konci), typy sloupců, povinné sloupce, vzorce.
- `pos_tool/workbook.py` – čtení buněk listů (`read_sheets`: python-calamine, záložně pyxlsb/openpyxl),
  `StoreError`. Sešity (databáze i counterparty list) čte jen tato funkce.
- `pos_tool/sheet.py` – list v paměti (`Sheet`), převod hlavičky a řádků (`rows_from_matrix`),
  `coerce`, `cell_key`, `tranche_value`. `Sheet.changes()` spočítá změněné buňky (`writers.CellOp`/`SheetOps`).
- `pos_tool/store.py` – `Database`: načtení, uložení (zapisovače jen provedou `SheetOps`:
  `xmlwriter.py` pro `.xlsx/.xlsm`, `writers.py` Excel přes xlwings a openpyxl, `sqlwriter.py` ACE),
  zálohy, kontrola změn obsahu před uložením.
- `pos_tool/ooxml.py` – společné pomocné funkce pro XML uvnitř `.xlsx` (buňky, vazby, `calcPr`, zip).
- `pos_tool/domain/register.py` – smlouvy a tranše: cena podle CI, předběžné tranše, nahrazování.
  Plán předběžných tranší (`save_preliminary_plan`) upravuje existující řádky na místě (stejný měsíc
  přednostně), přidává/maže jen rozdíl; prázdné CI zůstává prázdné (cena = `Price_Base`).
  Hodnota tranše: `sheet.tranche_value`; přepis odkazů Source/Destination: `register._rewrite_refs`.
- `pos_tool/domain/transfer.py` – export (převod certifikátů), nepřevedené objemy, číslování PoS.
  `transfer()` má tři kroky: `_check_request` + `_sides` (entita, vzor čísla, strany) → `_previews`
  (odchozí řádky a dotazy na chybějící údaje) → `_issue` (čísla PoS, tranše, nové řádky).
- `pos_tool/domain/analytics.py` – Overview a Prediction (pandas); `deliveries_by_contract` = smlouvy ×
  měsíce (In/Out/All, objem nebo hodnota, řádky Total / Total in + Total out).
- `pos_tool/domain/counterparties.py` – counterparty list (adresy, čísla certifikátů) a kontroly.
- `pos_tool/domain/importer.py` – import příchozích PoS: `ImportedPoS`, rozhraní `Reader`, `register_reader`,
  `TableReader` (vzor), `register_function` + `records_to_pos` (napojení stávajícího kódu, záznamy
  = řádky PoS s vlastními názvy polí), `check`, `import_pos`. Čtečky: `pos_tool/readers/` a složka
  ze Settings `import_code_folder` mimo repozitář (načte `importer.load_readers`). Návod: `docs/IMPORT.md`.
- `pos_tool/domain/checks.py` – `downstream` (odchozí PoS z opravených řádků, převod nad rámec řádku)
  a `month_close` (otevřené body do měsíce: `Finding`, oblasti `AREAS`). Nic nemění.
- `pos_tool/changelog.py` – historie změn (CSV): `collect` z `Sheet.row_changes` před zápisem,
  `append` po úspěšném uložení (`Database.save(action=...)`, `Database.change_log`).
- `pos_tool/certificate.py` – vyplnění šablony PoS přímo v XML (zip).
- `pos_tool/ui/` – okno a karty, jedna karta = jeden modul (`tab_certificates.py`, `tab_tranches.py`,
  `tab_contracts.py`, `tab_export.py`, `tab_import.py`, `tab_month_close.py`, `tab_settings.py`,
  `tabs_analytics.py`). `widgets.SheetTab` je
  společný základ karet listů (mazání: `marked_rows` → potvrzení → `remove` → `after_delete` → uložení);
  `tabs_analytics.AnalyticsTab` počítá jen viditelnou kartu.
- `tests/fixtures.py` – smyšlená databáze se stejnou strukturou jako skutečný registr.

## Pravidla a rozhodnutí

- Řádky listů jsou v paměti jako `list[dict]` klíčovaný textem hlavičky. Nové sloupce v Excelu se
  načtou automaticky (jako text); typ přidej do `schema.py`.
- Ukládání (`Database.save`): zapisují se jen buňky, jejichž obsah se liší od souboru. `Sheet.disk`
  drží původní hodnoty buněk ze souboru; buňka, kterou uživatel neměnil, se i při posunu řádku zapíše
  původní hodnotou (text v číselném sloupci, číslo v textovém). Řádky jsou husté pod hlavičkou.
  Sloupce bez hlavičky (`_colN`) a hodnoty vpravo za hlavičkou se zapisují s řádkem (v UI skryté).
  `Value [EUR]` je vzorec `=J{r}*H{r}` (nový řádek ho dostane, existující si ho nechá), sloupec
  `filter` v PoS se nezapisuje. Vzorce v jiných sloupcích se při posunu řádku přepíšou hodnotou
  (čtečka vrací jen hodnoty) – známé omezení.
- Postup zápisu pro všechny zapisovače: záloha (nebo dočasná kopie `~safety_`) → zápis → zpětné
  přečtení zapsaných buněk a hlavičky (`_verify`) → při chybě obnova souboru a další zapisovač.
- Konflikt (`changed_by_others`): jiný obsah datových sloupců, jiná hlavička nebo její řádek
  (vložený sloupec/řádek) → `ConflictError`. Zálohy `<název>_RRRRMMDD_HHMMSS[_n].<přípona>`;
  promazávají se jen soubory přesně tohoto tvaru.
- Duplicitní názvy sloupců se při načtení odliší příponou ` (2)` a ohlásí ve stavovém řádku
  (`Database.warnings`). Hlavičky se párují tolerantně na názvy ze `schema` (C/T/P).
- Šablonu PoS **neotvírat přes openpyxl pro zápis** – zahodí zaškrtávací pole (form controls)
  a rozšířené validace dat. Upravuje se jen XML listu `PoS form` (+ ctrlProps/VML u nepropojených
  zaškrtávacích polí „Same as address…“) a nastavuje se `fullCalcOnLoad`.
- Odkazy `Previous PoS` se porovnávají přes `norm_key` (`TransferIndex.by_ref`, `sources`). Koeficient
  HHV/LHV se předává vždy ze `Settings.defaults` (`line_hhv(row, coefficient)`, žádná výchozí 1.1).
- Vzor čísla PoS kontroluje jedna funkce `transfer.pattern_error` (Settings i export); čísla PoS se
  při exportu spočítají před první změnou dat. Odpovědi „Remember“ vrací `TransferResult.remember`,
  do Settings je zapíše `transfer.apply_remembered` až po úspěšném uložení.
- Identita PoS = `PoS_Number` + `Batch` (`transfer.pos_key`, prázdný batch = 1; zobrazení
  `pos_label`, seskupení `by_pos`). `by_pos_number` (jen číslo) je jen pro starší odkazy bez řádku.
  Odchozí PoS mají `Batch` = 1, z každého příchozího batche vznikne samostatný odchozí PoS.
- Vazba odchozího řádku na příchozí: `Previous PoS = <PoS_Number>#<Line>`, pro batch ≥ 2
  `<PoS_Number>#B<Batch>#<Line>` (`transfer.line_ref`); příchozí řádek dostane
  číslo nového PoS do `Following PoS` (`;` oddělovač). Starší řádky s vyplněným `Following PoS` bez
  `#` odkazů se berou jako plně převedené.
- Entita (vzor čísla PoS) se hledá tolerantně (`transfer.resolve_entity_code`): kód nebo název,
  pořadí cílová smlouva → nákupní smlouva → `default_entity`.
- XML zapisovač (`xmlwriter.py`, `.xlsx/.xlsm`, výchozí): parsuje jen zapisované řádky (lxml v obalu
  `<wrap>` s xmlns z kořene listu), ostatní řádky a části zipu zůstávají jako původní bajty. Styl nové
  buňky z řádku nad ní, texty jako inlineStr, data jako sériová čísla, `fullCalcOnLoad`
  (`ooxml.full_calc_on_load`, na místo dané schématem), `calcChain.xml` se odstraní, prodlužuje se
  `dimension`, `autoFilter` a `_xlnm._FilterDatabase`. Přepsání předlohy sdíleného vzorce, kterou
  používají nepřepisované buňky, → `XmlWriterError` a uloží se jinak. Soubor otevřený v Excelu (`~$`)
  → zápis přes Excel.
- Pořadí zapisovačů v `Database.writers()` (auto): `.xlsx/.xlsm` `xml` → `excel` → `sql` → `openpyxl`;
  `.xlsb` `excel` → `sql`. Excel s běžícím skrytým oknem uloží změnu exportu za ~0,8 s; zapisuje
  obdélníky buněk (`writers.blocks`). ACE na reálném .xlsb nepřijal adresaci buněk (F1 neznámé) –
  viz `sqlwriter.probe`. SQL: jedna `UPDATE [List$AV15:AV15]` na buňku, vzorce nepřepisuje.
  Testy SQL běží přes falešný ovladač `_fake_ace` v `tests/test_domain.py`.
- Zápis přes xlwings jde do sešitu otevřeného v Excelu, pokud existuje; když se soubor nezměnil
  (`mtime_ns` + velikost), je to chyba.
- Filtry sloupců: `ui/column_filter.py` (`ColumnFilterRow`, `matches`); `FilterProxy.column_filters`
  pro modely, `hide_rows` pro QTableWidget. Zaškrtnutí označené oblasti: `widgets.install_check_area`
  a `column_filter.install_check_area_widget` (kliknutí do označení nemění výběr).
- Vazby tranší: `register.link_tranches` (Source/Destination, `<smlouva>#<tranše>`, `;`),
  `add_to_tranche` (přičtení objemu, vážené CI), `rename_contract_refs`. Sloupce jsou volitelné –
  když v sešitu chybí, hodnoty se nezapisují.
- Excel automatizace (uložení přes xlwings, PDF) běží jen ve vlákně `excel_thread` (COM objekty patří
  vláknu); skrytý Excel vlastní `excel_thread.excel_app()`. Po startu se skrytý Excel spustí na pozadí (`prewarm`; vypnout `prewarm_excel: false` v settings.json), UI čeká přes `excel_thread.waiter`
  (okno se překresluje). PDF po exportu: `certificate.generate(..., pdf_jobs=[])` vrátí hned, stav
  ve stavovém řádku. Excel se zavírá v `aboutToQuit` → `excel_thread.shutdown`.
- Rychlý start: pandas se načítá až při zobrazení Overview/Prediction (nic v UI ho neimportuje
  na úrovni modulu); `run_pos_tool.bat` kontroluje balíčky přes `find_spec` jedním voláním Pythonu.
- `run_pos_tool.bat` spouští `pythonw` (bez konzole); chyby při startu ukáže MessageBox
  (`__main__._message_box`) a log. Parametr `console` = spuštění s konzolí.
- Tranši identifikuje dvojice smlouva + `Tranche number` (pořadí pod smlouvou); řádek PoS do ní patří
  přes `Contract_Number` + `Tranche number`. Při změně čísla smlouvy/tranše se řádky PoS a odkazy
  Source/Destination přesouvají (`register.rename_tranche`, `rename_contract_pos`).
- Výběrová pole v editoru: `SheetTab.custom_fields` → `ui/ref_picker.py` (`choice_field` pro Buy/Sell,
  `RefsField` + `RefPicker` pro Source/Destination). Ruční změna Source/Destination → `register.sync_links`
  (opačný odkaz u druhé tranše). `create_tranches_from_pos` propojí tranše přes `TransferIndex.sources`
  (i starší `Previous PoS` jen s číslem PoS) a `followers`.
- Export převádí PoS vždy celý (`transfer.whole_pos`: chybějící řádky téhož PoS a tranše s objemem 0,
  řazení podle `Line`; PoS bez jakéhokoli objemu se vynechá); v UI zaškrtnutí řádku zaškrtne celý PoS (`ExportTab.set_checked`) a PoS je
  vidět, dokud má některý řádek zbytek. Nulové řádky dostanou `Previous PoS`/`Following PoS` jako ostatní.
- Odebrání řádků z tranše: `transfer.remove_from_tranche` (vrací objem zdrojům, `register.remove_link`).
  Mazání řádků v Certificates jde přes ni (`CertificatesTab.remove`); smazaná tranše → `register.unlink_tranche`.
  PoS se nerozděluje: část řádků víceřádkového PoS se jen vynuluje (množství 0, `Sn` a CI beze změny);
  bez řádku s množstvím PoS zaniká celý.
  Změna množství řádků vydaného PoS: `transfer.set_line_quantities` (navýšení jen z volného
  objemu zdrojového řádku, `available_for`; nejdřív se ověří celé zadání – součet změn na zdrojový
  řádek –, teprve pak se mění data).
  CI PoS = vážené `Sn` (`transfer.pos_ci`), CI tranše = CI PoS vážené objemem (`transfer.tranche_ci`).
- Rozvržení: `ui/layout.py` (`capture`/`apply`/`reset`), uloží se jen tlačítkem v Settings
  (`settings["layout"]`), widgety se párují podle pořadí v okně; filtry sloupců podle názvu sloupce
  (`column_filter_headers`).
- Přečíslování tranše v Tranches: odkazy Source/Destination ostatních tranší jdou vždy s ní
  (`register.rename_tranche_refs`), řádky PoS jen po potvrzení (`rename_tranche`).
- Dvojklik v PoS listu tranše → `MainWindow.open_certificate` → `SheetTab.show_record`.
- Doklady PoS hledá `archive.find_documents` (Settings `certificate_archive`), faktury tranše
  `archive.find_invoices` (ve stejném archivu u PoS), smlouvy `archive.find_contract_documents`
  (Settings `contract_archive`, podsložky po letech). Otevření s výběrem: `ui/documents.open_document`.
  Číslo v názvu souboru: `archive.name_contains` (oddělovače se ignorují, číslo nesmí být částí delšího čísla).
- Ruční úprava řádku PoS v Certificates (`TRANCHE_COLUMNS`) → dotaz Ano/Ne → `transfer.recalculate_tranche`
  (jen tranše řádku, navázané tranše a odchozí PoS se nemění); po uložení (`SheetTab.after_save`)
  informace o navazujících odchozích PoS (`checks.downstream`).
- Historie změn: `AppState.save(parent, action)` – akce se jmenuje podle kroku („Export“, „Import“,
  „Edit PoS“, „Delete Tranches“…). Log nejde zapsat → uložení platí, důvod v `Database.save_note`.
  Výchozí cesta `changelog.default_path` (vedle databáze), Settings `change_log`, `change_log_path`.
- Month close počítá jen na tlačítko a pak při změně dat, když je karta vidět; hledání dokladů
  v archivu jen se zaškrtnutím (síťový disk).
- Chybějící údaje se nehlásí chybou, ale dotazem (`domain/missing.py`, dialog `ui/dialogs.py`):
  doménové funkce dostanou `ask` a dotazy pokládají před jakoukoli změnou dat; zrušení = `Cancelled`.
  Zapamatované adresy protistran jsou v Settings `counterparty_info`.
- Platnost smlouvy v měsíci: `register.contract_valid` (Export nabízí jen platné prodejní smlouvy).
- Směr smlouvy podle `Entity_Position`: `Buy` = příchozí, `Sell` = odchozí.
- Cena: `Price_Base + slider`, slider = `(CI_Base − CI) × Price_Step`. Zaokrouhlení podle Settings
  `pricing` (`register.Pricing`, výchozí: vážené CI na 1 desetinné místo, slider na 1, cena na 2);
  `unit_price` dostává `Pricing` vždy explicitně (`Pricing.from_settings`). Zaokrouhlení jako Excel ROUND
  (polovina od nuly, `util.round_half_up`), ne Python `round`.
- Karta Settings: kategorie vlevo (`nav`), stránky vpravo (`_add_page`, `show_page`).
- Nahrazení předběžné tranše: vždy první předběžná (`register.insert_real_tranche`), shoda objemu podle
  `register.Tolerance` (Settings `volume_tolerance` MWh a `volume_tolerance_pct` %, platí větší).
- Detail smlouvy: `TranchesPanel` (všechny tranše, dvojklik → `MainWindow.open_tranche`) a `PlanPanel`
  („Update plan“ = `ContractsTab.update_plan`, uloží jen plán). `QLocale.setDefault` se volá před
  vytvořením hlavního okna (widgety dědí locale okna).
- Hodnoty, které na PoS chybí, se doplňují z `Settings.defaults`, ne natvrdo v kódu.
- Settings: vzory čísel PoS se kontrolují před jakýmkoli přiřazením; polí entit je tolik, kolik entit,
  plus jedno prázdné.
- `settings.json` se zapisuje atomicky (dočasný soubor + `os.replace`); nečitelný soubor se při startu
  přejmenuje na `settings.json.bad` a důvod je ve stavovém řádku (`Settings.load_error`).
- Skutečná data (databáze `.xlsb`, e-maily `.msg`, counterparty list) do repozitáře nepatří –
  repozitář je veřejný. Testy používají jen `tests/fixtures.py`.
- `run_pos_tool.bat` nesmí vytvářet virtuální prostředí: zásady skupiny u uživatele blokují
  `python.exe` ve složce `.venv`. Používá systémový Python (`py -3` / `python`) a `pip install --user`.

## Styl

- Importy na začátku modulu; odložené jen pandas a volitelné balíčky (xlwings, pywin32, openpyxl,
  pyxlsb, calamine) a zapisovače ve `store` (cyklus/rychlý start). Atributy zakládat v `__init__`.
- Úpravy dat z UI přes `widgets.attempt` (chyba → `state.discard()` + hláška); dotaz na náhradu
  předběžné tranše `dialogs.replace_decision`.
- Čísla v UI jen přes `util.fmt_number` (mezery mezi tisíci, desetinná čárka, `trim` bez koncových nul),
  žádné `f"{x:.2f}"`. Spin boxy: `widgets.NUMBER_LOCALE` (en_SE, nastaví `MainWindow`); textová pole
  s číslem `widgets.NUMBER_INPUT`; zadání s čárkou i tečkou převádí `util.to_float`.
- Texty v aplikaci jsou anglicky (stejně jako názvy karet a sloupců) a v neutrálním tónu.
- Vzhled: čistý plochý styl, jedna akcentová barva, světlý/tmavý režim. Barvy a QSS jen v
  `ui/theme.py`, ikonky v `ui/icons/`. Tabulky přes `style_table()` (i plynulé scrollování po pixelech,
  jiné seznamy `smooth_scroll()`), tlačítka přes `widgets.button()`
  s variantou `primary` / `danger` / `ghost`. Nepoužívat natvrdo barvy v jednotlivých kartách.
- Dokumentace pro uživatele (README) je česky.
- Před commitem spusť testy.

## Otevřené body

- Import: hotový rámec a karta; šablony dodavatelů čte stávající kód kolegy, který se napojí ze složky
  `import_code_folder` (`docs/IMPORT.md`). Napojení zatím není hotové.
- Zkušební provoz na reálné databázi podle `docs/ZKUSEBNI_PROVOZ.md` zatím neproběhl.
- Formát counterparty listu není známý; mapování sloupců je v Settings.
- Zápis do `.xlsb` přes xlwings ani SQL přes ACE OLEDB nejsou otestované na reálném Windows/Office.
- XML zápis je otestovaný na souborech z openpyxl a na upraveném XML ve stylu Excelu, ne na
  skutečném sešitu uloženém Excelem.
