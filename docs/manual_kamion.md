# Uživatelský manuál: Kamiony

Tento dokument popisuje praktické ovládání agendy kamionů v Django administraci.
Je zaměřený na model `Kamion`, admin `KamionAdmin`, filtry, akce a návaznost na zakázky/bedny.

## 1. K čemu modul Kamiony slouží

Agenda `Kamiony` řeší vstup a výstup zakázek ze skladu:

- `Příjem` kamionů (import/přijetí zakázek a beden na sklad),
- `Výdej` kamionů (expedice, tisk dokladů, měření).

Je to hlavní rozhraní pro práci s dodacími listy, importem a tiskem navázaných dokumentů.

Měsíční rozpis jednotlivých příjmů a výdejů najdete v **PŘEHLEDY → Přehled kamionů**. Souhrny podle zákazníků včetně zpracované hmotnosti jsou v **Toku zboží**. V administraci jsou oba odkazy v sekci **Přehledy zboží** pro uživatele s oprávněním k zobrazení kamionů. [Popis přehledů a výpočtu hmotností](manual_prehledy_a_ukazatele.md#5-přehled-toku-zboží-a-přehled-kamionů)

## 2. Kde v administraci pracovat

Primární obrazovka je seznam `Kamiony` (`KamionAdmin`).

Prakticky:

1. Otevřete seznam `Kamiony`.
2. Nastavte filtr typu kamionu (`PrijemVydejFilter`).
3. Vyberte kamion a použijte odpovídající akci.
4. Zakázky uvnitř kamionu řešte přes inline tabulky v detailu kamionu.

## 3. Typy kamionů a stavy

Filter a zobrazení rozlišují zejména:

- Příjem - bez zakázek,
- Příjem - nepřijatý,
- Příjem - komplet přijatý,
- Příjem - vyexpedovaný,
- Výdej.

Podle toho se mění dostupné akce.

## 4. Co je důležité na detailu kamionu

- U příjmu se pracuje s inline zakázkami příjmu.
- Přehled výdejových zakázek zobrazuje mimo jiné předpis, typ hlavy, celozávit (VG), průběh (Vorgang+), prioritu a odběratele. Sloupce jsou jen ke čtení.
- **Struktura kamionu** ukazuje počet původních zakázek, počet beden a celkovou hmotnost netto a brutto. Kliknutím na **Zakázky a bedny** rozbalíte tabulky beden seskupené podle původních zakázek. V záhlaví zakázky je za rozměrem její popis. Číslo bedny zákazníka je v závorce hned za interním číslem. Kliknutím na artikl nebo číslo bedny otevřete příslušný detail.

## 5. Filtry v KamionAdmin

Nejpoužívanější filtry:

- `Zákazník` (`ZakaznikKamionuFilter`),
- `Typ kamiónu` (`PrijemVydejFilter`).

Doporučení:

- Před spuštěním akce vždy nejprve nastavte správný typ kamionu, jinak akci často neuvidíte.

## 6. Hromadné akce v KamionAdmin

Typické akce:

- `Importovat dodací list pro vybraný kamion příjem bez zakázek`.
- `Přijmout kamion na sklad`.
- `Vytisknout seznam beden ke kontrole hmotnosti`.
- `Vytisknout karty beden` / `Vytisknout KKK` pro kamion příjem.
- `Tisk přehledu zakázek` pro kamion příjem.
- `Vytisknout dodací list vybraného kamionu výdej`.
- `Vytisknout certifikát 3.1 kamionu výdej – SPX`.
- `Vytisknout proforma fakturu vybraného kamionu výdej`.
- `Importovat chemická měření beden` pro kamion příjem s bednami.
- `Vytisknout vyplněné KKK z vybraného kamionu výdej` – pro všechny zákazníky, s pomocnými popisy podle zkratky státu zákazníka (D/A německy, I italsky, CZ pouze česky).

Proforma zahrnuje pouze bedny s hlavním **Fakturovat = Ano**. Ve variantě po zakázkách se celá zakázka bez takové bedny vynechá. Počty beden a hmotnosti pro Kalení navíc respektují **Fakturovat kalení**; bedna účtovaná pouze za rovnání nebo tryskání se do Kalení nezapočítá. Rovnání a Tryskání se účtují podle příslušných přepínačů bedny a skutečného technologického stavu. Na dodacím listu nefakturované bedny zůstávají.

Zákaznické **Proforma po bednách = Ne** znamená pro každou operaci zakázky výpočet **celková fakturovaná hmotnost × ceníková sazba**, zaokrouhlený až na konci. Při **Ano** se zaokrouhlí každá operace každé bedny a výsledky se sečtou. Souhrny výdeje jsou součtem těchto částek; nemění je další přepočet hmotností. Dvě bedny po 100,1 kg při 1,05 EUR/kg proto znamenají 210,21 EUR po zakázkách a 210,22 EUR po bednách. Podrobné podmínky jsou v [pravidlech fakturace beden](manual_bedna.md#ceníkové-sazby-a-účtované-částky).

Akce tisku i přímý odkaz na PDF odmítnou účtovanou operaci s chybějící, nekladnou nebo nejednoznačnou cenou, bednu bez kladné fakturované hmotnosti a neshodu zákazníka příjmu a výdeje. Ceník se nevyžaduje pro vypnutou nebo neprovedenou operaci, prázdnou zakázku či nefakturovanou bednu.

Dodací list zákazníka SPX obsahuje za sloupcem `Beleg-Nr.` sloupec `FAUF`
s ručně doplněným číslem příslušné bedny. Číslo se tiskne bez oddělovačů
tisíců; nevyplněná hodnota má prázdnou buňku. Sloupec `Behälter` se netiskne.
Artikl se tiskne ve sloupci `Material-Nr.`, za ním následuje `Charge`
s hodnotou pole `Šarže mat. / Charge` (`sarze`) bedny. Interní číslo bedny
se tiskne ve sloupci `HPM-Nr.`.

### Seznam beden ke kontrole hmotnosti

V seznamu **Kamiony** vyberte jeden příjmový kamion a na konci skupiny **Tisk dokladů** spusťte **Vytisknout seznam beden ke kontrole hmotnosti**. Akce je dostupná bez filtru typu kamionu i ve všech příjmových filtrech. Expedované bedny se vynechají. Pokud v kamionu nezbývá žádná bedna k vážení, zobrazí se hlášení.

PDF ve formátu A4 na výšku se otevře v novém panelu. Pro každou bednu tiskne Vorgang+, číslo bedny zákazníka, interní číslo bedny, rozměr, artikl a součet netto a táry v kg. Chybí-li jeden údaj pro výpočet brutto hmotnosti, vytiskne se pomlčka. Do prázdného sloupce **Skutečná brutto hmotnost (kg)** můžete ručně vepsat odlišnou naměřenou hodnotu. V hlavičce jsou údaje o kamionu a v patičce datum, čas a jméno uživatele, který PDF vytvořil.

### Certifikát 3.1 výdeje SPX z měření beden

Vyberte právě jeden kamion výdej zákazníka **SPX** a spusťte **Vytisknout certifikát 3.1 kamionu výdej – SPX**. PDF se vytváří ručně touto akcí z aktuálně uložených kontrol beden. Pro jiného zákazníka akce ani přímý odkaz na PDF certifikát nevytvoří.

Při uložení PDF se použije název podle čísla dodacího listu. Pro `EXP-024-2026-SPX` je to `3_1_EXP_024_2026.pdf`.

Každý řádek odpovídá konkrétní výdejové zakázce. Při částečné expedici se používají pouze bedny oddělené výdejové části, nikoli původní zakázky, jiných výdejů ani jiných zakázek se stejným artiklem.

Certifikát zahrnuje pouze bedny bez příznaku **Atypický průběh**. Atypické bedny se vynechají z výběru měření, kontroly neshod, seznamu výrobních zakázek i hmotnosti **Quantity**. Zakázka složená jen z atypických beden se přeskočí celá. Pokud jsou atypické všechny bedny výdeje, akce zobrazí důvod a PDF nevytvoří.

- **Tvrdost povrchu a Tvrdost jádra:** z každé z prvních tří běžných beden podle čísla bedny se tiskne první uložená hodnota příslušné zkoušky podle pořadí měření. Má-li zakázka jednu nebo dvě běžné bedny, tiskne se jedna nebo dvě hodnoty. Chybějící měření se nenahrazuje hodnotou ze čtvrté či další běžné bedny.
- **Házení (Throwing):** stejný výběr beden; u každé bedny se použije první hodnota **Prohybu po rovnání**, pokud existuje, jinak první hodnota **Prohybu po TZ**. Nula je platné měření. Prohyb po koulení se nepoužívá.
- Hodnoty obou tvrdostí i házení jsou v jednotlivých buňkách **pod sebou**, ve stejném pořadí beden.
- **Ohyb a Krut:** tiskne se **OK**, pokud žádná běžná bedna této výdejové zakázky nemá aktuálně **Uvolnění = Neshoda** s důvodem **Ohyb nízký**, respektive **Krut nízký / Krut vysoký**. Kontrolují se všechny běžné bedny, i čtvrtá a další. **Uvolněno QS s odchylkou** dává také OK, i když zůstává příslušný důvod zaškrtnutý. Historické záznamy již vyřešených neshod výsledek neovlivňují. Výsledek se nepřepočítává z číselných hodnot ohybu a krutu.

Při příslušné neshodě se tisk celého certifikátu zablokuje a upozornění uvede zakázku, číslo bedny a důvod. Stejně se tisk zablokuje, pokud u některé z prvních tří běžných beden chybí některá tvrdost nebo oba použitelné prohyby. Pokud jsou běžné bedny jen jedna nebo dvě, stačí jejich měření. Prázdný kamion nebo výdejová zakázka bez beden certifikát nevytvoří. Stejné podmínky se znovu ověří i při přímém otevření PDF.

Pokud je některá bedna v certifikátu **Uvolněno QS s odchylkou**, pod prohlášením o shodě se vytiskne anglické potvrzení o schválení zákazníkem. Důvody odchylek a příslušná čísla se tisknou tučně přímo ve větě o schválení. Při více důvodech se všechny uvedou v jedné větě a následuje jedno upřesnění platnosti pouze pro uvedené šarže. Stejný důvod se seskupí přes celý výdej a každé číslo **Bestell-Nr.** se v něm uvede jednou. Pokud výrobní zakázka chybí, vytiskne se interní číslo bedny jako **crates**. Zahrnou se všechny běžné bedny s tímto rozhodnutím včetně beden mimo vzorek pro měření.

Mezi odchylkami označuje **nonconforming CHD** nevyhovující hloubku zakalení při předepsané tvrdosti a **throwing out of tolerance** prohyb mimo toleranci.

PDF se při každém otevření znovu sestaví z aktuálně uložených kontrol beden.

### Export podkladů pro OMEGU — SPX a EUR

Společná akce **Exportovat podklady pro OMEGU** otevře náhled a stáhne TXT pro import jako dodací list OMEGY. Vybírá pravidla podle zákazníka jednoho výdejového kamionu. SPX přenáší kalení po bednách, EUR kalení po zakázkách a souhrnný řádek tryskání pro každou použitou sazbu EUR/kg, vždy jako 1 ks za příslušný součet z proformy. V názvu je hmotnost fakturovaných beden dané sazby × cena za kg. Respektuje hlavní Fakturovat i přepínače jednotlivých operací. Ostatní zákazníci zatím nejsou podporováni.

Export nastavuje zaokrouhlení výsledné sumy i sumy každé položky na **0,01**, způsob **Prirodzene** a stejné zaokrouhlení přímo na položkách SPX i EUR. Po importu ověřte nastavení už na dodacím listu a následně i na faktuře. Starší importované doklady se změnou exportu automaticky neopraví.

Všechny položky exportu přenášejí zadané nastavení **Zaúčtovanie položky → Typ sumy = Osv**. Platí to pro všechny zákazníky, nyní SPX i EUR, včetně každého souhrnu tryskání. Nastavení ověřte na importovaném dodacím listu i při převzetí do faktury.

Při postupu **Pridaj novou fakturu → přidat položky z dodacieho listu** bylo v používané OMEZE ověřeno přepsání typu sumy z Osv na 14. Po převzetí proto zkontrolujte položky faktury a případně na všech **hromadně nastavte Typ sumy = Osv**, potom ověřte nulovou sazbu DPH. Hromadnou opravu uživatel prakticky ověřil; automatické zachování Osv při převzetí zatím potvrzené není.

Pro všechny zákazníky export blokuje bedna s hlavním Fakturovat a zapnutým Fakturovat zinkování, dokud nebude připraven výpočet a export této operace. EUR navíc vyžaduje jednoznačnou kladnou sazbu všech otryskaných beden a nulové rovnání na proformě. SPX nadále nepovoluje účtované rovnání ani tryskání.

První import a převzetí do faktury ověřte v testovací kopii OMEGY. Obsah odpovídá proformě, ale tiskové sloupce se nemusí shodovat. Export nevystavuje fakturu a neoznačuje kamion jako vyfakturovaný. Přesný postup, omezení a stav ověření jsou v [manuálu exportu OMEGA](manual_export_omega.md).

### Ruční doplnění FAUF pro SPX

Samotný dodací list SPX obvykle FAUF neobsahuje. Lze ho před importem
doplnit z karty bedny do nepovinného sloupce `FAUF` v XLSX; stejným způsobem
se přenáší `LE-Nummer`. Bez těchto údajů zůstávají pole prázdná a lze je
později doplnit zde popsaným postupem. Formát je v části
[Import SPX včetně údajů z karet beden](#import-spx-včetně-údajů-z-karet-beden).

1. Otevřete detail příjmového nebo výdejového kamionu SPX a klikněte na **Doplnit FAUF**.
2. Otevře se seznam beden daného kamionu v režimu `fauf=1`. U výdeje odkaz
   přidává také `stav_bedny=EX`, aby zobrazil expedované bedny.
3. Doplňte **FAUF** vpravo od Zakázky. Číslo bedny zákazníka upravte ve
   sloupci **LE-Nummer**, který nahrazuje sloupec **Kam. příjem**.
4. Změny uložte tlačítkem **Uložit**.
5. Odkazem **Ukončit doplňování FAUF** obnovíte běžné sloupce;
   filtr kamionu i stavu zůstane zachovaný.

V režimu FAUF jsou editovatelné sloupce **FAUF** a **LE-Nummer**. Poznámka HPM
je skrytá. Sloupec **FA / Bestell-Nr.** pomáhá dohledat bednu na zákaznické průvodce.
Platí současná oprávnění k úpravám beden: u nepřijatých beden je potřeba
`change_neprijata_bedna`, u expedovaných `change_expedovana_bedna`.
Pozastavené bedny vyžadují navíc oprávnění k jejich úpravě. Bez potřebných
oprávnění lze hodnoty pouze prohlížet. Běžný seznam expedovaných beden
zůstává bez inline editace. Přechod do pohledu Chemie režim FAUF ukončí.

Pokud při tisku dodacího listu některé bedny nemají FAUF, zobrazí se
upozornění s jejich počtem a nejvýše prvními 20 čísly beden.
Můžete pokračovat přes **Doplnit FAUF**, nebo zvolit
**Otevřít PDF i bez FAUF**. Chybějící FAUF zatím tisk neblokuje.

Pro tisk vyplněných karet výdeje vyberte právě jeden kamion ve filtru `Výdej`.
Výstup obsahuje karty všech jeho beden s uloženou kontrolou kvality, včetně expedovaných beden,
ve stejném vzoru jako tisk vyplněných KKK v administraci beden.
U zákazníka v části **Kontrola kvality** určuje volba **Vyplněné KKK po zakázkách** způsob stažení:

- **Ne** (výchozí): jedno společné PDF.
- **Ano**: archiv `KKK_kamion_<číslo DL>.zip`, například `KKK_kamion_EXP-026-2026-ROT.zip`, se samostatným PDF pro každou zakázku modelu Zakázka, například `45001234.pdf` podle pole **Artikl / Zakázka**. V jednom PDF jsou všechny dostupné karty dané zakázky v tomto výdeji. I pro jedinou zakázku se stáhne ZIP; před odesláním zákazníkovi jej rozbalte. Pokud číslo DL chybí, název ZIPu použije ID kamionu.

Různé zakázky se stejným artiklem se neslučují. PDF se jmenuje pouze podle označení zakázky s příponou `.pdf`. Znaky nevhodné pro názvy souborů se nahrazují podtržítkem; při shodě názvů (i bez ohledu na velikost písmen) se doplní ID zakázky, případně další pořadí. ID se přidá také k názvům vyhrazeným ve Windows, například `CON`. Prázdné označení nahradí ID zakázky.

Pokud některé bedny nemají uloženou kontrolu, v novém panelu se nejprve zobrazí varování
s jejich počtem a čísly (nejvýše prvních 20). Tlačítkem „Otevřít PDF dostupných karet“
nebo „Stáhnout ZIP dostupných karet“ podle nastavení zákazníka získáte karty beden s kontrolou; ostatní se přeskočí. Zakázka bez jediné uložené kontroly nemá v ZIP žádné PDF. Pokud žádná bedna kamionu nemá kontrolu,
výstup se nevytvoří a zobrazí se chyba.

Výroba a přesuny šarží se řeší samostatně v [deníku](manual_denik_pece.md) a [rychlém založení šarže](manual_rychle_zalozeni_sarze.md).

Při expedici beden či zakázek do nového nebo existujícího kamionu se na serveru kontroluje i čekající potvrzení po změně měření. Pokud některá expedovaná bedna čeká na potvrzení, operace se odmítne s čísly beden; nejprve uložte jejich výstupní kontrolu. Platí také při dosud uloženém Uvolněno a pro vrácení zakázky z expedice na K expedici. Při odmítnutí se nevytvoří nový kamion ani oddělená zakázka a neprovede se částečná expedice.

## 7. Jak systém zpřístupňuje akce

Kontrolu K expedici, technologických stavů, pozastavení, Neshody a nepotvrzených
měření provádějí také expediční služby při přímém programovém volání, po zamčení
beden. Nevyhovující operace se vrátí celá zpět včetně případného nového kamionu,
oddělené zakázky a historie. Starší běžné bedny s papírovou kontrolou mohou
být nadále expedovány, pokud splňují ostatní expediční podmínky.

`KamionAdmin.get_actions()` dynamicky skrývá akce podle filtru `PrijemVydejFilter`.

Praktický dopad:

- Pokud akci nevidíte, obvykle je špatně zvolený typ kamionu.
- Některé akce jsou dostupné pouze pro příjem, jiné pouze pro výdej.

## 8. Import zakázek z Excelu

Importní workflow:

1. Nahrání `.xlsx` souboru.
2. Náhled dat bez zápisu do DB.
3. Potvrzení importu.
4. Atomické uložení (all-or-nothing).

Vyberte právě jeden kamion příjem bez zakázek a spusťte import dodacího listu. V náhledu zkontrolujte hlavičky, artikly, rozměry, předpisy a rozdělení do beden. Soubor zůstává dostupný mezi náhledem a potvrzením; po opravě vstupního Excelu nahrajte jeho novou verzi.

U Eurotecu zkontrolujte také sloupec **Priorita**. U každé bedny ukazuje P1 nebo P2 podle priority celé zakázky. U zakázek s výchozí prioritou je buňka prázdná.

Poznámky:

- Používají se importní strategie podle zákazníka (např. EUR, SPX).
- U Eurotecu (EUR) se priorita celé zakázky určuje z poznámek `Sonder / Zusatzinfo` u všech jejích beden. Pokud alespoň jedna poznámka obsahuje `sehr eilig`, zakázka dostane P1. Jinak stačí `eilig` v jedné poznámce pro P2. Bez obou označení se použije výchozí priorita P3 (`--`). Na velikosti písmen nezáleží.
- Pokud se objeví chyby, import se neuloží.
- Podporovaný formát je `.xlsx`; výchozí limit souboru je 10 MB, měnit jej může správce pomocí `EXCEL_UPLOAD_MAX_SIZE_MB`.
- Artikl se normalizuje na text bez nežádoucí koncovky `.0`. Počet načítaných řádků závisí na strategii zákazníka.

### Import SPX včetně údajů z karet beden

Import nadále přijímá `.xlsx`, nikoli PDF. Při přípravě souboru lze spojit
dodací list s kartami beden podle **Belegnummer**, které odpovídá výrobní
zakázce (`vyrobni_zakazka`, v XLSX `Bestellnr.`). Každou bednu párujte
samostatně a ověřte také artikl, šarži, rozměr, množství a hmotnost.
Shodný artikl nebo šarže samy o sobě k přiřazení karty nestačí. Karta může
být v jiném pořadí než dodací list. Neshody zdrojů nejprve ověřte;
chybějící údaje neodhadujte.

Import čte první list. Řádky **1–5** přeskočí, na řádku **6** očekává
hlavičky a od řádku **7** dvojice řádků pro jednotlivé bedny:

| Sloupec | Přesná hlavička | Horní řádek bedny | Dolní řádek téže bedny |
| --- | --- | --- | --- |
| A | `Bestellnr.` | Výrobní zakázka / Belegnummer | Šarže |
| B | `Material` | Artikl jako text, včetně úvodních nul | Prázdné |
| C | `Kurztext` | Popis | Rozměr, např. `TGW 8,0*180,00` |
| D | `Menge` | Celý počet kusů | Prázdné |
| E | `ME Gewicht` | Netto v kg | Prázdné |
| F | `GE` | Brutto v kg | Prázdné |
| G | `FAUF` | FAUF z karty → `fauf` (nepovinné) | Prázdné |
| H | `LE-Nummer` | LE-Nummer z karty → `behalter_nr` (nepovinné) | Prázdné |

Hlavičky G a H lze vynechat, použít jednotlivě nebo ponechat některé
hodnoty prázdné. Starší soubory se šesti sloupci fungují dál. FAUF musí
být celé nezáporné číslo v rozsahu pole databáze (na PostgreSQL
**0–2147483647**); ukládá se jako číslo. LE-Nummer je text nejvýše
**20 znaků**. V Excelu ho ukládejte jako text, aby zůstaly zachované úvodní
nuly. Hodnoty z G a H patří na **horní řádek** bedny; vyplnění na dolním
řádku import odmítne. Neplatné hodnoty se hlásí už v náhledu s číslem řádku.
FAUF a LE-Nummer se v náhledu zobrazují i při chybějících hodnotách u první
bedny. Při potvrzení se uloží do bedny i do jejího prvního záznamu historie.

Na dodacím listu je hmotnost zapsaná jako dvojice netto/brutto; text `KG`
v původním sloupci GE není brutto. Do výstupního XLSX patří číselné hodnoty
bez jednotek. Netto musí být kladné a brutto **větší** než netto. Nulová
ani záporná tára nejsou povolené; chyba uvede řádek a výrobní zakázku.
Hmotnosti z dokladů neopravujte jen kvůli průchodu kontrolou nebo shodě
celkového součtu. Případné rozdíly nejprve ověřte u zdroje.

Mezi bedny nevkládejte prázdné řádky, opakované hlavičky, součty ani
poznámky. Každá dvojice tvoří jednu bednu, včetně případů, kdy byla dvojice
ve zdrojovém PDF rozdělena přes konec stránky. Čte se nejvýše **300 datových
řádků**, tedy **150 beden**. Zakázky se dál seskupují podle artiklu a šarže;
FAUF a LE-Nummer zůstávají údaji jednotlivých beden.

### Import chemických měření beden

1. Vyberte právě jeden kamion příjem, který už obsahuje bedny.
2. Spusťte **Importovat chemická měření beden**.
3. Zkontrolujte dostupnost exportů Vanta a náhled přiřazení JSONů k bednám, včetně chyb a varování.
4. Pokud náhled dovolí import, potvrďte jej.
5. Zkontrolujte hlášení o aktualizovaných bednách, záznamech beze změny a zpracovaných souborech.

Tato akce čte soubory z adresáře exportů na počítači/serveru aplikace; není to další nahrání dodacího listu. Po zpracování se JSONy přesouvají do archivu. Pokud se objeví chyba archivace, ověřte se správcem stav souborů; výsledky už mohly být uložené.

Adresáře určuje `CHEMISTRY_INCOMING_DIR` a `CHEMISTRY_ARCHIVE_DIR` v nastavení. V debug režimu se používá lokální adresář, v produkci adresář serveru. Dostupnost analyzátoru kontroluje služba Vanta podle proměnných `VANTA_SMB_*`. Přístup k adresářům a synchronizaci řeší správce.

## 9. Zadání měření (výdej)

Jednotlivá měření a rozhodnutí o uvolnění zapisujte v [kontrole beden](manual_kontrola_beden.md). Z těchto uložených kontrol se tisknou vyplněné KKK a certifikát 3.1 pro SPX.

Souhrnné ruční hodnoty jsou v detailu výdeje skryté a akce **Zadat / upravit měření** je dočasně odebraná z nabídky. Dosavadní formulář výdejového kamionu zůstává dostupný přes přímý odkaz pro uživatele s oprávněním `orders.change_mereni_zakazky`. Uložené hodnoty zůstávají v databázi.

Vyplněné KKK pro EUR tiskněte až po uložení kontrol všech příslušných beden. Samostatné akce pro prázdné KKK zůstávají dostupné podle kontextu.

## 10. Mazání kamionů - omezení

Mazání je chráněné:

- Příjem kamion nelze mazat, pokud obsahuje bedny mimo stav `NEPRIJATO`.
- Výdej kamion nelze mazat, pokud je přiřazen k zakázkám.

Při hromadném mazání se smažou jen povolené položky, ostatní se vypíšou s důvodem.

## 11. Doporučený pracovní postup

1. Vytvořit/načíst příjem kamion.
2. Naimportovat nebo ručně zadat zakázky.
3. Přijmout kamion na sklad.
4. Pracovat se zakázkami a bednami v navazujících agendách.
5. Při expedici použít výdej kamion a tisk dokladů.

## 12. Nejčastější problémy a řešení

### Akce nejde spustit

Zkontrolujte, zda je vybraný správný typ kamionu a správný počet záznamů (některé akce vyžadují přesně jeden kamion).

### Import neprojde

Zkontrolujte formát `.xlsx`, validaci hlaviček a chybová hlášení z náhledu.

### Nejde mazat kamion

Zkontrolujte, zda neobsahuje nepovolené návaznosti (zakázky/bedny ve stavu mimo pravidla).

## 13. Technická mapa (kde je logika v kódu)

- `orders/models.py`
  - `Kamion`

- `orders/admin.py`
  - `KamionAdmin`
  - inliny zakázek pro příjem/výdej
  - import view + zadání měření

- `orders/filters.py`
  - `PrijemVydejFilter`
  - `ZakaznikKamionuFilter`

- `orders/actions.py`
  - import, příjem kamionu, tisk dokladů a navazující akce

- `orders/services/chemistry_import_service.py`, `orders/services/vanta_probe_service.py`
  - náhled, import, archivace a dostupnost chemických exportů
- `orders/services/filled_quality_cards_service.py`
  - vyplněné KKK pro všechny zákazníky

[Zakázky](manual_zakazka.md) · [Bedny](manual_bedna.md) · [README](../README.md)
