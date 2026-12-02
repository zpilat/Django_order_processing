from django.contrib import admin, messages
from django.contrib.admin import helpers
from django.shortcuts import redirect
from django.http import HttpResponse, HttpResponseRedirect
from django.template.loader import render_to_string
from django.shortcuts import render
from django.db import transaction, IntegrityError, DataError
from django.utils import timezone
from django.utils.text import get_valid_filename, slugify
from django import forms
from django.forms import formset_factory
from django.template.response import TemplateResponse
from django.utils.translation import gettext_lazy as _
from django.core.exceptions import PermissionDenied, ValidationError
from django.conf import settings
from django.contrib.staticfiles import finders
from django.db.models import F, Q, Max

import csv
import datetime
import uuid
from decimal import Decimal, ROUND_HALF_UP
from weasyprint import HTML
from weasyprint import CSS

from .models import Zakazka, Bedna, Kamion, Zakaznik, Pozice, PoziceZakazkaOrder, Rozpracovanost, Cena, Zarizeni, Sarze, SarzeKrok, SarzeKrokBedna, KontrolaBedny
from .utils import (
    utilita_tisk_dokumentace,
    utilita_tisk_dokumentace_sablony,
    utilita_expedice_zakazek,
    utilita_expedice_beden,
    utilita_kontrola_zakazek,
    utilita_tisk_dl_a_proforma_faktury,
    utilita_export_beden_zinkovani_csv,
    sanitize_csv_row,
    validate_bedny_pripraveny_k_expedici,
)
from .services.pdf_cards_service import resolve_customer_templates
from .services.filled_quality_cards_service import build_filled_quality_cards_pdf, build_filled_quality_cards_zip
from .services.spx_certificate_service import build_spx_certificate_rows
from .services.expedice_service import (
    expedice_beden_do_noveho_kamionu,
    expedice_zakazek_do_noveho_kamionu,
    validate_bedny_pro_expedici,
)
from .services.exceptions import ServiceValidationError
from .services.omega_export_service import build_omega_delivery_note
from .billing import (
    is_operation_billable, summarize_operation,
    validate_proforma_pricing,
)
from .services.sarze_print_service import (
    build_tisk_pruvodky_vruty_response,
    get_tisk_pruvodky_vruty_krok,
)
from .services.chemistry_import_service import (
    ChemistryImportError,
    apply_chemistry_import,
    build_chemistry_import_preview,
)
from .services.vanta_probe_service import probe_vanta_exports
from .services.history_service import history_transitions_to_qs, update_queryset_with_history
from .services.atypicky_prubeh_service import prevest_na_atypicky_prubeh
from .services.pozice_beden_service import get_bedny_podle_pozice
from django.urls import reverse
from .forms import VyberKamionVydejForm, OdberatelForm, KNavezeniForm, NavezenoForm, SarzeKrokActionInitForm
from .choices import (
    KamionChoice,
    StavBednyChoice,
    RovnaniChoice,
    TryskaniChoice,
    TypZarizeniChoice,
    ZinkovaniChoice,
    UvolneniKontrolyChoice,
    PrioritaChoice,
    StavSarzeChoice,
    STAV_BEDNY_SKLADEM,
    STAV_BEDNY_ROZPRACOVANOST,
)

import logging
logger = logging.getLogger('orders')

def _get_changelist_url(modeladmin):
    opts = modeladmin.model._meta
    return reverse(f'admin:{opts.app_label}_{opts.model_name}_changelist')


@admin.action(description='Zaplánovat šarži do výroby', permissions=('change',))
def oznacit_sarze_jako_zaplanovane_action(modeladmin, request, queryset):
    vytvorene_sarze = list(queryset.filter(stav_sarze=StavSarzeChoice.VYTVORENA))
    skipped_count = queryset.count() - len(vytvorene_sarze)

    for sarze in vytvorene_sarze:
        sarze.stav_sarze = StavSarzeChoice.ZAPLANOVANA
        sarze.save(update_fields=['stav_sarze'])

    if vytvorene_sarze:
        modeladmin.message_user(
            request,
            f"Zaplánováno: {len(vytvorene_sarze)} šarží.",
            level=messages.SUCCESS,
        )

    if skipped_count:
        modeladmin.message_user(
            request,
            f"Přeskočeno: {skipped_count} šarží nebylo ve stavu Vytvořená.",
            level=messages.WARNING,
        )

    if not vytvorene_sarze and not skipped_count:
        modeladmin.message_user(request, "Nebyla vybrána žádná šarže.", level=messages.WARNING)


def _build_sarzekrokbedna_preview_rows(source_rows):
    preview_rows = []
    for row in source_rows:
        bedna_value = None
        if row.bedna:
            bedna_value = row.bedna.cislo_bedny if row.bedna.cislo_bedny is not None else row.bedna.pk
        if bedna_value is None:
            bedna_value = row.cislo_bedny_mimo_db or '--------'

        preview_rows.append(
            {
                'bedna': bedna_value,
                'patro': row.patro,
                'procent_z_patra': row.procent_z_patra,
                'popis': row.popis_mimo_db,
                'zakaznik': row.zakaznik_mimo_db,
                'zakazka': row.zakazka_mimo_db,
            }
        )
    return preview_rows


def _render_sarzekrok_action_init_form(
    modeladmin,
    request,
    queryset,
    form,
    action_name,
    source_krok,
    source_rows,
    action_token=None,
):
    source_row_preview = _build_sarzekrokbedna_preview_rows(source_rows)
    # Predikce pořadí dle nejvyšší hodnoty kroku šarže v dané šarži + 1
    predicted_poradi = (SarzeKrok.objects.filter(sarze=source_krok.sarze).aggregate(max_poradi=Max('poradi'))['max_poradi'] or 0) + 1
    context = {
        **modeladmin.admin_site.each_context(request),
        'title': 'Založení nového kroku šarže',
        'opts': modeladmin.model._meta,
        'media': modeladmin.media + form.media,
        'form': form,
        'queryset': queryset,
        'source_krok': source_krok,
        'source_row_preview': source_row_preview,
        'source_row_count': len(source_row_preview),
        'predicted_poradi': predicted_poradi,
        'action_token': action_token or uuid.uuid4().hex,
        'action_name': action_name,
        'action_checkbox_name': admin.helpers.ACTION_CHECKBOX_NAME,
        'cancel_url': _get_changelist_url(modeladmin),
    }
    return TemplateResponse(request, 'admin/orders/sarzekrok/action_init_form.html', context)


def _create_sarzekrok_and_copy_rows(
    source_krok,
    source_rows,
    *,
    datum,
    zarizeni,
    zacatek,
    datum_konce,
    konec,
    operator,
    program,
    alarm,
    poznamka,
    action_token=None,
):
    try:
        with transaction.atomic():
            target_krok = SarzeKrok.objects.create(
                sarze=source_krok.sarze,
                action_token=action_token,
                datum=datum,
                zarizeni=zarizeni,
                zacatek=zacatek,
                datum_konce=datum_konce,
                konec=konec,
                operator=operator,
                program=program,
                alarm=alarm,
                poznamka=poznamka,
            )

            copied_count = 0
            for row in source_rows:
                SarzeKrokBedna.objects.create(
                    krok=target_krok,
                    bedna=row.bedna,
                    patro=row.patro,
                    procent_z_patra=row.procent_z_patra,
                    popis_mimo_db=row.popis_mimo_db,
                    zakaznik_mimo_db=row.zakaznik_mimo_db,
                    zakazka_mimo_db=row.zakazka_mimo_db,
                    cislo_bedny_mimo_db=row.cislo_bedny_mimo_db,
                )
                copied_count += 1
    except IntegrityError:
        if action_token:
            target_krok = SarzeKrok.objects.filter(action_token=action_token).first()
            if target_krok:
                return target_krok, target_krok.krok_bedny.count(), False
        raise

    return target_krok, copied_count, True


def _safe_filename(label: str, fallback: str = "soubor") -> str:
    """Vytvoří bezpečný název souboru bez lomítek a speciálních znaků."""
    if not label:
        return fallback
    safe = slugify(label, allow_unicode=False)
    return safe or fallback


def _abort_if_paused_bedny(modeladmin, request, queryset, action_label):
    """Vrátí True, pokud výběr obsahuje pozastavené bedny a vypíše chybovou hlášku.

    Pozn.: queryset může být již oříznut (slice) a pak nelze volat .filter().
    V takovém případě spadne do Python fallbacku.
    """
    try:
        paused_count = queryset.filter(pozastaveno=True).count()
    except TypeError:
        paused_count = sum(1 for obj in queryset if getattr(obj, 'pozastaveno', False))
    if paused_count:
        logger.info(
            f"Uživatel {request.user} se pokusil provést akci '{action_label}', ale výběr obsahuje {paused_count} pozastavených beden."
        )
        message = _(
            f"Akci \"{action_label}\" nelze provést, protože výběr obsahuje {paused_count} pozastavených beden."
        )
        modeladmin.message_user(request, message, level=messages.ERROR)
        return True
    return False

def _abort_if_zakazky_maji_pozastavene_bedny(modeladmin, request, queryset, action_label):
    """Vrátí True, pokud vybrané zakázky obsahují pozastavené bedny."""
    paused_qs = Bedna.objects.filter(zakazka__in=queryset, pozastaveno=True)
    if paused_qs.exists():
        paused_count = paused_qs.count()
        zakazka_count = paused_qs.values("zakazka_id").distinct().count()
        logger.info(
            f"Uživatel {request.user} se pokusil provést akci '{action_label}', ale vybrané zakázky obsahují {paused_count} pozastavených beden ve {zakazka_count} zakázkách."
        )
        message = _(f"Akci \"{action_label}\" nelze provést, protože vybrané zakázky obsahují {paused_count} pozastavených beden (celkem {zakazka_count} zakázek).")
        modeladmin.message_user(request, message, level=messages.ERROR)
        return True
    return False

def _abort_if_kamiony_maji_pozastavene_bedny(modeladmin, request, queryset, action_label):
    """Vrátí True, pokud vybrané kamiony obsahují zakázky s pozastavenými bednami."""
    paused_qs = Bedna.objects.filter(zakazka__kamion_prijem__in=queryset, pozastaveno=True)
    if paused_qs.exists():
        paused_count = paused_qs.count()
        kamion_count = paused_qs.values("zakazka__kamion_prijem_id").distinct().count()
        logger.info(
            f"Uživatel {request.user} se pokusil provést akci '{action_label}', ale vybrané kamiony obsahují {paused_count} pozastavených beden ve {kamion_count} kamionech."
        )
        message = _(f"Akci \"{action_label}\" nelze provést, protože vybrané kamiony obsahují {paused_count} pozastavených beden (celkem {kamion_count} kamionů).")
        modeladmin.message_user(request, message, level=messages.ERROR)
        return True
    return False


def _validate_proforma_pricing(kamion):
    """Společná kontrola skutečně účtovaných operací, cen a hmotností proformy."""
    return validate_proforma_pricing(kamion)

def _format_decimal(value):
    """Vrátí číslo s desetinnou čárkou; prázdný řetězec pro None."""
    if value is None:
        return ''
    try:
        decimal_value = Decimal(value)
    except Exception:
        logger.warning("Nepodařilo se převést hodnotu na Decimal ve _format_decimal.", exc_info=True)
        return str(value)
    text = format(decimal_value, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text.replace('.', ',')

def _resolve_user_name(user):
    if not user or not getattr(user, 'is_authenticated', False):
        return ''
    full_name = user.get_full_name()
    if full_name:
        return full_name
    if user.last_name:
        return user.last_name
    return user.get_username()

def _format_rozmer(zakazka):
    prumer = _format_decimal(getattr(zakazka, 'prumer', None))
    delka = _format_decimal(getattr(zakazka, 'delka', None))
    if prumer and delka:
        return f"{prumer} x {delka}"
    return prumer or delka or ''

def _abort_if_bedna_has_not_hmotnost_zakazka_predpis(modeladmin, request, queryset, action_label):
    """Vrátí True, pokud výběr obsahuje bednu bez hmotnosti, zakázky, předpisu nebo název předpisu má hodnotu 'Neznámý předpis'."""
    missing_qs = queryset.filter(
        Q(hmotnost__isnull=True) | Q(hmotnost__lte=0) | Q(zakazka__isnull=True) | Q(zakazka__predpis__isnull=True) | Q(zakazka__predpis__nazev='Neznámý předpis')
        )
    if missing_qs.exists():
        count = missing_qs.count()

        detail_items = []
        max_detail_items = 20
        for bedna in missing_qs.select_related('zakazka__predpis')[:max_detail_items]:
            reasons = []
            if bedna.hmotnost is None or bedna.hmotnost <= 0:
                reasons.append('neplatná hmotnost')

            zakazka = getattr(bedna, 'zakazka', None)
            if zakazka is None:
                reasons.append('chybí zakázka')
            else:
                predpis = getattr(zakazka, 'predpis', None)
                if predpis is None:
                    reasons.append('chybí předpis')
                elif getattr(predpis, 'nazev', None) == 'Neznámý předpis':
                    reasons.append('neplatný předpis (Neznámý předpis)')

            if reasons:
                detail_items.append(f"{bedna.cislo_bedny}: {', '.join(reasons)}")

        detail_text = '; '.join(detail_items)
        remaining = count - len(detail_items)
        if remaining > 0:
            detail_text = f"{detail_text}; ... a dalších {remaining} beden" if detail_text else f"... a dalších {remaining} beden"

        logger.info(
            f"Uživatel {request.user} se pokusil provést akci '{action_label}', ale výběr obsahuje {count} nevalidních beden. Detaily: {detail_text}"
        )
        message = _(
            f"Akci \"{action_label}\" nelze provést, protože výběr obsahuje {count} beden bez zadané hmotnosti, zakázky nebo předpisu. "
            f"Detaily: {detail_text}."
        )
        modeladmin.message_user(request, message, level=messages.ERROR)
        return True
    return False

# Akce pro deník:

@admin.action(description='Přesunout šarži do dalšího kroku z vybraných beden')
def vytvorit_dalsi_krok_sarze_action(modeladmin, request, queryset):
    source_rows = list(queryset.select_related('krok', 'krok__sarze', 'bedna'))
    if not source_rows:
        modeladmin.message_user(request, 'Nebyl vybrán žádný záznam.', level=messages.WARNING)
        return None

    source_krok_ids = {row.krok_id for row in source_rows if row.krok_id}
    if len(source_krok_ids) != 1:
        modeladmin.message_user(
            request,
            'Vyberte záznamy pouze z jednoho kroku šarže.',
            level=messages.ERROR,
        )
        return None

    source_krok = source_rows[0].krok
    if not source_krok or not source_krok.sarze_id:
        modeladmin.message_user(request, 'Zdrojový krok šarže není validní.', level=messages.ERROR)
        return None
    if not source_krok.konec:
        modeladmin.message_user(
            request,
            'Původní krok šarže nemá vyplněný konec, nezapomeňte jej vyplnit.',
            level=messages.WARNING,
        )

    if 'apply' not in request.POST:
        initial = {'datum': timezone.localdate()}
        form = SarzeKrokActionInitForm(initial=initial, sarze=source_krok.sarze)
        return _render_sarzekrok_action_init_form(
            modeladmin,
            request,
            queryset,
            form,
            'vytvorit_dalsi_krok_sarze_action',
            source_krok,
            source_rows,
        )

    action_token = request.POST.get('_sarzekrok_action_token') or uuid.uuid4().hex
    form = SarzeKrokActionInitForm(request.POST, sarze=source_krok.sarze)
    if not form.is_valid():
        return _render_sarzekrok_action_init_form(
            modeladmin,
            request,
            queryset,
            form,
            'vytvorit_dalsi_krok_sarze_action',
            source_krok,
            source_rows,
            action_token,
        )

    target_krok, copied_count, created = _create_sarzekrok_and_copy_rows(
        source_krok,
        source_rows,
        datum=form.cleaned_data['datum'],
        zarizeni=form.cleaned_data['zarizeni'],
        zacatek=form.cleaned_data['zacatek'],
        datum_konce=form.cleaned_data['datum_konce'],
        konec=form.cleaned_data['konec'],
        operator=form.cleaned_data['operator'],
        program=form.cleaned_data['program'],
        alarm=form.cleaned_data['alarm'],
        poznamka=form.cleaned_data['poznamka'],
        action_token=action_token,
    )

    if created:
        modeladmin.message_user(
            request,
            f'Vytvořen nový krok šarže {target_krok} a zkopírováno {copied_count} řádků deníku.',
            level=messages.SUCCESS,
        )
    else:
        modeladmin.message_user(
            request,
            f'Opakované odeslání stejné akce bylo ignorováno. Používá se již vytvořený krok šarže {target_krok}.',
            level=messages.WARNING,
        )
    return HttpResponseRedirect(_get_changelist_url(modeladmin))

# Akce pro kroky šarže:

@admin.action(description='Přesunout šarži do dalšího kroku')
def vytvorit_novy_krok_z_kroku_sarze_action(modeladmin, request, queryset):
    source_kroky = list(queryset.select_related('sarze', 'zarizeni'))
    if len(source_kroky) != 1:
        modeladmin.message_user(
            request,
            'Vyberte právě jeden krok šarže.',
            level=messages.ERROR,
        )
        return None

    source_krok = source_kroky[0]
    if not source_krok.konec:
        modeladmin.message_user(
            request,
            'Původní krok šarže nemá vyplněný konec, nezapomeňte jej vyplnit.',
            level=messages.WARNING,
        )

    source_rows = list(
        SarzeKrokBedna.objects.filter(krok=source_krok).select_related('bedna').order_by('pk')
    )

    if 'apply' not in request.POST:
        initial = {'datum': timezone.localdate()}
        form = SarzeKrokActionInitForm(initial=initial, sarze=source_krok.sarze)
        return _render_sarzekrok_action_init_form(
            modeladmin,
            request,
            queryset,
            form,
            'vytvorit_novy_krok_z_kroku_sarze_action',
            source_krok,
            source_rows,
        )

    action_token = request.POST.get('_sarzekrok_action_token') or uuid.uuid4().hex
    form = SarzeKrokActionInitForm(request.POST, sarze=source_krok.sarze)
    if not form.is_valid():
        return _render_sarzekrok_action_init_form(
            modeladmin,
            request,
            queryset,
            form,
            'vytvorit_novy_krok_z_kroku_sarze_action',
            source_krok,
            source_rows,
            action_token,
        )

    target_krok, copied_count, created = _create_sarzekrok_and_copy_rows(
        source_krok,
        source_rows,
        datum=form.cleaned_data['datum'],
        zarizeni=form.cleaned_data['zarizeni'],
        zacatek=form.cleaned_data['zacatek'],
        datum_konce=form.cleaned_data['datum_konce'],
        konec=form.cleaned_data['konec'],
        operator=form.cleaned_data['operator'],
        program=form.cleaned_data['program'],
        alarm=form.cleaned_data['alarm'],
        poznamka=form.cleaned_data['poznamka'],
        action_token=action_token,
    )

    if created:
        modeladmin.message_user(
            request,
            f'Vytvořen nový krok šarže {target_krok} a zkopírováno {copied_count} řádků deníku.',
            level=messages.SUCCESS,
        )
    else:
        modeladmin.message_user(
            request,
            f'Opakované odeslání stejné akce bylo ignorováno. Používá se již vytvořený krok šarže {target_krok}.',
            level=messages.WARNING,
        )
    return HttpResponseRedirect(_get_changelist_url(modeladmin))


@admin.action(description='Vytisknout průvodku šarže pro vruty')
def tisk_pruvodky_vruty_sarze_action(modeladmin, request, queryset):
    """
    Vytiskne průvodku vrutů pro první krok vybrané šarže.
    První krok musí být Nakládání a musí obsahovat alespoň jednu skutečnou bednu.
    """
    if queryset.count() != 1:
        modeladmin.message_user(
            request,
            'Vyberte prosím právě jednu šarži.',
            level=messages.ERROR,
        )
        return None

    sarze = queryset.first()
    krok, error_message = get_tisk_pruvodky_vruty_krok(sarze)
    if error_message:
        modeladmin.message_user(
            request,
            error_message,
            level=messages.ERROR,
        )
        return None

    filename = f"sarze_{sarze.pk}_pruvodka_vruty.pdf"
    response = build_tisk_pruvodky_vruty_response(request, krok, filename)
    logger.info(
        f"Uživatel {request.user} tiskne průvodku vrutů pro šarži {sarze} "
        f"a první krok {krok.pk} z adminu."
    )
    return response


# Akce pro bedny:

@admin.action(
    description="Export vybraných beden do CSV pro kontrolu chemie",
    permissions=('filter_chemistry_bedna',),
)
def export_chemie_beden_action(modeladmin, request, queryset):
    """Exportuje základní údaje vybraných beden pro kontrolu chemie."""
    if not queryset.exists():
        return None

    queryset = queryset.select_related('zakazka').order_by('cislo_bedny')

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    filename = f"bedny_chemie_{timezone.now().strftime('%Y%m%d')}.csv"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.write('\ufeff')
    writer = csv.writer(response, delimiter=';', quoting=csv.QUOTE_MINIMAL)
    writer.writerow(['Číslo bedny', 'Rozměr', 'Název', 'Materiál', 'Šarže materiálu'])

    for bedna in queryset:
        zakazka = getattr(bedna, 'zakazka', None)
        prumer = _format_decimal(getattr(zakazka, 'prumer', None)) if zakazka else ''
        delka = getattr(zakazka, 'delka', None) if zakazka else None
        try:
            delka = str(int(delka)) if delka is not None else ''
        except (TypeError, ValueError, ArithmeticError):
            logger.warning(
                f"Nepodařilo se naformátovat délku pro chemický export bedny {getattr(bedna, 'pk', None)}.",
                exc_info=True,
            )
            delka = ''
        rozmer = f'{prumer} x {delka}' if prumer and delka else ''

        writer.writerow(sanitize_csv_row([
            getattr(bedna, 'cislo_bedny', '') or '',
            rozmer,
            (getattr(zakazka, 'popis', '') or '') if zakazka else '',
            getattr(bedna, 'material', '') or '',
            getattr(bedna, 'sarze', '') or '',
        ]))

    logger.info(
        f"Uživatel {getattr(request, 'user', None)} vyexportoval {queryset.count()} beden pro kontrolu chemie do CSV.",
    )
    return response


@admin.action(description="Export vybraných beden do CSV pro zákazníka")
def export_bedny_to_csv_customer_action(modeladmin, request, queryset):
    """
    Exportuje aktuálně vyfiltrované bedny do CSV pro informování zákazníka.
    Rozlišuje se, zda se jedná o seznam beden, které se rovnají - filtr rovnani=="k_vyrovnani"
    nebo pro schválení beden před exportem - filtr stav_bedny==StavBednyChoice.K_EXPEDICI.

    Podmínky:
    - Všechny bedny musí patřit jednomu zákazníkovi (podle zakazka__kamion_prijem__zakaznik).
    - Pro schválení před expedicí exportuje tyto sloupce: Artikel-Nr., Behälter-Nr., Abmessung (prumer x delka),
      Kopf (typ_hlavy), Bezeichnung (zkraceny popis), HPM-Nr. (číslo bedny) a kg (hmotnost).
    - Pro zákazníka EUR mimo rovnání přidá na začátek Vorgang+ (zakazka.prubeh) a za
      Artikel-Nr. sloupce Materialcharge (sarze) a Fertigungsauftrags-Nr. (vyrobni_zakazka).
    - Pro rovnání exportuje stejné sloupce a navíc Stand (rovnat), Priorität (priorita) 
      a Datum (datum změny rovnat na ROVNA_SE + 7 dní).
    - Pro zákazníka ROT jsou přeloženy názvy sloupců do italštiny.
    - Při aktivním chemickém pohledu (chemie=1 a oprávnění orders.filter_chemistry_bedna)
      připojí ve všech variantách za kg sloupce Ca [%], P [%] a Zn [%]. Hodnoty z polí
      obsah_ca, obsah_p a obsah_zn mají desetinnou čárku; chybějící měření zůstávají prázdná.
    """
    if not queryset.exists():
        return None

    zakaznik_count = queryset.values('zakazka__kamion_prijem__zakaznik').distinct().count()
    if zakaznik_count != 1:
        logger.info(
            f"Uživatel {request.user} se pokusil exportovat bedny pro schválení, ale výběr obsahuje bedny od {zakaznik_count} zákazníků."
        )
        modeladmin.message_user(request, "Pro export musí být vybrány bedny pouze od jednoho zákazníka.", level=messages.ERROR)
        return None
    
    zakaznik_zkratka = queryset.values_list('zakazka__kamion_prijem__zakaznik__zkratka', flat=True).first()

    queryset = queryset.select_related(
        'zakazka',
        'zakazka__kamion_prijem',
    ).order_by('cislo_bedny')

    is_rovnani_export = request.GET.get('rovnani', '') == 'k_vyrovnani'
    is_chemistry_export = modeladmin._is_chemistry_view(request)
    filename_suffix = 'rovnani' if is_rovnani_export else 'expedice'

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    filename = f"bedny_zakaznik_{zakaznik_zkratka}_{filename_suffix}_{timezone.now().strftime('%Y%m%d')}.csv"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.write('\ufeff')
    writer = csv.writer(response, delimiter=';', quoting=csv.QUOTE_MINIMAL)

    if is_rovnani_export:
        if zakaznik_zkratka == 'ROT':
            header = [
                'Batch', 'Nr. Cass', 'Dimensione', '', 'Descrizione', 'Stato', 'Priorità', 'Data di completamento', 'HPM-Nr.', 'kg'
            ]
        elif zakaznik_zkratka == 'SPX':
            header = [
                'Artikel-Nr.', 'Charge', 'Belegnummer', 'Behälter-Nr.', 'Abmessung', 'Kopf', 'Bezeichnung', 'Stand', 'Priorität', 'Fertigstellungsdatum', 'HPM-Nr.', 'kg'
            ]
        else:
            header = [
                'Artikel-Nr.', 'Behälter-Nr.', 'Abmessung', 'Kopf', 'Bezeichnung', 'Stand', 'Priorität', 'Fertigstellungsdatum', 'HPM-Nr.', 'kg'
            ]
    else:
        if zakaznik_zkratka == 'ROT':
            header = ['Batch', 'Nr. Cass', 'Dimensione', '', 'Descrizione', 'HPM-Nr.', 'kg']
        elif zakaznik_zkratka == 'SPX':
            header = ['Artikel-Nr.', 'Charge', 'Belegnummer', 'Behälter-Nr.', 'Abmessung', 'Kopf', 'Bezeichnung', 'HPM-Nr.', 'kg']
        elif zakaznik_zkratka == 'EUR':
            header = ['Vorgang+', 'Artikel-Nr.', 'Materialcharge', 'Fertigungsauftrags-Nr.', 'Behälter-Nr.', 'Abmessung', 'Kopf', 'Bezeichnung', 'HPM-Nr.', 'kg']
        else:
            header = ['Artikel-Nr.', 'Behälter-Nr.', 'Abmessung', 'Kopf', 'Bezeichnung', 'HPM-Nr.', 'kg']

    if is_chemistry_export:
        header.extend(['Ca [%]', 'P [%]', 'Zn [%]'])
    writer.writerow(header)

    stav_rovnani_map = {
        RovnaniChoice.KRIVA: 'Krumm',
        RovnaniChoice.KOULENI: 'Geplant fürs Richten',
        RovnaniChoice.ROVNA_SE: 'Richten',
    }
    doba_vyrovnani_bedny_dni = 7

    rovna_se_transition_dates = {}
    if is_rovnani_export:
        transition_rows = (
            history_transitions_to_qs(
                model=Bedna,
                field_name='rovnat',
                target_value=RovnaniChoice.ROVNA_SE,
            )
            .filter(id__in=queryset.filter(rovnat=RovnaniChoice.ROVNA_SE).values('id'))
            .order_by('id', '-history_date', '-history_id')
            .values_list('id', 'history_date')
        )
        for bedna_id, history_date in transition_rows:
            rovna_se_transition_dates.setdefault(bedna_id, history_date)

    for bedna in queryset:
        zakazka = getattr(bedna, 'zakazka', None)
        behalter_nr = getattr(bedna, 'behalter_nr', '') if bedna else ''
        artikl = getattr(zakazka, 'artikl', '') if zakazka else ''
        prumer = _format_decimal(getattr(zakazka, 'prumer', None)) if zakazka else ''
        delka = _format_decimal(getattr(zakazka, 'delka', None)) if zakazka else ''
        abm = f"{prumer} x {delka}" if prumer and delka else ''
        typ_hlavy = getattr(zakazka, 'typ_hlavy', '') if zakazka else ''
        zkraceny_popis = getattr(zakazka, 'zkraceny_popis', '') if zakazka else ''
        cislo_bedny = getattr(bedna, 'cislo_bedny', '') if bedna else ''
        sarze = (getattr(bedna, 'sarze', '') or '') if bedna else ''
        vyrobni_zakazka = getattr(bedna, 'vyrobni_zakazka', '') if bedna else ''
        hmotnost = _format_decimal(getattr(bedna, 'hmotnost', None)) if bedna else ''

        if is_rovnani_export:
            stav_rovnani = stav_rovnani_map.get(bedna.rovnat, '')
            priorita = bedna.zakazka.priorita if bedna.zakazka.priorita in [PrioritaChoice.VYSOKA, PrioritaChoice.STREDNI] else ''
            datum_vyrovnani = ''
            if bedna.rovnat == RovnaniChoice.ROVNA_SE:
                datum_zmeny_na_rovna_se = rovna_se_transition_dates.get(bedna.pk)
                if datum_zmeny_na_rovna_se:
                    datum_vyrovnani_date = (datum_zmeny_na_rovna_se + datetime.timedelta(days=doba_vyrovnani_bedny_dni)).date()
                    if datum_vyrovnani_date <= timezone.now().date():
                        datum_vyrovnani_date = timezone.now().date() + datetime.timedelta(days=1)
                    datum_vyrovnani = datum_vyrovnani_date.strftime('%d.%m.%Y')

        if zakaznik_zkratka == "SPX":
            row = [artikl, sarze, vyrobni_zakazka, behalter_nr, abm, typ_hlavy, zkraceny_popis]
        elif zakaznik_zkratka == 'EUR' and not is_rovnani_export:
            prubeh = (getattr(zakazka, 'prubeh', '') or '') if zakazka else ''
            row = [prubeh, artikl, sarze, vyrobni_zakazka, behalter_nr, abm, typ_hlavy, zkraceny_popis]
        else:
            row = [artikl, behalter_nr, abm, typ_hlavy, zkraceny_popis]
        if is_rovnani_export:
            row.extend([stav_rovnani, priorita, datum_vyrovnani])
        row.extend([cislo_bedny, hmotnost])
        if is_chemistry_export:
            row.extend([
                _format_decimal(bedna.obsah_ca),
                _format_decimal(bedna.obsah_p),
                _format_decimal(bedna.obsah_zn),
            ])

        writer.writerow(sanitize_csv_row(row))

    logger.info(
        f"Uživatel {getattr(request, 'user', None)} vyexportoval {queryset.count()} beden pro schválení zákazníkem do CSV.",
    )
    return response


@admin.action(description="Export vybraných beden do CSV pro vložení do DL")
def export_bedny_dl_action(modeladmin, request, queryset):
    """
    Export pro DL na export Eurotec nebo pro DL na zinkování: validuje stav K_EXPEDICI / EXPEDOVANO a jednoho zákazníka.
    Sloupce: Vorgang+, Artikel-Nr., Materialcharge, ∑, Gewicht, Abmess., Kopf, Bezeichnung,
    Oberfläche, Beschicht., Behälter-Nr., Sonder Zusatzinfo, Lief., Fertigungsauftrags Nr., Reinheit, 
    pro stav K_EXPEDICI navíc HPM-Nr.
    """
    if not queryset.exists():
        return None

    zakaznici = queryset.values('zakazka__kamion_prijem__zakaznik__zkratka').distinct()
    if zakaznici.count() != 1:
        modeladmin.message_user(request, "Export je možný pouze pro bedny jednoho zákazníka.", level=messages.ERROR)
        return None
    zakaznik_zkratka = zakaznici.first().get('zakazka__kamion_prijem__zakaznik__zkratka')

    if queryset.exclude(stav_bedny__in=[StavBednyChoice.K_EXPEDICI, StavBednyChoice.EXPEDOVANO]).exists():
        modeladmin.message_user(request, "Všechny vybrané bedny musí být ve stavu K_EXPEDICI nebo EXPEDOVANO.", level=messages.ERROR)
        return None

    queryset = queryset.select_related(
        'zakazka',
        'zakazka__typ_hlavy',
        'zakazka__kamion_prijem__zakaznik',
    ).order_by('zakazka_id', 'id')

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    filename = f"bedny_{zakaznik_zkratka}_dl_{timezone.now().strftime('%Y%m%d_%H%M%S')}.csv"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.write('\ufeff')
    writer = csv.writer(response, delimiter=';', quoting=csv.QUOTE_MINIMAL)

    row = [
        'Vorgang+', 'Artikel-Nr.', 'Materialcharge', '∑', 'Gewicht', 'Abmess.', 'Kopf', 'Bezeichnung',
        'Oberfläche', 'Beschicht.', 'Behälter-Nr.', 'Sonder Zusatzinfo', 'Lief.', 'Fertigungsauftrags Nr.', 'Reinheit'
    ]
    if request.GET.get('stav_bedny', '') == StavBednyChoice.K_EXPEDICI:
        row.append('HPM-Nr.')
    writer.writerow(row)
    for bedna in queryset:
        zak = getattr(bedna, 'zakazka', None)
        prumer = _format_decimal(getattr(zak, 'prumer', None)) if zak else ''
        delka = _format_decimal(getattr(zak, 'delka', None)) if zak else ''
        if prumer and delka:
            abm = f"{prumer} x {delka}"
        elif prumer:
            abm = prumer
        elif delka:
            abm = delka
        else:
            abm = ''

        row = [
            getattr(zak, 'prubeh', '') if zak else '',
            getattr(zak, 'artikl', '') if zak else '',
            getattr(bedna, 'sarze', '') or '',
            '',
            _format_decimal(getattr(bedna, 'hmotnost', None)),
            abm,
            str(getattr(zak, 'typ_hlavy', '') or ''),
            getattr(zak, 'popis', '') if zak else '',
            getattr(zak, 'povrch', '') if zak else '',
            getattr(zak, 'vrstva', '') if zak else '',
            getattr(bedna, 'behalter_nr', '') or '',
            getattr(bedna, 'dodatecne_info', '') or '',
            getattr(bedna, 'dodavatel_materialu', '') or '',
            getattr(bedna, 'vyrobni_zakazka', '') or '',
            'sandgestrahlt' if getattr(bedna, 'tryskat', None) == TryskaniChoice.OTRYSKANA else '--',
        ]
        if request.GET.get('stav_bedny', '') == StavBednyChoice.K_EXPEDICI:
            row.append(getattr(bedna, 'cislo_bedny', '') or '')
        writer.writerow(sanitize_csv_row(row))

    logger.info(
        f"Uživatel {getattr(request, 'user', None)} exportoval {queryset.count()} beden {zakaznik_zkratka} do CSV pro DL.",
    )
    return response

@admin.action(description="Vytisknout karty bedny")
def tisk_karet_beden_action(modeladmin, request, queryset):
    """
    Vytvoří PDF s kartou bedny pro označené bedny.
    Bedny musí být od jednoho zákazníka.
    Bedny musí mít zadanou hmotnost, zakázku a předpis.
    """
    if queryset.values('zakazka__kamion_prijem__zakaznik').distinct().count() != 1:
        logger.error(f"Uživatel {request.user} se pokusil tisknout karty beden, ale vybral bedny od více zákazníků.")
        modeladmin.message_user(request, "Pro tisk karet beden musí být vybrány bedny od jednoho zákazníka.", level=messages.ERROR)
        return None
    
    if _abort_if_bedna_has_not_hmotnost_zakazka_predpis(modeladmin, request, queryset, "tisk karet beden"):
        return None

    zakaznik_zkratka = queryset.first().zakazka.kamion_prijem.zakaznik.zkratka
    if zakaznik_zkratka:
        try:
            template_paths, filename = resolve_customer_templates(
                zakaznik_zkratka=zakaznik_zkratka,
                mode="bedna",
            )
            html_path = template_paths[0]
        except ServiceValidationError as exc:
            modeladmin.message_user(request, str(exc), level=messages.ERROR)
            return None
        response = utilita_tisk_dokumentace(modeladmin, request, queryset, html_path, filename)
        logger.info(f"Uživatel {request.user} tiskne karty beden pro {queryset.count()} vybraných beden.")
        return response
    else:
        logger.error(f"Bedna {queryset.first()} nemá přiřazeného zákazníka nebo zákazník nemá zkratku.")
        modeladmin.message_user(request, "Bedna nemá přiřazeného zákazníka nebo zákazník nemá zkratku.", level=messages.ERROR)
        return None

@admin.action(description="Vytisknout KKK")
def tisk_karet_kontroly_kvality_action(modeladmin, request, queryset):
    """
    Vytvoří PDF s kartou kontroly kvality pro označené bedny.
    Bedny musít být od jednoho zákazníka.
    Bedny musí mít zadanou hmotnost, zakázku a předpis.
    """
    if queryset.values('zakazka__kamion_prijem__zakaznik').distinct().count() != 1:
        logger.error(f"Uživatel {request.user} se pokusil tisknout karty beden, ale vybral bedny od více zákazníků.")
        modeladmin.message_user(request, "Pro tisk karet beden musí být vybrány bedny od jednoho zákazníka.", level=messages.ERROR)
        return None
    
    if _abort_if_bedna_has_not_hmotnost_zakazka_predpis(modeladmin, request, queryset, "tisk karet kontroly kvality"):
        return None

    zakaznik_zkratka = queryset.first().zakazka.kamion_prijem.zakaznik.zkratka
    if zakaznik_zkratka:
        try:
            template_paths, filename = resolve_customer_templates(
                zakaznik_zkratka=zakaznik_zkratka,
                mode="kkk",
            )
            html_path = template_paths[0]
        except ServiceValidationError as exc:
            modeladmin.message_user(request, str(exc), level=messages.ERROR)
            return None
        response = utilita_tisk_dokumentace(modeladmin, request, queryset, html_path, filename)
        logger.info(f"Uživatel {request.user} tiskne karty kontroly kvality pro {queryset.count()} vybraných beden.")
        return response        
    else:
        logger.error(f"Bedna {queryset.first()} nemá přiřazeného zákazníka nebo zákazník nemá zkratku.")
        modeladmin.message_user(request, "Bedna nemá přiřazeného zákazníka nebo zákazník nemá zkratku.", level=messages.ERROR)
        return None


def _tisk_vyplnenych_karet_kontroly(modeladmin, request, bedny, *, zip_filename=None):
    if not bedny.exists():
        modeladmin.message_user(request, 'Ve výběru nejsou žádné bedny k tisku.', level=messages.ERROR)
        return None
    if _abort_if_bedna_has_not_hmotnost_zakazka_predpis(modeladmin, request, bedny, 'tisk vyplněných karet kontroly kvality'):
        return None
    try:
        if zip_filename:
            response = build_filled_quality_cards_zip(bedny, request, filename=zip_filename)
        else:
            response = build_filled_quality_cards_pdf(bedny, request)
    except ServiceValidationError as exc:
        modeladmin.message_user(request, str(exc), level=messages.ERROR)
        return None
    except Exception:
        logger.exception('Chyba při tisku vyplněných karet kontroly kvality.')
        modeladmin.message_user(request, 'Došlo k chybě při generování vyplněných karet kontroly kvality.', level=messages.ERROR)
        return None
    logger.info(f'Uživatel {request.user} tiskne vyplněné karty kontroly kvality pro {bedny.count()} beden.')
    return response


@admin.action(description='Vytisknout vyplněné KKK', permissions=('view',))
def tisk_vyplnenych_karet_kontroly_kvality_action(modeladmin, request, queryset):
    return _tisk_vyplnenych_karet_kontroly(modeladmin, request, queryset)


@admin.action(description='Vytisknout vyplněné KKK z vybraných zakázek', permissions=('view',))
def tisk_vyplnenych_karet_kontroly_kvality_zakazek_action(modeladmin, request, queryset):
    bedny = Bedna.objects.filter(zakazka__in=queryset)
    return _tisk_vyplnenych_karet_kontroly(modeladmin, request, bedny)


@admin.action(description='Vytisknout vyplněné KKK z vybraného kamionu výdej', permissions=('view',))
def tisk_vyplnenych_karet_kontroly_kvality_kamionu_vydej_action(modeladmin, request, queryset):
    if queryset.count() != 1:
        modeladmin.message_user(request, 'Vyberte pouze jeden kamion.', level=messages.ERROR)
        return None
    kamion = queryset.select_related('zakaznik').first()
    if kamion.prijem_vydej != KamionChoice.VYDEJ:
        modeladmin.message_user(request, 'Tisk vyplněných karet je možný pouze pro kamiony výdej.', level=messages.ERROR)
        return None
    bedny = Bedna.objects.filter(zakazka__kamion_vydej__in=queryset)
    if not bedny.exists():
        modeladmin.message_user(request, 'V označeném kamionu nejsou žádné bedny.', level=messages.ERROR)
        return None
    bedny_s_kontrolou = bedny.filter(kontrola__isnull=False)
    if not bedny_s_kontrolou.exists():
        modeladmin.message_user(request, 'V označeném kamionu nemá žádná bedna uloženou kontrolu kvality.', level=messages.ERROR)
        return None
    missing_controls = bedny.filter(kontrola__isnull=True)
    missing_count = missing_controls.count()
    if missing_count and request.POST.get('print_available') != '1':
        numbers = ', '.join(map(str, missing_controls.order_by('cislo_bedny').values_list('cislo_bedny', flat=True)[:20]))
        if missing_count > 20:
            numbers += ', …'
        context = {
            **modeladmin.admin_site.each_context(request),
            'title': 'Tisk vyplněných karet kontroly kvality',
            'opts': modeladmin.model._meta,
            'kamion': kamion,
            'po_zakazkach': kamion.zakaznik.vyplnene_kkk_po_zakazkach,
            'warning': f'Nevytištěny bedny bez uložené kontroly kvality ({missing_count}): {numbers}.',
            'available_count': bedny_s_kontrolou.count(),
            'action': 'tisk_vyplnenych_karet_kontroly_kvality_kamionu_vydej_action',
            'return_url': request.get_full_path(),
        }
        return TemplateResponse(request, 'admin/orders/kamion/filled_quality_cards_print.html', context)
    zip_filename = None
    if kamion.zakaznik.vyplnene_kkk_po_zakazkach:
        delivery_note = (kamion.cislo_dl or '').strip() or str(kamion.pk)
        zip_filename = get_valid_filename(f'KKK_kamion_{delivery_note}.zip')
    return _tisk_vyplnenych_karet_kontroly(modeladmin, request, bedny_s_kontrolou, zip_filename=zip_filename)


@admin.action(description="Vytisknout karty bedny + KKK")
def tisk_karet_bedny_a_kontroly_action(modeladmin, request, queryset):
    """
    Vytvoří PDF, kde má každá bedna svoji kartu a navazující kartu kontroly kvality.
    Bedny musít být od jednoho zákazníka.
    Bedny musí mít zadanou hmotnost, zakázku a předpis.
    """
    if queryset.values('zakazka__kamion_prijem__zakaznik').distinct().count() != 1:
        logger.error(
            f"Uživatel {getattr(request, 'user', None)} se pokusil tisknout kombinované karty beden, ale vybral bedny od více zákazníků."
        )
        modeladmin.message_user(
            request,
            "Pro tisk kombinovaných karet musí být vybrány bedny od jednoho zákazníka.",
            level=messages.ERROR,
        )
        return None
    
    if _abort_if_bedna_has_not_hmotnost_zakazka_predpis(modeladmin, request, queryset, "tisk kombinovaných karet"):
        return None

    first_bedna = queryset.first()
    if not first_bedna or not first_bedna.zakazka or not first_bedna.zakazka.kamion_prijem:
        logger.error("Tisk kombinovaných karet selhal: chybí zakázka nebo kamion příjem u vybrané bedny.")
        modeladmin.message_user(request, "Bedna nemá kompletní vazby pro tisk.", level=messages.ERROR)
        return None

    zakaznik = first_bedna.zakazka.kamion_prijem.zakaznik
    zakaznik_zkratka = getattr(zakaznik, 'zkratka', None)
    if zakaznik_zkratka:
        try:
            html_paths, filename = resolve_customer_templates(
                zakaznik_zkratka=zakaznik_zkratka,
                mode="kombi",
            )
        except ServiceValidationError as exc:
            modeladmin.message_user(request, str(exc), level=messages.ERROR)
            return None
        response = utilita_tisk_dokumentace_sablony(modeladmin, request, queryset, html_paths, filename)
        if response:
            logger.info(
                f"Uživatel {getattr(request, 'user', None)} tiskne kombinované karty bedny+KKK pro {queryset.count()} vybraných beden."
            )
        return response

    logger.error(f"Bedna {first_bedna} nemá přiřazeného zákazníka nebo zákazník nemá zkratku.")
    modeladmin.message_user(
        request,
        "Bedna nemá přiřazeného zákazníka nebo zákazník nemá zkratku.",
        level=messages.ERROR,
    )
    return None

@admin.action(description="Přijmout vybrané bedny na sklad", permissions=('change',))
def prijmout_bedny_action(modeladmin, request, queryset):
    """
    Přijme vybrané bedny (NEPRIJATO -> PRIJATO) v režimu ČÁSTEČNÉHO ÚSPĚCHU.

    - Každá bedna je validována a ukládána samostatně.
    - Chybné bedny se přeskočí a zobrazí se pro ně chybové zprávy.
    - Úspěšné se přepnou do stavu PRIJATO ihned (bez globálního rollbacku).
    - Bedny, které nejsou ve stavu NEPRIJATO, jsou hlášeny jako chyba a ponechány beze změny.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Přijmout vybrané bedny na sklad"):
        return None

    success = 0
    failures = 0

    # Pro deterministiku pořadí (stabilita logů) seřadíme podle PK
    for bedna in queryset.order_by('pk'):
        if bedna.stav_bedny != StavBednyChoice.NEPRIJATO:
            modeladmin.message_user(
                request,
                f"Bedna {bedna} není ve stavu NEPRIJATO.",
                level=messages.ERROR,
            )
            failures += 1
            continue

        original_state = bedna.stav_bedny
        bedna.stav_bedny = StavBednyChoice.PRIJATO
        try:
            bedna.full_clean()
            bedna.save()
            success += 1
        except ValidationError as e:
            bedna.stav_bedny = original_state
            for msg in e.messages:
                modeladmin.message_user(
                    request,
                    f"Bedna {bedna}: {msg}",
                    level=messages.ERROR,
                )
            failures += 1
        except (IntegrityError, DataError) as e:
            bedna.stav_bedny = original_state
            modeladmin.message_user(
                request,
                f"Bedna {bedna}: {e}",
                level=messages.ERROR,
            )
            failures += 1
        except Exception as e:  # Neočekávané
            bedna.stav_bedny = original_state
            logger.exception(f"Neočekávaná chyba při přijímání bedny {bedna}")
            modeladmin.message_user(
                request,
                f"Bedna {bedna}: Neočekávaná chyba: {e}",
                level=messages.ERROR,
            )
            failures += 1

    if success:
        modeladmin.message_user(
            request,
            f"Přijato na sklad: {success} beden.",
            level=messages.SUCCESS,
        )

    if failures and success:
        modeladmin.message_user(
            request,
            f"Nepřijato: {failures} beden – viz chybové zprávy výše.",
            level=messages.WARNING,
        )
        logger.info(f"Uživatel {request.user} přijal na sklad {success} beden (částečný režim), {failures} mělo chybu.")
    elif failures and not success:
        modeladmin.message_user(
            request,
            "Žádná bedna nebyla přijata (všechny měly chybu).",
            level=messages.ERROR,
        )
        logger.info(f"Uživatel {request.user} se pokusil přijmout bedny na sklad, ale žádná nebyla přijata (všechny měly chybu).")

    return None

def _render_oznacit_k_navezeni(modeladmin, request, queryset, formset):
    """
    Interní funkce vykreslení mezikroku akce (formset s volbou pozic).
    """
    action = request.POST.get("action") or request.GET.get("action") or "oznacit_k_navezeni_action"
    kody_pozic = Pozice.objects.order_by('kod').values_list('kod', flat=True)
    context = {
        **modeladmin.admin_site.each_context(request),
        "title": "Zvol pozice pro vybrané bedny",
        "queryset": queryset,
        "formset": formset,
        "bedny_podle_pozice": get_bedny_podle_pozice(kody_pozic, zahrnout_k_navezeni=True),
        "opts": modeladmin.model._meta,
        "action_name": action,
        "action_checkbox_name": admin.helpers.ACTION_CHECKBOX_NAME,
    }
    return TemplateResponse(request, "admin/bedna/oznacit_k_navezeni.html", context)    

def _render_oznacit_prijato_navezeno(modeladmin, request, queryset, formset):
    """Zobrazení potvrzovací obrazovky pro navezení beden."""
    action = request.POST.get("action") or request.GET.get("action") or "oznacit_prijato_navezeno_action"
    pozice = Pozice.objects.all().order_by('kod')
    context = {
        **modeladmin.admin_site.each_context(request),
        "title": "Potvrďte navezení vybraných beden",
        "queryset": queryset,
        "formset": formset,
        "vsechny_pozice": pozice,
        "opts": modeladmin.model._meta,
        "action_name": action,
        "action_checkbox_name": admin.helpers.ACTION_CHECKBOX_NAME,
    }
    return TemplateResponse(request, "admin/bedna/oznacit_navezeno.html", context)

@admin.action(description="Změna stavu bedny na K_NAVEZENI", permissions=('change',))
def oznacit_k_navezeni_action(modeladmin, request, queryset):
    """
    Změní stav vybraných beden na K_NAVEZENI a přidá k bedně zvolenou pozici.
    Zkontroluje zda nejsou v querysetu pozastavené bedny a zda jsou všechny ve stavu PRIJATO.
    Pokud nejsou podmínky splněny, akce se přeruší s chybovou hláškou.
    1) GET: zobrazí formset s výběrem pozice pro každou vybranou bednu.
    2) POST (apply): ověření shody výběru a řádků formuláře, poté pod zámkem
       opakované ověření PRIJATO a pozastavení. Chyba odmítne celý výběr.
       Překročení kapacity zůstává pouze upozorněním.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu bedny na K_NAVEZENÍ"):
        return None


    bedny_errors = [bedna for bedna in queryset if bedna.stav_bedny != StavBednyChoice.PRIJATO]
    if bedny_errors:
        logger.info(
            f"Uživatel {request.user} se pokusil změnit stav na K_NAVEZENÍ, ale následující bedny nejsou v PRIJATO: {', '.join(str(b) for b in bedny_errors)}"
        )
        for bedna in bedny_errors:
            modeladmin.message_user(
                request,
                f"Bedna {bedna} není ve stavu PRIJATO, nelze změnit na K NAVEZENÍ.",
                level=messages.ERROR,
            )
        return None

    KNavezeniFormSet = formset_factory(KNavezeniForm, extra=0)

    if request.method == "POST" and ("apply" in request.POST or "apply_open_dashboard" in request.POST):
        redirect_requested = "apply_open_dashboard" in request.POST
        try:
            select_ids = {int(pk) for pk in request.POST.getlist(admin.helpers.ACTION_CHECKBOX_NAME)}
        except (TypeError, ValueError):
            messages.error(request, 'Neplatný výběr beden. Obnovte seznam a vyberte bedny znovu.')
            return None
        if not select_ids or select_ids != set(queryset.values_list('pk', flat=True)):
            messages.error(request, 'Výběr beden se změnil. Obnovte seznam a vyberte bedny znovu.')
            return None
        qs = queryset
        if _abort_if_paused_bedny(modeladmin, request, qs, "Změna stavu bedny na K_NAVEZENÍ"):
            return None

        note_map = {
            (order.pozice_id, order.zakazka_id): order.poznamka_k_navezeni
            for order in PoziceZakazkaOrder.objects.filter(
                pozice_id__in=qs.values_list('pozice_id', flat=True),
                zakazka_id__in=qs.values_list('zakazka_id', flat=True),
            )
        }
        initial = [
            {
                "bedna_id": bedna.pk,
                "cislo": bedna.cislo_bedny,
                "prumer": bedna.zakazka.prumer,
                "delka": bedna.zakazka.delka,
                "hmotnost": bedna.hmotnost,
                "zakazka_id": bedna.zakazka.pk,
                "artikl": bedna.zakazka.artikl,
                "typ_hlavy": bedna.zakazka.typ_hlavy,
                "popis": bedna.zakazka.popis,
                "poznamka_k_navezeni": note_map.get((bedna.pozice_id, bedna.zakazka_id)),
                "pozice": bedna.pozice
            } for bedna in qs
        ]
        formset = KNavezeniFormSet(data=request.POST, initial=initial, prefix="ozn")

        # Pokud formset není validní, znovu se vykreslí s hodnotami
        if not formset.is_valid():           
            messages.error(request, "Formulář není validní.")
            return _render_oznacit_k_navezeni(modeladmin, request, qs, formset)

        formularove_ids = [form.cleaned_data['bedna_id'] for form in formset.forms]
        if set(formularove_ids) != select_ids or len(formularove_ids) != len(select_ids):
            messages.error(request, 'Řádky formuláře neodpovídají vybraným bednám. Obnovte seznam a výběr.')
            return None

        # Pokud není uvedena pozice u první bedny, znovu se vykreslí s hodnotami a chybou
        aktualni_pozice = formset.forms[0].cleaned_data.get("pozice")
        if not aktualni_pozice:
            messages.error(request, "Je potřeba vybrat alespoň první pozici.")
            return _render_oznacit_k_navezeni(modeladmin, request, qs, formset)

        # Předpočítáme aktuální obsazenost/kapacity pro varování
        kapacita = {}
        obsazenost = {}
        for p in Pozice.objects.all():
            kapacita[p.pk] = p.kapacita
            obsazenost[p.pk] = p.bedny.count()

        uspesne = 0
        prekrocena_kapacita = 0

        with transaction.atomic():
            locked_qs = Bedna.objects.select_for_update().filter(pk__in=select_ids).order_by('pk')
            bedny_map = {
                b.pk: b for b in locked_qs
            }
            if set(bedny_map) != select_ids or set(queryset.values_list('pk', flat=True)) != select_ids:
                messages.error(request, 'Výběr beden se změnil. Obnovte seznam a vyberte bedny znovu.')
                return None
            if _abort_if_paused_bedny(modeladmin, request, locked_qs, 'Změna stavu bedny na K_NAVEZENÍ'):
                return None
            if any(bedna.stav_bedny != StavBednyChoice.PRIJATO for bedna in bedny_map.values()):
                messages.error(request, 'Některé vybrané bedny už nejsou ve stavu Přijato. Obnovte seznam a výběr.')
                return None
            pair_note_map = {}

            for form in formset.forms:
                bedna_id = form.cleaned_data["bedna_id"]
                poznamka_k_navezeni = form.cleaned_data["poznamka_k_navezeni"]
                pozice = form.cleaned_data["pozice"] #co zadal uživatel na tomto řádku

                # pokud uživatel zadal na řádku pozici, stane se aktuální pozicí, jinak se použije poslední zadaná pozice
                if pozice:
                    aktualni_pozice = pozice
                else:
                    pozice = aktualni_pozice               

                bedna = bedny_map[bedna_id]

                pid = pozice.pk
                # Pokud by přiřazení přesáhlo kapacitu, jen poznačíme pro warning
                if obsazenost[pid] + 1 > kapacita[pid]:
                    prekrocena_kapacita += 1

                # Přesun + změna stavu (bez ohledu na kapacitu)
                bedna.pozice = pozice
                bedna.stav_bedny = StavBednyChoice.K_NAVEZENI
                bedna._history_user = request.user
                bedna._change_reason = 'Příprava k navezení.'
                bedna.save()
                pair_key = (pozice.pk, bedna.zakazka_id)
                note_value = (poznamka_k_navezeni or None)
                if pair_key not in pair_note_map:
                    pair_note_map[pair_key] = note_value
                elif note_value is not None:
                    pair_note_map[pair_key] = note_value

                obsazenost[pid] += 1
                uspesne += 1

            for (pozice_id, zakazka_id), note in pair_note_map.items():
                existing = (
                    PoziceZakazkaOrder.objects
                    .select_for_update()
                    .filter(pozice_id=pozice_id, zakazka_id=zakazka_id)
                    .first()
                )
                if existing:
                    if existing.poznamka_k_navezeni != note:
                        existing.poznamka_k_navezeni = note
                        existing.save(update_fields=['poznamka_k_navezeni'])
                    continue

                # Soubeh: dve transakce mohou soucasne chtit zalozit stejny zaznam
                # nebo stejne poradi v pozici. Pri kolizi proto retry.
                max_attempts = 5
                for attempt in range(max_attempts):
                    last_poradi = (
                        PoziceZakazkaOrder.objects
                        .select_for_update()
                        .filter(pozice_id=pozice_id)
                        .order_by('-poradi')
                        .values_list('poradi', flat=True)
                        .first()
                        or 0
                    )
                    try:
                        PoziceZakazkaOrder.objects.create(
                            pozice_id=pozice_id,
                            zakazka_id=zakazka_id,
                            poradi=last_poradi + 1,
                            poznamka_k_navezeni=note,
                        )
                        break
                    except IntegrityError:
                        existing_retry = (
                            PoziceZakazkaOrder.objects
                            .select_for_update()
                            .filter(pozice_id=pozice_id, zakazka_id=zakazka_id)
                            .first()
                        )
                        if existing_retry:
                            if existing_retry.poznamka_k_navezeni != note:
                                existing_retry.poznamka_k_navezeni = note
                                existing_retry.save(update_fields=['poznamka_k_navezeni'])
                            break
                        if attempt == max_attempts - 1:
                            raise

        if uspesne:
            messages.success(request, f"Připraveno k navezení: {uspesne} beden.")
        if prekrocena_kapacita:
            messages.warning(
                request,
                f"U {prekrocena_kapacita} beden byla překročena kapacita cílové pozice, přesto byly přiřazeny."
            )

        if redirect_requested:
            return redirect("dashboard_bedny_k_navezeni")
        return None

    # GET – předvyplň formset
    note_map = {
        (order.pozice_id, order.zakazka_id): order.poznamka_k_navezeni
        for order in PoziceZakazkaOrder.objects.filter(
            pozice_id__in=queryset.values_list('pozice_id', flat=True),
            zakazka_id__in=queryset.values_list('zakazka_id', flat=True),
        )
    }
    initial = [
        {
            "bedna_id": bedna.pk,
            "cislo": bedna.cislo_bedny,
            "prumer": bedna.zakazka.prumer,
            "delka": bedna.zakazka.delka,
            "hmotnost": bedna.hmotnost,
            "artikl": bedna.zakazka.artikl,
            "zakazka_id": bedna.zakazka.pk,
            "typ_hlavy": bedna.zakazka.typ_hlavy,
            "popis": bedna.zakazka.popis,
            "poznamka_k_navezeni": note_map.get((bedna.pozice_id, bedna.zakazka_id)),
            "pozice": bedna.pozice
        } for bedna in queryset
    ]
    formset = KNavezeniFormSet(initial=initial, prefix="ozn")
    return _render_oznacit_k_navezeni(modeladmin, request, queryset, formset)       

@admin.action(description="Změna stavu bedny na NAVEZENO", permissions=('change',))
def oznacit_navezeno_action(modeladmin, request, queryset):
    """
    Změní stav vybraných beden z K_NAVEZENI na NAVEZENO.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu bedny na NAVEZENO"):
        return None

    # kontrola, zda jsou všechny bedny v querysetu ve stavu K_NAVEZENI
    if queryset.exclude(stav_bedny=StavBednyChoice.K_NAVEZENI).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav na NAVEZENO, ale některé bedny nejsou ve stavu K NAVEZENÍ.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu K NAVEZENÍ.", level=messages.ERROR)
        return None

    with transaction.atomic():
        for bedna in queryset:
            if bedna.stav_bedny == StavBednyChoice.K_NAVEZENI:
                bedna.stav_bedny = StavBednyChoice.NAVEZENO
                bedna.save()

    modeladmin.message_user(request, f"Navezeno: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} změnil stav na NAVEZENO u {queryset.count()} beden.")
    return None

@admin.action(description="Navezení beden (PŘIJATO, K_NAVEZENÍ -> NAVEZENO)")
def oznacit_prijato_navezeno_action(modeladmin, request, queryset):
    """
    Potvrdí navezení beden a přepne stav PŘIJATO/K_NAVEZENÍ na NAVEZENO.

    Akce vyžaduje oprávnění `mark_bedna_navezeno` (nebo obecné `change_bedna`).
    Nejprve ověří, že žádná bedna není pozastavená a že všechny mají povolený vstupní stav.
    V potvrzovacím formuláři se pořadí beden drží podle uživatelského výběru:
    první řádek musí mít ručně zadanou pozici, tu pak akce doplní do dalších
    prázdných řádků. Celý přechod probíhá v transakci a jednotlivé bedny jsou
    uzamčeny pomocí `select_for_update`.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Navezení beden (PŘIJATO, K_NAVEZENÍ -> NAVEZENO)"):
        return None

    # kontrola, zda jsou všechny bedny v querysetu ve stavu PŘIJATO nebo K_NAVEZENI
    if queryset.exclude(stav_bedny__in=[StavBednyChoice.PRIJATO, StavBednyChoice.K_NAVEZENI]).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav na NAVEZENO, ale některé bedny nejsou ve stavu PŘIJATO nebo K_NAVEZENÍ.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu PŘIJATO nebo K_NAVEZENÍ.", level=messages.ERROR)
        return None
    
    NavezenoFormSet = formset_factory(NavezenoForm, extra=0)

    if request.method == "POST" and "apply" in request.POST:
        select_ids = request.POST.getlist(admin.helpers.ACTION_CHECKBOX_NAME)
        qs = Bedna.objects.filter(pk__in=select_ids)
        if _abort_if_paused_bedny(modeladmin, request, qs, "Navezení beden (PŘIJATO, K_NAVEZENÍ -> NAVEZENO)"):
            return None
        
        initial = [
            {
                "bedna_id": bedna.pk,
                "cislo": bedna.cislo_bedny,
                "pozice": bedna.pozice
            } for bedna in qs
        ]
        formset = NavezenoFormSet(data=request.POST, initial=initial, prefix="ozn")

        # Pokud formset není validní, znovu se vykreslí s hodnotami
        if not formset.is_valid():
            messages.error(request, "Formulář není validní.")
            return _render_oznacit_prijato_navezeno(modeladmin, request, qs, formset)

        # Pokud není uvedena pozice u první bedny, znovu se vykreslí s hodnotami a chybou
        aktualni_pozice = formset.forms[0].cleaned_data.get("pozice")
        if not aktualni_pozice:
            messages.error(request, "Je potřeba vybrat alespoň první pozici.")
            return _render_oznacit_prijato_navezeno(modeladmin, request, qs, formset)

        vybrane_ids = [f.cleaned_data["bedna_id"] for f in formset.forms]
        formularova_data = []
        for form in formset.forms:
            bedna_id = form.cleaned_data["bedna_id"]
            pozice = form.cleaned_data.get("pozice")
            if pozice:
                aktualni_pozice = pozice
            else:
                pozice = aktualni_pozice

            formularova_data.append((bedna_id, pozice))

        uspesne = 0

        with transaction.atomic():
            locked_qs = Bedna.objects.select_for_update().filter(pk__in=vybrane_ids)
            if _abort_if_paused_bedny(modeladmin, request, locked_qs, "Navezení beden (PŘIJATO, K_NAVEZENÍ -> NAVEZENO)"):
                return None

            if locked_qs.exclude(stav_bedny__in=[StavBednyChoice.PRIJATO, StavBednyChoice.K_NAVEZENI]).exists():
                logger.info(
                    f"Uživatel {request.user} se pokusil změnit stav na NAVEZENO, ale některé bedny už nejsou ve stavu PŘIJATO nebo K_NAVEZENÍ."
                )
                modeladmin.message_user(
                    request,
                    "Některé vybrané bedny už nejsou ve stavu PŘIJATO nebo K_NAVEZENÍ.",
                    level=messages.ERROR,
                )
                return None

            bedny_map = {b.pk: b for b in locked_qs}

            for bedna_id, pozice in formularova_data:
                bedna = bedny_map.get(bedna_id)
                if not bedna:
                    messages.warning(request, f"Bedna s ID {bedna_id} nebyla nalezena, přeskočena.")
                    continue

                bedna.stav_bedny = StavBednyChoice.NAVEZENO
                bedna.pozice = pozice
                bedna.save()
                uspesne += 1

        if uspesne:
            modeladmin.message_user(request, f"Navezeno: {uspesne} beden.", level=messages.SUCCESS)
            logger.info(f"Uživatel {request.user} změnil stav na NAVEZENO u {uspesne} beden.")

        return None
    
    # GET – předvyplň formset
    initial = [
        {
            "bedna_id": bedna.pk,
            "cislo": bedna.cislo_bedny,
            "pozice": bedna.pozice
        } for bedna in queryset
    ]
    formset = NavezenoFormSet(initial=initial, prefix="ozn")
    return _render_oznacit_prijato_navezeno(modeladmin, request, queryset, formset)

@admin.action(description="Vrátit bedny ze stavu K NAVEZENÍ do stavu PŘIJATO", permissions=('change',))
def vratit_bedny_ze_stavu_k_navezeni_do_stavu_prijato_action(modeladmin, request, queryset):
    """
    Vrátí vybrané bedny ze stavu K NAVEZENÍ do PŘIJATO.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Vrátit bedny ze stavu K NAVEZENÍ do stavu PŘIJATO"):
        return None

    # kontrola, zda jsou všechny zakázky v querysetu ve stavu K_NAVEZENI
    if queryset.exclude(stav_bedny=StavBednyChoice.K_NAVEZENI).exists():
        logger.info(f"Uživatel {request.user} se pokusil vrátit bedny do stavu PŘIJATO, ale některé nejsou ve stavu K NAVEZENÍ.")
        messages.error(request, "Některé vybrané bedny nejsou ve stavu K NAVEZENÍ.")
        return None

    selected_ids = list(queryset.values_list('pk', flat=True))
    with transaction.atomic():
        locked_qs = Bedna.objects.select_for_update().filter(pk__in=selected_ids)

        if _abort_if_paused_bedny(modeladmin, request, locked_qs, "Vrátit bedny ze stavu K NAVEZENÍ do stavu PŘIJATO"):
            return None

        if locked_qs.exclude(stav_bedny=StavBednyChoice.K_NAVEZENI).exists():
            logger.info(
                f"Uživatel {request.user} se pokusil vrátit bedny do stavu PŘIJATO, ale některé už nejsou ve stavu K NAVEZENÍ."
            )
            messages.error(request, "Některé vybrané bedny už nejsou ve stavu K NAVEZENÍ.")
            return None

        vraceno = update_queryset_with_history(
            locked_qs, user=request.user,
            change_reason='Vrácení z K navezení do Přijato.',
            stav_bedny=StavBednyChoice.PRIJATO,
            pozice=None,
        )

    logger.info(f"Uživatel {request.user} vrátil do stavu PŘIJATO {vraceno} beden.")
    messages.success(request, f"Vráceno do stavu PŘIJATO: {vraceno} beden.")
    return None

@admin.action(description="Vrátit bedny ze stavu NAVEZENO do stavu PŘIJATO", permissions=('mark_bedna_navezeno',))
def vratit_bedny_ze_stavu_navezeno_do_stavu_prijato_action(modeladmin, request, queryset):
    """
    Vrátí vybrané bedny ze stavu NAVEZENO do PŘIJATO.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Vrátit bedny ze stavu NAVEZENO do stavu PŘIJATO"):
        return None

    # kontrola, zda jsou všechny zakázky v querysetu ve stavu NAVEZENO
    if queryset.exclude(stav_bedny=StavBednyChoice.NAVEZENO).exists():
        logger.info(f"Uživatel {request.user} se pokusil vrátit bedny do stavu PŘIJATO, ale některé nejsou ve stavu NAVEZENO.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu NAVEZENO.", level=messages.ERROR)
        return None

    selected_ids = list(queryset.values_list('pk', flat=True))
    with transaction.atomic():
        locked_qs = Bedna.objects.select_for_update().filter(pk__in=selected_ids)

        if _abort_if_paused_bedny(modeladmin, request, locked_qs, "Vrátit bedny ze stavu NAVEZENO do stavu PŘIJATO"):
            return None

        if locked_qs.exclude(stav_bedny=StavBednyChoice.NAVEZENO).exists():
            logger.info(
                f"Uživatel {request.user} se pokusil vrátit bedny do stavu PŘIJATO, ale některé už nejsou ve stavu NAVEZENO."
            )
            modeladmin.message_user(request, "Některé vybrané bedny už nejsou ve stavu NAVEZENO.", level=messages.ERROR)
            return None

        vraceno = update_queryset_with_history(
            locked_qs, user=request.user,
            change_reason='Vrácení z Navezeno do Přijato.',
            stav_bedny=StavBednyChoice.PRIJATO,
            pozice=None,
        )

    logger.info(f"Uživatel {request.user} vrátil do stavu PŘIJATO {vraceno} beden.")
    modeladmin.message_user(request, f"Vráceno do stavu PŘIJATO: {vraceno} beden.", level=messages.SUCCESS)
    return None    

@admin.action(description="Vrátit bedny z rozpracovanosti do stavu PŘIJATO", permissions=('change',))
def vratit_bedny_z_rozpracovanosti_do_stavu_prijato_action(modeladmin, request, queryset):
    """
    Vrátí vybrané bedny z rozpracovanosti do stavu PŘIJATO.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Vrátit bedny z rozpracovanosti do stavu PŘIJATO"):
        return None

    # kontrola, zda jsou všechny zakázky v querysetu v rozpracovanosti
    if queryset.exclude(stav_bedny__in=STAV_BEDNY_ROZPRACOVANOST).exists():
        logger.info(f"Uživatel {request.user} se pokusil vrátit bedny do stavu PŘIJATO, ale některé nejsou v rozpracovanosti.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou v rozpracovanosti.", level=messages.ERROR)
        return None

    selected_ids = list(queryset.values_list('pk', flat=True))
    with transaction.atomic():
        locked_qs = Bedna.objects.select_for_update().filter(pk__in=selected_ids)

        if _abort_if_paused_bedny(modeladmin, request, locked_qs, "Vrátit bedny z rozpracovanosti do stavu PŘIJATO"):
            return None

        if locked_qs.exclude(stav_bedny__in=STAV_BEDNY_ROZPRACOVANOST).exists():
            logger.info(
                f"Uživatel {request.user} se pokusil vrátit bedny do stavu PŘIJATO, ale některé už nejsou v rozpracovanosti."
            )
            modeladmin.message_user(request, "Některé vybrané bedny už nejsou v rozpracovanosti.", level=messages.ERROR)
            return None

        vraceno = update_queryset_with_history(
            locked_qs, user=request.user,
            change_reason='Vrácení z rozpracovanosti do Přijato.',
            stav_bedny=StavBednyChoice.PRIJATO,
            pozice=None,
        )

    logger.info(f"Uživatel {request.user} vrátil do stavu PŘIJATO {vraceno} beden.")
    modeladmin.message_user(request, f"Vráceno do stavu PŘIJATO: {vraceno} beden.", level=messages.SUCCESS)
    return None    

@admin.action(description="Změna stavu bedny na DO ZPRACOVÁNÍ", permissions=('change',))
def oznacit_do_zpracovani_action(modeladmin, request, queryset):
    """
    Změní stav vybraných beden ze stavu ROZPRACOVANOST (NAVEZENO, DO_ZPRACOVANI, ZAKALENO, ZKONTROLOVANO) na DO_ZPRACOVANI.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu bedny na DO ZPRACOVÁNÍ"):
        return None

    # kontrola, zda jsou všechny bedny v querysetu ve stavu ROZPRACOVANOST (NAVEZENO, DO_ZPRACOVANI, ZAKALENO, ZKONTROLOVANO)
    if queryset.exclude(stav_bedny__in=STAV_BEDNY_ROZPRACOVANOST).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav na DO ZPRACOVÁNÍ, ale některé bedny nejsou ve stavu ROZPRACOVANOST.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu ROZPRACOVANOST.", level=messages.ERROR)
        return None

    with transaction.atomic():
        for bedna in queryset:
            if bedna.stav_bedny in STAV_BEDNY_ROZPRACOVANOST:
                bedna.stav_bedny = StavBednyChoice.DO_ZPRACOVANI
                bedna.save()

    modeladmin.message_user(request, f"Do zpracování: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} změnil stav na DO ZPRACOVÁNÍ u {queryset.count()} beden.")
    return None

@admin.action(description="Změna stavu bedny na ZAKALENO", permissions=('change',))
def oznacit_zakaleno_action(modeladmin, request, queryset):
    """
    Změní stav vybraných beden ze stavu ROZPRACOVANOST (NAVEZENO, DO_ZPRACOVANI, ZAKALENO, ZKONTROLOVANO) na ZAKALENO.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu bedny na ZAKALENO"):
        return None

    # kontrola, zda jsou všechny bedny v querysetu ve stavu ROZPRACOVANOST
    if queryset.exclude(stav_bedny__in=STAV_BEDNY_ROZPRACOVANOST).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav na ZAKALENO, ale některé bedny nejsou ve stavu ROZPRACOVANOST.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu ROZPRACOVANOST.", level=messages.ERROR)
        return None

    with transaction.atomic():
        for bedna in queryset:
            if bedna.stav_bedny in STAV_BEDNY_ROZPRACOVANOST:
                bedna.stav_bedny = StavBednyChoice.ZAKALENO
                bedna.save()

    modeladmin.message_user(request, f"Zakaleno: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} změnil stav na ZAKALENO u {queryset.count()} beden.")
    return None

@admin.action(description="Uvolnění pozastavených beden", permissions=('change_pozastavena_bedna',))
def uvolnit_pozastavene_bedny_action(modeladmin, request, queryset):
    """
    Uvolní pozastavené bedny (parametr bedna.pozastaveno z True na False).
    """    
    # kontrola, zda nejsou žádné bedny expedované (stav EXPEDOVANO)
    if queryset.filter(stav_bedny=StavBednyChoice.EXPEDOVANO).exists():
        logger.info(f"Uživatel {request.user} se pokusil uvolnit pozastavené bedny, ale některé jsou ve stavu EXPEDOVANO.")
        modeladmin.message_user(request, "Některé vybrané bedny jsou ve stavu EXPEDOVANO a nelze je uvolnit.", level=messages.ERROR)
        return None

    # kontrola, zda jsou všechny bedny v querysetu pozastavené
    if queryset.exclude(pozastaveno=True).exists():
        logger.info(f"Uživatel {request.user} se pokusil uvolnit pozastavené bedny, ale některé nejsou pozastavené.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou pozastavené.", level=messages.ERROR)
        return None
    
    with transaction.atomic():
        for bedna in queryset:
            if bedna.pozastaveno and bedna.stav_bedny != StavBednyChoice.EXPEDOVANO:
                bedna.pozastaveno = False
                bedna.save()

    modeladmin.message_user(request, f"Uvolněno: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} uvolnil {queryset.count()} beden.")
    return None


@admin.action(description='Převést na atypický průběh, označit zkontrolováno s neshodou', permissions=('change',))
def prevest_na_atypicky_prubeh_action(modeladmin, request, queryset):
    if not request.user.has_perms(('orders.change_bedna', 'orders.mark_bedna_atypicky_prubeh')):
        raise PermissionDenied
    if request.POST.get('confirm_atypicky_prubeh') == 'yes':
        try:
            count = prevest_na_atypicky_prubeh(queryset, user=request.user)
        except ValidationError as error:
            modeladmin.message_user(request, ' '.join(error.messages), level=messages.ERROR)
        else:
            modeladmin.message_user(request, f'Na atypický průběh převedeno {count} beden.', level=messages.SUCCESS)
        return None
    return TemplateResponse(request, 'admin/orders/bedna/atypicky_prubeh.html', {
        **modeladmin.admin_site.each_context(request),
        'title': 'Převést na atypický průběh, označit zkontrolováno s neshodou', 'opts': modeladmin.model._meta,
        'queryset': queryset, 'action_checkbox_name': helpers.ACTION_CHECKBOX_NAME,
    })


@admin.action(description="Označení nefakturovat", permissions=('change',))
def oznacit_nefakturovat_action(modeladmin, request, queryset):
    """
    Nastaví příznak fakturovat=False u vybraných beden.
    """
    # kontrola, zda nejsou žádné bedny expedované (stav EXPEDOVANO)
    if queryset.filter(stav_bedny=StavBednyChoice.EXPEDOVANO).exists():
        logger.info(f"Uživatel {request.user} se pokusil označit bedny jako nefakturovat, ale některé jsou ve stavu EXPEDOVANO.")
        modeladmin.message_user(request, "Některé vybrané bedny jsou ve stavu EXPEDOVANO a nelze je označit jako nefakturovat.", level=messages.ERROR)
        return None

    # kontrola, zda jsou všechny bedny v querysetu aktuálně fakturovat=True
    if queryset.exclude(fakturovat=True).exists():
        logger.info(f"Uživatel {request.user} se pokusil označit bedny jako nefakturovat, ale některé už mají příznak nefakturovat.")
        modeladmin.message_user(request, "Některé vybrané bedny už jsou označené jako nefakturovat.", level=messages.ERROR)
        return None

    with transaction.atomic():
        for bedna in queryset:
            if bedna.stav_bedny != StavBednyChoice.EXPEDOVANO and bedna.fakturovat:
                bedna.fakturovat = False
                bedna.save(update_fields=['fakturovat'])

    modeladmin.message_user(request, f"Označeno nefakturovat: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} označil jako nefakturovat {queryset.count()} beden.")
    return None


@admin.action(description="Změna stavu bedny na K_EXPEDICI", permissions=('change',))
def oznacit_k_expedici_action(modeladmin, request, queryset):
    """
    Přesune pouze zkontrolované bedny na K_EXPEDICI po ověření podmínek expedice.
    Při jediné nevyhovující bedně se neprovede celý výběr. Stav se znovu
    ověřuje pod zámkem; úspěšná změna se uloží společně s historií.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu bedny na K EXPEDICI"):
        return None

    if queryset.exclude(stav_bedny=StavBednyChoice.ZKONTROLOVANO).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav na K_EXPEDICI, ale některé bedny nejsou ve stavu ZKONTROLOVANO.")
        modeladmin.message_user(
            request, "Pro změnu stavu na 'K expedici' musí být všechny vybrané bedny ve stavu Zkontrolováno.",
            level=messages.ERROR,
        )
        return None
    
    # kontrola, zda všechny bedny splňují podmínky pro přechod do stavu K_EXPEDICI:

    # rovnání musí být buď Rovná nebo Vyrovnaná
    if queryset.exclude(rovnat__in=[RovnaniChoice.ROVNA, RovnaniChoice.VYROVNANA]).exists():
        logger.warning(f'Uživatel {request.user} se pokusil změnit stav na K_EXPEDICI s neplatným stavem rovnání.')
        modeladmin.message_user(request, _("Pro změnu stavu bedny na 'K expedici' musí být rovnání buď Rovná nebo Vyrovnaná " \
        "a tryskání buď Čistá nebo Otryskaná."), level=messages.ERROR)
        return None
        
    # tryskat musí být buď Čistá nebo Otryskaná
    if queryset.exclude(tryskat__in=[TryskaniChoice.CISTA, TryskaniChoice.OTRYSKANA]).exists():
        logger.warning(f'Uživatel {request.user} se pokusil změnit stav na K_EXPEDICI s neplatným stavem tryskání.')
        modeladmin.message_user(request, _("Pro změnu stavu bedny na 'K expedici' musí být rovnání buď Rovná nebo Vyrovnaná " \
        "a tryskání buď Čistá nebo Otryskaná."), level=messages.ERROR)
        return None

    # zinkovat musí být buď Nezinkovat nebo Uvolněno
    if queryset.exclude(zinkovat__in=[ZinkovaniChoice.NEZINKOVAT, ZinkovaniChoice.UVOLNENO]).exists():
        logger.warning(f'Uživatel {request.user} se pokusil změnit stav na K_EXPEDICI s neplatným stavem zinkování.')
        modeladmin.message_user(
            request,
            _("Pro změnu stavu bedny na 'K expedici' musí být zinkování buď Nezinkovat nebo Uvolněno."),
            level=messages.ERROR,
        )
        return None

    selected_ids = list(queryset.values_list('pk', flat=True))
    with transaction.atomic():
        locked_qs = Bedna.objects.select_for_update().filter(pk__in=selected_ids)

        list(locked_qs.order_by('pk').values_list('pk', flat=True))
        if _abort_if_paused_bedny(modeladmin, request, locked_qs, "Změna stavu bedny na K EXPEDICI"):
            return None

        if locked_qs.exclude(stav_bedny=StavBednyChoice.ZKONTROLOVANO).exists():
            logger.info(
                f"Uživatel {request.user} se pokusil změnit stav na K_EXPEDICI, ale některé bedny už nejsou ve stavu ZKONTROLOVANO."
            )
            modeladmin.message_user(request, "Některé vybrané bedny už nejsou ve stavu Zkontrolováno.", level=messages.ERROR)
            return None

        if locked_qs.exclude(rovnat__in=[RovnaniChoice.ROVNA, RovnaniChoice.VYROVNANA]).exists():
            logger.warning(f'Uživatel {request.user} se pokusil změnit stav na K_EXPEDICI s neplatným stavem rovnání.')
            modeladmin.message_user(request, _("Pro změnu stavu bedny na 'K expedici' musí být rovnání buď Rovná nebo Vyrovnaná " \
            "a tryskání buď Čistá nebo Otryskaná."), level=messages.ERROR)
            return None

        if locked_qs.exclude(tryskat__in=[TryskaniChoice.CISTA, TryskaniChoice.OTRYSKANA]).exists():
            logger.warning(f'Uživatel {request.user} se pokusil změnit stav na K_EXPEDICI s neplatným stavem tryskání.')
            modeladmin.message_user(request, _("Pro změnu stavu bedny na 'K expedici' musí být rovnání buď Rovná nebo Vyrovnaná " \
            "a tryskání buď Čistá nebo Otryskaná."), level=messages.ERROR)
            return None

        if locked_qs.exclude(zinkovat__in=[ZinkovaniChoice.NEZINKOVAT, ZinkovaniChoice.UVOLNENO]).exists():
            logger.warning(f'Uživatel {request.user} se pokusil změnit stav na K_EXPEDICI s neplatným stavem zinkování.')
            modeladmin.message_user(
                request,
                _("Pro změnu stavu bedny na 'K expedici' musí být zinkování buď Nezinkovat nebo Uvolněno."),
                level=messages.ERROR,
            )
            return None

        try:
            validate_bedny_pro_expedici(locked_qs)
        except ServiceValidationError as exc:
            modeladmin.message_user(request, str(exc), level=messages.ERROR)
            return None
        zmeneno = update_queryset_with_history(
            locked_qs, user=request.user,
            change_reason='Hromadné označení K expedici.',
            stav_bedny=StavBednyChoice.K_EXPEDICI,
            pozice=None,
        )

    modeladmin.message_user(request, f"Změněno na K EXPEDICI: {zmeneno} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} změnil stav na K_EXPEDICI u {zmeneno} beden.")
    return None


@admin.action(description="Expedice vybraných beden", permissions=('change',))
def expedice_beden_action(modeladmin, request, queryset):
    """
    Expeduje vybrané bedny (mohou být z více zakázek i zákazníků) do nových kamionů výdej.

    Průběh:
    1. Kontrola querysetu a beden.
    2. Získání všech zákazníků, kteří mají kamiony spojené s vybranými bednami.
    3. Vytvoří se formulář pro výběr odběratele.
    4. Pro každého zákazníka v querysetu:
        - Vytvoří se nový objekt `Kamion`:
            - `prijem_vydej=KamionChoice.VYDEJ`
            - `datum` dnešní datum
            - `zakaznik` nastavený na aktuálního zákazníka
            - `odberatel` zvolený odběratel z formuláře
    5. Pro každou bednu daného zákazníka:
        - Zkontroluje se, zda má stav `K_EXPEDICI`.
        - Pokud ano, vyexpeduje bednu.
    6. Po úspěšném průběhu odešle `messages.success`. V případě nesplnění podmínek vrátí chybu pomocí `messages.error` a akce se přeruší.
    """
    if not queryset.exists():
        return None

    if 'apply' in request.POST:
        form = OdberatelForm(request.POST)
        if form.is_valid():
            odberatel = form.cleaned_data['odberatel']
            try:
                selected_ids = list(queryset.values_list('pk', flat=True))
                with transaction.atomic():
                    zakazky_ids = list(
                        {
                            pk
                            for pk in Zakazka.objects.filter(bedny__pk__in=selected_ids).values_list('pk', flat=True)
                            if pk is not None
                        }
                    )
                    locked_zakazky_qs = (
                        Zakazka.objects
                        .select_for_update()
                        .filter(pk__in=zakazky_ids)
                        .order_by('pk')
                    )
                    locked_qs = (
                        Bedna.objects
                        .select_for_update()
                        .filter(pk__in=selected_ids)
                        .order_by('pk')
                    )

                    if not locked_qs.exists():
                        modeladmin.message_user(request, "Nebyla vybrána žádná bedna.", level=messages.ERROR)
                        return None

                    if _abort_if_paused_bedny(modeladmin, request, locked_qs, "Expedice beden"):
                        return None

                    if locked_qs.exclude(stav_bedny=StavBednyChoice.K_EXPEDICI).exists():
                        modeladmin.message_user(
                            request,
                            "Všechny vybrané bedny musí být ve stavu K_EXPEDICI.",
                            level=messages.ERROR,
                        )
                        return None

                    locked_zakaznici_ids = list(
                        {pk for pk in locked_qs.values_list('zakazka__kamion_prijem__zakaznik', flat=True) if pk is not None}
                    )
                    locked_zakaznici = Zakaznik.objects.filter(id__in=locked_zakaznici_ids)
                    locked_zakaznici_pouze_komplet = [z for z in locked_zakaznici if z.pouze_komplet]

                    for zakaznik in locked_zakaznici_pouze_komplet:
                        zakazky_ids = list(
                            {
                                pk
                                for pk in locked_qs.filter(zakazka__kamion_prijem__zakaznik=zakaznik)
                                .values_list('zakazka_id', flat=True)
                                if pk is not None
                            }
                        )
                        zakazky_dotcene = Zakazka.objects.filter(id__in=zakazky_ids).select_related('kamion_prijem')
                        for zakazka in zakazky_dotcene:
                            if not zakazka.kamion_prijem:
                                modeladmin.message_user(
                                    request,
                                    f"Zakázka {zakazka} nemá kamion příjem – nelze ověřit příznak 'Pouze kompletní zakázky'.",
                                    level=messages.ERROR,
                                )
                                return None

                            vsechny_bedny = zakazka.bedny.all()
                            vse_k_expedici = vsechny_bedny.filter(stav_bedny=StavBednyChoice.K_EXPEDICI)
                            vybrane_count = locked_qs.filter(zakazka=zakazka).count()

                            if not vse_k_expedici.exists() or vse_k_expedici.count() != vsechny_bedny.count():
                                modeladmin.message_user(
                                    request,
                                    f"Zakázka {zakazka} pro zákazníka s příznakem 'Pouze kompletní zakázky' musí mít všechny bedny ve stavu K_EXPEDICI.",
                                    level=messages.ERROR,
                                )
                                return None

                            if vybrane_count != vse_k_expedici.count():
                                modeladmin.message_user(
                                    request,
                                    f"Zakázka {zakazka} pro zákazníka s příznakem 'Pouze kompletní zakázky' musí být expedována celá (vyberte všechny bedny ze zakázky).",
                                    level=messages.ERROR,
                                )
                                return None

                    if not validate_bedny_pripraveny_k_expedici(modeladmin, request, locked_qs):
                        return None

                    result = expedice_beden_do_noveho_kamionu(
                        bedny_qs=locked_qs,
                        zakaznici=locked_zakaznici,
                        odberatel=odberatel,
                        actor=request.user,
                        today=datetime.date.today(),
                    )
            except ServiceValidationError as exc:
                modeladmin.message_user(request, str(exc), level=messages.ERROR)
                return None
            except Exception as e:
                logger.error(f"Nastala chyba {e} při vytváření kamionu pro expedici beden.")
                modeladmin.message_user(request, f"Nastala chyba {e} při vytváření kamionu pro expedici beden.", level=messages.ERROR)
                return None

            logger.info(
                f"Uživatel {request.user} úspěšně expedoval bedny do nových kamionů: {', '.join(result.created_kamiony)}."
            )
            modeladmin.message_user(
                request,
                f"Bedny byly úspěšně expedovány, vytvořené kamiony výdeje {', '.join(result.created_kamiony)}.",
                level=messages.SUCCESS,
            )
            return None
    else:
        logger.info(f"Uživatel {request.user} expeduje bedny do nového kamionu.")
        form = OdberatelForm()

    return render(request, 'admin/expedice_kamionu_form.html', {
        'bedny': queryset,
        'form': form,
        'title': "Expedice beden do nového kamionu",
        'action': "expedice_beden_action",
    })

@admin.action(description="Expedice vybraných beden do existujícího kamiónu", permissions=('change',))
def expedice_beden_kamion_action(modeladmin, request, queryset):
    """
    Expeduje vybrané bedny do existujícího kamionu zákazníka.

    Průběh:
    1. Kontrola querysetu a beden.
    2. Získá se zákazník, ke kterému patří všechny vybrané bedny. Pokud bedny patří více zákazníkům, akce se přeruší s chybou.
    3. Vytvoří se formulář pro výběr kamionu daného zákazníka.
    4. Po odeslání formuláře:
        - Získá se zvolený kamion.
        - Pro každou bednu daného zákazníka:
            - Zkontroluje se, zda má stav `K_EXPEDICI`.
            - Pokud ano, vyexpeduje bednu.
    5. Po úspěšném průběhu odešle `messages.success`. V případě nesplnění podmínek vrátí chybu pomocí `messages.error` a akce se přeruší.
    """
    if not queryset.exists():
        return None

    zakaznici_ids = list({pk for pk in queryset.values_list('zakazka__kamion_prijem__zakaznik', flat=True) if pk is not None})
    if len(zakaznici_ids) != 1:
        modeladmin.message_user(request, f"Vybrané bedny musí patřit jednomu zákazníkovi.", level=messages.ERROR)
        return None

    zakaznik_id = zakaznici_ids[0]

    if 'apply' in request.POST:
        form = VyberKamionVydejForm(request.POST, zakaznik=zakaznik_id)
        if form.is_valid():
            kamion = form.cleaned_data['kamion']
            selected_ids = list(queryset.values_list('pk', flat=True))
            with transaction.atomic():
                zakazky_ids = list(
                    {
                        pk
                        for pk in Zakazka.objects.filter(bedny__pk__in=selected_ids).values_list('pk', flat=True)
                        if pk is not None
                    }
                )
                locked_zakazky_qs = (
                    Zakazka.objects
                    .select_for_update()
                    .filter(pk__in=zakazky_ids)
                    .order_by('pk')
                )
                locked_qs = (
                    Bedna.objects
                    .select_for_update()
                    .filter(pk__in=selected_ids)
                    .order_by('pk')
                )

                if not locked_qs.exists():
                    modeladmin.message_user(request, "Nebyla vybrána žádná bedna.", level=messages.ERROR)
                    return None

                if _abort_if_paused_bedny(modeladmin, request, locked_qs, "Expedice beden do existujícího kamionu"):
                    return None

                if locked_qs.exclude(stav_bedny=StavBednyChoice.K_EXPEDICI).exists():
                    modeladmin.message_user(request, "Všechny vybrané bedny musí být ve stavu K_EXPEDICI.", level=messages.ERROR)
                    return None

                locked_zakaznici_ids = list(
                    {pk for pk in locked_qs.values_list('zakazka__kamion_prijem__zakaznik', flat=True) if pk is not None}
                )
                if len(locked_zakaznici_ids) != 1:
                    modeladmin.message_user(request, "Vybrané bedny musí patřit jednomu zákazníkovi.", level=messages.ERROR)
                    return None

                locked_zakaznik = Zakaznik.objects.get(id=locked_zakaznici_ids[0])
                if locked_zakaznik.pouze_komplet:
                    zakazky_ids = list(
                        {
                            pk
                            for pk in locked_qs.filter(zakazka__kamion_prijem__zakaznik=locked_zakaznik)
                            .values_list('zakazka_id', flat=True)
                            if pk is not None
                        }
                    )
                    zakazky_dotcene = Zakazka.objects.filter(id__in=zakazky_ids).select_related('kamion_prijem')
                    for zakazka in zakazky_dotcene:
                        if not zakazka.kamion_prijem:
                            modeladmin.message_user(
                                request,
                                f"Zakázka {zakazka} nemá kamion příjem – nelze ověřit příznak 'Pouze kompletní zakázky'.",
                                level=messages.ERROR,
                            )
                            return None

                        vsechny_bedny = zakazka.bedny.all()
                        vse_k_expedici = vsechny_bedny.filter(stav_bedny=StavBednyChoice.K_EXPEDICI)
                        vybrane_count = locked_qs.filter(zakazka=zakazka).count()

                        if not vse_k_expedici.exists() or vse_k_expedici.count() != vsechny_bedny.count():
                            modeladmin.message_user(
                                request,
                                f"Zakázka {zakazka} pro zákazníka s příznakem 'Pouze kompletní zakázky' musí mít všechny bedny ve stavu K_EXPEDICI.",
                                level=messages.ERROR,
                            )
                            return None

                        if vybrane_count != vse_k_expedici.count():
                            modeladmin.message_user(
                                request,
                                f"Zakázka {zakazka} pro zákazníka s příznakem 'Pouze kompletní zakázky' musí být expedována celá (vyberte všechny bedny ze zakázky).",
                                level=messages.ERROR,
                            )
                            return None

                if not validate_bedny_pripraveny_k_expedici(modeladmin, request, locked_qs):
                    return None

                if not utilita_expedice_beden(modeladmin, request, queryset, kamion):
                    return None
            logger.info(
                f"Uživatel {request.user} úspěšně expedoval bedny do kamionu {kamion.cislo_dl} zákazníka {kamion.zakaznik.nazev}."
            )
            modeladmin.message_user(
                request,
                f"Bedny byly úspěšně expedovány do kamionu {kamion} zákazníka {kamion.zakaznik.nazev}.",
                level=messages.SUCCESS,
            )
            return None
    else:
        logger.info(
            f"Uživatel {request.user} expeduje bedny do existujícího kamionu zákazníka {Zakaznik.objects.get(id=zakaznik_id).nazev}."
        )
        form = VyberKamionVydejForm(zakaznik=zakaznik_id)

    return render(request, 'admin/expedice_zakazek_beden_form.html', {
        'bedny': queryset,
        'form': form,
        'title': "Expedice beden do existujícího kamionu",
        'action': "expedice_beden_kamion_action",
    })

@admin.action(description="Změna stavu rovnání na ROVNÁ", permissions=('change',))
def oznacit_rovna_action(modeladmin, request, queryset):
    """
    Změní stav rovnání vybraných beden z NEZADANO na ROVNA.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu rovnání na ROVNÁ"):
        return None

    # kontrola, zda jsou všechny bedny v querysetu ve stavu NEZADANO
    if queryset.exclude(rovnat=RovnaniChoice.NEZADANO).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav na ROVNA, ale některé bedny nejsou ve stavu NEZADANO.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu NEZADANO.", level=messages.ERROR)
        return None

    with transaction.atomic():
        for bedna in queryset:
            if bedna.rovnat == RovnaniChoice.NEZADANO:
                bedna.rovnat = RovnaniChoice.ROVNA
                bedna.save()

    modeladmin.message_user(request, f"Změněno: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} změnil stav rovnání na ROVNA u {queryset.count()} beden.")
    return None

@admin.action(description="Změna stavu rovnání na KŘIVÁ", permissions=('change',))
def oznacit_kriva_action(modeladmin, request, queryset):
    """
    Změní stav rovnání vybraných beden z NEZADANO na KRIVA.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu rovnání na KŘIVÁ"):
        return None

    # kontrola, zda jsou všechny bedny v querysetu ve stavu NEZADANO
    if queryset.exclude(rovnat=RovnaniChoice.NEZADANO).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav na KRIVA, ale některé bedny nejsou ve stavu NEZADANO.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu NEZADANO.", level=messages.ERROR)
        return None

    with transaction.atomic():
        for bedna in queryset:
            if bedna.rovnat == RovnaniChoice.NEZADANO:
                bedna.rovnat = RovnaniChoice.KRIVA
                bedna.save()

    modeladmin.message_user(request, f"Změněno: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} změnil stav rovnání na KRIVA u {queryset.count()} beden.")
    return None

@admin.action(description="Přesun beden na rovnání (ROVNÁ SE)", permissions=('change',))
def oznacit_rovna_se_action(modeladmin, request, queryset):
    """
    Změní stav rovnání vybraných beden z KRIVA a KOULENI na ROVNA_SE.
    Vytiskne seznam beden k rovnání.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu rovnání na ROVNÁ SE"):
        return None

    bedny = list(queryset.select_related("zakazka__kamion_prijem__zakaznik"))
    if not bedny:
        messages.error(request, "Nebyla vybrána žádná bedna.")
        logger.warning("Akce 'oznacit_rovna_se' byla spuštěna bez vybraných beden.")
        return None

    if any(bedna.rovnat not in [RovnaniChoice.KRIVA, RovnaniChoice.KOULENI] for bedna in bedny):
        logger.info(
            f"Uživatel {request.user} se pokusil změnit stav na ROVNA SE, ale alespoň jedna bedna není ve stavu KRIVA nebo KOULENI."
        )
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu KRIVA nebo KOULENI.", level=messages.ERROR)
        return None

    try:
        with transaction.atomic():
            for bedna in bedny:
                bedna.rovnat = RovnaniChoice.ROVNA_SE
                bedna.save()
        logger.info(
            f"Uživatel {request.user} změnil stav rovnání na ROVNA SE u {len(bedny)} beden."
        )
        modeladmin.message_user(request, f"Změněno: {len(bedny)} beden.", level=messages.SUCCESS)

    except Exception as e:
        logger.error(f"Chyba při změně stavu rovnání na ROVNA SE: {e}")
        modeladmin.message_user(request, "Došlo k chybě při změně stavu rovnání.", level=messages.ERROR)
        return None

    generated_at = timezone.now()
    user_last_name = ""
    if request.user.is_authenticated:
        user_last_name = (
            request.user.last_name
            or request.user.get_full_name()
            or request.user.get_username()
        )

    total_weight = sum(
        (bedna.hmotnost if bedna.hmotnost is not None else Decimal("0"))
        for bedna in bedny
    )
    total_count = len(bedny)

    context = {
        "bedny": bedny,
        "generated_at": generated_at,
        "user_last_name": user_last_name,
        "total_weight": total_weight,
        "total_count": total_count,
    }

    html_path = "orders/seznam_beden_k_rovnani.html"
    html_string = render_to_string(html_path, context)

    stylesheets = []
    css_path = finders.find('orders/css/pdf_shared.css')
    if css_path:
        stylesheets.append(CSS(filename=css_path))
    else:
        logger.warning("Nepodařilo se najít CSS 'orders/css/pdf_shared.css' pro tisk seznamu beden k rovnání.")

    base_url = request.build_absolute_uri('/')
    pdf_file = HTML(string=html_string, base_url=base_url).write_pdf(stylesheets=stylesheets)

    filename = "seznam_beden_k_rovnani.pdf"
    response = HttpResponse(pdf_file, content_type="application/pdf")
    response['Content-Disposition'] = f'inline; filename={filename}'
    logger.info(
        f"Uživatel {request.user} tiskne seznam beden k rovnání ({total_count} ks)."
    )
    return response


@admin.action(description="Přesun beden na KOULENÍ", permissions=('change',))
def oznacit_kouleni_action(modeladmin, request, queryset):
    """
    Změní stav rovnání vybraných beden z KRIVA na KOULENI.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Přesun beden na KOULENÍ"):
        return None

    if queryset.exclude(rovnat=RovnaniChoice.KRIVA).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav na KOULENI, ale některé bedny nejsou ve stavu KRIVA.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu KRIVA.", level=messages.ERROR)
        return None

    with transaction.atomic():
        for bedna in queryset:
            if bedna.rovnat == RovnaniChoice.KRIVA:
                bedna.rovnat = RovnaniChoice.KOULENI
                bedna.save()

    modeladmin.message_user(request, f"Změněno: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} změnil stav rovnání na KOULENI u {queryset.count()} beden.")
    return None

@admin.action(description="Změna stavu rovnání na VYROVNANÁ", permissions=('change',))
def oznacit_vyrovnana_action(modeladmin, request, queryset):
    """
    Změní stav rovnání vybraných beden z KRIVA, KOULENI a ROVNA_SE na VYROVNANA.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu rovnání na VYROVNANÁ"):
        return None

    # kontrola, zda jsou všechny bedny v querysetu ve stavu KRIVA, KOULENI nebo ROVNA_SE
    if queryset.exclude(rovnat__in=[RovnaniChoice.KRIVA, RovnaniChoice.KOULENI, RovnaniChoice.ROVNA_SE]).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav na VYROVNANA, ale některé bedny nejsou ve stavu KRIVA, KOULENI nebo ROVNA_SE.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu KRIVA, KOULENI nebo ROVNÁ SE.", level=messages.ERROR)
        return None

    with transaction.atomic():
        for bedna in queryset:
            if bedna.rovnat in [RovnaniChoice.KRIVA, RovnaniChoice.KOULENI, RovnaniChoice.ROVNA_SE]:
                bedna.rovnat = RovnaniChoice.VYROVNANA
                bedna.save()

    modeladmin.message_user(request, f"Změněno: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} změnil stav rovnání na VYROVNANÁ u {queryset.count()} beden.")
    return None

@admin.action(description="Změna stavu tryskání na ČISTÁ", permissions=('change',))
def oznacit_cista_action(modeladmin, request, queryset):
    """
    Změní stav tryskání vybraných beden z NEZADANO na CISTA.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu tryskání na ČISTÁ"):
        return None

    # kontrola, zda jsou všechny bedny v querysetu ve stavu NEZADANO
    if queryset.exclude(tryskat=TryskaniChoice.NEZADANO).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav tryskání na CISTA, ale některé bedny nejsou ve stavu NEZADANO.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu NEZADANO.", level=messages.ERROR)
        return None

    with transaction.atomic():
        for bedna in queryset:
            if bedna.tryskat == TryskaniChoice.NEZADANO:
                bedna.tryskat = TryskaniChoice.CISTA
                bedna.save()

    modeladmin.message_user(request, f"Změněno: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} změnil stav tryskání na CISTA u {queryset.count()} beden.")
    return None

@admin.action(description="Změna stavu tryskání na ŠPINAVÁ", permissions=('change',))
def oznacit_spinava_action(modeladmin, request, queryset):
    """
    Změní stav tryskání vybraných beden z NEZADANO na SPINAVA.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu tryskání na ŠPINAVÁ"):
        return None

    # kontrola, zda jsou všechny bedny v querysetu ve stavu NEZADANO
    if queryset.exclude(tryskat=TryskaniChoice.NEZADANO).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav tryskání na SPINAVA, ale některé bedny nejsou ve stavu NEZADANO.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu NEZADANO.", level=messages.ERROR)
        return None

    with transaction.atomic():
        for bedna in queryset:
            if bedna.tryskat == TryskaniChoice.NEZADANO:
                bedna.tryskat = TryskaniChoice.SPINAVA
                bedna.save()

    modeladmin.message_user(request, f"Změněno: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} změnil stav tryskání na SPINAVA u {queryset.count()} beden.")
    return None

@admin.action(description="Změna stavu tryskání na OTRYSKANÁ", permissions=('change',))
def oznacit_otryskana_action(modeladmin, request, queryset):
    """
    Změní stav tryskání vybraných beden ze SPINAVA na OTRYSKANA.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu tryskání na OTRYSKANÁ"):
        return None

    # kontrola, zda jsou všechny bedny v querysetu ve stavu SPINAVA
    if queryset.exclude(tryskat=TryskaniChoice.SPINAVA).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav tryskání na OTRYSKANÁ, ale některé bedny nejsou ve stavu SPINAVA.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu SPINAVA.", level=messages.ERROR)
        return None

    with transaction.atomic():
        for bedna in queryset:
            if bedna.tryskat == TryskaniChoice.SPINAVA:
                bedna.tryskat = TryskaniChoice.OTRYSKANA
                bedna.save()

    modeladmin.message_user(request, f"Změněno: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} změnil stav tryskání na OTRYSKANA u {queryset.count()} beden.")
    return None


@admin.action(description="Označit V ZINKOVNĚ a vyexportovat DL", permissions=('change',))
def odeslat_na_zinkovani_action(modeladmin, request, queryset):
    """
    Pod zámkem ověří ZKONTROLOVANO, ZINKOVAT a uložené rozhodnutí bez
    nepotvrzených změn měření. Neshoda smí projít u atypické bedny nebo se
    samotnou Křivostí. Celý výběr přepne na V ZINKOVNĚ s historií
    a vrátí CSV pro externí zinkovnu. Starší limity znovu nevyhodnocuje.
    """
    export_ids = set(queryset.values_list('pk', flat=True))
    if not export_ids:
        return None

    with transaction.atomic():
        locked_qs = Bedna.objects.select_for_update(of=('self',)).filter(pk__in=export_ids).order_by('pk')
        locked_ids = list(locked_qs.values_list('pk', flat=True))
        if set(locked_ids) != export_ids:
            modeladmin.message_user(request, 'Výběr beden se změnil. Obnovte seznam a výběr.', level=messages.ERROR)
            return None
        if _abort_if_paused_bedny(modeladmin, request, locked_qs, 'Označit V ZINKOVNĚ a vyexportovat DL'):
            return None

        if locked_qs.exclude(stav_bedny=StavBednyChoice.ZKONTROLOVANO).exists():
            modeladmin.message_user(request, 'Všechny vybrané bedny musí být ve stavu ZKONTROLOVANO.', level=messages.ERROR)
            return None

        if locked_qs.exclude(zinkovat=ZinkovaniChoice.ZINKOVAT).exists():
            modeladmin.message_user(request, 'Všechny vybrané bedny musí mít zinkování ZINKOVAT.', level=messages.ERROR)
            return None

        nepotvrzene = list(locked_qs.filter(kontrola__vyzaduje_potvrzeni=True).values_list('cislo_bedny', flat=True))
        if nepotvrzene:
            modeladmin.message_user(
                request, 'Před odesláním do zinkovny po změně měření uložte výstupní kontrolu. '
                f"Bedny: {', '.join(map(str, nepotvrzene))}.", level=messages.ERROR,
            )
            return None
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
        neuvolnene = list(locked_qs.exclude(povolene_rozhodnuti).values_list('cislo_bedny', flat=True))
        if neuvolnene:
            modeladmin.message_user(
                request, 'Pro odeslání do zinkovny uložte Uvolněno nebo Uvolněno QS s odchylkou, '
                'případně Neshodu u atypické bedny nebo pouze s důvodem Křivost. '
                f"Bedny: {', '.join(map(str, neuvolnene))}.", level=messages.ERROR,
            )
            return None
        update_queryset_with_history(
            locked_qs, user=request.user,
            change_reason='Odeslání do zinkovny a export dodacího listu.',
            zinkovat=ZinkovaniChoice.V_ZINKOVNE,
        )

    # Použijeme čerstvý queryset podle primárních klíčů, aby se neztratil výběr,
    # pokud původní queryset měl filtr na zinkovat=ZINKOVAT a po update by byl prázdný.
    export_qs = Bedna.objects.filter(pk__in=export_ids).select_related('zakazka')

    logger.info(
        f"Uživatel {getattr(request, 'user', None)} označil {export_qs.count()} beden na zinkování a vyexportoval DL do CSV.",
    )
    return utilita_export_beden_zinkovani_csv(export_qs, filename_prefix="bedny_na_zinkovani", sort_like_dl=True)


@admin.action(description="Export beden se stavem V ZINKOVNĚ do DL", permissions=('change',))
def export_na_zinkovani_action(modeladmin, request, queryset):
    """
    Exportuje bedny ve stavu ZKONTROLOVANO a se zinkováním V ZINKOVNĚ pro externí zinkovnu.
    """
    if not queryset.exists():
        return None

    if _abort_if_paused_bedny(modeladmin, request, queryset, "Export beden se stavem V ZINKOVNĚ do DL"):
        return None

    if queryset.exclude(stav_bedny=StavBednyChoice.ZKONTROLOVANO).exists():
        modeladmin.message_user(request, "Všechny vybrané bedny musí být ve stavu ZKONTROLOVANO.", level=messages.ERROR)
        return None

    if queryset.exclude(zinkovat=ZinkovaniChoice.V_ZINKOVNE).exists():
        modeladmin.message_user(request, "Všechny vybrané bedny musí mít zinkování V ZINKOVNĚ.", level=messages.ERROR)
        return None

    logger.info(
        f"Uživatel {getattr(request, 'user', None)} vyexportoval {queryset.count()} beden se zinkováním V ZINKOVNĚ do DL.",
    )
    return utilita_export_beden_zinkovani_csv(
        queryset,
        filename_prefix="bedny_na_zinkovani",
        sort_like_dl=True,
    )

@admin.action(description="Změna stavu zinkování na ZINKOVAT", permissions=('change',))
def oznacit_k_zinkovani_action(modeladmin, request, queryset):
    """
    Změní stav zinkování vybraných beden z NEZADANO nebo z NEZINKOVAT na ZINKOVAT.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu zinkování na ZINKOVAT"):
        return None

    # kontrola, zda jsou všechny bedny v querysetu ve stavu NEZADANO nebo NEZINKOVAT
    if queryset.exclude(zinkovat__in=[ZinkovaniChoice.NEZADANO, ZinkovaniChoice.NEZINKOVAT]).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav zinkování na ZINKOVAT, ale některé bedny nejsou ve stavu NEZADANO nebo NEZINKOVAT.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu NEZADANO nebo NEZINKOVAT.", level=messages.ERROR)
        return None

    # kontrola, zda jsou všechny bedny mimo stav_bedny K_EXPEDICI a EXPEDOVANO
    if queryset.filter(stav_bedny__in=[StavBednyChoice.K_EXPEDICI, StavBednyChoice.EXPEDOVANO]).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav zinkování na ZINKOVAT, ale některé bedny jsou ve stavu K_EXPEDICI nebo EXPEDOVANO.")
        modeladmin.message_user(request, "Některé vybrané bedny jsou ve stavu K_EXPEDICI nebo EXPEDOVANO.", level=messages.ERROR)
        return None

    with transaction.atomic():
        for bedna in queryset:
            if bedna.zinkovat in [ZinkovaniChoice.NEZADANO, ZinkovaniChoice.NEZINKOVAT]:
                bedna.zinkovat = ZinkovaniChoice.ZINKOVAT
                bedna.save()

    modeladmin.message_user(request, f"Změněno: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} změnil stav zinkování na ZINKOVAT u {queryset.count()} beden.")
    return None

@admin.action(description="Změna stavu zinkování na POZINKOVÁNO", permissions=('change',))
def oznacit_po_zinkovani_action(modeladmin, request, queryset):
    """
    Změní stav zinkování vybraných beden z V ZINKOVNĚ na POZINKOVANO.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu zinkování na POZINKOVÁNO"):
        return None

    # kontrola, zda jsou všechny bedny v querysetu ve stavu V ZINKOVNĚ
    if queryset.exclude(zinkovat=ZinkovaniChoice.V_ZINKOVNE).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav zinkování na POZINKOVANO, ale některé bedny nejsou ve stavu V ZINKOVNĚ.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu V ZINKOVNĚ.", level=messages.ERROR)
        return None
    
    # kontrola, zda jsou všechny bedny mimo stav_bedny K_EXPEDICI a EXPEDOVANO
    if queryset.filter(stav_bedny__in=[StavBednyChoice.K_EXPEDICI, StavBednyChoice.EXPEDOVANO]).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav zinkování na POZINKOVANO, ale některé bedny jsou ve stavu K_EXPEDICI nebo EXPEDOVANO.")
        modeladmin.message_user(request, "Některé vybrané bedny jsou ve stavu K_EXPEDICI nebo EXPEDOVANO.", level=messages.ERROR)
        return None

    with transaction.atomic():
        for bedna in queryset:
            if bedna.zinkovat == ZinkovaniChoice.V_ZINKOVNE:
                bedna.zinkovat = ZinkovaniChoice.POZINKOVANO
                bedna.save()

    modeladmin.message_user(request, f"Změněno: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} změnil stav zinkování na POZINKOVANO u {queryset.count()} beden.")
    return None

@admin.action(description="Změna stavu zinkování na UVOLNĚNO", permissions=('change',))
def oznacit_uvolneno_action(modeladmin, request, queryset):
    """
    Změní stav zinkování vybraných beden z V ZINKOVNĚ a POZINKOVANO na UVOLNENO.
    """
    if _abort_if_paused_bedny(modeladmin, request, queryset, "Změna stavu zinkování na UVOLNĚNO"):
        return None

    # kontrola, zda jsou všechny bedny v querysetu ve stavu V ZINKOVNĚ a POZINKOVANO
    if queryset.exclude(zinkovat__in=[ZinkovaniChoice.V_ZINKOVNE, ZinkovaniChoice.POZINKOVANO]).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav zinkování na UVOLNĚNO, ale některé bedny nejsou ve stavu V ZINKOVNĚ nebo POZINKOVANO.")
        modeladmin.message_user(request, "Některé vybrané bedny nejsou ve stavu V ZINKOVNĚ nebo POZINKOVANO.", level=messages.ERROR)
        return None

    # kontrola, zda jsou všechny bedny mimo stav_bedny K_EXPEDICI a EXPEDOVANO
    if queryset.filter(stav_bedny__in=[StavBednyChoice.K_EXPEDICI, StavBednyChoice.EXPEDOVANO]).exists():
        logger.info(f"Uživatel {request.user} se pokusil změnit stav zinkování na UVOLNĚNO, ale některé bedny jsou ve stavu K_EXPEDICI nebo EXPEDOVANO.")
        modeladmin.message_user(request, "Některé vybrané bedny jsou ve stavu K_EXPEDICI nebo EXPEDOVANO.", level=messages.ERROR)
        return None

    with transaction.atomic():
        for bedna in queryset:
            if bedna.zinkovat in [ZinkovaniChoice.V_ZINKOVNE, ZinkovaniChoice.POZINKOVANO]:
                bedna.zinkovat = ZinkovaniChoice.UVOLNENO
                bedna.save()

    modeladmin.message_user(request, f"Změněno: {queryset.count()} beden.", level=messages.SUCCESS)
    logger.info(f"Uživatel {request.user} změnil stav zinkování na UVOLNĚNO u {queryset.count()} beden.")
    return None


# Akce pro zakázky:

@admin.action(description="Přijmout vybrané zakázky na sklad", permissions=('change',))
def prijmout_zakazku_action(modeladmin, request, queryset):
    """
    Přijme vybrané zakázky na sklad.

    Pro každou zakázku provede:
    - Kontrolu, že obsahuje alespoň jednu bednu ve stavu NEPRIJATO.
    - V jedné transakci a pod řádkovým zámkem (select_for_update) předvaliduje přechod všech beden
      ze stavu NEPRIJATO do stavu PRIJATO pomocí full_clean.
    - Pokud validace projde, uloží změnu stavu všech těchto beden na PRIJATO.

    Jednotlivé zakázky se zpracují nezávisle; pokud u některé validace selže, přeskočí se a pokračuje se další.
    """
    if not queryset.exists():
        return None

    if _abort_if_zakazky_maji_pozastavene_bedny(modeladmin, request, queryset, "Přijmout vybrané zakázky na sklad"):
        return None
    
    prijato_count = 0
    preskoceno_count = 0

    for zakazka in queryset:
        # Kontrola: v zakázce musí být alespoň jedna bedna ve stavu NEPRIJATO
        if not Bedna.objects.filter(zakazka=zakazka, stav_bedny=StavBednyChoice.NEPRIJATO).exists():
            logger.info(
                f"Uživatel {request.user} se pokusil přijmout zakázku {zakazka}, ale nemá žádnou bednu ve stavu NEPRIJATO."
            )
            modeladmin.message_user(
                request,
                f"Zakázka {zakazka} neobsahuje žádné bedny ve stavu NEPRIJATO.",
                level=messages.ERROR,
            )
            preskoceno_count += 1
            continue

        try:
            with transaction.atomic():
                bedny_qs = Bedna.objects.select_for_update().filter(
                    zakazka=zakazka,
                    stav_bedny=StavBednyChoice.NEPRIJATO,
                )
                bedny = list(bedny_qs)

                # Předvalidace všech beden
                errors = []
                for bedna in bedny:
                    original_state = bedna.stav_bedny
                    bedna.stav_bedny = StavBednyChoice.PRIJATO
                    try:
                        bedna.full_clean()
                    except ValidationError as e:
                        errors.append((bedna, e))
                    finally:
                        bedna.stav_bedny = original_state

                if errors:
                    for bedna, e in errors:
                        # Použije se e.messages (seznam chybových zpráv), aby odpadl slovník s __all__a podobně
                        logger.info(
                            f"Uživatel {request.user} se pokusil přijmout zakázku {zakazka}, ale bedna {bedna} neprošla validací: {e.messages}."
                        )
                        modeladmin.message_user(
                            request,
                            f"Nelze přijmout zakázku {zakazka}, bedna {bedna} neprošla validací: {e.messages}",
                            level=messages.ERROR,
                        )
                    preskoceno_count += 1
                    continue

                # Uložení přechodu stavů
                for bedna in bedny:
                    bedna.stav_bedny = StavBednyChoice.PRIJATO
                    bedna.save()

            prijato_count += 1

        except Exception as e:
            logger.error(
                f"Nastala chyba {e} při přijímání zakázky {zakazka}, zakázka nebyla přijata."
            )
            modeladmin.message_user(
                request,
                f"Nastala chyba {e} při přijímání zakázky {zakazka}.",
                level=messages.ERROR,
            )

    if prijato_count:
        modeladmin.message_user(
            request,
            f"Přijato na sklad: {prijato_count} zakázek.",
            level=messages.SUCCESS,
        )
        
    if preskoceno_count:
        modeladmin.message_user(
            request,
            f"Přeskočeno: {preskoceno_count} zakázek.",
            level=messages.WARNING,
        )

    return None

@admin.action(description="Expedice vybraných zakázek", permissions=('change',))
def expedice_zakazek_action(modeladmin, request, queryset):
    """
    Expeduje vybrané zakázky a jejich bedny.

    Průběh:
    1. Kontrola querysetu a zakázek.     
    2. Získání všech zákazníků, kteří mají kamiony spojené s vybranými zakázkami.
    3. Vytvoří se formulář pro výběr odběratele.  
    4. Pro každého zákazníka v querysetu:
        - Vytvoří se nový objekt `Kamion`:
            - `prijem_vydej=KamionChoice.VYDEJ`
            - `datum` dnešní datum
            - `zakaznik` nastavený na aktuálního zákazníka
            - `odberatel` zvolený odběratel z formuláře
    5. Pro každou zakázku daného zákazníka:
        - Zkontroluje se, zda všechny bedny v zakázce mají stav `K_EXPEDICI`.
        - Pokud ano, vyexpeduje celou zakázku.
        - Pro zákazníka s příznakem pouze_komplet mohou být expedovány pouze kompletní zakázky, které mají všechny bedny ve stavu `K_EXPEDICI` - kontrola v utilitě.
        - Pokud ne, vyexpeduje bedny K_EXPEDICI a vytvoří novou zakázku se stejnými daty jako původní a převede do ní bedny, které nejsou ve stavu `K_EXPEDICI`.      
        - Pokud nemá žádné bedny ve stavu `K_EXPEDICI`, zakázka se přeskočí.      
    6. Po úspěšném průběhu odešle `modeladmin.message_user` s úrovní `messages.SUCCESS`. V případě nesplnění podmínek vrátí chybu pomocí `modeladmin.message_user` s úrovní `messages.ERROR` a akce se přeruší.
    """        
    if not queryset.exists():
        return None

    if _abort_if_zakazky_maji_pozastavene_bedny(modeladmin, request, queryset, "Expedice zakázek do nového kamionu"):
        return None

    if 'apply' in request.POST:
        form = OdberatelForm(request.POST)
        if form.is_valid():
            odberatel = form.cleaned_data['odberatel']

            try:
                selected_ids = list(queryset.values_list('pk', flat=True))
                with transaction.atomic():
                    locked_zakazky_qs = Zakazka.objects.select_for_update().filter(pk__in=selected_ids)

                    if not locked_zakazky_qs.exists():
                        modeladmin.message_user(request, "Nebyla vybrána žádná zakázka.", level=messages.ERROR)
                        return None

                    if _abort_if_zakazky_maji_pozastavene_bedny(
                        modeladmin, request, locked_zakazky_qs, "Expedice zakázek do nového kamionu"
                    ):
                        return None

                    if not utilita_kontrola_zakazek(modeladmin, request, locked_zakazky_qs):
                        return None

                    locked_bedny_ke_kontrole = Bedna.objects.filter(
                        zakazka__in=locked_zakazky_qs,
                        stav_bedny=StavBednyChoice.K_EXPEDICI,
                    )
                    if not validate_bedny_pripraveny_k_expedici(modeladmin, request, locked_bedny_ke_kontrole):
                        return None

                    locked_zakaznici_ids = list(
                        {
                            pk
                            for pk in locked_zakazky_qs.values_list('kamion_prijem__zakaznik', flat=True)
                            if pk is not None
                        }
                    )
                    locked_zakaznici = Zakaznik.objects.filter(id__in=locked_zakaznici_ids)

                    result = expedice_zakazek_do_noveho_kamionu(
                        zakazky_qs=locked_zakazky_qs,
                        zakaznici=locked_zakaznici,
                        odberatel=odberatel,
                        actor=request.user,
                        today=datetime.date.today(),
                    )
            except ServiceValidationError as exc:
                modeladmin.message_user(request, str(exc), level=messages.ERROR)
                return
            except Exception as e:
                logger.error(f"Nastala chyba {e} při vytváření kamionu pro zákazníka.")
                modeladmin.message_user(request, f"Nastala chyba {e} při vytváření kamionu pro zákazníka", level=messages.ERROR)
                return

            logger.info(f"Uživatel {request.user} úspěšně expedoval zakázky do nových kamionů: {', '.join(result.created_kamiony)}.")
            modeladmin.message_user(request, f"Zakázky byly úspěšně expedovány, vytvořené kamiony výdeje {', '.join(result.created_kamiony)}.", level=messages.SUCCESS)
            return
    else:
        logger.info(f"Uživatel {request.user} expeduje zakázky do nového kamionu.")
        form = OdberatelForm()

    return render(request, 'admin/expedice_kamionu_form.html', {
        'zakazky': queryset,
        'form': form,
        'title': "Expedice zakázek nového kamionu",
        'action': "expedice_zakazek_action",
    })

@admin.action(description="Expedice vybraných zakázek do existujícího kamiónu", permissions=('change',))
def expedice_zakazek_kamion_action(modeladmin, request, queryset):
    """
    Expeduje vybrané zakázky do existujícího kamionu zákazníka.
    Průběh:
    1. Kontrola querysetu a zakázek.     
    2. Získá se zákazník, ke kterému patří všechny vybrané zakázky. Pokud zakázky patří více zákazníkům, akce se přeruší s chybou.
    3. Vytvoří se formulář pro výběr kamionu daného zákazníka.  
    4. Po odeslání formuláře:
        - Získá se zvolený kamion.
        - Pro každou zakázku daného zákazníka:
            - Zkontroluje se, zda všechny bedny v zakázce mají stav `K_EXPEDICI`.
            - Pokud ano, vyexpeduje celou zakázku.
            - Pro zákazníka s příznakem pouze_komplet mohou být expedovány pouze kompletní zakázky, které mají všechny bedny ve stavu `K_EXPEDICI` - kontrola v utilitě.
            - Pokud ne, vyexpeduje bedny K_EXPEDICI a vytvoří novou zakázku se stejnými daty jako původní a převede do ní bedny, které nejsou ve stavu `K_EXPEDICI`.      
            - Pokud nemá žádné bedny ve stavu `K_EXPEDICI`, zakázka se přeskočí.      
    5. Po úspěšném průběhu odešle `modeladmin.message_user` s úrovní `messages.SUCCESS`. V případě nesplnění podmínek vrátí chybu pomocí `modeladmin.message_user` s úrovní `messages.ERROR` a akce se přeruší.
    """
    zakaznici = queryset.values_list('kamion_prijem__zakaznik', flat=True).distinct()
    if zakaznici.count() != 1:
        logger.error(f"Uživatel {request.user} se pokusil expedovat zakázky do existujícího kamionu, ale vybrané zakázky nepatří jednomu zákazníkovi.")
        modeladmin.message_user(request, "Všechny vybrané zakázky musí patřit jednomu zákazníkovi.", level=messages.ERROR)
        return

    if _abort_if_zakazky_maji_pozastavene_bedny(modeladmin, request, queryset, "Expedice zakázek do existujícího kamionu"):
        return None

    zakaznik_id = zakaznici[0]

    if 'apply' in request.POST:
        form = VyberKamionVydejForm(request.POST, zakaznik=zakaznik_id)
        if form.is_valid():
            kamion = form.cleaned_data['kamion']
            selected_ids = list(queryset.values_list('pk', flat=True))
            with transaction.atomic():
                locked_zakazky_qs = Zakazka.objects.select_for_update().filter(pk__in=selected_ids)

                if not locked_zakazky_qs.exists():
                    modeladmin.message_user(request, "Nebyla vybrána žádná zakázka.", level=messages.ERROR)
                    return None

                locked_zakaznici = {
                    pk for pk in locked_zakazky_qs.values_list('kamion_prijem__zakaznik', flat=True) if pk is not None
                }
                if len(locked_zakaznici) != 1:
                    modeladmin.message_user(request, "Všechny vybrané zakázky musí patřit jednomu zákazníkovi.", level=messages.ERROR)
                    return None

                if _abort_if_zakazky_maji_pozastavene_bedny(
                    modeladmin, request, locked_zakazky_qs, "Expedice zakázek do existujícího kamionu"
                ):
                    return None

                if not utilita_kontrola_zakazek(modeladmin, request, locked_zakazky_qs):
                    return None

                locked_bedny_ke_kontrole = Bedna.objects.filter(
                    zakazka__in=locked_zakazky_qs,
                    stav_bedny=StavBednyChoice.K_EXPEDICI,
                )
                if not validate_bedny_pripraveny_k_expedici(modeladmin, request, locked_bedny_ke_kontrole):
                    return None

                if not utilita_expedice_zakazek(modeladmin, request, queryset, kamion):
                    return None
            logger.info(f"Uživatel {request.user} úspěšně expedoval zakázky do kamionu {kamion.cislo_dl} zákazníka {kamion.zakaznik.nazev}.")
            modeladmin.message_user(request, f"Zakázky byly úspěšně expedovány do kamionu {kamion} zákazníka {kamion.zakaznik.nazev}.", level=messages.SUCCESS)
            return
    else:
        logger.info(f"Uživatel {request.user} expeduje zakázky do existujícího kamionu zákazníka {Zakaznik.objects.get(id=zakaznik_id).nazev}.")
        form = VyberKamionVydejForm(zakaznik=zakaznik_id)

    return render(request, 'admin/expedice_zakazek_beden_form.html', {
        'zakazky': queryset,
        'form': form,
        'title': "Expedice do existujícího kamionu",
        'action': "expedice_zakazek_kamion_action",
    })

@admin.action(description="Vytisknout karty beden z vybraných zakázek")
def tisk_karet_beden_zakazek_action(modeladmin, request, queryset):
    """
    Vytvoří PDF s kartami beden ze zvolených zakázkách. Zakázky mohou být pouze od jednoho zákazníka.
    Zakázky musí obsahovat alespoň jednu bednu.
    Bedny musí mít zadanou hmotnost, zakázku a předpis.
    """
    if queryset.values_list('kamion_prijem__zakaznik', flat=True).distinct().count() != 1:
        logger.info(f"Uživatel {request.user} se pokusil tisknout karty beden z více zákazníků.")
        modeladmin.message_user(request, "Zakázky musí být od jednoho zákazníka.", level=messages.ERROR)
        return None
    
    bedny = Bedna.objects.filter(zakazka__in=queryset)

    if not bedny.exists():
        logger.info(f"Uživatel {request.user} se pokusil tisknout karty beden, ale v označených zakázkách nejsou žádné bedny.")
        modeladmin.message_user(request, "V označených zakázkách nejsou žádné bedny.", level=messages.ERROR)
        return None
    
    if _abort_if_bedna_has_not_hmotnost_zakazka_predpis(modeladmin, request, bedny, "Tisk karet beden z vybraných zakázek"):
        return None

    zakaznik_zkratka = queryset.first().kamion_prijem.zakaznik.zkratka
    if zakaznik_zkratka:
        try:
            template_paths, filename = resolve_customer_templates(
                zakaznik_zkratka=zakaznik_zkratka,
                mode="bedna",
            )
            html_path = template_paths[0]
        except ServiceValidationError as exc:
            modeladmin.message_user(request, str(exc), level=messages.ERROR)
            return None
        response = utilita_tisk_dokumentace(modeladmin, request, bedny, html_path, filename)
        logger.info(f"Uživatel {request.user} tiskne karty beden pro {bedny.count()} vybraných beden.")
        return response
    else:
        logger.error(f"Zakázka {queryset.first()} nemá přiřazeného zákazníka nebo zákazník nemá zkratku.")
        modeladmin.message_user(request, "Zakázka nemá přiřazeného zákazníka nebo zákazník nemá zkratku.", level=messages.ERROR)
        return None

@admin.action(description="Vytisknout KKK z vybraných zakázek")
def tisk_karet_kontroly_kvality_zakazek_action(modeladmin, request, queryset):
    """
    Vytvoří PDF s kartami kontroly kvality ze zvolených zakázkách. Zakázky musí být od jednoho zákazníka.
    Vybrané zakázky musí obsahovat alespoň jednu bednu.
    Bedny musí mít zadanou hmotnost, zakázku a předpis.
    """
    if queryset.values_list('kamion_prijem__zakaznik', flat=True).distinct().count() != 1:
        logger.info(f"Uživatel {request.user} se pokusil tisknout karty beden z více zákazníků.")
        modeladmin.message_user(request, "Zakázky musí být od jednoho zákazníka.", level=messages.ERROR)
        return None
    
    bedny = Bedna.objects.filter(zakazka__in=queryset)

    if not bedny.exists():
        logger.info(f"Uživatel {request.user} se pokusil tisknout karty kontroly kvality, ale v označených zakázkách nejsou žádné bedny.")
        modeladmin.message_user(request, "V označených zakázkách nejsou žádné bedny.", level=messages.ERROR)
        return None

    if _abort_if_bedna_has_not_hmotnost_zakazka_predpis(modeladmin, request, bedny, "Tisk karet kontroly kvality z vybraných zakázek"):
        return None
    
    zakaznik_zkratka = queryset.first().kamion_prijem.zakaznik.zkratka
    if zakaznik_zkratka:
        try:
            template_paths, filename = resolve_customer_templates(
                zakaznik_zkratka=zakaznik_zkratka,
                mode="kkk",
            )
            html_path = template_paths[0]
        except ServiceValidationError as exc:
            modeladmin.message_user(request, str(exc), level=messages.ERROR)
            return None
        response = utilita_tisk_dokumentace(modeladmin, request, bedny, html_path, filename)
        logger.info(f"Uživatel {request.user} tiskne karty kontroly kvality pro {bedny.count()} vybraných beden.")
        return response
    else:
        logger.error(f"Zakázka {queryset.first()} nemá přiřazeného zákazníka nebo zákazník nemá zkratku.")
        modeladmin.message_user(request, "Zakázka nemá přiřazeného zákazníka nebo zákazník nemá zkratku.", level=messages.ERROR)
        return None

@admin.action(description="Vrácení vybraných zakázek z expedice", permissions=('change',))
def vratit_zakazky_z_expedice_action(modeladmin, request, queryset):
    """
    Vrátí vybrané zakázky z expedice a pokud jsou z oddělené zakázky a původní zakázka není ještě expedována, tak bedny
    z této zakázky vrátí zpět do původní zakázky.
    
    Průběh:
    1. Pro každou zakázku v querysetu se zkontroluje, zda je expedovana (expedovano=True) a zda jsou všechny bedny ve stavu EXPEDOVANO.
        pokud ne, zakázka se přeskočí a zobrazí se chybová zpráva pomocí `messages.error`.
    2. Zjistí se, zda má zakázka původní zakázku (fk puvodni_zakazka) - tedy zda byla zakázka oddělena od kořenové zakázky při expedici.
        a) Pokud nemá anebo pokud má, ale tato kořenová zakázka už byla expedována (puvodni_zakazka.expedovano=True),
        zakázka se obnoví do původního stavu před expedicí:
            - Nastaví se expedovano=False a kamion_vydej=None.
            - Všechny bedny v zakázce se převedou na stav K_EXPEDICI.
        b) Pokud má a tato kořenová zakázka ještě nebyla expedována (puvodni_zakazka.expedovano=False),
        bedny se zakázky vrátí zpět do původní zakázky a aktuální zakázka se smaže:
            - Všechny bedny v aktuální zakázce se převedou na stav K_EXPEDICI a přesunou se do původní zakázky.
            - Zkontroluje se, zda má aktuální zakázka nějaké bedny, pokud ne, pokračuje se dalším krokem.
            - Pokud má, zobrazí se chybová zpráva pomocí `messages.error`, že nelze smazat zakázku, protože obsahuje bedny.
            - Jinak se aktuální zakázka smaže.
    3. Po úspěšném průběhu odešle `messages.success`.
    """
    uspely = 0

    for zakazka in queryset:
        try:
            with transaction.atomic():
                locked_zakazka = (
                    Zakazka.objects
                    .select_for_update()
                    .get(pk=zakazka.pk)
                )

                if not locked_zakazka.expedovano:
                    logger.info(
                        f"Uživatel {request.user} se pokusil vrátit zakázku {locked_zakazka}, ale ta není vyexpedována."
                    )
                    modeladmin.message_user(
                        request,
                        f"Zakázka {locked_zakazka} není vyexpedována.",
                        level=messages.ERROR,
                    )
                    continue

                locked_bedny_qs = Bedna.objects.select_for_update().filter(zakazka=locked_zakazka)
                list(locked_bedny_qs.order_by('pk').values_list('pk', flat=True))
                try:
                    validate_bedny_pro_expedici(locked_bedny_qs)
                except ServiceValidationError as exc:
                    modeladmin.message_user(request, str(exc), level=messages.ERROR)
                    continue
                if locked_bedny_qs.exclude(stav_bedny=StavBednyChoice.EXPEDOVANO).exists():
                    logger.error(
                        f"Uživatel {request.user} se pokusil vrátit zakázku {locked_zakazka}, ale ne všechny bedny jsou ve stavu EXPEDOVANO."
                    )
                    modeladmin.message_user(
                        request,
                        f"Zakázku {locked_zakazka} nelze vrátit: některé bedny nejsou ve stavu EXPEDOVANO.",
                        level=messages.ERROR,
                    )
                    continue

                puvodni_zakazka = None
                if locked_zakazka.puvodni_zakazka_id:
                    puvodni_zakazka = (
                        Zakazka.objects
                        .select_for_update()
                        .filter(pk=locked_zakazka.puvodni_zakazka_id)
                        .first()
                    )

                # Varianta A: žádná původní zakázka, nebo byla už expedována – obnovíme aktuální zakázku
                if puvodni_zakazka is None or puvodni_zakazka.expedovano:
                    locked_zakazka.expedovano = False
                    locked_zakazka.kamion_vydej = None
                    locked_zakazka._history_user = request.user
                    locked_zakazka._change_reason = 'Vrácení zakázky z expedice.'
                    locked_zakazka.save(update_fields=["expedovano", "kamion_vydej"])
                    update_queryset_with_history(
                        locked_bedny_qs, user=request.user,
                        change_reason='Vrácení zakázky z expedice: bedna K expedici.',
                        stav_bedny=StavBednyChoice.K_EXPEDICI,
                        pozice=None,
                    )
                    uspely += 1
                    logger.info(
                        f"Uživatel {request.user} úspěšně vrátil zakázku {locked_zakazka} z expedice do původního stavu."
                    )
                    continue

                # Varianta B: existuje původní zakázka, která ještě není expedována – přesuneme bedny zpět
                update_queryset_with_history(
                    locked_bedny_qs, user=request.user,
                    change_reason=(
                        'Vrácení z expedice do původní zakázky '
                        f'(ID {puvodni_zakazka.pk}).'
                    ),
                    stav_bedny=StavBednyChoice.K_EXPEDICI,
                    zakazka=puvodni_zakazka,
                    pozice=None,
                )

                if Bedna.objects.filter(zakazka=locked_zakazka).exists():
                    logger.error(
                        f"Uživatel {request.user} nemůže smazat zakázku {locked_zakazka}, protože v ní stále jsou bedny."
                    )
                    modeladmin.message_user(
                        request,
                        f"Nelze smazat zakázku {locked_zakazka}, protože stále obsahuje bedny.",
                        level=messages.ERROR,
                    )
                    continue

                locked_zakazka._history_user = request.user
                locked_zakazka._change_reason = 'Vrácení beden do původní zakázky po expedici.'
                locked_zakazka.delete()
                uspely += 1
                logger.info(
                    f"Uživatel {request.user} vrátil bedny ze zakázky {locked_zakazka} do původní zakázky {puvodni_zakazka} a zakázku smazal."
                )
        except Exception as e:
            logger.error(
                f"Nastala chyba {e} při vracení zakázky {getattr(zakazka, 'pk', '?')} z expedice."
            )
            modeladmin.message_user(
                request,
                f"Zakázku {zakazka} se nepodařilo vrátit z expedice kvůli neočekávané chybě.",
                level=messages.ERROR,
            )
            continue

    if uspely:
        modeladmin.message_user(
            request,
            f"Úspěšně vráceno z expedice: {uspely} zakázek.",
            level=messages.SUCCESS,
        )

# Akce pro kamiony:

@admin.action(description="Importovat chemická měření beden", permissions=('change',))
def import_chemickych_mereni_action(modeladmin, request, queryset):
    """Načte a po potvrzení importuje JSONy měření pro jeden kamion příjem."""
    count = queryset.count()
    if count != 1:
        modeladmin.message_user(
            request,
            f"Vyberte právě jeden kamion (vybráno: {count}).",
            level=messages.ERROR,
        )
        return

    kamion = queryset.select_related('zakaznik').first()
    if kamion.prijem_vydej != KamionChoice.PRIJEM:
        modeladmin.message_user(
            request,
            "Import chemických měření je možný pouze pro kamion příjem.",
            level=messages.ERROR,
        )
        return
    if not Bedna.objects.filter(zakazka__kamion_prijem=kamion).exists():
        modeladmin.message_user(
            request,
            "Vybraný kamion neobsahuje žádné bedny.",
            level=messages.ERROR,
        )
        return

    vanta_probe = probe_vanta_exports()
    preview = build_chemistry_import_preview(kamion)
    if request.POST.get('confirm_chemistry_import'):
        if vanta_probe.blocks_import:
            modeladmin.message_user(
                request,
                vanta_probe.message,
                level=messages.ERROR,
            )
        elif preview.errors:
            modeladmin.message_user(
                request,
                "Import nebyl proveden, protože aktuální náhled obsahuje chyby.",
                level=messages.ERROR,
            )
        else:
            try:
                result = apply_chemistry_import(preview)
            except ChemistryImportError as exc:
                modeladmin.message_user(request, str(exc), level=messages.ERROR)
            else:
                modeladmin.message_user(
                    request,
                    f"Chemická měření byla aktualizována pro {result.updated_count} beden; "
                    f"beze změny zůstalo {result.unchanged_count} beden a bylo zpracováno "
                    f"{result.processed_file_count} JSONů.",
                    level=messages.SUCCESS,
                )
                for archive_error in result.archive_errors:
                    modeladmin.message_user(request, archive_error, level=messages.ERROR)
                logger.info(
                    f"Uživatel {request.user} importoval chemická měření pro kamion {kamion} "
                    f"({result.updated_count} aktualizovaných beden, {result.unchanged_count} beze změny, {result.processed_file_count} JSONů, {len(result.archive_errors)} chyb archivace).",
                )
                return redirect(reverse('admin:orders_kamion_changelist'))

    context = {
        **modeladmin.admin_site.each_context(request),
        'opts': modeladmin.model._meta,
        'title': f'Import chemických měření – {kamion}',
        'kamion': kamion,
        'preview': preview,
        'vanta_probe': vanta_probe,
        'can_confirm_import': preview.can_import and not vanta_probe.blocks_import,
        'action_name': 'import_chemickych_mereni_action',
        'action_checkbox_name': helpers.ACTION_CHECKBOX_NAME,
        'changelist_url': reverse('admin:orders_kamion_changelist'),
        'back_url': kamion.get_admin_url(),
    }
    request.current_app = modeladmin.admin_site.name
    return TemplateResponse(
        request,
        'admin/orders/kamion/import_chemickych_mereni.html',
        context,
    )

@admin.action(description="Importovat dodací list pro vybraný kamion příjem bez zakázek", permissions=('change',))
def import_kamionu_action(modeladmin, request, queryset):
    """
    Importuje dodací list pro vybraný kamion.
    Předpokládá, že je vybrán pouze jeden kamion a to kamion s příznakem příjem.
    Pokud je vybráno více kamionů, zobrazí se chybová zpráva.
    V tuto chvíli je import pouze pro zákazníka EUR a SPX.
    """
    # Pokud je vybráno více kamionů, zobrazí se chybová zpráva
    if queryset.count() != 1:
        logger.info(f"Uživatel {request.user} se pokusil importovat kamion, ale vybral více než jeden kamion.")
        modeladmin.message_user(request, "Vyber pouze jeden kamion.", level=messages.ERROR)
        return
    kamion = queryset.first()
    # Zkontroluje, zda je kamion s příznakem příjem
    if kamion.prijem_vydej != KamionChoice.PRIJEM:
        logger.info(f"Uživatel {request.user} se pokusil importovat kamion {kamion.cislo_dl}, ale není to kamion s příznakem příjem.")
        modeladmin.message_user(request, "Import je možný pouze pro kamiony příjem.", level=messages.ERROR)
        return
    # Zkontroluje, zda ke kamionu ještě nejsou přiřazeny žádné zakázky
    if kamion.zakazky_prijem.exists():
        logger.info(f"Uživatel {request.user} se pokusil importovat kamion {kamion.cislo_dl}, ale kamion již obsahuje zakázky.")
        modeladmin.message_user(request, "Kamion již obsahuje zakázky, nelze provést import.", level=messages.ERROR)
        return
    # Import pro zákazníky EUR a SPX, pro ostatní zákazníky zatím není import umožněn
    if kamion.zakaznik.zkratka in ["EUR", "SPX"]:
        logger.info(f"Uživatel {request.user} importuje kamion {kamion.cislo_dl} pro zákazníka {kamion.zakaznik.zkratka}.")
        return redirect(f'./import-zakazek/?kamion={kamion.pk}')
    else:
        # Pokud není pro zákazníka zatím import umožněn, zobrazí se chybová zpráva
        logger.info(f"Uživatel {request.user} se pokusil importovat kamion {kamion.cislo_dl}, ale pro zákazníka {kamion.zakaznik.zkratka} zatím není import umožněn.")
        modeladmin.message_user(request, f"Import není zatím umožněn pro zákazníka {kamion.zakaznik.zkratka}.", level=messages.ERROR)
        return
    
@admin.action(description="Přijmout kamion na sklad", permissions=('change',))
def prijmout_kamion_action(modeladmin, request, queryset):
    """
    Přijme vybraný kamion na sklad.
    Předpokládá, že je vybrán pouze jeden kamion a to kamion s příznakem příjem, který obsahuje aspoň 
    jednu bednu ve stavu bedny NEPRIJATO. Převede všechny bedny ze stavu NEPRIJATO do stavu PRIJATO.
    Pokud je vybráno více kamionů, zobrazí se chybová zpráva.
    """
    # Pokud je vybráno více kamionů, zobrazí se chybová zpráva
    if queryset.count() != 1:
        logger.info(f"Uživatel {request.user} se pokusil přijmout kamion, ale vybral více než jeden kamion.")
        modeladmin.message_user(request, "Vyber pouze jeden kamion.", level=messages.ERROR)
        return
    kamion = queryset.first()
    # Zkontroluje, zda je kamion s příznakem příjem
    if kamion.prijem_vydej != KamionChoice.PRIJEM:
        logger.info(f"Uživatel {request.user} se pokusil přijmout kamion {kamion.cislo_dl}, ale není to kamion s příznakem příjem.")
        modeladmin.message_user(request, "Přijmout kamion je možné pouze u kamionů příjem.", level=messages.ERROR)
        return

    if _abort_if_kamiony_maji_pozastavene_bedny(modeladmin, request, queryset, "Přijmout kamion na sklad"):
        return
    # Zkontroluje, zda kamion obsahuje aspoň jednu bednu ve stavu NEPRIJATO
    if not Bedna.objects.filter(zakazka__kamion_prijem=kamion, stav_bedny=StavBednyChoice.NEPRIJATO).exists():
        logger.info(f"Uživatel {request.user} se pokusil přijmout kamion {kamion.cislo_dl}, ale neobsahuje žádné bedny ve stavu NEPRIJATO.")
        modeladmin.message_user(request, "Kamion neobsahuje žádné bedny ve stavu NEPRIJATO.", level=messages.ERROR)
        return
    # Předvalidace a uložení v jedné transakci pod řádkovým zámkem
    with transaction.atomic():
        bedny_qs = Bedna.objects.select_for_update().filter(
            zakazka__kamion_prijem=kamion,
            stav_bedny=StavBednyChoice.NEPRIJATO,
        )
        bedny = list(bedny_qs)

        # Nejprve všechny zvalidovat pro přechod do PRIJATO
        errors = []
        for bedna in bedny:
            original_state = bedna.stav_bedny
            bedna.stav_bedny = StavBednyChoice.PRIJATO
            try:
                bedna.full_clean()
            except ValidationError as e:
                errors.append((bedna, e))
            finally:
                bedna.stav_bedny = original_state

        if errors:
            # Použije se e.messages (seznam chybových zpráv), aby odpadl slovník s __all__a podobně
            for bedna, e in errors:
                logger.info(
                    f"Uživatel {request.user} se pokusil přijmout kamion {kamion.cislo_dl}, ale bedna {bedna} neprošla validací: {e.messages}."
                )
                modeladmin.message_user(
                    request,
                    f"Nelze přijmout kamion, bedna {bedna} neprošla validací: {e.messages}",
                    level=messages.ERROR,
                )
            return

        # Vše OK – proveď přechod stavu a ulož všechny
        for bedna in bedny:
            try:
                bedna.stav_bedny = StavBednyChoice.PRIJATO
                bedna.save()
            except Exception as e:
                logger.error(
                    f"Nastala chyba {e} při přijímání bedny {bedna} z kamionu {kamion.cislo_dl}, kamion nebyl přijat."
                )
                modeladmin.message_user(
                    request,
                    f"Nastala chyba {e} při přijímání bedny {bedna} z kamionu {kamion.cislo_dl}.",
                    level=messages.ERROR,
                )
                return
            
    logger.info(f"Uživatel {request.user} přijal kamion {kamion} na sklad.")
    modeladmin.message_user(request, f"Kamion {kamion} byl přijat na sklad.", level=messages.SUCCESS)
    return

@admin.action(description="Vytisknout dodací list vybraného kamionu výdej")
def tisk_dodaciho_listu_kamionu_action(modeladmin, request, queryset):
    """
    Vytiskne dodací list pro vybraný kamion do PDF.
    Předpokládá, že je vybrán pouze jeden kamion a to kamion s příznakem výdej.
    Pokud je vybráno více kamionů, zobrazí se chybová zpráva.
    """
    # Pokud je vybráno více kamionů, zobrazí se chybová zpráva
    if queryset.count() != 1:
        logger.info(f"Uživatel {request.user} se pokusil tisknout dodací list, ale vybral více než jeden kamion.")
        modeladmin.message_user(request, "Vyberte pouze jeden kamion.", level=messages.ERROR)
        return
    kamion = queryset.first()
    # Zkontroluje, zda je kamion s příznakem výdej
    if kamion.prijem_vydej != KamionChoice.VYDEJ:
        logger.info(f"Uživatel {request.user} se pokusil tisknout dodací list kamionu {kamion.cislo_dl}, ale není to kamion s příznakem výdej.")
        modeladmin.message_user(request, "Tisk DL je možný pouze pro kamiony výdej.", level=messages.ERROR)
        return

    zakaznik_zkratka = kamion.zakaznik.zkratka
    if zakaznik_zkratka:
        logger.info(f"Uživatel {request.user} tiskne dodací list kamionu {kamion.cislo_dl} pro zákazníka {zakaznik_zkratka}.")
        return HttpResponseRedirect(reverse('dodaci_list_kamion_vydej_pdf', args=[kamion.pk]))
    logger.error(f"Kamion {kamion} nemá přiřazeného zákazníka nebo zákazník nemá zkratku.")
    modeladmin.message_user(request, "Kamion nemá přiřazeného zákazníka nebo zákazník nemá zkratku.", level=messages.ERROR)
    return None


@admin.action(description="Vytisknout certifikát 3.1 kamionu výdej – SPX")
def tisk_protokolu_kamionu_vydej_action(modeladmin, request, queryset):
    """
    Ověří podklady z kontrol beden a otevře certifikát 3.1 výdeje SPX.
    """
    if queryset.count() != 1:
        logger.info(
            f"Uživatel {getattr(request, 'user', None)} se pokusil tisknout protokol kamionu výdej, ale vybral více než jednu položku."
        )
        modeladmin.message_user(request, "Vyberte pouze jeden kamion.", level=messages.ERROR)
        return None

    kamion = queryset.first()
    if kamion.prijem_vydej != KamionChoice.VYDEJ:
        logger.info(
            f"Uživatel {getattr(request, 'user', None)} se pokusil tisknout protokol pro kamion {kamion}, ale kamion není typu výdej.",
        )
        modeladmin.message_user(request, "Tisk protokolu je možný pouze pro kamiony výdej.", level=messages.ERROR)
        return None

    try:
        build_spx_certificate_rows(kamion)
    except ServiceValidationError as exc:
        modeladmin.message_user(request, str(exc), level=messages.ERROR)
        return None

    # Přesměrujeme na GET endpoint, aby stažení z vieweru fungovalo (admin akce je POST).
    url = reverse('protokol_kamion_vydej_pdf', args=[kamion.pk])
    return HttpResponseRedirect(url)

@admin.action(description='Exportovat podklady pro OMEGU', permissions=('view',))
def export_omega_action(modeladmin, request, queryset):
    if queryset.count() != 1:
        modeladmin.message_user(request, 'Vyberte pouze jeden kamion.', level=messages.ERROR)
        return None
    kamion = queryset.select_related('zakaznik').first()
    if not modeladmin.has_view_permission(request, kamion):
        raise PermissionDenied
    try:
        note = build_omega_delivery_note(kamion)
    except ServiceValidationError as exc:
        modeladmin.message_user(request, str(exc), level=messages.ERROR)
        return None
    if 'omega_download' in request.POST:
        filename = f'omega_{kamion.zakaznik.zkratka.lower()}_{slugify(note.number)}.txt'
        response = HttpResponse(note.to_bytes(), content_type='text/plain; charset=windows-1250')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        response['Cache-Control'] = 'private, no-store'
        logger.info('Uživatel %s exportoval podklad OMEGA pro kamion %s: %s položek.',
                    request.user, kamion.pk, len(note.lines))
        return response
    context = {
        **modeladmin.admin_site.each_context(request),
        'title': f'Export podkladů pro OMEGU — {kamion.zakaznik.zkratka}',
        'opts': modeladmin.model._meta,
        'kamion': kamion, 'note': note,
        'customer_code': kamion.zakaznik.zkratka,
        'action_checkbox_name': helpers.ACTION_CHECKBOX_NAME,
    }
    response = TemplateResponse(request, 'admin/orders/kamion/omega_export.html', context)
    response['Cache-Control'] = 'private, no-store'
    return response


@admin.action(description="Vytisknout proforma fakturu vybraného kamionu výdej")
def tisk_proforma_faktury_kamionu_action(modeladmin, request, queryset):
    """
    Vytiskne proforma fakturu pro vybraný kamion do PDF.
    Předpokládá, že je vybrán pouze jeden kamion a to kamion s příznakem výdej.
    Pokud je vybráno více kamionů, zobrazí se chybová zpráva.
    Pokud kamion nemá přiřazeného zákazníka nebo zákazník nemá zkratku, zobrazí se chybová zpráva.
    Validuje ceny na zakázkách kamionu před tiskem. Pokud jsou neplatné ceny, zobrazí se chybová zpráva.
    Podle příznaku zákazníka proforma_po_bednach se vybere šablona pro tisk po bednách nebo po zakázkách.
    """
    # Pokud je vybráno více kamionů, zobrazí se chybová zpráva
    if queryset.count() != 1:
        logger.info(f"Uživatel {request.user} se pokusil tisknout proforma fakturu, ale vybral více než jeden kamion.")
        modeladmin.message_user(request, "Vyberte pouze jeden kamion.", level=messages.ERROR)
        return
    kamion = queryset.first()
    # Zkontroluje, zda je kamion s příznakem výdej
    if kamion.prijem_vydej != KamionChoice.VYDEJ:
        logger.info(f"Uživatel {request.user} se pokusil tisknout proforma fakturu kamionu {kamion.cislo_dl}, ale není to kamion s příznakem výdej.")
        modeladmin.message_user(request, "Tisk proforma faktury je možný pouze pro kamiony výdej.", level=messages.ERROR)
        return

    zakaznik_zkratka = kamion.zakaznik.zkratka
    if zakaznik_zkratka:
        validation_errors = _validate_proforma_pricing(kamion)
        if validation_errors:
            joined = '; '.join(validation_errors)
            logger.warning(
                f"Proforma faktura pro kamion {kamion.cislo_dl or kamion} nelze vytisknout kvůli neplatným cenám: {joined}",
            )
            modeladmin.message_user(
                request,
                f"Nelze tisknout proforma fakturu: {joined}",
                level=messages.ERROR,
            )
            return None
        logger.info(f"Uživatel {request.user} tiskne proforma fakturu kamionu {kamion.cislo_dl} pro zákazníka {zakaznik_zkratka}.")
        return HttpResponseRedirect(reverse('proforma_kamion_vydej_pdf', args=[kamion.pk]))


@admin.action(description="Vytisknout karty beden z vybraného kamionu příjem se zakázkami")
def tisk_karet_beden_kamionu_action(modeladmin, request, queryset):
    """
    Vytvoří PDF s kartami beden z vybraného kamionu.
    Musí být vybrán pouze jeden kamion, jinak se zobrazí chybová zpráva.
    Musí se jednat o kamion s příznakem příjem, jinak se zobrazí chybová zpráva.
    Tisknou se pouze karty beden, které nejsou již expedovány.
    Bedny musí mít zadanou hmotnost, zakázku a předpis.
    """
    if queryset.count() != 1:
        logger.info(f"Uživatel {request.user} se pokusil tisknout karty beden, ale vybral více než jeden kamion.")
        modeladmin.message_user(request, "Vyberte pouze jeden kamion.", level=messages.ERROR)
        return None
    if queryset.first().prijem_vydej != KamionChoice.PRIJEM:
        logger.info(f"Uživatel {request.user} se pokusil tisknout karty beden kamionu {queryset.first().cislo_dl}, ale není to kamion s příznakem příjem.")
        modeladmin.message_user(request, "Tisk karet beden je možný pouze pro kamiony příjem.", level=messages.ERROR)
        return None
    bedny = Bedna.objects.filter(zakazka__kamion_prijem__in=queryset).exclude(stav_bedny=StavBednyChoice.EXPEDOVANO)

    if not bedny.exists():
        logger.info(f"Uživatel {request.user} se pokusil tisknout karty beden, ale v označeném kamionu nejsou žádné bedny skladem.")
        modeladmin.message_user(request, "V označeném kamionu nejsou žádné bedny skladem.", level=messages.ERROR)
        return None
    
    if _abort_if_bedna_has_not_hmotnost_zakazka_predpis(modeladmin, request, bedny, "Tisk karet beden z vybraného kamionu příjem se zakázkami"):
        return None

    zakaznik_zkratka = queryset.first().zakaznik.zkratka
    if zakaznik_zkratka:
        try:
            template_paths, filename = resolve_customer_templates(
                zakaznik_zkratka=zakaznik_zkratka,
                mode="bedna",
            )
            html_path = template_paths[0]
        except ServiceValidationError as exc:
            modeladmin.message_user(request, str(exc), level=messages.ERROR)
            return None
        response = utilita_tisk_dokumentace(modeladmin, request, bedny, html_path, filename)
        logger.info(f"Uživatel {request.user} tiskne karty beden pro {bedny.count()} vybraných beden.")
        return response
    else:
        logger.error(f"Kamion {queryset.first()} nemá přiřazeného zákazníka nebo zákazník nemá zkratku.")
        modeladmin.message_user(request, "Kamion nemá přiřazeného zákazníka nebo zákazník nemá zkratku.", level=messages.ERROR)
        return None

@admin.action(description="Vytisknout karty bedny + KKK z vybraného kamionu příjem se zakázkami")
def tisk_karet_bedny_a_kontroly_kamionu_action(modeladmin, request, queryset):
    """
    Vytvoří PDF, kde má každá bedna z vybraného kamionu svoji kartu a navazující kartu kontroly kvality.
    Musí být vybrán pouze jeden kamion příjem.
    Tisknou se pouze karty beden, které nejsou již expedovány.
    Bedny musí mít zadanou hmotnost, zakázku a předpis.
    """
    if queryset.count() != 1:
        logger.info(f"Uživatel {request.user} se pokusil tisknout kombinované karty beden, ale vybral více než jeden kamion.")
        modeladmin.message_user(request, "Vyberte pouze jeden kamion.", level=messages.ERROR)
        return None

    kamion = queryset.first()
    if kamion.prijem_vydej != KamionChoice.PRIJEM:
        logger.info(
            f"Uživatel {request.user} se pokusil tisknout kombinované karty beden kamionu {kamion.cislo_dl}, "
            "ale není to kamion s příznakem příjem."
        )
        modeladmin.message_user(request, "Tisk kombinovaných karet je možný pouze pro kamiony příjem.", level=messages.ERROR)
        return None

    bedny = Bedna.objects.filter(zakazka__kamion_prijem=kamion).exclude(stav_bedny=StavBednyChoice.EXPEDOVANO)

    if not bedny.exists():
        logger.info(f"Uživatel {request.user} se pokusil tisknout kombinované karty beden, ale v označeném kamionu nejsou žádné bedny skladem.")
        modeladmin.message_user(request, "V označeném kamionu nejsou žádné bedny skladem.", level=messages.ERROR)
        return None

    if _abort_if_bedna_has_not_hmotnost_zakazka_predpis(
        modeladmin,
        request,
        bedny,
        "Tisk kombinovaných karet z vybraného kamionu příjem se zakázkami",
    ):
        return None

    zakaznik_zkratka = kamion.zakaznik.zkratka
    if zakaznik_zkratka:
        try:
            html_paths, filename = resolve_customer_templates(
                zakaznik_zkratka=zakaznik_zkratka,
                mode="kombi",
            )
        except ServiceValidationError as exc:
            modeladmin.message_user(request, str(exc), level=messages.ERROR)
            return None
        response = utilita_tisk_dokumentace_sablony(modeladmin, request, bedny, html_paths, filename)
        if response:
            logger.info(f"Uživatel {request.user} tiskne kombinované karty bedny+KKK pro {bedny.count()} beden z kamionu {kamion}.")
        return response

    logger.error(f"Kamion {kamion} nemá přiřazeného zákazníka nebo zákazník nemá zkratku.")
    modeladmin.message_user(request, "Kamion nemá přiřazeného zákazníka nebo zákazník nemá zkratku.", level=messages.ERROR)
    return None

@admin.action(description="Vytisknout KKK z vybraného kamionu příjem se zakázkami")
def tisk_karet_kontroly_kvality_kamionu_action(modeladmin, request, queryset):
    """
    Vytvoří PDF s kartami kontroly kvality z vybraného kamionu.
    Musí být vybrán pouze jeden kamion, jinak se zobrazí chybová zpráva.
    Musí se jednat o kamion s příznakem příjem, jinak se zobrazí chybová zpráva.
    Tisknou se pouze karty beden, které nejsou již expedovány.
    Bedny musí mít zadanou hmotnost, zakázku a předpis.
    """
    if queryset.count() != 1:
        logger.info(f"Uživatel {request.user} se pokusil tisknout karty kontroly kvality, ale vybral více než jeden kamion.")
        modeladmin.message_user(request, "Vyberte pouze jeden kamion.", level=messages.ERROR)
        return None
    
    if queryset.first().prijem_vydej != KamionChoice.PRIJEM:
        logger.info(f"Uživatel {request.user} se pokusil tisknout karty kontroly kvality kamionu {queryset.first().cislo_dl}, ale není to kamion s příznakem příjem.")
        modeladmin.message_user(request, "Tisk karet beden je možný pouze pro kamiony příjem.", level=messages.ERROR)
        return None
    
    bedny = Bedna.objects.filter(zakazka__kamion_prijem__in=queryset).exclude(stav_bedny=StavBednyChoice.EXPEDOVANO)
    
    if not bedny.exists():
        logger.info(f"Uživatel {request.user} se pokusil tisknout karty kontroly kvality, ale v označeném kamionu nejsou žádné bedny.")
        modeladmin.message_user(request, "V označeném kamionu nejsou žádné bedny.", level=messages.ERROR)
        return None
    
    if _abort_if_bedna_has_not_hmotnost_zakazka_predpis(modeladmin, request, bedny, "Tisk karet kontroly kvality z vybraného kamionu příjem se zakázkami"):
        return None
    
    zakaznik_zkratka = queryset.first().zakaznik.zkratka
    if zakaznik_zkratka:
        try:
            template_paths, filename = resolve_customer_templates(
                zakaznik_zkratka=zakaznik_zkratka,
                mode="kkk",
            )
            html_path = template_paths[0]
        except ServiceValidationError as exc:
            modeladmin.message_user(request, str(exc), level=messages.ERROR)
            return None
        response = utilita_tisk_dokumentace(modeladmin, request, bedny, html_path, filename)
        logger.info(f"Uživatel {request.user} tiskne karty kontroly kvality pro {bedny.count()} vybraných beden.")
        return response
    else:
        logger.error(f"Kamion {queryset.first()} nemá přiřazeného zákazníka nebo zákazník nemá zkratku.")
        modeladmin.message_user(request, "Kamion nemá přiřazeného zákazníka nebo zákazník nemá zkratku.", level=messages.ERROR)
        return None

@admin.action(description="Vytisknout seznam beden ke kontrole hmotnosti", permissions=('view',))
def tisk_vazniho_seznamu_kamionu_action(modeladmin, request, queryset):
    kamiony = list(queryset.select_related('zakaznik')[:2])
    if len(kamiony) != 1:
        modeladmin.message_user(request, "Vyberte právě jeden kamion.", level=messages.ERROR)
        return None

    kamion = kamiony[0]
    if kamion.prijem_vydej != KamionChoice.PRIJEM:
        modeladmin.message_user(request, "Pro tisk seznamu vyberte kamion příjem.", level=messages.ERROR)
        return None

    bedny = list(
        Bedna.objects.filter(zakazka__kamion_prijem=kamion)
        .exclude(stav_bedny=StavBednyChoice.EXPEDOVANO)
        .select_related('zakazka')
        .annotate(vazni_hmotnost_brutto=F('hmotnost') + F('tara'))
        .order_by('cislo_bedny')
    )
    if not bedny:
        modeladmin.message_user(request, "Ve vybraném kamionu nejsou žádné bedny k vážení.", level=messages.ERROR)
        return None

    html = render_to_string('orders/print/vazni_seznam_kamionu.html', {
        'kamion': kamion,
        'bedny': bedny,
        'generated_at': timezone.now(),
        'printed_by': _resolve_user_name(request.user),
    })
    response = HttpResponse(HTML(string=html).write_pdf(), content_type='application/pdf')
    response['Content-Disposition'] = f'inline; filename="kontrola_hmotnosti_beden_kamion_{kamion.pk}.pdf"'
    return response


@admin.action(description="Tisk přehledu zakázek z vybraného kamionu příjem")
def tisk_prehledu_zakazek_kamionu_action(modeladmin, request, queryset):
    """
    Vytvoří PDF s přehledem zakázek z vybraného kamionu pro potřeby kontroly kvality.
    Musí být vybrán pouze jeden kamion, jinak se zobrazí chybová zpráva.
    Musí se jednat o kamion s příznakem příjem, jinak se zobrazí chybová zpráva.     
    Tiskne se vždy přehled všech zakázek v kamionu, i těch, které jsou již expedovány.
    Pokud jsou v kamionu bedny nepřijaté, zobrazí se chybová zpráva a tisk se přeruší.
    """
    if queryset.count() != 1:
        logger.info(f"Uživatel {request.user} se pokusil tisknout přehled zakázek, ale vybral více než jeden kamion.")
        modeladmin.message_user(request, "Vyberte pouze jeden kamion.", level=messages.ERROR)
        return None
    
    kamion = queryset.first()
    if kamion.prijem_vydej != KamionChoice.PRIJEM:
        logger.info(f"Uživatel {request.user} se pokusil tisknout přehled zakázek kamionu {kamion.cislo_dl}, ale není to kamion s příznakem příjem.")
        modeladmin.message_user(request, "Tisk přehledu zakázek je možný pouze pro kamiony příjem.", level=messages.ERROR)
        return None

    zakaznik_zkratka = kamion.zakaznik.zkratka
    if not zakaznik_zkratka:
        logger.error(f"Kamion {kamion} nemá přiřazeného zákazníka nebo zákazník nemá zkratku.")
        modeladmin.message_user(request, f"Kamion {kamion} nemá přiřazeného zákazníka nebo zákazník nemá zkratku.", level=messages.ERROR)
        return None

    bedny = Bedna.objects.filter(zakazka__kamion_prijem=kamion)
    if not bedny.exists():
        logger.info(f"Uživatel {request.user} se pokusil tisknout přehled zakázek, ale v označeném kamionu nejsou žádné bedny.")
        modeladmin.message_user(request, "V označeném kamionu nejsou žádné bedny.", level=messages.ERROR)
        return None
    
    if bedny.filter(stav_bedny=StavBednyChoice.NEPRIJATO).exists():
        logger.info(f"Uživatel {request.user} se pokusil tisknout přehled zakázek kamionu {kamion}, ale některé bedny nejsou přijaty.")
        modeladmin.message_user(request, "Některé bedny v označeném kamionu nejsou přijaty, lze tisknout pouze komplet přijatý kamion.", level=messages.ERROR)
        return None    

    filename = f"prehled_zakazek_{kamion.cislo_dl}_{zakaznik_zkratka}.pdf"
    html_path = "orders/prehled_zakazek.html"
    response = utilita_tisk_dl_a_proforma_faktury(modeladmin, request, kamion, html_path, filename)
    logger.info(f"Uživatel {request.user} tiskne přehled zakázek pro kamion {kamion.cislo_dl} obsahující {kamion.zakazky_prijem.count()} zakázek.")
    return response
    

@admin.action(description="Tisk karty kontroly prohybu z vybraného kamionu příjem")
def tisk_karty_kontroly_prohybu_kamionu_action(modeladmin, request, queryset):
    """
    Vytvoří PDF s kartou kontroly prohybu z vybraného kamionu pro potřeby kontroly kvality.
    Musí být vybrán pouze jeden kamion, jinak se zobrazí chybová zpráva.
    Musí se jednat o kamion s příznakem příjem, jinak se zobrazí chybová zpráva.     
    Tiskne se vždy přehled všech zakázek v kamionu, i těch, které jsou již expedovány.
    Pokud jsou v kamionu bedny nepřijaté, zobrazí se varovná zpráva, ale tisk se nepřeruší.
    Pro SPX se použije jiná šablona pro tisk karty kontroly prohybu.
    """
    if queryset.count() != 1:
        logger.info(f"Uživatel {request.user} se pokusil tisknout kartu kontroly prohybu, ale vybral více než jeden kamion.")
        modeladmin.message_user(request, "Vyberte pouze jeden kamion.", level=messages.ERROR)
        return None
    
    kamion = queryset.first()
    if kamion.prijem_vydej != KamionChoice.PRIJEM:
        logger.info(f"Uživatel {request.user} se pokusil tisknout kartu kontroly prohybu kamionu {kamion.cislo_dl}, ale není to kamion s příznakem příjem.")
        modeladmin.message_user(request, "Tisk karty kontroly prohybu je možný pouze pro kamiony příjem.", level=messages.ERROR)
        return None

    zakaznik_zkratka = kamion.zakaznik.zkratka
    if not zakaznik_zkratka:
        logger.error(f"Kamion {kamion} nemá přiřazeného zákazníka nebo zákazník nemá zkratku.")
        modeladmin.message_user(request, f"Kamion {kamion} nemá přiřazeného zákazníka nebo zákazník nemá zkratku.", level=messages.ERROR)
        return None

    bedny = Bedna.objects.filter(zakazka__kamion_prijem=kamion)
    if not bedny.exists():
        logger.info(f"Uživatel {request.user} se pokusil tisknout kartu kontroly prohybu, ale v označeném kamionu nejsou žádné bedny.")
        modeladmin.message_user(request, "V označeném kamionu nejsou žádné bedny.", level=messages.ERROR)
        return None

    filename = f"karta_kontroly_prohybu_{kamion.cislo_dl}_{zakaznik_zkratka}.pdf"
    html_path = "orders/karta_kontroly_prohybu.html"
    if zakaznik_zkratka == "SPX":
        html_path = "orders/karta_kontroly_prohybu_spx.html"
    response = utilita_tisk_dl_a_proforma_faktury(modeladmin, request, kamion, html_path, filename)
    logger.info(f"Uživatel {request.user} tiskne kartu kontroly prohybu pro kamion {kamion.cislo_dl} obsahující {kamion.zakazky_prijem.count()} zakázek.")
    return response


# Akce pro rozpracovanost

@admin.action(description="Vytisknout rozpracovanost (PDF)")
def tisk_rozpracovanost_action(modeladmin, request, queryset):
    """Ocení bedny vybraného snímku v aktuálním režimu fakturace zákazníka.

    Po bednách sčítá zaokrouhlené částky, po zakázkách zaokrouhlí až součin
    hmotnosti a sazby operace. Nezahrnuje jiné bedny stejné zakázky. Výběr
    snímku je historický, hmotnosti, ceny, přepínače a stavy se čtou aktuální.
    """
    if queryset.count() != 1:
        modeladmin.message_user(request, "Vyberte prosím právě jeden záznam rozpracovanosti.", level=messages.ERROR)
        return None

    snapshot = queryset.first()
    if not isinstance(snapshot, Rozpracovanost):
        modeladmin.message_user(request, "Neplatný výběr pro tisk rozpracovanosti.", level=messages.ERROR)
        return None

    bedny_qs = snapshot.bedny.filter(fakturovat=True).select_related(
        'zakazka',
        'zakazka__predpis',
        'zakazka__kamion_prijem',
        'zakazka__kamion_prijem__zakaznik',
        'zakazka__typ_hlavy',
    ).order_by(
        'zakazka__kamion_prijem__zakaznik__nazev',
        'zakazka__artikl',
        'cislo_bedny',
    )

    bedny = list(bedny_qs)
    if not bedny:
        modeladmin.message_user(request, "Vybraný záznam rozpracovanosti neobsahuje žádné bedny.", level=messages.WARNING)
        return None

    customer_map: dict[int, dict] = {}
    skipped = 0
    weight_quant = Decimal('0.1')
    money_quant = Decimal('0.01')
    pricing_warnings = []

    for bedna in bedny:
        zakazka = getattr(bedna, 'zakazka', None)
        kamion_prijem = getattr(zakazka, 'kamion_prijem', None) if zakazka else None
        zakaznik = getattr(kamion_prijem, 'zakaznik', None) if kamion_prijem else None

        if not zakazka or not zakaznik:
            skipped += 1
            continue

        customer_entry = customer_map.setdefault(
            zakaznik.pk,
            {
                'zakaznik': zakaznik,
                'zakazky': {},
                'fakturovat_rovnani': False,
                'fakturovat_tryskani': False,
                'sum_hmotnost': Decimal('0.0'),
                'sum_beden': 0,
                'sum_cena_netto': Decimal('0.0'),
                'sum_tryskani_hmotnost': Decimal('0.0'),
                'sum_tryskani_beden': 0,
                'sum_tryskani_cena_netto': Decimal('0.0'),
                'sum_rovnani_hmotnost': Decimal('0.0'),
                'sum_rovnani_beden': 0,
                'sum_rovnani_cena_netto': Decimal('0.0'),
            },
        )

        for name in ('fakturovat_rovnani', 'fakturovat_tryskani'):
            customer_entry[name] |= getattr(bedna, name)

        zakazka_entry = customer_entry['zakazky'].setdefault(
            zakazka.pk,
            {
                'id': zakazka.pk,
                'predpis': zakazka.predpis,
                'artikl': zakazka.artikl,
                'datum': kamion_prijem.datum if kamion_prijem else None,
                'rozmer': _format_rozmer(zakazka),
                'typ': zakazka.zkraceny_popis,
                'hlava': str(zakazka.typ_hlavy) if zakazka.typ_hlavy else '',
                'cena_kg': Decimal(zakazka.cena_za_kg or 0),
                'cena_tryskani_za_kg': Decimal(zakazka.cena_tryskani_za_kg or 0),
                'cena_rovnani_za_kg': Decimal(zakazka.cena_rovnani_za_kg or 0),
                'hmotnost': Decimal('0.0'),
                'tryskani_hmotnost': Decimal('0.0'),
                'rovnani_hmotnost': Decimal('0.0'),
                'pocet_beden': 0,
                'tryskani_pocet_beden': 0,
                'rovnani_pocet_beden': 0,
                'bedny': [],
            },
        )
        zakazka_entry['bedny'].append(bedna)

        hmotnost = bedna.hmotnost or Decimal('0')
        if not isinstance(hmotnost, Decimal):
            try:
                hmotnost = Decimal(hmotnost)
            except Exception:
                logger.warning("Nepodařilo se převést hmotnost bedny na Decimal při exportu zákazníka, používá se 0.", exc_info=True)
                hmotnost = Decimal('0')

        if is_operation_billable(bedna, 'kaleni'):
            zakazka_entry['hmotnost'] += hmotnost
            zakazka_entry['pocet_beden'] += 1

        if is_operation_billable(bedna, 'tryskani'):
            zakazka_entry['tryskani_hmotnost'] += hmotnost
            zakazka_entry['tryskani_pocet_beden'] += 1
            customer_entry['sum_tryskani_hmotnost'] += hmotnost
            customer_entry['sum_tryskani_beden'] += 1

        if is_operation_billable(bedna, 'rovnani'):
            zakazka_entry['rovnani_hmotnost'] += hmotnost
            zakazka_entry['rovnani_pocet_beden'] += 1
            customer_entry['sum_rovnani_hmotnost'] += hmotnost
            customer_entry['sum_rovnani_beden'] += 1

        if is_operation_billable(bedna, 'kaleni'):
            customer_entry['sum_hmotnost'] += hmotnost
            customer_entry['sum_beden'] += 1

    if not customer_map:
        modeladmin.message_user(
            request,
            "Pro vybraný záznam rozpracovanosti nebyla nalezena kompletní data.",
            level=messages.ERROR,
        )
        if skipped:
            logger.warning(
                f"Rozpracovanost PDF: přeskočeno {skipped} beden bez vazby na zakázku/zákazníka.",
            )
        return None

    sections = []
    for customer_entry in sorted(customer_map.values(), key=lambda item: item['zakaznik'].nazev):
        zakazky_rows = []
        for zakazka_entry in sorted(customer_entry['zakazky'].values(), key=lambda item: item['artikl']):
            operation_totals = {
                operation: summarize_operation(
                    zakazka_entry['bedny'], operation, zakazka_entry[price],
                    per_crate=customer_entry['zakaznik'].proforma_po_bednach,
                ).total
                for operation, price in (
                    ('kaleni', 'cena_kg'),
                    ('rovnani', 'cena_rovnani_za_kg'),
                    ('tryskani', 'cena_tryskani_za_kg'),
                )
            }
            # Posuzovat až celý výběr zakázky: jednotlivé bedny mohou účtovat jiné operace.
            uctovane_ceny = [
                (zakazka_entry[count], zakazka_entry[price], label)
                for count, price, label in (
                    ('pocet_beden', 'cena_kg', 'kalení'),
                    ('rovnani_pocet_beden', 'cena_rovnani_za_kg', 'rovnání'),
                    ('tryskani_pocet_beden', 'cena_tryskani_za_kg', 'tryskání'),
                )
                if zakazka_entry[count]
            ]
            warning_reasons = []
            predpis = zakazka_entry['predpis']
            if uctovane_ceny and (not predpis or predpis.nazev == 'Neznámý předpis'):
                warning_reasons.append('chybí předpis')
            warning_reasons.extend(f'cena {label} <= 0' for _, price, label in uctovane_ceny if price <= 0)
            if warning_reasons:
                zakaznik = customer_entry['zakaznik']
                label = zakazka_entry['artikl'] or zakazka_entry['id']
                pricing_warnings.append(f"{zakaznik.zkraceny_nazev} / {label}: {', '.join(warning_reasons)}")

            hm_total = zakazka_entry['hmotnost'].quantize(weight_quant, rounding=ROUND_HALF_UP)
            cena_kg = zakazka_entry['cena_kg'].quantize(money_quant, rounding=ROUND_HALF_UP) if zakazka_entry['cena_kg'] else Decimal('0.00')
            cena_netto = operation_totals['kaleni']
            tryskani_hmotnost = zakazka_entry['tryskani_hmotnost'].quantize(weight_quant, rounding=ROUND_HALF_UP)
            rovnani_hmotnost = zakazka_entry['rovnani_hmotnost'].quantize(weight_quant, rounding=ROUND_HALF_UP)
            cena_tryskani_kg = zakazka_entry['cena_tryskani_za_kg'].quantize(money_quant, rounding=ROUND_HALF_UP) if zakazka_entry['cena_tryskani_za_kg'] else Decimal('0.00')
            cena_rovnani_kg = zakazka_entry['cena_rovnani_za_kg'].quantize(money_quant, rounding=ROUND_HALF_UP) if zakazka_entry['cena_rovnani_za_kg'] else Decimal('0.00')
            cena_tryskani_netto = operation_totals['tryskani']
            cena_rovnani_netto = operation_totals['rovnani']
            customer_entry['sum_cena_netto'] += cena_netto
            customer_entry['sum_tryskani_cena_netto'] += cena_tryskani_netto
            customer_entry['sum_rovnani_cena_netto'] += cena_rovnani_netto
            zakazky_rows.append({
                'artikl': zakazka_entry['artikl'],
                'datum': zakazka_entry['datum'],
                'hmotnost': hm_total,
                'rozmer': zakazka_entry['rozmer'],
                'typ': zakazka_entry['typ'],
                'hlava': zakazka_entry['hlava'],
                'cena_kg': cena_kg,
                'cena_netto': cena_netto,
                'pocet_beden': zakazka_entry['pocet_beden'],
                'tryskani_pocet_beden': zakazka_entry['tryskani_pocet_beden'],
                'tryskani_hmotnost': tryskani_hmotnost,
                'tryskani_cena_kg': cena_tryskani_kg,
                'tryskani_cena_netto': cena_tryskani_netto,
                'rovnani_pocet_beden': zakazka_entry['rovnani_pocet_beden'],
                'rovnani_hmotnost': rovnani_hmotnost,
                'rovnani_cena_kg': cena_rovnani_kg,
                'rovnani_cena_netto': cena_rovnani_netto,
            })

        sum_tryskani_hmotnost = customer_entry['sum_tryskani_hmotnost']
        sum_rovnani_hmotnost = customer_entry['sum_rovnani_hmotnost']
        sum_tryskani_cena_netto = customer_entry['sum_tryskani_cena_netto']
        sum_rovnani_cena_netto = customer_entry['sum_rovnani_cena_netto']
        sum_tryskani_cena_kg = (
            (sum_tryskani_cena_netto / sum_tryskani_hmotnost).quantize(money_quant, rounding=ROUND_HALF_UP)
            if sum_tryskani_hmotnost else Decimal('0.00')
        )
        sum_rovnani_cena_kg = (
            (sum_rovnani_cena_netto / sum_rovnani_hmotnost).quantize(money_quant, rounding=ROUND_HALF_UP)
            if sum_rovnani_hmotnost else Decimal('0.00')
        )

        sections.append({
            'zakaznik': customer_entry['zakaznik'],
            'fakturovat_rovnani': customer_entry['fakturovat_rovnani'],
            'fakturovat_tryskani': customer_entry['fakturovat_tryskani'],
            'zakazky': zakazky_rows,
            'sum_hmotnost': customer_entry['sum_hmotnost'].quantize(weight_quant, rounding=ROUND_HALF_UP),
            'sum_beden': customer_entry['sum_beden'],
            'sum_cena_netto': customer_entry['sum_cena_netto'].quantize(money_quant, rounding=ROUND_HALF_UP),
            'sum_tryskani_hmotnost': sum_tryskani_hmotnost.quantize(weight_quant, rounding=ROUND_HALF_UP),
            'sum_tryskani_beden': customer_entry['sum_tryskani_beden'],
            'sum_tryskani_cena_netto': sum_tryskani_cena_netto.quantize(money_quant, rounding=ROUND_HALF_UP),
            'sum_tryskani_cena_kg': sum_tryskani_cena_kg,
            'sum_rovnani_hmotnost': sum_rovnani_hmotnost.quantize(weight_quant, rounding=ROUND_HALF_UP),
            'sum_rovnani_beden': customer_entry['sum_rovnani_beden'],
            'sum_rovnani_cena_netto': sum_rovnani_cena_netto.quantize(money_quant, rounding=ROUND_HALF_UP),
            'sum_rovnani_cena_kg': sum_rovnani_cena_kg,
        })

    if pricing_warnings:
        preview_items = pricing_warnings[:8]
        remaining = len(pricing_warnings) - len(preview_items)
        detail_text = '; '.join(preview_items)
        if remaining > 0:
            detail_text = f"{detail_text}; ... a dalších {remaining} zakázek"
        logger.warning(
            "Rozpracovanost PDF: nalezeny zakázky s nekompletním ceníkem/předpisem. "
            f"Počet: {len(pricing_warnings)}. Detaily: {detail_text}"
        )

    context = {
        'snapshot': snapshot,
        'sections': sections,
        'pricing_warnings': pricing_warnings,
        'generated_at': timezone.now(),
        'prepared_by': _resolve_user_name(getattr(request, 'user', None)),
    }

    html = render_to_string('orders/rozpracovanost_report.html', context)
    stylesheets = []
    css_path = finders.find('orders/css/pdf_shared.css')
    if css_path:
        stylesheets.append(CSS(filename=css_path))
    else:
        logger.warning("PDF rozpracovanost: CSS 'orders/css/pdf_shared.css' nebylo nalezeno.")

    base_url = request.build_absolute_uri('/') if request else None
    pdf_content = HTML(string=html, base_url=base_url).write_pdf(stylesheets=stylesheets)

    filename = f"rozpracovanost_{snapshot.cas_zaznamu:%Y%m%d_%H%M%S}.pdf"
    response = HttpResponse(pdf_content, content_type='application/pdf')
    response['Content-Disposition'] = f'inline; filename="{filename}"'

    logger.info(
        f"Uživatel {getattr(request, 'user', None)} vygeneroval PDF rozpracovanosti ID {snapshot.pk} (beden: {len(bedny) - skipped}, přeskočeno: {skipped})."
    )

    return response
