# Uživatelský manuál: Bedny

Tento dokument popisuje praktické ovládání evidence beden v Django administraci.
Je zaměřený na model `Bedna`, admin `BednaAdmin`, související filtry, list editaci, hromadné akce a typické chyby.

## 1. K čemu modul Bedny slouží

Agenda `Bedny` je hlavní pracovní seznam výroby.
Používá se pro:

- evidenci jednotlivých beden v rámci zakázek,
- změnu stavů výroby (od `NEPRIJATO` po `EXPEDOVANO`),
- průběžné úpravy tryskání, rovnání a zinkování,
- přípravu exportů/tisku a expedici.

Pro nakládání existujících beden použijte [Rychlé založení šarže s bednami](manual_rychle_zalozeni_sarze.md). Zápis měření a rozhodnutí o uvolnění popisuje [Kontrola beden](manual_kontrola_beden.md).

## 2. Kde v administraci pracovat

Primární obrazovka je seznam `Bedny` (`BednaAdmin`).

Prakticky:

1. Otevřete seznam `Bedny`.
2. Nejprve nastavte filtr `Stav bedny` (bez něj nejsou dostupné všechny smysluplné akce).
3. Použijte další filtry (zákazník, délka, priorita, zinkování atd.).
4. Označte řádky a proveďte akci, nebo upravujte přímo v listu (pokud je povolena inline editace).

Při **Stav bedny = Zkontrolováno** je za filtrem Uvolnění dostupný dynamický filtr **Atypický průběh: Vše / Ano / Ne**. Ano vybere atypické bedny, Ne běžné a Vše obě skupiny. Při změně na jiný výrobní stav se filtr skryje a jeho parametr se odstraní, aby neomezoval nový výběr.

## 3. Co znamenají hlavní pole bedny

V části **Pohyb v šaržích** je u každé šarže hned vidět celé uložené rozložení roštu z prvního nakládání. Sledovaná bedna je v něm zvýrazněná ve všech patrech, ve kterých byla evidovaná. Pod roštem otevřete **Kroky šarže** pro přehled všech zaznamenaných kroků, včetně kroků před přidáním bedny do šarže i po jejím odebrání.

- `cislo_bedny`: interní číslo bedny, generuje se automaticky.
- `hmotnost`: netto kg.
- `tara`: tára kg.
- `stav_bedny`: hlavní výrobní stav.
- `tryskat`, `rovnat`, `zinkovat`: technologické stavy.
- `pozice`: používá se při stavech navezení.
- `pozastaveno`: blokace práce s bednou.
- `fakturovat`: zda se bedna započítává do fakturace.
- `atypicky_prubeh`: individuální postup bez povinné sady měření; zadané výsledky se dál vyhodnocují.
- `fakturovat_kaleni`, `fakturovat_rovnani`, `fakturovat_tryskani`, `fakturovat_zinkovani`: samostatné volby účtování operací. True znamená Ano.
- `fauf`: nepovinné celé nezáporné číslo FAUF pro dodací list SPX. Import ho
  načte z nepovinného sloupce `FAUF` v XLSX. `LE-Nummer` z téhož souboru
  ukládá do `behalter_nr` jako text včetně úvodních nul. Údaje z karet beden
  při přípravě souboru přiřaďte podle Belegnummer / výrobní zakázky;
  podrobný [formát SPX](manual_kamion.md#import-spx-včetně-údajů-z-karet-beden)
  popisuje manuál kamionů. V detailu existující bedny SPX je FAUF ve Speciálních informacích;
  u ostatních zákazníků je skryté. Při vytváření bedny je dostupné bez omezení
  zákazníka. Změny se ukládají také do historie bedny.

Část **Kontrola kvality** v detailu bedny zobrazuje uložené výsledky a stavy kontroly. Za údajem **Otryskaná?** je **Vyrovnaná?**: zelená fajfka znamená stav Vyrovnaná, ostatní stavy zobrazují pomlčku. Tabulka obsahuje za sloupcem **Předepsáno** samostatný sloupec **Rozsah měření** s minimem vzorků nebo hodnot podle nastavení zákazníka, například **Min. 5 vzorků** či **Min. 5 hodnot z 25 vzorků**. Zápis a úpravy se otevírají odkazem **Otevřít kontrolu a měření**.

### Atypický průběh – reklamace a samostatné operace

Vrácené zboží přijměte jako novou bednu s novým interním číslem. Původní bedna, expedice a měření zůstávají zachované.

Původní akce **Změnit stav bedny z PŘIJATO rovnou do ZAKALENO (při reklamaci)** je odstraněná; použijte postup níže. Přechody s Atypickým průběhem se v přehledu kamionů nepočítají do Zpracováno ani související hmotnosti křivých. Ve skladových přehledech bedny zůstávají.

1. V seznamu Bedny vyberte nepozastavené bedny ve stavu **Přijato**, které ještě nemají kontrolu ani měření.
2. Použijte **Převést na atypický průběh, označit zkontrolováno s neshodou** ve skupině Stav bedny a přečtěte potvrzovací stránku. Potřebujete oprávnění ke změně bedny a **Může převést bednu na atypický průběh** (`orders.mark_bedna_atypicky_prubeh`).
3. Potvrzením se zapne **Atypický průběh**, nastaví **Zkontrolováno** a založí kontrola s **Neshodou bez důvodu**. Rovnání, Tryskání a Zinkování se nastaví na **Nezadáno**. Hlavní **Fakturovat** i fakturace všech jednotlivých operací se nastaví na **Ne**.
4. Vyplňte potřebné zkoušky a výstupní kontrolu. Ohyb, Krut, Prohyb po TZ ani oba počty křivých nejsou povinné. Dokud má atypická bedna **Neshodu**, lze ukládat provozní změny i průběžnou kontrolu bez vyplněné Čistoty a Uložení. Například lze ručně nastavit Tryskání na Špinavá. Čistota a Uložení jsou povinné až pro Uvolněno nebo QS s odchylkou. Podrobnosti uvádí [kontrola atypických beden](manual_kontrola_beden.md#atypický-průběh).
5. Určete skutečné technologické stavy a případnou fakturaci. Neshoda, nepotvrzená měření a Nezadáno v technologických stavech dál blokují přípravu k expedici. Atypická bedna před expedicí vyžaduje uložené uvolnění a Čistotu i Uložení OK; starších běžných beden s papírovou kontrolou se tato podmínka netýká.

Akce je společná transakce pro celý výběr. Při nepřípustné bedně nebo chybě se nepřevede žádná. Existující kontroly a měření nepřepisuje. Změny mají historii s autorem a vznikne počáteční snapshot neshody. Reset stavů a fakturace se neopakuje při dalším ukládání kontroly.

Při založení bedny je pole **Atypický průběh** pouze pro čtení. V detailu existující bedny lze příznak ručně zapnout i vypnout s oprávněním **Může ručně změnit příznak Atypický průběh bedny** a právem upravit danou bednu. Ruční úprava mění pouze příznak a zapíše se do historie bedny. Pro standardní převod použijte výše uvedenou akci. Pro měření, uvolnění a dokončení kontroly je potřeba kontrolorské oprávnění. Podrobnosti jsou v [přehledu oprávnění](manual_role_a_opravneni.md).

Provozní úprava atypické bedny v Neshodě v adminu nepotvrzuje měření ani nepřepočítává technologické stavy; případné čekající potvrzení zůstává aktivní. V seznamu se úplnost kontroly neověřuje u nezměněných řádků, které se neukládají. Rozpracovaná nebo starší kontrola u takového řádku neblokuje uložení změn jiných beden. U změněné běžné bedny se dosavadní podmínky kontroly ověřují dál.

Tvrdost povrchu a jádra je u atypické bedny dostupná i mimo běžný výběr beden ke vzorkování. Výsledky a předepsané hodnoty se zobrazují také v části Kontrola kvality v adminu a ve vyplněné KKK. Tím nevzniká povinnost tvrdost změřit.

V detailu bedny je samostatná část **Fakturace**. Formulář používá kladné popisky **Fakturovat kalení, Fakturovat rovnání, Fakturovat tryskání a Fakturovat zinkování**, vždy s volbou **Ano/Ne**. Hlavní **Fakturovat = Ne** vyřadí celou bednu z proformy; na dodacím listu zůstává s označením nefakturování. Jednotlivé operace zešednou a uzamknou se s vysvětlením. Jejich nastavení se nepřepisuje a zůstává zachované i při uložení bedny. Po zapnutí hlavního přepínače se znovu zpřístupní. Pro placené rovnání například zapněte hlavní Fakturovat, nastavte Fakturovat rovnání na Ano a kalení i tryskání ponechte na Ne.

Při hlavním **Fakturovat = Ano** musí mít alespoň jedna ze čtyř operací volbu **Ano**. Varování se zobrazí pouze při zapnutém hlavním Fakturovat a všech operacích na Ne; uložení se v této kombinaci odmítne i na serveru. Při hlavním Ne nebo po výběru alespoň jedné operace varování zmizí. Přepínače se automaticky nepřepisují; zvolte požadovanou operaci nebo hlavní Fakturovat nastavte na Ne. Podmínka ověřuje zvolené operace, nikoli kladnou výslednou cenu; ta dál závisí na ceníku a provedených operacích.

Nastavení Fakturovat rovnání, tryskání a zinkování u zákazníka slouží pouze jako výchozí hodnoty nových beden. Při založení bedny v adminu se převezmou automaticky; upravují se následně v detailu uložené bedny. Kalení má výchozí Ano. Další změna zákazníka ani nové uložení bedny volby nepřepíše. Ruční Ano u bedny platí i při zákaznickém výchozím Ne. Proformy, tisk rozpracovanosti a kontrola cen vycházejí z uložených voleb beden, hlavního Fakturovat a skutečného stavu Vyrovnaná/Otryskaná; ceny se nadále načítají z ceníku. Sloupce příplatků se zobrazí podle zahrnutých beden. Zakázka bez fakturovaných beden se vynechá. Zinkování je pouze evidenční přepínač bez ceny a částky na proformě.

### Ceníkové sazby a účtované částky

Pravidla platí pro běžné i atypické bedny. **Ceníková cena kalení, rovnání a tryskání za kg** se u bedny i zakázky přebírá z aktuálního ceníku podle zákazníka příjmu, předpisu a délky. Dolní hranice délky platí včetně, horní vyjma. Fakturační přepínače ani technologické stavy sazbu nenulují. Nula při chybějícím nebo nejednoznačném ceníku neznamená schválenou bezplatnou operaci; účtovaná operace bez platné kladné ceny nesmí na proformu.

**Účtovaná cena za bednu** je součin její netto hmotnosti a ceníkové sazby v EUR, zaokrouhlený na cent metodou HALF_UP (přesná polovina centu nahoru). Při nesplnění následujících podmínek je částka nula:

| Operace | Podmínky účtování, počtu beden i fakturované hmotnosti |
| --- | --- |
| Kalení | Hlavní Fakturovat = Ano a Fakturovat kalení = Ano. |
| Rovnání | Hlavní Fakturovat = Ano, Fakturovat rovnání = Ano a Rovnání = Vyrovnaná. Samotná Rovná se neúčtuje. |
| Tryskání | Hlavní Fakturovat = Ano, Fakturovat tryskání = Ano a Tryskání = Otryskaná. Samotná Čistá se neúčtuje. |

Počty a hmotnosti jsou samostatné pro každou operaci. Bedna účtovaná pouze za rovnání do Kalení nepřidá počet, hmotnost ani částku. Počet beden se neurčuje podle kladnosti vypočtené částky; neplatný ceník musí vyvolat chybu, nikoli tiše odstranit bednu z počtu.

Zákaznická volba **Proforma po bednách** určuje zaokrouhlování souhrnů:

| Režim | Částka operace za zakázku |
| --- | --- |
| Po zakázkách (Proforma po bednách = Ne) | Sečíst hmotnosti beden účtovaných za danou operaci, vynásobit sazbou a až výsledek zaokrouhlit na cent. |
| Po bednách (Proforma po bednách = Ano) | Sečíst jednotlivě zaokrouhlené částky operace všech zahrnutých beden. |

Příklad: dvě bedny po 100,1 kg při sazbě 1,05 EUR/kg znamenají **210,21 EUR po zakázkách** a **210,22 EUR po bednách** (105,11 + 105,11). Rozdíl je důsledkem místa zaokrouhlení. Při fakturaci po zakázkách se tedy částka zakázky může lišit od součtu částek z detailů beden. Součet kamionu vždy sčítá částky odpovídající řádkům zvolené proformy; nepřepočítává celý kamion souhrnnou hmotností.

Stejný režim používá [ocenění vybrané rozpracovanosti](manual_prehledy_a_ukazatele.md#11-uložená-rozpracovanost-a-její-pdf). [Export OMEGA](manual_export_omega.md) zatím podporuje pouze kalení SPX po bednách. Zinkování zůstává evidenčním přepínačem bez vypočtené ceny.

Proforma při spuštění akce i při přímém otevření PDF ověřuje jednoznačný kladný ceník skutečně účtovaných operací, kladné hmotnosti zahrnutých beden a shodu zákazníka příjmu a výdeje. Zapnuté, ale neprovedené rovnání/tryskání cenu nevyžaduje. Prázdné zakázky a nefakturované bedny kontrolu cen nevyvolají. Opakovaný tisk používá aktuální ceník, nastavení zákazníka i údaje beden; vydané PDF uchovávejte.

## 4. Důležitá validační pravidla

### 4.1 Povinnosti mimo stav NEPRIJATO

Pokud bedna není ve stavu `NEPRIJATO`, musí být vyplněno a > 0:

- `hmotnost`,
- `tara`,
- `mnozstvi`.

Zakázka musí mít také platný předpis; předpis s názvem `Neznámý předpis` pro tyto stavy nestačí.

### 4.2 Omezení pro stavy K_EXPEDICI / EXPEDOVANO

Pro tyto stavy musí být:

- `tryskat` = Čistá nebo Otryskaná,
- `rovnat` = Rovná nebo Vyrovnaná,
- `zinkovat` = Nezinkovat nebo Uvolněno.

Hromadná akce **Změna stavu bedny na K_EXPEDICI** převádí pouze bedny ve stavu
**Zkontrolováno**. Nabízí se a lze ji provést jen při filtru **Stav bedny →
Zkontrolováno**. Ze stavů Navezeno, Ve zpracování ani Zakaleno nelze touto akcí
kontrolu přeskočit; akce se nezobrazí ani při filtru Rozpracováno. Aktuální stav
se znovu ověřuje po zamčení beden. Obsahuje-li předaný výběr bednu v jiném stavu,
nepřesune se žádná bedna.

Příslušná výstupní kontrola nesmí mít **Uvolnění = Neshoda**. Pravidlo platí také pro hromadné označení K expedici, expedici beden i zakázek do nového či existujícího kamionu a vrácení z expedice na K expedici. Pokud vybrané bedny obsahují neshodu, označení K expedici ani expedice se neprovede; hlášení uvede čísla nevyhovujících beden. Při vracení z expedice se odmítne příslušná zakázka.

Toto pravidlo samo nevyžaduje existenci kontroly ani výslovné uvolnění: chybějící kontrola nebo nerozhodnuté uvolnění jím nejsou blokovány. Uvolněno i Uvolněno QS s odchylkou jsou přípustné.

Samostatně se blokují **nepotvrzené změny měření**. Dokud po změně měření úspěšně neuložíte výstupní kontrolu, nelze bednu označit K expedici ani expedovat, a to ani v jiném okně či přes hromadnou akci. Ochrana platí v adminu, expedičních službách i při vracení zakázky z expedice; hlášení uvede dotčené bedny. Původní uložené Uvolněno a staré technologické stavy čekající potvrzení nenahrazují.

Stejné podmínky ověřují pod zámkem také samotné expediční služby při programovém
volání. Expedice vybraných beden vyžaduje u všech stav **K expedici**, přípustné
technologické stavy a zrušené pozastavení. Expedice zakázek přesouvá pouze jejich
bedny K expedici; Neshoda jiné bedny ponechané ve výrobě ji neblokuje.
Pozastavená bedna ve vybrané zakázce však blokuje expedici celé zakázky, stejně
jako v admin akci. Při chybě se nevytvoří kamion ani oddělená zakázka a neuloží
se částečné přesuny ani jejich historie. Výjimka pro starší běžné bedny
bez elektronické kontroly nebo s nerozhodnutým uvolněním zůstává zachovaná.

Hromadná akce **Změna stavu bedny na Zkontrolováno** již není dostupná. Detail bedny, inline v zakázce i editace seznamu dovolí uložit Zkontrolováno pouze s úplnou kontrolou odpovídající aktuálním výsledkům a limitům, bez čekajícího potvrzení měření. Jde o stejné věcné podmínky jako u tlačítka Dokončit kontrolu bedny. Při přechodu do Zkontrolováno se zároveň automaticky nastaví Rovnání a Tryskání. Chybějící údaje je nutné nejprve uložit ve výstupní kontrole.

Ve stavech **K expedici a Expedováno** jsou kontrola i naměřené hodnoty pouze pro čtení, a to i se zvláštním oprávněním pro expedované bedny. Pro opravu vraťte bednu K expedici na Zkontrolováno; u expedované bedny nejprve vraťte zakázku z expedice a poté bednu na Zkontrolováno. Podrobnosti jsou v [manuálu kontroly beden](manual_kontrola_beden.md).

### 4.3 Omezení pro K_NAVEZENI a NAVEZENO

Pro stavy `K_NAVEZENI` a `NAVEZENO` musí být vyplněna `pozice`.

Při výběru pozic v akci **Změna stavu bedny na K_NAVEZENI** zobrazuje mřížka
**Obsazenost pozic** všechny pozice nabízené ve formuláři. Pod písmenem pozice
je celkový počet beden v obou stavech. Žluté obdélníky označují bedny
**Navezeno**, světle modré s přerušovaným okrajem bedny **K navezení**.

Stejné rozlišení stavů a součet beden nabízí karta **Obsazenost pozic** v
[Přehledu beden k navezení](manual_prehledy_a_ukazatele.md#3-seznam-beden-a-přehled-k-navezení)
pro pozice A–J. Bedny k navezení v ní odpovídají aktuálnímu rozmístění a pořadí
ve spodní tabulce. Přesuny šipkami obnoví obě části přehledu přes HTMX bez
načtení celé stránky.

Při potvrzení akce **Změna stavu bedny na K_NAVEZENI** musí řádky formuláře
přesně odpovídat původně vybraným bednám, bez vynechaných nebo opakovaných čísel.
Po zamčení se znovu ověří celý výběr, stav **Přijato** a pozastavení. Pokud
některá bedna mezitím změnila stav, byla pozastavena či odstraněna, celá akce
se odmítne. Obnovte seznam a proveďte nový výběr. Neprovede se částečný přesun
ani zápis poznámek k navezení. Překročení kapacity pozice zůstává upozorněním.

### 4.4 Zinkování V ZINKOVNĚ

Pokud je `zinkovat = V ZINKOVNĚ`, bedna musí být ve stavu `ZKONTROLOVANO`.

Pod filtrem **Zinkování → Nezadáno** nebo **Nezinkovat** vyberte bedny a spusťte
**Změna stavu zinkování na ZINKOVAT**. Pod filtrem **Zinkování → Zinkovat** je
pak dostupná akce **Odeslat do zinkovny a vystavit dodací list**. Akce vyžaduje
u všech vybraných beden:

- výrobní stav **Zkontrolováno** a zinkování **Zinkovat**,
- zrušené pozastavení,
- uloženou výstupní kontrolu s **Uvolněno**, **Uvolněno QS s odchylkou** nebo přípustnou **Neshodou** podle výjimek níže,
- žádné čekající potvrzení po změně měření.

**Neshoda neblokuje odeslání u atypické bedny**, a to s libovolnými důvody
i bez důvodu, například při přezinkování. U běžné bedny je odeslání s Neshodou
povolené pouze s jediným důvodem **Křivost**; souběh s jiným důvodem ani Neshoda
bez důvodu nestačí. Bez kontroly nebo s nerozhodnutým uvolněním nelze odeslat
ani atypickou bednu. Odeslání nemění uložené rozhodnutí ani důvody neshody.
Neshoda nadále blokuje **K expedici** a expedici zákazníkovi.

Ve formuláři vyberte [zinkovnu](manual_ciselniky.md#odběratelé), ověřte datum
odeslání a případně doplňte poznámku na dodací list. Je-li v nabídce jediná
zinkovna, formulář ji předvybere. Po potvrzení aplikace v jedné transakci uloží
odeslání, položky a přechod všech beden na **V zinkovně**. V historii každé bedny
je uvedeno číslo dodacího listu. Podmínky se znovu ověřují po zamčení beden.
Jediná nevyhovující bedna odmítne celý výběr bez zápisu odeslání nebo změny stavu.
Hlášení o chybějícím uvolnění nebo potvrzení měření uvede čísla beden.
Uvolněná kontrola se znovu nepřehodnocuje podle pozdější změny zákaznických limitů.

Číslo je složené ze zkratky zinkovny v Odběratelích, roku z data odeslání a
pořadí závozu k dané zinkovně v tomto roce. Například `CVP-2026-0001` se tiskne
na dokladu a používá se v názvu souboru `dodaci_list_CVP-2026-0001.pdf`. Do
pořadí se počítají i dříve evidované závozy k téže zinkovně v témže roce.

Po uložení se otevře PDF. Jestliže se vytvoření PDF nepodaří, otevře se detail
uloženého odeslání, odkud můžete tisk zopakovat. PDF si při odeslání uložte do
svého adresáře. V **Logistika → Odeslání do zinkovny** dohledáte odeslání podle
čísla DL, zinkovny, čísla bedny nebo artiklu. **Vytisknout dodací list** použije
uložené údaje o odesílateli, zinkovně, artiklu, popisu a rozměru i po návratu
beden. Netto hmotnost a počet kusů se při každém tisku načítají z aktuální bedny.
Po opravě těchto hodnot vytisknete dodací list se stejným číslem a opravenými
údaji. Akce ze seznamu otevře PDF v nové kartě a použije aktuální tiskovou šablonu.

#### Oprava závozu před odjezdem

- **Přidání beden.** V **Bednách** pod filtrem **Zinkovat** vyberte bedny a spusťte
  **Přidat bedny k odeslání do zinkovny**. Vyberte závoz podle čísla DL, zinkovny
  a data. Platí stejné kontroly jako při novém odeslání. Potvrzením se bedny
  přidají na dodací list a přejdou na **V zinkovně**.
- **Odebrání beden.** V detailu **Odeslání do zinkovny** vyberte položky a
  potvrďte **Odebrat vybrané bedny a vrátit na Zinkovat**. Odebrané bedny se
  vrátí na **Zinkovat** a zmizí z dodacího listu. Při odebrání poslední bedny
  zůstane číslo závozu k dispozici pro další doplnění. Tisk je dostupný po přidání bedny.

Obě akce slouží k opravě před odjezdem. Aplikace ověří, že stávající bedny
jsou stále vedené **V zinkovně** v tomto odeslání. Změnu položek, stavů a historie
uloží společně. Po opravě vytiskněte dodací list se stejným číslem a aktualizovaným
obsahem. Pro skutečný návrat ze zinkovny použijte **Pozinkováno**.

V PDF odděluje jednotlivé zakázky linka. Artikl, popis a rozměr jsou na každém
řádku bedny. Hmotnost jednoho vrutu má společnou buňku přes řádky beden zakázky.
Hmotnost vrutu se vypočítá jako součet netto hmotností dělený součtem kusů
za zakázku a zobrazí se v gramech na dvě desetinná místa. Pokud u některé bedny
chybí hmotnost nebo je počet kusů nulový či nezadaný, vytiskne se v tomto
sloupci pomlčka. Položka bez vazby na původní zakázku tvoří vlastní skupinu.
Pokud bedna v evidenci chybí, dodací list se nevytiskne a hlášení uvede její
interní číslo. Zákaznické číslo bedny a FA / Bestell v detailu závozu se také
načítají z bedny.

Pro starší odeslání bez uloženého dokladu a pro pracovní seznam beden je pod
filtrem **V zinkovně** dostupné **Exportovat seznam beden v zinkovně (CSV)**.
CSV se sestavuje z aktuálních údajů vybraných beden.

#### Objednávka zinkování

V **Logistika → Odeslání do zinkovny** označte jeden závoz a spusťte
**Vytisknout objednávku**. V nové kartě se zkontrolují všechny bedny. Přehled
uvede číslo bedny, artikl, rozměr a předpis, pokud chybí typ zinkování, sazba
nebo jsou délková pásma nejednoznačná. Tisk vyžaduje také kladnou netto hmotnost
a počet kusů. Po opravě údajů spusťte kontrolu znovu.

Po úspěšné kontrole můžete zadat dodací termín a otevřít PDF. Objednávka má
stejné číslo jako dodací list. Každá bedna má vlastní řádek s číslem bedny a
zkráceným popisem zakázky podle údajů uložených v odeslání.
Bedny stejné zakázky jsou u sebe a zakázky odděluje čára. Hmotnost vrutu
v gramech vychází z netto hmotnosti a počtu kusů v bedně. Částka za bednu je
její netto hmotnost krát sazba v EUR/kg, zaokrouhlená na centy. Sazba se v PDF
zobrazuje na dvě desetinná místa. Pro výpočet se používá plná přesnost sazby
z ceníku. Celková cena je součet částek za bedny. Pod nadpisem **Objednáváme** se
nejprve uvádí typ zinkování s případnou poznámkou. Při více typech jsou u
každého uvedena čísla příslušných položek. Následuje požadavek na kluzný lak
SurTec 522 a certifikát 3.1.

Údaje o zinkovně, artiklu, popisu a rozměru jsou z uloženého závozu. Netto
hmotnost a počet kusů se při tisku načítají z aktuální bedny. Pokud bedna v
evidenci chybí, kontrola ji vypíše a zastaví tisk. Typ zinkování se čte z předpisu
zakázky, sazby a pásma z aktuálního ceníku zinkovny. Nový tisk po opravě množství
přepočítá hmotnost vrutu. Po změně netto hmotnosti nebo sazby přepočítá i částku.
Vystavené PDF si uložte do svého adresáře.

### 4.5 Mazání bedny

Smazat lze jen bednu ve stavu `NEPRIJATO`.

## 5. Oprávnění a blokace úprav

Systém rozlišuje speciální oprávnění:

- `change_expedovana_bedna` pro expedované bedny,
- `change_pozastavena_bedna` pro pozastavené bedny,
- `change_neprijata_bedna` pro běžné úpravy nepřijatých beden,
- `change_poznamka_neprijata_bedna` pro úpravu pouze poznámky u nepřijatých beden,
- `mark_bedna_navezeno` pro část operací kolem navezení.

Pokud uživatel nemá potřebné oprávnění, pole jsou read-only nebo se akce vůbec nezobrazí.

## 6. Inline editace v seznamu (list_editable)

Inline editace je dynamická podle filtru a oprávnění.

Číslo bedny zákazníka lze v běžném seznamu vyhledat. Jako sloupec **LE-Nummer**
se zobrazuje v režimu **Doplnit FAUF** pro SPX.

Zjednodušeně:

- Bez filtru nebo v nevhodném stavu se editace omezí.
- Ve stavu `NEPRIJATO` může být editace velmi omezená podle oprávnění.
- Ve stavu `K_EXPEDICI` se naopak některá pole (hmotnost/rovnat/tryskat) z inline editace schválně odeberou.

Poznámka: seznam také obsahuje polling změn (automatická kontrola nových změn v intervalu).

Rozpracované změny v seznamu nejprve uložte tlačítkem Uložit. Při odchodu ze seznamu může aplikace upozornit na neuložené úpravy; samotná změna filtru nebo spuštění jiné obrazovky údaje neukládá.

### Doplňování FAUF pro SPX

Z detailu kamionu SPX otevřete **Doplnit FAUF**. Jde o běžný seznam beden
omezený na daný kamion, s parametrem `fauf=1`; u kamionu výdej se přidává
`stav_bedny=EX`. Sloupec **FAUF** je hned za Zakázkou a **LE-Nummer**
nahrazuje sloupec **Kam. příjem** u příjmu i výdeje SPX. Poznámka HPM je skrytá.
Vedle interního čísla bedny se zobrazuje **FA / Bestell-Nr.** (`vyrobni_zakazka`),
podle kterého lze bednu dohledat na zákaznických průvodkách. Výrobní zakázka
je pouze pro čtení.
Bez výběru konkrétního stavu režim FAUF zahrnuje všechny stavy, včetně
Nepřijato a Expedováno; výchozí omezení běžného seznamu na sklad zde neplatí.
Pole **FAUF** a **LE-Nummer** lze upravit ve více řádcích a uložit najednou
tlačítkem **Uložit**. Pole FAUF má prostor pro celé osmimístné číslo.
LE-Nummer je text o délce nejvýše 20 znaků. Obě pole lze ponechat prázdná.

Platí běžné oprávnění ke změně bedny a příslušná zvláštní oprávnění:
u Nepřijato `change_neprijata_bedna` (oprávnění pouze k poznámce nestačí),
u Expedováno `change_expedovana_bedna`, u pozastavené bedny také
`change_pozastavena_bedna`. Oprávnění se kontroluje u jednotlivých řádků
i před uložením aktuálního záznamu. Běžný seznam Expedováno zůstává
needitovatelný. Na mobilu ani při filtru Pozastaveno není inline editace dostupná.

Odkaz **Ukončit doplňování FAUF** odstraní jen parametr režimu; ostatní filtry
zůstanou zachované. Přechod na **Chemie** ukončí FAUF a zapne chemický pohled.
Před změnou pohledu či stránky rozpracované hodnoty nejprve uložte.
Podrobnosti o tisku a upozornění na chybějící čísla jsou v [manuálu kamionů](manual_kamion.md).

## 7. Filtry v BednaAdmin

V seznamu se aktuální **Uvolnění = Neshoda** označuje červeným zvýrazněním
buňky **Stav bedny** a malým symbolem **⚠** jako horním indexem těsně před
stavem, nezávisle na zvolených filtrech. Po najetí na buňku nebo symbol
se zobrazí **Neshoda při kontrole**. Pokud je jediným důvodem neshody
**Křivost**, varování se nezobrazuje; tuto informaci ukazuje Rovnání. Při
souběhu Křivosti s jiným důvodem varování zůstává. Neshoda bez zadaného důvodu
se také zvýrazní. Po uvolnění bedny varování zmizí. Jde pouze o upozornění;
pravidla práce s bednou a blokace expedice, včetně samotné Křivosti, se nemění.

Nejpoužívanější filtry:

- `Stav bedny` (`StavBednyFilter`) - obsahuje i virtuální volby `RO` (Rozpracováno) a `PE` (Po exspiraci).
- `Uvolnění` (`UvolneniBednyFilter`) - zobrazí se přímo pod filtrem `Stav bedny` pouze při volbě **Zkontrolováno**. Nabízí **Vše** (včetně nerozhodnutých uvolnění a beden bez kontroly), **Neshoda** a **Uvolněno** (společně Uvolněno a Uvolněno QS s odchylkou). Titulek ukazuje vybranou volbu, například **Uvolnění: Uvolněno**. Při přepnutí na jiný stav bedny se filtr uvolnění odstraní a přestane omezovat výsledky.
- `Tryskání`, `Rovnání`, `Zinkování` - mají i agregované volby typu "hotovo".
- `Zákazník`, `Typ hlavy`, `Celozávit`, `Skupina TZ`, `Délka`, `Priorita`, `Pozastaveno`, `Odběratel`, `Notifikace`.

Důležité:

- Dostupnost části filtrů se podle stavu bedny mění (admin je záměrně schovává/zobrazuje podle kontextu).

## 8. Hromadné akce - jak se orientovat

Akce jsou v UI seskupené do kategorií:

- `Stav bedny`
- `Tisk`
- `Export`
- `Rovnání`
- `Tryskání`
- `Zinkování`
- `Expedice`

### 8.1 Typické akce podle skupiny

Stav bedny:

- Přijmout vybrané bedny na sklad.
- Změna stavu na `K_NAVEZENI`, `NAVEZENO`, `DO ZPRACOVÁNÍ`, `ZAKALENO`.
- Změna na `K_EXPEDICI` pouze ze `ZKONTROLOVANO` a při stejném filtru seznamu.
- Hromadné označení `ZKONTROLOVANO` není dostupné; dokončete jednotlivé kontroly.
- Vracení stavů zpět (`K_NAVEZENI -> PRIJATO`, `NAVEZENO -> PRIJATO`, rozpracovanost -> `PRIJATO`).

Rovnání:

- Změna na `ROVNÁ`, `KŘIVÁ`, `ROVNÁ SE`, `VYROVNANÁ`, přesun na `KOULENÍ`.

Tryskání:

- Změna na `ČISTÁ`, `ŠPINAVÁ`, `OTRYSKANÁ`.

Zinkování:

- Změna na `ZINKOVAT`, `POZINKOVÁNO`, `UVOLNĚNO`.
- **Odeslat do zinkovny a vystavit dodací list**.
- **Přidat bedny k odeslání do zinkovny**.
- **Exportovat seznam beden v zinkovně (CSV)**.

Expedice:

- Expedice vybraných beden.
- Expedice vybraných beden do existujícího kamionu.

Tisk a export:

- Export do CSV (interní, pro zákazníka, pro vložení do DL).
- Export do CSV pro zákazníka **EUR** mimo rovnání má sloupce v pořadí **Vorgang+**, **Artikel-Nr.**, **Materialcharge**, **Fertigungsauftrags-Nr.**, **Behälter-Nr.**, **Abmessung**, **Kopf**, **Bezeichnung**, **HPM-Nr.**, **kg**. Vorgang+ je údaj zakázky, Materialcharge šarže materiálu bedny a Fertigungsauftrags-Nr. výrobní zakázka bedny. Nevyplněné údaje mají prázdnou buňku; při zapnuté CHEMII následují chemické sloupce na konci. Export pro rovnání ani exporty ostatních zákazníků se tím nemění.
- Tisk karet bedny, KKK a kombinovaný tisk.
- Tisk vyplněných KKK: dostupný pro všechny zákazníky; výběr musí patřit jednomu zákazníkovi a všechny bedny musí mít uloženou kontrolu. Společná šablona má české popisy a pomocné popisy podle zkratky státu zákazníka (D/A německy, I italsky, CZ pouze česky).
- Chemický pohled umožňuje prohlížet chemická měření a použít jejich export.
- Při zapnutém přepínači **CHEMIE** (`chemie=1`, vyžaduje oprávnění `orders.filter_chemistry_bedna`) přidá akce **Export vybraných beden do CSV pro zákazníka** na konec za sloupec **kg** sloupce **Ca [%]**, **P [%]** a **Zn [%]**. Platí pro všechny zákazníky i export pro rovnání. Hodnoty používají desetinnou čárku, chybějící měření mají prázdnou buňku. Při vypnutém přepínači se tyto tři sloupce neexportují.

### 8.2 Historie hromadných změn

V historii každé dotčené bedny se ukládá pracovník, čas, popis akce a celý stav
bedny také při těchto operacích:

- návrat z K navezení, Navezeno nebo rozpracovanosti do Přijato,
- hromadné označení K expedici,
- odeslání do zinkovny i přidání nebo odebrání beden s číslem dodacího listu,
- vrácení zakázky z expedice, včetně případného přesunu beden do původní zakázky,
- přesun mezi skladovými pozicemi šipkami v přehledu K navezení.

Změna a její historie se ukládají společně: při chybě zápisu historie se neuloží
ani samotná změna. Při návratu do Přijato a při přesunu K expedici se současně
vymaže skladová pozice. Fakturační přepínače se těmito akcemi nemění.
Při vrácení z expedice má autora a popis také změna nebo odstranění oddělené zakázky.
Opakovaný tisk dodacího listu a export seznamu beden V zinkovně jsou pouze pro čtení.

Tyto záznamy vznikají pro nově provedené operace. Starší chybějící historii tato
úprava zpětně nedoplňuje; u starších porovnání nemusí autor a čas odpovídat
skutečnému provedení změny.

Technicky hromadné zápisy používají `update_queryset_with_history()` v
`orders/services/history_service.py`. Funkce načítá a zamyká aktuální řádky,
ukládá data i historii v jedné transakci a nevolá `save()`, `clean()` ani
`full_clean()`. Kontroly přípustnosti zůstávají v jednotlivých akcích.

Chybějící snímky inicializace fakturace migrací 0250 lze samostatně doplnit
příkazem `doplnit_historii_fakturace`. Má náhled bez zápisu, zkoušku s rollbackem
a výslovný režim `--apply`. Aktuální bedny a původní historické řádky se nemění;
postup a omezení popisuje [návod opravy historie](oprava_historie_fakturace_0250.md).

## 9. Jak systém zpřístupňuje akce

Akce nejsou vždy dostupné. `BednaAdmin.get_actions()` je zapíná/vypíná hlavně podle:

- aktuálního filtru `stav_bedny`,
- filtru `rovnani`,
- filtru `tryskani`,
- filtru `zinkovani`,
- oprávnění uživatele.

Praktický dopad:

- Když nevidíte akci, nejdřív zkontrolujte filtr stavu bedny.
- Potom ověřte oprávnění uživatele.

## 10. Doporučený pracovní postup

1. Nastavit `Stav bedny` filtr na aktuální fázi práce.
2. Dofiltrovat zákazníka / délku / technologii.
3. Vybrat bedny.
4. Spustit příslušnou hromadnou akci pro další krok výroby.
5. Průběžně kontrolovat notifikační indikátor a případná varování.

## 11. Nejčastější chyby a řešení

### Chyba: nelze uložit bednu mimo NEPRIJATO

Zkontrolujte vyplnění `hmotnost`, `tara`, `mnozstvi` a vazbu na platný předpis.

### Chyba: nelze přepnout na K_EXPEDICI / EXPEDOVANO

Zkontrolujte kombinaci `tryskat`, `rovnat`, `zinkovat` a rozhodnutí o uvolnění v kontrole bedny. **Neshoda** přechod i expedici blokuje.

### Chyba: nelze přepnout na K_NAVEZENI / NAVEZENO

Doplňte `pozice`.

### Chyba: nelze mazat bednu

Bedna není ve stavu `NEPRIJATO`.

### Akce není vidět

Upravte filtr `Stav bedny` na odpovídající kontext a ověřte oprávnění uživatele.

## 12. Skenování a návazné provozní postupy

V kontrole bedny se prázdné zkoušky prohybu po koulení a po rovnání nabídnou až při červeném výsledku prohybu po TZ; oranžová QS odchylka je nezpřístupňuje. Již uložené navazující výsledky zůstávají viditelné. Po prvním uloženém měření po rovnání je prohyb po TZ pouze pro čtení; oprava vyžaduje nejprve odstranění všech aktuálních hodnot po rovnání. Viz [zadávání měření](manual_kontrola_beden.md#2-zadání-měření).

Dokončení kontroly a nastavení Zkontrolováno v adminu vyžaduje u každé bedny alespoň jednu uloženou hodnotu **Ohybu i Krutu**. Stejná podmínka platí při uložení opravy již zkontrolované bedny. Při chybějícím měření aplikace uvede, kterou zkoušku je nutné změřit a uložit. Jde o přítomnost obou zkoušek, nikoli vynucení minimálního počtu hodnot vzorku. Rozpracovanou výstupní kontrolu ve stavu Zakaleno lze dál průběžně ukládat.

1. Otevřete kamerový skener na `/bedny/skener/` nebo čtečku na `/bedny/skener-ctecka/`.
2. Načtěte kód z karty bedny, případně zadejte interní číslo ručně.
3. V detailu ověřte bednu a zvolte dostupnou operaci: navezení, označení jako zakalené, kontrolu nebo pohyb bedny.
4. Pro kontrolu přejděte do formuláře měření a uvolnění podle [samostatného návodu](manual_kontrola_beden.md).

V přehledu **Pohyby bedny v šaržích** je rozložení roštu při nakládání se zvýrazněnou bednou vidět přímo pod hlavičkou šarže přes celou šířku karty. Klepnutím na hlavičku zobrazíte zaznamenané kroky šarže a případné změny obsahu roštu.

Navezení přes sken je dostupné s `orders.mark_bedna_navezeno` nebo `orders.change_bedna` pro nepozastavené bedny ve stavech Přijato a K navezení. Označení jako zakalené vyžaduje `orders.scan_mark_bedna_zakaleno` a stav Navezeno nebo Ve zpracování. Další podmínky a povinné údaje kontroluje navazující formulář.

Zařazením do kroku Nakládání přejde bedna automaticky na Ve zpracování a vymaže se její skladová pozice. Opakovaný výskyt bedny v roštu představuje rozdělení jejího obsahu, nikoli vytvoření nové bedny.

Při potvrzení **Zakaleno přes sken** se zároveň vyhodnotí Tryskání podle všech šarží, ve kterých je bedna evidovaná:

- Pokud má každá šarže zahájený krok na typu pracoviště **Tryskač** obsahující přímo tuto bednu, nastaví se **Otryskaná**.
- Pokud jej mají pouze některé šarže, Tryskání se nezmění. U dosavadního stavu **Špinavá** se již na potvrzovací stránce nad tlačítkem zobrazí varování s čísly neotryskaných šarží. Označení jako Zakaleno je přesto možné; po uložení se varování znovu nezobrazuje.
- Pokud jej nemá žádná šarže nebo bedna nemá žádné šarže, Tryskání se ponechá bez varování.

Stačí zahájený krok; datum a čas konce nejsou podmínkou. Tryskání jiných beden v téže šarži se nezapočítává. Opakované řádky jedné šarže se počítají pouze jednou. Vyhodnocení proběhne při potvrzení změny; Rovnání se touto akcí nemění. Hromadné akce v administraci tuto automatiku nepoužívají.

Výrobní stav Zkontrolováno, uvolnění v kontrole a stav zinkování jsou samostatné údaje. Uložení kontroly automaticky nezmění výrobní stav ani zinkování. Při filtru Zkontrolováno se v seznamu zobrazuje také uvolnění kontroly.

Akce **Dokončit kontrolu bedny** je dostupná ve stavu **Zakaleno** a nastaví **Zkontrolováno**. Rovnání a Tryskání se vypočítají automaticky z uložených výsledků. Čistota NOK nastaví Špinavá; Čistota OK u dosavadní Špinavé/Otryskané nastaví Otryskaná, jinak Čistá. Prohyb po rovnání má přednost a nastaví Vyrovnaná/Křivá. Bez tohoto měření se dosavadní Koulení nebo Rovná se zachová; u ostatních stavů prohyb po TZ nastaví Rovná při vyhovujícím nebo oranžovém výsledku, Křivá při červeném. Rozhoduje celý vzorek a povolený počet křivých. Měření po TZ, standardní maximum a povolený počet křivých jsou pro potvrzení povinné; QS maximum není povinné. Na potvrzovací stránce se stavy již nevybírají ručně, pouze se zobrazí jejich výsledek.

U bedny ve stavu **Zkontrolováno** se Rovnání a Tryskání přepočítají při každém úspěšném uložení **výstupní kontroly**, i bez změny uvolnění. Samostatné tlačítko pro úpravu těchto stavů se nezobrazuje. Uložení samotného měření přepočet neprovede; kontrolu znovu uložte při změně vyhodnocení nebo technologických stavů. Chybějící podklady pro výpočet zabrání uložení opravy kontroly s vysvětlením ve formuláři. Výrobní stav a zinkování se nemění. Další podmínky uvádí [manuál kontroly](manual_kontrola_beden.md#5-potvrzení-výrobního-stavu).

Při každém uložení kontroly platí ochrana rozpracovaného Rovnání: **Koulení / Rovná se se bez měření po rovnání nemění**, také u atypických beden. Prohyb po TZ nebo po koulení tento stav nepřepíše. Omezení uvolnění a důvod Křivost se dál vyhodnocují; Tryskání se dál nastavuje podle Čistoty. Po uložení měření po rovnání se jeho výsledek potvrdí uložením kontroly a nastaví Vyrovnaná nebo Křivá.

Při opravě kontroly již zkontrolované bedny se červeně označují hodnoty odlišné od databáze a běžný odchod na jinou bednu nebo přehled je do uložení zablokovaný. Po měření se potvrzení vyžaduje pouze při změně vyhodnocení nebo výsledných technologických stavů; běžná oprava vrstvy či mechanických zkoušek se stejným vyhodnocením je nevyvolá. Uložení kontroly potvrdí také automatické Rovnání a Tryskání. Rozepsaná kontrola se při přechodu na měření stejné bedny zachová. Podrobnosti jsou v [manuálu kontroly](manual_kontrola_beden.md#neuložené-změny-a-potvrzení-po-měření).

## 13. Technická mapa (kde je logika v kódu)

- `orders/models.py`
  - `Bedna`
  - validace `Bedna.clean()`
  - přechodové volby `get_allowed_*_choices`

- `orders/admin.py`
  - `BednaAdmin`
  - dynamika listu (`get_list_display`, `get_list_editable`, `get_actions`)
  - polling změn

- `orders/filters.py`
  - `StavBednyFilter`
  - `TryskaniFilter`
  - `RovnaniFilter`
  - `ZinkovaniFilter`
  - další filtry pro zákazníka, prioritu, délku, pozastavení, notifikace

- `orders/actions.py`
  - stavové, technologické, tiskové, exportní a expediční akce pro bedny

- `orders/templates/admin/orders/bedna/change_list.html`
  - konfigurace pollingu změn v seznamu

- `orders/views.py`, `orders/forms.py`
  - skenování, kontrola bedny a jednotlivá měření
- `orders/services/filled_quality_cards_service.py`
  - tisk vyplněných KKK pro všechny zákazníky

[Zakázky](manual_zakazka.md) · [Kamiony](manual_kamion.md) · [Deník](manual_denik_pece.md) · [README](../README.md)
