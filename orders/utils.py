from django.contrib import messages
from django.conf import settings
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.forms.models import model_to_dict
from django.db import transaction
from django.contrib.staticfiles import finders
from django.utils import timezone
from django.utils.html import format_html

import csv
import re
from collections import Counter
from itertools import groupby
from operator import attrgetter

from .choices import (
    StavBednyChoice,
    RovnaniChoice,
    TryskaniChoice,
    ZinkovaniChoice,
    TypZarizeniChoice,
    BARVA_SKUPINY_TZ,
)
from django.db.models import Case, F, IntegerField, Prefetch, When, Value, Q
from .models import Zakazka, Bedna, SarzeKrok, SarzeKrokBedna

import pandas as pd

from weasyprint import HTML, CSS

import gc
import logging
logger = logging.getLogger('orders')

BARVY_POLOZEK_PATRA = (
    '#ffde17', '#8ecae6', '#90be6d', '#f9844a', '#cdb4db',
    '#f9c74f', '#43aa8b', '#adb5bd', '#f4978e', '#a9def9',
)

from .services.pdf_cards_service import build_cards_pdf
from .services.expedice_service import (
    expedice_beden_do_existujiciho_kamionu,
    expedice_zakazek_do_existujiciho_kamionu,
    validate_bedny_pro_expedici,
    validate_technologicke_stavy_pro_expedici,
)
from .services.exceptions import ServiceValidationError, ServiceOperationError


def truncate_with_title(text, max_len=15):
    if text is None:
        return '-'
    text = str(text)
    if not text:
        return '-'
    if len(text) <= max_len:
        return text
    short = f"{text[:max_len]}..."
    return format_html('<span title="{}">{}</span>', text, short)


def prirad_barvy_polozkam_pater(items):
    """Přiřadí stejné bedně v rámci jednoho patra vždy stejnou barvu."""
    barvy_patra = {}
    aktualni_patro = None

    for item in items:
        if item.patro != aktualni_patro:
            aktualni_patro = item.patro
            barvy_patra = {}

        # Položky mimo databázi nemají společný identifikátor, proto jsou
        # považované za samostatné položky.
        klic_bedny = ('bedna', item.bedna_id) if item.bedna_id else ('polozka', item.pk)
        if klic_bedny not in barvy_patra:
            barvy_patra[klic_bedny] = BARVY_POLOZEK_PATRA[
                len(barvy_patra) % len(BARVY_POLOZEK_PATRA)
            ]
        item.barva_patra = barvy_patra[klic_bedny]

    return items


def pohyb_bedny_v_sarzich(bedna, *razeni_kroku):
    sarze_ids = SarzeKrokBedna.objects.filter(bedna=bedna).order_by().values('krok__sarze_id')
    polozky_pater = SarzeKrokBedna.objects.select_related('bedna__zakazka').order_by('-patro', 'pk')
    kroky = (
        SarzeKrok.objects.filter(sarze_id__in=sarze_ids)
        .select_related('sarze', 'zarizeni')
        .prefetch_related(Prefetch('krok_bedny', queryset=polozky_pater, to_attr='polozky_pater'))
        .order_by(*razeni_kroku)
    )
    pohyb = {}
    for krok in kroky:
        sarze_group = pohyb.setdefault(krok.sarze_id, {'sarze': krok.sarze, 'kroky': []})
        polozky = prirad_barvy_polozkam_pater(krok.polozky_pater)
        sarze_group['kroky'].append({
            'krok': krok,
            'patra': [
                {'patro': patro, 'polozky': list(polozky_patra)}
                for patro, polozky_patra in groupby(polozky, attrgetter('patro'))
            ],
            'obsahuje_bednu': any(polozka.bedna_id == bedna.pk for polozka in polozky),
        })

    return nastav_porovnani_kroku_s_nakladanim(list(pohyb.values()))


def nastav_porovnani_kroku_s_nakladanim(sarze_groups):
    """Připraví graf nakládání a označí kroky s odlišným obsahem pater."""

    def podpis_polozky(item):
        if item.bedna_id:
            identita = ('bedna', item.bedna_id)
        else:
            # Kopie položky mimo DB má jiné PK, její věcná identita je proto
            # tvořena uloženými textovými údaji.
            identita = (
                'mimo_db',
                item.popis_mimo_db,
                item.zakaznik_mimo_db,
                item.zakazka_mimo_db,
                item.cislo_bedny_mimo_db,
            )
        return identita + (item.procent_z_patra,)

    def obsah_kroku(krok_group):
        # Pořadí položek v patře není věcný údaj. Counter zároveň zachová
        # informaci o opakovaném výskytu stejné bedny.
        return Counter(
            (patro_group['patro'], podpis_polozky(item))
            for patro_group in krok_group['patra']
            for item in patro_group['polozky']
        )

    for sarze_group in sarze_groups:
        kroky = sarze_group['kroky']
        kroky_nakladani = [
            krok_group
            for krok_group in kroky
            if (
                krok_group['krok'].zarizeni
                and krok_group['krok'].zarizeni.typ_zarizeni == TypZarizeniChoice.NAKLADANI
            )
        ]
        krok_nakladani = min(
            kroky_nakladani,
            key=lambda krok_group: (
                krok_group['krok'].poradi or 0,
                krok_group['krok'].pk,
            ),
            default=None,
        )

        sarze_group['krok_nakladani'] = krok_nakladani
        sarze_group['nakladani_patra'] = krok_nakladani['patra'] if krok_nakladani else []
        obsah_nakladani = obsah_kroku(krok_nakladani) if krok_nakladani else None

        for krok_group in kroky:
            krok_group['shodny_s_nakladanim'] = bool(
                krok_nakladani
                and obsah_kroku(krok_group) == obsah_nakladani
            )
            krok_group['zobrazit_textovy_obsah'] = not krok_group['shodny_s_nakladanim']

    return sarze_groups


def rozlozeni_rostu_pri_nakladani(sarze):
    """Vrátí obarvená patra prvního nakládání, od nejvyššího patra."""
    krok = sarze.kroky.filter(
        zarizeni__typ_zarizeni=TypZarizeniChoice.NAKLADANI,
    ).order_by('poradi', 'pk').first()
    if krok is None:
        return []

    polozky = list(
        krok.krok_bedny.select_related('bedna').order_by('-patro', 'pk')
    )
    prirad_barvy_polozkam_pater(polozky)
    patra = []
    for polozka in polozky:
        if not patra or patra[-1]['patro'] != polozka.patro:
            patra.append({'patro': polozka.patro, 'polozky': []})
        patra[-1]['polozky'].append(polozka)
    return patra


def format_cislo_bedny(bedna):
    """
    Vrátí číslo bedny s barevným zvýrazněním podle zákazníka přijmového kamionu.
    Používá se v adminu i v běžných šablonách, aby bylo barvení čísla bedny jednotné.
    """
    if bedna is None:
        return ''

    zakazka = getattr(bedna, 'zakazka', None)
    kamion_prijem = getattr(zakazka, 'kamion_prijem', None) if zakazka else None
    zakaznik = getattr(kamion_prijem, 'zakaznik', None) if kamion_prijem else None
    zkratka = getattr(zakaznik, 'zkratka', None)
    color = {
        'EUR': '#dc3545',
        'HPM': '#0059adff',
        'SPX': '#f16f3cff',
        'FIS': '#51096dff',
        'ROT': '#2a2f7f',
        'SWG': '#009900',
        'SSH': '#000000',
    }.get(zkratka)

    if color:
        return format_html(
            '<span style="background-color: {}; color: #ffffff; padding: 0 0.25rem; border-radius: 0.2rem;">{}</span>',
            color,
            bedna.cislo_bedny,
        )
    return bedna.cislo_bedny


def format_skupina_TZ(skupina_TZ):
    """
    Vrátí skupinu tepelného zpracování jako barevný štítek podle BARVA_SKUPINY_TZ.
    Používá se v adminu i v běžných šablonách.
    """
    if skupina_TZ is None:
        return '-'

    barva = BARVA_SKUPINY_TZ.get(skupina_TZ, {'text': 'black', 'pozadi': '#e0e0e0'})
    return format_html(
        '<span style="color: {}; background-color: {}; padding: 0.1rem 0.35rem; border-radius: 0.25rem; display: inline-block;">{}</span>',
        barva["text"],
        barva["pozadi"],
        skupina_TZ,
    )


def build_fake_skupina_TZ_annotation():
    """
    Vrátí SQL výraz odpovídající property Bedna.fake_skupina_TZ.
    Používá se pro jednotné řazení a zobrazení v adminu i běžných views.
    """
    return Case(
        When(
            Q(zakazka__predpis__skupina=1)
            & (Q(material__iexact='10B21') | Q(material__iexact='17B2') | Q(material__iexact='C10B21')),
            then=Value(10),
        ),
        default=F('zakazka__predpis__skupina'),
        output_field=IntegerField(),
    )


def parse_sarze_search_term(search_term):
    """Vrati cislo sarze z formatu S00025 nebo 00025; jinak None."""
    if not search_term:
        return None

    normalized = search_term.strip().upper()
    if not normalized:
        return None

    match = re.fullmatch(r'S?0*(\d+)', normalized)
    if not match:
        return None

    return int(match.group(1))


def build_postup_vyroby_cases():
    """Vrátí seznam Django ORM `When(...)` výrazů replikujících logiku property `Bedna.postup_vyroby`.

    Použití v adminu:
        from django.db.models import Case, Value, IntegerField
        qs.annotate(
            postup_vyroby_value=Case(*build_postup_vyroby_cases(), default=Value(0), output_field=IntegerField())
        )

    Udržuje jediný zdroj pravdy pro výpočet postupu (SQL ekvivalent). Po změně property aktualizovat i tuto funkci.
    """
    good_rovnat = [RovnaniChoice.ROVNA, RovnaniChoice.VYROVNANA]
    good_tryskat = [TryskaniChoice.CISTA, TryskaniChoice.OTRYSKANA]
    good_zinkovat = [ZinkovaniChoice.NEZINKOVAT, ZinkovaniChoice.UVOLNENO]
    return [
        When(stav_bedny=StavBednyChoice.NEPRIJATO, then=Value(0)),
        When(stav_bedny=StavBednyChoice.PRIJATO, then=Value(10)),
        When(stav_bedny=StavBednyChoice.K_NAVEZENI, then=Value(20)),
        When(stav_bedny=StavBednyChoice.NAVEZENO, then=Value(30)),
        When(stav_bedny=StavBednyChoice.DO_ZPRACOVANI, then=Value(40)),
        When(stav_bedny=StavBednyChoice.ZAKALENO, then=Value(50)),
        # ZKONTROLOVANO varianty (od nejužší po obecnou)
        When(stav_bedny=StavBednyChoice.ZKONTROLOVANO, rovnat__in=good_rovnat, tryskat__in=good_tryskat, zinkovat__in=good_zinkovat, then=Value(95)),
        When(stav_bedny=StavBednyChoice.ZKONTROLOVANO, rovnat__in=good_rovnat, tryskat__in=good_tryskat, then=Value(85)),
        When(stav_bedny=StavBednyChoice.ZKONTROLOVANO, rovnat__in=good_rovnat, zinkovat__in=good_zinkovat, then=Value(85)),
        When(stav_bedny=StavBednyChoice.ZKONTROLOVANO, tryskat__in=good_tryskat, zinkovat__in=good_zinkovat, then=Value(85)),
        When(stav_bedny=StavBednyChoice.ZKONTROLOVANO, tryskat__in=good_tryskat, then=Value(75)),
        When(stav_bedny=StavBednyChoice.ZKONTROLOVANO, rovnat__in=good_rovnat, then=Value(75)),
        When(stav_bedny=StavBednyChoice.ZKONTROLOVANO, zinkovat__in=good_zinkovat, then=Value(75)),
        When(stav_bedny=StavBednyChoice.ZKONTROLOVANO, then=Value(60)),
        When(stav_bedny__in=[StavBednyChoice.K_EXPEDICI, StavBednyChoice.EXPEDOVANO], then=Value(100)),
    ]


def get_verbose_name_for_column(model, field_chain):
    """
    Vrátí verbose_name (popisek) i pro zanořené (řetězené) pole včetně FK (např. 'zakazka__celozavit').
    """
    fields = field_chain.split('__')
    current_model = model
    for i, field_name in enumerate(fields):
        field = current_model._meta.get_field(field_name)
        if i == len(fields) - 1:
            return field.verbose_name.capitalize()
        current_model = field.remote_field.model
    return field_chain  # fallback

def utilita_tisk_dokumentace(modeladmin, request, queryset, html_path, filename):
    """Utilita pro tisk dokumentace s jednou šablonou na bednu."""
    return utilita_tisk_dokumentace_sablony(modeladmin, request, queryset, [html_path], filename)


def utilita_tisk_dokumentace_sablony(modeladmin, request, queryset, html_paths, filename):
    """
    Vytvoří PDF, které na každou bednu rendruje všechny dodané šablony za sebou.
    """
    try:
        return build_cards_pdf(
            bedny_qs=queryset,
            template_paths=html_paths,
            filename=filename,
            request=request,
        )
    except ServiceValidationError as exc:
        logger.warning(
            f"Uživatel {getattr(request, 'user', None)}: tisk dokumentace se nepodařil kvůli validaci: {exc}"
        )
        messages.error(request, str(exc))
        return None
    except Exception:
        logger.exception("Neočekávaná chyba při generování PDF dokumentace.")
        messages.error(request, "Došlo k chybě při generování PDF dokumentace.")
        return None

def utilita_tisk_dl_a_proforma_faktury(modeladmin, request, kamion, html_path, filename):
    """
    Tiskne dodací list, proforma fakturu a přehled zakázek pro vybraný kamion a daného zákazníka.
    """
    context = {"kamion": kamion}
    if request and hasattr(request, "user") and request.user.is_authenticated:
        user_last_name = (
            request.user.last_name
            or request.user.get_full_name()
            or request.user.get_username()
        )
        context["user_last_name"] = user_last_name
    html_string = render_to_string(html_path, context)
    stylesheets = []
    css_path = finders.find('orders/css/pdf_shared.css')
    if css_path:
        stylesheets.append(CSS(filename=css_path))
    else:
        logger.warning("Nepodařilo se najít CSS 'orders/css/pdf_shared.css' pro tisk DL/proforma faktury/přehled zakázek.")

    base_url = request.build_absolute_uri('/') if request else None
    pdf_file = HTML(string=html_string, base_url=base_url).write_pdf(stylesheets=stylesheets)
    response = HttpResponse(pdf_file, content_type="application/pdf")
    response['Content-Disposition'] = f'inline; filename="{filename}"'
    logger.info(f"Uživatel {request.user} vygeneroval PDF dokumentaci pro kamion {kamion}.")
    return response    


def format_decimal_csv(value):
    if value is None:
        return ''
    text = format(value, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text.replace('.', ',')


def sanitize_csv_cell(value):
    """Prevent spreadsheet applications from interpreting text as a formula."""
    if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')):
        return f"'{value}"
    return value


def sanitize_csv_row(row):
    return [sanitize_csv_cell(value) for value in row]


def utilita_export_beden_zinkovani_csv(bedny_qs, filename_prefix="bedny_zinkovani", sort_like_dl=False):
    order_fields = ('zakazka_id', 'id') if sort_like_dl else ('cislo_bedny',)
    rows = list(bedny_qs.select_related('zakazka').order_by(*order_fields))

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    filename = f"{filename_prefix}_{timezone.now().strftime('%Y%m%d_%H%M%S')}.csv"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.write('\ufeff')

    writer = csv.writer(response, delimiter=';', quoting=csv.QUOTE_MINIMAL)
    writer.writerow([
        'Číslo bedny',
        'Č.b. zák.',
        'FA/Bestell',
        'Popis',
        'Artikl',
        'Rozměr',        
        'Hmotnost kg',
        'Množství ks',
        'Vrstva',
        'Povrch',
    ])

    for bedna in rows:
        zakazka = getattr(bedna, 'zakazka', None)
        rozmer = f"{getattr(zakazka, 'prumer', '')} x {getattr(zakazka, 'delka', '')}" if zakazka else ''
        writer.writerow(sanitize_csv_row([
            bedna.cislo_bedny,
            getattr(bedna, 'behalter_nr', '') if zakazka else '',
            getattr(bedna, 'vyrobni_zakazka', '') if zakazka else '',
            getattr(zakazka, 'popis', '') if zakazka else '',
            getattr(zakazka, 'artikl', '') if zakazka else '',
            rozmer,
            format_decimal_csv(getattr(bedna, 'hmotnost', None)),
            getattr(bedna, 'mnozstvi', '') or '',
            getattr(zakazka, 'vrstva', '') if zakazka else '',
            getattr(zakazka, 'povrch', '') if zakazka else '',
        ]))

    logger.info(f"Vyexportováno {len(rows)} beden pro zinkování do CSV.")
    return response


def validate_bedny_pripraveny_k_expedici(modeladmin, request, bedny_qs, message=None):
    """Ověří, že bedny ve stavu K_EXPEDICI splňují podmínky pro expedici.

    Podmínky: rovnat v {ROVNA, VYROVNANA}, tryskat v {CISTA, OTRYSKANA}, zinkovat v {NEZINKOVAT, UVOLNENO};
    kontrola nesmí čekat na potvrzení měření ani mít uvolnění NESHODA.
    Vrací True/False; při porušení zapíše chybovou hlášku a zaloguje.
    """
    bedny_ke_kontrole = bedny_qs.filter(stav_bedny=StavBednyChoice.K_EXPEDICI)
    try:
        validate_bedny_pro_expedici(bedny_ke_kontrole)
    except ServiceValidationError as exc:
        modeladmin.message_user(request, str(exc), level=messages.ERROR)
        logger.warning(str(exc))
        return False
    if not bedny_ke_kontrole.exists():
        return True

    try:
        validate_technologicke_stavy_pro_expedici(bedny_ke_kontrole)
    except ServiceValidationError as exc:
        text = message or str(exc)
        try:
            modeladmin.message_user(request, text, level=messages.ERROR)
        except Exception:
            logger.error("Nelze zapsat zprávu pro uživatele při validaci beden před expedicí.")
        logger.warning("Bedny nesplňují podmínky pro expedici (rovnání/tryskání/zinkování).")
        return False

    return True

@transaction.atomic
def utilita_expedice_zakazek(modeladmin, request, queryset, kamion):
    """
    Expeduje vybrané zakázky a jejich bedny.
    - Nastaví stav beden na EXPEDOVANO.
    - Přiřadí zakázkám `kamion_vydej` na daný kamion.
    - Pokud zakázka obsahuje i bedny, které nejsou ve stavu K_EXPEDICI,
        vytvoří novou zakázku (se stejnými daty jako původní) a přesune tam pouze bedny ve stavu K_EXPEDICI.
    - Nastaví příznak `expedovano` na zakázce.

    Vrací True při úspěchu, jinak False.
    """
    try:
        expedice_zakazek_do_existujiciho_kamionu(
            zakazky_qs=queryset,
            kamion_vydej=kamion,
            actor=getattr(request, "user", None),
        )
        return True
    except ServiceValidationError as exc:
        logger.warning(f"Expedice zakázek selhala validací: {exc}")
        messages.error(request, str(exc))
        return False
    except ServiceOperationError as exc:
        logger.error(f"Expedice zakázek selhala operací: {exc}")
        messages.error(request, str(exc))
        return False
    except Exception:
        logger.exception("Neočekávaná chyba při expedici zakázek.")
        messages.error(request, "Došlo k neočekávané chybě při expedici zakázek.")
        return False
            
@transaction.atomic
def utilita_expedice_beden(modeladmin, request, bedny_qs, kamion):
    """
    Expeduje vybrané bedny do zadaného kamionu (výdej).

    - Nastaví stav beden na EXPEDOVANO.
    - Přiřadí jejich zakázkám `kamion_vydej` na daný kamion.
    - Pro bedny, které nejsou vybrány k expedici, vytvoří novou zakázku (se stejnými daty jako původní) a přesune je tam.
    - Nastaví příznak `expedovano` na původní zakázce.

    Vrací True při úspěchu, jinak False.
    """
    try:
        expedice_beden_do_existujiciho_kamionu(
            bedny_qs=bedny_qs,
            kamion_vydej=kamion,
            actor=getattr(request, "user", None),
        )
        return True
    except ServiceValidationError as exc:
        logger.warning(f"Expedice beden selhala validací: {exc}")
        messages.error(request, str(exc))
        return False
    except ServiceOperationError as exc:
        logger.error(f"Expedice beden selhala operací: {exc}")
        messages.error(request, str(exc))
        return False
    except Exception:
        logger.exception("Neočekávaná chyba při expedici beden.")
        messages.error(request, "Došlo k neočekávané chybě při expedici beden.")
        return False

def utilita_kontrola_zakazek(modeladmin, request, queryset):
    """
    Kontroluje zakázky na přítomnost beden a jejich stav.
    Pokud zakázka nemá žádné bedny nebo žádné bedny ve stavu K_EXPEDICI, zobrazí chybovou zprávu.
    Pro zákazníka s příznakem pouze_komplet mohou být expedovány pouze kompletní zakázky, které mají všechny bedny ve stavu `K_EXPEDICI`.

    Vrací True, pokud kontroly prošly, jinak False.
    """
    for zakazka in queryset:
        bedny_qs = zakazka.bedny.all()

        if not bedny_qs.exists():
            logger.warning(f"Zakázka {zakazka} nemá žádné bedny.")
            messages.error(request, f"Zakázka {zakazka} nemá žádné bedny.")
            return False

        if not bedny_qs.filter(stav_bedny=StavBednyChoice.K_EXPEDICI).exists():
            logger.warning(f"Zakázka {zakazka} nemá žádné bedny ve stavu K_EXPEDICI.")
            messages.error(request, f"Zakázka {zakazka} nemá žádné bedny ve stavu K_EXPEDICI.")
            return False
    
        if zakazka.kamion_prijem.zakaznik.pouze_komplet:
            if bedny_qs.exclude(stav_bedny=StavBednyChoice.K_EXPEDICI).exists():
                logger.warning(f"Zakázka {zakazka} pro zákazníka s příznakem 'Pouze kompletní zakázky' musí mít všechny bedny ve stavu K_EXPEDICI.")
                messages.error(request, f"Zakázka {zakazka} pro zákazníka s nastaveným příznakem 'Pouze kompletní zakázky' musí mít všechny bedny ve stavu K_EXPEDICI.")
                return False

    # Dodatečná kontrola stavu rovnání/tryskání/zinkování pro bedny určené k expedici
    bedny_k_expedici = Bedna.objects.filter(zakazka__in=queryset, stav_bedny=StavBednyChoice.K_EXPEDICI)
    if not validate_bedny_pripraveny_k_expedici(modeladmin, request, bedny_k_expedici):
        return False

    return True

def utilita_validate_excel_upload(uploaded_file):
    """
    Validuje nahraný Excel soubor pro import zakázek.
    Kontroluje, zda je soubor přítomen, má správnou příponu a není prázdný.
    Pokouší se načíst soubor pomocí pandas pro ověření, že je platný.
    Vrací seznam chybových zpráv, pokud nějaké jsou.
    """
    errors: list[str] = []

    if not uploaded_file:
        errors.append("Soubor chybí.")
        return errors

    name = uploaded_file.name.casefold()

    if not name.endswith('.xlsx'):
        errors.append("Soubor musí mít příponu .xlsx.")
        return errors

    if uploaded_file.size == 0:
        errors.append("Soubor je prázdný.")
        return errors

    max_size = settings.EXCEL_UPLOAD_MAX_SIZE
    if uploaded_file.size > max_size:
        max_size_mb = max_size / (1024 * 1024)
        errors.append(
            f"Soubor je příliš velký. Maximální povolená velikost je {max_size_mb:g} MB."
        )
        return errors

    # Volitelný lehký sanity read: při chybě uživatele pouze varujeme do logu,
    # vlastní čtení a validace obsahu proběhne v import procesu.
    try:
        pd.read_excel(uploaded_file, nrows=1, engine="openpyxl")
    except Exception:
        logger.warning("Sanity read selhal, soubor nemusí být plnohodnotné .xlsx, pokračuji a ověřím při importu.")
    finally:
        try:
            uploaded_file.seek(0)
        except Exception:
            logger.warning("Nepodařilo se vrátit ukazatel nahraného souboru na začátek.", exc_info=True)
    return errors
