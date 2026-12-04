from collections import Counter, defaultdict
from itertools import groupby
from operator import attrgetter

from django.db.models import Exists, OuterRef, Prefetch, Q
from django.utils import timezone

from ..choices import (
    STAV_BEDNY_SKLADEM, RovnaniChoice, StavBednyChoice, StavSarzeChoice,
    TryskaniChoice, TypZarizeniChoice, UvolneniKontrolyChoice, VysledekKontrolyChoice, ZinkovaniChoice,
)
from ..models import Bedna, KontrolaBedny, Pozice, Sarze, SarzeKrok, SarzeKrokBedna, Zarizeni
from .mereni_bedny_service import bedna_ma_ulozene_mereni


RADY_PRACOVIST = (
    ('PREDEHREV', 'KW_1', 'KW_2'),
    ('TRYSKAC', 'DAC_XL_2', 'KOT_XL', 'DAC_XL_1', 'DC_XL', 'TQF_XL2', 'KW_3', 'TQF_XL1'),
)
ZONY_VYROBNICH_STAVU = {
    StavBednyChoice.PRIJATO: 'prijato',
    StavBednyChoice.K_NAVEZENI: 'k_navezeni',
    StavBednyChoice.NAVEZENO: 'navezeno',
    StavBednyChoice.K_EXPEDICI: 'k_expedici',
    StavBednyChoice.DO_ZPRACOVANI: 've_zpracovani',
}
PROBIHA_ROVNANI = {RovnaniChoice.KOULENI: 'kouleni', RovnaniChoice.ROVNA_SE: 'rovna_se'}


def _zona_bedny(bedna):
    if bedna.zinkovat == ZinkovaniChoice.V_ZINKOVNE:
        return 'v_zinkovne'
    if bedna.pozastaveno:
        return 'pozastaveno'
    if bedna.stav_bedny in ZONY_VYROBNICH_STAVU:
        return ZONY_VYROBNICH_STAVU[bedna.stav_bedny]
    if bedna.rovnat in PROBIHA_ROVNANI:
        return PROBIHA_ROVNANI[bedna.rovnat]
    if bedna.stav_bedny == StavBednyChoice.ZAKALENO and bedna.kontrola_zapocata:
        return 'kontrola_probiha'
    if bedna.tryskat == TryskaniChoice.SPINAVA:
        return 'k_tryskani'

    kontrola = getattr(bedna, 'kontrola', None)
    kontrola_uvolnena = kontrola is not None and kontrola.uvolneni in (
        UvolneniKontrolyChoice.UVOLNENO, UvolneniKontrolyChoice.UVOLNENO_S_ODCHYLKOU,
    )
    if bedna.stav_bedny == StavBednyChoice.ZKONTROLOVANO and bedna.atypicky_prubeh and not kontrola_uvolnena:
        return 'atypicke'
    if bedna.neshoda_mimo_krivost:
        return 'neshoda'
    if bedna.rovnat == RovnaniChoice.KRIVA:
        return 'k_rovnani'
    if bedna.stav_bedny == StavBednyChoice.ZAKALENO:
        return 'ke_kontrole'

    if kontrola and (kontrola.vyzaduje_potvrzeni or kontrola.uvolneni == UvolneniKontrolyChoice.NESHODA):
        return 'k_doreseni'
    if bedna.atypicky_prubeh and not (
        kontrola_uvolnena and kontrola.cistota == kontrola.ulozeni == VysledekKontrolyChoice.OK
    ):
        return 'k_doreseni'
    if bedna.rovnat not in (RovnaniChoice.ROVNA, RovnaniChoice.VYROVNANA):
        return 'k_doreseni'
    if bedna.tryskat not in (TryskaniChoice.CISTA, TryskaniChoice.OTRYSKANA):
        return 'k_doreseni'
    if bedna.zinkovat == ZinkovaniChoice.ZINKOVAT:
        return 'k_zinkovani'
    if bedna.zinkovat == ZinkovaniChoice.POZINKOVANO:
        return 'pozinkovano'
    if bedna.zinkovat in (ZinkovaniChoice.NEZINKOVAT, ZinkovaniChoice.UVOLNENO):
        return 'hotovo'
    return 'k_doreseni'


def _skupiny_zakazniku(bedny, poradi):
    skupiny = defaultdict(list)
    for bedna in bedny:
        zakaznik = bedna.zakazka.kamion_prijem.zakaznik
        skupiny[zakaznik.zkratka].append(bedna)
    return [
        {'nazev': kod, 'bedny': skupiny[kod]}
        for kod in dict.fromkeys((*poradi, *sorted(skupiny)))
        if kod in skupiny
    ]


def _skupiny_pozic(bedny, kody):
    skupiny = {kod: [] for kod in kody}
    for bedna in bedny:
        kod = bedna.pozice.kod if bedna.pozice_id else 'Bez pozice'
        skupiny.setdefault(kod, []).append(bedna)
    return [{'nazev': kod, 'bedny': skupina} for kod, skupina in skupiny.items()]


def _identita_polozky(polozka):
    return (
        polozka.bedna_id, polozka.patro, polozka.procent_z_patra,
        polozka.cislo_bedny_mimo_db, polozka.popis_mimo_db,
        polozka.zakaznik_mimo_db, polozka.zakazka_mimo_db,
    )


def _aktualni_obsah_kroku(krok, novejsi_polozky):
    """Přesun kopíruje řádky. Stejný obsah patří k novějšímu kroku."""
    cetnosti = Counter()
    obsah = []
    for polozka in krok.krok_bedny.all():
        identita = _identita_polozky(polozka)
        cetnosti[identita] += 1
        if cetnosti[identita] > novejsi_polozky[identita]:
            obsah.append(polozka)
    novejsi_polozky |= cetnosti
    return obsah


def _karta_sarze(krok, polozky, rozpracovane_bedny):
    bedny = dict.fromkeys(polozka.bedna_id for polozka in polozky if polozka.bedna_id in rozpracovane_bedny)
    return {
        'krok': krok,
        'bedny': [rozpracovane_bedny[pk] for pk in bedny],
        'mimo_db': [polozka for polozka in polozky if polozka.bedna_id is None],
    }


def _zarazeni_sarzi(now, rozpracovane_bedny):
    mistni_cas = timezone.localtime(now)
    zahajeno = Q(datum__lt=mistni_cas.date()) | Q(datum=mistni_cas.date(), zacatek__lte=mistni_cas.time())
    dokoncene_kaleni = Q(zarizeni__typ_zarizeni=TypZarizeniChoice.VICEUCELOVKA) & (
        Q(datum_konce__lt=mistni_cas.date())
        | Q(datum_konce=mistni_cas.date(), konec__lte=mistni_cas.time())
    )
    expedovane_bedny = SarzeKrokBedna.objects.filter(
        krok__sarze_id=OuterRef('pk'), bedna__stav_bedny=StavBednyChoice.EXPEDOVANO,
    )
    sarze_pro_mapu = Sarze.with_typ_sarze().annotate(
        ma_expedovanou_bednu=Exists(expedovane_bedny),
    ).order_by()
    kroky = (
        SarzeKrok.objects.filter(zahajeno)
        .exclude(sarze__stav_sarze__in=(StavSarzeChoice.UKONCENA, StavSarzeChoice.ZRUSENA))
        .select_related('zarizeni')
        .annotate(dokoncene_kaleni=dokoncene_kaleni)
        .prefetch_related(
            Prefetch('sarze', queryset=sarze_pro_mapu),
            Prefetch('krok_bedny', queryset=SarzeKrokBedna.objects.order_by('patro', 'pk')),
        )
        .order_by('sarze_id', '-poradi')
    )
    nakladani = {cislo: [] for cislo in range(6, 0, -1)}
    podle_zarizeni = defaultdict(list)
    stoly = {False: [], True: []}
    bedny_v_sarzich = set()

    for _, skupina in groupby(kroky, attrgetter('sarze_id')):
        kroky_sarze = list(skupina)
        posledni = kroky_sarze[0]
        novejsi_polozky = Counter()
        otevrene = []
        for krok in kroky_sarze:
            obsah = _aktualni_obsah_kroku(krok, novejsi_polozky)
            if krok.konec is None and (obsah or krok == posledni):
                karta = _karta_sarze(krok, obsah, rozpracovane_bedny)
                otevrene.append(karta)
                cislo = krok.sarze.cislo_pracoviste
                if krok.zarizeni.typ_zarizeni == TypZarizeniChoice.NAKLADANI and cislo in nakladani:
                    nakladani[cislo].append(karta)
                else:
                    podle_zarizeni[krok.zarizeni_id].append(karta)

        if not otevrene:
            sarze = posledni.sarze
            if sarze.ma_expedovanou_bednu or sarze.typ_sarze in ('Železo', 'Prázdná'):
                continue
            karta = _karta_sarze(posledni, posledni.krok_bedny.all(), rozpracovane_bedny)
            if not karta['bedny'] and not karta['mimo_db']:
                continue
            po_kaleni = any(krok.dokoncene_kaleni for krok in kroky_sarze)
            stoly[po_kaleni].append(karta)
            otevrene = [karta]
        for karta in otevrene:
            bedny_v_sarzich.update(bedna.pk for bedna in karta['bedny'])

    pracoviste_podle_kodu = {}
    for zarizeni in Zarizeni.objects.order_by('kod_zarizeni'):
        sarze = podle_zarizeni[zarizeni.pk]
        viceucelova_pec = zarizeni.typ_zarizeni == TypZarizeniChoice.VICEUCELOVKA
        if viceucelova_pec:
            sarze.sort(
                key=lambda karta: (karta['krok'].datum, karta['krok'].zacatek, karta['krok'].pk),
                reverse=True,
            )
        pracoviste_podle_kodu[zarizeni.kod_zarizeni] = {
            'nazev': zarizeni.zkraceny_nazev_zarizeni,
            'sarze': sarze,
            'viceucelova_pec': viceucelova_pec,
        }
    rady = [
        [pracoviste_podle_kodu.pop(kod) for kod in rada if kod in pracoviste_podle_kodu]
        for rada in RADY_PRACOVIST
    ]
    return {
        'nakladani': [
            {'nazev': str(cislo), 'sarze': sarze}
            for cislo, sarze in nakladani.items()
        ],
        'rady_pracovist': rady,
        'dalsi_pracoviste': [
            pracoviste for pracoviste in pracoviste_podle_kodu.values() if pracoviste['sarze']
        ],
        'stoly_pred_kalenim': stoly[False],
        'stoly_po_kaleni': stoly[True],
    }, bedny_v_sarzich


def build_mapa_vyroby(now):
    jine_duvody = Q(neshoda_krivost=False)
    for pole in KontrolaBedny.NESHODA_FIELDS:
        if pole != 'neshoda_krivost':
            jine_duvody |= Q(**{pole: True})

    bedny = (
        Bedna.objects.filter(stav_bedny__in=STAV_BEDNY_SKLADEM)
        .select_related('pozice', 'kontrola', 'zakazka__kamion_prijem__zakaznik')
        .annotate(
            kontrola_zapocata=bedna_ma_ulozene_mereni(),
            neshoda_mimo_krivost=Exists(KontrolaBedny.objects.filter(
                jine_duvody, bedna_id=OuterRef('pk'), uvolneni=UvolneniKontrolyChoice.NESHODA,
            )),
        )
        .order_by('cislo_bedny')
    )
    zony = defaultdict(list)
    for bedna in bedny:
        zony[_zona_bedny(bedna)].append(bedna)
    rozpracovane_bedny = {bedna.pk: bedna for bedna in zony['ve_zpracovani']}
    mapa_sarzi, bedny_v_sarzich = _zarazeni_sarzi(now, rozpracovane_bedny)

    def skupiny(*nazvy_zon):
        return [{'nazev': nazev, 'bedny': zony[zona]} for zona, nazev in nazvy_zon]

    zkontrolovano = skupiny(('hotovo', 'Hotové operace'))
    for zona, nazev in (
        ('k_zinkovani', 'Čeká jen na zinkování'),
        ('pozinkovano', 'Kontrola po zinkování'),
        ('k_doreseni', 'K dořešení'),
    ):
        if zony[zona]:
            zkontrolovano.extend(skupiny((zona, nazev)))

    kontrola = skupiny(
        ('ke_kontrole', 'Zpracování – ke kontrole'),
        ('kontrola_probiha', 'Kontrola – probíhá'),
        ('neshoda', 'Neshoda – mimo křivost'),
    )
    pocet_skupin_pro_sirku_kontroly = len(kontrola) + bool(zony['pozastaveno'])
    if zony['atypicke']:
        kontrola.extend(skupiny(('atypicke', 'Atypické bedny')))
    if zony['pozastaveno']:
        kontrola.extend(skupiny(('pozastaveno', 'Pozastaveno')))

    kody_pozic = list(dict.fromkeys((*'ABCDEFGHIJ', *Pozice.objects.order_by('kod').values_list('kod', flat=True))))
    return {
        **mapa_sarzi,
        'prijem': _skupiny_zakazniku(zony['prijato'], ('SPX', 'ROT', 'SSH', 'EUR')),
        'expedice': _skupiny_zakazniku(zony['k_expedici'], ('EUR', 'ROT', 'SPX')),
        'k_navezeni': _skupiny_pozic(zony['k_navezeni'], kody_pozic),
        'navezeno': _skupiny_pozic(zony['navezeno'], kody_pozic),
        'kontrola': kontrola,
        'pocet_skupin_pro_sirku_kontroly': pocet_skupin_pro_sirku_kontroly,
        'rovnani': skupiny(
            ('rovna_se', 'Rovná se'), ('kouleni', 'Koulení'),
        ),
        'k_rovnani': zony['k_rovnani'],
        'tryskani': skupiny(('k_tryskani', 'K tryskání')),
        'zkontrolovano': zkontrolovano,
        'zinkovna': zony['v_zinkovne'],
        'bedny_bez_umisteni': [
            bedna for bedna in rozpracovane_bedny.values() if bedna.pk not in bedny_v_sarzich
        ],
    }
