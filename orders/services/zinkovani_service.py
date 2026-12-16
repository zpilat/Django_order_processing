from django.contrib.staticfiles import finders
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils.http import content_disposition_header
from django.utils.text import get_valid_filename
from weasyprint import CSS, HTML

from orders.choices import StavBednyChoice, UvolneniKontrolyChoice, ZinkovaniChoice
from orders.models import Bedna, KontrolaBedny, Odberatel, OdeslaniDoZinkovny, PolozkaOdeslaniDoZinkovny

from .exceptions import ServiceValidationError
from .history_service import update_queryset_with_history


ODESILATEL = {
    'nazev': 'HPM HEAT SK s.r.o.',
    'adresa': 'Naftárska 1413',
    'psc': '908 45',
    'mesto': 'Gbely',
    'stat': 'Slovensko',
    'ico': '36341029',
    'telefon': '+421 902 847 613',
}


def overit_bedny_pro_zinkovani(bedny):
    pozastavene = list(bedny.filter(pozastaveno=True).values_list('cislo_bedny', flat=True))
    if pozastavene:
        raise ServiceValidationError(f'Odeslání blokují pozastavené bedny: {", ".join(map(str, pozastavene))}.')
    if bedny.exclude(stav_bedny=StavBednyChoice.ZKONTROLOVANO).exists():
        raise ServiceValidationError('Všechny vybrané bedny musí být ve stavu ZKONTROLOVANO.')
    if bedny.exclude(zinkovat=ZinkovaniChoice.ZINKOVAT).exists():
        raise ServiceValidationError('Všechny vybrané bedny musí mít zinkování ZINKOVAT.')

    nepotvrzene = list(bedny.filter(kontrola__vyzaduje_potvrzeni=True).values_list('cislo_bedny', flat=True))
    if nepotvrzene:
        raise ServiceValidationError(
            'Před odesláním do zinkovny po změně měření uložte výstupní kontrolu. '
            f'Bedny: {", ".join(map(str, nepotvrzene))}.'
        )
    pouze_krivost = {
        f'kontrola__{field}': field == 'neshoda_krivost'
        for field in KontrolaBedny.NESHODA_FIELDS
    }
    povolene_rozhodnuti = Q(kontrola__uvolneni__in=(
        UvolneniKontrolyChoice.UVOLNENO, UvolneniKontrolyChoice.UVOLNENO_S_ODCHYLKOU,
    )) | (
        Q(kontrola__uvolneni=UvolneniKontrolyChoice.NESHODA)
        & (Q(atypicky_prubeh=True) | Q(**pouze_krivost))
    )
    neuvolnene = list(bedny.exclude(povolene_rozhodnuti).values_list('cislo_bedny', flat=True))
    if neuvolnene:
        raise ServiceValidationError(
            'Pro odeslání do zinkovny uložte Uvolněno nebo Uvolněno QS s odchylkou, '
            'případně Neshodu u atypické bedny nebo pouze s důvodem Křivost. '
            f'Bedny: {", ".join(map(str, neuvolnene))}.'
        )


def opravitelna_odeslani_do_zinkovny():
    novejsi_polozka = PolozkaOdeslaniDoZinkovny.objects.filter(bedna_id=OuterRef('bedna_id'), pk__gt=OuterRef('pk'))
    polozky_mimo_zavoz = PolozkaOdeslaniDoZinkovny.objects.filter(odeslani_id=OuterRef('pk')).filter(
        Q(bedna__isnull=True)
        | ~Q(bedna__stav_bedny=StavBednyChoice.ZKONTROLOVANO, bedna__zinkovat=ZinkovaniChoice.V_ZINKOVNE)
        | Exists(novejsi_polozka)
    )
    return OdeslaniDoZinkovny.objects.filter(~Exists(polozky_mimo_zavoz))


def _zamknout_bedny(ids):
    bedny = Bedna.objects.filter(pk__in=ids)
    zamcene = bedny.select_for_update(of=('self',)).order_by('pk')
    if set(zamcene.values_list('pk', flat=True)) != ids:
        raise ServiceValidationError('Výběr beden se změnil. Obnovte seznam a vyberte bedny znovu.')
    return bedny


def _zamknout_odeslani_pro_opravu(odeslani_id, dalsi_ids=()):
    odeslani = OdeslaniDoZinkovny.objects.select_for_update().filter(pk=odeslani_id).first()
    if odeslani is None:
        raise ServiceValidationError('Vybrané odeslání již neexistuje.')
    soucasne_ids = odeslani.polozky.exclude(bedna_id__isnull=True).values_list('bedna_id', flat=True)
    _zamknout_bedny(set(soucasne_ids).union(dalsi_ids))
    if not opravitelna_odeslani_do_zinkovny().filter(pk=odeslani.pk).exists():
        raise ServiceValidationError('Závoz lze opravit, jen pokud jsou všechny jeho bedny stále vedené V zinkovně v tomto odeslání.')
    return odeslani


def _dalsi_cislo_dl(zinkovna, datum):
    # Volající drží zámek odběratele, aby souběžná odeslání dostala vlastní čísla.
    prefix = f'{zinkovna.zkratka}-{datum.year}-'
    vydana = OdeslaniDoZinkovny.objects.filter(cislo_dl__startswith=prefix).values_list('cislo_dl', flat=True)
    koncovky = (cislo.removeprefix(prefix) for cislo in vydana)
    posledni_cislo = max((int(koncovka) for koncovka in koncovky if koncovka.isdecimal()), default=0)
    drivejsi_odeslani = OdeslaniDoZinkovny.objects.filter(odberatel=zinkovna, datum__year=datum.year).count()
    poradi = max(posledni_cislo, drivejsi_odeslani) + 1
    return f'{prefix}{poradi:04d}'


@transaction.atomic
def ulozit_odeslani_do_zinkovny(*, ids, zinkovna_id, datum, poznamka, uzivatel):
    if not ids:
        raise ServiceValidationError('Vyberte alespoň jednu bednu.')
    bedny = _zamknout_bedny(ids)
    overit_bedny_pro_zinkovani(bedny)

    zinkovna = Odberatel.objects.select_for_update().filter(pk=zinkovna_id, nabizet_pro_zinkovani=True).first()
    if zinkovna is None:
        raise ServiceValidationError('Zvolená firma už není v nabídce pro naše zinkování. Vyberte zinkovnu znovu.')

    odeslani = OdeslaniDoZinkovny.objects.create(
        cislo_dl=_dalsi_cislo_dl(zinkovna, datum), datum=datum, odberatel=zinkovna, zinkovna_nazev=zinkovna.nazev,
        zinkovna={
            field: getattr(zinkovna, field) or ''
            for field in ('adresa', 'psc', 'mesto', 'stat', 'zkratka_statu', 'kontaktni_osoba', 'telefon', 'email')
        },
        odesilatel=ODESILATEL, poznamka=poznamka, vytvoril=uzivatel,
    )
    _pridat_polozky(odeslani, bedny)
    update_queryset_with_history(
        bedny, user=uzivatel, change_reason=f'Odeslání do zinkovny, DL {odeslani.cislo_dl}.',
        zinkovat=ZinkovaniChoice.V_ZINKOVNE,
    )
    return odeslani


def _pridat_polozky(odeslani, bedny):
    PolozkaOdeslaniDoZinkovny.objects.bulk_create([
        PolozkaOdeslaniDoZinkovny(
            odeslani=odeslani, bedna=bedna, zakazka=bedna.zakazka,
            zakaznik_id=bedna.zakazka.kamion_prijem.zakaznik_id,
            cislo_bedny=bedna.cislo_bedny,
            artikl=bedna.zakazka.artikl, popis=bedna.zakazka.popis,
            prumer=bedna.zakazka.prumer, delka=bedna.zakazka.delka,
            vrstva=bedna.zakazka.vrstva or '', povrch=bedna.zakazka.povrch or '',
        )
        for bedna in bedny.select_related('zakazka__kamion_prijem').order_by('zakazka_id', 'pk')
    ])


@transaction.atomic
def pridat_bedny_k_odeslani_do_zinkovny(*, odeslani_id, ids, uzivatel):
    if not ids:
        raise ServiceValidationError('Vyberte alespoň jednu bednu.')
    odeslani = _zamknout_odeslani_pro_opravu(odeslani_id, ids)
    bedny = Bedna.objects.filter(pk__in=ids)
    overit_bedny_pro_zinkovani(bedny)
    if odeslani.polozky.filter(cislo_bedny__in=bedny.values('cislo_bedny')).exists():
        raise ServiceValidationError('Číslo některé z vybraných beden už je v tomto odeslání.')
    _pridat_polozky(odeslani, bedny)
    update_queryset_with_history(
        bedny, user=uzivatel, change_reason=f'Přidání k odeslání do zinkovny, DL {odeslani.cislo_dl}.',
        zinkovat=ZinkovaniChoice.V_ZINKOVNE,
    )
    return odeslani


@transaction.atomic
def odebrat_bedny_z_odeslani_do_zinkovny(*, odeslani_id, polozky_ids, uzivatel):
    if not polozky_ids:
        raise ServiceValidationError('Vyberte alespoň jednu bednu k odebrání.')
    odeslani = _zamknout_odeslani_pro_opravu(odeslani_id)
    polozky = odeslani.polozky.filter(pk__in=polozky_ids)
    bedny_ids = list(polozky.values_list('bedna_id', flat=True))
    if len(bedny_ids) != len(polozky_ids):
        raise ServiceValidationError('Výběr beden se změnil. Obnovte detail odeslání a vyberte bedny znovu.')
    update_queryset_with_history(
        Bedna.objects.filter(pk__in=bedny_ids), user=uzivatel,
        change_reason=f'Odebrání z odeslání do zinkovny, DL {odeslani.cislo_dl}.',
        zinkovat=ZinkovaniChoice.ZINKOVAT,
    )
    polozky.delete()
    return len(bedny_ids)


def hmotnost_vrutu_v_gramech(bedny):
    if any(bedna.hmotnost is None or not bedna.mnozstvi for bedna in bedny):
        return None
    return sum(bedna.hmotnost for bedna in bedny) * 1000 / sum(bedna.mnozstvi for bedna in bedny)


def tisk_dl_zinkovny(odeslani):
    # Údaje a součty musí vycházet ze stejného čtení i při souběžné opravě závozu.
    polozky = list(odeslani.polozky.select_related('bedna'))
    if not polozky:
        raise ServiceValidationError('Dodací list lze vytisknout, až odeslání bude obsahovat alespoň jednu bednu.')
    chybejici_bedny = [str(polozka.cislo_bedny) for polozka in polozky if polozka.bedna_id is None]
    if chybejici_bedny:
        raise ServiceValidationError(
            f'Dodací list nelze vytisknout. V evidenci chybí bedny č. {", ".join(chybejici_bedny)}.'
        )

    skupiny = {}
    for polozka in polozky:
        # Bez zdrojové zakázky nelze položku spolehlivě spojit s jinou zakázkou.
        klic = (
            polozka.zakazka_id, polozka.pk if polozka.zakazka_id is None else None,
            polozka.artikl, polozka.popis, polozka.prumer, polozka.delka,
        )
        skupiny.setdefault(klic, []).append(polozka)
    hmotnosti = [polozka.bedna.hmotnost for polozka in polozky if polozka.bedna.hmotnost is not None]
    mnozstvi = [polozka.bedna.mnozstvi for polozka in polozky if polozka.bedna.mnozstvi is not None]
    html = render_to_string('orders/dodaci_list/dodaci_list_zinkovna.html', {
        'odeslani': odeslani,
        'zakazky': [
            {'bedny': skupina, 'hmotnost_vrutu_g': hmotnost_vrutu_v_gramech([polozka.bedna for polozka in skupina])}
            for skupina in skupiny.values()
        ],
        'soucty': {
            'bedny': len(polozky), 'netto': sum(hmotnosti) if hmotnosti else None,
            'kusy': sum(mnozstvi) if mnozstvi else None,
            'zadane_hmotnosti': len(hmotnosti), 'zadana_mnozstvi': len(mnozstvi),
        },
    })
    css_path = finders.find('orders/css/pdf_shared.css')
    pdf = HTML(string=html).write_pdf(stylesheets=[CSS(filename=css_path)] if css_path else [])
    nazev_pdf = get_valid_filename(f'dodaci_list_{odeslani.cislo_dl}.pdf')
    return HttpResponse(pdf, content_type='application/pdf', headers={
        'Content-Disposition': content_disposition_header(as_attachment=False, filename=nazev_pdf),
    })
