# Zkušební provoz – kontrolní postup

Aplikace je otestovaná automatickými testy na smyšlené databázi. Na skutečném Windows a Office
a se skutečnou databází se zatím nikdy nespustila. Tento postup to ověří, než se přejde na ostrý provoz.
Celý se dělá **na kopii databáze**, ostrá databáze se nemění.

Doporučení: projít jeden celý měsíc paralelně se stávajícím postupem a výsledky porovnat.

## 0. Příprava

- [ ] Zkopírovat databázi (`.xlsb`) do samostatné složky, např. `C:\pos_test\Biomethane Register.xlsb`.
- [ ] Spustit `run_pos_tool.bat`. První spuštění doinstaluje chybějící balíčky (`pip install --user`).
- [ ] Settings → Database: vybrat **kopii** databáze, nastavit složku záloh (např. `C:\pos_test\zalohy`).
- [ ] Settings → Certificates: šablona PoS, výstupní složka (testovací), archiv dokladů a smluv
      (stačí jen pro čtení, aplikace do archivu nezapisuje).
- [ ] Settings → Counterparty list: soubor a názvy sloupců. Pod nastavením se nesmí ukázat chyba.
- [ ] Settings → Application → **Run diagnostics**. Výsledek uložit nebo vyfotit.
      Ukazuje, který způsob ukládání funguje a jak dlouho trvá.

Kdykoli se objeví chyba, poznamenat si přesný text hlášky a stavový řádek dole v okně.
Chyby aplikace se zapisují do `pos_tool_error.log` ve složce aplikace (případně v domovské složce
uživatele).

## 1. Načtení

- [ ] Stavový řádek ukazuje počty smluv, tranší a řádků PoS. Porovnat s Excelem (počet řádků listů).
- [ ] Stavový řádek nehlásí duplicitní nebo neznámé sloupce. Pokud ano, poznamenat.
- [ ] Certificates, Tranches, Contracts: náhodně porovnat 3–5 záznamů s Excelem
      (čísla, data, desetinná místa, prázdné buňky).

## 2. Ukládání (nejdůležitější)

- [ ] Tranches: u jedné tranše změnit `Comment` nebo `Invoice number` a uložit.
- [ ] Stavový řádek: „last save … (excel)“ nebo jiný způsob. Zapsat čas.
- [ ] Zavřít aplikaci, otevřít kopii v Excelu a zkontrolovat:
  - změněná buňka má novou hodnotu
  - vzorce (`Value [EUR]` a další) fungují a přepočítají se
  - formáty čísel a dat, filtry a ostatní listy jsou beze změny
- [ ] Ve složce záloh vznikla záloha `<název>_RRRRMMDD_HHMMSS.xlsb` a jde otevřít.
- [ ] **Obnova ze zálohy:** zavřít aplikaci, zálohu zkopírovat přes kopii databáze, spustit aplikaci.
      Načte se stav před změnou.

## 3. Souběžná práce

- [ ] Kopii databáze otevřít v Excelu a v aplikaci něco uložit. Změna se zapíše do otevřeného sešitu
      (přes Excel). Excel pak sešit uloží.
- [ ] V Excelu změnit buňku a uložit. V aplikaci (bez Reload data) změnit jiný záznam a uložit.
      Aplikace má ohlásit „changed by someone else“, načíst data znovu a nic nepřepsat.

## 4. Měsíc v aplikaci

Pro jeden skutečný měsíc, stejně jako se dělá dnes:

- [ ] Contracts: založit nebo upravit smlouvu, doplnit plán (měsíc, objem, CI) → **Update plan**.
      V seznamu tranší smlouvy se objeví preliminary tranše.
- [ ] Import (až bude napojený kód kolegy) nebo ruční zadání příchozích PoS v Certificates.
      Vytvoří se reálná tranše a nahradí první preliminary. Při rozdílu objemu se aplikace zeptá.
- [ ] Export: převést certifikáty na odběratele a zkontrolovat:
  - čísla nových PoS
  - vyplněný certifikát ve výstupní složce (otevřít v Excelu, zaškrtávací pole, adresy)
  - případně PDF
- [ ] Tranches: cena, CI a hodnota nové tranše sedí s ručním výpočtem.
- [ ] Certificates: opravit objem příchozího řádku, který už byl převedený. Aplikace:
  - nabídne přepočet tranše
  - ukáže navazující odchozí PoS a případný převedený objem nad rámec řádku
- [ ] **Month close**: zvolit měsíc a zkontrolovat seznam otevřených bodů:
  - nepřevedené objemy
  - preliminary tranše minulých měsíců
  - tranše bez faktury
  - nesoulad objemů

  Dvojklik otevře záznam. Volitelně zapnout hledání dokladů v archivu a ověřit, jak dlouho trvá.
- [ ] Overview a Prediction: čísla za měsíc odpovídají dnešnímu přehledu.

## 5. Historie změn

- [ ] Settings → Database → **Open change log**. Soubor `<název databáze>_changes.csv` vedle databáze
      obsahuje všechny změny z bodů 2–4: čas, uživatel, akce (Export, Edit PoS…), záznam,
      sloupec, starou a novou hodnotu.
- [ ] Pokud má log ležet jinde (např. mimo sdílenou složku), nastavit cestu v Settings.

## 6. Vyhodnocení

| Oblast | Výsledek | Poznámka |
|---|---|---|
| Načtení |  |  |
| Uložení a obnova ze zálohy |  |  |
| Souběžná práce |  |  |
| Smlouvy a plán |  |  |
| Import / ruční zadání |  |  |
| Export a certifikát |  |  |
| Oprava řádku a navazující PoS |  |  |
| Month close |  |  |
| Historie změn |  |  |
| Rychlost (načtení, uložení, export) |  |  |

Při chybě poslat text hlášky, stavový řádek, výsledek diagnostiky a log. **Data z databáze
neposílat do veřejného repozitáře.**
