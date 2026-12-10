from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.contrib.auth.decorators import login_required, permission_required
from django.contrib.auth import logout as auth_logout
from django import forms as django_forms
from django.shortcuts import render, redirect, get_object_or_404
from django.template.loader import render_to_string
from django.views.generic import ListView
from django.views.generic.edit import CreateView, UpdateView, DeleteView
from django.views.generic.detail import DetailView
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_http_methods
from django.views.decorators.vary import vary_on_headers
from django.urls import reverse, reverse_lazy
from django.db.models import Q, Max, Sum, Count, F, Exists, OuterRef, Subquery, DecimalField, ExpressionWrapper, Value, Prefetch, Case, When, DateTimeField, Window
from django.db.models.functions import Coalesce, ExtractMonth, Lag
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils.translation import gettext_lazy as _
import django.utils.timezone as timezone
from datetime import datetime, timedelta, time, date
from itertools import chain, groupby
import calendar
import uuid
from urllib.parse import urlencode
from django.db import connection, transaction
from django.contrib import admin, messages
from django.contrib.staticfiles import finders
from django.http import Http404, HttpResponseBadRequest, HttpResponse, JsonResponse
from django.conf import settings
from django.utils.text import slugify
from django.utils.http import url_has_allowed_host_and_scheme
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from math import ceil

from .utils import (
    get_verbose_name_for_column,
    utilita_tisk_dl_a_proforma_faktury,
    format_cislo_bedny,
    format_skupina_TZ,
    build_fake_skupina_TZ_annotation,
    prirad_barvy_polozkam_pater,
    nastav_porovnani_kroku_s_nakladanim,
)
from .models import (
    Bedna, Zakazka, Kamion, Zakaznik, TypHlavy, Predpis, Odberatel, Cena, Pozice, PoziceZakazkaOrder,
    Sarze, SarzeKrok, SarzeKrokBedna, Zarizeni, KontrolaBedny, MereniBedny
)
from .forms import (
    BednaSkenerCteckaForm,
    RychleZalozeniSarzeForm,
    SarzeKrokActionInitForm,
    SarzeScanKrokChangeForm,
    SarzeSkenerCteckaForm,
    get_sarze_krok_patro_formset,
    MereniBednyFormSet,
    KontrolaBednyForm,
)
from .actions import _build_sarzekrokbedna_preview_rows, _create_sarzekrok_and_copy_rows
from .billing import validate_proforma_pricing
from .services.sarze_print_service import (
    build_tisk_pruvodky_vruty_response,
    get_tisk_pruvodky_vruty_krok,
)
from .services.history_service import history_transitions_to_qs, update_queryset_with_history
from .services.kontrolori_prehled_service import build_kontrolori_prehled, DOKONCENI_KONTROLY_REASON
from .services.casy_nakladani_service import (
    build_casy_nakladani_prehled, FLOOR_DELETED_REASON,
)
from .services.casy_smen_service import REPORT_TIMEZONE
from .services.casy_smen_export_service import build_mesicni_export_pater, last_complete_shift_month
from .services.casy_vykladani_service import build_casy_vykladani_prehled
from .services.evidence_neshod_service import zaznamenat_neshodu
from .services.exceptions import ServiceValidationError
from .services.spx_certificate_service import build_spx_certificate_deviations, build_spx_certificate_rows
from .services.stav_bedny_service import (
    vyhodnotit_tryskani_pri_zakaleni, duvody_neuplne_kontroly,
    vyhodnotit_stavy_pri_zkontrolovani,
)
from .services.dashboard_bedny_service import build_bedny_visual_summary
from .services.mapa_vyroby_service import build_mapa_vyroby
from .services.pozice_beden_service import get_bedny_podle_pozice
from .services.mereni_bedny_service import (
    bedna_ma_ulozene_mereni,
    pozadavek_zkousky, rozsah_mereni_zakaznika, mereni_snapshot, kontrola_snapshot, ulozit_mereni_zkousky,
    omezeni_uvolneni_prohybem,
)
from .choices import (
    StavBednyChoice, StavSarzeChoice, RovnaniChoice, TryskaniChoice, PrioritaChoice, KamionChoice, TypZarizeniChoice,
    ZinkovaniChoice, STAV_BEDNY_ROZPRACOVANOST, STAV_BEDNY_SKLADEM,
    STAV_BEDNY_PODMINKA_PRO_ZMENU_NA_ZAKALENO,
    STAV_BEDNY_PODMINKA_PRO_ZMENU_NA_ZKONTROLOVANO, TypZkouskyChoice, UvolneniKontrolyChoice,
    VysledekKontrolyChoice,
)
from weasyprint import HTML, CSS

import logging
logger = logging.getLogger('orders')

def _safe_return_url(request, fallback_url):
    next_url = request.POST.get('next') or request.GET.get('next') or request.META.get('HTTP_REFERER')
    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return next_url
    return fallback_url


def _build_provozni_prehledy_context(user):
    return {
        'db_table': 'home',
        'current_time': timezone.now(),
    }


def _build_pracoviste_prehled_context():
    """
    Seskupí všechny otevřené kroky šarží podle pracoviště mimo Nakládání.

    Na rozdíl od přehledu nakládání může jedno pracoviště obsahovat libovolný
    počet současně otevřených kroků. Pracoviště bez otevřeného kroku se do
    přehledu nezařazují.
    """
    pracoviste = list(
        Zarizeni.objects
        .filter(
            sarze_kroky__isnull=False,
            sarze_kroky__konec__isnull=True,
        )
        .exclude(typ_zarizeni=TypZarizeniChoice.NAKLADANI)
        .distinct()
        .order_by('typ_zarizeni', 'kod_zarizeni')
    )
    otevrene_kroky = (
        SarzeKrok.objects
        .filter(
            zarizeni__in=pracoviste,
            konec__isnull=True,
        )
        .select_related('zarizeni')
        .prefetch_related(Prefetch('sarze', queryset=Sarze.with_typ_sarze()))
        .annotate(
            pocet_polozek=Count('krok_bedny', distinct=True),
            pocet_pater=Count('krok_bedny__patro', distinct=True),
        )
        .order_by('zarizeni_id', '-datum', '-zacatek', '-pk')
    )

    kroky_podle_pracoviste = {zarizeni.pk: [] for zarizeni in pracoviste}
    for krok in otevrene_kroky:
        kroky_podle_pracoviste[krok.zarizeni_id].append(krok)

    return {
        'pracoviste': [
            {
                'zarizeni': zarizeni,
                'otevrene_kroky': kroky_podle_pracoviste[zarizeni.pk],
            }
            for zarizeni in pracoviste
        ],
        'db_table': 'pracoviste_prehled',
        'current_time': timezone.now(),
    }


def _build_kontrola_prehled_context(user, selected_filter='vse'):
    """Sestaví frontu ke kontrole s rozkontrolovanými bednami na začátku."""
    current_time = timezone.now()
    items = []

    zakaleno_transitions = history_transitions_to_qs(
        model=Bedna,
        field_name='stav_bedny',
        target_value=StavBednyChoice.ZAKALENO,
    )
    bedny = (
        Bedna.objects
        .filter(stav_bedny=StavBednyChoice.ZAKALENO)
        .select_related(
            'zakazka',
            'zakazka__kamion_prijem',
            'zakazka__kamion_prijem__zakaznik',
        )
        .annotate(
            kontrola_ceka_od=Subquery(
                zakaleno_transitions
                .filter(id=OuterRef('pk'))
                .order_by('-history_date', '-history_id')
                .values('history_date')[:1]
            ),
            kontrola_zapocata=bedna_ma_ulozene_mereni(),
        )
    )
    can_view_box_controls = _can_view_kontrola_bedny(user)
    for bedna in bedny:
        zakaznik = bedna.zakazka.kamion_prijem.zakaznik
        items.append({
            'typ': 'vruty',
            'typ_label': 'Vruty',
            'identifikace': bedna.cislo_bedny,
            'stav': bedna.get_stav_bedny_display(),
            'stav_kod': bedna.stav_bedny,
            'zakaznik': zakaznik.zkraceny_nazev,
            'detail': f'{bedna.zakazka.artikl} · {bedna.zakazka.prumer} × {bedna.zakazka.delka}',
            'material': bedna.material or '-',
            'ceka_od': bedna.kontrola_ceka_od,
            'rozkontrolovano': bedna.kontrola_zapocata,
            'url': (
                reverse('bedna_kontrola', args=[bedna.cislo_bedny])
                if can_view_box_controls else None
            ),
        })

    vylozena_ke_kontrole_transitions = history_transitions_to_qs(
        model=Sarze,
        field_name='stav_sarze',
        target_value=StavSarzeChoice.VYLOZENA_KE_KONTROLE,
    )
    zakalena_ke_kontrole_transitions = history_transitions_to_qs(
        model=Sarze,
        field_name='stav_sarze',
        target_value=StavSarzeChoice.ZAKALENA_KE_KONTROLE,
    )
    zelezo_rows = (
        SarzeKrokBedna.objects
        .filter(popis_mimo_db__isnull=False)
        .exclude(popis_mimo_db='')
        .order_by('patro', 'pk')
    )
    zelezo_kroky = (
        SarzeKrok.objects
        .filter(krok_bedny__popis_mimo_db__gt='')
        .distinct()
        .prefetch_related(Prefetch('krok_bedny', queryset=zelezo_rows, to_attr='zelezo_rows'))
        .order_by('-poradi', '-pk')
    )
    sarze_qs = (
        Sarze.with_typ_sarze()
        .filter(
            stav_sarze__in=(
                StavSarzeChoice.VYLOZENA_KE_KONTROLE,
                StavSarzeChoice.ZAKALENA_KE_KONTROLE,
            ),
            _has_sarze_bedna_mimo_db=True,
        )
        .annotate(
            vylozena_ke_kontrole_od=Subquery(
                vylozena_ke_kontrole_transitions
                .filter(id=OuterRef('pk'))
                .order_by('-history_date', '-history_id')
                .values('history_date')[:1]
            ),
            zakalena_ke_kontrole_od=Subquery(
                zakalena_ke_kontrole_transitions
                .filter(id=OuterRef('pk'))
                .order_by('-history_date', '-history_id')
                .values('history_date')[:1]
            ),
        )
        .annotate(
            kontrola_ceka_od=Case(
                When(
                    stav_sarze=StavSarzeChoice.VYLOZENA_KE_KONTROLE,
                    then=F('vylozena_ke_kontrole_od'),
                ),
                When(
                    stav_sarze=StavSarzeChoice.ZAKALENA_KE_KONTROLE,
                    then=F('zakalena_ke_kontrole_od'),
                ),
                output_field=DateTimeField(),
            ),
        )
        .prefetch_related(Prefetch('kroky', queryset=zelezo_kroky, to_attr='prehled_kroky'))
    )
    can_control_batches = user.has_perm('orders.change_stav_sarze_kontrolor')
    for sarze in sarze_qs:
        latest_rows = sarze.prehled_kroky[0].zelezo_rows if sarze.prehled_kroky else []
        customers = sorted({row.zakaznik_mimo_db for row in latest_rows if row.zakaznik_mimo_db})
        customer_label = ', '.join(customers) or 'Železo mimo DB'
        item_count = len(latest_rows)
        item_count_label = '1 položka' if item_count == 1 else f'{item_count} položky' if item_count < 5 else f'{item_count} položek'
        items.append({
            'typ': 'zelezo',
            'typ_label': 'Železo',
            'identifikace': str(sarze),
            'stav': sarze.get_stav_sarze_display(),
            'stav_kod': sarze.stav_sarze,
            'zakaznik': customer_label,
            'detail': item_count_label,
            'material': '-',
            'ceka_od': sarze.kontrola_ceka_od,
            'rozkontrolovano': False,
            'url': reverse('sarze_scan', args=[sarze.cislo_sarze]) if can_control_batches else None,
        })

    items.sort(key=lambda item: (
        not item['rozkontrolovano'],
        item['ceka_od'] is None,
        item['ceka_od'] or current_time,
    ))
    counts = {
        'vse': len(items),
        'vruty': sum(item['typ'] == 'vruty' for item in items),
        'zelezo': sum(item['typ'] == 'zelezo' for item in items),
    }
    if selected_filter in ('vruty', 'zelezo'):
        filtered_items = [item for item in items if item['typ'] == selected_filter]
    else:
        selected_filter = 'vse'
        filtered_items = items

    return {
        'items': filtered_items,
        'counts': counts,
        'selected_filter': selected_filter,
        'db_table': 'kontrola_prehled',
        'current_time': current_time,
    }


def _otevreny_krok_pracoviste(cislo_pracoviste):
    """
    Vrátí otevřený krok šarže pro dané pracoviště, pokud existuje.
    """
    return (
        SarzeKrok.objects
        .filter(
            sarze__isnull=False,
            sarze__cislo_pracoviste=cislo_pracoviste,
            zarizeni__typ_zarizeni=TypZarizeniChoice.NAKLADANI,
            konec__isnull=True,
        )
        .order_by('-pk')
        .first()
    )


def _cislo_pracoviste_z_query(request):
    try:
        cislo_pracoviste = int(request.GET.get('cislo_pracoviste'))
    except (TypeError, ValueError):
        return None

    if cislo_pracoviste < 1 or cislo_pracoviste > 6:
        return None
    return cislo_pracoviste


def _redirect_invalid_rychle_zalozeni(request, message):
    messages.error(request, message)
    return redirect('provozni_prehledy')


def _redirect_invalid_rychle_zalozeni_patro(request, krok, message):
    messages.error(request, message)
    return redirect('rychle_zalozeni_sarze_prehled', krok_id=krok.pk)


def _redirect_invalid_rychle_zalozeni_krok(request, krok, message, target):
    if target == 'prehled':
        return _redirect_invalid_rychle_zalozeni_patro(request, krok, message)
    return _redirect_invalid_rychle_zalozeni(request, message)


def _validate_rychle_zalozeni_krok(request, krok, action_label, invalid_target):

    cislo_pracoviste = krok.sarze.cislo_pracoviste
    if cislo_pracoviste is None or cislo_pracoviste < 1 or cislo_pracoviste > 6:
        logger.warning(
            f"Uživatel {request.user} se pokusil {action_label} šarže {krok.sarze} "
            f"pro neplatné pracoviště {cislo_pracoviste}."
        )
        return _redirect_invalid_rychle_zalozeni_krok(
            request,
            krok,
            'Číslo pracoviště musí být v rozsahu 1 až 6.',
            invalid_target,
        )

    if krok.zarizeni.typ_zarizeni != TypZarizeniChoice.NAKLADANI:
        logger.warning(
            f"Uživatel {request.user} se pokusil {action_label} šarže {krok.sarze} "
            f"pro krok ID {krok.pk}, který není pro pracoviště Nakládání."
        )
        return _redirect_invalid_rychle_zalozeni_krok(
            request,
            krok,
            'Neplatný krok pro pracoviště Nakládání.',
            invalid_target,
        )

    if _otevreny_krok_pracoviste(cislo_pracoviste) != krok:
        logger.warning(
            f"Uživatel {request.user} se pokusil {action_label} šarže {krok.sarze} "
            f"pro krok ID {krok.pk}, který není otevřený pro pracoviště Nakládání."
        )
        return _redirect_invalid_rychle_zalozeni_krok(
            request,
            krok,
            'Krok pro dané pracoviště není otevřený.',
            invalid_target,
        )

    return None


def _validate_rychle_zalozeni_krok_base(request, krok, action_label):
    cislo_pracoviste = krok.sarze.cislo_pracoviste
    if cislo_pracoviste is None or cislo_pracoviste < 1 or cislo_pracoviste > 6:
        logger.warning(
            f"Uživatel {request.user} se pokusil {action_label} šarže {krok.sarze} "
            f"pro neplatné pracoviště {cislo_pracoviste}."
        )
        return _redirect_invalid_rychle_zalozeni(
            request,
            'Číslo pracoviště musí být v rozsahu 1 až 6.',
        )

    if krok.zarizeni.typ_zarizeni != TypZarizeniChoice.NAKLADANI:
        logger.warning(
            f"Uživatel {request.user} se pokusil {action_label} šarže {krok.sarze} "
            f"pro krok ID {krok.pk}, který není pro pracoviště Nakládání."
        )
        return _redirect_invalid_rychle_zalozeni(
            request,
            'Neplatný krok pro pracoviště Nakládání.',
        )

    return None


@require_POST
def logout_view(request):
    auth_logout(request)
    return redirect('login')


@login_required
def home_view(request):
    """
    Zobrazí provozní rozcestník pro neadmin uživatele.
    Pokud je uživatel staff, přesměruje ho na admin rozhraní.
    """
    if request.user.is_staff:
        return redirect('admin:index')

    return render(
        request,
        'orders/home.html',
        _build_provozni_prehledy_context(request.user),
    )


@login_required
def provozni_prehledy_view(request):
    """
    Zobrazí provozní rozcestník i uživatelům, kteří se běžně po vstupu na home přesměrují do adminu.
    """
    return render(
        request,
        'orders/home.html',
        _build_provozni_prehledy_context(request.user),
    )


@login_required
@permission_required('orders.view_sarzekrok', raise_exception=True)
@permission_required('orders.view_sarzekrokbedna', raise_exception=True)
def pracoviste_prehled_view(request):
    """Zobrazí otevřené šarže na všech pracovištích kromě Nakládání."""
    return render(
        request,
        'orders/pracoviste_prehled.html',
        _build_pracoviste_prehled_context(),
    )


@login_required
@permission_required(('orders.view_bedna', 'orders.view_sarzekrok', 'orders.view_sarzekrokbedna'), raise_exception=True)
@require_http_methods(['GET', 'HEAD'])
@never_cache
def mapa_vyroby_view(request):
    current_time = timezone.now()
    context = {
        **build_mapa_vyroby(current_time),
        'current_time': current_time,
        'db_table': 'mapa_vyroby',
    }
    if request.htmx:
        return render(request, 'orders/partials/mapa_vyroby_content.html', context)
    return render(request, 'orders/mapa_vyroby.html', context)


@login_required
@never_cache
def kontrola_prehled_view(request):
    """Zobrazí společnou pracovní frontu beden a železných šarží ke kontrole."""
    return render(
        request,
        'orders/kontrola_prehled.html',
        _build_kontrola_prehled_context(request.user, request.GET.get('filtr', 'vse')),
    )


@login_required
@never_cache
def kontrolori_prehled_view(request):
    prehled = build_kontrolori_prehled()
    context = {
        'kontrolori': prehled,
        'porovnani': _build_kontrolori_comparison(prehled['summary'], request.GET.get('ukazatel')),
        'db_table': 'kontrolori_prehled',
        'current_time': timezone.now(),
    }
    if request.htmx:
        return render(request, 'orders/partials/kontrolori_prehled_content.html', context)
    return render(request, 'orders/kontrolori_prehled.html', context)


def _build_kontrolori_comparison(summary, selected):
    indicators = {
        'kontroly': ('completed', 'Kontroly'),
        'neshody': ('resolved', 'Neshody'),
        'doba': ('estimated_seconds', 'Doba měření'),
    }
    if selected not in indicators:
        selected = 'kontroly'
    charts = []
    for key, (field, label) in indicators.items():
        ranked = sorted(summary, key=lambda row: row[field], reverse=True)
        maximum = ranked[0][field] if ranked else 0
        charts.append({
            'key': key,
            'label': label,
            'rows': [
                {
                    'name': row['name'],
                    'value': row[field],
                    'width': f'{row[field] / maximum:.2%}' if maximum else '0%',
                }
                for row in ranked
            ],
        })
    return {
        'selected': selected,
        'charts': charts,
        'has_data': bool(summary),
    }


def _build_neshody_prehled_context(request):
    """Společná data a filtry pro přehled neshod i jeho PDF."""
    kontroly = (
        KontrolaBedny.objects
        .filter(uvolneni=UvolneniKontrolyChoice.NESHODA)
        .select_related('bedna__zakazka__kamion_prijem__zakaznik', 'bedna__zakazka__typ_hlavy', 'uvolneni_zmenil')
        .order_by(F('uvolneni_zmeneno_at').desc(nulls_last=True), '-pk')
    )
    popisky_duvodu = {
        name: str(KontrolaBedny._meta.get_field(name).verbose_name)
        for name in KontrolaBedny.NESHODA_FIELDS
    }
    zakaznik_filter = request.GET.get('zakaznik_filter', '')
    duvod_filter = request.GET.get('duvod_filter', '')
    nejstarsi_den = kontroly.dates('uvolneni_zmeneno_at', 'day', order='ASC').first()
    den_filter_od = request.GET.get('den_filter_od', nejstarsi_den.isoformat() if nejstarsi_den else '')
    den_filter_do = request.GET.get('den_filter_do', timezone.localdate().isoformat())
    dny = {}
    date_filter_errors = []
    for name, value, label in (
        ('od', den_filter_od, 'Datum od'),
        ('do', den_filter_do, 'Datum do'),
    ):
        try:
            dny[name] = date.fromisoformat(value) if value else None
        except ValueError:
            dny[name] = None
            date_filter_errors.append(f'{label}: zadejte platné datum.')
    if dny['od'] and dny['do'] and dny['od'] > dny['do']:
        date_filter_errors.append('Datum od nesmí být pozdější než datum do.')

    if zakaznik_filter:
        kontroly = kontroly.filter(bedna__zakazka__kamion_prijem__zakaznik__zkratka=zakaznik_filter)
    if duvod_filter in popisky_duvodu:
        kontroly = kontroly.filter(**{duvod_filter: True})
    else:
        duvod_filter = ''
    if date_filter_errors:
        kontroly = kontroly.none()
    else:
        if dny['od']:
            den_filter_od = dny['od'].isoformat()
            kontroly = kontroly.filter(uvolneni_zmeneno_at__date__gte=dny['od'])
        if dny['do']:
            den_filter_do = dny['do'].isoformat()
            kontroly = kontroly.filter(uvolneni_zmeneno_at__date__lte=dny['do'])

    can_view_kontrola = _can_view_kontrola_bedny(request.user)
    items = []
    for kontrola in kontroly:
        bedna = kontrola.bedna
        zakazka = bedna.zakazka
        pocet_vrutu_pro_kontrolu_prohybu = zakazka.kamion_prijem.zakaznik.pocet_vrutu_pro_kontrolu_prohybu
        velikost_vzorku = pocet_vrutu_pro_kontrolu_prohybu if pocet_vrutu_pro_kontrolu_prohybu is not None else '—'
        oznacil = kontrola.uvolneni_zmenil
        pomer_krivych_vrutu_prvni_mereni = f'{kontrola.pocet_krivych_vrutu_prvni_mereni} / {velikost_vzorku}' if kontrola.pocet_krivych_vrutu_prvni_mereni is not None else None
        pomer_krivych_vrutu_druhe_mereni = f'{kontrola.pocet_krivych_vrutu_druhe_mereni} / {velikost_vzorku}' if kontrola.pocet_krivych_vrutu_druhe_mereni is not None else None
        items.append({
            'bedna': bedna,
            'cislo_bedny': bedna.cislo_bedny,
            'zakazka': zakazka,
            'zakaznik': zakazka.kamion_prijem.zakaznik,
            'stav_bedny': bedna.get_stav_bedny_display(),
            'pomer_krivych_vrutu_prvni_mereni': pomer_krivych_vrutu_prvni_mereni,
            'pomer_krivych_vrutu_druhe_mereni': pomer_krivych_vrutu_druhe_mereni,
            'duvody': [
                popisky_duvodu[name]
                for name in KontrolaBedny.NESHODA_FIELDS
                if getattr(kontrola, name)
            ],
            'poznamka': kontrola.poznamka,
            'oznaceno_at': kontrola.uvolneni_zmeneno_at,
            'oznacil': (oznacil.get_full_name() or oznacil.get_username()) if oznacil else None,
            'url': reverse('bedna_kontrola', args=[bedna.cislo_bedny]) if can_view_kontrola else None,
        })
    zakaznik_choices = [('', 'VŠE')] + list(Zakaznik.objects.values_list('zkratka', 'zkraceny_nazev'))
    duvod_choices = [('', 'VŠE')] + list(popisky_duvodu.items())
    return {
        'items': items,
        'current_time': timezone.now(),
        'db_table': 'neshody_prehled',
        'zakaznik_filter': zakaznik_filter,
        'zakaznik_choices': zakaznik_choices,
        'zakaznik_filter_label': dict(zakaznik_choices).get(zakaznik_filter, zakaznik_filter),
        'duvod_filter': duvod_filter,
        'duvod_choices': duvod_choices,
        'duvod_filter_label': dict(duvod_choices)[duvod_filter],
        'den_filter_od': den_filter_od,
        'den_filter_do': den_filter_do,
        'den_od': dny['od'],
        'den_do': dny['do'],
        'date_filter_errors': date_filter_errors,
        'has_filters': bool(zakaznik_filter or duvod_filter or den_filter_od or den_filter_do),
    }


@login_required
@never_cache
def neshody_prehled_view(request):
    """Zobrazí aktuálně neshodné bedny od nejnovějšího rozhodnutí."""
    context = _build_neshody_prehled_context(request)
    # Explicitní hodnoty zachovají i výchozí data a ručně vymazané hranice.
    pdf_params = urlencode({
        name: context[name]
        for name in ('zakaznik_filter', 'duvod_filter', 'den_filter_od', 'den_filter_do')
    })
    context['pdf_url'] = f"{reverse('neshody_prehled_pdf')}?{pdf_params}"
    template_name = 'orders/neshody_prehled.html'
    if request.htmx and not request.htmx.history_restore_request:
        template_name = 'orders/partials/neshody_prehled_content.html'
    return render(request, template_name, context)


@login_required
@never_cache
def neshody_prehled_pdf_view(request):
    """Vytiskne přehled neshod se stejnými filtry jako na stránce."""
    context = _build_neshody_prehled_context(request)
    if context['date_filter_errors']:
        return HttpResponseBadRequest(
            '\n'.join(context['date_filter_errors']),
            content_type='text/plain; charset=utf-8',
        )
    html_string = render_to_string('orders/print/neshody_prehled_print.html', context)
    pdf_bytes = HTML(string=html_string).write_pdf()
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = 'inline; filename="prehled_neshod.pdf"'
    response['Content-Length'] = str(len(pdf_bytes))
    return response


def _yes_no(value):
    return 'Ano' if value else 'Ne'


def _display_value(value):
    if value is None or value == '':
        return '-'
    return value


def _bedna_scan_can_mark_navezeno(user, bedna):
    """
    Kontroluje, zda má uživatel oprávnění označit bednu jako navezenou.
    """
    has_permission = (
        user.has_perm('orders.mark_bedna_navezeno')
        or user.has_perm('orders.change_bedna')
    )
    return (
        has_permission
        and not bedna.pozastaveno
        and bedna.stav_bedny in [StavBednyChoice.PRIJATO, StavBednyChoice.K_NAVEZENI]
    )


def _bedna_duvody_neuplne_kontroly(bedna):
    return duvody_neuplne_kontroly(bedna)


def _bedna_duvody_blokace_zkontrolovano(user, bedna):
    duvody = []
    if not user.has_perm('orders.mark_bedna_zkontrolovano'):
        duvody.append('Nemáte oprávnění označit bednu jako zkontrolovanou.')
    if bedna.pozastaveno:
        duvody.append('Bedna je pozastavená. Nejprve je nutné zrušit pozastavení.')
    if bedna.stav_bedny not in STAV_BEDNY_PODMINKA_PRO_ZMENU_NA_ZKONTROLOVANO:
        duvody.append(
            f'Bedna je ve stavu {bedna.get_stav_bedny_display()}. '
            'Dokončení kontroly je dostupné pouze ve stavu Zakaleno.'
        )
    return duvody or _bedna_duvody_neuplne_kontroly(bedna)


def _bedna_scan_can_mark_zakaleno(user, bedna):
    """
    Kontroluje, zda má uživatel oprávnění označit bednu jako zakalenou.
    """
    return (
        user.has_perm('orders.scan_mark_bedna_zakaleno')
        and not bedna.pozastaveno
        and bedna.stav_bedny in STAV_BEDNY_PODMINKA_PRO_ZMENU_NA_ZAKALENO
    )


def _bedna_scan_sections(bedna):
    """
    Vytvoří seznam sekcí a řádků pro zobrazení detailu bedny.
    """
    zakazka = bedna.zakazka
    kamion_prijem = zakazka.kamion_prijem if zakazka else None
    zakaznik = kamion_prijem.zakaznik if kamion_prijem else None

    sections = [
        (
            'Základní údaje',
            [
                ('Číslo bedny', bedna.cislo_bedny),
                ('Č. b. zákazníka', bedna.behalter_nr),
                ('Zákazník', zakaznik),
                ('Zakázka', zakazka),
                ('Artikl', zakazka.artikl if zakazka else None),
                ('Rozměr', f'{zakazka.prumer} x {zakazka.delka}' if zakazka else None),
                ('Zkrácený popis', zakazka.zkraceny_popis if zakazka else None),
                ('Materiál', bedna.material),
                ('Šarže mat. / Charge', bedna.sarze),
                ('Poznámka', bedna.poznamka),
            ],
        ),
        (
            'Hmotnost a množství',
            [
                ('Netto kg', bedna.hmotnost),
                ('Tára kg', bedna.tara),
                ('Brutto kg', bedna.hmotnost_brutto),
                ('Množství ks', bedna.mnozstvi),
            ],
        ),
        (
            'Stavy bedny',
            [
                ('Stav bedny', bedna.get_stav_bedny_display()),
                ('Tryskání', bedna.get_tryskat_display()),
                ('Rovnání', bedna.get_rovnat_display()),
                ('Zinkování', bedna.get_zinkovat_display()),
                ('Pozastaveno', _yes_no(bedna.pozastaveno)),
                ('Fakturovat', _yes_no(bedna.fakturovat)),
                ('Odfosfatovat', _yes_no(bedna.odfosfatovat)),
                ('Postup výroby', f'{bedna.postup_vyroby} %'),
            ],
        ),
        (
            'K navezení',
            [
                ('Pozice', bedna.pozice),
            ],
        ),
        (
            'Zakázka a předpis',
            [
                ('Kamion příjem', kamion_prijem),
                ('Datum příjmu', kamion_prijem.datum if kamion_prijem else None),
                ('Předpis', zakazka.predpis if zakazka else None),
                ('Typ hlavy', zakazka.typ_hlavy if zakazka else None),
                ('Celozávit', _yes_no(zakazka.celozavit) if zakazka else None),
                ('Priorita', zakazka.get_priorita_display() if zakazka else None),
                ('Skupina TZ', bedna.fake_skupina_TZ),
                ('Popis', zakazka.popis if zakazka else None),
            ],
        ),
        (
            'Speciální informace',
            [
                ('Sonder / Zusatzinfo', bedna.dodatecne_info),
                ('Lief.', bedna.dodavatel_materialu),
                ('FA / Bestell-Nr.', bedna.vyrobni_zakazka),
            ],
        ),
    ]

    if bedna.stav_bedny in STAV_BEDNY_SKLADEM:
        sections.append(
            (
                'Prodejní cena',
                [
                    ('Ceníková cena kalení EUR/kg', bedna.cena_za_kg),
                    ('Účtovaná cena kalení EUR/bedna', bedna.cena_za_bednu),
                    ('Ceníková cena rovnání EUR/kg', bedna.cena_rovnani_za_kg),
                    ('Účtovaná cena rovnání EUR/bedna', bedna.cena_rovnani_za_bednu),
                    ('Ceníková cena tryskání EUR/kg', bedna.cena_tryskani_za_kg),
                    ('Účtovaná cena tryskání EUR/bedna', bedna.cena_tryskani_za_bednu),
                ],
            )
        )

    return [
        (
            title,
            [(label, _display_value(value)) for label, value in rows],
        )
        for title, rows in sections
    ]


@login_required
def bedna_scan_view(request, cislo_bedny: int):
    """
    Zobrazuje detail bedny pro skenování.
    """
    bedna_qs = Bedna.objects.select_related(
        'zakazka',
        'zakazka__kamion_prijem',
        'zakazka__kamion_prijem__zakaznik',
        'zakazka__predpis',
        'zakazka__typ_hlavy',
        'pozice',
    )

    bedna = get_object_or_404(bedna_qs, cislo_bedny=cislo_bedny)
    context = {
        'bedna': bedna,
        'can_view_kontrola': _can_view_kontrola_bedny(request.user),
        'can_mark_navezeno': _bedna_scan_can_mark_navezeno(request.user, bedna),
        'has_mark_navezeno_permission': (
            request.user.has_perm('orders.mark_bedna_navezeno')
            or request.user.has_perm('orders.change_bedna')
        ),
        'can_mark_zakaleno': _bedna_scan_can_mark_zakaleno(request.user, bedna),
        'has_mark_zakaleno_permission': (
            request.user.has_perm('orders.scan_mark_bedna_zakaleno')
            or request.user.has_perm('orders.change_bedna')
        ),
        'sections': _bedna_scan_sections(bedna),
        'db_table': 'bedna_scan',
    }
    return render(request, 'orders/bedna_scan_detail.html', context)


def _can_view_kontrola_bedny(user):
    return user.has_perm('orders.view_bedna') or user.has_perm('orders.mark_bedna_zkontrolovano')


def _can_edit_mereni_bedny(user, bedna):
    return (
        user.has_perm('orders.mark_bedna_zkontrolovano')
        and (not bedna.pozastaveno or user.has_perm('orders.change_pozastavena_bedna'))
        and bedna.stav_bedny in (
            StavBednyChoice.ZAKALENO, StavBednyChoice.ZKONTROLOVANO,
        )
    )


def _can_edit_mereni_zkousky(user, bedna, typ_zkousky, *, typy_s_merenim=None):
    if not _can_edit_mereni_bedny(user, bedna):
        return False
    if typ_zkousky != TypZkouskyChoice.PROHYB_PO_TZ:
        return True
    if typy_s_merenim is None:
        ma_prohyb_po_rovnani = MereniBedny.objects.filter(
            kontrola__bedna=bedna, typ_zkousky=TypZkouskyChoice.PROHYB_PO_ROVNANI,
        ).exists()
    else:
        ma_prohyb_po_rovnani = TypZkouskyChoice.PROHYB_PO_ROVNANI in typy_s_merenim
    return not ma_prohyb_po_rovnani


def _ochrana_kontroly_context(request, bedna, kontrola):
    merit_tvrdost = bedna.zobrazit_tvrdost_v_kontrole
    return {
        'zkontrolovana': bedna.stav_bedny == StavBednyChoice.ZKONTROLOVANO,
        'ceka_na_potvrzeni': bool(kontrola and kontrola.vyzaduje_potvrzeni),
        'kontrola_existuje': kontrola is not None,
        'draft_key': f'kontrola-bedny:{request.user.pk}:{bedna.pk}',
        'url_kontroly': reverse('bedna_kontrola', args=[bedna.cislo_bedny]),
        'urls_mereni': [
            reverse('bedna_mereni_zkousky', args=[bedna.cislo_bedny, kind])
            for kind in TypZkouskyChoice.values
            if merit_tvrdost or kind not in (
                TypZkouskyChoice.TVRDOST_POVRCHU, TypZkouskyChoice.TVRDOST_JADRA,
            )
        ],
    }


def _bedna_zkousky_context(bedna, user, omezeni_prohybu):
    measurements = list(MereniBedny.objects.filter(kontrola__bedna=bedna))
    typy_s_merenim = {item.typ_zkousky for item in measurements}
    omezeni_po_tz = omezeni_uvolneni_prohybem(bedna, typ_zkousky=TypZkouskyChoice.PROHYB_PO_TZ)
    kriva_po_tz = omezeni_po_tz is not None and omezeni_po_tz.stav == 'nevyhovuje'
    can_edit = _can_edit_mereni_bedny(user, bedna)
    merit_tvrdost = bedna.zobrazit_tvrdost_v_kontrole
    preferovane_poradi = [
        'prohyb_po_tz',
        'ohyb',
        'krut',
        'tvrdost_povrchu',
        'tvrdost_jadra',
        'vrstva',
        'prohyb_po_kouleni',
        'prohyb_po_rovnani',
    ]
    priority = {
        hodnota: index
        for index, hodnota in enumerate(preferovane_poradi)
    }
    serazene_typy = sorted(
        TypZkouskyChoice,
        key=lambda typ: priority.get(typ.value, len(priority))
    )

    return [
        {
            'typ': kind.value, 'nazev': kind.label,
            'can_edit': _can_edit_mereni_zkousky(user, bedna, kind, typy_s_merenim=typy_s_merenim),
            'duvod_zamceni': (
                'Prohyb po TZ je po zadání měření po rovnání uzamčený.'
                if can_edit and kind == TypZkouskyChoice.PROHYB_PO_TZ
                and TypZkouskyChoice.PROHYB_PO_ROVNANI in typy_s_merenim else ''
            ),
            'rozsah_mereni': rozsah_mereni_zakaznika(bedna.zakazka.kamion_prijem.zakaznik, kind),
            'mereni': [item for item in measurements if item.typ_zkousky == kind],
            'stav_prohybu': (
                omezeni_prohybu.stav
                if omezeni_prohybu is not None and omezeni_prohybu.typ_zkousky == kind
                else ''
            ),
            'pozadavek_prohyb': bedna.limity_prohybu_pro_zkousku(kind),
        }
        for kind in serazene_typy
        if (merit_tvrdost or kind not in (
            TypZkouskyChoice.TVRDOST_POVRCHU, TypZkouskyChoice.TVRDOST_JADRA,
        )) and (
            kind not in (TypZkouskyChoice.PROHYB_PO_KOULENI, TypZkouskyChoice.PROHYB_PO_ROVNANI)
            or bedna.atypicky_prubeh or kriva_po_tz or kind in typy_s_merenim
        )
    ]


@login_required
@require_http_methods(['GET', 'POST'])
def bedna_kontrola_view(request, cislo_bedny: int):
    if not _can_view_kontrola_bedny(request.user):
        raise PermissionDenied

    def load_form(*, lock=False):
        queryset = Bedna.objects.select_related('zakazka__predpis', 'zakazka__kamion_prijem__zakaznik')
        if lock:
            queryset = queryset.select_for_update(of=('self',))
        bedna = get_object_or_404(queryset, cislo_bedny=cislo_bedny)
        can_edit = _can_edit_mereni_bedny(request.user, bedna)
        if request.method == 'POST' and not can_edit:
            raise PermissionDenied
        kontrola = KontrolaBedny.objects.filter(bedna=bedna).select_related('uvolneni_zmenil').first()
        current_snapshot = kontrola_snapshot(kontrola)
        previous_status = kontrola.uvolneni if kontrola else UvolneniKontrolyChoice.NEROZHODNUTO
        form = KontrolaBednyForm(
            request.POST if request.method == 'POST' else None,
            instance=kontrola or KontrolaBedny(bedna=bedna),
            can_edit=can_edit,
        )
        return bedna, kontrola, form, can_edit, current_snapshot, previous_status

    if request.method == 'POST':
        with transaction.atomic():
            bedna, kontrola, form, can_edit, current_snapshot, previous_status = load_form(lock=True)
            snapshot = request.POST.get('snapshot', '')
            valid = form.is_valid()
            if snapshot != current_snapshot:
                form.add_error(None, 'Kontrolu mezitím změnil jiný uživatel. Načtěte aktuální údaje znovu.')
                valid = False
            stavy = None
            if valid and bedna.stav_bedny == StavBednyChoice.ZKONTROLOVANO:
                try:
                    duvody = duvody_neuplne_kontroly(
                        bedna, kontrola=form.instance, potvrzuje_mereni=True,
                    )
                    if duvody:
                        raise ValidationError(duvody)
                    stavy = vyhodnotit_stavy_pri_zkontrolovani(bedna, kontrola=form.instance)
                except ValidationError as error:
                    form.add_error(None, error)
                    valid = False
            if valid:
                kontrola_ulozena = False
                if kontrola is None or form.has_changed() or form.duvody_neshody_zmeneny or kontrola.vyzaduje_potvrzeni:
                    kontrola = form.save(commit=False)
                    kontrola.vyzaduje_potvrzeni = False
                    if kontrola.uvolneni != UvolneniKontrolyChoice.NEROZHODNUTO:
                        if previous_status != kontrola.uvolneni:
                            kontrola.uvolneni_zmenil = request.user
                            kontrola.uvolneni_zmeneno_at = timezone.now()
                    else:
                        kontrola.uvolneni_zmenil = None
                        kontrola.uvolneni_zmeneno_at = None
                    kontrola._history_user = request.user
                    kontrola.save()
                    kontrola_ulozena = True
                zmeny_stavu = []
                if stavy is not None:
                    for field, label in (('rovnat', 'Rovnání'), ('tryskat', 'Tryskání')):
                        if getattr(bedna, field) != stavy[field]:
                            setattr(bedna, field, stavy[field])
                            zmeny_stavu.append((field, f'{label}: {stavy[field].label}'))
                    if zmeny_stavu:
                        bedna._history_user = request.user
                        bedna.save(update_fields=[field for field, _ in zmeny_stavu])
                if kontrola_ulozena:
                    # Snapshot zachytí výsledek téhož uložení, včetně nových stavů.
                    kontrola.bedna = bedna
                    zaznamenat_neshodu(kontrola, previous_status=previous_status, user=request.user)
                zprava = 'Kontrola bedny byla uložena.'
                if zmeny_stavu:
                    zprava += ' ' + ', '.join(popis for _, popis in zmeny_stavu) + '.'
                messages.success(request, zprava)
                return redirect('bedna_kontrola', cislo_bedny=bedna.cislo_bedny)
            messages.error(request, 'Kontrolu bedny se nepodařilo uložit. Příčinu najdete ve formuláři Výstupní kontrola.')
    else:
        bedna, kontrola, form, can_edit, current_snapshot, previous_status = load_form()
        snapshot = current_snapshot

    pozadavky_zkousky = {
        typ_zkousky: pozadavek_zkousky(bedna.zakazka.predpis, typ_zkousky)
        for typ_zkousky in TypZkouskyChoice.values
    }

    blokace_zkontrolovano = _bedna_duvody_blokace_zkontrolovano(request.user, bedna)
    ochrana = _ochrana_kontroly_context(request, bedna, kontrola)
    ochrana.update({
        'can_edit': can_edit,
        'ulozene_hodnoty': form.ulozene_hodnoty,
        'is_bound': form.is_bound,
        'snapshot': current_snapshot,
        'stavy_nepotvrzeny': False,
    })
    if can_edit and ochrana['zkontrolovana']:
        try:
            stavy = vyhodnotit_stavy_pri_zkontrolovani(
                bedna, kontrola=KontrolaBedny(
                    cistota=form.ulozene_hodnoty['cistota'], uvolneni=form.ulozene_hodnoty['uvolneni'],
                ),
            )
            ochrana['stavy_nepotvrzeny'] = any(getattr(bedna, field) != value for field, value in stavy.items())
        except ValidationError:
            pass  # Chybějící podklady vysvětluje formulář; náhled nic neukládá.
    return render(request, 'orders/bedna_kontrola.html', {
        'bedna': bedna,
        'kontrola': kontrola,
        'pozadavky': pozadavky_zkousky,
        'form': form,
        'can_edit': can_edit,
        'snapshot': snapshot,
        'ochrana_kontroly': ochrana,
        'can_mark_zkontrolovano': not blokace_zkontrolovano,
        'blokace_zkontrolovano': blokace_zkontrolovano,
        'zkousky': _bedna_zkousky_context(bedna, request.user, form.omezeni_prohybu), 'db_table': 'bedna_scan',
    })


@login_required
@require_http_methods(['GET', 'POST'])
def bedna_mereni_zkousky_view(request, cislo_bedny: int, typ_zkousky: str):
    if typ_zkousky not in TypZkouskyChoice.values:
        raise Http404

    def load_form(*, lock=False):
        queryset = Bedna.objects.select_related('zakazka__predpis', 'zakazka__kamion_prijem__zakaznik')
        if lock:
            queryset = queryset.select_for_update(of=('self',))
        bedna = get_object_or_404(queryset, cislo_bedny=cislo_bedny)
        if not _can_edit_mereni_zkousky(request.user, bedna, typ_zkousky):
            raise PermissionDenied
        measurements = list(
            MereniBedny.objects.filter(kontrola__bedna=bedna, typ_zkousky=typ_zkousky)
            .select_related('zmeril').order_by('poradi')
        )
        formset = MereniBednyFormSet(
            request.POST if request.method == 'POST' else None,
            measurements=measurements, prefix='mereni',
        )
        return bedna, measurements, formset

    if request.method == 'POST':
        with transaction.atomic():
            bedna, measurements, formset = load_form(lock=True)
            valid = formset.is_valid()
            snapshot = request.POST.get('snapshot', '')
            if snapshot != mereni_snapshot(measurements):
                formset.non_form_errors().append(
                    'Měření mezitím změnil jiný uživatel. Načtěte formulář znovu a zkontrolujte aktuální hodnoty.',
                )
                valid = False
            if valid:
                has_values = any(
                    form.cleaned_data.get('hodnota') is not None
                    and not form.cleaned_data.get('DELETE')
                    for form in formset.forms
                )
                if measurements or has_values:
                    kontrola = KontrolaBedny.objects.filter(bedna=bedna).first()
                    if kontrola is None:
                        kontrola = KontrolaBedny(bedna=bedna)
                        kontrola._history_user = request.user
                        kontrola.save()
                    ulozit_mereni_zkousky(kontrola, typ_zkousky, formset, request.user)
                messages.success(request, 'Naměřené hodnoty byly uloženy.')
                return redirect('bedna_kontrola', cislo_bedny=bedna.cislo_bedny)
    else:
        bedna, measurements, formset = load_form()
        snapshot = mereni_snapshot(measurements)

    ochrana = _ochrana_kontroly_context(
        request, bedna, KontrolaBedny.objects.filter(bedna=bedna).first(),
    )
    ochrana['ulozene_mereni'] = [
        {'id': item.pk, 'hodnota': str(item.hodnota)} for item in measurements
    ]
    return render(request, 'orders/bedna_mereni_zkousky.html', {
        'bedna': bedna, 'typ_zkousky': typ_zkousky,
        'nazev_zkousky': TypZkouskyChoice(typ_zkousky).label,
        'rozsah_mereni': rozsah_mereni_zakaznika(bedna.zakazka.kamion_prijem.zakaznik, typ_zkousky),
        'pozadavek': pozadavek_zkousky(bedna.zakazka.predpis, typ_zkousky),
        'pozadavek_prohyb': bedna.limity_prohybu_pro_zkousku(typ_zkousky),
        'formset': formset, 'snapshot': snapshot,
        'ochrana_kontroly': ochrana,
        'db_table': 'bedna_scan',
    })


@login_required
def bedna_scan_navezeni_view(request, cislo_bedny: int):
    """
    Zobrazuje stránku pro označení bedny jako navezené.
    """
    bedna_qs = Bedna.objects.select_related(
        'zakazka',
        'zakazka__kamion_prijem',
        'zakazka__kamion_prijem__zakaznik',
        'pozice',
    )
    bedna = get_object_or_404(bedna_qs, cislo_bedny=cislo_bedny)
    pozice_list = Pozice.objects.order_by('kod')
    aktualni_pozice = bedna.pozice if bedna.pozice else None

    if not (
        request.user.has_perm('orders.mark_bedna_navezeno')
        or request.user.has_perm('orders.change_bedna')
    ):
        raise PermissionDenied
    if bedna.pozastaveno:
        messages.error(request, f'Bedna {bedna.cislo_bedny} je pozastavená a nelze ji označit jako navezenou.')
        return redirect('bedna_scan', cislo_bedny=bedna.cislo_bedny)
    if bedna.stav_bedny not in [StavBednyChoice.PRIJATO, StavBednyChoice.K_NAVEZENI]:
        messages.error(request, f'Bedna {bedna.cislo_bedny} není ve stavu Přijato nebo K navezení.')
        return redirect('bedna_scan', cislo_bedny=bedna.cislo_bedny)


    if request.method == 'POST':
        if request.POST.get('action') != 'mark_navezeno':
            return HttpResponseBadRequest('Neplatná akce.')
        pozice_id = request.POST.get('pozice_id')
        if not pozice_id:
            messages.error(request, 'Vyberte pozici pro navezení.')
            return redirect('bedna_scan_navezeni', cislo_bedny=cislo_bedny)
        with transaction.atomic():
            bedna = get_object_or_404(
                Bedna.objects.select_for_update(),
                cislo_bedny=cislo_bedny,
            )
            pozice = get_object_or_404(Pozice, pk=pozice_id)

            if bedna.stav_bedny not in [StavBednyChoice.PRIJATO, StavBednyChoice.K_NAVEZENI]:
                messages.error(request, f'Bedna {bedna.cislo_bedny} není ve stavu Přijato nebo K navezení.')
                return redirect('bedna_scan', cislo_bedny=bedna.cislo_bedny)

            bedna.stav_bedny = StavBednyChoice.NAVEZENO
            bedna.pozice = pozice
            bedna.save(update_fields=['stav_bedny', 'pozice'])

        messages.success(request, f'Bedna {cislo_bedny} byla navezena na pozici {pozice.kod}.')
        logger.info(
            f"Uživatel {request.user} označil přes QR scan bednu {cislo_bedny} jako NAVEZENO."
        )
        return redirect('provozni_prehledy')

    context = {
        'bedna': bedna,
        'pozice_list': pozice_list,
        'aktualni_pozice': aktualni_pozice,
        'db_table': 'bedna_scan_navezeni',
    }

    return render(
        request,
        'orders/bedna_scan_navezeni.html',
        context
    )


@login_required
def bedna_scan_zakaleno_view(request, cislo_bedny: int):
    """
    Zobrazuje stránku pro označení bedny jako zakalené.
    """
    bedna_qs = Bedna.objects.select_related(
        'zakazka',
        'zakazka__kamion_prijem',
        'zakazka__kamion_prijem__zakaznik',
    )
    bedna = get_object_or_404(bedna_qs, cislo_bedny=cislo_bedny)

    if not request.user.has_perm('orders.scan_mark_bedna_zakaleno'):
        raise PermissionDenied
    if bedna.pozastaveno:
        logger.warning(
            f"Uživatel {request.user} se pokusil označit přes scan bednu {bedna.cislo_bedny} jako zakalenou, "
            f"ale bedna je pozastavená."
        )
        messages.error(request, f'Bedna {bedna.cislo_bedny} je pozastavená a nelze ji označit jako zakalenou.')
        return redirect('bedna_scan', cislo_bedny=bedna.cislo_bedny)
    if bedna.stav_bedny not in STAV_BEDNY_PODMINKA_PRO_ZMENU_NA_ZAKALENO:
        logger.warning(
            f"Uživatel {request.user} se pokusil označit přes scan bednu {bedna.cislo_bedny} jako zakalenou, "
            f"ale stav bedny není povolený pro změnu na zakaleno."
        )
        messages.error(request, f'Bedna {bedna.cislo_bedny} není ve stavu povoleném pro změnu na zakaleno.')
        return redirect('bedna_scan', cislo_bedny=bedna.cislo_bedny)

    if request.method == 'POST':
        if request.POST.get('action') != 'mark_zakaleno':
            return HttpResponseBadRequest('Neplatná akce.')

        with transaction.atomic():
            bedna = get_object_or_404(
                Bedna.objects.select_for_update(),
                cislo_bedny=cislo_bedny,
            )
            if bedna.pozastaveno:
                logger.warning(
                    f"Uživatel {request.user} se pokusil označit přes scan bednu {bedna.cislo_bedny} jako zakalenou, "
                    f"ale bedna je pozastavená."
                )
                messages.error(request, f'Bedna {bedna.cislo_bedny} je pozastavená a nelze ji označit jako zakalenou.')
                return redirect('bedna_scan', cislo_bedny=bedna.cislo_bedny)
            if bedna.stav_bedny not in STAV_BEDNY_PODMINKA_PRO_ZMENU_NA_ZAKALENO:
                logger.warning(
                    f"Uživatel {request.user} se pokusil označit přes scan bednu {bedna.cislo_bedny} jako zakalenou, "
                    f"ale stav bedny není povolený pro změnu na zakaleno."
                )
                messages.error(request, f'Bedna {bedna.cislo_bedny} není ve stavu povoleném pro změnu na zakaleno.')
                return redirect('bedna_scan', cislo_bedny=bedna.cislo_bedny)

            bedna.tryskat, _ = vyhodnotit_tryskani_pri_zakaleni(bedna)
            bedna.stav_bedny = StavBednyChoice.ZAKALENO
            bedna.save(update_fields=['stav_bedny', 'pozice', 'tryskat'])

        messages.success(request, f'Bedna {cislo_bedny} byla označena jako zakalená.')
        logger.info(
            f"Uživatel {request.user} označil přes scan bednu {cislo_bedny} jako ZAKALENO."
        )
        return redirect('provozni_prehledy')

    _, neotryskane_sarze = vyhodnotit_tryskani_pri_zakaleni(bedna)
    return render(
        request,
        'orders/bedna_scan_zakaleno.html',
        {
            'bedna': bedna,
            'neotryskane_sarze': neotryskane_sarze,
            'db_table': 'bedna_scan_zakaleno',
        },
    )


@login_required
def bedna_scan_zkontrolovano_view(request, cislo_bedny: int):
    """
    Zobrazuje stránku pro první dokončení kontroly bedny.
    """
    bedna_qs = Bedna.objects.select_related(
        'zakazka',
        'zakazka__kamion_prijem',
        'zakazka__kamion_prijem__zakaznik',
    )
    bedna = get_object_or_404(bedna_qs, cislo_bedny=cislo_bedny)

    if not request.user.has_perm('orders.mark_bedna_zkontrolovano'):
        raise PermissionDenied
    if bedna.pozastaveno:
        logger.warning(
            f"Uživatel {request.user} se pokusil označit přes scan bednu {bedna.cislo_bedny} jako zkontrolovanou, "
            f"ale bedna je pozastavená."
        )
        messages.error(request, f'Bedna {bedna.cislo_bedny} je pozastavená a nelze ji označit jako zkontrolovanou.')
        return redirect('bedna_kontrola', cislo_bedny=bedna.cislo_bedny)
    if bedna.stav_bedny not in STAV_BEDNY_PODMINKA_PRO_ZMENU_NA_ZKONTROLOVANO:
        logger.warning(
            f"Uživatel {request.user} se pokusil označit přes scan bednu {bedna.cislo_bedny} jako zkontrolovanou, "
            f"ale bedna není ve stavu Zakaleno."
        )
        messages.error(request, f'Bedna {bedna.cislo_bedny} není ve stavu Zakaleno. Kontrolu lze dokončit pouze v tomto stavu.')
        return redirect('bedna_kontrola', cislo_bedny=bedna.cislo_bedny)

    duvody = _bedna_duvody_neuplne_kontroly(bedna)
    if duvody:
        messages.error(request, ' '.join(duvody))
        return redirect('bedna_kontrola', cislo_bedny=bedna.cislo_bedny)

    if request.method == 'POST':
        if request.POST.get('action') != 'mark_zkontrolovano':
            return HttpResponseBadRequest('Neplatná akce.')

        with transaction.atomic():
            bedna = get_object_or_404(
                Bedna.objects.select_for_update().select_related(
                    'zakazka',
                    'zakazka__kamion_prijem',
                    'zakazka__kamion_prijem__zakaznik',
                ),
                cislo_bedny=cislo_bedny,
            )
            if bedna.pozastaveno:
                logger.warning(
                    f"Uživatel {request.user} se pokusil označit přes scan bednu {bedna.cislo_bedny} jako zkontrolovanou, "
                    f"ale bedna je pozastavená."
                )
                messages.error(request, f'Bedna {bedna.cislo_bedny} je pozastavená a nelze ji označit jako zkontrolovanou.')
                return redirect('bedna_kontrola', cislo_bedny=bedna.cislo_bedny)
            if bedna.stav_bedny not in STAV_BEDNY_PODMINKA_PRO_ZMENU_NA_ZKONTROLOVANO:
                logger.warning(
                    f"Uživatel {request.user} se pokusil označit přes scan bednu {bedna.cislo_bedny} jako zkontrolovanou, "
                    f"ale bedna není ve stavu Zakaleno."
                )
                messages.error(request, f'Bedna {bedna.cislo_bedny} není ve stavu Zakaleno. Kontrolu lze dokončit pouze v tomto stavu.')
                return redirect('bedna_kontrola', cislo_bedny=bedna.cislo_bedny)

            duvody = _bedna_duvody_neuplne_kontroly(bedna)
            if duvody:
                messages.error(request, ' '.join(duvody))
                return redirect('bedna_kontrola', cislo_bedny=bedna.cislo_bedny)

            stavy = vyhodnotit_stavy_pri_zkontrolovani(bedna)
            bedna.stav_bedny = StavBednyChoice.ZKONTROLOVANO
            bedna.rovnat = stavy['rovnat']
            bedna.tryskat = stavy['tryskat']
            bedna._history_user = request.user
            bedna._change_reason = DOKONCENI_KONTROLY_REASON
            bedna.save(update_fields=['stav_bedny', 'rovnat', 'tryskat', 'pozice'])

        messages.success(request, f'Bedna {cislo_bedny} byla označena jako zkontrolovaná.')
        logger.info(
            f"Uživatel {request.user} označil přes scan bednu {cislo_bedny} jako ZKONTROLOVANO."
        )
        return redirect('bedna_kontrola', cislo_bedny=bedna.cislo_bedny)

    context = {
        'bedna': bedna,
        'stavy_po_kontrole': vyhodnotit_stavy_pri_zkontrolovani(bedna),
        'db_table': 'bedna_scan_zkontrolovano',
    }
    return render(request, 'orders/bedna_scan_zkontrolovano.html', context)


@login_required
def bedna_scan_pohyb_view(request, cislo_bedny: int):
    """
    Zobrazuje detail bedny pro skenování pohybu.
    """
    bedna = get_object_or_404(
        Bedna.objects.select_related(
            'zakazka',
            'zakazka__kamion_prijem',
            'zakazka__kamion_prijem__zakaznik',
        ),
        cislo_bedny=cislo_bedny,
    )
    krok_ids = list(
        SarzeKrokBedna.objects
        .filter(bedna=bedna)
        .values_list('krok_id', flat=True)
        .distinct()
    )
    pohyb = []
    pohyb_by_sarze = {}
    pohyb_by_krok = {}
    polozky = (
        SarzeKrokBedna.objects
        .filter(krok_id__in=krok_ids)
        .select_related('krok', 'krok__sarze', 'krok__zarizeni', 'bedna', 'bedna__zakazka')
        .order_by('krok__datum', 'krok__zacatek', 'krok__sarze__cislo_sarze', 'krok__poradi', '-patro', 'pk')
    )
    for polozka in polozky:
        krok_group = pohyb_by_krok.get(polozka.krok_id)
        if krok_group is None:
            sarze_group = pohyb_by_sarze.get(polozka.krok.sarze_id)
            if sarze_group is None:
                sarze_group = {
                    'sarze': polozka.krok.sarze,
                    'kroky': [],
                }
                pohyb_by_sarze[polozka.krok.sarze_id] = sarze_group
                pohyb.append(sarze_group)

            krok_group = {
                'krok': polozka.krok,
                'patra': [],
                'patra_by_number': {},
            }
            pohyb_by_krok[polozka.krok_id] = krok_group
            sarze_group['kroky'].append(krok_group)

        patro_group = krok_group['patra_by_number'].get(polozka.patro)
        if patro_group is None:
            patro_group = {
                'patro': polozka.patro,
                'polozky': [],
            }
            krok_group['patra_by_number'][polozka.patro] = patro_group
            krok_group['patra'].append(patro_group)

        patro_group['polozky'].append(polozka)

    for sarze_group in pohyb:
        for krok_group in sarze_group['kroky']:
            for patro_group in krok_group['patra']:
                prirad_barvy_polozkam_pater(patro_group['polozky'])
            krok_group.pop('patra_by_number', None)
    nastav_porovnani_kroku_s_nakladanim(pohyb)

    return render(
        request,
        'orders/bedna_scan_pohyb.html',
        {
            'bedna': bedna,
            'pohyb': pohyb,
            'db_table': 'bedna_scan_pohyb',
        },
    )


# Typy cílových pracovišť pro oprávnění can_move_sarze_limited.
SARZE_LIMITED_MOVE_DEVICE_TYPES = (TypZarizeniChoice.TRYSKAC,)


def _can_move_sarze_scan(user):
    """
    Kontroluje, zda má uživatel oprávnění přesunout šarži.
    """
    return (
        user.has_perm('orders.can_move_sarze')
        or user.has_perm('orders.can_move_sarze_limited')
    )

def _can_change_sarze_scan(user):
    """
    Kontroluje, zda má uživatel oprávnění změnit šarži.
    """
    return user.has_perms((
        'orders.change_sarzekrok',
        'orders.change_sarzekrokbedna',
    ))


def _can_change_stav_sarze_operator(user):
    return user.has_perm('orders.change_stav_sarze_operator')


def _can_change_stav_sarze_kontrolor(user):
    return user.has_perm('orders.change_stav_sarze_kontrolor')


def _sarze_contains_zelezo(sarze):
    return sarze.has_mimo_db_items()


SARZE_SCAN_OPERATOR_STATE_ACTIONS = {
    'mark_nalozena': (
        StavSarzeChoice.ZAPLANOVANA,
        StavSarzeChoice.NALOZENA,
        'Šarže byla označena jako naložená.',
        'Označit Naložená',
        'btn-success',
    ),
    'mark_zakalena_ke_kontrole': (
        StavSarzeChoice.NALOZENA,
        StavSarzeChoice.ZAKALENA_KE_KONTROLE,
        'Šarže byla označena jako zakalená ke kontrole.',
        'Označit zakalená ke kontrole',
        'btn-primary',
    ),
    'mark_vylozena_ke_kontrole': (
        StavSarzeChoice.NALOZENA,
        StavSarzeChoice.VYLOZENA_KE_KONTROLE,
        'Šarže byla označena jako vyložená ke kontrole.',
        'Označit vyložená ke kontrole',
        'btn-warning',
    ),
    'mark_ukoncena': (
        StavSarzeChoice.ZKONTROLOVANA_K_VYLOZENI,
        StavSarzeChoice.UKONCENA,
        'Šarže byla ukončena.',
        'Ukončit šarži',
        'btn-outline-danger',
    ),
}


SARZE_SCAN_KONTROLOR_STATE_ACTIONS = {
    'mark_zkontrolovana_k_vylozeni': (
        StavSarzeChoice.ZAKALENA_KE_KONTROLE,
        StavSarzeChoice.ZKONTROLOVANA_K_VYLOZENI,
        'Šarže byla označena jako zkontrolovaná k vyložení.',
        'Označit na zkontrolovaná k vyložení',
        'btn-info',
    ),
    'mark_ukoncena_kontrolor': (
        StavSarzeChoice.VYLOZENA_KE_KONTROLE,
        StavSarzeChoice.UKONCENA,
        'Šarže byla ukončena.',
        'Ukončit šarži',
        'btn-outline-danger',
    ),
}


def _get_sarze_scan_state_action_config(user, action):
    if action in SARZE_SCAN_OPERATOR_STATE_ACTIONS:
        if not _can_change_stav_sarze_operator(user):
            raise PermissionDenied
        return SARZE_SCAN_OPERATOR_STATE_ACTIONS[action]
    elif action in SARZE_SCAN_KONTROLOR_STATE_ACTIONS:
        if not _can_change_stav_sarze_kontrolor(user):
            raise PermissionDenied
        return SARZE_SCAN_KONTROLOR_STATE_ACTIONS[action]
    return None


def _validate_sarze_scan_state_action(request, sarze, action):
    config = _get_sarze_scan_state_action_config(request.user, action)
    if config is None:
        return False
    source_state, target_state, success_message, button_label, button_class = config
    if not _sarze_contains_zelezo(sarze):
        messages.error(request, 'Stav šarže lze touto akcí měnit jen u šarží se železem.')
        return None
    if sarze.stav_sarze != source_state:
        messages.error(request, 'Stav šarže nelze změnit z aktuálního stavu.')
        return None
    return {
        'source_state': source_state,
        'target_state': target_state,
        'success_message': success_message,
        'button_label': button_label,
        'button_class': button_class,
    }


def _handle_sarze_scan_state_action(request, sarze):
    action = request.POST.get('action')
    action_config = _validate_sarze_scan_state_action(request, sarze, action)
    if action_config is False:
        return False
    if action_config is None:
        return True

    sarze.stav_sarze = action_config['target_state']
    sarze.save(update_fields=['stav_sarze'])
    messages.success(request, action_config['success_message'])
    return True


def _style_sarze_scan_move_form(form):
    """
    Aplikuje stylování na formulář pro přesun šarže.
    """
    form.fields['datum'].widget = django_forms.DateInput(
        attrs={'class': 'form-control', 'type': 'date'},
        format='%Y-%m-%d',
    )
    form.fields['zacatek'].widget = django_forms.TimeInput(
        attrs={'class': 'form-control', 'type': 'time'},
        format='%H:%M',
    )
    form.fields['datum_konce'].widget = django_forms.DateInput(
        attrs={'class': 'form-control', 'type': 'date'},
        format='%Y-%m-%d',
    )
    form.fields['konec'].widget = django_forms.TimeInput(
        attrs={'class': 'form-control', 'type': 'time'},
        format='%H:%M',
    )
    form.fields['zarizeni'].widget.attrs.update({'class': 'form-select'})
    for field_name in ('operator', 'program', 'alarm', 'poznamka'):
        form.fields[field_name].widget.attrs.update({'class': 'form-control'})


def _build_sarze_scan_move_preview_rows(source_rows, selected_row_ids):
    """
    Vytvoří náhledové řádky pro přesun šarže.
    """
    preview_rows = _build_sarzekrokbedna_preview_rows(source_rows)
    for preview_row, source_row in zip(preview_rows, source_rows):
        preview_row['id'] = source_row.pk
        preview_row['selected'] = source_row.pk in selected_row_ids
    return preview_rows


def _can_print_sarze_pruvodka(user):
    return (
        user.has_perm('orders.view_sarzekrok')
        and user.has_perm('orders.view_sarzekrokbedna')
    )


@login_required
@never_cache
def sarze_scan_view(request, cislo_sarze: int):
    """
    Zobrazuje detail šarže při naskenování čárového kódu.
    """
    sarze = get_object_or_404(Sarze, cislo_sarze=cislo_sarze)
    if request.method == 'POST':
        if _handle_sarze_scan_state_action(request, sarze):
            return redirect('sarze_scan', cislo_sarze=sarze.cislo_sarze)

    kroky = list(
        SarzeKrok.objects
        .filter(sarze=sarze)
        .select_related('sarze', 'zarizeni')
        .order_by('-poradi', '-datum', '-zacatek', '-pk')
    )
    krok_groups = []
    krok_groups_by_id = {}
    for krok in kroky:
        krok_group = {
            'krok': krok,
            'patra': [],
            'patra_by_number': {},
        }
        krok_groups_by_id[krok.pk] = krok_group
        krok_groups.append(krok_group)

    polozky = (
        SarzeKrokBedna.objects
        .filter(krok__sarze=sarze)
        .select_related('krok', 'krok__zarizeni', 'bedna', 'bedna__zakazka')
        .order_by('krok__poradi', 'patro', 'bedna__cislo_bedny', 'pk')
    )
    for polozka in polozky:
        krok_group = krok_groups_by_id.get(polozka.krok_id)
        if krok_group is None:
            continue

        patro_group = krok_group['patra_by_number'].get(polozka.patro)
        if patro_group is None:
            patro_group = {
                'patro': polozka.patro,
                'polozky': [],
            }
            krok_group['patra_by_number'][polozka.patro] = patro_group
            krok_group['patra'].append(patro_group)

        patro_group['polozky'].append(polozka)

    for krok_group in krok_groups:
        krok_group.pop('patra_by_number', None)

    tisk_krok, tisk_error_message = get_tisk_pruvodky_vruty_krok(sarze)
    if not _can_print_sarze_pruvodka(request.user):
        tisk_krok = None
        tisk_error_message = 'Náhled tisku není dostupný.'

    return render(
        request,
        'orders/sarze_scan_detail.html',
        {
            'sarze': sarze,
            'kroky': krok_groups,
            'last_krok': kroky[0] if kroky else None,
            'can_move_sarze': _can_move_sarze_scan(request.user),
            'can_change_sarze': _can_change_sarze_scan(request.user),
            'can_change_stav_sarze_operator': _can_change_stav_sarze_operator(request.user),
            'can_change_stav_sarze_kontrolor': _can_change_stav_sarze_kontrolor(request.user),
            'sarze_has_zelezo': _sarze_contains_zelezo(sarze),
            'tisk_pruvodky_krok': tisk_krok,
            'tisk_pruvodky_unavailable_message': tisk_error_message,
            'db_table': 'sarze_scan',
        },
    )


@login_required
@never_cache
def sarze_scan_stav_view(request, cislo_sarze: int, action: str):
    sarze = get_object_or_404(Sarze, cislo_sarze=cislo_sarze)
    action_config = _validate_sarze_scan_state_action(request, sarze, action)
    if action_config is False:
        raise Http404
    if action_config is None:
        return redirect('sarze_scan', cislo_sarze=sarze.cislo_sarze)

    if request.method == 'POST':
        if request.POST.get('action') != action:
            return HttpResponseBadRequest('Neplatná akce.')

        sarze.stav_sarze = action_config['target_state']
        sarze.save(update_fields=['stav_sarze'])
        messages.success(request, action_config['success_message'])
        return redirect('sarze_scan', cislo_sarze=sarze.cislo_sarze)

    return render(
        request,
        'orders/sarze_scan_stav.html',
        {
            'sarze': sarze,
            'action': action,
            'button_label': action_config['button_label'],
            'button_class': action_config['button_class'],
            'target_state_label': StavSarzeChoice(action_config['target_state']).label,
            'db_table': 'sarze_scan_stav',
        },
    )


@login_required
@permission_required('orders.view_sarzekrok', raise_exception=True)
@permission_required('orders.view_sarzekrokbedna', raise_exception=True)
def sarze_scan_tisk_pruvodky_view(request, cislo_sarze: int):
    sarze = get_object_or_404(Sarze, cislo_sarze=cislo_sarze)
    krok, error_message = get_tisk_pruvodky_vruty_krok(sarze)
    if error_message:
        messages.error(request, error_message)
        return redirect('sarze_scan', cislo_sarze=sarze.cislo_sarze)

    filename = f"sarze_{sarze.pk}_pruvodka_vruty.pdf"
    return build_tisk_pruvodky_vruty_response(request, krok, filename)


@login_required
def sarze_scan_presunout_view(request, cislo_sarze: int, krok_id: int):
    """
    Zobrazuje stránku pro přesun šarže do dalšího kroku.
    """
    if not _can_move_sarze_scan(request.user):
        raise PermissionDenied

    source_krok = get_object_or_404(
        SarzeKrok.objects.select_related('sarze', 'zarizeni'),
        pk=krok_id,
        sarze__cislo_sarze=cislo_sarze,
    )
    source_rows = list(
        SarzeKrokBedna.objects
        .filter(krok=source_krok)
        .select_related('bedna', 'bedna__zakazka')
        .order_by('pk')
    )
    action_token = request.POST.get('_sarzekrok_action_token') or uuid.uuid4().hex
    selected_source_row_ids = {row.pk for row in source_rows}

    form = SarzeKrokActionInitForm(
        request.POST if request.method == 'POST' else None,
        initial={
            'datum': timezone.localdate(),
            'zacatek': timezone.localtime().time().replace(second=0, microsecond=0),
            'operator': request.user.get_full_name() or request.user.username,
        },
        sarze=source_krok.sarze,
    )
    if not request.user.has_perm('orders.can_move_sarze'):
        form.fields['zarizeni'].queryset = form.fields['zarizeni'].queryset.filter(
            typ_zarizeni__in=SARZE_LIMITED_MOVE_DEVICE_TYPES,
        )
    _style_sarze_scan_move_form(form)

    if not source_krok.konec:
        messages.warning(
            request,
            'Původní krok šarže nemá vyplněný konec, nezapomeňte jej vyplnit.',
        )

    if request.method == 'POST':
        selected_source_row_ids = {
            int(row_id)
            for row_id in request.POST.getlist('source_row_ids')
            if row_id.isdigit()
        }
        selected_source_rows = [
            row for row in source_rows if row.pk in selected_source_row_ids
        ]
        if source_rows and not selected_source_rows:
            form.add_error(None, 'Vyberte alespoň jednu položku ke kopírování.')
        if form.is_valid():
            target_krok, copied_count, created = _create_sarzekrok_and_copy_rows(
                source_krok,
                selected_source_rows,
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
                messages.success(
                    request,
                    f'Vytvořen krok {target_krok.poradi} šarže {target_krok.sarze} a zkopírováno {copied_count} řádků.',
                )
                logger.info(
                    f"Uživatel {request.user} vytvořil přes scan nový krok šarže {target_krok.sarze} "
                    f"(zdrojový krok ID {source_krok.pk}, nový krok ID {target_krok.pk}, "
                    f"zkopírováno {copied_count} z {len(selected_source_rows)} vybraných řádků)."
                )
            else:
                messages.warning(
                    request,
                    f'Opakované odeslání bylo ignorováno. Používá se již vytvořený krok {target_krok.poradi}.',
                )
                logger.warning(
                    f"Uživatel {request.user} opakovaně odeslal scan přesun šarže {target_krok.sarze}; "
                    f"použit existující krok ID {target_krok.pk} pro token {action_token}."
                )
            return redirect('sarze_scan', cislo_sarze=source_krok.sarze.cislo_sarze)
        logger.warning(
            f"Uživatel {request.user} odeslal neplatný formulář pro scan přesun šarže "
            f"{source_krok.sarze} ze zdrojového kroku ID {source_krok.pk}. Chyby: {form.errors.as_json()}"
        )
    predicted_poradi = (
        SarzeKrok.objects
        .filter(sarze=source_krok.sarze)
        .aggregate(max_poradi=Max('poradi'))['max_poradi'] or 0
    ) + 1

    return render(
        request,
        'orders/sarze_scan_presunout.html',
        {
            'sarze': source_krok.sarze,
            'source_krok': source_krok,
            'form': form,
            'source_row_preview': _build_sarze_scan_move_preview_rows(source_rows, selected_source_row_ids),
            'source_row_count': len(source_rows),
            'predicted_poradi': predicted_poradi,
            'action_token': action_token,
            'db_table': 'sarze_scan_presunout',
        },
    )


@login_required
@permission_required('orders.change_sarzekrok', raise_exception=True)
@permission_required('orders.change_sarzekrokbedna', raise_exception=True)
def sarze_scan_change_krok_view(request, cislo_sarze: int, krok_id: int):
    """
    Zobrazuje stránku pro změnu kroku šarže.
    """
    krok = get_object_or_404(
        SarzeKrok.objects.select_related('sarze', 'zarizeni'),
        pk=krok_id,
        sarze__cislo_sarze=cislo_sarze,
    )
    polozky = list(
        SarzeKrokBedna.objects
        .filter(krok=krok)
        .select_related('bedna', 'bedna__zakazka', 'bedna__zakazka__kamion_prijem__zakaznik')
        .order_by('patro', 'bedna__cislo_bedny', 'pk')
    )

    if request.method == 'POST':
        form = SarzeScanKrokChangeForm(request.POST, instance=krok)
        delete_row_ids = {
            int(row_id)
            for row_id in request.POST.getlist('delete_row_ids')
            if row_id.isdigit()
        }
        if form.is_valid():
            with transaction.atomic():
                form.save()
                deleted_count = 0
                if delete_row_ids:
                    deleted_count, _ = (
                        SarzeKrokBedna.objects
                        .filter(krok=krok, pk__in=delete_row_ids)
                        .delete()
                    )
            message = f'Krok {krok.poradi} šarže {krok.sarze} byl uložen.'
            if delete_row_ids:
                message = f'{message} Smazáno položek: {deleted_count}.'
            messages.success(request, message)
            logger.info(
                f"Uživatel {request.user} upravil přes scan krok ID {krok.pk} šarže {krok.sarze} "
                f"(smazáno položek {deleted_count}, požadováno ke smazání {len(delete_row_ids)})."
            )
            return redirect('sarze_scan', cislo_sarze=krok.sarze.cislo_sarze)
        logger.warning(
            f"Uživatel {request.user} odeslal neplatný formulář pro scan úpravu kroku ID {krok.pk} "
            f"šarže {krok.sarze}. Chyby: {form.errors.as_json()}"
        )
    else:
        form = SarzeScanKrokChangeForm(instance=krok)

    return render(
        request,
        'orders/sarze_scan_change_krok.html',
        {
            'sarze': krok.sarze,
            'krok': krok,
            'form': form,
            'polozky': polozky,
            'db_table': 'sarze_scan_change_krok',
        },
    )


@login_required
def bedna_skener_view(request):
    """
    Zobrazuje stránku pro skenování bedny.
    """
    return render(
        request,
        'orders/bedna_skener.html',
        {
            'db_table': 'bedna_skener',
        },
    )


@login_required
def bedna_skener_ctecka_view(request):
    """
    Zobrazuje stránku pro skenování bedny čtečkou nebo ruční zadání čísla bedny.
    """
    kontrola_mode = (request.POST.get('cil') or request.GET.get('cil')) == 'kontrola'
    if kontrola_mode:
        if not _can_view_kontrola_bedny(request.user):
            raise PermissionDenied
    elif not request.user.has_perm('orders.view_bedna'):
        raise PermissionDenied

    if request.method == 'POST':
        form = BednaSkenerCteckaForm(request.POST)
        if form.is_valid():
            cislo_bedny = form.cleaned_data['cislo_bedny']
            if not Bedna.objects.filter(cislo_bedny=cislo_bedny).exists():
                messages.error(request, f'Bedna {cislo_bedny} neexistuje.')
                if kontrola_mode:
                    return redirect(f"{reverse('bedna_skener_ctecka')}?cil=kontrola")
                return redirect('bedna_skener_ctecka')
            if kontrola_mode:
                return redirect('bedna_kontrola', cislo_bedny=cislo_bedny)
            return redirect('bedna_scan', cislo_bedny=cislo_bedny)
        else:
            messages.error(request, 'Neplatné číslo bedny.')
    else:
        form = BednaSkenerCteckaForm()

    return render(
        request,
        'orders/bedna_skener_ctecka.html',
        {
            'db_table': 'bedna_skener_ctecka',
            'form': form,
            'kontrola_mode': kontrola_mode,
        },
    )


@login_required
def sarze_skener_ctecka_view(request):
    """
    Zobrazuje stránku pro skenování šarže.
    """
    if request.method == 'POST':
        form = SarzeSkenerCteckaForm(request.POST)
        if form.is_valid():
            cislo_sarze = form.cleaned_data['cislo_sarze']
            if not Sarze.objects.filter(cislo_sarze=cislo_sarze).exists():
                messages.error(request, f'Šarže {cislo_sarze} neexistuje.')
                return redirect('sarze_skener_ctecka')
            return redirect('sarze_scan', cislo_sarze=cislo_sarze)
        else:
            messages.error(request, 'Neplatné číslo šarže.')
    else:
        form = SarzeSkenerCteckaForm() 

    return render(
        request,
        'orders/sarze_skener_ctecka.html',
        {
            'db_table': 'sarze_skener_ctecka',
            'form': form,
        },
    )


@login_required
@permission_required('orders.add_sarze', raise_exception=True)
@permission_required('orders.add_sarzekrok', raise_exception=True)
@permission_required('orders.add_sarzekrokbedna', raise_exception=True)
def rychle_zalozeni_sarze_view(request):
    """
    Zobrazuje stránku pro rychlé založení šarže a jejího prvního kroku.
    """
    cancel_url = _safe_return_url(request, reverse('provozni_prehledy'))
    cislo_pracoviste = _cislo_pracoviste_z_query(request)
    if cislo_pracoviste is None:
        return _redirect_invalid_rychle_zalozeni(
            request,
            'Rychlé založení šarže spusťte přes konkrétní pracoviště.',
        )

    if request.method == 'POST':
        form = RychleZalozeniSarzeForm(
            request.POST,
            locked_cislo_pracoviste=cislo_pracoviste,
        )
        if form.is_valid():
            sarze, krok = form.save()
            messages.success(request, f'Šarže {sarze} a první krok byly uloženy.')
            logger.info(
                f"Uživatel {request.user} vytvořil šarži {sarze} a její první krok {krok.pk}."
            )
            return redirect('rychle_zalozeni_sarze_patro', krok_id=krok.pk, patro=1)
    else:
        initial = {
            'operator': request.user.get_full_name() or request.user.username,
            'cislo_pracoviste': cislo_pracoviste,
        }
        form = RychleZalozeniSarzeForm(
            initial=initial,
            locked_cislo_pracoviste=cislo_pracoviste,
        )

    return render(
        request,
        'orders/rychle_zalozeni_sarze.html',
        {
            'form': form,
            'db_table': 'rychle_zalozeni_sarze',
            'cancel_url': cancel_url,
        },
    )


@login_required
@permission_required('orders.view_sarzekrok', raise_exception=True)
@permission_required('orders.view_sarzekrokbedna', raise_exception=True)
def rychle_zalozeni_sarze_pracoviste_prehled_view(request, cislo_pracoviste):
    """
    Pokud existuje otevřený krok nakládání pro zadané číslo pracoviště,
    přesměruje na přehled šarže, jinak přesměruje na stránku pro rychlé založení šarže.
    Vhodné pro použití při skenování čárového kódu pracoviště, kdy se uživatel dostane přímo na stránku pro založení šarže,
    pokud ještě žádná šarže na daném pracovišti není otevřená nebo do přehledu aktuálně nakládané šarže.
    """
    if cislo_pracoviste < 1 or cislo_pracoviste > 6:
        return _redirect_invalid_rychle_zalozeni(
            request,
            'Neplatné číslo pracoviště.',
        )

    otevreny_krok = _otevreny_krok_pracoviste(cislo_pracoviste)
    
    if otevreny_krok is None:
        return redirect(f"{reverse('rychle_zalozeni_sarze')}?cislo_pracoviste={cislo_pracoviste}")

    return redirect(
        'rychle_zalozeni_sarze_prehled',
        krok_id=otevreny_krok.pk,
    )


@login_required
@permission_required('orders.add_sarzekrokbedna', raise_exception=True)
@permission_required('orders.change_sarzekrokbedna', raise_exception=True)
def rychle_zalozeni_sarze_patro_view(request, krok_id, patro):
    """
    Zobrazuje stránku pro rychlé založení nebo úpravu patra šarže.
    Kontroluje, jestli je daný krok pro pracoviště Nakládání a
    jestli je pro daný krok šarže otevřené pracoviště nakládání.
    """
    krok = get_object_or_404(
        SarzeKrok.objects.select_related('sarze', 'zarizeni'),
        pk=krok_id,
    )

    invalid_krok_response = _validate_rychle_zalozeni_krok(request, krok, 'upravit patro', 'prehled')
    if invalid_krok_response is not None:
        return invalid_krok_response
    
    if patro < 1 or patro > 6:
        logger.warning(
            f"Uživatel {request.user} se pokusil upravit patro šarže {krok.sarze} "
            f"na neplatné číslo patra {patro}."
        )
        return _redirect_invalid_rychle_zalozeni_patro(
            request,
            krok,
            'Číslo patra musí být mezi 1 a 6.',
        )

    existing_items = list(
        krok.krok_bedny
        .filter(patro=patro)
        .select_related('bedna')
        .order_by('pk')
    )
    max_patro = krok.krok_bedny.aggregate(max_patro=Max('patro'))['max_patro']
    user_can_delete_patro = request.user.has_perm('orders.delete_sarzekrokbedna_patro')
    is_last_patro = bool(existing_items) and max_patro == patro
    can_delete_patro = user_can_delete_patro and is_last_patro
    initial = [
        {
            'bedna': item.bedna_id,
            'procent_z_patra': item.procent_z_patra,
        }
        for item in existing_items
    ]
    visible_rows = 5
    extra_rows = max(visible_rows - len(initial), 0)
    PatroFormSet = get_sarze_krok_patro_formset(extra=extra_rows)

    if request.method == 'POST':
        if request.POST.get('action') == 'delete_floor':
            if not user_can_delete_patro:
                raise PermissionDenied

            with transaction.atomic():
                locked_krok = SarzeKrok.objects.select_for_update().get(pk=krok.pk)
                current_max_patro = locked_krok.krok_bedny.aggregate(max_patro=Max('patro'))['max_patro']
                if current_max_patro != patro:
                    messages.error(request, 'Smazat lze pouze poslední patro kroku šarže.')
                    return redirect('rychle_zalozeni_sarze_patro', krok_id=krok.pk, patro=patro)

                deleted_count = 0
                for item in locked_krok.krok_bedny.filter(patro=patro):
                    item._history_user = request.user
                    item._change_reason = FLOOR_DELETED_REASON
                    deleted_count += item.delete()[0]

            messages.success(request, f'{patro}. patro bylo smazáno.')
            logger.info(
                f"Uživatel {request.user} smazal {patro}. patro kroku {krok.pk} šarže {krok.sarze} "
                f"(smazáno položek {deleted_count})."
            )
            return redirect('rychle_zalozeni_sarze_prehled', krok_id=krok.pk)

        if request.POST.get('action') == 'finish':
            return redirect('rychle_zalozeni_sarze_prehled', krok_id=krok.pk)

        formset = PatroFormSet(request.POST, prefix='polozky', form_kwargs={'bedna_only': True})
        if formset.is_valid():
            with transaction.atomic():
                locked_krok = SarzeKrok.objects.select_for_update().get(pk=krok.pk)
                locked_krok.krok_bedny.filter(patro=patro).delete()

                for item_form in formset.active_forms():
                    data = item_form.cleaned_data
                    bedna = data.get('bedna')
                    item = SarzeKrokBedna(
                        krok=locked_krok,
                        bedna=bedna,
                        patro=patro,
                        procent_z_patra=data['procent_z_patra'],
                    )
                    item.full_clean()
                    item.save()

            if request.POST.get('action') == 'next':
                messages.success(request, f'{patro}. patro bylo uloženo.')
                logger.info(
                    f"Uživatel {request.user} uložil {patro}. patro kroku {krok.pk} šarže {krok.sarze} "
                    f"a pokračuje na další patro."
                )
                return redirect(
                    'rychle_zalozeni_sarze_patro',
                    krok_id=krok.pk,
                    patro=patro + 1,
                )

            messages.success(request, f'Byla vytvořena nebo upravena šarže {krok.sarze}.')
            logger.info(
                f"Uživatel {request.user} uložil {patro}. patro kroku {krok.pk} šarže {krok.sarze} "
                f"a dokončil úpravu patra."
            )
            return redirect('rychle_zalozeni_sarze_prehled', krok_id=krok.pk)
    else:
        formset = PatroFormSet(initial=initial, prefix='polozky', form_kwargs={'bedna_only': True})

    return render(
        request,
        'orders/rychle_zalozeni_sarze_patro.html',
        {
            'formset': formset,
            'krok': krok,
            'patro': patro,
            'show_delete_patro_button': user_can_delete_patro and bool(existing_items),
            'can_delete_patro': can_delete_patro,
            'is_last_patro': is_last_patro,
            'max_patro': max_patro,
            'db_table': 'rychle_zalozeni_sarze',
        },
    )


@login_required
@permission_required('orders.view_sarzekrok', raise_exception=True)
@permission_required('orders.view_sarzekrokbedna', raise_exception=True)
def rychle_zalozeni_sarze_prehled_view(request, krok_id):
    """
    Zobrazuje přehled šarže a jejích pater.
    """
    krok = get_object_or_404(
        SarzeKrok.objects.select_related('sarze', 'zarizeni'),
        pk=krok_id,
    )
    invalid_krok_response = _validate_rychle_zalozeni_krok(request, krok, 'zobrazit přehled', 'provozni')
    if invalid_krok_response is not None:
        return invalid_krok_response

    items = list(
        krok.krok_bedny
        .select_related('bedna')
        .order_by('-patro', 'pk')
    )
    prirad_barvy_polozkam_pater(items)
    nove_patro = max((item.patro for item in items), default=0) + 1
    sarze_s_bednami = bool(
        krok.krok_bedny
        .filter(bedna__isnull=False)
        .exists()
    )

    return render(
        request,
        'orders/rychle_zalozeni_sarze_prehled.html',
        {
            'krok': krok,
            'items': items,
            'nove_patro': nove_patro,
            'sarze_s_bednami': sarze_s_bednami,
            'db_table': 'rychle_zalozeni_sarze',
        },
    )


@login_required
@permission_required('orders.view_sarzekrok', raise_exception=True)
@permission_required('orders.view_sarzekrokbedna', raise_exception=True)
def rychle_zalozeni_sarze_tisk_view(request, krok_id):
    """
    Zobrazuje stránku pro tisk šarže a jejích pater.
    """
    krok = get_object_or_404(
        SarzeKrok.objects.select_related('sarze', 'zarizeni'),
        pk=krok_id,
    )
    invalid_krok_response = _validate_rychle_zalozeni_krok(request, krok, 'vytisknout průvodku', 'provozni')
    if invalid_krok_response is not None:
        return invalid_krok_response

    filename = f"sarze_{krok.sarze_id}_krok_{krok.pk}.pdf"
    return build_tisk_pruvodky_vruty_response(request, krok, filename)


@login_required
@permission_required('orders.change_sarze', raise_exception=True)
@permission_required('orders.change_sarzekrok', raise_exception=True)
def rychle_zalozeni_sarze_upravit_view(request, krok_id):
    """
    Zobrazuje stránku pro rychlé založení nebo úpravu patra šarže.
    """
    krok = get_object_or_404(
        SarzeKrok.objects.select_related('sarze', 'zarizeni'),
        pk=krok_id,
        poradi=1,
    )
    invalid_krok_response = _validate_rychle_zalozeni_krok_base(request, krok, 'upravit krok')
    if invalid_krok_response is not None:
        return invalid_krok_response

    sarze = krok.sarze
    fallback_cancel_url = reverse('rychle_zalozeni_sarze_prehled', args=[krok.pk])
    cancel_url = _safe_return_url(request, fallback_cancel_url)
    if request.method == 'POST':
        form = RychleZalozeniSarzeForm(request.POST, sarze=sarze, krok=krok)
        if form.is_valid():
            sarze, krok = form.save()
            messages.success(request, f'Byla upravena šarže {sarze}.')
            logger.info(
                f"Uživatel {request.user} upravil šarži {sarze} a její první krok {krok.pk}."
            )
            if krok.konec is not None:
                return redirect('provozni_prehledy')
            return redirect('rychle_zalozeni_sarze_prehled', krok_id=krok.pk)
    else:
        form = RychleZalozeniSarzeForm(sarze=sarze, krok=krok)

    return render(
        request,
        'orders/rychle_zalozeni_sarze.html',
        {
            'form': form,
            'krok': krok,
            'is_edit': True,
            'db_table': 'rychle_zalozeni_sarze',
            'cancel_url': cancel_url,
        },
    )

 
def _format_hours(hours_value):
    return f"{hours_value:.1f}".replace('.', ',')


def _format_tuny(value):
    if value is None:
        return '0'
    return f"{value / 1000:.1f}".replace('.', ',')


def _kg_to_int(value):
    if value is None:
        return 0
    try:
        return int(Decimal(value).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    except Exception:
        logger.warning("Nepodařilo se převést hodnotu na celé kg.", exc_info=True)
        return 0


def _format_kg(value):
    return f"{_kg_to_int(value):,}".replace(',', ' ')


def _format_price(value):
    try:
        return f"{Decimal(value or 0).quantize(Decimal('1'), rounding=ROUND_HALF_UP):,}".replace(',', ' ')
    except Exception:
        logger.warning("Nepodařilo se naformátovat cenu.", exc_info=True)
        return '0'


def _calc_prostoj_minutes(kroky_list):
    """
    Vypočítá celkový prostoj v minutách pro seznam kroků.
    Pro každou prodlevu se odečte 10 minut, pokud je prodleva větší než 10 minut.
    """
    total_minutes = 0
    for krok in kroky_list:
        prodleva = krok.prodleva
        if isinstance(prodleva, int):
            total_minutes += max(prodleva - 10, 0)
    return total_minutes


def _first_use_sarzekrokbedna_qs(target_date, device_codes):
    """
    Vrací queryset pro první použití bedny v daném dni a na daných zařízeních.
    """
    sarze_krok_bedny = (
        SarzeKrokBedna.objects
        .filter(
            krok__datum=target_date,
            krok__zarizeni__kod_zarizeni__in=device_codes,
            bedna__isnull=False,
            bedna__hmotnost__isnull=False,
            bedna__hmotnost__gt=0,
        )
        .select_related('krok', 'krok__sarze', 'krok__zarizeni', 'bedna')
    )

    prior_exists = SarzeKrokBedna.objects.filter(
        bedna_id=OuterRef('bedna_id'),
        krok__zarizeni_id=OuterRef('krok__zarizeni_id'),
    ).exclude(pk=OuterRef('pk')).filter(
        Q(krok__datum__lt=OuterRef('krok__datum'))
        | Q(
            krok__datum=OuterRef('krok__datum'),
            krok__zacatek__lt=OuterRef('krok__zacatek'),
        )
        | Q(
            krok__datum=OuterRef('krok__datum'),
            krok__zacatek=OuterRef('krok__zacatek'),
            krok__poradi__lt=OuterRef('krok__poradi'),
        )
    )

    same_krok_prior_exists = SarzeKrokBedna.objects.filter(
        krok_id=OuterRef('krok_id'),
        bedna_id=OuterRef('bedna_id'),
    ).exclude(pk=OuterRef('pk')).filter(
        Q(patro__lt=OuterRef('patro'))
        | Q(patro=OuterRef('patro'), pk__lt=OuterRef('pk'))
    )

    return sarze_krok_bedny.annotate(
        has_prior=Exists(prior_exists),
        has_same_krok_prior=Exists(same_krok_prior_exists),
    ).filter(
        has_prior=False,
        has_same_krok_prior=False,
    )


def _first_use_sarzekrokbedna_range_qs(start_date, end_date, device_codes):
    """
    Vrací queryset pro první použití bedny v daném rozsahu dat a na daných zařízeních.
    """
    sarze_krok_bedny = (
        SarzeKrokBedna.objects
        .filter(
            krok__datum__gte=start_date,
            krok__datum__lte=end_date,
            krok__zarizeni__kod_zarizeni__in=device_codes,
            bedna__isnull=False,
            bedna__hmotnost__isnull=False,
            bedna__hmotnost__gt=0,
        )
        .select_related('krok', 'krok__zarizeni', 'bedna')
    )

    prior_exists = SarzeKrokBedna.objects.filter(
        bedna_id=OuterRef('bedna_id'),
        krok__zarizeni_id=OuterRef('krok__zarizeni_id'),
    ).exclude(pk=OuterRef('pk')).filter(
        Q(krok__datum__lt=OuterRef('krok__datum'))
        | Q(
            krok__datum=OuterRef('krok__datum'),
            krok__zacatek__lt=OuterRef('krok__zacatek'),
        )
        | Q(
            krok__datum=OuterRef('krok__datum'),
            krok__zacatek=OuterRef('krok__zacatek'),
            krok__poradi__lt=OuterRef('krok__poradi'),
        )
    )

    same_krok_prior_exists = SarzeKrokBedna.objects.filter(
        krok_id=OuterRef('krok_id'),
        bedna_id=OuterRef('bedna_id'),
    ).exclude(pk=OuterRef('pk')).filter(
        Q(patro__lt=OuterRef('patro'))
        | Q(patro=OuterRef('patro'), pk__lt=OuterRef('pk'))
    )

    return sarze_krok_bedny.annotate(
        has_prior=Exists(prior_exists),
        has_same_krok_prior=Exists(same_krok_prior_exists),
    ).filter(
        has_prior=False,
        has_same_krok_prior=False,
    )


def _avg_kg_per_day_int(total_kg, day_count):
    if day_count <= 0:
        return 0
    try:
        return _kg_to_int(Decimal(total_kg) / Decimal(day_count))
    except Exception:
        logger.warning("Nepodařilo se spočítat průměr kg/den.", exc_info=True)
        return 0


def _get_vyroba_available_years(device_codes, today_value=None):
    """
    Vrací seznam let, ve kterých jsou dostupná data pro výrobu na daných zařízeních.
    """
    today = today_value or timezone.localdate()
    years_with_data = sorted(
        {
            y.year
            for y in SarzeKrok.objects.filter(
                zarizeni__kod_zarizeni__in=device_codes,
                krok_bedny__bedna__isnull=False,
                krok_bedny__bedna__hmotnost__gt=0,
            ).dates('datum', 'year')
        },
        reverse=True,
    )
    if today.year not in years_with_data:
        years_with_data.append(today.year)
        years_with_data = sorted(set(years_with_data), reverse=True)
    return years_with_data

def _kg_per_rost_int(total_kg, step_count):
    """
    Vrací průměrné kg na rošt.
    """
    if step_count <= 0:
        return 0
    try:
        return _kg_to_int(Decimal(total_kg) / Decimal(step_count))
    except Exception:
        logger.warning("Nepodařilo se spočítat vytížení roštu.", exc_info=True)
        return 0


def _vyroba_prostoj_kroky(start_day, end_day, device_codes):
    kroky = SarzeKrok.objects.select_related('zarizeni').only(
        'zarizeni__kod_zarizeni', 'zarizeni__typ_zarizeni',
        'datum', 'zacatek', 'poradi', 'datum_konce', 'konec',
    )
    period_kroky = kroky.filter(
        datum__range=(start_day, end_day),
        zarizeni__kod_zarizeni__in=device_codes,
    ).order_by('zarizeni_id', 'datum', 'zacatek', 'poradi', 'pk')

    for zarizeni_id, device_kroky in groupby(period_kroky.iterator(), key=lambda krok: krok.zarizeni_id):
        # První krok období může navazovat na krok před jeho začátkem.
        predchozi_krok = kroky.filter(zarizeni_id=zarizeni_id, datum__lt=start_day).order_by(
            '-datum', '-zacatek', '-poradi', 'pk',
        ).first()
        # Kroky se stejným pořadím v čase nejsou navzájem svými předchůdci.
        for _, soubezne_kroky in groupby(device_kroky, key=lambda krok: (krok.datum, krok.zacatek, krok.poradi)):
            prvni_krok = next(soubezne_kroky)
            for krok in chain((prvni_krok,), soubezne_kroky):
                prodleva = (
                    krok._prodleva_od(predchozi_krok)
                    if krok.zarizeni.typ_zarizeni == TypZarizeniChoice.VICEUCELOVKA else '-'
                )
                yield krok, prodleva
            predchozi_krok = prvni_krok


def _chart_tick_step(value_range, *, intervals=4):
    target_step = max(1, (value_range + intervals - 1) // intervals)
    magnitude = 10 ** (len(str(target_step)) - 1)
    return next(factor * magnitude for factor in (1, 2, 5, 10) if factor * magnitude >= target_step)


def _build_grouped_bar_chart(periods, series, *, tick_resolution=1, tick_divisor=1):
    maximum = max((values[key] for _, values in periods for key, _, _ in series), default=0)
    axis_maximum = Decimal(maximum) * Decimal('1.04') if maximum else Decimal('1')
    tick_step = _chart_tick_step(ceil(axis_maximum * tick_resolution), intervals=5)
    tick_values = (
        Decimal(tick) / tick_resolution
        for tick in range(0, int(axis_maximum * tick_resolution) + 1, tick_step)
    )
    baseline_y, plot_height = 222, 192
    scale = plot_height / axis_maximum
    group_width = Decimal(816) / len(periods) if periods else Decimal(816)
    bar_width = min(14, int(group_width / (len(series) + 1)))
    bar_gap = 2
    half_group = Decimal(len(series) * bar_width + (len(series) - 1) * bar_gap) / 2

    chart_periods = []
    for index, (day, values) in enumerate(periods):
        center = 64 + group_width * (Decimal(index) + Decimal('0.5'))
        bars = []
        for series_index, (key, label, color) in enumerate(series):
            value = values[key]
            if value > 0:
                height = Decimal(value) * scale
                x = center - half_group + series_index * (bar_width + bar_gap)
                bars.append({
                    'x': f'{x:.3f}',
                    'y': f'{baseline_y - height:.3f}',
                    'height': f'{height:.3f}',
                    'value': value,
                    'label': label,
                    'color': color,
                })
        chart_periods.append({'date': day, 'x': f'{center:.3f}', 'bars': bars})

    return {
        'periods': chart_periods,
        'has_data': maximum > 0,
        'series': series,
        'bar_width': bar_width,
        'ticks': [
            {'y': f'{baseline_y - value * scale:.3f}', 'value': value / tick_divisor}
            for value in tick_values
        ],
    }


def _build_vyroba_line_chart(labels, series, *, show_all_labels=False, fit_y_axis=False):
    """Rozloží řady na společných osách a spojí dostupné body."""
    values = [value for _, _, samples in series for value, _ in samples if value is not None]
    axis_minimum, axis_maximum = 0, max(values, default=0)
    if fit_y_axis:
        minimum = min(values, default=0)
        spread = axis_maximum - minimum
        # Rezerva 4 % na každé straně nechá celý bod uvnitř grafu.
        padding = max(1, (spread + 24) // 25)
        axis_minimum = minimum - padding
        axis_maximum += padding

    tick_step = _chart_tick_step(axis_maximum - axis_minimum)
    if not fit_y_axis:
        axis_maximum = 4 * tick_step
    first_tick = (axis_minimum + tick_step - 1) // tick_step * tick_step

    def y_position(value):
        return f'{232 - 200 * (value - axis_minimum) / (axis_maximum - axis_minimum):.2f}'

    last_index = len(labels) - 1
    label_step = 1 if show_all_labels else max(1, (last_index + 9) // 10)
    x_positions = [
        f'{70 + (630 * index / last_index if last_index else 315):.2f}'
        for index in range(len(labels))
    ]
    axis_labels = [
        {'x': x, 'text': label}
        for index, (x, label) in enumerate(zip(x_positions, labels))
        if index == last_index or (index % label_step == 0 and index <= last_index - label_step)
    ]
    chart_series = []
    for label, color, samples in series:
        points = [
            {'x': x, 'y': y_position(value), 'tooltip': tooltip}
            for x, (value, tooltip) in zip(x_positions, samples, strict=True)
            if value is not None
        ]
        if points:
            chart_series.append({
                'label': label, 'color': color,
                'line': ' '.join(f"{point['x']},{point['y']}" for point in points),
                'points': points,
            })

    return {
        'series': chart_series,
        'axis_labels': axis_labels,
        'ticks': [
            {'y': y_position(tick), 'label': _format_kg(tick)}
            for tick in range(first_tick, axis_maximum + 1, tick_step)
        ],
    }


def _build_vyroba_history_chart(rows, *, period):
    """Připraví společné měřítko pro obě pece z hodnot zobrazené tabulky."""
    if period == 'week':
        samples = [
            (row['label'], f"Týden {row['label']} ({row['date_range']})", row['avg'])
            for row in rows if row['elapsed_days']
        ]
        chart = {
            'id': 'vyroba-tydny-chart',
            'title': 'Průměrný denní výkon pecí',
            'description': 'Průměrný počet kilogramů za den po uplynulých týdnech.',
            'empty_message': 'Pro graf zatím nejsou žádné uplynulé týdny.',
            'x_label': 'Týden',
            'unit': 'kg/den',
        }
    elif period == 'month':
        samples = [
            (row['label'].split(' ', 1)[-1], row['label'], row['avg'])
            for row in rows if row['elapsed_days']
        ]
        chart = {
            'id': 'vyroba-mesice-chart',
            'title': 'Průměrný denní výkon pecí',
            'description': 'Průměrný počet kilogramů za den po měsících, které už začaly.',
            'empty_message': 'Pro graf zatím nejsou žádné uplynulé měsíce.',
            'x_label': 'Měsíc',
            'unit': 'kg/den',
        }
    else:
        samples = [(row['label'][:5], row['label'], row) for row in rows]
        chart = {
            'id': 'vyroba-dny-chart',
            'title': 'Denní produkce pecí',
            'description': 'Hmotnost zpracovaná jednotlivými pecemi po dnech.',
            'empty_message': 'Pro graf zatím nejsou žádné uplynulé dny.',
            'x_label': 'Den',
            'unit': 'kg',
        }

    labels = []
    xl1_samples, xl2_samples = [], []
    unit = chart['unit']
    for label, tooltip_label, values in samples:
        labels.append(label)
        tooltip = (
            f"{tooltip_label} · "
            f"XL1 {values['xl1_display']} {unit} · XL2 {values['xl2_display']} {unit}"
        )
        xl1_samples.append((values['xl1'], tooltip))
        xl2_samples.append((values['xl2'], tooltip))

    return {
        **chart,
        **_build_vyroba_line_chart(
            labels, [('TQF XL1', '#214290', xl1_samples), ('TQF XL2', '#aa491b', xl2_samples)],
            show_all_labels=period == 'month',
        ),
    }


def _build_vyroba_historie_context(
    year_value=None, month_value=None, today_value=None, *, include_summary=True, include_weekly=False,
):
    """
    Vytváří kontext pro historii výroby na základě zadaného roku, měsíce a dnešního data.
    """
    today = today_value or timezone.localdate()
    device_codes = ["TQF_XL1", "TQF_XL2"]

    years_with_data = _get_vyroba_available_years(device_codes, today_value=today)

    try:
        selected_year = int(year_value) if year_value is not None else years_with_data[0]
    except (TypeError, ValueError):
        selected_year = years_with_data[0]
    if selected_year not in years_with_data:
        selected_year = years_with_data[0]

    selected_month = None
    try:
        if month_value is not None and str(month_value).strip() != '':
            month_int = int(month_value)
            if 1 <= month_int <= 12:
                selected_month = month_int
    except (TypeError, ValueError):
        selected_month = None

    year_start = date(selected_year, 1, 1)
    year_end = date(selected_year, 12, 31)
    elapsed_end = min(today, year_end) if selected_year == today.year else year_end
    if elapsed_end < year_start:
        elapsed_end = None

    query_start, query_end = year_start, elapsed_end or year_end
    if selected_month is not None and not include_summary and not include_weekly:
        query_start = date(selected_year, selected_month, 1)
        month_end = date(selected_year, selected_month, calendar.monthrange(selected_year, selected_month)[1])
        query_end = min(query_end, month_end)

    first_use_qs = _first_use_sarzekrokbedna_range_qs(query_start, query_end, device_codes)

    cena_za_kg_sq = Cena.objects.filter(
        zakaznik=OuterRef('bedna__zakazka__kamion_prijem__zakaznik'),
        delka_min__lte=OuterRef('bedna__zakazka__delka'),
        delka_max__gt=OuterRef('bedna__zakazka__delka'),
        predpis=OuterRef('bedna__zakazka__predpis'),
    ).values('cena_za_kg')[:1]

    first_use_qs = first_use_qs.annotate(
        cena_za_kg_ann=Coalesce(
            Subquery(cena_za_kg_sq, output_field=DecimalField(max_digits=10, decimal_places=2)),
            Value(Decimal('0.00')), output_field=DecimalField(max_digits=10, decimal_places=2),
        ),
    ).annotate(
        cena_bedny_ann=ExpressionWrapper(
            F('bedna__hmotnost') * F('cena_za_kg_ann'),
            output_field=DecimalField(max_digits=14, decimal_places=2),
        ),
    )

    grouped = (
        first_use_qs
        .values('krok__datum', 'krok__zarizeni__kod_zarizeni')
        .annotate(
            total_kg=Sum('bedna__hmotnost'),
            total_price=Sum('cena_bedny_ann'),
        )
    )

    day_data = {}
    price_day_data = {}
    for row in grouped:
        row_date = row['krok__datum']
        code = row['krok__zarizeni__kod_zarizeni']
        total_kg = row['total_kg'] or Decimal('0')
        total_price = row['total_price'] or Decimal('0')
        bucket = day_data.setdefault(
            row_date,
            {
                'xl1': Decimal('0'),
                'xl2': Decimal('0'),
                'total': Decimal('0'),
            },
        )
        if code == 'TQF_XL1':
            bucket['xl1'] += total_kg
        elif code == 'TQF_XL2':
            bucket['xl2'] += total_kg
        bucket['total'] += total_kg

        price_bucket = price_day_data.setdefault(
            row_date,
            {
                'xl1': Decimal('0'),
                'xl2': Decimal('0'),
                'total': Decimal('0'),
            },
        )
        if code == 'TQF_XL1':
            price_bucket['xl1'] += total_price
        elif code == 'TQF_XL2':
            price_bucket['xl2'] += total_price
        price_bucket['total'] += total_price

    krok_grouped = (
        SarzeKrok.objects
        .filter(
            datum__range=(query_start, query_end),
            zarizeni__kod_zarizeni__in=device_codes,
            krok_bedny__bedna__isnull=False,
        )
        .values('datum')
        .annotate(step_count=Count('id', distinct=True))
    )
    krok_data = {row['datum']: (row['step_count'] or 0) for row in krok_grouped}

    prostoj_day_data = {}
    work_day_data = {}
    for krok, prodleva in _vyroba_prostoj_kroky(query_start, query_end, device_codes):
        row_date = krok.datum
        code = krok.zarizeni.kod_zarizeni
        prostoj_minutes = max(prodleva - 10, 0) if isinstance(prodleva, int) else 0

        work_bucket = work_day_data.setdefault(
            row_date,
            {
                'xl1': False,
                'xl2': False,
                'total': False,
            },
        )
        if code == 'TQF_XL1':
            work_bucket['xl1'] = True
        elif code == 'TQF_XL2':
            work_bucket['xl2'] = True
        work_bucket['total'] = True

        bucket = prostoj_day_data.setdefault(
            row_date,
            {
                'xl1': 0,
                'xl2': 0,
                'total': 0,
            },
        )
        if code == 'TQF_XL1':
            bucket['xl1'] += prostoj_minutes
        elif code == 'TQF_XL2':
            bucket['xl2'] += prostoj_minutes
        bucket['total'] += prostoj_minutes

    month_labels = [
        '01 Leden', '02 Únor', '03 Březen', '04 Duben', '05 Květen', '06 Červen',
        '07 Červenec', '08 Srpen', '09 Září', '10 Říjen', '11 Listopad', '12 Prosinec',
    ]

    def _sum_day_range(start_day, end_day):
        """
        Sčítá hodnoty pro zadaný rozsah dní.
        """
        out = {
            'xl1': Decimal('0'),
            'xl2': Decimal('0'),
            'total': Decimal('0'),
        }
        if start_day and end_day and end_day >= start_day:
            day = start_day
            while day <= end_day:
                row = day_data.get(day)
                if row:
                    out['xl1'] += row['xl1']
                    out['xl2'] += row['xl2']
                    out['total'] += row['total']
                day += timedelta(days=1)
        return out

    def _sum_price_day_range(start_day, end_day):
        """
        Sčítá hodnoty cen pro zadaný rozsah dní.
        """
        out = {
            'xl1': Decimal('0'),
            'xl2': Decimal('0'),
            'total': Decimal('0'),
        }
        if start_day and end_day and end_day >= start_day:
            day = start_day
            while day <= end_day:
                row = price_day_data.get(day)
                if row:
                    out['xl1'] += row['xl1']
                    out['xl2'] += row['xl2']
                    out['total'] += row['total']
                day += timedelta(days=1)
        return out

    def _sum_step_range(start_day, end_day):
        """
        Sčítá počet kroků pro zadaný rozsah dní.
        """
        total_steps = 0
        if start_day and end_day and end_day >= start_day:
            day = start_day
            while day <= end_day:
                total_steps += krok_data.get(day, 0)
                day += timedelta(days=1)
        return total_steps

    def _sum_prostoj_minutes_range(start_day, end_day):
        """
        Sčítá hodnoty prostoje pro zadaný rozsah dní.
        """
        out = {'xl1': 0, 'xl2': 0, 'total': 0}
        if start_day and end_day and end_day >= start_day:
            day = start_day
            while day <= end_day:
                row = prostoj_day_data.get(day)
                if row:
                    out['xl1'] += row['xl1']
                    out['xl2'] += row['xl2']
                    out['total'] += row['total']
                day += timedelta(days=1)
        return out

    def _sum_work_days_range(start_day, end_day):
        """
        Sčítá počet pracovních dní pro zadaný rozsah dní.
        """
        out = {'xl1': 0, 'xl2': 0, 'total': 0}
        if start_day and end_day and end_day >= start_day:
            day = start_day
            while day <= end_day:
                row = work_day_data.get(day)
                if row:
                    if row['xl1']:
                        out['xl1'] += 1
                    if row['xl2']:
                        out['xl2'] += 1
                    if row['total']:
                        out['total'] += 1
                day += timedelta(days=1)
        return out

    def _avg_prostoj_hours_display(total_minutes, work_day_count):
        """
        Vrací průměrný počet hodin prostoje na pracovní den.
        """
        if work_day_count <= 0:
            return '0,0'
        return _format_hours((total_minutes / 60) / work_day_count)

    def _sum_hours_display(left_display, right_display):
        """
        Sčítá hodnoty hodin pro zadané zobrazení.
        """
        try:
            left = float((left_display or '0').replace(',', '.'))
            right = float((right_display or '0').replace(',', '.'))
            return _format_hours(left + right)
        except Exception:
            logger.warning("Nepodařilo se sečíst hodnoty prostoje XL1 a XL2.", exc_info=True)
            return '0,0'

    def _price_per_rost(total_price, step_count):
        """
        Vypočítá cenu za rošt na základě celkové ceny a počtu kroků.
        """
        if step_count <= 0:
            return Decimal('0.00')
        try:
            return (Decimal(total_price) / Decimal(step_count)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        except Exception:
            logger.warning("Nepodařilo se spočítat cenu za rošt.", exc_info=True)
            return Decimal('0.00')

    def _period_row(start_day, end_day):
        period_end = min(end_day, elapsed_end) if elapsed_end is not None else None
        elapsed_days = max((period_end - start_day).days + 1, 0) if period_end else 0
        totals = _sum_day_range(start_day, period_end)
        prices = _sum_price_day_range(start_day, period_end)
        step_count = _sum_step_range(start_day, period_end)
        prostoj_minutes = _sum_prostoj_minutes_range(start_day, period_end)
        work_days = _sum_work_days_range(start_day, period_end)

        avg_xl1 = _avg_kg_per_day_int(totals['xl1'], elapsed_days)
        avg_xl2 = _avg_kg_per_day_int(totals['xl2'], elapsed_days)
        avg_total = _avg_kg_per_day_int(totals['total'], elapsed_days)
        rost_utilization = _kg_per_rost_int(totals['total'], step_count)
        price_per_rost = _price_per_rost(prices['total'], step_count)
        prostoj_xl1 = _avg_prostoj_hours_display(prostoj_minutes['xl1'], work_days['xl1'])
        prostoj_xl2 = _avg_prostoj_hours_display(prostoj_minutes['xl2'], work_days['xl2'])

        return {
            'elapsed_days': elapsed_days,
            'avg': {
                'xl1': avg_xl1,
                'xl2': avg_xl2,
                'total': avg_total,
                'xl1_display': _format_kg(avg_xl1),
                'xl2_display': _format_kg(avg_xl2),
                'total_display': _format_kg(avg_total),
            },
            'vytizeni_rostu': {
                'value': rost_utilization,
                'display': _format_kg(rost_utilization),
            },
            'cena_za_rost': {
                'value': price_per_rost,
                'display': _format_price(price_per_rost),
            },
            'prostoj_avg': {
                'xl1_display': prostoj_xl1,
                'xl2_display': prostoj_xl2,
                'total_display': _sum_hours_display(prostoj_xl1, prostoj_xl2),
            },
        }

    yearly = None
    monthly_rows = []
    if include_summary:
        yearly = _period_row(year_start, year_end)
        for month_no, label in enumerate(month_labels, start=1):
            month_start = date(selected_year, month_no, 1)
            month_end = date(selected_year, month_no, calendar.monthrange(selected_year, month_no)[1])
            monthly_rows.append({
                'month': month_no,
                'label': label,
                **_period_row(month_start, month_end),
            })

    weekly_rows = []
    if include_weekly:
        week_start = year_start - timedelta(days=year_start.weekday())
        week_no = 1
        while week_start <= year_end:
            in_year_start = max(week_start, year_start)
            in_year_end = min(week_start + timedelta(days=6), year_end)
            weekly_rows.append({
                'week_no': week_no,
                'label': f'{week_no:02d}',
                'date_range': f"{in_year_start.strftime('%d.%m.')} - {in_year_end.strftime('%d.%m.')}",
                **_period_row(in_year_start, in_year_end),
            })
            week_no += 1
            week_start += timedelta(days=7)

    month_detail = None
    if selected_month is not None:
        month_start = date(selected_year, selected_month, 1)
        month_end = date(selected_year, selected_month, calendar.monthrange(selected_year, selected_month)[1])
        detail_end = None
        if elapsed_end is not None and month_start <= elapsed_end:
            detail_end = min(month_end, elapsed_end)

        day_rows = []
        if detail_end is not None:
            d = month_start
            while d <= detail_end:
                totals = day_data.get(
                    d,
                    {'xl1': Decimal('0'), 'xl2': Decimal('0'), 'total': Decimal('0')},
                )
                prices = price_day_data.get(
                    d,
                    {'xl1': Decimal('0'), 'xl2': Decimal('0'), 'total': Decimal('0')},
                )
                xl1_int = _kg_to_int(totals['xl1'])
                xl2_int = _kg_to_int(totals['xl2'])
                total_int = _kg_to_int(totals['total'])
                step_count = krok_data.get(d, 0)
                rost_utilization = _kg_per_rost_int(totals['total'], step_count)
                price_per_rost = _price_per_rost(prices['total'], step_count)
                day_prostoj = prostoj_day_data.get(d, {'xl1': 0, 'xl2': 0, 'total': 0})
                day_rows.append(
                    {
                        'date': d,
                        'label': d.strftime('%d.%m.%Y'),
                        'xl1': xl1_int,
                        'xl2': xl2_int,
                        'total': total_int,
                        'xl1_display': _format_kg(xl1_int),
                        'xl2_display': _format_kg(xl2_int),
                        'total_display': _format_kg(total_int),
                        'vytizeni_rostu': {
                            'value': rost_utilization,
                            'display': _format_kg(rost_utilization),
                        },
                        'cena_za_rost': {
                            'value': price_per_rost,
                            'display': _format_price(price_per_rost),
                        },
                        'prostoj_avg': {
                            'xl1_display': _avg_prostoj_hours_display(day_prostoj['xl1'], 1),
                            'xl2_display': _avg_prostoj_hours_display(day_prostoj['xl2'], 1),
                            'total_display': _sum_hours_display(
                                _avg_prostoj_hours_display(day_prostoj['xl1'], 1),
                                _avg_prostoj_hours_display(day_prostoj['xl2'], 1),
                            ),
                        },
                    }
                )
                d += timedelta(days=1)

        month_detail = {
            'month': selected_month,
            'label': month_labels[selected_month - 1],
            'rows': day_rows,
            'chart': _build_vyroba_history_chart(day_rows, period='day'),
        }

    return {
        'vyroba_historie': {
            'title': 'Přehled výroby historie',
            'selected_year': selected_year,
            'available_years': years_with_data,
            'selected_month': selected_month,
            'yearly': yearly,
            'monthly_rows': monthly_rows,
            'monthly_chart': _build_vyroba_history_chart(monthly_rows, period='month') if include_summary else None,
            'weekly_rows': weekly_rows,
            'weekly_chart': _build_vyroba_history_chart(weekly_rows, period='week') if include_weekly else None,
            'month_detail': month_detail,
        },
        'db_table': 'dashboard_vyroba_historie',
        'current_time': timezone.now(),
    }


def _build_rovnani_chart(rows, *, chart_id, title, x_label):
    """Souřadnice spojnicového grafu; SVG funguje i při obnovení přes HTMX."""
    maximum = max((row['count'] for row in rows), default=0)
    # Horní hranice je násobek čtyř, aby všech pět popisků osy Y bylo celé číslo.
    scale = max(4, ((maximum + 3) // 4) * 4)
    points = []
    label_step = max(1, (len(rows) + 11) // 12)
    for index, row in enumerate(rows):
        value = row['count']
        x = 70 + (index * 630 / (len(rows) - 1) if len(rows) > 1 else 315)
        y = 232 - (value / scale) * 200
        label = row['label']
        axis_label = label[:5] if x_label == 'Den' else label.split(' - ', 1)[-1]
        detail = f" ({row['date_range']})" if 'date_range' in row else ''
        points.append({
            'x': f'{x:.2f}', 'y': f'{y:.2f}',
            'label': axis_label,
            'show_label': index % label_step == 0 or index == len(rows) - 1,
            'tooltip': f'{x_label} {label}{detail}: {value} beden',
        })
    return {
        'id': chart_id, 'title': title, 'unit': 'beden', 'x_label': x_label, 'points': points,
        'line': ' '.join(f"{point['x']},{point['y']}" for point in points),
        'ticks': [
            {'y': 232 - index * 50, 'label': str(scale * index // 4)}
            for index in range(5)
        ],
    }


def _build_rovnani_historie_context(year_value=None, month_value=None, today_value=None):
    """Počty unikátních beden za období a průměry přes uplynulé dny Po–Pá."""
    today = today_value or timezone.localdate()
    transitions = history_transitions_to_qs(
        model=Bedna,
        field_name='rovnat',
        target_value=RovnaniChoice.VYROVNANA,
    )
    available_years = sorted({today.year} | {
        value.year for value in transitions.datetimes('history_date', 'year')
        if value.year <= today.year
    }, reverse=True)
    try:
        selected_year = int(year_value)
    except (TypeError, ValueError):
        selected_year = today.year
    if selected_year not in available_years:
        selected_year = today.year
    try:
        selected_month = int(month_value)
        if not 1 <= selected_month <= 12:
            selected_month = None
    except (TypeError, ValueError):
        selected_month = None

    year_start = date(selected_year, 1, 1)
    year_end = date(selected_year, 12, 31)
    elapsed_end = min(today, year_end)
    start_dt = timezone.make_aware(datetime.combine(year_start, time.min))
    end_dt = timezone.make_aware(datetime.combine(elapsed_end + timedelta(days=1), time.min))
    day_data = {}
    for bedna_id, history_date in transitions.filter(
        history_date__gte=start_dt, history_date__lt=end_dt,
    ).order_by().values_list('id', 'history_date').iterator():
        day_data.setdefault(timezone.localdate(history_date), set()).add(bedna_id)

    def period_summary(start, end):
        bedna_ids = set()
        workdays = 0
        current = start
        while current <= min(end, elapsed_end):
            bedna_ids.update(day_data.get(current, ()))
            workdays += current.weekday() < 5
            current += timedelta(days=1)
        count = len(bedna_ids)
        average = (
            (Decimal(count) / Decimal(workdays)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            if workdays else Decimal('0.00')
        )
        return {'count': count, 'avg': average, 'workdays': workdays}

    month_labels = [
        '01 - Leden', '02 - Únor', '03 - Březen', '04 - Duben', '05 - Květen', '06 - Červen',
        '07 - Červenec', '08 - Srpen', '09 - Září', '10 - Říjen', '11 - Listopad', '12 - Prosinec',
    ]
    monthly_rows = []
    for month_no in range(1, 13):
        start = date(selected_year, month_no, 1)
        end = date(selected_year, month_no, calendar.monthrange(selected_year, month_no)[1])
        monthly_rows.append({
            'month': month_no, 'label': month_labels[month_no - 1],
            **period_summary(start, end),
        })

    weekly_rows = []
    week_start = year_start - timedelta(days=year_start.weekday())
    while week_start <= year_end:
        start = max(week_start, year_start)
        end = min(week_start + timedelta(days=6), year_end)
        weekly_rows.append({
            'label': f'{len(weekly_rows) + 1:02d}',
            'date_range': f"{start.strftime('%d.%m.')} - {end.strftime('%d.%m.')}",
            'elapsed': start <= elapsed_end,
            **period_summary(start, end),
        })
        week_start += timedelta(days=7)

    month_detail = None
    if selected_month is not None:
        current = date(selected_year, selected_month, 1)
        end = min(elapsed_end, date(
            selected_year, selected_month, calendar.monthrange(selected_year, selected_month)[1],
        ))
        rows = []
        while current <= end:
            rows.append({
                'label': current.strftime('%d.%m.%Y'),
                'count': len(day_data.get(current, ())),
            })
            current += timedelta(days=1)
        month_detail = {'label': month_labels[selected_month - 1], 'rows': rows}

    monthly_chart = _build_rovnani_chart(
        monthly_rows[:elapsed_end.month], chart_id='rovnani-mesice-chart',
        title=f'Vývoj počtu vyrovnaných beden po měsících – {selected_year}', x_label='Měsíc',
    )
    weekly_chart = _build_rovnani_chart(
        [row for row in weekly_rows if row['elapsed']], chart_id='rovnani-tydny-chart',
        title=f'Vývoj počtu vyrovnaných beden po týdnech – {selected_year}', x_label='Týden',
    )
    if month_detail is not None:
        month_detail['chart'] = _build_rovnani_chart(
            month_detail['rows'], chart_id='rovnani-dny-chart',
            title=f"Vývoj denního počtu beden – {month_detail['label']} {selected_year}", x_label='Den',
        )

    return {
        'rovnani_historie': {
            'title': 'Historie rovnání',
            'selected_year': selected_year,
            'available_years': available_years,
            'yearly': period_summary(year_start, year_end),
            'monthly_rows': monthly_rows,
            'monthly_chart': monthly_chart,
            'weekly_rows': weekly_rows,
            'weekly_chart': weekly_chart,
            'month_detail': month_detail,
        },
        'db_table': 'dashboard_rovnani_historie',
        'current_time': timezone.now(),
    }


def _build_vyroba_zakaznici_vyuziti_chart(weeks, total_week_values, year):
    elapsed_weeks = [week for week in weeks if week['elapsed_days']]
    labels = [week['label'] for week in elapsed_weeks]
    samples = [
        (item['value'] or None,
         f"Týden {week['label']} ({week['date_range']}) · CELKEM {item['display']} kg/rošt")
        for week, item in zip(elapsed_weeks, total_week_values)
    ]

    return {
        'id': 'vyroba-zakaznici-chart',
        'title': f'Celkové využití roštů po týdnech v roce {year}',
        'description': 'Týdenní hodnoty z řádku CELKEM.',
        'empty_message': 'Pro zvolený rok zatím nejsou žádné hodnoty využití roštů.',
        'x_label': 'Týden',
        'unit': 'kg/rošt',
        **_build_vyroba_line_chart(labels, [('CELKEM', '#214290', samples)], fit_y_axis=True),
    }


def _build_vyroba_zakaznici_vyuziti_context(year_value=None, today_value=None):
    """
    Vytváří kontext pro využití zákazníků výroby na základě zadaného roku a dnešního data.
    """
    device_codes = ["TQF_XL1", "TQF_XL2"]
    today = today_value or timezone.localdate()
    years_with_data = _get_vyroba_available_years(device_codes, today_value=today)

    try:
        selected_year = int(year_value) if year_value is not None else years_with_data[0]
    except (TypeError, ValueError):
        selected_year = years_with_data[0]
    if selected_year not in years_with_data:
        selected_year = years_with_data[0]

    year_start = date(selected_year, 1, 1)
    year_end = date(selected_year, 12, 31)
    elapsed_end = min(today, year_end) if selected_year == today.year else year_end
    if elapsed_end < year_start:
        elapsed_end = None

    first_use_rows = list(
        _first_use_sarzekrokbedna_range_qs(year_start, year_end, device_codes)
        .values(
            'krok__datum',
            'bedna__zakazka__kamion_prijem__zakaznik__zkraceny_nazev',
        )
        .annotate(total_kg=Sum('bedna__hmotnost'))
    )

    customer_day_data = {}
    for row in first_use_rows:
        row_date = row['krok__datum']
        customer = row['bedna__zakazka__kamion_prijem__zakaznik__zkraceny_nazev'] or '-'
        total_kg = row['total_kg'] or Decimal('0')
        bucket = customer_day_data.setdefault(row_date, {})
        customer_bucket = bucket.setdefault(
            customer,
            {
                'kg': Decimal('0'),
                'step_share': Decimal('0'),
            },
        )
        customer_bucket['kg'] += total_kg

    step_share_qs = SarzeKrokBedna.objects.filter(
        krok__datum__gte=year_start,
        krok__datum__lte=year_end,
        krok__zarizeni__kod_zarizeni__in=device_codes,
        bedna__isnull=False,
    )
    step_total_percents = {
        row['krok_id']: row['total_percent'] or Decimal('0')
        for row in (
            step_share_qs
            .values('krok_id')
            .annotate(total_percent=Sum('procent_z_patra'))
        )
    }
    step_share_rows = (
        step_share_qs
        .values(
            'krok_id',
            'krok__datum',
            'bedna__zakazka__kamion_prijem__zakaznik__zkraceny_nazev',
        )
        .annotate(percent_sum=Sum('procent_z_patra'))
    )
    for row in step_share_rows:
        step_total_percent = step_total_percents.get(row['krok_id'], Decimal('0'))
        percent_sum = row['percent_sum'] or Decimal('0')
        if step_total_percent <= 0 or percent_sum <= 0:
            continue
        row_date = row['krok__datum']
        customer = row['bedna__zakazka__kamion_prijem__zakaznik__zkraceny_nazev'] or '-'
        step_share = Decimal(percent_sum) / Decimal(step_total_percent)
        bucket = customer_day_data.setdefault(row_date, {})
        customer_bucket = bucket.setdefault(
            customer,
            {
                'kg': Decimal('0'),
                'step_share': Decimal('0'),
            },
        )
        customer_bucket['step_share'] += step_share

    krok_data = {
        row['datum']: (row['step_count'] or 0)
        for row in (
            SarzeKrok.objects
            .filter(
                datum__gte=year_start,
                datum__lte=year_end,
                zarizeni__kod_zarizeni__in=device_codes,
                krok_bedny__bedna__isnull=False,
            )
            .values('datum')
            .annotate(step_count=Count('id', distinct=True))
        )
    }

    def _sum_customer_range(customer, start_day, end_day):
        """
        Sčítá hodnoty pro zadaný rozsah dní pro konkrétního zákazníka.
        """
        total_kg = Decimal('0')
        total_step_share = Decimal('0')
        if start_day and end_day and end_day >= start_day:
            day = start_day
            while day <= end_day:
                row = customer_day_data.get(day, {}).get(customer)
                if row:
                    total_kg += row['kg']
                    total_step_share += row['step_share']
                day += timedelta(days=1)
        return {
            'kg': total_kg,
            'step_share': total_step_share,
        }

    def _sum_all_customer_kg_range(start_day, end_day):
        total = Decimal('0')
        if start_day and end_day and end_day >= start_day:
            day = start_day
            while day <= end_day:
                total += sum(
                    (row['kg'] for row in customer_day_data.get(day, {}).values()),
                    Decimal('0'),
                )
                day += timedelta(days=1)
        return total

    def _sum_step_range(start_day, end_day):
        """
        Sčítá počet kroků pro zadaný rozsah dní.
        """
        total_steps = 0
        if start_day and end_day and end_day >= start_day:
            day = start_day
            while day <= end_day:
                total_steps += krok_data.get(day, 0)
                day += timedelta(days=1)
        return total_steps

    def _kg_per_customer_rost(total_kg, step_share):
        """
        Vypočítá využití roštu podle zákazníků na základě celkové hmotnosti a podílu kroků.
        """
        if step_share <= 0:
            return 0
        try:
            return _kg_to_int(Decimal(total_kg) / Decimal(step_share))
        except Exception:
            logger.warning("Nepodařilo se spočítat využití roštu podle zákazníků.", exc_info=True)
            return 0

    def _kg_per_rost(total_kg, step_count):
        """
        Vypočítá celkové využití roštu na základě celkové hmotnosti a počtu kroků.
        """
        if step_count <= 0:
            return 0
        try:
            return _kg_to_int(Decimal(total_kg) / Decimal(step_count))
        except Exception:
            logger.warning("Nepodařilo se spočítat celkové využití roštu.", exc_info=True)
            return 0

    def _format_usage(value):
        return _format_kg(value) if value else '-'

    customers = sorted(
        {
            customer
            for day_data in customer_day_data.values()
            for customer in day_data.keys()
        }
    )

    if elapsed_end is None:
        year_step_count = 0
        year_total_kg = Decimal('0')
    else:
        year_step_count = _sum_step_range(year_start, elapsed_end)
        year_total_kg = _sum_all_customer_kg_range(year_start, elapsed_end)

    weeks = []
    customer_week_values = {customer: [] for customer in customers}
    total_week_values = []
    week_start = year_start - timedelta(days=year_start.weekday())
    week_no = 1
    while week_start <= year_end:
        week_end = week_start + timedelta(days=6)
        in_year_start = max(week_start, year_start)
        in_year_end = min(week_end, year_end)

        if elapsed_end is None or in_year_start > elapsed_end:
            elapsed_days = 0
            step_count = 0
            week_elapsed_end = None
        else:
            week_elapsed_end = min(in_year_end, elapsed_end)
            elapsed_days = (week_elapsed_end - in_year_start).days + 1
            step_count = _sum_step_range(in_year_start, week_elapsed_end)

        weeks.append({
            'week_no': week_no,
            'label': f'{week_no:02d}',
            'date_range': f"{in_year_start.strftime('%d.%m.')} - {in_year_end.strftime('%d.%m.')}",
            'elapsed_days': elapsed_days,
            'step_count': step_count,
        })

        week_total_kg = Decimal('0')
        for customer in customers:
            customer_data = {'kg': Decimal('0'), 'step_share': Decimal('0')} if week_elapsed_end is None else _sum_customer_range(
                customer,
                in_year_start,
                week_elapsed_end,
            )
            week_total_kg += customer_data['kg']
            usage = _kg_per_customer_rost(customer_data['kg'], customer_data['step_share'])
            customer_week_values[customer].append({
                'value': usage,
                'display': _format_usage(usage),
            })

        total_usage = _kg_per_rost(week_total_kg, step_count)
        total_week_values.append({
            'value': total_usage,
            'display': _format_usage(total_usage),
        })

        week_no += 1
        week_start += timedelta(days=7)

    customer_rows = []
    for customer in customers:
        customer_year_data = {'kg': Decimal('0'), 'step_share': Decimal('0')} if elapsed_end is None else _sum_customer_range(
            customer,
            year_start,
            elapsed_end,
        )
        total_usage = _kg_per_customer_rost(customer_year_data['kg'], customer_year_data['step_share'])
        customer_rows.append({
            'customer': customer,
            'weeks': customer_week_values[customer],
            'total': {
                'value': total_usage,
                'display': _format_usage(total_usage),
            },
        })

    yearly_usage = _kg_per_rost(year_total_kg, year_step_count)

    return {
        'vyroba_zakaznici_vyuziti': {
            'title': 'Přehled využití roštů podle zákazníků',
            'selected_year': selected_year,
            'available_years': years_with_data,
            'yearly': {
                'step_count': year_step_count,
                'vytizeni_rostu': {
                    'value': yearly_usage,
                    'display': _format_usage(yearly_usage),
                },
            },
            'weeks': weeks,
            'customer_rows': customer_rows,
            'chart': _build_vyroba_zakaznici_vyuziti_chart(weeks, total_week_values, selected_year),
            'total_row': {
                'label': 'CELKEM',
                'weeks': total_week_values,
                'total': {
                    'value': yearly_usage,
                    'display': _format_usage(yearly_usage),
                },
            },
        },
        'db_table': 'dashboard_vyroba_zakaznici_vyuziti',
        'current_time': timezone.now(),
    }


def _build_vyroba_dashboard_context(date_value=None):
    """
    Vytváří kontext pro dashboard výroby na základě zadaného data.
    """
    date_value = date_value or (timezone.localdate() - timedelta(days=1))
    today = date_value + timedelta(days=1)
    device_codes = ["TQF_XL1", "TQF_XL2"]
    shift_times = (time(6, 0), time(18, 0))

    base_qs = SarzeKrok.objects.filter(
        datum=date_value,
        zarizeni__kod_zarizeni__in=device_codes,
    ).select_related('sarze', 'zarizeni')

    bedna_exists = SarzeKrokBedna.objects.filter(
        krok=OuterRef('pk'),
        bedna__isnull=False,
    )
    manual_exists = SarzeKrokBedna.objects.filter(
        krok=OuterRef('pk'),
        bedna__isnull=True,
    ).filter(
        popis_mimo_db__isnull=False,
    )

    qs = base_qs.annotate(
        has_vruty=Exists(bedna_exists),
        has_zelezo=Exists(manual_exists),
    )

    def _calc_vykon_vruty_kg(code: list[str]):
        first_use_qs = _first_use_sarzekrokbedna_qs(date_value, code)

        return first_use_qs.aggregate(total=Sum('bedna__hmotnost')).get('total') or 0

    def _device_stats(code: list[str]):
        dqs = qs.filter(zarizeni__kod_zarizeni__in=code)
        total = dqs.count()
        vruty = dqs.filter(has_vruty=True).count()
        zelezo = dqs.filter(has_zelezo=True).count()
        prostoj_minutes = _calc_prostoj_minutes(list(dqs))
        prostoj_hours = _format_hours(prostoj_minutes / 60) if prostoj_minutes else '0,0'
        vykon_vruty_tuny = _format_tuny(_calc_vykon_vruty_kg(code))
        return {
            'total': total,
            'vruty': vruty,
            'zelezo': zelezo,
            'prostoj_hours': prostoj_hours,
            'vykon_vruty_tuny': vykon_vruty_tuny,
        }

    xl1 = _device_stats([device_codes[0]])
    xl2 = _device_stats([device_codes[1]])
    summary = _device_stats(device_codes)

    def _shift_stats(shift_qs, nakladani_qs):
        """
        Vypočítá statistiky pro zadaný queryset směny.
        """
        xl1_qs = shift_qs.filter(zarizeni__kod_zarizeni=device_codes[0])
        xl2_qs = shift_qs.filter(zarizeni__kod_zarizeni=device_codes[1])

        xl1_count = xl1_qs.count()
        xl2_count = xl2_qs.count()
        total_count = xl1_count + xl2_count

        xl1_minutes = _calc_prostoj_minutes(list(xl1_qs))
        xl2_minutes = _calc_prostoj_minutes(list(xl2_qs))
        total_minutes = xl1_minutes + xl2_minutes

        # Dočasné srovnání s původním výpočtem podle začátku celého kroku.
        sarze_count = nakladani_qs.count()
        patra_count = (
            nakladani_qs
            .annotate(pocet_pater=Count('krok_bedny__patro', distinct=True))
            .aggregate(total_patra=Sum('pocet_pater'))
            .get('total_patra')
            or 0
        )

        return {
            'counts': {
                'xl1': xl1_count,
                'xl2': xl2_count,
                'total': total_count,
                'sarze': sarze_count,
                'patra': patra_count,
            },
            'prostoje': {
                'xl1': _format_hours(xl1_minutes / 60) if xl1_minutes else '0,0',
                'xl2': _format_hours(xl2_minutes / 60) if xl2_minutes else '0,0',
                'total': _format_hours(total_minutes / 60) if total_minutes else '0,0',
            },
        }

    day_qs = base_qs.filter(zacatek__gte=shift_times[0], zacatek__lt=shift_times[1])
    night_qs = SarzeKrok.objects.filter(
        zarizeni__kod_zarizeni__in=device_codes,
    ).filter(
        Q(datum=date_value, zacatek__gte=shift_times[1])
        | Q(datum=today, zacatek__lt=shift_times[0])
    ).select_related('sarze', 'zarizeni')
    day_nakladani_qs = SarzeKrok.objects.filter(
        zarizeni__typ_zarizeni=TypZarizeniChoice.NAKLADANI,
        datum=date_value,
        zacatek__gte=shift_times[0],
        zacatek__lt=shift_times[1],
    )
    night_nakladani_qs = SarzeKrok.objects.filter(
        zarizeni__typ_zarizeni=TypZarizeniChoice.NAKLADANI,
    ).filter(
        Q(datum=date_value, zacatek__gte=shift_times[1])
        | Q(datum=today, zacatek__lt=shift_times[0])
    )
    dashboard = {
        'date_label': date_value.strftime('%d.%m.%Y'),
        'devices': {
            'xl1': xl1,
            'xl2': xl2,
            'celkem': summary,
        },
        'shifts': {
            'day': _shift_stats(day_qs, day_nakladani_qs),
            'night': _shift_stats(night_qs, night_nakladani_qs),
        },
    }

    # Včerejší produkce vrutů (zakalené) 0:00-24:00 - pouze první použití bedny
    yesterday_first_use = _first_use_sarzekrokbedna_qs(date_value, device_codes)
    customer_totals = list(
        yesterday_first_use
        .values('bedna__zakazka__kamion_prijem__zakaznik__zkraceny_nazev')
        .annotate(total_kg=Sum('bedna__hmotnost'))
        .order_by('bedna__zakazka__kamion_prijem__zakaznik__zkraceny_nazev')
    )
    customer_items = [
        {
            'name': item['bedna__zakazka__kamion_prijem__zakaznik__zkraceny_nazev'] or '-',
            'kg': _kg_to_int(item['total_kg']),
            'kg_display': _format_kg(item['total_kg']),
        }
        for item in customer_totals
    ]
    customer_rows = []
    for idx in range(0, len(customer_items), 3):
        row = customer_items[idx:idx + 3]
        while len(row) < 3:
            row.append(None)
        customer_rows.append(row)

    history_start = date_value - timedelta(days=13)
    daily_totals = dict(
        _first_use_sarzekrokbedna_range_qs(history_start, date_value, device_codes)
        .order_by()
        .values_list('krok__datum')
        .annotate(total_kg=Sum('bedna__hmotnost'))
    )
    selected_day_total = daily_totals.get(date_value, 0)
    dashboard['vcerejsi_produkce_vrutu'] = {
        'total_kg': _kg_to_int(selected_day_total),
        'total_kg_display': _format_kg(selected_day_total),
        'customer_rows': customer_rows,
    }

    # Historie produkce vrutů (posledních 14 dní), pouze první použití bedny
    day_labels = ["Po", "Út", "St", "Čt", "Pá", "So", "Ne"]
    history_rows = []
    for offset in range(14):
        day = history_start + timedelta(days=offset)
        daily_kg_int = _kg_to_int(daily_totals.get(day, 0))
        history_rows.append({
            'date': day,
            'den_label': f"{day_labels[day.weekday()]} {day.strftime('%d.%m.%Y')}",
            'daily_kg': daily_kg_int,
            'daily_kg_display': _format_kg(daily_kg_int),
            'weekly_avg_display': '',
            'biweekly_avg_display': '',
        })

    first_week = [row['daily_kg'] for row in history_rows[:7]]
    second_week = [row['daily_kg'] for row in history_rows[7:14]]
    all_days = [row['daily_kg'] for row in history_rows]

    week1_avg = int(round(sum(first_week) / len(first_week))) if first_week else 0
    week2_avg = int(round(sum(second_week) / len(second_week))) if second_week else 0
    biweekly_avg = int(round(sum(all_days) / len(all_days))) if all_days else 0

    if history_rows:
        history_rows[0]['weekly_avg_display'] = _format_kg(week1_avg)
        history_rows[0]['biweekly_avg_display'] = _format_kg(biweekly_avg)
    if len(history_rows) > 7:
        history_rows[7]['weekly_avg_display'] = _format_kg(week2_avg)

    dashboard['historie_produkce_vrutu'] = {
        'rows': history_rows,
    }

    return {
        'vyroba_dashboard': dashboard,
        'db_table': 'dashboard_vyroba',
        'current_time': timezone.now(),
    }

@login_required
def dashboard_bedny_view(request):
    """
    Přehled stavu beden dle zákazníků.
    """
    def get_stav_data(filter_kwargs):
        """
        Získává data o stavech beden pro dané filtry.
        """
        data = list(Bedna.objects.filter(**filter_kwargs).values(
            'zakazka__kamion_prijem__zakaznik__zkraceny_nazev'
        ).annotate(
            pocet=Count('id'),
            hmotnost_kg=Sum('hmotnost'),
        ))
        data_dict = {
            item['zakazka__kamion_prijem__zakaznik__zkraceny_nazev']: (
                item['pocet'], (item['hmotnost_kg'] or Decimal('0')) / Decimal('1000')
            )
            for item in data
        }
        data_dict['CELKEM'] = (
            sum(item['pocet'] for item in data),
            sum((item['hmotnost_kg'] or Decimal('0')) for item in data) / Decimal('1000'),
        )
        return data_dict

    kompletni_zakazky = (
        Zakazka.objects
        .annotate(
            pocet_beden_celkem=Count('bedny'),
            pocet_beden_k_expedici=Count(
                'bedny',
                filter=Q(bedny__stav_bedny=StavBednyChoice.K_EXPEDICI),
            ),
        )
        .filter(
            pocet_beden_celkem__gt=0,
            pocet_beden_celkem=F('pocet_beden_k_expedici'),
        )
    )

    stavy = {
        'Nepřijaté': {
            'filters': {'stav_bedny': StavBednyChoice.NEPRIJATO},
            'color': 'gray', 'level': 0, 'is_group': True,
        },
        'Surové': {
            'filters': {'stav_bedny__in': [StavBednyChoice.PRIJATO, StavBednyChoice.K_NAVEZENI, StavBednyChoice.NAVEZENO, StavBednyChoice.DO_ZPRACOVANI]},
            'color': 'red', 'level': 0, 'is_group': True,
        },
        'Přijaté': {
            'filters': {'stav_bedny': StavBednyChoice.PRIJATO},
            'color': 'red', 'level': 1,
        },
        'K navezení': {
            'filters': {'stav_bedny': StavBednyChoice.K_NAVEZENI},
            'color': 'red', 'level': 1,
        },
        'Navezené': {
            'filters': {'stav_bedny': StavBednyChoice.NAVEZENO},
            'color': 'red', 'level': 1,
        },
        'Ve zpracování': {
            'filters': {'stav_bedny': StavBednyChoice.DO_ZPRACOVANI},
            'color': 'red', 'level': 1,
        },
        'Zpracované': {
            'filters': {'stav_bedny__in': [StavBednyChoice.ZAKALENO, StavBednyChoice.ZKONTROLOVANO, StavBednyChoice.K_EXPEDICI]},
            'color': 'orange', 'level': 0, 'is_group': True,
        },
        'Zakalené ke kontrole': {
            'filters': {'stav_bedny': StavBednyChoice.ZAKALENO},
            'color': 'orange', 'level': 1,
        },
        'K tryskání': {
            'filters': {'tryskat': TryskaniChoice.SPINAVA, 'stav_bedny__in': [StavBednyChoice.ZAKALENO, StavBednyChoice.ZKONTROLOVANO]},
            'color': 'yellowgreen', 'level': 1,
        },
        'K rovnání': {
            'filters': {'rovnat__in': [RovnaniChoice.KRIVA, RovnaniChoice.KOULENI, RovnaniChoice.ROVNA_SE], 'stav_bedny__in': [StavBednyChoice.ZAKALENO, StavBednyChoice.ZKONTROLOVANO]},
            'color': 'blue', 'level': 1,
        },
        'Křivé': {
            'filters': {'rovnat': RovnaniChoice.KRIVA, 'stav_bedny__in': [StavBednyChoice.ZAKALENO, StavBednyChoice.ZKONTROLOVANO]},
            'color': 'blue', 'level': 2,
        },
        'Koulení': {
            'filters': {'rovnat': RovnaniChoice.KOULENI, 'stav_bedny__in': [StavBednyChoice.ZAKALENO, StavBednyChoice.ZKONTROLOVANO]},
            'color': 'blue', 'level': 2,
        },
        'Rovná se': {
            'filters': {'rovnat': RovnaniChoice.ROVNA_SE, 'stav_bedny__in': [StavBednyChoice.ZAKALENO, StavBednyChoice.ZKONTROLOVANO]},
            'color': 'blue', 'level': 2,
        },
        'K zinkování': {
            'filters': {'zinkovat__in': [ZinkovaniChoice.ZINKOVAT, ZinkovaniChoice.V_ZINKOVNE, ZinkovaniChoice.POZINKOVANO], 'stav_bedny__in': [StavBednyChoice.ZAKALENO, StavBednyChoice.ZKONTROLOVANO]},
            'color': 'purple', 'level': 1,
        },
        'Zinkovat': {
            'filters': {'zinkovat': ZinkovaniChoice.ZINKOVAT, 'stav_bedny__in': [StavBednyChoice.ZAKALENO, StavBednyChoice.ZKONTROLOVANO]},
            'color': 'purple', 'level': 2,
        },
        'V zinkovně': {
            'filters': {'zinkovat': ZinkovaniChoice.V_ZINKOVNE, 'stav_bedny__in': [StavBednyChoice.ZAKALENO, StavBednyChoice.ZKONTROLOVANO]},
            'color': 'purple', 'level': 2,
        },
        'Pozinkováno – k uvolnění': {
            'filters': {'zinkovat': ZinkovaniChoice.POZINKOVANO, 'stav_bedny__in': [StavBednyChoice.ZAKALENO, StavBednyChoice.ZKONTROLOVANO]},
            'color': 'purple', 'level': 2,
        },
        'K expedici': {
            'filters': {'stav_bedny': StavBednyChoice.K_EXPEDICI},
            'color': 'green', 'level': 1,
        },
        'K expedici po zakázkách': {
            'filters': {'stav_bedny': StavBednyChoice.K_EXPEDICI, 'zakazka__in': kompletni_zakazky},
            'color': 'green', 'level': 2,
        },
        'Po exspiraci': {
            'filters': {'stav_bedny__in': STAV_BEDNY_SKLADEM, 'zakazka__kamion_prijem__datum__lt': timezone.now().date() - timezone.timedelta(days=28)},
            'color': '#ff66b3', 'level': 0,
        },
    }

    zakaznici_s_neexpedovanou_bednou = (
        Bedna.objects.exclude(stav_bedny=StavBednyChoice.EXPEDOVANO)
        .filter(zakazka__kamion_prijem__zakaznik__isnull=False)
        .values_list(
            'zakazka__kamion_prijem__zakaznik__zkraceny_nazev',
            flat=True,
        )
        .distinct()
        .order_by('zakazka__kamion_prijem__zakaznik__zkraceny_nazev')
    )
    zakaznici = list(zakaznici_s_neexpedovanou_bednou) + ['CELKEM']
    prehled_beden_zakaznika = {zak: {stav: (0, 0, '') for stav in stavy} for zak in zakaznici}

    for stav, definition in stavy.items():
        stav_data = get_stav_data(definition['filters'])
        for zak in zakaznici:
            prehled_beden_zakaznika[zak][stav] = (
                stav_data.get(zak, (0, 0)) + (definition['color'],)
            )

    stavy_bedny_list = [
        {
            'key': stav,
            'label': stav,
            'level': definition['level'],
            'is_group': definition.get('is_group', False),
        }
        for stav, definition in stavy.items()
    ]

    souhrn_beden = build_bedny_visual_summary(prehled_beden_zakaznika['CELKEM'])
    zakaznicke_karty = [
        {
            'name': zak,
            'statuses': prehled_beden_zakaznika[zak],
            **build_bedny_visual_summary(prehled_beden_zakaznika[zak]),
        }
        for zak in zakaznici if zak != 'CELKEM'
    ]

    context = {
        'souhrn_beden': souhrn_beden,
        'zakaznicke_karty': zakaznicke_karty,
        'prehled_beden_zakaznika': prehled_beden_zakaznika,
        'stavy_bedny_list': stavy_bedny_list,
        'db_table': 'dashboard_bedny',
        'current_time': timezone.now(),
    }

    if request.htmx:
        return render(request, "orders/partials/dashboard_bedny_content.html", context)
    return render(request, 'orders/dashboard_bedny.html', context)

def _build_kamiony_monthly_chart(mesicni_karty, year):
    periods = [(karta['date'], karta['rows']['CELKEM']) for karta in mesicni_karty]
    series = (
        ('prijem', 'Příjem', '#214290'),
        ('zpracovano', 'Zpracováno', '#0f766e'),
        ('vydej', 'Výdej', '#a65319'),
    )
    # Hmotnosti jsou evidovány s přesností na desetiny kilogramu.
    return {
        **_build_grouped_bar_chart(periods, series, tick_resolution=10, tick_divisor=1000),
        'id': 'kamiony-mesicni-graf',
        'title': f'Měsíční pohyby {year}',
        'description': 'Celková hmotnost příjmu, zpracování a výdeje v tunách za jednotlivé měsíce. '
                       'Hodnoty v kilogramech jsou v tabulkách pod grafem.',
        'axis_unit': 't',
        'value_unit': 'kg',
        'axis_date_format': 'm',
        'tooltip_date_format': 'm/Y',
        'tick_format': '-4g',
        'min_width': 660,
        'empty_message': 'Pro zvolený rok zatím nejsou žádné pohyby.',
    }


def _select_kamiony_year(value, available_years, current_year):
    try:
        year = int(value)
    except (TypeError, ValueError):
        return current_year
    return year if year in available_years else current_year


def _sum_fakturovanych_beden_kamionu(zakazky):
    return Sum(
        f'{zakazky}__bedny__hmotnost',
        filter=Q(**{f'{zakazky}__bedny__fakturovat': True}),
        default=Decimal('0'),
    )


@login_required
@vary_on_headers('HX-Request')
def dashboard_kamiony_seznam_view(request):
    """Rozpis jednotlivých kamionů podle data příjmu nebo výdeje."""
    aktualni_rok = timezone.localdate().year
    kamiony = Kamion.objects.filter(prijem_vydej__in=KamionChoice.values)
    dostupne_roky = sorted({aktualni_rok} | {datum.year for datum in kamiony.dates('datum', 'year')}, reverse=True)
    rok = _select_kamiony_year(request.GET.get('rok'), dostupne_roky, aktualni_rok)
    kamiony_roku = kamiony.filter(datum__year=rok)
    mesice = {
        mesic: {'datum': date(rok, mesic, 1), 'prijmy': [], 'vydeje': []}
        for mesic in range(1, 13)
    }

    for smer, typ, zakazky in (
        ('prijmy', KamionChoice.PRIJEM, 'zakazky_prijem'),
        ('vydeje', KamionChoice.VYDEJ, 'zakazky_vydej'),
    ):
        radky = (
            kamiony_roku.filter(prijem_vydej=typ)
            .values('id', 'datum', 'poradove_cislo', 'zakaznik__nazev', 'cislo_dl')
            .annotate(hmotnost=_sum_fakturovanych_beden_kamionu(zakazky))
            .order_by('datum', 'zakaznik__nazev', 'poradove_cislo', 'id')
        )
        for radek in radky:
            mesice[radek['datum'].month][smer].append(radek)

    mesicni_karty = [mesic for mesic in mesice.values() if mesic['prijmy'] or mesic['vydeje']]
    for mesic in mesicni_karty:
        mesic['prijem_kg'] = sum((radek['hmotnost'] for radek in mesic['prijmy']), Decimal('0'))
        mesic['vydej_kg'] = sum((radek['hmotnost'] for radek in mesic['vydeje']), Decimal('0'))
        mesic['rozdil_kg'] = mesic['vydej_kg'] - mesic['prijem_kg']

    prijem_kg = sum((mesic['prijem_kg'] for mesic in mesicni_karty), Decimal('0'))
    vydej_kg = sum((mesic['vydej_kg'] for mesic in mesicni_karty), Decimal('0'))
    context = {
        'rok': rok,
        'dostupne_roky': dostupne_roky,
        'mesicni_karty': mesicni_karty,
        'rocni_souhrn': {
            'prijem_kg': prijem_kg,
            'vydej_kg': vydej_kg,
            'rozdil_kg': vydej_kg - prijem_kg,
            'pocet_prijmu': sum(len(mesic['prijmy']) for mesic in mesicni_karty),
            'pocet_vydeju': sum(len(mesic['vydeje']) for mesic in mesicni_karty),
        },
        'db_table': 'dashboard_kamiony_seznam',
        'current_time': timezone.now(),
    }
    if request.htmx:
        return render(request, 'orders/partials/dashboard_kamiony_seznam_content.html', context)
    return render(request, 'orders/dashboard_kamiony_seznam.html', context)


def _kamiony_processed_rows(year, target_states, candidate):
    relevant = candidate & Q(history_date__year=year, hmotnost__isnull=False)
    candidate_ids = Bedna.history.filter(relevant).order_by().values('id')
    _, year_end = connection.ops.year_lookup_bounds_for_datetime_field(year)
    # Stav před změnou může pocházet i z jiného roku. Podmínky pro cílový
    # záznam patří do filtru nad výsledkem okna, aby nevyřadily jeho předchůdce.
    return (
        Bedna.history.filter(id__in=candidate_ids, history_date__lte=year_end)
        .annotate(
            previous_state=Window(
                expression=Lag('stav_bedny'),
                partition_by=F('id'),
                order_by=(F('history_date').asc(), F('history_id').asc()),
            ),
            mesic=ExtractMonth('history_date', tzinfo=timezone.get_current_timezone()),
        )
        .alias(
            processed=Case(
                When(
                    relevant & Q(previous_state__isnull=False) & ~Q(previous_state__in=target_states),
                    then=Value(True),
                ),
                default=Value(False),
            ),
        )
        .filter(processed=True)
        .order_by()
        .values_list('mesic', 'zakazka__kamion_prijem__zakaznik__zkratka', 'hmotnost', 'rovnat')
        .iterator()
    )


@login_required
def dashboard_kamiony_view(request):
    """
    Zobrazení přehledu příjmů a výdejů kamionů za jednotlivé měsíce v roce.
    Umožňuje filtrovat podle roku a zobrazuje celkovou hmotnost beden pro jednotlivé zákazníky.
    V případě HTMX požadavku vrací pouze část obsahu pro aktualizaci.
    """
    zakaznici = Zakaznik.objects.all().order_by('zkratka')
    aktualni_rok = timezone.localdate().year
    # Rozhoduje příznak při přechodu; dnešní změna bedny nemění původní výkon.
    target_states = (StavBednyChoice.ZKONTROLOVANO, StavBednyChoice.K_EXPEDICI)
    candidate = Q(history_type='~', atypicky_prubeh=False, stav_bedny__in=target_states)
    roky_kamionu = {aktualni_rok} | {datum.year for datum in Kamion.objects.dates('datum', 'year')}
    # Skutečný přechod ověřujeme jen v letech, která už nepokrývají kamiony.
    mozne_roky_historie = {
        datum.year for datum in Bedna.history.filter(candidate).datetimes('history_date', 'year')
    } - roky_kamionu
    zpracovano_transitions = history_transitions_to_qs(
        model=Bedna, field_name='stav_bedny', target_value=target_states,
    ).filter(atypicky_prubeh=False)
    dostupne_roky = sorted(
        roky_kamionu | {
            year for year in mozne_roky_historie
            if zpracovano_transitions.filter(history_date__year=year).exists()
        },
        reverse=True,
    )
    rok = _select_kamiony_year(request.GET.get('rok'), dostupne_roky, aktualni_rok)

    kamiony_prijem_rok = Kamion.objects.filter(prijem_vydej='P', datum__year=rok)
    kamiony_vydej_rok = Kamion.objects.filter(prijem_vydej='V', datum__year=rok)

    kamiony_prijem = kamiony_prijem_rok.values(
        'datum__month', 'zakaznik__zkratka'
    ).annotate(
        celkova_hmotnost=_sum_fakturovanych_beden_kamionu('zakazky_prijem'),
    )

    kamiony_vydej = kamiony_vydej_rok.values(
        'datum__month', 'zakaznik__zkratka'
    ).annotate(
        celkova_hmotnost=_sum_fakturovanych_beden_kamionu('zakazky_vydej'),
        hmotnost_krivych=Sum(
            'zakazky_vydej__bedny__hmotnost',
            filter=Q(
                zakazky_vydej__bedny__fakturovat=True,
                zakazky_vydej__bedny__rovnat=RovnaniChoice.VYROVNANA,
            ),
        ),
    )

    krive_stavy = (
        RovnaniChoice.KRIVA,
        RovnaniChoice.KOULENI,
        RovnaniChoice.ROVNA_SE,
        RovnaniChoice.VYROVNANA,
    )

    # Inicializace slovníku pro měsíční pohyby
    mesicni_pohyby = {}
    for mesic in range(1, 13):
        # Inicializace prázdného slovníku pro každý měsíc
        mesicni_pohyby[mesic] = {}
        # Přidání všech zákazníků do každého měsíce, aby se zajistilo, že budou zobrazeny i zákazníci bez pohybu v daném měsíci
        for zakaznik in zakaznici:
            mesicni_pohyby[mesic][zakaznik.zkratka] = {
                'prijem': 0,
                'vydej': 0,
                'hmotnost_krivych': 0,
                'zpracovano': 0,
                'hmotnost_krivych_zpracovanych': 0,
            }

    # Sčítání příjmů a výdejů pro jednotlivé měsíce a zákazníky
    for kamion_prijem in kamiony_prijem:
        mesic = kamion_prijem['datum__month']
        zakaznik = kamion_prijem['zakaznik__zkratka']
        mesicni_pohyby[mesic][zakaznik]['prijem'] += kamion_prijem['celkova_hmotnost'] or 0

    for kamion_vydej in kamiony_vydej:
        mesic = kamion_vydej['datum__month']
        zakaznik = kamion_vydej['zakaznik__zkratka']
        pohyby = mesicni_pohyby[mesic][zakaznik]
        pohyby['vydej'] += kamion_vydej['celkova_hmotnost'] or 0
        pohyby['hmotnost_krivych'] += kamion_vydej['hmotnost_krivych'] or 0

    for mesic, zakaznik, hmotnost, rovnani in _kamiony_processed_rows(rok, target_states, candidate):
        if zakaznik is None:
            continue
        pohyby = mesicni_pohyby[mesic][zakaznik]
        pohyby['zpracovano'] += hmotnost
        if rovnani in krive_stavy:
            pohyby['hmotnost_krivych_zpracovanych'] += hmotnost

    # Přidání celkových součtů pro každý měsíc
    for mesic, zakaznici_pohyby in mesicni_pohyby.items():
        celkovy_prijem = sum(pohyby['prijem'] for pohyby in zakaznici_pohyby.values())
        celkovy_vydej = sum(pohyby['vydej'] for pohyby in zakaznici_pohyby.values())
        celkova_hmotnost_krivych = sum(pohyby['hmotnost_krivych'] for pohyby in zakaznici_pohyby.values())
        celkove_zpracovano = sum(pohyby['zpracovano'] for pohyby in zakaznici_pohyby.values())
        celkova_hmotnost_krivych_zpracovanych = sum(
            pohyby['hmotnost_krivych_zpracovanych']
            for pohyby in zakaznici_pohyby.values()
        )
        mesicni_pohyby[mesic]['CELKEM'] = {
            'prijem': celkovy_prijem,
            'vydej': celkovy_vydej,
            'hmotnost_krivych': celkova_hmotnost_krivych,
            'zpracovano': celkove_zpracovano,
            'hmotnost_krivych_zpracovanych': celkova_hmotnost_krivych_zpracovanych,
        }

    # Přidání celkových součtů dle zákazníků za celý rok
    rocni_pohyby = {}
    for mesic, zakaznici_pohyby in mesicni_pohyby.items():
        for zakaznik, pohyby in zakaznici_pohyby.items():
            if zakaznik not in rocni_pohyby:
                rocni_pohyby[zakaznik] = {
                    'prijem': 0,
                    'vydej': 0,
                    'hmotnost_krivych': 0,
                    'zpracovano': 0,
                    'hmotnost_krivych_zpracovanych': 0,
                }
            rocni_pohyby[zakaznik]['prijem'] += pohyby['prijem']
            rocni_pohyby[zakaznik]['vydej'] += pohyby['vydej']
            rocni_pohyby[zakaznik]['hmotnost_krivych'] += pohyby['hmotnost_krivych']
            rocni_pohyby[zakaznik]['zpracovano'] += pohyby['zpracovano']
            rocni_pohyby[zakaznik]['hmotnost_krivych_zpracovanych'] += (
                pohyby['hmotnost_krivych_zpracovanych']
            )

    mesicni_pohyby['CELKEM'] = rocni_pohyby

    # Přidání rozdílu mezi příjmy a výdeji pro každý měsíc pro každého zákazníka,
    # procenta křivých beden z výdeje a procenta křivých beden zpracovaných
    for mesic, zakaznici_pohyby in mesicni_pohyby.items():
        for zakaznik, pohyby in zakaznici_pohyby.items():
            mesicni_pohyby[mesic][zakaznik]['rozdil'] = pohyby['prijem'] - pohyby['vydej']
            if pohyby['vydej']:
                pohyby['procento_krivych'] = (
                    Decimal(pohyby['hmotnost_krivych']) / Decimal(pohyby['vydej'])
                ) * Decimal('100')
            else:
                pohyby['procento_krivych'] = None
            if pohyby['zpracovano']:
                pohyby['procento_krivych_zpracovanych'] = (
                    Decimal(pohyby['hmotnost_krivych_zpracovanych'])
                    / Decimal(pohyby['zpracovano'])
                ) * Decimal('100')
            else:
                pohyby['procento_krivych_zpracovanych'] = None

    # Přehled průměrného denního importu/exportu za posledních 14 dní
    end_date = timezone.localdate() - timedelta(days=1)
    start_date = end_date - timedelta(days=13)
    period_days = 14

    import_qs_14 = Kamion.objects.filter(
        prijem_vydej=KamionChoice.PRIJEM,
        datum__range=(start_date, end_date),
    )
    export_qs_14 = Kamion.objects.filter(
        prijem_vydej=KamionChoice.VYDEJ,
        datum__range=(start_date, end_date),
    )

    total_import_kg = (
        import_qs_14.aggregate(
            total=_sum_fakturovanych_beden_kamionu('zakazky_prijem'),
        ).get('total')
        or Decimal('0')
    )
    total_export_kg = (
        export_qs_14.aggregate(
            total=_sum_fakturovanych_beden_kamionu('zakazky_vydej'),
        ).get('total')
        or Decimal('0')
    )

    avg_import_t = Decimal(total_import_kg) / Decimal(period_days * 1000)
    avg_export_t = Decimal(total_export_kg) / Decimal(period_days * 1000)
    import_truck_count = (Decimal(total_import_kg) / Decimal(1000)) / Decimal('18')
    export_truck_count = (Decimal(total_export_kg) / Decimal(1000)) / Decimal('18')

    mesicni_karty = [
        {'date': date(rok, mesic, 1), 'rows': mesicni_pohyby[mesic]}
        for mesic in range(1, 13)
    ]
    context = {
        'mesicni_pohyby': mesicni_pohyby,
        'karty_pohybu': [{'date': None, 'rows': rocni_pohyby}, *mesicni_karty],
        'mesicni_graf': _build_kamiony_monthly_chart(mesicni_karty, rok),
        'rok': rok,
        'dostupne_roky': dostupne_roky,
        'prumery_14_dni': {
            'start_date': start_date,
            'end_date': end_date,
            'import_t': avg_import_t,
            'export_t': avg_export_t,
            'import_kamiony': import_truck_count,
            'export_kamiony': export_truck_count,
        },
        'db_table': 'dashboard_kamiony',
        'current_time': timezone.now(),
    }
    
    if request.htmx:
        return render(request, "orders/partials/dashboard_kamiony_content.html", context)
    return render(request, 'orders/dashboard_kamiony.html', context)


@login_required
def dashboard_vyroba_view(request):
    """
    Přehled výroby (včerejší den + 14denní historie).
    """
    context = _build_vyroba_dashboard_context()
    if request.htmx:
        return render(request, "orders/partials/dashboard_vyroba_content.html", context)
    return render(request, 'orders/dashboard_vyroba.html', context)


@login_required
def dashboard_casy_nakladani_view(request):
    """Časy nakládání a vykládání rozdělené do obou režimů směn."""
    current_time = timezone.now()
    today = timezone.localdate(current_time, timezone=REPORT_TIMEZONE)
    selected_date = today - timedelta(days=1)
    date_error = ''
    if 'datum' in request.GET:
        try:
            selected_date = date.fromisoformat(request.GET['datum'])
            if selected_date > today:
                raise ValueError
        except (TypeError, ValueError):
            selected_date = today - timedelta(days=1)
            date_error = 'Zadejte platné datum nejpozději dnešní. Zobrazen je včerejšek.'
    export_month, export_end = last_complete_shift_month(now=current_time)
    context = {
        'casy_nakladani': build_casy_nakladani_prehled(date_value=selected_date, now=current_time),
        'casy_vykladani': build_casy_vykladani_prehled(date_value=selected_date, now=current_time),
        'export_month': export_month,
        'export_end': export_end,
        'db_table': 'dashboard_casy_nakladani',
        'current_time': current_time,
        'today_iso': today.isoformat(),
        'date_error': date_error,
    }
    if request.htmx:
        return render(request, 'orders/partials/dashboard_casy_nakladani_content.html', context)
    return render(request, 'orders/dashboard_casy_nakladani.html', context)


@login_required
@require_http_methods(['GET'])
@never_cache
def dashboard_casy_smen_csv_view(request):
    """Export posledního celého měsíce směn; nezávisí na datu denního přehledu."""
    export = build_mesicni_export_pater()
    response = HttpResponse(export['content'], content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{export["filename"]}"'
    return response


@login_required
@vary_on_headers('HX-Request')
def dashboard_vyroba_historie_view(request):
    """
    Roční přehled historie výroby vrutů pro TQF XL1 / TQF XL2.
    """
    year_value = request.GET.get('rok')
    show_weekly = request.GET.get('tydny') == '1'
    weekly_only = show_weekly and request.htmx
    context = _build_vyroba_historie_context(
        year_value=year_value, include_summary=not weekly_only, include_weekly=show_weekly,
    )
    if weekly_only:
        return render(request, 'orders/partials/dashboard_vyroba_historie_tydny.html', context)
    if request.htmx:
        return render(request, "orders/partials/dashboard_vyroba_historie_content.html", context)
    context['show_weekly'] = show_weekly
    return render(request, 'orders/dashboard_vyroba_historie.html', context)


@login_required
def dashboard_rovnani_historie_view(request):
    context = _build_rovnani_historie_context(year_value=request.GET.get('rok'))
    if request.htmx:
        return render(request, 'orders/partials/dashboard_rovnani_historie_content.html', context)
    return render(request, 'orders/dashboard_rovnani_historie.html', context)


@login_required
def dashboard_rovnani_historie_mesic_view(request):
    context = _build_rovnani_historie_context(
        year_value=request.GET.get('rok'), month_value=request.GET.get('mesic'),
    )
    if context['rovnani_historie']['month_detail'] is None:
        year = context['rovnani_historie']['selected_year']
        return redirect(f"{reverse('dashboard_rovnani_historie')}?rok={year}")
    if request.htmx:
        return render(request, 'orders/partials/dashboard_rovnani_historie_mesic_content.html', context)
    return render(request, 'orders/dashboard_rovnani_historie_mesic.html', context)


@login_required
def dashboard_vyroba_zakaznici_vyuziti_view(request):
    """
    Roční přehled průměrného využití roštů v jednotlivých týdnech pro jednotlivé zákazníky.
    """
    year_value = request.GET.get('rok')
    context = _build_vyroba_zakaznici_vyuziti_context(year_value=year_value)
    if request.htmx:
        return render(request, "orders/partials/dashboard_vyroba_zakaznici_vyuziti_content.html", context)
    return render(request, 'orders/dashboard_vyroba_zakaznici_vyuziti.html', context)


@login_required
def dashboard_vyroba_historie_mesic_view(request):
    """
    Detail denní produkce za zvolený měsíc v roční historii výroby.
    """
    year_value = request.GET.get('rok')
    month_value = request.GET.get('mesic')
    if month_value is None or str(month_value).strip() == '':
        if year_value:
            return redirect(f"{reverse('dashboard_vyroba_historie')}?rok={year_value}")
        return redirect('dashboard_vyroba_historie')

    context = _build_vyroba_historie_context(
        year_value=year_value, month_value=month_value, include_summary=False,
    )
    if context['vyroba_historie'].get('month_detail') is None:
        if year_value:
            return redirect(f"{reverse('dashboard_vyroba_historie')}?rok={year_value}")
        return redirect('dashboard_vyroba_historie')

    if request.htmx:
        return render(request, "orders/partials/dashboard_vyroba_historie_mesic_content.html", context)
    return render(request, 'orders/dashboard_vyroba_historie_mesic.html', context)


def _get_bedny_k_navezeni_groups():
    """Sestaví seskupená data beden k navezení podle pozice a zakázky."""
    pozice_list = list(Pozice.objects.order_by('kod'))

    qs = (
        Bedna.objects
        .filter(stav_bedny=StavBednyChoice.K_NAVEZENI)
        .select_related('pozice', 'zakazka')
        .order_by('pozice__kod', 'zakazka', 'cislo_bedny')
    )
    bedny = list(qs)

    active_pairs = {
        (bedna.pozice_id, bedna.zakazka_id)
        for bedna in bedny
        if bedna.pozice_id is not None and bedna.zakazka_id is not None
    }
    orders_by_position = {}
    # Keep PoziceZakazkaOrder synced with current bedny state.
    with transaction.atomic():
        existing_orders = list(
            PoziceZakazkaOrder.objects.order_by('pozice_id', 'poradi', 'pk')
        )

        stale_ids = {
            order.pk for order in existing_orders
            if (order.pozice_id, order.zakazka_id) not in active_pairs
        }
        if stale_ids:
            PoziceZakazkaOrder.objects.filter(pk__in=stale_ids).delete()
            existing_orders = [order for order in existing_orders if order.pk not in stale_ids]

        for order in existing_orders:
            if order.pozice_id is None:
                continue
            orders_by_position.setdefault(order.pozice_id, []).append(order)

        for pozice_id, order_list in orders_by_position.items():
            for idx, order in enumerate(order_list, start=1):
                if order.poradi != idx:
                    PoziceZakazkaOrder.objects.filter(pk=order.pk).update(poradi=idx)
                    order.poradi = idx

        seen_pairs = set()
        for bedna in bedny:
            pozice_id = bedna.pozice_id
            zakazka_id = bedna.zakazka_id
            if pozice_id is None or zakazka_id is None:
                continue
            pair = (pozice_id, zakazka_id)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)

            order_list = orders_by_position.setdefault(pozice_id, [])
            if not any(order.zakazka_id == zakazka_id for order in order_list):
                poradi = len(order_list) + 1
                new_order = PoziceZakazkaOrder.objects.create(
                    pozice_id=pozice_id,
                    zakazka_id=zakazka_id,
                    poradi=poradi,
                    poznamka_k_navezeni=None,
                )
                order_list.append(new_order)

    order_map = {}
    note_map = {}
    nasledne_map = {}
    for order_list in orders_by_position.values():
        for order in order_list:
            order_map[(order.pozice_id, order.zakazka_id)] = order.poradi
            note_text = order.poznamka_k_navezeni
            if isinstance(note_text, str):
                note_text = note_text.strip()
            note_map[(order.pozice_id, order.zakazka_id)] = note_text or None
            nasledne_map[(order.pozice_id, order.zakazka_id)] = order.nasledne

    groups = []
    pozice_map = {}

    # V dashboardu zobrazujeme vždy všechny pozice, i když jsou prázdné.
    for pozice in pozice_list:
        poznamka_pozice = (pozice.poznamka_k_pozici or '').strip() or None
        pozice_group = {
            'pozice': pozice.kod,
            'pozice_id': pozice.id,
            'poznamka_k_pozici': poznamka_pozice,
            'zakazky_group': [],
        }
        groups.append(pozice_group)
        pozice_map[pozice.kod] = pozice_group

    for bedna in bedny:
        pozice_kod = bedna.pozice.kod if bedna.pozice else None
        pozice_id = bedna.pozice_id
        zakazka_id = bedna.zakazka.id if bedna.zakazka else None

        # Najde nebo vytvoří skupinu pro pozici (fallback pro nekonzistentní data).
        if pozice_kod not in pozice_map:
            pozice_group = {
                'pozice': pozice_kod,
                'pozice_id': pozice_id,
                'poznamka_k_pozici': None,
                'zakazky_group': [],
            }
            pozice_map[pozice_kod] = pozice_group
            groups.append(pozice_group)
        pozice_group = pozice_map[pozice_kod]

        # Najde nebo vytvoří podskupinu pro zakázku
        zakazka_group = next((z for z in pozice_group['zakazky_group'] if z['zakazka'].id == zakazka_id), None)
        if not zakazka_group:
            # Získání pořadí z mapy, případně default 0
            poradi = order_map.get((bedna.pozice_id, zakazka_id), 0)
            zakazka_group = {
                'zakazka': bedna.zakazka,
                'bedny': [],
                'poradi': poradi,
                'pozice_id': bedna.pozice_id,
                'poznamka_k_navezeni': note_map.get((bedna.pozice_id, zakazka_id)),
                'nasledne': nasledne_map.get((bedna.pozice_id, zakazka_id), False),
            }
            pozice_group['zakazky_group'].append(zakazka_group)

        # Přidá bednu do správné zakázky
        zakazka_group['bedny'].append(bedna)

    # Seřadí zakázky v rámci každé pozice dle pořadí
    for pozice_group in groups:
        pozice_group['zakazky_group'].sort(
            key=lambda z: (z.get('poradi', 0), z['zakazka'].id)
        )

    return groups


def _split_bedny_k_navezeni_groups_by_nasledne(groups):
    """
    Rozdělí skupiny beden k navezení na dvě části:
    - false_groups: zakázky, které nemají následné zakázky (nasledne=False)
    - true_groups: zakázky, které mají následné zakázky (nasledne=True)
    """
    false_groups = []
    true_groups = []

    for group in groups:
        false_items = [z for z in group['zakazky_group'] if not z.get('nasledne')]
        true_items = [z for z in group['zakazky_group'] if z.get('nasledne')]
        poznamka_k_pozici = group.get('poznamka_k_pozici')

        # Poznámka k pozici se tiskne pouze ve skupině "nyní".
        # Pokud je pozice bez beden, ale má poznámku, stále ji zařadíme do "nyní".
        if false_items or poznamka_k_pozici:
            false_groups.append({
                'pozice': group['pozice'],
                'pozice_id': group.get('pozice_id'),
                'poznamka_k_pozici': poznamka_k_pozici,
                'zakazky_group': false_items,
            })
        if true_items:
            true_groups.append({
                'pozice': group['pozice'],
                'pozice_id': group.get('pozice_id'),
                'poznamka_k_pozici': None,
                'zakazky_group': true_items,
            })

    return false_groups, true_groups


@login_required
@permission_required('orders.view_bedna', raise_exception=True)
def dashboard_bedny_k_navezeni_view(request):
    """
    Zobrazí všechny bedny se stavem K_NAVEZENI, seskupené podle pozice a zakázky.
    Nad tabulkou zobrazí obsazenost pozic A–J včetně beden k navezení
    podle aktuálního rozmístění a pořadí ve spodní tabulce.

    Sloupce: artikl, číslo bedny, rozměr (průměr x délka), popis, poznámka.
    Seskupeno podle pozice (kód pozice), setříděno podle pozice a čísla bedny.
    Umožňuje aktualizovat pořadí zakázek v rámci pozice pomocí HTMX POST požadavků.
    """
    # Získání všech kódů pozic a mapování předchozí a následující pozice do šablony
    pozice_kody = list(
        Pozice.objects.values_list('kod', flat=True).order_by('kod')
    )
    pozice_id_by_kod = dict(
        Pozice.objects.values_list('kod', 'id')
    )
    prev_map = {}
    next_map = {}
    for i, kod in enumerate(pozice_kody):
        if i > 0:
            prev_map[kod] = pozice_kody[i - 1]
        if i < len(pozice_kody) - 1:
            next_map[kod] = pozice_kody[i + 1]

    # Umožní aktualizaci pořadí pro konkrétní zakázku v pozici
    if request.method == 'POST':
        if not request.user.has_perm('orders.change_bedna'):
            raise PermissionDenied

        try:
            pozice_id = int(request.POST.get('pozice_id'))
            zakazka_id = int(request.POST.get('zakazka_id'))
        except (TypeError, ValueError):
            pozice_id = zakazka_id = None
        move = (request.POST.get('move') or '').lower()
        poradi = request.POST.get('poradi')
        try:
            poradi = int(poradi) if poradi is not None and poradi != '' else 0
        except ValueError:
            poradi = 0

        if pozice_id and zakazka_id:
            with transaction.atomic():
                # Zamkni pořadí pro aktuální pozici
                qs = list(
                    PoziceZakazkaOrder.objects
                    .select_for_update()
                    .filter(pozice_id=pozice_id)
                    .order_by('poradi', 'zakazka_id')
                )

                n = len(qs)
                cur_idx = next((i for i, p in enumerate(qs) if p.zakazka_id == zakazka_id), None)

                moved_between_positions = False
                target_pozice_id = None
                if move == 'up' and cur_idx == 0:
                    # přesun do předchozí pozice na konec
                    pozice_kod = next((k for k, v in pozice_id_by_kod.items() if v == pozice_id), None)
                    prev_kod = prev_map.get(pozice_kod)
                    target_pozice_id = pozice_id_by_kod.get(prev_kod)
                    if target_pozice_id:
                        moved_between_positions = True
                        source_note_by_zakazka = {o.zakazka_id: o.poznamka_k_navezeni for o in qs}
                        source_nasledne_by_zakazka = {o.zakazka_id: o.nasledne for o in qs}
                        moved_note = source_note_by_zakazka.get(zakazka_id)
                        moved_nasledne = source_nasledne_by_zakazka.get(zakazka_id, False)
                        # uzamkni cílovou pozici
                        dst_orders = list(
                            PoziceZakazkaOrder.objects
                            .select_for_update()
                            .filter(pozice_id=target_pozice_id)
                            .order_by('poradi', 'zakazka_id')
                        )
                        target_note_by_zakazka = {o.zakazka_id: o.poznamka_k_navezeni for o in dst_orders}
                        target_nasledne_by_zakazka = {o.zakazka_id: o.nasledne for o in dst_orders}
                        # Přesun beden i historie se uloží ve stejné transakci jako pořadí.
                        update_queryset_with_history(
                            Bedna.objects.filter(zakazka_id=zakazka_id, pozice_id=pozice_id),
                            user=request.user,
                            change_reason=f'Přesun v přehledu K navezení: pozice {pozice_kod} → {prev_kod}.',
                            pozice_id=target_pozice_id,
                        )
                        # přepiš pořadí ve zdrojové pozici (bez této zakázky)
                        src_ids = [p.zakazka_id for p in qs if p.zakazka_id != zakazka_id]
                        PoziceZakazkaOrder.objects.filter(pozice_id=pozice_id).delete()
                        PoziceZakazkaOrder.objects.bulk_create([
                            PoziceZakazkaOrder(
                                pozice_id=pozice_id,
                                zakazka_id=zid,
                                poradi=idx,
                                poznamka_k_navezeni=source_note_by_zakazka.get(zid),
                                nasledne=source_nasledne_by_zakazka.get(zid, False),
                            )
                            for idx, zid in enumerate(src_ids, start=1)
                        ])
                        # vlož do cílové pozice na konec (bez duplicit, kdyby tam zakázka už byla)
                        dst_ids = [p.zakazka_id for p in dst_orders if p.zakazka_id != zakazka_id] + [zakazka_id]
                        PoziceZakazkaOrder.objects.filter(pozice_id=target_pozice_id).delete()
                        PoziceZakazkaOrder.objects.bulk_create([
                            PoziceZakazkaOrder(
                                pozice_id=target_pozice_id,
                                zakazka_id=zid,
                                poradi=idx,
                                poznamka_k_navezeni=(
                                    (target_note_by_zakazka.get(zid) or moved_note)
                                    if zid == zakazka_id and zakazka_id in target_note_by_zakazka
                                    else (moved_note if zid == zakazka_id else target_note_by_zakazka.get(zid))
                                ),
                                nasledne=(
                                    target_nasledne_by_zakazka.get(zid)
                                    if zid == zakazka_id and zakazka_id in target_nasledne_by_zakazka
                                    else (moved_nasledne if zid == zakazka_id else target_nasledne_by_zakazka.get(zid, False))
                                ),
                            )
                            for idx, zid in enumerate(dst_ids, start=1)
                        ])

                elif move == 'down' and cur_idx is not None and cur_idx == n - 1:
                    # přesun do následující pozice na začátek
                    pozice_kod = next((k for k, v in pozice_id_by_kod.items() if v == pozice_id), None)
                    next_kod = next_map.get(pozice_kod)
                    target_pozice_id = pozice_id_by_kod.get(next_kod)
                    if target_pozice_id:
                        moved_between_positions = True
                        source_note_by_zakazka = {o.zakazka_id: o.poznamka_k_navezeni for o in qs}
                        source_nasledne_by_zakazka = {o.zakazka_id: o.nasledne for o in qs}
                        moved_note = source_note_by_zakazka.get(zakazka_id)
                        moved_nasledne = source_nasledne_by_zakazka.get(zakazka_id, False)
                        dst_orders = list(
                            PoziceZakazkaOrder.objects
                            .select_for_update()
                            .filter(pozice_id=target_pozice_id)
                            .order_by('poradi', 'zakazka_id')
                        )
                        target_note_by_zakazka = {o.zakazka_id: o.poznamka_k_navezeni for o in dst_orders}
                        target_nasledne_by_zakazka = {o.zakazka_id: o.nasledne for o in dst_orders}
                        update_queryset_with_history(
                            Bedna.objects.filter(zakazka_id=zakazka_id, pozice_id=pozice_id),
                            user=request.user,
                            change_reason=f'Přesun v přehledu K navezení: pozice {pozice_kod} → {next_kod}.',
                            pozice_id=target_pozice_id,
                        )
                        # zdrojová pozice bez této zakázky
                        src_ids = [p.zakazka_id for p in qs if p.zakazka_id != zakazka_id]
                        PoziceZakazkaOrder.objects.filter(pozice_id=pozice_id).delete()
                        PoziceZakazkaOrder.objects.bulk_create([
                            PoziceZakazkaOrder(
                                pozice_id=pozice_id,
                                zakazka_id=zid,
                                poradi=idx,
                                poznamka_k_navezeni=source_note_by_zakazka.get(zid),
                                nasledne=source_nasledne_by_zakazka.get(zid, False),
                            )
                            for idx, zid in enumerate(src_ids, start=1)
                        ])
                        # cílová pozice: vlož na začátek (bez duplicit)
                        dst_ids = [zakazka_id] + [p.zakazka_id for p in dst_orders if p.zakazka_id != zakazka_id]
                        PoziceZakazkaOrder.objects.filter(pozice_id=target_pozice_id).delete()
                        PoziceZakazkaOrder.objects.bulk_create([
                            PoziceZakazkaOrder(
                                pozice_id=target_pozice_id,
                                zakazka_id=zid,
                                poradi=idx,
                                poznamka_k_navezeni=(
                                    (target_note_by_zakazka.get(zid) or moved_note)
                                    if zid == zakazka_id and zakazka_id in target_note_by_zakazka
                                    else (moved_note if zid == zakazka_id else target_note_by_zakazka.get(zid))
                                ),
                                nasledne=(
                                    target_nasledne_by_zakazka.get(zid)
                                    if zid == zakazka_id and zakazka_id in target_nasledne_by_zakazka
                                    else (moved_nasledne if zid == zakazka_id else target_nasledne_by_zakazka.get(zid, False))
                                ),
                            )
                            for idx, zid in enumerate(dst_ids, start=1)
                        ])

                if not moved_between_positions:
                    # stávající logika přeuspořádání uvnitř pozice
                    if move in ('up', 'down'):
                        n = len(qs)
                        cur_idx = next((i for i, p in enumerate(qs) if p.zakazka_id == zakazka_id), None)
                        if cur_idx is None:
                            poradi = n + 1  # neexistuje -> vlož na konec
                        else:
                            if move == 'up' and cur_idx > 0:
                                poradi = cur_idx  # posun o 1 nahoru
                            elif move == 'down' and cur_idx < n - 1:
                                poradi = cur_idx + 2  # posun o 1 dolů
                            else:
                                poradi = cur_idx + 1  # bez změny (okraj)

                    PoziceZakazkaOrder.objects.filter(pozice_id=pozice_id).update(poradi=F('poradi') + 1000)

                    qs_others = [p for p in qs if p.zakazka_id != zakazka_id]
                    count = len(qs_others)
                    desired = poradi if poradi and poradi > 0 else (count + 1)
                    if desired > count + 1:
                        desired = count + 1
                    if desired < 1:
                        desired = 1

                    new_order = []
                    inserted = False
                    for idx, p in enumerate(qs_others, start=1):
                        if not inserted and idx == desired:
                            new_order.append(('CURRENT', zakazka_id))
                            inserted = True
                        new_order.append((p.pk, p.zakazka_id))
                    if not inserted:
                        new_order.append(('CURRENT', zakazka_id))

                    pos = 1
                    for pk, z_id in new_order:
                        if pk == 'CURRENT':
                            PoziceZakazkaOrder.objects.update_or_create(
                                pozice_id=pozice_id,
                                zakazka_id=zakazka_id,
                                defaults={'poradi': pos}
                            )
                        else:
                            PoziceZakazkaOrder.objects.filter(pk=pk).update(poradi=pos)
                        pos += 1

            if not request.htmx:
                messages.success(request, "Pořadí bylo upraveno.")
            logger.info(
                f"Uživatel {request.user} upravil pořadí zakázek v přehledu beden k navezení."
            )
            return redirect('dashboard_bedny_k_navezeni')

        # I při neplatném POSTu přesměruj zpět (PRG), ať se neodesílá formulář znovu po refreshi
        return redirect('dashboard_bedny_k_navezeni')
    
    groups = _get_bedny_k_navezeni_groups()
    bedny_podle_pozice = get_bedny_podle_pozice()
    for group in groups:
        if group['pozice'] in bedny_podle_pozice:
            bedny_podle_pozice[group['pozice']].extend(
                {'cislo': bedna.cislo_bedny, 'k_navezeni': True}
                for zakazka_group in group['zakazky_group']
                for bedna in zakazka_group['bedny']
            )

    context = {
        'groups': groups,
        'bedny_podle_pozice': bedny_podle_pozice,
        'db_table': 'bedny_k_navezeni',
        'current_time': timezone.now(),
        'pozice_kody': pozice_kody,
        'prev_map': prev_map,
        'next_map': next_map,
    }

    if request.htmx:
        return render(request, "orders/partials/dashboard_bedny_k_navezeni_content.html", context)
    return render(request, 'orders/dashboard_bedny_k_navezeni.html', context)


@login_required
@permission_required('orders.view_bedna', raise_exception=True)
def dashboard_bedny_k_navezeni_poznamka_view(request):
    """HTMX endpoint pro inline úpravu poznámky k navezení pro zakázku v pozici."""
    if request.method == 'POST' and not request.user.has_perm('orders.change_bedna'):
        raise PermissionDenied

    pozice_id_raw = request.GET.get('pozice_id') or request.POST.get('pozice_id')
    zakazka_id_raw = request.GET.get('zakazka_id') or request.POST.get('zakazka_id')
    mode = (request.GET.get('mode') or request.POST.get('mode') or '').lower()

    try:
        pozice_id = int(pozice_id_raw)
        zakazka_id = int(zakazka_id_raw)
    except (TypeError, ValueError):
        return HttpResponseBadRequest("Neplatné ID pozice nebo zakázky.")

    qs = Bedna.objects.filter(zakazka_id=zakazka_id, pozice_id=pozice_id)
    if not qs.exists():
        return HttpResponseBadRequest("Nebyla nalezena kombinace pozice a zakázky.")

    order_obj, _ = PoziceZakazkaOrder.objects.get_or_create(
        pozice_id=pozice_id,
        zakazka_id=zakazka_id,
        defaults={
            'poradi': (
                (PoziceZakazkaOrder.objects.filter(pozice_id=pozice_id).order_by('-poradi').values_list('poradi', flat=True).first() or 0)
                + 1
            ),
            'poznamka_k_navezeni': None,
        }
    )
    poznamka = (order_obj.poznamka_k_navezeni or '').strip()

    if request.method == 'POST':
        poznamka = (request.POST.get('poznamka') or '').strip()
        order_obj.poznamka_k_navezeni = (poznamka or None)
        order_obj.save(update_fields=['poznamka_k_navezeni'])
        mode = 'display'

    context = {
        'mode': 'form' if mode == 'form' and request.method == 'GET' else 'display',
        'pozice_id': pozice_id,
        'zakazka_id': zakazka_id,
        'poznamka': poznamka,
        'target_id': f"note-{pozice_id}-{zakazka_id}",
    }
    return render(request, "orders/partials/dashboard_bedny_k_navezeni_note.html", context)


@login_required
@permission_required('orders.view_bedna', raise_exception=True)
def dashboard_bedny_k_navezeni_poznamka_pozice_view(request):
    """HTMX endpoint pro inline úpravu poznámky na úrovni pozice."""
    if request.method == 'POST' and not request.user.has_perm('orders.change_bedna'):
        raise PermissionDenied

    pozice_id_raw = request.GET.get('pozice_id') or request.POST.get('pozice_id')
    mode = (request.GET.get('mode') or request.POST.get('mode') or '').lower()

    try:
        pozice_id = int(pozice_id_raw)
    except (TypeError, ValueError):
        return HttpResponseBadRequest("Neplatné ID pozice.")

    pozice = get_object_or_404(Pozice, pk=pozice_id)
    poznamka = (pozice.poznamka_k_pozici or '').strip()

    if request.method == 'POST':
        poznamka = (request.POST.get('poznamka') or '').strip()
        pozice.poznamka_k_pozici = (poznamka or None)
        pozice.save(update_fields=['poznamka_k_pozici'])
        mode = 'display'

    context = {
        'mode': 'form' if mode == 'form' and request.method == 'GET' else 'display',
        'pozice_id': pozice_id,
        'poznamka': poznamka,
        'target_id': f"position-note-{pozice_id}",
    }
    return render(request, "orders/partials/dashboard_bedny_k_navezeni_pozice_note.html", context)


@login_required
@permission_required('orders.change_bedna', raise_exception=True)
@require_POST
def dashboard_bedny_k_navezeni_nasledne_view(request):
    """HTMX endpoint pro inline přepnutí příznaku 'Následně?' pro zakázku v pozici."""
    pozice_id_raw = request.POST.get('pozice_id') or request.GET.get('pozice_id')
    zakazka_id_raw = request.POST.get('zakazka_id') or request.GET.get('zakazka_id')

    try:
        pozice_id = int(pozice_id_raw)
        zakazka_id = int(zakazka_id_raw)
    except (TypeError, ValueError):
        return HttpResponseBadRequest("Neplatné ID pozice nebo zakázky.")

    qs = Bedna.objects.filter(zakazka_id=zakazka_id, pozice_id=pozice_id)
    if not qs.exists():
        return HttpResponseBadRequest("Nebyla nalezena kombinace pozice a zakázky.")

    order_obj, _ = PoziceZakazkaOrder.objects.get_or_create(
        pozice_id=pozice_id,
        zakazka_id=zakazka_id,
        defaults={
            'poradi': (
                (PoziceZakazkaOrder.objects.filter(pozice_id=pozice_id).order_by('-poradi').values_list('poradi', flat=True).first() or 0)
                + 1
            ),
            'poznamka_k_navezeni': None,
            'nasledne': False,
        }
    )

    nasledne = request.POST.get('nasledne') in ('1', 'true', 'on', 'yes')
    order_obj.nasledne = nasledne
    order_obj.save(update_fields=['nasledne'])

    context = {
        'pozice_id': pozice_id,
        'zakazka_id': zakazka_id,
        'nasledne': order_obj.nasledne,
        'target_id': f"nasledne-{pozice_id}-{zakazka_id}",
    }
    return render(request, "orders/partials/dashboard_bedny_k_navezeni_nasledne.html", context)


@login_required
@permission_required('orders.view_bedna', raise_exception=True)
def dashboard_bedny_k_navezeni_pdf_view(request):
    """PDF verze přehledu beden k navezení (WeasyPrint)."""
    groups = _get_bedny_k_navezeni_groups()
    groups_false, groups_true = _split_bedny_k_navezeni_groups_by_nasledne(groups)
    context = {
        'groups_false': groups_false,
        'groups_true': groups_true,
        'current_time': timezone.now(),
    }
    from django.template.loader import render_to_string
    from django.http import HttpResponse

    html_string = render_to_string('orders/print/bedny_k_navezeni_print.html', context)
    pdf_bytes = HTML(string=html_string).write_pdf()
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = 'inline; filename="bedny_k_navezeni.pdf"'
    return response


@login_required
@permission_required('orders.view_kamion', raise_exception=True)
def protokol_kamion_vydej_pdf_view(request, pk: int):
    """PDF certifikát SPX; i přímý odkaz znovu ověří aktuální kontroly beden."""
    kamion = get_object_or_404(Kamion, pk=pk, prijem_vydej=KamionChoice.VYDEJ)

    try:
        certificate_rows = build_spx_certificate_rows(kamion)
    except ServiceValidationError as exc:
        return HttpResponse(str(exc), status=400, content_type='text/plain; charset=utf-8')

    base_url = getattr(settings, 'WEASYPRINT_BASEURL', None)
    if not base_url:
        base_url = request.build_absolute_uri('/') if request else None

    static_url = settings.STATIC_URL
    if base_url and base_url.startswith('file:'):
        if not static_url.startswith('http://') and not static_url.startswith('https://'):
            static_url = base_url.rstrip('/') + '/'

    context = {
        "kamion": kamion,
        "certificate_rows": certificate_rows,
        "certificate_deviations": build_spx_certificate_deviations(certificate_rows),
        "certificate_weight": sum(crate.hmotnost or 0 for row in certificate_rows for crate in row['bedny']),
        "generated_at": timezone.now(),
        "issued_by": request.user.get_full_name() if request.user.is_authenticated else "",
        "pdf_static_url": static_url,
    }

    html_string = render_to_string('orders/protokol_kamion_vydej_spx.html', context)

    stylesheets = []
    css_path = finders.find('orders/css/pdf_shared.css')
    if css_path:
        stylesheets.append(CSS(filename=css_path))
    else:
        logger.warning("Nepodařilo se najít CSS 'orders/css/pdf_shared.css' pro tisk protokolu kamionu výdej.")

    pdf_bytes = HTML(string=html_string, base_url=base_url).write_pdf(stylesheets=stylesheets)

    cislo_dl = slugify((kamion.cislo_dl or '').replace('/', '-')).upper().replace('-', '_').removesuffix('_SPX')
    if not cislo_dl:
        if kamion.poradove_cislo is not None:
            cislo_dl = f'EXP_{kamion.poradove_cislo:03d}_{kamion.datum.year}'
        else:
            cislo_dl = f'KAMION_{kamion.pk}'
    filename = f'3_1_{cislo_dl}.pdf'

    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response['Content-Disposition'] = (
        f"inline; filename=\"{filename}\"; filename*=UTF-8''{filename}"
    )
    response['Content-Length'] = str(len(pdf_bytes))
    return response


@login_required
@permission_required('orders.view_kamion', raise_exception=True)
def dodaci_list_kamion_vydej_pdf_view(request, pk: int):
    """GET endpoint pro dodací list kamionu výdej."""
    kamion = get_object_or_404(Kamion, pk=pk, prijem_vydej=KamionChoice.VYDEJ)
    zakaznik_zkratka = getattr(kamion.zakaznik, 'zkratka', None)
    if not zakaznik_zkratka:
        return HttpResponse("Kamion nemá zkratku zákazníka", status=400)
    if zakaznik_zkratka == 'SPX' and request.GET.get('bez_fauf') != '1':
        missing_fauf = Bedna.objects.filter(
            zakazka__kamion_vydej=kamion,
            fauf__isnull=True,
        ).order_by('cislo_bedny')
        missing_fauf_count = missing_fauf.count()

        if missing_fauf_count:
            context = {
                **admin.site.each_context(request),
                'title': 'Dodací list SPX - chybí FAUF',
                'missing_fauf_count': missing_fauf_count,
                'missing_fauf_numbers': list(
                    missing_fauf.values_list('cislo_bedny', flat=True)[:20]
                ),
                'doplnit_fauf_url': reverse(
                    'admin:orders_bedna_changelist',
                    query={
                        'fauf': '1',
                        'zakaznik': 'SPX',
                        'zakazka__kamion_vydej__id__exact': kamion.pk,
                        'stav_bedny': StavBednyChoice.EXPEDOVANO,
                    },
                ),
                'pdf_url': reverse(
                    'dodaci_list_kamion_vydej_pdf',
                    args=[kamion.pk],
                    query={'bez_fauf': '1'},
                ),
            }
            return render(
                request,
                'orders/dodaci_list_fauf_upozorneni.html',
                context,
            )

    html_path = f"orders/dodaci_list/dodaci_list_{zakaznik_zkratka.lower()}.html"
    cislo_dl_raw = kamion.cislo_dl or f"kamion_{kamion}"
    cislo_dl = slugify(cislo_dl_raw, allow_unicode=False) or "kamion"
    filename = f"dodaci_list_{cislo_dl}.pdf"

    response = utilita_tisk_dl_a_proforma_faktury(None, request, kamion, html_path, filename)
    return response


@login_required
@permission_required('orders.view_kamion', raise_exception=True)
def proforma_kamion_vydej_pdf_view(request, pk: int):
    """Proforma v režimu zákazníka; před PDF znovu ověří účtované ceny a váhy."""
    kamion = get_object_or_404(Kamion, pk=pk, prijem_vydej=KamionChoice.VYDEJ)
    zakaznik_zkratka = getattr(kamion.zakaznik, 'zkratka', None)
    if not zakaznik_zkratka:
        return HttpResponse("Kamion nemá zkratku zákazníka", status=400)

    pricing_errors = validate_proforma_pricing(kamion)
    if pricing_errors:
        return HttpResponse(
            'Proformu nelze vytvořit:\n' + '\n'.join(pricing_errors),
            status=400, content_type='text/plain; charset=utf-8',
        )

    if kamion.zakaznik.proforma_po_bednach:
        html_path = "orders/proforma_faktura_po_bednach.html"
    else:
        html_path = "orders/proforma_faktura_po_zakazkach.html"

    cislo_dl_raw = kamion.cislo_dl or f"kamion_{kamion}"
    cislo_dl = slugify(cislo_dl_raw, allow_unicode=False) or "kamion"
    filename = f"proforma_faktura_{cislo_dl}.pdf"

    response = utilita_tisk_dl_a_proforma_faktury(None, request, kamion, html_path, filename)
    return response


def _get_latest_bedna_change_marker():
    history_model = Bedna.history.model
    return history_model.objects.order_by('-history_date', '-history_id').first()


def _build_bedna_change_poll_payload(request):
    latest = _get_latest_bedna_change_marker()
    last_change = latest.history_date if latest else None
    last_history_id = latest.history_id if latest else None
    since_raw = request.GET.get('since')
    since_id_raw = request.GET.get('since_id')
    since_value = None
    since_id = None

    if since_raw:
        try:
            normalized = since_raw.replace(' ', '+')
            since_value = datetime.fromisoformat(normalized)
            if timezone.is_naive(since_value):
                since_value = timezone.make_aware(since_value, timezone.get_current_timezone())
        except ValueError:
            since_value = None

    if since_id_raw:
        try:
            since_id = int(since_id_raw)
        except (TypeError, ValueError):
            since_id = None

    changed = False
    if last_change:
        if since_id is not None and last_history_id is not None:
            changed = last_history_id > since_id
        elif since_value:
            changed = last_change > since_value

    return {
        'changed': changed,
        'timestamp': last_change.isoformat() if last_change else None,
        'history_id': last_history_id,
    }


@permission_required('orders.view_bedna', raise_exception=True)
def bedna_changes_poll_view(request):
    return JsonResponse(_build_bedna_change_poll_payload(request))


class BednyListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    """
    Zobrazuje seznam beden.

    Template:
    - `bedny_list.html`

    Kontext:
    - Seznam beden a možnosti filtrování.
    """
    permission_required = 'orders.view_bedna'
    model = Bedna
    template_name = 'orders/bedny_list.html'
    ordering = ['id']

    def get_context_data(self, **kwargs):
        """
        Přidává další data do kontextu pro zobrazení v šabloně.

        Vrací:
        - Kontext obsahující filtry a řazení.
        """
        context = super().get_context_data(**kwargs)

        table_columns = [
            {"field": "cislo_bedny", "label": "Č. bedny"},
            {"field": "stav_bedny", "label": "Stav"},
            {"field": "zakazka__prumer", "label": "Ø"},
            {"field": "zakazka__delka", "label": "Délka"},
            {"field": "fake_skupina_TZ_ann", "label": "TZ"},
        ]
        table_rows = []
        previous_zakazka_id = None
        for row_index, bedna in enumerate(context['object_list']):
            current_zakazka_id = bedna.zakazka_id
            priorita_color = 'red' if bedna.zakazka and bedna.zakazka.priorita == 'P1' else 'orange' if bedna.zakazka and bedna.zakazka.priorita == 'P2' else 'black'
            table_rows.append({
                "cislo_bedny": format_cislo_bedny(bedna),
                "stav_bedny": bedna.get_stav_bedny_display(),
                "zakazka__prumer": bedna.zakazka.prumer if bedna.zakazka else "",
                "zakazka__delka": int(bedna.zakazka.delka) if bedna.zakazka and bedna.zakazka.delka else "",
                "fake_skupina_TZ_ann": format_skupina_TZ(getattr(bedna, 'fake_skupina_TZ_ann', bedna.fake_skupina_TZ)),
                "priorita_color": priorita_color,
                "starts_new_zakazka_group": row_index > 0 and current_zakazka_id != previous_zakazka_id,
            })
            previous_zakazka_id = current_zakazka_id

        stav_choices = [("SK", "SKLADEM")] + list(StavBednyChoice.choices) + [("RO", "Rozpracováno"), ("PE", "Po exspiraci")]
        zakaznik_choices = [("", "VŠE")] + [(zakaznik.zkratka, zakaznik.zkraceny_nazev) for zakaznik in Zakaznik.objects.all()]
        zakazka_priorita_choices = [("", "VŠE"), ("P1_P2", "P1 & P2")] + list(PrioritaChoice.choices)
        fake_skupina_TZ_choices = [("", "VŠE")] + [
            (str(skupina), str(skupina))
            for skupina in self._get_available_fake_skupiny_TZ()
        ]
        pozastaveno_choices = [("False", "Ne"), ("True", "Ano")]
        available_delky = self._get_available_delky()
        delka_choices = [("", "VŠE")] + [
            (str(delka), self._format_delka_choice_label(delka))
            for delka in available_delky
        ]
        delka_filter = self._get_effective_delka_filter()
        latest_bedna_change = _get_latest_bedna_change_marker()
        bedna_last_change = latest_bedna_change.history_date if latest_bedna_change else None
        bedna_last_change_id = latest_bedna_change.history_id if latest_bedna_change else None

        context.update({
            'db_table': 'bedny',
            'sort': self.request.GET.get('sort') or '',
            'order': self.request.GET.get('order') or '',
            'query': self.request.GET.get('query', ''),
            'stav_filter': self.request.GET.get('stav_filter', 'SK'),
            'stav_choices': stav_choices,
            'zakaznik_filter': self.request.GET.get('zakaznik_filter', ''),
            'zakaznik_choices': zakaznik_choices,
            'zakazka_priorita_filter': self.request.GET.get('zakazka_priorita_filter', ''),
            'zakazka_priorita_choices': zakazka_priorita_choices,
            'fake_skupina_TZ_filter': self.request.GET.get('fake_skupina_TZ_filter', ''),
            'fake_skupina_TZ_choices': fake_skupina_TZ_choices,
            'pozastaveno_filter': self.request.GET.get('pozastaveno_filter', 'False'),
            'pozastaveno_choices': pozastaveno_choices,
            'delka_filter': delka_filter,
            'delka_choices': delka_choices,
            'table_columns': table_columns,
            'table_rows': table_rows,
            'bedna_poll_url': reverse('bedny_changes_poll'),
            'bedna_last_change': bedna_last_change.isoformat() if bedna_last_change else '',
            'bedna_last_change_id': bedna_last_change_id if bedna_last_change_id else '',
            'bedna_poll_interval': 30000,
        })
        return context
    
    def _get_base_queryset(self):
        return Bedna.objects.select_related(
            'zakazka',
            'zakazka__kamion_prijem',
            'zakazka__kamion_prijem__zakaznik',
            'zakazka__predpis',
            'zakazka__typ_hlavy',
        ).annotate(fake_skupina_TZ_ann=build_fake_skupina_TZ_annotation())

    def _apply_filters(self, queryset, include_delka_filter=True, include_fake_skupina_TZ_filter=True):
        query = self.request.GET.get('query', '')
        stav_filter = self.request.GET.get('stav_filter','SK')      
        zakaznik_filter = self.request.GET.get('zakaznik_filter', '')
        zakazka_priorita_filter = self.request.GET.get('zakazka_priorita_filter', '')
        fake_skupina_TZ_filter = self.request.GET.get('fake_skupina_TZ_filter', '')
        pozastaveno_filter = self.request.GET.get('pozastaveno_filter', 'False')
        delka_filter = self._get_effective_delka_filter() if include_delka_filter else ''

        if stav_filter == 'SK' or not stav_filter:
            queryset = queryset.filter(stav_bedny__in=STAV_BEDNY_SKLADEM)
        elif stav_filter == 'RO':
            queryset = queryset.filter(stav_bedny__in=STAV_BEDNY_ROZPRACOVANOST)
        elif stav_filter == 'PE':
            expiration_date = timezone.localdate() - timedelta(days=28)
            queryset = queryset.exclude(stav_bedny=StavBednyChoice.EXPEDOVANO).filter(zakazka__kamion_prijem__datum__lt=expiration_date)            
        else:
            queryset = queryset.filter(stav_bedny=stav_filter)

        if zakaznik_filter:
            queryset = queryset.filter(zakazka__kamion_prijem__zakaznik__zkratka=zakaznik_filter)

        if zakazka_priorita_filter == "P1_P2":
            queryset = queryset.filter(zakazka__priorita__in=[PrioritaChoice.VYSOKA, PrioritaChoice.STREDNI])
        elif zakazka_priorita_filter:
            queryset = queryset.filter(zakazka__priorita=zakazka_priorita_filter)

        if include_fake_skupina_TZ_filter and fake_skupina_TZ_filter:
            try:
                fake_skupina_TZ_filter = int(fake_skupina_TZ_filter)
            except (TypeError, ValueError):
                fake_skupina_TZ_filter = None
            if fake_skupina_TZ_filter is not None:
                queryset = queryset.filter(fake_skupina_TZ_ann=fake_skupina_TZ_filter)

        if pozastaveno_filter == 'True':
            queryset = queryset.filter(pozastaveno=True)
        else:
            queryset = queryset.filter(pozastaveno=False)

        if query:
            queryset = queryset.filter(cislo_bedny__icontains=query)

        if include_delka_filter and delka_filter:
            queryset = queryset.filter(zakazka__delka=delka_filter)

        return queryset

    def _get_available_delky(self):
        if not hasattr(self, '_available_delky_cache'):
            self._available_delky_cache = list(
                self._apply_filters(self._get_base_queryset(), include_delka_filter=False)
                .exclude(zakazka__delka__isnull=True)
                .order_by('zakazka__delka')
                .values_list('zakazka__delka', flat=True)
                .distinct()
            )
        return self._available_delky_cache

    def _get_effective_delka_filter(self):
        delka_filter = self.request.GET.get('delka_filter', '')
        if not delka_filter:
            return ''

        try:
            selected_delka = Decimal(str(delka_filter))
        except (InvalidOperation, TypeError, ValueError):
            return ''

        for available_delka in self._get_available_delky():
            if selected_delka == Decimal(str(available_delka)):
                return str(available_delka)
        return ''

    def _get_available_fake_skupiny_TZ(self):
        return (
            self._get_base_queryset()
            .exclude(stav_bedny=StavBednyChoice.EXPEDOVANO)
            .filter(pozastaveno=False)
            .exclude(fake_skupina_TZ_ann__isnull=True)
            .order_by('fake_skupina_TZ_ann')
            .values_list('fake_skupina_TZ_ann', flat=True)
            .distinct()
        )

    def _format_delka_choice_label(self, delka):
        if delka == delka.to_integral_value():
            return str(int(delka))
        return str(delka).rstrip('0').rstrip('.').replace('.', ',')

    def get_queryset(self):
        """
        Získává seznam beden na základě vyhledávání a filtrování.

        Vrací:
        - queryset: Filtrovaný a seřazený seznam beden.
        """
        queryset = self._apply_filters(self._get_base_queryset())
        sort = self.request.GET.get('sort') or 'id'
        order = self.request.GET.get('order') or 'up'

        if order == 'down':
            sort = f"-{sort}"
         
        queryset = queryset.order_by(sort, 'id')  # Přidání 'id' jako sekundárního řazení pro stabilitu

        return queryset
    
    def render_to_response(self, context, **response_kwargs):
        if self.request.headers.get('Hx-Request') == 'true':
            return render(self.request, "orders/partials/bedny_list_content.html", context)
        else:
            return super().render_to_response(context, **response_kwargs)
