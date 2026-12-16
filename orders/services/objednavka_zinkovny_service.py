from collections import defaultdict
from pathlib import Path

from django.contrib.staticfiles import finders
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.utils.text import get_valid_filename
from weasyprint import HTML

from orders.billing import billed_amount
from orders.models import CenaZinkovani

from .zinkovani_service import hmotnost_vrutu_v_gramech


def overit_objednavku_zinkovny(odeslani):
    polozky = list(odeslani.polozky.select_related('bedna', 'zakazka__predpis__typ_zinkovani'))
    chyby_odeslani = []
    if not polozky:
        chyby_odeslani.append('Odeslání neobsahuje žádné bedny.')
    if not odeslani.odberatel_id:
        chyby_odeslani.append('Odeslání nemá vazbu na zinkovnu v odběratelích. Sazby nelze ověřit.')

    sazby_podle_typu = defaultdict(list)
    if polozky and odeslani.odberatel_id:
        for sazba in CenaZinkovani.objects.filter(zinkovna_id=odeslani.odberatel_id).order_by():
            sazby_podle_typu[sazba.typ_zinkovani_id].append(sazba)

    ocenene = []
    chyby_polozek = []
    for polozka in polozky:
        predpis = polozka.zakazka.predpis if polozka.zakazka_id else None
        typ = predpis.typ_zinkovani if predpis else None
        chyby = []
        sazba = None
        if not predpis:
            chyby.append('Položka nemá vazbu na původní zakázku a předpis.')
        elif not typ:
            chyby.append('V předpisu chybí typ zinkování.')
        elif odeslani.odberatel_id:
            pasma = [
                pasmo for pasmo in sazby_podle_typu[typ.pk]
                if pasmo.delka_min <= polozka.delka and (pasmo.delka_max is None or polozka.delka < pasmo.delka_max)
            ]
            if not pasma:
                chyby.append('V ceníku zinkovny chybí sazba pro tento typ zinkování a délku.')
            elif len(pasma) > 1:
                chyby.append('V ceníku zinkovny se pro tuto délku překrývá více pásem.')
            else:
                sazba = pasma[0]
        bedna = polozka.bedna
        if bedna is None:
            chyby.append('Bedna v evidenci chybí. Nelze načíst netto hmotnost a počet kusů.')
        else:
            if bedna.hmotnost is None or bedna.hmotnost <= 0:
                chyby.append('Na bedně chybí kladná netto hmotnost.')
            if not bedna.mnozstvi:
                chyby.append('Na bedně chybí kladný počet kusů.')
        if chyby:
            chyby_polozek.append({'polozka': polozka, 'predpis': predpis, 'typ': typ, 'zpravy': chyby})
        elif sazba is not None:
            ocenene.append((polozka, typ, sazba.cena_za_kg))

    return ocenene, chyby_odeslani, chyby_polozek


def tisk_objednavky_zinkovny(odeslani, ocenene, uzivatel, *, dodaci_termin):
    skupiny_podle_typu = defaultdict(dict)
    for polozka, typ, sazba in ocenene:
        skupiny_podle_typu[typ].setdefault(polozka.zakazka_id, []).append((polozka, sazba))

    skupiny = []
    cislo_radku = 0
    netto_celkem = cena_celkem = 0
    for typ, zakazky in skupiny_podle_typu.items():
        radky = []
        for bedny in zakazky.values():
            for poradi_bedny, (polozka, sazba) in enumerate(bedny):
                cislo_radku += 1
                bedna = polozka.bedna
                castka = billed_amount(bedna.hmotnost, sazba)
                netto_celkem += bedna.hmotnost
                cena_celkem += castka
                radky.append({
                    'cislo': cislo_radku,
                    'oddelit_zakazku': poradi_bedny == 0 and cislo_radku > 1,
                    'polozka': polozka,
                    'hmotnost_vrutu_g': hmotnost_vrutu_v_gramech((bedna,)),
                    'sazba': sazba,
                    'castka': castka,
                })
        skupiny.append({'typ': typ, 'radky': radky})

    logo = finders.find('orders/img/hpm-heat.jpg')
    html = render_to_string('orders/objednavka_zinkovny.html', {
        'odeslani': odeslani,
        'logo_url': Path(logo).resolve().as_uri() if logo else None,
        'skupiny': skupiny,
        'netto_celkem': netto_celkem,
        'cena_celkem': cena_celkem,
        'datum': timezone.localdate(),
        'dodaci_termin': dodaci_termin,
        'vystavil': uzivatel.get_full_name() or uzivatel.get_username(),
        'email': uzivatel.email,
    })
    pdf = HTML(string=html).write_pdf()
    nazev_pdf = get_valid_filename(f'objednavka_{odeslani.cislo_dl}.pdf')
    return HttpResponse(pdf, content_type='application/pdf', headers={
        'Content-Disposition': content_disposition_header(as_attachment=False, filename=nazev_pdf),
    })
