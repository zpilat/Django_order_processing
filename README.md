# Django Order Processing

Interní aplikace pro správu zakázek od příjmu přes tepelné zpracování a kontrolu kvality až po expedici. Eviduje zákazníky, kamiony, zakázky, bedny, šarže a jejich průchody pracovišti. Obsluha pracuje v Django administraci nebo v provozních obrazovkách se skenováním kódů.

## Funkce

- Zákaznické doby šesti zkoušek ve formátu `mm:ss`: prohyb, krut a ohyb pro celý vzorek bedny; tvrdost jádra, tvrdost povrchu a vrstva pro jedno měření na jednom vrutu. Přehled kontrolorů z nich počítá orientační čas podle skutečného měřiče a dne měření; chybějící sazba je nula. Prohyb po koulení a rovnání se započítá přímo při zápisu, ostatní zkoušky po dokončení kontroly. Při běžné kontrole s neshodou Křivost přidá zápis druhého počtu křivých ještě jednu dobu prohybu za cyklus. Viz [pravidla výpočtu](docs/manual_prehledy_a_ukazatele.md#orientační-doby-měření).

- Společný export podkladů pro OMEGU s náhledem a kontrolami: SPX má kalení po bednách, EUR kalení po zakázkách a souhrny tryskání podle sazeb EUR/kg. Zapnuté účtování zinkování export blokuje u všech zákazníků. Rozšíření EUR nejprve ověřte v testovací kopii OMEGY. Viz [manuál exportu](docs/manual_export_omega.md).
- Import dodacích listů z XLSX s náhledem, validací a atomickým uložením; artikly zůstávají textem.
- Evidence beden, technologických stavů, pozic, priorit, pozastavení a historie změn.
- Odeslání do zinkovny ukládá společný seznam beden a údaje pro očíslovaný dodací list. Při tisku dodacího listu i objednávky se netto hmotnost a počet kusů načítají z aktuální bedny. Před odjezdem lze bedny přidat nebo odebrat. [Postup odeslání a tisku](docs/manual_bedna.md#44-zinkování-v-zinkovně)
- Typ zinkování na předpisu určuje požadovanou minimální tloušťku. Nákupní sazby v EUR/kg netto se nastavují podle typu, zinkovny a délkového pásma. Historie sazeb ukazuje hodnoty před úpravou i po ní. [Číselníky zinkování](docs/manual_ciselniky.md#typy-a-nákupní-ceny-zinkování)
- Ze seznamu odeslání lze po kontrole všech beden vytisknout objednávku zinkování v PDF se stejným číslem jako dodací list. Vychází z uloženého závozu a aktuálních nákupních sazeb. [Tisk objednávky](docs/manual_bedna.md#objednávka-zinkování)
- Grafický přehled obsazenosti pozic A–J s barevným rozlišením beden Navezeno a K navezení a jejich celkovými počty. Plánované bedny odpovídají rozmístění a pořadí ve spodní tabulce; přesuny šipkami obnovují obě části přes HTMX bez načtení celé stránky. Stejné rozlišení stavů používá mřížka při výběru pozice v administraci. [Přehled beden k navezení](docs/manual_prehledy_a_ukazatele.md#3-seznam-beden-a-přehled-k-navezení) · [Výběr pozice](docs/manual_bedna.md#43-omezení-pro-k_navezeni-a-navezeno).
- Dodatečná rekonstrukce chybějící historie fakturačních voleb po migraci 0250: příkaz `doplnit_historii_fakturace` nabízí náhled, zkoušku s rollbackem a atomické doplnění bez změny aktuálních beden. Viz [postup opravy](docs/oprava_historie_fakturace_0250.md).
- Hromadné návraty do Přijato, označení K expedici, odeslání do zinkovny, vrácení expedice a přesuny pozic v přehledu K navezení ukládají změnu i historii v jedné transakci, s pracovníkem a popisem akce. Viz [historie hromadných změn](docs/manual_bedna.md#82-historie-hromadných-změn).
- Potvrzení K navezení ověřuje celý výběr, aktuální Přijato a pozastavení pod zámkem. Odeslání do zinkovny vyžaduje uložené rozhodnutí bez nepotvrzených změn měření: Uvolněno, QS s odchylkou nebo Neshodu u atypické bedny s libovolnými důvody i bez důvodu, u běžné jen se samotnou Křivostí. Expediční služby samy ověřují stav K expedici, technologické stavy a pozastavení; výjimka pro starší běžné bedny s papírovou kontrolou zůstává zachovaná.
- Atypický průběh pro reklamace a samostatné operace: potvrzovaná akce Přijato → Zkontrolováno s Neshodou bez důvodu, nepovinná měření a individuální výjimky fakturace. Zadané prohyby se dál vyhodnocují; při uložení kontroly se rovnání nastaví podle měření po rovnání, případně po TZ. Bez měření po rovnání se zachová Koulení/Rovná se; bez obou měření zůstane ruční stav zachovaný vždy. Viz [manuál beden](docs/manual_bedna.md#atypický-průběh-reklamace-a-samostatné-operace).
- Původní reklamační akce Přijato → Zakaleno je odstraněná. Atypické přechody se nezapočítávají do Zpracováno ani souvisejícího podílu křivých v Toku zboží; skladové přehledy je nadále zahrnují.
- Rychlé založení šarže pro pracoviště 1–6, zadání beden do pater roštu a tisk průvodky. Výběr beden zde i v deníku kroku šarže hledá pouze podle čísla bedny; přesná shoda má přednost před hledáním podle části čísla.
- Deník kroků šarže, přesuny mezi pracovišti a začátek i konec včetně data.
- Skenování beden kamerou nebo čtečkou a provozní změny stavů. Pohyb bedny v administraci i po skenu ukazuje rošt při nakládání se zvýrazněnou bednou přímo v kartě šarže. Rozbalením zobrazíte kroky šarže. Při potvrzení Zakaleno se automaticky vyhodnocuje tryskání podle zahájených kroků šarží a při částečném otryskání požadované bedny se před uložením zobrazí varování.
- Kontrola beden: jednotlivá měření, čistota, uložení, počty křivých vrutů, uvolnění a důvody neshody; automatické důvody Křivost a Čistota, vynucené Jiné při Uložení NOK, omezení uvolnění podle nálezu a vymazání důvodů při Uvolněno.
- Při prvním zápisu vrstvy se zobrazí jedno prázdné pole. U ostatních zkoušek se počet polí řídí minimem nastaveným u zákazníka. [Manuál kontroly beden](docs/manual_kontrola_beden.md)
- Při ukládání běžného měření lze přejít rovnou na další dostupnou zkoušku stejné bedny. [Manuál kontroly beden](docs/manual_kontrola_beden.md)
- Akce Dokončit kontrolu bedny nastaví Zkontrolováno, rovnání a tryskání podle uložené kontroly; vyžaduje prohyb po TZ a nastavení pro jeho vyhodnocení. U již zkontrolované bedny se rovnání a tryskání přepočítají při uložení výstupní kontroly, bez dalšího tlačítka. Dokud není měření po rovnání, uložení zachová rozpracované Koulení/Rovná se; uvolnění a důvody neshody se dál vyhodnocují.
- Evidence neshod v administraci: společný snapshot všech důvodů, měření a tehdejších požadavků při přechodu do Neshody i přidání důvodu během Neshody; záznamy zůstávají dostupné i po uvolnění bedny, s přehledným detailem pouze ke čtení.
- Uvolnění Neshoda blokuje přípravu k expedici i expedici; od stavu K expedici jsou kontrola a měření pouze pro čtení.
- Import chemických měření z JSON exportů analyzátoru Vanta s náhledem a archivací souborů.
- Přehledy nakládání, pracovišť, kontroly a neshod; dashboardy beden, kamionů, výroby a rovnání včetně historie. **Tok zboží** uvádí souhrny podle zákazníků a **Přehled kamionů** jednotlivé příjmy a výdeje. [Výpočty a rozložení](docs/manual_prehledy_a_ukazatele.md#5-přehled-toku-zboží-a-přehled-kamionů)
- Mapa výroby s aktuálními zónami beden, pozicemi a šaržemi na pracovištích. Čísla beden přebírají barvy zákazníků ze seznamu beden. [Mapa výroby](docs/manual_prehledy_a_ukazatele.md#mapa-výroby).
- Samostatný Přehled nakládání a vykládání v nabídce Přehledy výroby: poměrné rozdělení pater, šarží a času do 12hodinových i 8hodinových směn. Nakládání používá první uložení pater v historii, Vykládání a Tryskač rovnoměrný odhad z celého intervalu kroku a jeho skutečného počtu pater. Neuzavřené vykládání se dopočítá po dokončení; opakované průchody šarže jsou označené ke kontrole. Bez nové databázové evidence. Původní tabulka v Přehledu výroby je dočasně znovu dostupná pro porovnání podle začátku celého kroku. Viz [pravidla výpočtu](docs/manual_prehledy_a_ukazatele.md#přehled-časů-nakládání-a-vykládání).
- Tlačítko měsíčního CSV v přehledu časů exportuje patra za poslední celý měsíc směn, od prvního dne v 06:00 do prvního dne dalšího měsíce v 06:00. Jeden řádek za každý den, deset číselných sloupců pro naložená/vyložená patra v obou režimech směn a stav evidence; UTF-8 s BOM, středník a jedno desetinné místo.
- Přehled časů a jeho CSV započítávají celou koncovou minutu Nakládání i Vykládání/Tryskače až do HH:MM:59,999999. Řeší tím podminutové nesoulady se zápisem pater v historii; původní časy a auditní záznamy zůstávají zachované. Denní a měsíční intervaly nadále začínají a končí přesně v 06:00.
- Pokud ani koncová minuta Nakládání není po začátku posledního patra, přehled a CSV mohou použít přesný doložený čas uzavření otevřeného kroku z historie. Založení již uzavřeného kroku a opravy vyplněného konce nestačí. Použití je označené na konci řádku v přehledu a ve Stavu evidence v CSV; výrobní data ani historie se nemění.
- Přehled kontrolorů za posledních 30 kalendářních dní včetně dneška uvádí dokončené kontroly a vyřešené neshody podle dne a autora. Zobrazuje pouze pracovníky s alespoň jednou dokončenou kontrolou v období; jejich údaje tvoří také všechny součty. Uvolnění atypické bedny se započítá, pokud měla v tu chvíli uložené měření nebo byl u dané neshody zaznamenán důvod. Viz [pravidla a rozsah historie](docs/manual_prehledy_a_ukazatele.md#14-přehled-kontrolorů).
- Expedice zakázek a vybraných beden, rozdělení nehotové části zakázky a přiřazení do existujícího kamionu výdej. Hromadné označení K expedici je dostupné pouze při filtru Zkontrolováno a převádí pouze bedny v tomto stavu.
- PDF karty beden, KKK, průvodky šarží, dodací listy, certifikáty a proforma faktury. Vyplněné KKK jsou podporované pro všechny zákazníky; u atypických beden zobrazují i požadavky tvrdostí mimo běžný výběr vzorkování.
- Neuložené změny kontroly se označují červeně; u zkontrolované bedny blokují běžný odchod. Změna měření vyžaduje nové potvrzení pouze při změně vyhodnocení nebo technologických stavů; rozepsané údaje se zachovávají při přechodu na měření stejné bedny.
- Oprávnění podle úkolu a audit přes `django-simple-history`. Převod na atypický průběh vyžaduje `mark_bedna_atypicky_prubeh`. Ruční úprava příznaku v detailu existující bedny má samostatné oprávnění `change_bedna_atypicky_prubeh`.
- V předpisech jsou připravená nepovinná číselná minima, maxima a maxima QS pro ohyb, krut, povrch, jádro a vrstvu. Příkaz `doplnit_meze_predpisu` nabízí náhled a s `--apply` doplní jednoznačné standardní meze z textů, bez přepisování ručních nebo QS hodnot. Zatím nemění hodnocení kontroly ani tisk; postup popisuje [analýza mezí](docs/analyza_mezi_predpisu.md).
- Fakturace operací se ukládá v kladných polích bedny `fakturovat_*`. Výchozí rovnání, tryskání a evidenční zinkování se převezmou ze zákazníka pouze při založení; další změny beden jsou samostatné. Zinkování zatím nemá cenu ani částku na proformě.
- Ceníkové sazby za kg nezávisí na fakturačních přepínačích a stavech. Částky, počty a hmotnosti respektují společná pravidla jednotlivých operací. Proforma i rozpracovanost zaokrouhlují HALF_UP podle zákazníka: po zakázkách až součin celkové hmotnosti a sazby, po bednách každou bednu před sečtením. Viz [pravidla fakturace](docs/manual_bedna.md#ceníkové-sazby-a-účtované-částky).

## Lokální spuštění na Windows

Projekt používá **PostgreSQL v produkci i při běžném lokálním vývoji**. Připravte lokální databázi a roli s přístupem k ní. Závislosti jsou v [requirements.txt](requirements.txt), včetně Django 5.2, pandas, openpyxl, psycopg a WeasyPrint.

Použijte existující virtuální prostředí `venv`. Při prvním založení vytvořte prostředí dostupným interpretem Pythonu:

```powershell
python -m venv venv
```

Další příkazy spouštějte z kořene repozitáře přes toto prostředí:

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

Vytvořte lokální `.env` (je ignorovaný Gitem). Zástupné hodnoty nahraďte vlastními:

```dotenv
DJANGO_SECRET_KEY=nahraďte-vlastním-náhodným-tajným-klíčem
DJANGO_DEBUG=True
DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost
DJANGO_DB_ENGINE=postgres
POSTGRES_DB=orders_local
POSTGRES_USER=orders_local_user
POSTGRES_PASSWORD=vaše_lokální_heslo
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=5432
```

Před migracemi a spuštěním Django spusťte místní PostgreSQL podle své instalace.
Pro přenosnou instalaci v `%LOCALAPPDATA%\pgdev` použijte
[postup níže](#spuštění-přenosného-postgresql) a nastavte v `.env`
`POSTGRES_PORT=5433`.

```powershell
.\venv\Scripts\python.exe manage.py migrate
.\venv\Scripts\python.exe manage.py createsuperuser
.\venv\Scripts\python.exe manage.py runserver
```

Otevřete `http://127.0.0.1:8000/` nebo `/admin/`. Účet s příznakem staff se z úvodní stránky přesměruje do administrace; ostatní přihlášení uživatelé dostanou provozní rozcestník. Operace vyžadují přidělená oprávnění. Naplňte číselníky zákazníků, předpisů, pozic a pracovišť. Rychlé založení šarže potřebuje jednoznačně určené pracoviště typu **Nakládání**.

WeasyPrint potřebuje také systémové knihovny pro vykreslování textu. Při selhání PDF ověřte jejich instalaci a načítání statických souborů podle `WEASYPRINT_BASEURL` v [settings.py](order_processing/settings.py).

### Spuštění přenosného PostgreSQL

V novém okně PowerShellu vložte celý blok. Příkazy používají existující
datový adresář `%LOCALAPPDATA%\pgdev\data` a port `5433`.

```powershell
$pgRoot = Join-Path $env:LOCALAPPDATA 'pgdev'
$pgBin = Join-Path $pgRoot 'pgsql\bin'
$devPort = 5433
& (Join-Path $pgBin 'pg_isready.exe') -h 127.0.0.1 -p $devPort -q
if ($LASTEXITCODE -eq 2) {
    & (Join-Path $pgBin 'pg_ctl.exe') -D "$pgRoot\data" -l "$pgRoot\postgres.log" -o "-h 127.0.0.1 -p $devPort" -w start
}
& (Join-Path $pgBin 'pg_isready.exe') -h 127.0.0.1 -p $devPort
```

Jestliže je PostgreSQL vypnutý, blok ho spustí. Výstup
`127.0.0.1:5433 - accepting connections` potvrzuje, že je připravený.
Při chybě spuštění zobrazte poslední řádky protokolu příkazem
`Get-Content -LiteralPath "$pgRoot\postgres.log" -Tail 30`.

Pro běžnou práci potom z kořene repozitáře spusťte Django příkazem
`.\venv\Scripts\python.exe manage.py runserver`.

### Volba databáze

`DJANGO_DB_ENGINE=postgres` nastavte výslovně i lokálně. Bez této proměnné současný kód vybírá při `DJANGO_DEBUG=True` SQLite a při vypnutém debug režimu PostgreSQL. Explicitní volba má přednost.

SQLite (`DJANGO_DB_ENGINE=sqlite`, soubor `db.sqlite3`) je jen volitelná náhrada; její použití při ověřování vždy uveďte. Migrace transformující existující data před předáním ověřte v celém migračním sledu na PostgreSQL, ideálně na stagingu nebo obnovené anonymizované kopii produkce. Data měnící `RunPython` a následnou změnu schématu stejné tabulky rozdělte do samostatných migrací. U migrací měnících pouze schéma postačuje běžné lokální ověření i na SQLite.

## Uživatelská dokumentace

Pravidelnou aktualizaci dev databáze produkčním dumpem na Windows, včetně
**přepsání stávající lokální databáze**, popisuje
[návod na přenos produkce do devu](docs/zalohy.md#přepsání-lokální-dev-databáze-produkčním-dumpem).

Manuály jsou v češtině a obsahují postupy, omezení a řešení běžných chyb.

V aplikaci je najdete dole v nabídce administrace v samostatném bloku
**Návody a dokumentace**. První otevření z administrace vytvoří novou záložku
(`/admin/navody/<nazev>/`); při čtení dokumentace se další návody z nabídky
i souvisejících odkazů otevřou ve stávající záložce. Stránky obsahují obsah
a odkazy na kapitoly. Přístup mají aktivní uživatelé s příznakem staff; oprávnění
k jednotlivým agendám nejsou pro čtení návodů potřeba. Obsah se načítá přímo
ze souborů v repozitáři, proto při nasazení zachovejte také adresář `docs/`
a `README.md`. Návody se upravují v těchto souborech, nikoli v administraci.

| Agenda | Návod |
| --- | --- |
| Stručný postup od příjmu po expedici pro obsluhu | [Provozní tahák](docs/provozni_tahak.md) |
| Celý průchod šarže pracovišti, kontrola a ukončení | [Průchod šarže výrobou](docs/manual_pruchod_sarze.md) |
| Bedny, stavy, filtry, akce a skenování | [Bedny](docs/manual_bedna.md) |
| Nakládání, patra, rozdělení roštu a průvodka | [Rychlé založení šarže s bednami](docs/manual_rychle_zalozeni_sarze.md) |
| Měření, výstupní kontrola, uvolnění a neshody | [Kontrola beden](docs/manual_kontrola_beden.md) |
| Uložené případy neshod, výchozí měření a požadavky | [Evidence neshod](docs/manual_evidence_neshod.md) |
| Zákazníci, kontrolní nastavení, předpisy, ceny a pracoviště | [Číselníky a nastavení zákazníka](docs/manual_ciselniky.md) |
| Chybné příjmy, opravy výroby a měření, vrácení expedice | [Mimořádné situace a opravy](docs/manual_mimoradne_situace.md) |
| Vztahy stavů bedny, kontroly a šarže, automatické změny a blokace | [Stavy a automatická pravidla](docs/manual_stavy_a_pravidla.md) |
| Skutečné skupiny a práva z produkčního dumpu ze 17. 11. 2026 a správa přístupu | [Role a oprávnění](docs/manual_role_a_opravneni.md) |
| Význam přehledů, výpočty ukazatelů a rozdíly mezi aktuálními a historickými daty | [Přehledy a význam ukazatelů](docs/manual_prehledy_a_ukazatele.md) |
| Příjem, kompletnost a expedice zakázek | [Zakázky](docs/manual_zakazka.md) |
| Importy, příjem a výdej kamionů, doklady | [Kamiony](docs/manual_kamion.md) |
| Šarže, kroky, deník a přesuny | [Deník beden v krocích šarže](docs/manual_denik_pece.md) |
| Představení aplikace týmu | [Prezentace](docs/prezentace.md) |
| Oprávnění, audit a provozní nastavení | [Bezpečnost](docs/security.md) |

## Importy a tisk

U SPX se FAUF doplňuje ručně přes **Doplnit FAUF** v detailu příjmového nebo
výdejového kamionu. Ve stejném přehledu lze upravit i **LE-Nummer** (číslo bedny
zákazníka). Import SPX načítá i nepovinné sloupce `FAUF` a `LE-Nummer`
z horního řádku každé bedny v XLSX. Starší soubory bez těchto sloupců
fungují dál a ponechají pole prázdná. LE-Nummer se ukládá jako text včetně
úvodních nul. Obě hodnoty jsou vidět už v náhledu; neplatná čísla FAUF
a LE-Nummer delší než 20 znaků import odmítne. Podrobný
[formát SPX](docs/manual_kamion.md#import-spx-včetně-údajů-z-karet-beden)
uvádí manuál kamionů. Dodací list tiskne FAUF za `Beleg-Nr.` místo
původního sloupce obalu. Chybějící hodnoty vyvolají upozornění s možností
pokračovat do PDF. Postup a oprávnění jsou v [manuálu kamionů](docs/manual_kamion.md).

Import XLSX spouštějte nad právě jedním kamionem příjem bez zakázek. Nejprve zkontrolujte náhled a potom potvrďte import. Formát se řídí strategií zákazníka (například EUR nebo SPX); limit velikosti souboru nastavuje `EXCEL_UPLOAD_MAX_SIZE_MB` (výchozí 10 MB). Nahraný soubor se zachová mezi náhledem a potvrzením.

Při importu Eurotecu má celá zakázka nejvyšší prioritu nalezenou v poznámkách jejích beden. `sehr eilig` znamená P1 a `eilig` P2. Obě hodnoty můžete zkontrolovat ve sloupci **Priorita** v náhledu. Podrobnosti jsou v [manuálu kamionů](docs/manual_kamion.md#8-import-zakázek-z-excelu).

Chemická měření se importují samostatnou akcí nad jedním kamionem příjem s bednami. Import čte JSONy z `CHEMISTRY_INCOMING_DIR`, kontroluje dostupnost exportů Vanta a archivuje zpracované soubory do `CHEMISTRY_ARCHIVE_DIR`. Postup je v [manuálu kamionů](docs/manual_kamion.md).

Tiskové akce jsou dostupné v seznamech beden, zakázek a kamionů podle kontextu a oprávnění. Prázdné KKK a vyplněné KKK mají samostatné akce. Vyplněné KKK jsou dostupné pro všechny zákazníky a používají společnou šablonu s českými popisy a pomocnými popisy podle zkratky státu zákazníka (D/A německy, I italsky, CZ pouze česky). Přehled rychlého založení poskytuje náhled průvodky; „Bedny k navezení“ mají vlastní tisk a PDF.

Akce **Vytisknout certifikát 3.1 kamionu výdej – SPX** zahrnuje pouze běžné bedny výdejové části zakázky. Tiskne pod sebou první hodnoty obou tvrdostí a prohybu z prvních až tří běžných beden. Ohyb a krut uvádí jako OK podle aktuálních neshod všech běžných beden. QS odchylky uvádí pod prohlášením o shodě v angličtině a seskupuje je podle důvodu. Příslušná neshoda nebo chybějící požadované měření tisk blokuje. Akce pro ruční zadání je skrytá a dosavadní ruční hodnoty zůstávají uložené. Viz [manuál kamionů](docs/manual_kamion.md#certifikát-31-výdeje-spx-z-měření-beden).

Pro příjmový kamion lze vytisknout seznam beden s vypočtenou brutto hmotností a místem pro zápis skutečné hodnoty. Expedované bedny se vynechají. Viz [seznam beden ke kontrole hmotnosti](docs/manual_kamion.md#seznam-beden-ke-kontrole-hmotnosti).

Volba zákazníka **Kontrola kvality → Vyplněné KKK po zakázkách** umožňuje z kamionu výdej stáhnout ZIP se samostatným PDF pro každý záznam zakázky. Název vychází z pole **Artikl / Zakázka**, například `45001234.pdf`; shody se rozliší ID zakázky. Ve výchozím stavu se tiskne společné PDF. Podrobnosti v [manuálu kamionů](docs/manual_kamion.md#6-hromadné-akce-v-kamionadmin).

Na vyplněné KKK mají Uvolněno i Uvolněno QS s odchylkou zelené pozadí, Neshoda červené. Interní označení QS s odchylkou zůstává oranžové.

U SPX se na vyplněné KKK v poli Bedna tiskne také vyplněná výrobní zakázka bedny: s pouze německým popiskem **Beleg-Nr.**, pod čísly bedny a nad pořadím / počtem beden v zakázce. Při uvolnění (včetně QS s odchylkou) se tiskne u zapsaných hodnot krutu **OK**. Původní měření zůstávají v aplikaci; porovnání krutu s limitem předpisu se zatím neprovádí.

Dokončení a opravy zkontrolované bedny i nastavení Zkontrolováno v adminu vyžadují úplnou kontrolu odpovídající aktuálním měřením a limitům. Hromadná akce Zkontrolováno je odstraněná. Nepotvrzené změny měření blokují na serveru přípravu k expedici i expedici.

U každé bedny je před dokončením kontroly povinná alespoň jedna uložená hodnota Ohybu i Krutu. Stejná serverová podmínka platí pro admin a opravu již zkontrolované bedny; chybějící zkoušku vysvětluje informační panel v kontrole.

Prázdné zkoušky prohybu po koulení a po rovnání se v kontrole nabídnou až při červeném výsledku po TZ; uložené výsledky zůstávají viditelné. Uložený prohyb po rovnání zamyká další zápis prohybu po TZ i na serveru.

## Struktura projektu

- `order_processing/`: nastavení, hlavní URL a middleware.
- `orders/`: modely, admin, akce, filtry, formuláře, views a importní strategie.
- `orders/services/`: expedice, PDF, měření, chemické importy a historie.
- `orders/tests/`: testy modelů, formulářů, akcí, adminu a provozních postupů.
- `orders/management/commands/`: provozní příkazy, například `rozpracovanost`.
- `templates/`, `orders/templates/`: administrační, provozní a tiskové šablony.
- `orders/static/`: zdrojové styly a skripty; `staticfiles/`: výstup `collectstatic`.
- `deploy/`: podpůrné skripty včetně synchronizace exportů Vanta.
- `docs/`: uživatelská a provozní dokumentace.

## Ověření a testy

```powershell
.\venv\Scripts\python.exe manage.py check
.\venv\Scripts\python.exe manage.py test
```

Testy standardně spouštějte na PostgreSQL. Django vytváří samostatnou testovací databázi; databázová role potřebuje oprávnění `CREATEDB`. Při změně funkce ověřte zejména validaci, oprávnění, stavové přechody a souběžné úpravy.

JavaScriptové testy hledání a rozpoznávání kódů beden lze spustit s Node.js bez dalších závislostí: `node orders/tests/js/test_bedna_selection.js`.

## Nasazení

Hodinové zálohování produkční PostgreSQL s uchováním tří dnů je připravené ve
skriptu [deploy/backup-orders.sh](deploy/backup-orders.sh). Nastavení hesla,
cronu a ověření obnovy popisuje [návod na zálohy](docs/zalohy.md).

Nastavte vlastní `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=False`, `DJANGO_ALLOWED_HOSTS` a připojení PostgreSQL. Pro HTTPS za reverzní proxy nastavte podle prostředí `DJANGO_CSRF_TRUSTED_ORIGINS`; proxy musí správně předávat a řídit hlavičku `X-Forwarded-Proto`. Produkční nastavení zapíná zabezpečené cookies a standardně přesměrovává HTTP na HTTPS. HSTS se řídí samostatnými proměnnými, výchozí délka je 0.

Před nasazením proveďte zálohu databáze, migrace, `collectstatic` a `check --deploy`. Aplikaci provozujte pomocí WSGI/ASGI serveru a reverzní proxy. Podrobnosti jsou v [bezpečnostním přehledu](docs/security.md).

## Licence

GNU General Public License v3.0 (GPL-3.0), viz [LICENSE](LICENSE).
