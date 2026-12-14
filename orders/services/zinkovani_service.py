from itertools import groupby

from django.contrib.staticfiles import finders
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.template.loader import render_to_string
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


@transaction.atomic
def ulozit_odeslani_do_zinkovny(*, ids, zinkovna_id, datum, poznamka, uzivatel):
    zamcene = Bedna.objects.select_for_update(of=('self',)).filter(pk__in=ids).order_by('pk')
    if not ids or set(zamcene.values_list('pk', flat=True)) != ids:
        raise ServiceValidationError('Výběr beden se změnil. Obnovte seznam a vyberte bedny znovu.')
    bedny = Bedna.objects.filter(pk__in=ids)
    overit_bedny_pro_zinkovani(bedny)

    zinkovna = Odberatel.objects.select_for_update().filter(pk=zinkovna_id, nabizet_pro_zinkovani=True).first()
    if zinkovna is None:
        raise ServiceValidationError('Zvolená firma už není v nabídce pro naše zinkování. Vyberte zinkovnu znovu.')

    odeslani = OdeslaniDoZinkovny.objects.create(
        datum=datum, odberatel=zinkovna, zinkovna_nazev=zinkovna.nazev,
        zinkovna={
            field: getattr(zinkovna, field) or ''
            for field in ('adresa', 'psc', 'mesto', 'stat', 'zkratka_statu', 'kontaktni_osoba', 'telefon', 'email')
        },
        odesilatel=ODESILATEL, poznamka=poznamka, vytvoril=uzivatel,
    )
    odeslani.cislo_dl = f'ZIN-{datum.year}-{odeslani.pk:04d}'
    odeslani.save(update_fields=['cislo_dl'])

    PolozkaOdeslaniDoZinkovny.objects.bulk_create([
        PolozkaOdeslaniDoZinkovny(
            odeslani=odeslani, bedna=bedna, zakazka=bedna.zakazka,
            zakaznik_id=bedna.zakazka.kamion_prijem.zakaznik_id,
            cislo_bedny=bedna.cislo_bedny, behalter_nr=bedna.behalter_nr or '',
            vyrobni_zakazka=bedna.vyrobni_zakazka or '',
            artikl=bedna.zakazka.artikl, popis=bedna.zakazka.popis,
            prumer=bedna.zakazka.prumer, delka=bedna.zakazka.delka,
            hmotnost=bedna.hmotnost, mnozstvi=bedna.mnozstvi,
            vrstva=bedna.zakazka.vrstva or '', povrch=bedna.zakazka.povrch or '',
        )
        for bedna in bedny.select_related('zakazka__kamion_prijem').order_by('zakazka_id', 'pk')
    ])
    update_queryset_with_history(
        bedny, user=uzivatel, change_reason=f'Odeslání do zinkovny, DL {odeslani.cislo_dl}.',
        zinkovat=ZinkovaniChoice.V_ZINKOVNE,
    )
    return odeslani


def _hmotnost_vrutu_v_gramech(bedny):
    if any(bedna.hmotnost is None or not bedna.mnozstvi for bedna in bedny):
        return None
    return sum(bedna.hmotnost for bedna in bedny) * 1000 / sum(bedna.mnozstvi for bedna in bedny)


def tisk_dl_zinkovny(odeslani):
    polozky = odeslani.polozky.all()
    # Po smazání zdrojové zakázky už nelze její položky spolehlivě přiřadit ke skupině.
    skupiny = groupby(
        polozky,
        key=lambda polozka: (polozka.zakazka_id, polozka.pk if polozka.zakazka_id is None else None),
    )
    zakazky = []
    for _, skupina in skupiny:
        bedny = list(skupina)
        zakazky.append({'bedny': bedny, 'hmotnost_vrutu_g': _hmotnost_vrutu_v_gramech(bedny)})
    html = render_to_string('orders/dodaci_list/dodaci_list_zinkovna.html', {
        'odeslani': odeslani,
        'zakazky': zakazky,
        'soucty': polozky.aggregate(
            bedny=Count('pk'), netto=Sum('hmotnost'), kusy=Sum('mnozstvi'),
            zadane_hmotnosti=Count('hmotnost'), zadana_mnozstvi=Count('mnozstvi'),
        ),
    })
    css_path = finders.find('orders/css/pdf_shared.css')
    pdf = HTML(string=html).write_pdf(stylesheets=[CSS(filename=css_path)] if css_path else [])
    return HttpResponse(pdf, content_type='application/pdf', headers={
        'Content-Disposition': f'inline; filename="dodaci_list_{odeslani.cislo_dl}.pdf"',
    })
