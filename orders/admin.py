from django.contrib import admin, messages
from django.contrib.auth.models import Permission
from django.db import models, transaction
from django.db.models import Case, When, Value, IntegerField, Prefetch, Exists, OuterRef, Q, F, Subquery
from django.forms import TextInput, RadioSelect, modelformset_factory
from django.forms.models import BaseInlineFormSet
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _
from django.utils.html import format_html
from django.contrib.admin.views.main import ChangeList
from django.contrib.admin.widgets import RelatedFieldWidgetWrapper
from django.urls import path, reverse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.html import format_html, format_html_join
from django.template.loader import render_to_string
from django.db.models import Count, Max
from django.core.exceptions import ValidationError, ObjectDoesNotExist, PermissionDenied
from django.db.models.deletion import ProtectedError
from django.http import JsonResponse, HttpResponseRedirect
from django.utils import timezone
from django.utils.formats import number_format
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from datetime import datetime
from functools import partial

from simple_history.admin import SimpleHistoryAdmin
from simple_history.template_utils import HistoricalRecordContextHelper
from decimal import Decimal, ROUND_HALF_UP, ROUND_DOWN
from django.core.files.storage import default_storage
import uuid
import pandas as pd
import re
from django import forms
from django.contrib.admin.helpers import ActionForm
from django.contrib.admin.actions import delete_selected as admin_delete_selected
from django_user_agents.utils import get_user_agent

from .import_strategies import BaseImportStrategy, EURImportStrategy, SPXImportStrategy

from .models import (
    Zakaznik, Kamion, Zakazka, Bedna, Predpis, Odberatel, TypHlavy, Cena, Pozice, Pletivo, PoziceZakazkaOrder, Rozpracovanost,
    Zarizeni, Sarze, SarzeKrok, SarzeKrokBedna, Notification, PriorityNotificationRecipient,
    KontrolaBedny, MereniBedny, ZaznamNeshody, OdeslaniDoZinkovny, TypZinkovani, CenaZinkovani,
)
from .services.evidence_neshod_service import snapshot_zkousky_pro_zobrazeni
from .services.exceptions import ServiceValidationError
from .services.kontrolori_prehled_service import RUCNI_ZKONTROLOVANO_REASON
from .services.objednavka_zinkovny_service import overit_objednavku_zinkovny, tisk_objednavky_zinkovny
from .services.zinkovani_service import odebrat_bedny_z_odeslani_do_zinkovny, opravitelna_odeslani_do_zinkovny, tisk_dl_zinkovny
from .actions import (
    expedice_zakazek_action, import_kamionu_action, import_chemickych_mereni_action, tisk_karet_beden_action, tisk_karet_beden_zakazek_action,
    tisk_karet_beden_kamionu_action, tisk_karet_bedny_a_kontroly_kamionu_action, tisk_dodaciho_listu_kamionu_action, vratit_zakazky_z_expedice_action, expedice_zakazek_kamion_action,
    tisk_karet_kontroly_kvality_action, tisk_karet_kontroly_kvality_zakazek_action, tisk_karet_kontroly_kvality_kamionu_action,
    tisk_vyplnenych_karet_kontroly_kvality_action, tisk_vyplnenych_karet_kontroly_kvality_zakazek_action,
    tisk_vyplnenych_karet_kontroly_kvality_kamionu_vydej_action,
    tisk_karet_bedny_a_kontroly_action, tisk_protokolu_kamionu_vydej_action, tisk_proforma_faktury_kamionu_action,
    tisk_vazniho_seznamu_kamionu_action,
    export_omega_action,
    oznacit_k_navezeni_action, vratit_bedny_ze_stavu_k_navezeni_do_stavu_prijato_action, oznacit_navezeno_action,
    oznacit_prijato_navezeno_action, vratit_bedny_z_rozpracovanosti_do_stavu_prijato_action, vratit_bedny_ze_stavu_navezeno_do_stavu_prijato_action,
    oznacit_do_zpracovani_action, oznacit_zakaleno_action, oznacit_k_expedici_action, oznacit_rovna_action,
    oznacit_kriva_action, oznacit_kouleni_action, oznacit_rovna_se_action, oznacit_vyrovnana_action, oznacit_cista_action, oznacit_spinava_action,
    oznacit_otryskana_action, odeslat_na_zinkovani_action, export_na_zinkovani_action, oznacit_k_zinkovani_action, oznacit_po_zinkovani_action,
    pridat_bedny_k_odeslani_do_zinkovny_action,
    oznacit_uvolneno_action, prijmout_kamion_action, prijmout_zakazku_action, prijmout_bedny_action,
    export_bedny_to_csv_customer_action, export_bedny_dl_action, tisk_rozpracovanost_action, tisk_prehledu_zakazek_kamionu_action, expedice_beden_action,
    expedice_beden_kamion_action, uvolnit_pozastavene_bedny_action, oznacit_nefakturovat_action,
    prevest_na_atypicky_prubeh_action,
    oznacit_sarze_jako_zaplanovane_action, vytvorit_dalsi_krok_sarze_action, vytvorit_novy_krok_z_kroku_sarze_action,
    tisk_pruvodky_vruty_sarze_action, tisk_karty_kontroly_prohybu_kamionu_action,
    export_chemie_beden_action,
)
from .filters import (
    SklademZakazkaFilter, StavBednyFilter, KompletZakazkaFilter, AktivniPredpisFilter, SkupinaFilter, ZakaznikBednyFilter,
    ZakaznikZakazkyFilter, ZakaznikKamionuFilter, PrijemVydejFilter, TryskaniFilter, RovnaniFilter, PrioritaBednyFilter, PrioritaZakazkyFilter,
    OberflacheFilter, TypHlavyBednyFilter, TypHlavyZakazkyFilter, CelozavitBednyFilter, CelozavitZakazkyFilter, DelkaFilter, PozastavenoFilter,
    OdberatelFilter, OdberatelBednyFilter, AktivniNotifikaceBednyFilter, ZakaznikPredpisFilter, ZinkovaniFilter, UvolneniBednyFilter, AtypickyPrubehFilter,
    StavSarzeFilter, TypSarzeFilter, ZarizeniSarzeKrokFilter, TypZarizeniSarzeKrokFilter, KonecSarzeKrokFilter, StavSarzeKrokFilter,
    ZarizeniSarzeBednaFilter, TypZarizeniSarzeBednaFilter, KonecSarzeBednaFilter, StavSarzeBednaFilter,
    SkupinaSarzeBednaFilter,
    FakturovatFilter,
    SkupinaDiluZaznamuNeshodyFilter, ZakaznikZaznamuNeshodyFilter,
    DuvodZaznamuNeshodyFilter, DatumZaznamuNeshodyFilter,
)
from .forms import (
    ZakaznikAdminForm,
    MereniHodnotaInput,
    BednaAdminForm,
    BednaChangeListForm,
    CenaZinkovaniForm,
    CenaZinkovaniInlineFormSet,
    ObjednavkaZinkovnyForm,
    ImportZakazekForm,
    ZakazkaInlineForm,
    ZakazkaAdminForm,
    ZakazkaMeasurementForm,
)
from .choices import (
    StavBednyChoice, StavSarzeChoice, RovnaniChoice, TryskaniChoice, ZinkovaniChoice, PrioritaChoice, KamionChoice, PrijemVydejChoice, SklademZakazkyChoice,
    TypZkouskyChoice, UvolneniKontrolyChoice,
    BARVA_SKUPINY_TZ, STAV_BEDNY_ROZPRACOVANOST, STAV_BEDNY_SKLADEM, STAV_BEDNY_PRO_NAVEZENI,
    STAV_BEDNY_KONTROLA_ZMENY_PRIORITY,
)
from .utils import (
    utilita_validate_excel_upload, build_postup_vyroby_cases, truncate_with_title, parse_sarze_search_term,
    format_decimal_csv, format_cislo_bedny, format_skupina_TZ, build_fake_skupina_TZ_annotation,
    pohyb_bedny_v_sarzich, rozlozeni_rostu_pri_nakladani,
)
from .services.mereni_bedny_service import pozadavek_zkousky, rozsah_mereni_zakaznika

import logging
logger = logging.getLogger('orders')

CHEMIE_VIEW_PARAM = 'chemie'
CHEMIE_VIEW_PERMISSION = 'orders.filter_chemistry_bedna'
FAUF_VIEW_PARAM = 'fauf'
FAUF_EDITABLE_FIELDS = ('fauf', 'behalter_nr')


class ChoiceLabelsHistoricalRecordContextHelper(HistoricalRecordContextHelper):
    """V historii zobrazuje popisky ``choices`` místo databázových hodnot."""

    def prepare_delta_change_value(self, change, value):
        display_value = super().prepare_delta_change_value(change, value)
        field = self.model._meta.get_field(change.field)
        if field.choices:
            return dict(field.flatchoices).get(display_value, display_value)
        return display_value


class HistoryViewOnlyAdmin(SimpleHistoryAdmin):
    """Běžné úpravy povolené, historické verze pouze k prohlížení."""

    def has_change_history_permission(self, request, obj=None):
        return False

    def history_form_view(self, request, object_id, version_id, extra_context=None):
        if request.method == 'POST':
            raise PermissionDenied
        return super().history_form_view(request, object_id, version_id, extra_context)

    def get_historical_record_context_helper(self, request, historical_record):
        return ChoiceLabelsHistoricalRecordContextHelper(self.model, historical_record)


class BednaChangeList(ChangeList):
    """ChangeList, který nepovažuje parametr chemického pohledu za databázový lookup."""

    def get_filters_params(self, params=None):
        lookup_params = super().get_filters_params(params)
        lookup_params.pop(CHEMIE_VIEW_PARAM, None)
        lookup_params.pop(FAUF_VIEW_PARAM, None)
        return lookup_params


def _stav_bedny_pro_navezeni_values():
    return [
        state.value if hasattr(state, 'value') else state
        for state in STAV_BEDNY_PRO_NAVEZENI
    ]


class SarzeKrokBednaInlineFormSet(BaseInlineFormSet):
    """
    Formset pro validaci beden v krocích šarže.
    Validace zajišťuje:
    - že uživatel začal vyplňovat první bednu kroku šarže,
    - že všechny vybrané bedny jsou ve stavu povoleném pro navezení,
    - že součet procent z patra nepřekročí 100%.
    """
    def clean(self):
        super().clean()

        any_step_entered = False

        for form in self.forms:
            if not hasattr(form, 'cleaned_data'):
                continue
            if form.cleaned_data.get('DELETE'):
                continue
            if not form.cleaned_data:
                continue

            # Django samo ohlídá povinná pole. Tady hlídáme jen to,
            # že uživatel vůbec začal vyplňovat první bednu kroku šarže.
            has_any_user_value = any(
                form.cleaned_data.get(name)
                for name in ('bedna', 'popis_mimo_db')
            )
            if not has_any_user_value:
                continue

            any_step_entered = True
            break

        if not any_step_entered:
            raise ValidationError(
                _(
                    'Krok šarže nebyl uložen. Vyplňte v inline alespoň jeden řádek s bednou nebo popisem mimo DB.'
                )
            )

        allowed_states = {
            state.value if hasattr(state, 'value') else state
            for state in STAV_BEDNY_PRO_NAVEZENI
        }
        invalid_bedna_numbers = []
        paused_bedna_numbers = []

        for form in self.forms:
            if not hasattr(form, 'cleaned_data'):
                continue
            if form.cleaned_data.get('DELETE'):
                continue

            bedna = form.cleaned_data.get('bedna')
            if not bedna:
                continue

            if bedna.stav_bedny not in allowed_states:
                invalid_bedna_numbers.append(str(bedna.cislo_bedny))
            if bedna.pozastaveno:
                paused_bedna_numbers.append(str(bedna.cislo_bedny))

        if invalid_bedna_numbers:
            raise ValidationError(
                _(
                    f"Některé vybrané bedny nejsou ve stavu povoleném pro navezení: {', '.join(invalid_bedna_numbers)}."
                )
            )
        if paused_bedna_numbers:
            raise ValidationError(
                _(
                    f"Některé vybrané bedny jsou pozastavené a nelze je vložit do šarže: {', '.join(paused_bedna_numbers)}."
                )
            )

        if not self.instance or not self.instance.pk:
            return

        submitted_existing_ids = set()
        for form in self.forms:
            if not hasattr(form, 'cleaned_data'):
                continue
            instance_pk = getattr(form.instance, 'pk', None)
            if instance_pk:
                submitted_existing_ids.add(instance_pk)

        totals_by_patro = {}
        existing_rows = (
            SarzeKrokBedna.objects
            .filter(krok=self.instance)
            .exclude(pk__in=submitted_existing_ids)
            .values_list('patro', 'procent_z_patra')
        )
        for patro, procent in existing_rows:
            totals_by_patro[patro] = totals_by_patro.get(patro, 0) + (procent or 0)

        for form in self.forms:
            if not hasattr(form, 'cleaned_data'):
                continue
            if form.cleaned_data.get('DELETE'):
                continue

            patro = form.cleaned_data.get('patro')
            if patro is None:
                continue

            procent = form.cleaned_data.get('procent_z_patra') or 0
            totals_by_patro[patro] = totals_by_patro.get(patro, 0) + procent

        overflow_patra = [str(patro) for patro, total in totals_by_patro.items() if total > 100]
        if overflow_patra:
            raise ValidationError(
                _(
                    f"Součet procent v rámci jednoho patra nesmí překročit 100 %. "
                    f"Překročeno pro patra: {', '.join(sorted(overflow_patra, key=int))}."
                )
            )


class SarzeKrokBednaInline(admin.TabularInline):
    """Inline pro správu beden v kroku šarže."""
    model = SarzeKrokBedna
    formset = SarzeKrokBednaInlineFormSet
    autocomplete_fields = ('bedna',)
    fields = (
        'bedna', 'patro', 'procent_z_patra', 'popis_mimo_db', 'zakaznik_mimo_db', 'zakazka_mimo_db', 'cislo_bedny_mimo_db',
    )
    extra = 5 

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'bedna':
            kwargs['queryset'] = (
                Bedna.objects
                .filter(stav_bedny__in=_stav_bedny_pro_navezeni_values(), pozastaveno=False)
                .select_related('zakazka', 'zakazka__kamion_prijem', 'zakazka__kamion_prijem__zakaznik')
                .order_by('-cislo_bedny')
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """
        Přizpůsobení widgetů pro pole v administraci.
        """
        if db_field.name == 'procent_z_patra':
            formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
            formfield.widget.attrs.update({
                'min': 0,
                'max': 100,
                'step': 1,
            })
            return formfield

        if isinstance(db_field, models.ForeignKey):
            # Zruší zobrazení ikon pro ForeignKey pole v administraci, nepřidá RelatedFieldWidgetWrapper.
            formfield = self.formfield_for_foreignkey(db_field, request, **kwargs)
            # DŮLEŽITÉ: znovu obalit widget
            rel = db_field.remote_field
            formfield.widget = RelatedFieldWidgetWrapper(
                formfield.widget,
                rel,
                self.admin_site,
                can_add_related=False,
                can_change_related=False,
                can_delete_related=False,
                can_view_related=False,
            )
            return formfield

        return super().formfield_for_dbfield(db_field, request, **kwargs)


class SarzeKrokInlineFormSet(BaseInlineFormSet):
    """Formset pro validaci kroků šarže."""
    def clean(self):
        super().clean()

        # Při vytvoření nové šarže musí být inline prvního kroku vyplněn.
        if self.instance and self.instance.pk:
            return

        any_step_entered = False

        for form in self.forms:
            if not hasattr(form, 'cleaned_data'):
                continue
            if form.cleaned_data.get('DELETE'):
                continue

            if not form.cleaned_data:
                continue

            # Django samo ohlídá povinná pole. Tady hlídáme jen to,
            # že uživatel vůbec začal vyplňovat první krok šarže.
            has_any_user_value = any(
                form.cleaned_data.get(name)
                for name in (
                    'datum', 'zarizeni', 'zacatek', 'datum_konce', 'konec',
                    'operator', 'program', 'alarm', 'poznamka',
                )
            )
            if not has_any_user_value:
                continue

            any_step_entered = True
            break

        if not any_step_entered:
            raise ValidationError(
                _(
                    'Šarže nebyla uložena. Vyplňte v inline prvního kroku povinná pole: '
                    'Datum, Pracoviště, Začátek a Operátor.'
                )
            )


class SarzeKrokInline(admin.TabularInline):
    """Inline pro správu kroků šarže."""
    model = SarzeKrok
    formset = SarzeKrokInlineFormSet
    fields = (
        'poradi', 'datum', 'zarizeni', 'zacatek', 'datum_konce', 'konec',
        'operator', 'program', 'alarm', 'poznamka',
    )
    readonly_fields = ('poradi',)
    autocomplete_fields = ('zarizeni',)
    extra = 0
    show_change_link = True    
    validate_min = True
    formfield_overrides = {
        models.TimeField: {'widget': forms.TimeInput(format='%H:%M', attrs={'size': '5'})},
        models.CharField: {'widget': TextInput(attrs={'size': '20'})},
        models.DecimalField: {
            'widget': TextInput(attrs={'size': '5'}),
            'localize': True
        },
        models.IntegerField: {'widget': TextInput(attrs={'size': '5'})},
    }

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """
        Přizpůsobení widgetů pro pole v administraci.
        """
        if isinstance(db_field, models.ForeignKey):
            # Zruší zobrazení ikon pro ForeignKey pole v administraci, nepřidá RelatedFieldWidgetWrapper.
            formfield = self.formfield_for_foreignkey(db_field, request, **kwargs)
            # Zúžení šířky pro všechna FK pole (včetně autocomplete) v tomto inline.
            style = formfield.widget.attrs.get('style', '').strip()
            width_style = 'width: 12em;'
            formfield.widget.attrs['style'] = f'{style} {width_style}'.strip()
            # DŮLEŽITÉ: znovu obalit widget
            rel = db_field.remote_field
            formfield.widget = RelatedFieldWidgetWrapper(
                formfield.widget,
                rel,
                self.admin_site,
                can_add_related=False,
                can_change_related=False,
                can_delete_related=False,
                can_view_related=False,
            )
            return formfield

        return super().formfield_for_dbfield(db_field, request, **kwargs)    

    def get_fields(self, request, obj=None):
        if obj is None:
            return (
                'datum', 'zarizeni', 'zacatek', 'datum_konce', 'konec',
                'operator', 'program', 'alarm', 'poznamka',
            )
        return self.fields

    def get_extra(self, request, obj=None, **kwargs):
        if obj is None:
            return 1
        return 0

    def get_min_num(self, request, obj=None, **kwargs):
        if obj is None:
            return 1
        return 0

    def get_max_num(self, request, obj=None, **kwargs):
        if obj is None:
            return 1
        return super().get_max_num(request, obj, **kwargs)


@admin.register(Zarizeni)
class ZarizeniAdmin(HistoryViewOnlyAdmin):
    list_display = ('kod_zarizeni', 'nazev_zarizeni', 'zkraceny_nazev_zarizeni', 'umisteni', 'typ_zarizeni')
    search_fields = ('kod_zarizeni', 'nazev_zarizeni',)
    ordering = ('kod_zarizeni',)

    history_list_display = ["kod_zarizeni", "nazev_zarizeni", "zkraceny_nazev_zarizeni", "umisteni", "typ_zarizeni",]
    history_search_fields = ["kod_zarizeni", "nazev_zarizeni", "zkraceny_nazev_zarizeni"]
    history_list_filter = ["umisteni", "typ_zarizeni"]
    history_list_per_page = 20


class HistoryPollingAdminMixin:
    """Společný polling změn modelu podle django-simple-history."""

    poll_interval_ms = 30000
    poll_url_name = None

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                'changes/poll/',
                self.admin_site.admin_view(self.poll_changes_view),
                name=self.poll_url_name,
            ),
        ]
        return custom_urls + urls

    def _get_latest_change_marker(self):
        history_model = self.model.history.model
        return history_model.objects.order_by('-history_date', '-history_id').first()

    def poll_changes_view(self, request):
        latest = self._get_latest_change_marker()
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

        return JsonResponse({
            'changed': changed,
            'timestamp': last_change.isoformat() if last_change else None,
            'history_id': last_history_id,
        })

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        latest = self._get_latest_change_marker()
        last_change = latest.history_date if latest else None
        last_history_id = latest.history_id if latest else None
        extra_context.update({
            'model_poll_url': reverse(f'admin:{self.poll_url_name}'),
            'model_last_change': last_change.isoformat() if last_change else '',
            'model_last_change_id': last_history_id if last_history_id else '',
            'model_poll_interval': self.poll_interval_ms,
        })
        return super().changelist_view(request, extra_context)


@admin.register(Sarze)
class SarzeAdmin(HistoryPollingAdminMixin, HistoryViewOnlyAdmin):
    change_list_template = 'admin/orders/sarze/change_list.html'
    poll_url_name = 'orders_sarze_poll'
    fields = ('cislo_sarze', 'datum_zalozeni', 'cislo_pripravku', 'cislo_pracoviste', 'stav_sarze', 'popousteni', 'poznamka',)
    list_display = ('get_cislo_sarze', 'stav_sarze', 'get_typ_sarze', 'get_datum_zalozeni', 'get_cislo_pripravku', 'popousteni', 'get_poznamka', 'get_pocet_kroku',)
    list_editable = ('stav_sarze',)
    list_filter = (StavSarzeFilter, TypSarzeFilter)
    search_fields = ('cislo_sarze',)
    readonly_fields = ('cislo_sarze', 'get_rozlozeni_rostu_pri_nakladani')
    date_hierarchy = 'datum_zalozeni'
    ordering = ('-cislo_sarze',)
    inlines = [SarzeKrokInline]
    actions = (oznacit_sarze_jako_zaplanovane_action, tisk_pruvodky_vruty_sarze_action,)

    history_list_display = [
        "cislo_sarze", "datum_zalozeni", "cislo_pripravku", "cislo_pracoviste", "stav_sarze", "popousteni", "poznamka",
    ]
    history_search_fields = ["cislo_sarze", "poznamka"]
    history_list_filter = ["stav_sarze", "datum_zalozeni"]
    history_list_per_page = 20

    class Media:
        css = {'all': ('orders/css/rack_preview.css',)}
        js = (
            'orders/js/admin_actions_target_blank.js',
            'orders/js/changelist_dirty_guard.js',
        )

    def changelist_view(self, request, extra_context=None):
        """
        Uložení inline editace: hodnoty polí, kterých se uživatel nedotkl,
        se před validací nahradí aktuálními hodnotami z DB. Tím stará karta
        nepřepíše změny provedené mezitím jiným uživatelem.
        """
        if request.method == 'POST' and 'form-TOTAL_FORMS' in request.POST and '_save' in request.POST:
            FormSet = self.get_changelist_formset(request)
            form_prefix = FormSet.get_default_prefix() if hasattr(FormSet, 'get_default_prefix') else 'form'
            modified_queryset = self._get_list_editable_queryset(request, form_prefix)
            touched_enabled = request.POST.get('_touched_enabled') == '1'
            touched_field_names = set(request.POST.getlist('_touched_field'))
            formset_data = request.POST

            if touched_enabled:
                editable_fields = tuple(self.list_editable or ())
                formset_for_initials = FormSet(queryset=modified_queryset)
                normalized_data = request.POST.copy()
                for form in getattr(formset_for_initials, 'forms', []):
                    for field_name in editable_fields:
                        field_key = f'{form.prefix}-{field_name}'
                        if field_key in touched_field_names or field_key not in normalized_data:
                            continue
                        initial_value = form.initial.get(field_name)
                        prepared_value = form.fields[field_name].prepare_value(initial_value)
                        normalized_data[field_key] = '' if prepared_value is None else str(prepared_value)
                formset_data = normalized_data

            formset = FormSet(formset_data, request.FILES, queryset=modified_queryset)
            if formset.is_valid():
                with transaction.atomic():
                    for form in getattr(formset, 'forms', []):
                        if not form.has_changed():
                            continue
                        changed = list(form.changed_data)
                        if touched_enabled:
                            changed = [
                                field_name for field_name in changed
                                if f'{form.prefix}-{field_name}' in touched_field_names
                            ]
                        if not changed:
                            continue
                        try:
                            obj = self.model.objects.select_for_update().get(pk=form.instance.pk)
                        except self.model.DoesNotExist:
                            continue
                        for field_name in changed:
                            setattr(obj, field_name, form.cleaned_data.get(field_name))
                        obj.save()

                self.message_user(request, 'Uloženy změny')
                return HttpResponseRedirect(request.get_full_path())

        return super().changelist_view(request, extra_context)

    @admin.display(description='Přípravek', ordering='cislo_pripravku')
    def get_cislo_pripravku(self, obj):
        return obj.cislo_pripravku if obj.cislo_pripravku else '-'

    @admin.display(description='Šarže', ordering='cislo_sarze')
    def get_cislo_sarze(self, obj):
        return obj

    @admin.display(description='Poznámka', ordering='poznamka')
    def get_poznamka(self, obj):
        return truncate_with_title(obj.poznamka, 25)

    @admin.display(description='Kroků')
    def get_pocet_kroku(self, obj):
        return obj.kroky.count()

    @admin.display(description='Datum', ordering='datum_zalozeni')
    def get_datum_zalozeni(self, obj):
        return obj.datum_zalozeni.strftime('%d.%m.%Y') if obj.datum_zalozeni else '-'

    @admin.display(description='Typ šarže')
    def get_typ_sarze(self, obj):
        return obj.typ_sarze

    def get_actions(self, request):
        actions = super().get_actions(request)
        stav_sarze_filter = request.GET.get('stav_sarze')
        if stav_sarze_filter not in (None, StavSarzeChoice.VYTVORENA):
            actions.pop('oznacit_sarze_jako_zaplanovane_action', None)
        return actions

    def get_action_choices(self, request, default_choices=models.BLANK_CHOICE_DASH):
        """
        Seskupení akcí šarží do optgroup.
        Ostatní akce (např. delete_selected) spadnou do 'Ostatní'.
        """
        actions = self.get_actions(request)
        if not actions:
            return default_choices

        group_map = {
            'oznacit_sarze_jako_zaplanovane_action': 'Stav šarže',
            'tisk_pruvodky_vruty_sarze_action': 'Tisk průvodek',
        }
        order = ['Stav šarže', 'Tisk průvodek']
        grouped = {group: [] for group in order}

        for name, (_func, _action_name, desc) in actions.items():
            group = group_map.get(name, 'Ostatní')
            text = str(desc) if desc is not None else ''
            if '%(verbose_name' in text:
                try:
                    text = text % {
                        'verbose_name': self.model._meta.verbose_name,
                        'verbose_name_plural': self.model._meta.verbose_name_plural,
                    }
                except Exception:
                    logger.warning("Nepodařilo se naformátovat popis admin akce v SarzeAdmin.get_action_choices.", exc_info=True)
                    pass
            grouped.setdefault(group, []).append((name, text))

        choices = [default_choices[0]]
        for group in order + [group for group in grouped.keys() if group not in order]:
            options = grouped.get(group)
            if options:
                choices.append((group, options))
        return choices

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        if obj is None and 'datum_zalozeni' in fields:
            fields.remove('datum_zalozeni')
        return fields

    def get_fieldsets(self, request, obj=None):
        fieldsets = [('Základní údaje', {'fields': self.get_fields(request, obj)})]
        if obj and obj.pk:
            fieldsets.append(('Rozložení roštu při nakládání', {
                'fields': ('get_rozlozeni_rostu_pri_nakladani',),
                'classes': ('sarze-admin-nakladani',),
            }))
        return fieldsets

    @admin.display(description='Rozložení roštu při nakládání')
    def get_rozlozeni_rostu_pri_nakladani(self, obj):
        if not obj or not obj.pk:
            return '-'
        return mark_safe(render_to_string(
            'admin/orders/sarze/_nakladani_rost.html',
            {'nakladani_patra': rozlozeni_rostu_pri_nakladani(obj)},
        ))

    def get_queryset(self, request):
        return Sarze.with_typ_sarze(super().get_queryset(request))

    def save_model(self, request, obj, form, change):
        if not change and not obj.datum_zalozeni:
            obj.datum_zalozeni = timezone.localdate()
        super().save_model(request, obj, form, change)

    def get_search_results(self, request, queryset, search_term):
        queryset, use_distinct = super().get_search_results(request, queryset, search_term)

        parsed_cislo_sarze = parse_sarze_search_term(search_term)
        if parsed_cislo_sarze is not None:
            queryset = queryset | self.model.objects.filter(cislo_sarze=parsed_cislo_sarze)

        return queryset, use_distinct

    def response_add(self, request, obj, post_url_continue=None):
        if '_save_to_sarzekrokbedna' in request.POST:
            prvni_krok = obj.kroky.order_by('poradi', 'id').first()
            if prvni_krok:
                return HttpResponseRedirect(reverse('admin:orders_sarzekrok_change', args=[prvni_krok.pk]))

            self.message_user(
                request,
                'Šarže byla uložena, ale nepodařilo se najít vytvořený krok šarže.',
                level=messages.WARNING,
            )
            return HttpResponseRedirect(reverse('admin:orders_sarze_change', args=[obj.pk]))

        return super().response_add(request, obj, post_url_continue)

@admin.register(SarzeKrok)
class SarzeKrokAdmin(HistoryPollingAdminMixin, HistoryViewOnlyAdmin):
    poll_url_name = 'orders_sarzekrok_poll'
    fields = (
        'sarze', 'poradi', 'zarizeni', 'datum', 'zacatek', 'datum_konce', 'konec',
        'operator', 'program', 'alarm', 'poznamka',
    )
    readonly_fields = ('sarze', 'poradi',)
    list_display = (
        'get_sarze', 'poradi', 'get_zarizeni', 'get_datum', 'zacatek', 'get_datum_konce', 'konec', 'operator',
        'program', 'get_prodleva', 'get_takt', 'get_poznamka', 'get_alarm',
    )
    autocomplete_fields = ('sarze', 'zarizeni',)
    list_filter = (
        ZarizeniSarzeKrokFilter,
        TypZarizeniSarzeKrokFilter,
        KonecSarzeKrokFilter,
        StavSarzeKrokFilter,
    )
    search_fields = ('sarze__cislo_sarze', 'operator', 'program')
    list_select_related = ('sarze', 'zarizeni')
    date_hierarchy = 'datum'
    ordering = ('-datum', '-zacatek', '-poradi')
    actions = (vytvorit_novy_krok_z_kroku_sarze_action,)
    inlines = [SarzeKrokBednaInline]
    formfield_overrides = {
        models.TimeField: {'widget': forms.TimeInput(format='%H:%M')},
    }

    class Media:
        js = (
            'orders/js/admin_inline_prevent_enter_submit.js',
        )
        css = {
            'all': ('orders/css/admin_paused_rows.css', 'orders/css/admin_changelist_filters_scroll.css')
        }

    history_list_display = [
        "sarze", "poradi", "datum", "zarizeni", "zacatek", "datum_konce", "konec", "operator", "program", "alarm", "poznamka",
    ]
    history_search_fields = ["sarze__cislo_sarze", "operator", "program"]
    history_list_filter = ["zarizeni", "datum"]
    history_list_per_page = 20

    @admin.display(description='Šarže', ordering='sarze__cislo_sarze')
    def get_sarze(self, obj):
        return obj.sarze

    @admin.display(description='Datum začátku', ordering='datum')
    def get_datum(self, obj):
        return obj.datum.strftime('%d.%m.%Y') if obj.datum else '-'

    @admin.display(description='Datum konce', ordering='datum_konce')
    def get_datum_konce(self, obj):
        return obj.datum_konce.strftime('%d.%m.%Y') if obj.datum_konce else '-'

    @admin.display(description='Pracoviště', ordering='zarizeni__zkraceny_nazev_zarizeni')
    def get_zarizeni(self, obj):
        return obj.zarizeni.zkraceny_nazev_zarizeni if obj.zarizeni else '-'

    @admin.display(description='Prodleva (m)')
    def get_prodleva(self, obj):
        return obj.prodleva

    @admin.display(description='Takt (h)')
    def get_takt(self, obj):
        return obj.takt

    @admin.display(description='Poznámka', ordering='poznamka')
    def get_poznamka(self, obj):
        return truncate_with_title(obj.poznamka)

    @admin.display(description='Alarm', ordering='alarm')
    def get_alarm(self, obj):
        return truncate_with_title(obj.alarm)

    def get_search_results(self, request, queryset, search_term):
        queryset, use_distinct = super().get_search_results(request, queryset, search_term)

        parsed_cislo_sarze = parse_sarze_search_term(search_term)
        if parsed_cislo_sarze is not None:
            queryset = queryset | self.model.objects.filter(sarze__cislo_sarze=parsed_cislo_sarze)

        return queryset, use_distinct

    def response_add(self, request, obj, post_url_continue=None):
        if '_save_to_sarzebedna' in request.POST:
            return HttpResponseRedirect(reverse('admin:orders_sarzekrokbedna_changelist'))
        return super().response_add(request, obj, post_url_continue)

    def response_change(self, request, obj):
        if '_save_to_sarzebedna' in request.POST:
            return HttpResponseRedirect(reverse('admin:orders_sarzekrokbedna_changelist'))
        return super().response_change(request, obj)


@admin.register(SarzeKrokBedna)
class SarzeKrokBednaAdmin(HistoryPollingAdminMixin, HistoryViewOnlyAdmin):
    poll_url_name = 'orders_sarzekrokbedna_poll'
    fields = ('krok', 'bedna', 'popis_mimo_db', 'zakaznik_mimo_db', 'zakazka_mimo_db', 'cislo_bedny_mimo_db', 'patro', 'procent_z_patra',)
    readonly_fields = ('krok', 'bedna', 'popis_mimo_db', 'zakaznik_mimo_db', 'zakazka_mimo_db', 'cislo_bedny_mimo_db', 'patro', 'procent_z_patra',)
    actions = (vytvorit_dalsi_krok_sarze_action,)
    list_display = (
        'get_krok', 'get_kod_zarizeni', 'get_datum', 'get_zacatek', 'get_konec', 'get_operator',
        'get_zkraceny_popis', 'get_rozmer', 'get_cislo_bedny', 'get_zakaznik', 'get_predpis', 'patro',
        'get_cislo_pripravku', 'get_program', 'get_zakazka_skupina', 'get_poznamka', 'get_alarm', 'get_prodleva',
        'get_takt', 'get_prvni_pouziti',
    )
    change_list_template = 'admin/orders/sarzebedna/change_list.html'
    list_display_links = ('get_cislo_bedny',)
    list_filter = (
        ZarizeniSarzeBednaFilter,
        TypZarizeniSarzeBednaFilter,
        KonecSarzeBednaFilter,
        StavSarzeBednaFilter,
        SkupinaSarzeBednaFilter,
    )
    search_fields = ('krok__sarze__cislo_sarze', 'bedna__cislo_bedny', 'bedna__zakazka__predpis__nazev',)
    search_help_text = "Dle čísla šarže, čísla bedny a předpisu"
    autocomplete_fields = ('bedna',)
    list_select_related = ('krok', 'krok__sarze', 'krok__zarizeni', 'bedna')
    date_hierarchy = 'krok__datum'
    ordering = ('-krok__datum', '-krok__zacatek', '-krok__sarze__id', 'patro',)

    history_list_display = ["krok", "bedna", "popis_mimo_db", "zakaznik_mimo_db", "patro", "procent_z_patra",]
    history_search_fields = ["krok__sarze__cislo_sarze", "bedna__cislo_bedny", "popis_mimo_db", "zakaznik_mimo_db"]
    history_list_filter = ["krok", "bedna"]
    history_list_per_page = 20

    class Media:
        js = (
            'orders/js/admin_sarzebedna_group_separator.js',
        )
        css = {
            'all': ('orders/css/admin_paused_rows.css', 'orders/css/admin_changelist_filters_scroll.css')
        }

    def get_readonly_fields(self, request, obj=None):
        # V add formuláři má být možné záznam vytvořit ručně.
        if obj is None:
            return ()
        return self.readonly_fields

    @admin.display(description='Pracoviště', ordering='krok__zarizeni__zkraceny_nazev_zarizeni')
    def get_kod_zarizeni(self, obj):
        return obj.krok.zarizeni.zkraceny_nazev_zarizeni if obj.krok and obj.krok.zarizeni else '-'
    
    @admin.display(description='Krok', ordering='krok__id')
    def get_krok(self, obj):
        if not obj.krok or not obj.krok.poradi or not obj.krok.sarze:
            return '-'
        krok_url = reverse('admin:orders_sarzekrok_change', args=[obj.krok_id])
        return format_html('<a href="{}">{}</a>', krok_url, f"{obj.krok.sarze}-{obj.krok.poradi}")

    @admin.display(description='Bedna', ordering='bedna__cislo_bedny')
    def get_cislo_bedny(self, obj):
        if obj.bedna:
            return obj.bedna.cislo_bedny if obj.bedna.cislo_bedny is not None else '-'
        return obj.cislo_bedny_mimo_db if obj.cislo_bedny_mimo_db is not None else '--------'

    @admin.display(description='Datum', ordering='krok__datum')
    def get_datum(self, obj):
        if obj.krok and obj.krok.datum:
            return obj.krok.datum.strftime('%d.%m.%Y')
        return '-'
    
    @admin.display(description='Z patra', ordering='procent_z_patra')
    def get_procent_z_patra(self, obj):
        return f"{obj.procent_z_patra}%" if obj.procent_z_patra is not None else '-'

    @admin.display(description='Začátek', ordering='krok__zacatek')
    def get_zacatek(self, obj):
        return obj.krok.zacatek.strftime('%H:%M') if obj.krok and obj.krok.zacatek else '-'
    
    @admin.display(description='Konec', ordering='krok__konec')
    def get_konec(self, obj):
        return obj.krok.konec.strftime('%H:%M') if obj.krok and obj.krok.konec else '-'

    @admin.display(description='Operátor', ordering='krok__operator')
    def get_operator(self, obj):
        return obj.krok.operator if obj.krok else '-'
    
    @admin.display(description='Zkrácený popis', ordering='bedna__zakazka__zkraceny_popis')
    def get_zkraceny_popis(self, obj):
        if obj.bedna and obj.bedna.zakazka:
            return truncate_with_title(obj.bedna.zakazka.zkraceny_popis)
        return truncate_with_title(obj.popis_mimo_db)

    @admin.display(description='Zákazník')
    def get_zakaznik(self, obj):
        if obj.bedna and obj.bedna.zakazka and obj.bedna.zakazka.kamion_prijem and obj.bedna.zakazka.kamion_prijem.zakaznik:
            zakaznik = obj.bedna.zakazka.kamion_prijem.zakaznik
            zakaznik_popis = truncate_with_title(zakaznik.zkratka or zakaznik.zkraceny_nazev or zakaznik.nazev, max_len=10)
            return zakaznik_popis
        else:
            return truncate_with_title(obj.zakaznik_mimo_db, max_len=10)

    @admin.display(description='Přípr.', ordering='krok__sarze__cislo_pripravku')
    def get_cislo_pripravku(self, obj):
        if obj.krok and obj.krok.sarze:
            return obj.krok.sarze.cislo_pripravku
        return '-'
    
    @admin.display(description='Prog.', ordering='krok__program')
    def get_program(self, obj):
        return obj.krok.program if obj.krok else '-'

    @admin.display(description='Zakázka', ordering='bedna__zakazka__predpis__skupina')
    def get_zakazka_skupina(self, obj):
        if obj.bedna and obj.bedna.zakazka and obj.bedna.zakazka.predpis and obj.bedna.zakazka.predpis.skupina:
            return f"SK{obj.bedna.zakazka.predpis.skupina}"
        return truncate_with_title(obj.zakazka_mimo_db)

    @admin.display(description='Poznámka', ordering='krok__poznamka')
    def get_poznamka(self, obj):
        return truncate_with_title(obj.krok.poznamka, max_len=10) if obj.krok else '-'
    
    @admin.display(description='Alarm', ordering='krok__alarm')
    def get_alarm(self, obj):
        alarm = obj.krok.alarm if obj.krok else None
        return truncate_with_title(alarm, max_len=10)

    @admin.display(description='Prodl. (m)')
    def get_prodleva(self, obj):
        return obj.krok.prodleva if obj.krok else '-'

    @admin.display(description='Takt (h)')
    def get_takt(self, obj):
        return obj.krok.takt if obj.krok else '-'

    @admin.display(description='Předpis', ordering='bedna__zakazka__predpis')
    def get_predpis(self, obj):
        if obj.bedna and obj.bedna.zakazka and obj.bedna.zakazka.predpis:
            return obj.bedna.zakazka.predpis.nazev or obj.bedna.zakazka.predpis
        return "--------"

    @admin.display(description='Rozměr', ordering='bedna__zakazka__delka')
    def get_rozmer(self, obj):
        if obj.bedna and obj.bedna.zakazka:
            try:
                delka = int(obj.bedna.zakazka.delka)
            except (ValueError, TypeError):
                delka = obj.bedna.zakazka.delka
            prumer = format_decimal_csv(obj.bedna.zakazka.prumer)
            return f"{prumer}x{delka}"
        return '-'

    @admin.display(boolean=True, description='1.?')
    def get_prvni_pouziti(self, obj):
        return obj.prvni_pouziti

    def get_search_results(self, request, queryset, search_term):
        queryset, use_distinct = super().get_search_results(request, queryset, search_term)

        parsed_cislo_sarze = parse_sarze_search_term(search_term)
        if parsed_cislo_sarze is not None:
            queryset = queryset | self.model.objects.filter(krok__sarze__cislo_sarze=parsed_cislo_sarze)

        return queryset, use_distinct


@admin.register(Permission)
class PermissionAdmin(admin.ModelAdmin):
    """
    Správa oprávnění v administraci.
    """
    list_display = ('name', 'codename', 'content_type')
    search_fields = ('name', 'codename')
    list_filter = ('content_type',)


@admin.register(Zakaznik)
class ZakaznikAdmin(HistoryViewOnlyAdmin):
    """
    Správa zákazníků v administraci.
    """
    form = ZakaznikAdminForm

    # Parametry pro zobrazení detailu v administraci
    fieldsets = [
        ('Název a adresa', {
            'fields': ('nazev', 'adresa', 'mesto', 'psc', 'stat', 'zkratka_statu',)
        }),
        ('Kontaktní údaje', {
            'fields': ('kontaktni_osoba', 'telefon', 'email',)
        }),
        ('Podmínky a nastavení', {
            'fields': ('proforma_po_bednach', 'vse_tryskat', 'pouze_komplet', 'fakturovat_rovnani', 'fakturovat_tryskani', 'fakturovat_zinkovani',)
        }),
        ('Doplňující parametry', {
            'fields': ('zkraceny_nazev', 'zkratka', 'ciselna_rada',)
        }),
        ('Kontrola kvality', {
            'fields': (
                'pocet_vrutu_pro_kontrolu_prohybu',
                'max_krivych_vrutu',
                'min_hodnot_mechanicke',
                'min_hodnot_prohyb',
                'min_hodnot_tvrdost',
                'nazev_protokolu',
                'vyplnene_kkk_po_zakazkach',
            )
        }),
        ('Doby trvání zkoušek', {
            'fields': (
                'doba_prohyb', 'doba_krut', 'doba_ohyb',
                'doba_tvrdost_jadra', 'doba_tvrdost_povrchu', 'doba_vrstva',
            ),
        }),
    ]
    readonly_fields = ('zkratka',)
    
    # Parametry pro zobrazení seznamu v administraci
    list_display = (
        'nazev', 'zkraceny_nazev', 'zkratka', 'adresa', 'mesto', 'psc', 'stat',
        'get_proforma_po_bednach', 'vse_tryskat', 'pouze_komplet',
        'get_fakturovat_rovnani', 'get_fakturovat_tryskani', 'get_fakturovat_zinkovani',
        'get_vzorek_prohybu', 'get_max_krivych_vrutu', 'ciselna_rada',
    )
    ordering = ('nazev',)
    list_per_page = 20

    # Parametry pro zobrazení historie v administraci
    history_list_display = ["id", "nazev", "zkratka", "adresa", "mesto", "psc", "stat", "zkratka_statu", "kontaktni_osoba", "telefon", "email"]
    history_search_fields = ["nazev"]
    history_list_per_page = 20

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
        if db_field.name == 'nazev_protokolu' and formfield is not None:
            formfield.widget.attrs['rows'] = 2
        return formfield

    @admin.display(description='Vzorek (ks)', ordering='pocet_vrutu_pro_kontrolu_prohybu')
    def get_vzorek_prohybu(self, obj):
        return obj.pocet_vrutu_pro_kontrolu_prohybu

    @admin.display(description='Max. křivých', ordering='max_krivych_vrutu')
    def get_max_krivych_vrutu(self, obj):
        return obj.max_krivych_vrutu

    @admin.display(boolean=True, description='Fakt. rovn.')
    def get_fakturovat_rovnani(self, obj):
        """
        Vrací hodnotu fakturovat_rovnani pro zákazníka.
        """
        return obj.fakturovat_rovnani

    @admin.display(boolean=True, description='Fakt. trysk.')
    def get_fakturovat_tryskani(self, obj):
        """
        Vrací hodnotu fakturovat_tryskani pro zákazníka.
        """
        return obj.fakturovat_tryskani

    @admin.display(boolean=True, description='Fakt. zink.')
    def get_fakturovat_zinkovani(self, obj):
        """
        Vrací hodnotu fakturovat_zinkovani pro zákazníka.
        """
        return obj.fakturovat_zinkovani    

    @admin.display(boolean=True, description='Po bednách')
    def get_proforma_po_bednach(self, obj):
        """
        Vrací hodnotu proforma_po_bednach pro zákazníka.
        """
        return obj.proforma_po_bednach

    def get_readonly_fields(self, request, obj = None):
        """
        Přizpůsobení readonly_fields pro detail zákazníka.
        V případě, že se vytváří nový zákazník (obj je None), pole 'zkratka' není readonly.
        """
        currently_readonly = list(super().get_readonly_fields(request, obj)) or []
        if obj is None:
            if 'zkratka' in currently_readonly:
                currently_readonly.remove('zkratka')
        return currently_readonly

    def delete_selected_one(self, request, queryset):
        """
        Obálka pro akci smazání, která umožňuje smazat pouze jeden vybraný záznam.
        Pokud je vybráno více nebo méně záznamů, zobrazí chybovou zprávu.
        """
        count = queryset.count()
        if count != 1:
            self.message_user(request, f"Pro smazání vyberte právě jednu položku (vybráno: {count}).", messages.ERROR)
            return
        return admin_delete_selected(self, request, queryset)
    delete_selected_one.allowed_permissions = ('delete',)

    def get_actions(self, request):
        """
        Přizpůsobení dostupných akcí v administraci.
        Nahrazení výchozí akce delete_selected vlastní obálkou s kontrolou počtu vybraných záznamů.
        """
        actions = super().get_actions(request)
        if 'delete_selected' in actions:
            actions['delete_selected'] = (
                self.__class__.delete_selected_one,
                'delete_selected',
                getattr(admin_delete_selected, 'short_description', 'Smazat vybrané'),
            )
        return actions

    def has_delete_permission(self, request, obj=None):
        """
        Skryje možnost mazání pro konkrétního zákazníka, pokud obsahuje kamiony.
        Hromadnou akci neblokuje (řeší se v modelu pomocí on_delete.PROTECT).
        """
        if obj is not None:
            if obj.kamiony.exists():
                return False
        return super().has_delete_permission(request, obj)    


class ZakazkaAutomatizovanyPrijemInline(admin.TabularInline):
    """
    Inline pro příjem zakázek v rámci kamionu na sklad včetně automatizovaného vytvoření beden a rozpočtení hmotnosti a množství.
    """
    model = Zakazka
    form = ZakazkaInlineForm
    fk_name = 'kamion_prijem'
    verbose_name = 'Zakázka - automatizovaný příjem'
    verbose_name_plural = 'Zakázky - automatizovaný příjem'
    extra = 5
    fields = ('artikl', 'prumer', 'delka', 'predpis', 'typ_hlavy', 'celozavit', 'popis', 'priorita', 'pocet_beden',
              'celkova_hmotnost', 'celkove_mnozstvi', 'tara', 'material', 'sarze', 'odfosfatovat',)
    select_related = ('predpis',)
    show_change_link = True
    formfield_overrides = {
        models.CharField: {'widget': TextInput(attrs={ 'size': '30'})},
        models.DecimalField: {
            'widget': TextInput(attrs={ 'size': '8'}),
            'localize': True
        }
    }

    class Media:
        js = (
            'orders/js/admin_inline_prevent_enter_submit.js',
        )

    def get_formset(self, request, obj=None, **kwargs):
        """
        Přizpůsobení formsetu pro inline.
        Pokud je objekt (kamion) pro příjem, předá se zakazník do formuláře.
        """
        zakaznik = None
        if obj and obj.prijem_vydej == 'P':
            zakaznik = obj.zakaznik  # obj je instance Kamion

        Form = self.form

        class CustomForm(Form):
            def __init__(self, *args, **kw):
                kw['zakaznik'] = zakaznik
                super().__init__(*args, **kw)

        kwargs['form'] = CustomForm
        return super().get_formset(request, obj, **kwargs)
    
    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """
        Přizpůsobení widgetů pro pole v administraci.
        """
        if isinstance(db_field, models.ForeignKey):
            # Zruší zobrazení ikon pro ForeignKey pole v administraci, nepřidá RelatedFieldWidgetWrapper.
            formfield = self.formfield_for_foreignkey(db_field, request, **kwargs)
            # DŮLEŽITÉ: znovu obalit widget
            rel = db_field.remote_field
            formfield.widget = RelatedFieldWidgetWrapper(
                formfield.widget,
                rel,
                self.admin_site,
                can_add_related=False,
                can_change_related=False,
                can_delete_related=False,
                can_view_related=False,
            )
            return formfield

        return super().formfield_for_dbfield(db_field, request, **kwargs)


class ZakazkaKamionPrijemInline(admin.TabularInline):
    """
    Inline pro správu zakázek v rámci kamionu příjem.
    """
    model = Zakazka
    form = ZakazkaAdminForm
    fk_name = 'kamion_prijem'
    verbose_name = 'Zakázka - příjem'
    verbose_name_plural = 'Zakázky - příjem'
    extra = 0
    fields = ('artikl', 'prumer', 'delka', 'predpis', 'typ_hlavy', 'celozavit',
              'popis', 'prubeh', 'priorita', 'celkovy_pocet_beden', 'get_komplet',)
    readonly_fields = ('expedovano', 'get_komplet', 'celkovy_pocet_beden',)
    select_related = ('predpis',)
    show_change_link = True
    formfield_overrides = {
        models.CharField: {'widget': TextInput(attrs={ 'size': '30'})},
        models.DecimalField: {
            'widget': TextInput(attrs={'size': '8'}),
            'localize': True
        },
    }

    @admin.display(description='Komplet')
    def get_komplet(self, obj):
        '''
        Pokud není objekt (zakázka) uložen nebo neobsahuje bedny, vrátí '➖'.
        Pokud jsou všechny bedny v zakázce k_expedici nebo expedovano, vrátí ✔️.
        Pokud je alespoň jedna bedna v zakázce k expedici, vrátí ⏳.
        Pokud není žádná bedna v zakázce k expedici, vrátí ❌.
        '''
        if not obj.pk or not obj.bedny.exists():
            return '➖'

        if all(bedna.stav_bedny in (StavBednyChoice.K_EXPEDICI, StavBednyChoice.EXPEDOVANO) for bedna in obj.bedny.all()):
            return "✔️"
        elif any(bedna.stav_bedny == StavBednyChoice.K_EXPEDICI for bedna in obj.bedny.all()):
            return "⏳"
        return "❌"
    
    @admin.display(description='Beden')
    def celkovy_pocet_beden(self, obj):
        """
        Vrací počet beden v zakázce a umožní třídění podle hlavičky pole.
        """
        if not obj.pk:
            return 0
        return obj.bedny.count() if obj.bedny.exists() else 0
    celkovy_pocet_beden.admin_order_field = 'bedny__count'

    def get_queryset(self, request):
        """
        Přizpůsobení querysetu pro inline zakázek příjmu.
        Zobrazí pouze zakázky, které nejsou expedované.
        """
        qs = super().get_queryset(request)
        return qs.filter(expedovano=False)

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """
        Přizpůsobení widgetů pro pole v administraci.
        """
        if db_field.name == 'prubeh':
            kwargs['widget'] = TextInput(attrs={'size': '12'})
            return super().formfield_for_dbfield(db_field, request, **kwargs)

        if isinstance(db_field, models.ForeignKey):
            # Zruší zobrazení ikon pro ForeignKey pole v administraci, nepřidá RelatedFieldWidgetWrapper.
            formfield = self.formfield_for_foreignkey(db_field, request, **kwargs)
            # DŮLEŽITÉ: znovu obalit widget
            rel = db_field.remote_field
            formfield.widget = RelatedFieldWidgetWrapper(
                formfield.widget,
                rel,
                self.admin_site,
                can_add_related=False,
                can_change_related=False,
                can_delete_related=False,
                can_view_related=True,
            )
            return formfield

        return super().formfield_for_dbfield(db_field, request, **kwargs)


class ZakazkaKamionVydejInline(admin.TabularInline):
    """
    Inline pro správu zakázek v rámci kamionu pro výdej.
    """
    model = Zakazka
    fk_name = 'kamion_vydej'
    verbose_name = "Zakázka - výdej"
    verbose_name_plural = "Zakázky - výdej"
    extra = 0
    fields = (
        'artikl', 'kamion_prijem', 'prumer', 'delka', 'predpis', 'typ_hlavy', 'celozavit',
        'popis', 'prubeh', 'priorita', 'celkovy_pocet_beden', 'odberatel',
    )
    readonly_fields = fields
    select_related = ('kamion_prijem', 'predpis',)
    show_change_link = True
    formfield_overrides = {
        models.CharField: {'widget': TextInput(attrs={'size': '20'})},
        models.DecimalField: {
            'widget': TextInput(attrs={'size': '8'}),
            'localize': True
        },
    }

    @admin.display(description='Beden', ordering='bedny__count')
    def celkovy_pocet_beden(self, obj):
        """
        Vrací počet beden v zakázce a umožní třídění podle hlavičky pole.
        """
        if not obj.pk:
            return 0
        return obj.bedny.count() if obj.bedny.exists() else 0
    celkovy_pocet_beden.admin_order_field = 'bedny__count'    


@admin.register(Kamion)
class KamionAdmin(HistoryViewOnlyAdmin):
    """
    Správa kamionů v administraci.
    Kamiony mohou být typu příjem nebo výdej.
    Inline pro správu zakázek kamionu se mění dle typu kamionu (příjem/výdej) a dle toho, zda se jedná o přidání nebo editaci.
    Akce dostupné v administraci umožňují import kamionu, tisk karet beden, tisk dodacího listu, tisk proforma faktury a přijetí kamionu.
    """
    # Použité akce
    actions = [
        import_kamionu_action,
        import_chemickych_mereni_action,
        tisk_karet_beden_kamionu_action,
        tisk_karet_bedny_a_kontroly_kamionu_action,
        tisk_karet_kontroly_kvality_kamionu_action,
        tisk_vyplnenych_karet_kontroly_kvality_kamionu_vydej_action,
        tisk_dodaciho_listu_kamionu_action,
        tisk_proforma_faktury_kamionu_action,
        export_omega_action,
        tisk_protokolu_kamionu_vydej_action,        
        tisk_vazniho_seznamu_kamionu_action,
        prijmout_kamion_action,
        tisk_prehledu_zakazek_kamionu_action,
        tisk_karty_kontroly_prohybu_kamionu_action,
    ]
    # Parametry pro zobrazení detailu v administraci
    fields = ('zakaznik', 'datum', 'poradove_cislo', 'cislo_dl', 'prijem_vydej', 'odberatel',
              'poznamka', 'text_upozorneni', 'prepsani_hmotnosti_brutto', 'get_struktura_kamionu',) # další úpravy v get_fields
    readonly_fields = ('prijem_vydej', 'poradove_cislo', 'get_struktura_kamionu',) # další úpravy v get_readonly_fields
    # Parametry pro zobrazení seznamu v administraci
    list_display = ('get_kamion_str', 'get_zakaznik_zkraceny_nazev', 'get_datum', 'cislo_dl', 'get_typ_kamionu',
                    'odberatel', 'get_pocet_beden_skladem', 'get_celkova_hmotnost_netto', 'get_celkova_hmotnost_brutto',)
    list_select_related = ('zakaznik',)
    list_filter = (ZakaznikKamionuFilter, PrijemVydejFilter)
    list_display_links = ('get_kamion_str',)
    date_hierarchy = 'datum'
    list_per_page = 20
    # Parametry pro zobrazení historie v administraci
    history_list_display = ["id", "zakaznik", "datum"]
    history_search_fields = ["zakaznik__zkraceny_nazev", "datum"]
    history_list_filter = ["zakaznik", "datum"]
    history_list_per_page = 20

    class Media:
        js = (
            'orders/js/admin_actions_target_blank.js',
            'orders/js/admin_inline_prevent_enter_submit.js',
        )

    def zadat_mereni_action(self, request, queryset):
        """Přesměruje na ruční formulář. Akce je dočasně odpojená z nabídky."""
        if not request.user.has_perm('orders.change_mereni_zakazky'):
            self.message_user(request, _("Nemáte oprávnění upravovat měření zakázky."), messages.ERROR)
            return

        count = queryset.count()
        if count != 1:
            self.message_user(
                request,
                _(f"Vyberte právě jeden kamión (vybráno: {count})."),
                messages.ERROR,
            )
            return

        kamion = queryset.first()
        if kamion.prijem_vydej != KamionChoice.VYDEJ:
            self.message_user(request, _("Akce je dostupná pouze pro kamión výdej."), messages.ERROR)
            return

        return redirect(reverse('admin:orders_kamion_zadani_mereni', args=[kamion.pk]))

    zadat_mereni_action.short_description = _("Zadat / upravit měření vybraného kamionu výdej")
    zadat_mereni_action.allowed_permissions = ('change_mereni_zakazky',)

    def has_change_mereni_zakazky_permission(self, request):
        return request.user.has_perm('orders.change_mereni_zakazky')

    def get_inlines(self, request, obj):
        """
        Vrací inliny pro správu zakázek kamionu v závislosti na tom,
        zda se jedná o kamion pro příjem nebo výdej a jestli jde o přidání nebo editaci.
        """
        # Pokud se jedná o editaci kamionu výdej.
        if obj and obj.prijem_vydej == KamionChoice.VYDEJ:
            return [ZakazkaKamionVydejInline]
        # Pokud se jedná o editaci kamionu příjem.
        if obj and obj.prijem_vydej == KamionChoice.PRIJEM:        
            # Pokud se jedná o přidání zakázek a beden do prázdného kamionu příjem.
            if obj and not obj.zakazky_prijem.exists():
                return [ZakazkaAutomatizovanyPrijemInline]
            return [ZakazkaKamionPrijemInline]
        return []
    
    @admin.display(description='Typ kamiónu', empty_value='-')
    def get_typ_kamionu(self, obj):
        """
        Získá typ kamionu dle stavů zakázek a beden v kamionu.
        Stavy jsou podle PrijemVydejChoice a dle níže uvedených pravidel z filtru PrijemVydejFilter.

        1. Bez zakázek - kamion, který je typu příjem a nemá žádné zakázky
        2. Nepřijatý - kamion příjem, který obsahuje bedny, ale aspoň jedna bedna je ve stavu StavBednyChoices.NEPRIJATO
        3. Komplet přijatý - kamion příjem, který neobsahuje ani jednu bednu ve stavu StavBednyChoices.NEPRIJATO
            a alespoň jedna bedna je ve stavu uvedeném ve STAV_BEDNY_SKLADEM.
        4. Vyexpedovaný - kamion příjem, který má všechny bedny ve stavu StavBednyChoices.EXPEDOVANO
        5. Výdej - kamion, který je typu výdej
        """
        if not obj or obj.prijem_vydej not in (KamionChoice.PRIJEM, KamionChoice.VYDEJ):
            return '-'
        if obj.prijem_vydej == KamionChoice.PRIJEM:
            if not obj.zakazky_prijem.exists():
                return 'Bez zakázek'
            elif obj.zakazky_prijem.filter(bedny__stav_bedny=StavBednyChoice.NEPRIJATO).exists():
                return 'Nepřijatý'
            elif (not obj.zakazky_prijem.filter(bedny__stav_bedny=StavBednyChoice.NEPRIJATO).exists() and
                  obj.zakazky_prijem.filter(bedny__stav_bedny__in=STAV_BEDNY_SKLADEM).exists()):
                return 'Komplet přijatý'
            elif not obj.zakazky_prijem.filter(expedovano=False).exists():
                return 'Vyexpedovaný'
            else:
                return '-'
        elif obj.prijem_vydej == KamionChoice.VYDEJ:
            return 'Výdej'
    
    @admin.display(description='Zákazník', ordering='zakaznik__zkraceny_nazev', empty_value='-')
    def get_zakaznik_zkraceny_nazev(self, obj):
        """
        Zobrazí zkrácený název zákazníka a umožní třídění podle hlavičky pole.
        """
        return obj.zakaznik.zkraceny_nazev
    
    @admin.display(description='Datum', ordering='datum', empty_value='-')
    def get_datum(self, obj):
        """
        Zobrazí datum kamionu ve formátu DD.MM.RRRR a umožní třídění podle hlavičky pole.
        """
        return obj.datum.strftime('%d.%m.%Y')

    @admin.display(description='Kamion', ordering='id', empty_value='-')
    def get_kamion_str(self, obj):
        """
        Zobrazí stringový popis kamionu a umožní třídění podle hlavičky pole.
        """
        return f'{obj.poradove_cislo}. kamión {obj.get_prijem_vydej_display().lower()} {obj.datum.strftime("%Y")} {obj.zakaznik.zkratka}'

    @admin.display(description='Netto kg')
    def get_celkova_hmotnost_netto(self, obj):
        """
        Vrací celkovou hmotnost netto kamionu, pokud existují zakázky.
        Pokud neexistují žádné zakázky, vrátí 0.
        """
        if not obj.zakazky_prijem.exists() and not obj.zakazky_vydej.exists():
            return 0
        return Decimal(obj.celkova_hmotnost_netto).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)
    
    @admin.display(description='Brutto kg')
    def get_celkova_hmotnost_brutto(self, obj):
        """
        Vrací celkovou hmotnost brutto kamionu, pokud existují zakázky.
        Pokud neexistují žádné zakázky, vrátí 0.
        """
        if not obj.zakazky_prijem.exists() and not obj.zakazky_vydej.exists():
            return 0
        return Decimal(obj.celkova_hmotnost_brutto).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)
    
    @admin.display(description='Beden skladem')
    def get_pocet_beden_skladem(self, obj):
        """
        Vrací počet beden skladem v kamionu příjem.
        """
        return obj.pocet_beden_skladem

    @admin.display(description='FAUF')
    def get_doplnit_fauf(self, obj):
        if not obj or not obj.pk or obj.zakaznik.zkratka != 'SPX':
            return '-'

        truck_filter = (
            'zakazka__kamion_prijem__id__exact'
            if obj.prijem_vydej == KamionChoice.PRIJEM
            else 'zakazka__kamion_vydej__id__exact'
        )
        query = {
            FAUF_VIEW_PARAM: '1',
            'zakaznik': 'SPX',
            truck_filter: obj.pk,
        }
        if obj.prijem_vydej == KamionChoice.VYDEJ:
            query['stav_bedny'] = StavBednyChoice.EXPEDOVANO
        url = reverse(
            'admin:orders_bedna_changelist',
            query=query,
        )
        return format_html(
            '<a class="button" href="{}">Doplnit FAUF</a>',
            url,
        )

    # --- UX blokace mazání kamionu ---
    def _delete_blockers(self, obj):
        """
        Vrátí seznam důvodů, proč nelze kamion smazat (pro hlášky).
        Pro kamion výdej: pokud je přiřazen k zakázkám.
        Pro kamion příjem: pokud obsahuje bedny, které nejsou ve stavu NEPRIJATO.
        """
        reasons = []
        if not obj:
            return reasons
        
        if obj.prijem_vydej == KamionChoice.PRIJEM:
            # Blokovat jen pokud existuje aspoň jedna bedna v jiném stavu než NEPRIJATO
            total = Bedna.objects.filter(zakazka__kamion_prijem=obj).count()
            non_neprijato = Bedna.objects.filter(zakazka__kamion_prijem=obj).exclude(stav_bedny=StavBednyChoice.NEPRIJATO).count()
            if non_neprijato:
                reasons.append(
                    f"Kamión příjem nelze smazat: obsahuje {non_neprijato} beden mimo stav NEPRIJATO (z celkem {total})."
                )

        elif obj.prijem_vydej == KamionChoice.VYDEJ:
            z_count = obj.zakazky_vydej.count()
            if z_count:
                b_count = Bedna.objects.filter(zakazka__kamion_vydej=obj).count()
                reasons.append(
                    f"Kamión výdej nelze smazat: je přiřazen k {z_count} zakázkám (a {b_count} bednám)."
                )
        return reasons

    def has_delete_permission(self, request, obj=None):
        """
        Skryje možnost mazání pro konkrétní kamion, pokud má návaznosti.
        Hromadnou akci neblokuje (řeší se v delete_queryset s hláškou).
        """
        if obj is not None:
            if self._delete_blockers(obj):
                return False
        return super().has_delete_permission(request, obj)

    def delete_model(self, request, obj):
        """Při mazání z detailu zablokuje s jasnou hláškou, pokud jsou návaznosti."""
        reasons = self._delete_blockers(obj)
        if reasons:
            for r in reasons:
                try:
                    messages.error(request, r)
                except Exception:
                    logger.warning("Nepodařilo se zobrazit chybovou zprávu při mazání kamionu (detail).", exc_info=True)
                    pass
            return  # Nic nemaž – ponech uživatele na stránce
        return super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        """
        Při hromadném mazání smaže jen kamiony bez návazností a pro ostatní vypíše důvod.
        """
        allowed_ids = []
        blocked_info = []

        for obj in queryset:
            reasons = self._delete_blockers(obj)
            if reasons:
                blocked_info.append((obj, reasons))
            else:
                allowed_ids.append(obj.pk)

        if blocked_info:
            for obj, reasons in blocked_info:
                for r in reasons:
                    try:
                        messages.error(request, f"{obj}: {r}")
                    except Exception:
                        logger.warning("Nepodařilo se zobrazit chybovou zprávu při hromadném mazání kamionů.", exc_info=True)
                        pass

        if allowed_ids:
            super().delete_queryset(request, queryset.filter(pk__in=allowed_ids))
        # Pokud nic nepovoleno, jen vrátí – akce skončí s vypsanými hláškami

    def get_list_display(self, request):
        """
        Přizpůsobení zobrazení sloupců v seznamu zakázek podle aktivního filtru.
        Pokud je vybraný filtr PrijemVydejFilter a má hodnoty PRIJEM_NEPRIJATY nebo PRIJEM_KOMPLET_PRIJATY, 
        odebere se sloupec get_pocet_beden_skladem.
        Pokud je vybraný filtr PrijemVydejFilter a má hodnotu VYDEJ, odebere se sloupec odberatel.
        """
        ld = list(super().get_list_display(request))
        if request.GET.get('prijem_vydej') not in (None, PrijemVydejChoice.PRIJEM_NEPRIJATY, PrijemVydejChoice.PRIJEM_KOMPLET_PRIJATY):
            if 'get_pocet_beden_skladem' in ld:
                ld.remove('get_pocet_beden_skladem')
        if request.GET.get('prijem_vydej') not in (None, PrijemVydejChoice.VYDEJ):
            if 'odberatel' in ld:
                ld.remove('odberatel')
        return ld

    def get_fields(self, request, obj=None):
        """
        Vrací seznam polí, která se mají zobrazit ve formuláře Kamion při přidání nového a při editaci.

        - Pokud není obj (tj. add_view), zruší se zobrazení pole `prijem_vydej`, `odberatel`, `poznamka`, `text_upozorneni`,
          `prepsani_hmotnosti_brutto` a `get_struktura_kamionu`.
        - Pokud je obj a kamion je pro příjem, zruší se zobrazení pole `odberatel`, `poznamka`, `text_upozorneni` a `prepsani_hmotnosti_brutto`.
        """
        fields = list(super().get_fields(request, obj))

        if not obj:  # Pokud se jedná o přidání nového kamionu
            fields = [f for f in fields if f not in ('prijem_vydej', 'odberatel', 'poznamka', 'text_upozorneni', 'prepsani_hmotnosti_brutto', 'get_struktura_kamionu')]
        if obj and obj.prijem_vydej == KamionChoice.PRIJEM:
            fields = [f for f in fields if f not in ('odberatel', 'poznamka', 'text_upozorneni', 'prepsani_hmotnosti_brutto')]
        if obj and obj.pk and obj.zakaznik.zkratka == 'SPX':
            fields.insert(
                fields.index('get_struktura_kamionu'),
                'get_doplnit_fauf'
            )
        return fields

    def get_readonly_fields(self, request, obj=None):
        """
        Vrací seznam readonly polí pro inline Kamion, pokud se jedná o editaci existujícího kamionu,
        přidá do stávajících readonly_fields pole 'zakaznik'. Pokud je kamion pro výdej, přidá se pole 'cislo_dl'.
        """
        rof = list(super().get_readonly_fields(request, obj)) or []
        if obj:
            rof.append('zakaznik')
            if obj.zakaznik.zkratka == 'SPX':
                rof.append('get_doplnit_fauf')
        if obj and obj.prijem_vydej == KamionChoice.VYDEJ:
            rof.append('cislo_dl')
        return rof

    @admin.display(description='Struktura kamionu')
    def get_struktura_kamionu(self, obj):
        """Zobrazí bedny kamionu seskupené podle jejich původních zakázek."""
        if not obj:
            return _('Struktura bude dostupná po uložení kamionu.')

        relation_name = 'zakazky_prijem' if obj.prijem_vydej == KamionChoice.PRIJEM else 'zakazky_vydej'
        zakazky_qs = (
            getattr(obj, relation_name)
            .all()
            .select_related('predpis', 'puvodni_zakazka__predpis')
            .order_by('id')
            .prefetch_related(
                Prefetch('bedny', queryset=Bedna.objects.select_related('pozice').order_by('cislo_bedny'))
            )
        )
        zakazky = list(zakazky_qs)
        if not zakazky:
            return _('Kamion neobsahuje žádné zakázky.')

        puvodni_zakazky = {}
        for zakazka in zakazky:
            puvodni_zakazka = zakazka.puvodni_zakazka or zakazka
            if puvodni_zakazka.pk not in puvodni_zakazky:
                puvodni_zakazky[puvodni_zakazka.pk] = {
                    'zakazka': puvodni_zakazka,
                    'bedny': [],
                }
            puvodni_zakazky[puvodni_zakazka.pk]['bedny'].extend(zakazka.bedny.all())

        groups = list(puvodni_zakazky.values())
        for group in groups:
            group['bedny'].sort(key=lambda bedna: (bedna.cislo_bedny, bedna.pk))

        return mark_safe(render_to_string('admin/orders/kamion/_structure.html', {
            'groups': groups,
            'total_bedny': sum(len(group['bedny']) for group in groups),
            'netto': obj.celkova_hmotnost_netto,
            'brutto': obj.celkova_hmotnost_brutto,
        }))
    
    def get_actions(self, request):
        """
        Přizpůsobí dostupné akce v administraci podle filtru typu kamionu
        (příjem - bez zakázek, příjem - nepřijatý, příjem - komplet přijatý, příjem - vyexpedovaný, výdej).
        Odstraní akce, které nejsou relevantní pro daný typ kamionu.
        """
        actions = super().get_actions(request)

        if (request.GET.get('prijem_vydej') == PrijemVydejChoice.PRIJEM_BEZ_ZAKAZEK):
            actions_to_remove = [
                'tisk_karet_beden_kamionu_action',
                'tisk_karet_bedny_a_kontroly_kamionu_action',
                'tisk_karet_kontroly_kvality_kamionu_action',
                'tisk_dodaciho_listu_kamionu_action',
                'tisk_proforma_faktury_kamionu_action',
                'tisk_prehledu_zakazek_kamionu_action',
                'tisk_karty_kontroly_prohybu_kamionu_action',
                'import_chemickych_mereni_action',
                'tisk_protokolu_kamionu_vydej_action',                
                'prijmout_kamion_action'
            ]
        elif (request.GET.get('prijem_vydej') == PrijemVydejChoice.PRIJEM_NEPRIJATY):
            actions_to_remove = [
                'import_kamionu_action',
                'tisk_dodaciho_listu_kamionu_action',
                'tisk_proforma_faktury_kamionu_action',
                'tisk_prehledu_zakazek_kamionu_action',
                'tisk_protokolu_kamionu_vydej_action',                
            ]
        elif (request.GET.get('prijem_vydej') == PrijemVydejChoice.PRIJEM_KOMPLET_PRIJATY):
            actions_to_remove = [
                'import_kamionu_action',                
                'tisk_dodaciho_listu_kamionu_action',
                'tisk_proforma_faktury_kamionu_action',
                'tisk_protokolu_kamionu_vydej_action',                
                'prijmout_kamion_action',
                'delete_selected'
            ]
        elif (request.GET.get('prijem_vydej') == PrijemVydejChoice.PRIJEM_VYEXPEDOVANY):
            actions_to_remove = [
                'import_kamionu_action',
                'tisk_karet_beden_kamionu_action',
                'tisk_karet_bedny_a_kontroly_kamionu_action',
                'tisk_karet_kontroly_kvality_kamionu_action',
                'tisk_dodaciho_listu_kamionu_action',
                'tisk_proforma_faktury_kamionu_action',
                'tisk_protokolu_kamionu_vydej_action',                
                'prijmout_kamion_action',
                'delete_selected'
            ]
        elif (request.GET.get('prijem_vydej') == PrijemVydejChoice.VYDEJ):
            actions_to_remove = [
                'tisk_vazniho_seznamu_kamionu_action',
                'import_kamionu_action',
                'tisk_karet_beden_kamionu_action',
                'tisk_karet_bedny_a_kontroly_kamionu_action',
                'tisk_karet_kontroly_kvality_kamionu_action',
                'prijmout_kamion_action',
                'tisk_prehledu_zakazek_kamionu_action',
                'tisk_karty_kontroly_prohybu_kamionu_action',
                'import_chemickych_mereni_action',
                'delete_selected'
            ]            
        else:
            actions_to_remove = []

        # Vždy nahradí "delete_selected" obálkou s kontrolou 1 položky
        if 'delete_selected' in actions:
            actions['delete_selected'] = (
                self.__class__.delete_selected_one,
                'delete_selected',
                getattr(admin_delete_selected, 'short_description', 'Smazat vybrané'),
            )

        if request.GET.get('prijem_vydej') not in (None, '', PrijemVydejChoice.VYDEJ):
            actions_to_remove.append('tisk_vyplnenych_karet_kontroly_kvality_kamionu_vydej_action')
            actions_to_remove.append('export_omega_action')
        for action in actions_to_remove:
            if action in actions:
                del actions[action]

        return actions

    def delete_selected_one(self, request, queryset):
        """
        Obálka pro akci smazání, která umožňuje smazat pouze jeden vybraný záznam.
        Pokud je vybráno více nebo méně záznamů, zobrazí chybovou zprávu.
        """
        count = queryset.count()
        if count != 1:
            self.message_user(request, f"Pro smazání vyberte právě jednu položku (vybráno: {count}).", messages.ERROR)
            return
        return admin_delete_selected(self, request, queryset)

    def get_action_choices(self, request, default_choices=models.BLANK_CHOICE_DASH):
        """Seskupení akcí kamionu do optgroup + formátování placeholderů.

        Skupiny:
        - Import / Příjem
        - Tisk karet
        - Tisk dokladů
        - Měření
        Ostatní (delete_selected) spadne do 'Ostatní'.
        """
        actions = self.get_actions(request)
        if not actions:
            return default_choices

        group_map = {
            'import_kamionu_action': 'Import / Příjem',
            'prijmout_kamion_action': 'Import / Příjem',
            'tisk_karet_beden_kamionu_action': 'Tisk karet',
            'tisk_karet_bedny_a_kontroly_kamionu_action': 'Tisk karet',
            'tisk_karet_kontroly_kvality_kamionu_action': 'Tisk karet',
            'tisk_vyplnenych_karet_kontroly_kvality_kamionu_vydej_action': 'Tisk karet',
            'tisk_dodaciho_listu_kamionu_action': 'Tisk dokladů',
            'tisk_proforma_faktury_kamionu_action': 'Tisk dokladů',
            'export_omega_action': 'Tisk dokladů',
            'tisk_protokolu_kamionu_vydej_action': 'Tisk dokladů',
            'tisk_vazniho_seznamu_kamionu_action': 'Tisk dokladů',
            'tisk_prehledu_zakazek_kamionu_action': 'Měření',
            'tisk_karty_kontroly_prohybu_kamionu_action': 'Měření',  
            'zadat_mereni_action': 'Měření',          
            'import_chemickych_mereni_action': 'Měření',
        }
        order = ['Import / Příjem', 'Tisk karet', 'Tisk dokladů', 'Měření']
        grouped = {g: [] for g in order}

        for name, (_func, _action_name, desc) in actions.items():
            group = group_map.get(name, 'Ostatní')
            text = str(desc) if desc is not None else ''
            if '%(verbose_name' in text:
                try:
                    text = text % {
                        'verbose_name': self.model._meta.verbose_name,
                        'verbose_name_plural': self.model._meta.verbose_name_plural,
                    }
                except Exception:
                    logger.warning("Nepodařilo se naformátovat popis admin akce v KamionAdmin.get_action_choices.", exc_info=True)
                    pass
            grouped.setdefault(group, []).append((name, text))

        choices = [default_choices[0]]
        for g in order + [g for g in grouped.keys() if g not in order]:
            opts = grouped.get(g)
            if opts:
                # Přidat skupinu akcí bez řazení akcí uvnitř skupiny
                choices.append((g, opts))
                # # Seřadit akce podle názvu                
                # choices.append((g, sorted(opts, key=lambda x: x[1].lower())))
        return choices

    def get_urls(self):
        """
        Přidá vlastní URL pro import zakázek do kamionu.
        """
        urls = super().get_urls()
        custom_urls = [
            path('<path:object_id>/zadani-mereni/', self.admin_site.admin_view(self.zadani_mereni_view), name='orders_kamion_zadani_mereni'),
            path('import-zakazek/', self.admin_site.admin_view(self.import_view), name='import_zakazek_beden'),
        ]
        return custom_urls + urls

    def zadani_mereni_view(self, request, object_id):
        """Zobrazí a zpracuje formulář pro zadání měření zakázek kamionu výdej."""
        kamion = self.get_object(request, object_id)
        changelist_url = reverse('admin:orders_kamion_changelist')

        if kamion is None:
            self.message_user(request, _("Kamión nebyl nalezen."), messages.ERROR)
            return redirect(changelist_url)

        if kamion.prijem_vydej != KamionChoice.VYDEJ:
            self.message_user(request, _("Akce je dostupná pouze pro kamión výdej."), messages.ERROR)
            return redirect(kamion.get_admin_url())

        if not request.user.has_perm('orders.change_mereni_zakazky'):
            self.message_user(request, _("Nemáte oprávnění upravovat měření zakázky."), messages.ERROR)
            return redirect(kamion.get_admin_url())

        queryset = kamion.zakazky_vydej.all().select_related('kamion_prijem').order_by('id')
        MeasurementFormSet = modelformset_factory(Zakazka, form=ZakazkaMeasurementForm, extra=0)

        if request.method == 'POST':
            formset = MeasurementFormSet(request.POST, queryset=queryset)
            if formset.is_valid():
                formset.save()
                self.message_user(request, _("Měření zakázek bylo uloženo."), messages.SUCCESS)
                return redirect(kamion.get_admin_url())
            self.message_user(request, _("Zadaná data obsahují chyby. Opravte je prosím."), messages.ERROR)
        else:
            formset = MeasurementFormSet(queryset=queryset)

        context = {
            **self.admin_site.each_context(request),
            'opts': self.model._meta,
            'original': kamion,
            'camion': kamion,
            'formset': formset,
            'media': self.media + formset.media,
            'title': _("Zadat / upravit měření kamionu výdej"),
            'back_url': kamion.get_admin_url(),
            'changelist_url': changelist_url,
        }
        return render(request, 'admin/orders/kamion/zadani_mereni.html', context)
    
    def _render_import(self, request, form, kamion, preview, errors, warnings, tmp_token,
                       tmp_filename, title=None, status=200):
        context = {
            'form': form,
            'kamion': kamion,
            'preview': preview,
            'errors': errors,
            'warnings': warnings,
            'tmp_token': tmp_token,
            'tmp_filename': tmp_filename,
            'title': title or (f"Import zakázek pro kamion {kamion} z {kamion.datum.strftime('%d.%m.%Y')}" if kamion else "Import zakázek"),
        }
        return render(request, 'admin/import_zakazky.html', context, status=status)

    def _get_import_strategy(self, kamion) -> BaseImportStrategy:
        """
        Vrátí strategii importu podle zákazníka (zatím pouze EUR a SPX).
        Pro ostatní zákazníky vrací výchozí strategii, která nemá definovanou logiku.
        """
        try:
            zkratka = getattr(getattr(kamion, 'zakaznik', None), 'zkratka', None)
        except Exception:
            logger.warning("Nepodařilo se získat zkratku zákazníka pro volbu importní strategie.", exc_info=True)
            zkratka = None
        match zkratka:
            case 'EUR':
                return EURImportStrategy()
            case 'SPX':
                return SPXImportStrategy()
            case _:
                return BaseImportStrategy()

    def import_view(self, request):
        """
        Zobrazí formulář pro import zakázek do kamionu a zpracuje nahraný soubor.
        Umožňuje importovat zakázky z Excel souboru a automaticky vytvoří bedny na základě dat v souboru.
        Zakázky jsou odděleny podle artiklu a šarže, přičemž každá unikátní kombinace tvoří jednu zakázku.
        Zatím funguje pouze pro kamiony EUR a SPX, ale je navrženo tak, aby bylo možné přidat další zákazníky
        s vlastními strategiemi importu.
        Strategie importu je určena na základě zkratky zákazníka kamionu a je implementována pomocí návrhového vzoru Strategy.
        1. Načte nahraný Excel soubor a zvaliduje jeho strukturu.
        2. Zobrazí náhled dat před samotným importem.
        3. Uloží zakázky a bedny do databáze, pokud uživatel potvrdí import bez chyb.
        4. Zobrazí chyby a varování během procesu importu.
        5. Umožní opakovaný import s novým souborem nebo zobrazení náhledu bez uložení.
        6. Používá dočasné soubory pro zpracování nahraných dat a správu relací uživatelů.
        7. Loguje klíčové události pro audit a sledování akcí uživatelů.
        8. Zajišťuje transakční integritu při ukládání dat do databáze.
        9. Validuje povinná pole před uložením zakázek.
        10. Poskytuje uživatelsky přívětivé rozhraní pro správu importu zakázek v administraci Django.
        11. Podporuje HTMX pro dynamické aktualizace části stránky bez nutnosti plného reloadu.
        12. Umožňuje přizpůsobení importní logiky pro různé zákazníky pomocí strategií.
        """
        kamion_id = request.GET.get("kamion")
        kamion = Kamion.objects.get(pk=kamion_id) if kamion_id else None
        errors: list[str] = []
        warnings: list[str] = []
        preview: list[dict] = []
        required_fields: list[str] = []

        strategy = self._get_import_strategy(kamion)

        if request.method == 'POST':
            logger.info(f"Uživatel {request.user} zahájil import zakázek pro kamion {kamion}.")
            form = ImportZakazekForm(request.POST, request.FILES)
            if form.is_valid():
                file = form.cleaned_data.get('file')
                tmp_token = request.POST.get('tmp_token')
                tmp_filename = None
                is_htmx = False
                preview_only = False
                # Validace pouze nového uploadu
                if file:
                    errors = utilita_validate_excel_upload(file)
                    if errors:
                        return self._render_import(
                            request, form, kamion, preview, errors, warnings, tmp_token, tmp_filename
                        )
                # Zpracování souboru    
                try:
                    # Vyber zdroj souboru – nový upload nebo dočasný soubor z náhledu
                    try:
                        tmp_map = request.session.get('import_tmp_files', {})
                    except Exception:
                        tmp_map = {}
                    saved_path = None
                    excel_stream = None

                    if file:
                        token = str(uuid.uuid4())
                        saved_path = default_storage.save(f"tmp/imports/{token}.xlsx", file)
                        tmp_map[token] = {'path': saved_path, 'name': file.name}
                        try:
                            request.session['import_tmp_files'] = tmp_map
                            request.session.modified = True
                        except Exception:
                            logger.warning("Nepodařilo se uložit mapu dočasných importních souborů do session.", exc_info=True)
                            pass
                        tmp_token = token
                        tmp_filename = file.name
                        excel_stream = default_storage.open(saved_path, 'rb')
                        preview_only = True
                    else:
                        if tmp_token and tmp_token in tmp_map:
                            saved_path = tmp_map[tmp_token]['path']
                            tmp_filename = tmp_map[tmp_token]['name']
                            excel_stream = default_storage.open(saved_path, 'rb')
                        else:
                            errors.append("Nebyl poskytnut žádný soubor k importu.")
                            return self._render_import(
                                request, form, kamion, preview, errors, warnings, tmp_token, tmp_filename
                            )
                        
                    try:
                        df, preview, parse_errors, parse_warnings, required_fields = strategy.parse_excel(
                            excel_stream, request, kamion
                        )
                        errors.extend(parse_errors)
                        warnings.extend(parse_warnings)
                    except NotImplementedError:
                        msg = "Strategie importu pro tohoto zákazníka není implementována."
                        logger.error(msg)
                        errors.append(msg)
                    finally:
                        # zavřít handle, pokud je z uloženého souboru
                        try:
                            if saved_path and excel_stream:
                                excel_stream.close()
                        except Exception:
                            logger.warning("Nepodařilo se zavřít stream importovaného souboru.", exc_info=True)
                            pass

                    # Pokud jsou chyby po parsování, zobrazit náhled a chyby (bez uložení)
                    if errors:
                        if is_htmx and request.POST.get('preview'):
                            return render(request, 'admin/_import_zakazky_preview.html', {
                                'preview': preview,
                                'errors': errors,
                                'warnings': warnings,
                                'tmp_token': tmp_token,
                                'tmp_filename': tmp_filename,
                            })
                        return self._render_import(
                            request, form, kamion, preview, errors, warnings, tmp_token, tmp_filename
                        )

                    # Náhled po uploadu – bez uložení
                    if preview_only:
                        if not preview and not errors:
                            warnings.append("Náhled je prázdný. Zkontrolujte prosím, že soubor obsahuje očekávaná data.")
                        try:
                            messages.info(request, "Zobrazen náhled importu. Data zatím nebyla uložena.")
                        except Exception:
                            logger.warning("Nepodařilo se zobrazit informační zprávu o náhledu importu.", exc_info=True)
                            pass
                        return self._render_import(
                            request, form, kamion, preview, errors, warnings, tmp_token, tmp_filename
                        )

                    # Uložení záznamů
                    with transaction.atomic():
                        zakazky_cache = {}
                        for _, row in df.iterrows():

                            # Kontrola zda všechna povinná pole jsou vyplněna
                            if not required_fields:
                                required_fields = strategy.get_required_fields()
                            for field in required_fields:
                                if pd.isna(row[field]):
                                    logger.error(f"Chyba: Povinné pole '{field}' nesmí být prázdné.")
                                    raise ValueError(f"Chyba: Povinné pole '{field}' nesmí být prázdné.")

                            cache_key = strategy.get_cache_key(row)

                            if cache_key not in zakazky_cache:
                                zakazka_kwargs = strategy.map_row_to_zakazka_kwargs(row, kamion, warnings)
                                zakazky_cache[cache_key] = Zakazka.objects.create(**zakazka_kwargs)

                            bedna_kwargs = strategy.map_row_to_bedna_kwargs(row)
                            Bedna.objects.create(
                                zakazka=zakazky_cache[cache_key],
                                **bedna_kwargs,
                            )

                    logger.info(f"Uživatel {request.user} úspěšně uložil zakázky a bedny pro kamion {kamion}.")
                    # pokud se importovalo z dočasného souboru, uklidit
                    if 'tmp_token' in locals() and tmp_token:
                        try:
                            tmp_map = request.session.get('import_tmp_files', {})
                        except Exception:
                            logger.warning("Nepodařilo se načíst mapu dočasných importních souborů ze session.", exc_info=True)
                            tmp_map = {}
                        info = tmp_map.pop(tmp_token, None)
                        if info and info.get('path'):
                            try:
                                default_storage.delete(info['path'])
                            except Exception:
                                logger.warning("Nepodařilo se smazat dočasný importní soubor po dokončení importu.", exc_info=True)
                                pass
                        try:
                            request.session['import_tmp_files'] = tmp_map
                            request.session.modified = True
                        except Exception:
                            logger.warning("Nepodařilo se aktualizovat session po úklidu dočasného importního souboru.", exc_info=True)
                            pass
                    for w in warnings:
                        try:
                            messages.warning(request, w)
                        except Exception:
                            logger.warning("Nepodařilo se zobrazit varování po importu zakázek.", exc_info=True)
                            pass
                    try:
                        self.message_user(request, "Import proběhl úspěšně.", messages.SUCCESS)
                    except Exception:
                        logger.warning("Nepodařilo se zobrazit úspěšnou zprávu po importu zakázek.", exc_info=True)
                        pass
                    return redirect("..")

                except Exception as e:
                    logger.error(f"Chyba při importu zakázek pro kamion {kamion}: {e}")
                    try:
                        self.message_user(request, f"Chyba při importu: {e}", messages.ERROR)
                    except Exception:
                        logger.warning("Nepodařilo se zobrazit chybovou zprávu po selhání importu zakázek.", exc_info=True)
                        pass
                    return redirect("..")
        # Pro GET request zobrazí prázdný formulář pro import
        else:
            logger.info(f"Uživatel {request.user} otevřel formulář pro import zakázek do kamionu {kamion}.")
            form = ImportZakazekForm()
        return self._render_import(
            request, form, kamion, preview, errors, warnings, None, None
        )
    
    def save_formset(self, request, form, formset: BaseInlineFormSet, change):
        """
        Uloží inline formuláře pro zakázky kamionu a vytvoří bedny na základě zadaných dat.
        Při úpravách stávajícího kamionu, který už obsahuje zakázky, se pouze uloží všechny změny do databáze bez vytvoření beden.
        """
        # Zajistit existenci atributů používaných admin utilitou construct_change_message
        for _attr in ("new_objects", "changed_objects", "deleted_objects"):
            if not hasattr(formset, _attr):
                setattr(formset, _attr, [])

        try:
            fk_name = getattr(getattr(formset, "fk", None), "name", None)

            # Pokud inline nepracuje s kamionem příjem, ukládá se standardně bez automatického vytváření beden.
            if fk_name is not None and fk_name != 'kamion_prijem':
                formset.save()
                return

            # Úprava stávajícího kamionu s již existujícími zakázkami - pouze uloží změny
            if change and formset.instance.zakazky_prijem.exists():
                formset.save()
            # Při vytvoření nového kamionu nebo při přidání zakázek do prázdného kamionu se zpracují inline formuláře pro zakázky a vytvoří se případně automaticky bedny        
            else:
                # Uloží se inline formuláře bez okamžitého zápisu do DB
                zakazky = formset.save(commit=False)

                for inline_form, zakazka in zip(formset.forms, zakazky):
                    # Uloží se zakázka a připojí se k právě vytvořenému kamionu                
                    zakazka.kamion_prijem = form.instance
                    zakazka.save()

                    # Ulož M2M vazby pro tento formulář (pokud nějaké jsou)
                    if hasattr(inline_form, 'save_m2m'):
                        try:
                            inline_form.save_m2m()
                        except Exception:
                            logger.warning("Nepodařilo se uložit M2M vazby v inline formuláři zakázky.", exc_info=True)
                            pass

                    # Získání dodatečných hodnot z vlastního formuláře zakázky (bezpečné převody z None)
                    celkova_hmotnost = inline_form.cleaned_data.get("celkova_hmotnost")
                    celkove_mnozstvi = inline_form.cleaned_data.get("celkove_mnozstvi")
                    pocet_beden = inline_form.cleaned_data.get("pocet_beden")
                    tara = inline_form.cleaned_data.get("tara")
                    material = inline_form.cleaned_data.get("material")
                    sarze = inline_form.cleaned_data.get("sarze")
                    # BooleanField nepřenáší False, když není zaškrtnuto -> může být None
                    odfosfatovat = bool(inline_form.cleaned_data.get("odfosfatovat") or False)

                    # Vytvoření beden zakázky, pokud je zadán počet beden 
                    if pocet_beden and pocet_beden > 0:
                        # Shromažďování varování pro jednu souhrnnou hlášku
                        warnings_for_order = []
                        # Pokud je zadána celková hmotnost, rozpočítá se na jednotlivé bedny, pro poslední bednu se použije
                        # zbytek hmotnosti po rozpočítání a zaokrouhlení
                        if celkova_hmotnost and celkova_hmotnost > 0:
                            # Zajistit Decimal (testy posílají int/float)
                            if not isinstance(celkova_hmotnost, Decimal):
                                try:
                                    celkova_dec = Decimal(str(celkova_hmotnost))
                                except Exception:
                                    celkova_dec = Decimal(celkova_hmotnost)
                            else:
                                celkova_dec = celkova_hmotnost
                            jednotkova = (celkova_dec / pocet_beden).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)
                            hodnoty = [jednotkova] * (pocet_beden - 1)
                            posledni = (celkova_dec - sum(hodnoty)).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)
                            hodnoty.append(posledni)
                        else:
                            hodnoty = [None] * pocet_beden
                            warnings_for_order.append("není zadána celková hmotnost - hmotnosti beden nebudou nastaveny")
                        # Pokud je zadáno celkové množství, rozpočítá se jednoduše na jednotlivé bedny, je to orientační hodnota
                        if celkove_mnozstvi and celkove_mnozstvi > 0:
                            mnozstvi_bedny = celkove_mnozstvi // pocet_beden
                        else:
                            mnozstvi_bedny = None
                            warnings_for_order.append("není zadáno celkové množství - množství v bednách nebude nastaveno")

                        if not (tara and tara > 0):
                            tara = None                        
                            warnings_for_order.append("není zadána hodnota v poli tára - tára nebude nastavena")

                        # Pokud vznikly varování, pošle se jedna souhrnnou hlášku
                        if warnings_for_order:
                            try:
                                messages.info(
                                    request,
                                    _(f"U zakázky {zakazka} {', '.join(warnings_for_order)}.")
                                )
                            except Exception:
                                logger.warning("Nepodařilo se zobrazit souhrnné varování pro zakázku při ukládání formsetu.", exc_info=True)
                                pass

                        for i in range(pocet_beden):
                            Bedna.objects.create(
                                zakazka=zakazka,
                                hmotnost=hodnoty[i],
                                tara=tara,
                                material=material,
                                sarze=sarze,
                                mnozstvi=mnozstvi_bedny,
                                odfosfatovat=odfosfatovat,
                                # cislo_bedny se dopočítá v metodě save() modelu Bedna
                            )

                    # Pokud není zadán počet beden, nevytváří se automaticky žádné bedny a dá se info
                    else:
                        messages.info(
                            request,
                            _(f"U zakázky {zakazka} je zadán počet beden nula, nebudou vytvořeny žádné bedny.")
                        )
                        logger.info(
                            _(f"U zakázky {zakazka} je zadán počet beden nula, nebudou vytvořeny žádné bedny.")
                        )

                    # Zaznamená nově vytvořenou zakázku pro change log
                    if zakazka not in formset.new_objects:
                        formset.new_objects.append(zakazka)

        except ProtectedError:
            # Uživatelsky přívětivá zpráva místo tracebacku
            try:
                messages.error(request, _("Zakázku nelze smazat: obsahuje bedny, které nejsou ve stavu NEPRIJATO."))
            except Exception:
                logger.warning("Nepodařilo se zobrazit zprávu o blokovaném mazání zakázky (ProtectedError).", exc_info=True)
                pass
            logger.warning("Mazání zakázky zablokováno (ProtectedError).")
            return


class BednaInline(admin.TabularInline):
    """
    Inline pro správu beden v rámci zakázky.
    Zobrazuje a umožňuje upravovat bedny patřící k zakázce.
    """
    model = Bedna
    form = BednaAdminForm
    extra = 0
    # další úprava zobrazovaných polí podle různých podmínek je v get_fields
    fields = ('cislo_bedny', 'behalter_nr', 'hmotnost', 'tara', 'brutto', 'mnozstvi', 'material', 'sarze', 'dodatecne_info',
              'dodavatel_materialu', 'vyrobni_zakazka', 'odfosfatovat', 'stav_bedny', 'tryskat', 'rovnat', 'zinkovat', 'poznamka',)
    readonly_fields = ('cislo_bedny',)
    show_change_link = True
    formfield_overrides = {
        models.CharField: {'widget': TextInput(attrs={'size': '12'})},  # default
        models.DecimalField: {
            'widget': TextInput(attrs={'size': '5'}),
            'localize': True
        },
        models.IntegerField: {'widget': TextInput(attrs={'size': '5'})},
    }

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('zakazka__kamion_prijem__zakaznik')

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """
        Přizpůsobení widgetů pro pole v administraci.
        """
        if db_field.name in ['stav_bedny', 'rovnat', 'tryskat', 'zinkovat']:
            formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
            existing = formfield.widget.attrs.get('style', '')
            formfield.widget.attrs['style'] = (existing + '; font-size: 11px;').strip('; ')
            return formfield
        if db_field.name == 'dodatecne_info':
            formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
            formfield.widget.attrs.update({'size': '30', 'style': 'font-size: 10px;'})
            return formfield
        if db_field.name == 'poznamka':
            formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
            formfield.widget.attrs.update({'size': '20', 'style': 'font-size: 10px;'})
            return formfield
        if db_field.name in ['dodavatel_materialu', 'behalter_nr']:
            formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
            formfield.widget.attrs.update({'size': '4'})
            return formfield

        if isinstance(db_field, models.ForeignKey):
            # Zruší zobrazení ikon pro ForeignKey pole v administraci, nepřidá RelatedFieldWidgetWrapper.
            formfield = self.formfield_for_foreignkey(db_field, request, **kwargs)
            # DŮLEŽITÉ: znovu obalit widget
            rel = db_field.remote_field
            formfield.widget = RelatedFieldWidgetWrapper(
                formfield.widget,
                rel,
                self.admin_site,
                can_add_related=False,
                can_change_related=False,
                can_delete_related=False,
                can_view_related=True,
            )
            return formfield
                    
        return super().formfield_for_dbfield(db_field, request, **kwargs)
    
    def get_fields(self, request, obj=None):
        """
        Vrací seznam polí, která se mají zobrazit ve formuláři Bednainline.

        - Pokud není obj (tj. add_view), vyloučí se pole `cislo_bedny`, protože se generuje automaticky.
        - Pokud je obj (tj. edit_view) a zákazník kamionu příjmu je 'ROT', vyloučí se pole `dodatecne_info`,
            `dodavatel_materialu` a `vyrobni_zakazka`.
        - Pokud je obj (tj. edit_view) a zákazník kamionu příjmu je SPX, vyloučí se pole `dodatecne_info` a
            `dodavatel_materialu`. 
        - Pokud je obj (tj. edit_view) a zákazník kamionu příjmu je 'SSH', 'SWG', 'HPM', 'FIS',
            vyloučí se pole `behalter_nr`, `dodatecne_info`, `dodavatel_materialu` a `vyrobni_zakazka`.
        - Pokud je obj (tj. edit_view) a všechny bedny zakázky mají vyplněné pole `tara` větší než nula, vyloučí se pole `brutto`.
        """
        fields = list(super().get_fields(request, obj))
        exclude_fields = []
        if obj:  # očekává se Zakazka (parent objekt inlinu)
            zakazka_inst = obj
            kamion_prijem = getattr(obj, 'kamion_prijem', None)
            zkratka = getattr(getattr(kamion_prijem, 'zakaznik', None), 'zkratka', None)
            if zkratka == 'ROT':
                exclude_fields.extend(['dodatecne_info', 'dodavatel_materialu', 'vyrobni_zakazka'])
            elif zkratka == 'SPX':
                exclude_fields.extend(['dodatecne_info', 'dodavatel_materialu'])
            elif zkratka in ('SSH', 'SWG', 'HPM', 'FIS'):
                exclude_fields.extend(['behalter_nr', 'dodatecne_info', 'dodavatel_materialu', 'vyrobni_zakazka'])

            # Pokud všechny bedny zakázky mají vyplněnou taru větší než nula, vyloučit brutto
            if zakazka_inst and hasattr(zakazka_inst, 'bedny') and zakazka_inst.bedny.exists():
                if not zakazka_inst.bedny.exclude(tara__gt=0).exists():
                    exclude_fields.append('brutto')
        else:  # add view
            exclude_fields.append('cislo_bedny')
        return [f for f in fields if f not in exclude_fields]

    def has_change_permission(self, request, obj=None):
        """
        Přizpůsobení oprávnění pro změnu inline Bedna.
        - Pokud je zakázka expedována a uživatel nemá oprávnění, zakáže se možnost změny.
        """
        if obj and obj.expedovano and not request.user.has_perm('orders.change_expedovana_bedna'):
            return False
        return super().has_change_permission(request, obj)
    
    def get_formset(self, request, obj=None, **kwargs):
        """
        Přizpůsobení formsetu pro inline Bedna.
        - Pokud je bedna pozastavena a uživatel má příslušná oprávnění, dojde pouze k vizuálnímu zvýraznění polí.
        - Pokud je bedna pozastavena a uživatel nemá oprávnění, zakáže se možnost změny polí.
        """
        Formset = super().get_formset(request, obj, **kwargs)

        class CustomFormset(Formset):
            def __init__(self_inner, *args, **kwargs):
                super().__init__(*args, **kwargs)
                for form in self_inner.forms:
                    bedna = form.instance
                    if bedna.pozastaveno:
                        for field_name, field in form.fields.items():
                            # Vizuální zvýraznění pozastavených polí
                            try:
                                existing = field.widget.attrs.get('class', '')
                                field.widget.attrs['class'] = (existing + ' paused-row').strip()
                            except Exception:
                                logger.warning("Nepodařilo se nastavit CSS třídu pro pozastavený řádek v BednaInline.", exc_info=True)
                                pass
                            if not request.user.has_perm('orders.change_pozastavena_bedna'):
                                # Pole DELETE se dá disabled pouze pokud je bedna v stavu NEPRIJATO,
                                # protože dále v kódu se disablují pole DELETE pro všechny bedny mimo stav NEPRIJATO
                                if field_name == 'DELETE' and bedna.pk and bedna.stav_bedny != StavBednyChoice.NEPRIJATO:
                                    continue
                                # Hidden pole se přeskočí, jinak by zmizela hodnota ID bedny a nastala chyba při uložení
                                if field.widget.is_hidden:
                                    continue
                                field.required = False
                                field.disabled = True

                    delete_field = form.fields.get('DELETE')
                    if delete_field and bedna.pk and bedna.stav_bedny != StavBednyChoice.NEPRIJATO:
                        delete_field.disabled = True
                        delete_field.initial = False
                        delete_field.help_text = _('Mazání je povoleno pouze pro bedny ve stavu NEPRIJATO.')

        return CustomFormset
    

@admin.register(Zakazka)
class ZakazkaAdmin(HistoryViewOnlyAdmin):
    """
    Správa zakázek v administraci.
    Umožňuje správu zakázek, jejich inline beden, tisk karet beden a kontroly kvality,
    expedici zakázek a další akce.
    """
    # Použité inline, formuláře a akce
    inlines = [BednaInline]
    form = ZakazkaAdminForm
    actions = [tisk_karet_beden_zakazek_action, tisk_karet_kontroly_kvality_zakazek_action, expedice_zakazek_action,
               vratit_zakazky_z_expedice_action, expedice_zakazek_kamion_action, prijmout_zakazku_action,
               tisk_vyplnenych_karet_kontroly_kvality_zakazek_action]

    # Parametry pro zobrazení detailu v administraci
    exclude = ('tvrdost_povrchu', 'tvrdost_jadra', 'ohyb', 'krut', 'hazeni')    
    readonly_fields = ('expedovano', 'get_komplet', 'puvodni_zakazka')
    autocomplete_fields = ('predpis',)
    
    # Parametry pro zobrazení seznamu v administraci
    list_display = ('artikl', 'get_datum_prijem', 'kamion_prijem_link', 'kamion_vydej_link', 'get_prumer', 'get_delka_int', 'predpis_link',
                    'typ_hlavy_link', 'get_skupina_TZ', 'get_celozavit', 'get_zkraceny_popis', 'priorita', 'get_odberatel',
                    'hmotnost_zakazky_k_expedici_brutto', 'pocet_beden_k_expedici', 'celkovy_pocet_beden', 'get_komplet',)
    list_display_links = ('artikl',)
    # list_editable = nastavováno dynamicky v get_list_editable
    list_select_related = ("kamion_prijem", "kamion_vydej")
    search_fields = ('artikl',)
    search_help_text = "Dle artiklu"
    list_filter = (ZakaznikZakazkyFilter, SklademZakazkaFilter, OdberatelFilter, KompletZakazkaFilter, PrioritaZakazkyFilter,
                   CelozavitZakazkyFilter, TypHlavyZakazkyFilter,)
    ordering = ('id',)
    # Výchozí date_hierarchy pro povolení lookupů; skutečně se přepíná dynamicky v get_date_hierarchy
    date_hierarchy = 'kamion_prijem__datum'
    list_per_page = 25
    show_full_result_count = False
    formfield_overrides = {
        models.CharField: {'widget': TextInput(attrs={ 'size': '30'})},
        models.DecimalField: {
            'widget': TextInput(attrs={ 'size': '8'}),
            'localize': True
        },
        models.BooleanField: {'widget': RadioSelect(choices=[(True, 'Ano'), (False, 'Ne')])}
    }

    # Parametry pro zobrazení historie v administraci
    history_list_display = ["id", "kamion_prijem", "kamion_vydej", "artikl", "prumer", "delka", "predpis", "typ_hlavy", "popis", "priorita",]
    history_search_fields = ["kamion_prijem__zakaznik__nazev", "artikl", "prumer", "delka", "predpis", "typ_hlavy", "popis"]
    history_list_filter = ["kamion_prijem__zakaznik", "kamion_prijem__datum", "typ_hlavy"]
    history_list_per_page = 20

    class Media:
        js = (
            'orders/js/zakazky_hmotnost_sum.js',
            'orders/js/admin_actions_target_blank.js',
            'orders/js/changelist_dirty_guard.js',
            )
        css = {
            'all': ('orders/css/admin_paused_rows.css', 'orders/css/admin_changelist_filters_scroll.css')
        }

    # --- UX blokace mazání zakázky ---
    def _delete_blockers(self, obj):
        """Vrátí seznam důvodů, proč nelze zakázku smazat (pokud obsahuje bedny mimo NEPRIJATO)."""
        reasons = []
        if not obj:
            return reasons
        non_neprijato = obj.bedny.exclude(stav_bedny=StavBednyChoice.NEPRIJATO).count() if obj.pk else 0
        total = obj.bedny.count() if obj.pk else 0
        if non_neprijato:
            reasons.append(
                f"Zakázku nelze smazat: obsahuje {non_neprijato} beden mimo stav NEPRIJATO (z celkem {total})."
            )
        return reasons

    def has_delete_permission(self, request, obj=None):
        """Skryje mazání na detailu u zakázky s bednami mimo NEPRIJATO."""
        if obj is not None and self._delete_blockers(obj):
            return False
        return super().has_delete_permission(request, obj)

    def delete_model(self, request, obj):
        """Blokuje smazání z detailu a vypíše důvody."""
        reasons = self._delete_blockers(obj)
        if reasons:
            for r in reasons:
                try:
                    messages.error(request, r)
                except Exception:
                    logger.warning("Nepodařilo se zobrazit chybovou zprávu při mazání zakázky (detail).", exc_info=True)
                    pass
            return
        return super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        """Při hromadném mazání smaže jen povolené a ostatní vypíše s důvodem."""
        allowed_ids = []
        blocked_info = []

        for obj in queryset:
            reasons = self._delete_blockers(obj)
            if reasons:
                blocked_info.append((obj, reasons))
            else:
                allowed_ids.append(obj.pk)

        if blocked_info:
            for obj, reasons in blocked_info:
                for r in reasons:
                    try:
                        messages.error(request, f"{obj}: {r}")
                    except Exception:
                        logger.warning("Nepodařilo se zobrazit chybovou zprávu při hromadném mazání zakázek.", exc_info=True)
                        pass

        if allowed_ids:
            super().delete_queryset(request, queryset.filter(pk__in=allowed_ids))
        # Pokud nic povoleno, jen končí s vypsanými hláškami

    def _get_priority_notification_recipients(self, request):
        recipients = set()
        configs = PriorityNotificationRecipient.objects.filter(active=True).prefetch_related('users', 'groups')
        for config in configs:
            recipients.update(config.users.filter(is_active=True))
            for group in config.groups.all():
                recipients.update(group.user_set.filter(is_active=True))

        if request and request.user in recipients:
            recipients.discard(request.user)

        return list(recipients)

    def _create_priority_notifications(self, request, obj):
        bedny = obj.bedny.filter(stav_bedny__in=STAV_BEDNY_KONTROLA_ZMENY_PRIORITY)
        if not bedny.exists():
            return

        recipients = self._get_priority_notification_recipients(request)
        if not recipients:
            return

        notifications = []
        priorita_text = obj.get_priorita_display()
        for bedna in bedny:
            message = (
                f"Zakázka {obj.artikl}: změna priority na {priorita_text}, "
                f"bedna {bedna.cislo_bedny} ve stavu {bedna.get_stav_bedny_display()}."
            )
            for recipient in recipients:
                notifications.append(
                    Notification(
                        recipient=recipient,
                        zakazka=obj,
                        bedna=bedna,
                        notif_type=Notification.NotificationType.PRIORITA,
                        message=message,
                        created_by=request.user if request else None,
                    )
                )

        Notification.objects.bulk_create(notifications)

    def save_model(self, request, obj, form, change):
        priorita_pred = None
        if change and obj.pk:
            priorita_pred = Zakazka.objects.filter(pk=obj.pk).values_list('priorita', flat=True).first()

        super().save_model(request, obj, form, change)

        if priorita_pred == PrioritaChoice.NIZKA and obj.priorita in (PrioritaChoice.STREDNI, PrioritaChoice.VYSOKA) or \
           priorita_pred == PrioritaChoice.STREDNI and obj.priorita == PrioritaChoice.VYSOKA:
            self._create_priority_notifications(request, obj)

    @admin.display(description='Předpis', ordering='predpis__id', empty_value='-')
    def predpis_link(self, obj):
        """
        Zobrazí odkaz na předpis zakázky a umožní třídění podle hlavičky pole.
        Pokud není předpis připojen, vrátí prázdný řetězec.
        """
        if obj.predpis:
            return format_html('<a href="{}">{}</a>', obj.predpis.get_admin_url(), obj.predpis.nazev)
        
    @admin.display(description='Délka', ordering='delka', empty_value='-')
    def get_delka_int(self, obj):
        """
        Zobrazí délku zakázky jako celé číslo (oříznuté číslice za čárkou) a umožní třídění podle hlavičky pole.
        Předá hodnotu jako html s typem textu bold.
        Pokud není délka připojena, vrátí prázdný řetězec.
        """
        if obj.delka is not None:
            return format_html('<strong>{}</strong>', int(obj.delka.to_integral_value(rounding=ROUND_DOWN)))
        return '-'
    
    @admin.display(description='Ø', ordering='prumer', empty_value='-')
    def get_prumer(self, obj):
        """
        Zobrazí průměr zakázky a umožní třídění podle hlavičky pole.
        Předá hodnotu jako html s typem textu bold.
        Pokud není průměr připojen, vrátí prázdný řetězec.
        """
        if obj.prumer is not None:
            return format_html('<strong>{}</strong>', obj.prumer)
        return '-'
        
    @admin.display(description='Dat. příjem', ordering='kamion_prijem__datum', empty_value='-')
    def get_datum_prijem(self, obj):
        """
        Zobrazí datum kamionu příjmu, ke kterému zakázka patří, a umožní třídění podle hlavičky pole.
        Pokud není kamion příjmu připojen, vrátí prázdný řetězec.
        """
        if obj.kamion_prijem:
            return obj.kamion_prijem.datum.strftime('%y-%m-%d')
        return '-'

    @admin.display(description='Dat. výdej', ordering='kamion_vydej__datum', empty_value='-')
    def get_datum_vydej(self, obj):
        """
        Zobrazí datum kamionu výdeje, ke kterému zakázka patří, a umožní třídění podle hlavičky pole.
        Pokud není kamion výdeje připojen, vrátí prázdný řetězec.
        """
        if obj.kamion_vydej:
            return obj.kamion_vydej.datum.strftime('%y-%m-%d')
        return '-'

    @admin.display(description='TZ', ordering='predpis__skupina', empty_value='-')
    def get_skupina_TZ(self, obj):
        """
        Zobrazí skupinu tepelného zpracování zakázky a umožní třídění podle hlavičky pole.
        Vrátí html číslo s barvou podle skupiny - BARVA_SKUPINY_TZ.
        """
        barva = BARVA_SKUPINY_TZ[obj.predpis.skupina] if obj.predpis and obj.predpis.skupina in BARVA_SKUPINY_TZ else ''
        if obj.predpis and obj.predpis.skupina:
            return mark_safe(
                f'<span style="color: {barva["text"]}; background-color: {barva["pozadi"]}; padding: 0.1rem 0.35rem; border-radius: 0.25rem; display: inline-block;">'
                f"{obj.predpis.skupina}"
                "</span>"
            )            
        return '-'

    @admin.display(boolean=True, description='VG', ordering='celozavit')
    def get_celozavit(self, obj):
        """
        Zobrazí boolean, jestli je vrut celozávitový a umožní třídění podle hlavičky pole.
        """
        return obj.celozavit
    
    @admin.display(description='Povrch', ordering='povrch', empty_value='-')
    def get_povrch(self, obj):
        """
        Zobrazí povrch zakázky a umožní třídění podle hlavičky pole.
        """
        if obj.povrch:
            return obj.povrch
        return '-'

    @admin.display(description='Odběratel', ordering='odberatel__zkraceny_nazev', empty_value='-')
    def get_odberatel(self, obj):
        """
        Zobrazí určeného odběratele zakázky a umožní třídění podle hlavičky pole.
        """
        if obj.odberatel and obj.odberatel.zkraceny_nazev:
            return obj.odberatel.zkraceny_nazev
        elif obj.odberatel:
            return obj.odberatel.nazev
        return '-'
    
    @admin.display(description='Hlava', ordering='typ_hlavy', empty_value='-')
    def typ_hlavy_link(self, obj):
        """
        Zobrazí typ hlavy a umožní třídění podle hlavičky pole.
        """
        if obj.typ_hlavy:
            return format_html('<a href="{}">{}</a>', obj.typ_hlavy.get_admin_url(), obj.typ_hlavy.nazev)

    @admin.display(description="Popis zkr.", ordering='popis')
    def get_zkraceny_popis(self, obj):
        """
        Zobrazí zkrácený popis zakázky (první část před čísly) s tooltipem celého popisu
        a umožní třídění podle hlavičky pole.
        """        
        return format_html('<span title="{}">{}</span>', obj.popis, obj.zkraceny_popis)        

    @admin.display(description='Brutto k exp.')
    def hmotnost_zakazky_k_expedici_brutto(self, obj):
        """
        Vrátí součet brutto hmotnosti (hmotnost + tara) všech beden se stavem 'K expedici' v dané zakázce.
        Výsledek je zaokrouhlen na 0.1 a umožňuje třídění v Django adminu.
        """
        bedny = obj.bedny.filter(stav_bedny=StavBednyChoice.K_EXPEDICI)
        brutto = sum((bedna.hmotnost or 0) + (bedna.tara or 0) for bedna in bedny)

        return brutto.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP) if brutto else Decimal('0.0')

    @admin.display(description='Beden')
    def celkovy_pocet_beden(self, obj):
        """
        Vrací počet beden v zakázce a umožní třídění podle hlavičky pole.
        """
        return obj.bedny.count() if obj.bedny.exists() else 0
    
    @admin.display(description='K exp.')
    def pocet_beden_k_expedici(self, obj):
        """
        Vrátí počet beden se stavem 'K expedici' v dané zakázce a umožní třídění podle hlavičky pole.
        """
        return obj.bedny.filter(stav_bedny=StavBednyChoice.K_EXPEDICI).count() if obj.bedny.exists() else 0

    @admin.display(description='Kam. příjem', ordering='kamion_prijem__id', empty_value='-')
    def kamion_prijem_link(self, obj):
        """
        Vytvoří odkaz na detail kamionu příjmu, ke kterému zakázka patří a umožní třídění podle hlavičky pole.
        """
        if obj.kamion_prijem:
            return format_html('<a href="{}">{}</a>', obj.kamion_prijem.get_admin_url(), obj.kamion_prijem)

    @admin.display(description='Kam. výdej', ordering='kamion_vydej__id', empty_value='-')
    def kamion_vydej_link(self, obj):
        """
        Vytvoří odkaz na detail kamionu výdeje, ke kterému zakázka patří a umožní třídění podle hlavičky pole.
        """
        if obj.kamion_vydej:
            return format_html('<a href="{}">{}</a>', obj.kamion_vydej.get_admin_url(), obj.kamion_vydej)

    @admin.display(description='Komplet')
    def get_komplet(self, obj):
        '''
        Pokud není objekt (zakázka) uložen nebo neobsahuje bedny, vrátí '➖'.
        Pokud jsou všechny bedny v zakázce k_expedici nebo expedovano, vrátí ✔️.
        Pokud je alespoň jedna bedna v zakázce k expedici, vrátí ⏳.
        Pokud není žádná bedna v zakázce k expedici, vrátí ❌.
        '''
        if not obj.pk or not obj.bedny.exists():
            return '➖'

        if all(bedna.stav_bedny in (StavBednyChoice.K_EXPEDICI, StavBednyChoice.EXPEDOVANO) for bedna in obj.bedny.all()):
            return "✔️"
        elif any(bedna.stav_bedny == StavBednyChoice.K_EXPEDICI for bedna in obj.bedny.all()):
            return "⏳"
        return "❌"

    def has_change_permission(self, request, obj=None):
        """
        Kontrola oprávnění pro změnu zakázky, v případě expedované zakázky nelze měnit, pokud nemá uživatel oprávnění.
        """
        if obj and obj.expedovano and not request.user.has_perm('orders.change_expedovana_zakazka'):
            return False
        return super().has_change_permission(request, obj)      

    def get_fieldsets(self, request, obj=None):
        """
        Vytváří pole pro zobrazení v administraci na základě toho, zda se jedná o editaci nebo přidání, případně zda je zakázka expedovaná.
        """
        if obj:  # editace stávajícího záznamu
            if obj.expedovano:
                # Pokud je zakázka expedovaná, kvůli has_permission v modelu ZakazkaAdmin nelze měnit, zobrazí i kamion výdej
                my_fieldsets = [
                    ('Expedovaná zakázka:', {
                        'fields': ['kamion_prijem', 'kamion_vydej', 'artikl', 'puvodni_zakazka', 'typ_hlavy', 'celozavit', 'prumer', 'delka', 'predpis',
                                   'priorita', 'popis', 'odberatel', 'get_komplet', 'expedovano'],
                        'description': 'Zakázka je expedovaná a nelze ji měnit.',
                    }),
                ]
            else:  # Pokud zakázka není expedovaná, zobrazí se základní pole pro editaci
                my_fieldsets = [
                    ('Zakázka skladem:', {
                        'fields': ['kamion_prijem', 'artikl', 'puvodni_zakazka', 'typ_hlavy', 'celozavit', 'prumer', 'delka', 'predpis',
                                   'priorita', 'popis', 'odberatel', 'get_komplet', 'expedovano'],
                    }),
                ]
               
            # Pokud je zákazník Eurotec, přidá speciální pole pro zobrazení
            if obj.kamion_prijem.zakaznik.zkratka == 'EUR':
                my_fieldsets.append(                  
                    ('Pouze pro Eurotec:', {
                        'fields': ['vrstva', 'povrch', 'prubeh'],
                        'description': 'Pro Eurotec musí být vyplněno: Tloušťka vrstvy, povrchová úprava a průběh.',
                    }),
                )

            return my_fieldsets

        else:  # přidání nového záznamu
            return [
                ('Příjem zakázky na sklad:', {
                    'fields': ['kamion_prijem', 'artikl', 'typ_hlavy', 'celozavit','prumer', 'delka', 'predpis', 'priorita', 'popis', 'odberatel', 'get_komplet',],
                    'description': 'Přijímání zakázky z kamiónu na sklad, pokud ještě není kamión v systému, vytvořte ho pomocí ikony ➕ u položky Kamión.',
                }), 
                ('Pouze pro Eurotec:', {
                    'fields': ['vrstva', 'povrch', 'prubeh'],
                    'classes': ['collapse'],
                    'description': 'Pro Eurotec musí být vyplněno: Tloušťka vrstvy, Povrchová úprava a Průběh.',
                }),                 
            ]                    
        
    def get_readonly_fields(self, request, obj = None):
        """
        Přizpůsobí readonly_fields podle toho, zda je zakázka expedovaná.
        Pokud je zakázka expedovaná a uživatel má oprávnění 'orders.change_expedovana_zakazka',
        přidají se další pole jako readonly, kvůli případným vzniklým nekonzistencím po změně těchto polí.
        """
        current_readonly_fields = list(super().get_readonly_fields(request, obj))
        added_readonly_fields = []
        if obj and obj.expedovano:
            added_readonly_fields = ['kamion_prijem', 'kamion_vydej',]
        return current_readonly_fields + added_readonly_fields        
   
    def get_actions(self, request):
        """
        Přizpůsobí dostupné akce v administraci podle filtru stavu bedny.
        Standardně jsou dostupné všechny akce:
        actions = [tisk_karet_beden_zakazek_action, tisk_karet_kontroly_kvality_zakazek_action, expedice_zakazek_action,
        vratit_zakazky_z_expedice_action, expedice_zakazek_kamion_action]        
        Pokud není filtr skladem nastaven, odeberou se akce pro expedici a vrácení z expedice.
        Pokud je filtr skladem nastaven na NEPRIJATO, odeberou se akce pro expedici a vrácení z expedice.
        Pokud je filtr skladem nastaven na BEZ_BEDEN, odeberou se akce pro expedici, vrácení z expedice a příjem zakázky.
        Pokud je filtr skladem nastaven na EXPEDOVANO, odeberou se akce pro expedici, vrácení z expedice a příjem zakázky, a také možnost hromadného mazání.
        Pokud je filtr skladem nastaven na PO_EXSPIRACI, odeberou se akce pro vrácení z expedice a příjem zakázky, a také možnost hromadného mazání.
        """
        actions = super().get_actions(request)
        actions_to_remove = []

        if request.method == "GET":
            skladem = request.GET.get('skladem', None)
            if not skladem:
                actions_to_remove = [
                    'vratit_zakazky_z_expedice_action', 'delete_selected'
                ]
            else:
                if skladem == SklademZakazkyChoice.NEPRIJATO:
                    actions_to_remove = [
                        'vratit_zakazky_z_expedice_action', 'expedice_zakazek_kamion_action',
                        'expedice_zakazek_action'
                    ]
                elif skladem == SklademZakazkyChoice.BEZ_BEDEN:
                    actions_to_remove = [
                        'tisk_karet_beden_zakazek_action', 'tisk_karet_kontroly_kvality_zakazek_action',
                        'vratit_zakazky_z_expedice_action', 'expedice_zakazek_kamion_action',
                        'expedice_zakazek_action', 'prijmout_zakazku_action'
                    ]
                elif skladem == SklademZakazkyChoice.EXPEDOVANO:
                    actions_to_remove = [
                        'expedice_zakazek_action', 'expedice_zakazek_kamion_action', 'prijmout_zakazku_action',
                        'delete_selected'
                    ]
                elif skladem == SklademZakazkyChoice.PO_EXSPIRACI:
                    actions_to_remove = [
                        'vratit_zakazky_z_expedice_action', 'prijmout_zakazku_action', 'delete_selected'
                    ]
                else:
                    actions_to_remove = ['tisk_karet_beden_zakazek_action', 'tisk_karet_kontroly_kvality_zakazek_action',
                        'vratit_zakazky_z_expedice_action', 'expedice_zakazek_kamion_action',
                        'expedice_zakazek_action', 'prijmout_zakazku_action', 'delete_selected'
                        ]

        if 'tisk_karet_kontroly_kvality_zakazek_action' in actions_to_remove:
            actions_to_remove.append('tisk_vyplnenych_karet_kontroly_kvality_zakazek_action')
        for action in actions_to_remove:
            if action in actions:
                del actions[action]

        return actions

    def get_action_choices(self, request, default_choices=models.BLANK_CHOICE_DASH):
        """
        Seskupení akcí zakázek do optgroup a formátování placeholderů.
        Skupiny:
        - Příjem
        - Tisk / Export
        - Expedice
        Ostatní akce (např. delete_selected) spadnou do 'Ostatní'.
        """
        actions = self.get_actions(request)
        if not actions:
            return default_choices

        group_map = {
            'prijmout_zakazku_action': 'Příjem',
            'tisk_karet_beden_zakazek_action': 'Tisk',
            'tisk_karet_kontroly_kvality_zakazek_action': 'Tisk',
            'tisk_vyplnenych_karet_kontroly_kvality_zakazek_action': 'Tisk',
            'expedice_zakazek_action': 'Expedice',
            'expedice_zakazek_kamion_action': 'Expedice',
            'vratit_zakazky_z_expedice_action': 'Expedice',
        }
        order = ['Příjem','Tisk', 'Expedice']
        grouped = {g: [] for g in order}

        for name, (_func, _action_name, desc) in actions.items():
            group = group_map.get(name, 'Ostatní')
            text = str(desc) if desc is not None else ''
            if '%(verbose_name' in text:
                try:
                    text = text % {
                        'verbose_name': self.model._meta.verbose_name,
                        'verbose_name_plural': self.model._meta.verbose_name_plural,
                    }
                except Exception:
                    logger.warning("Nepodařilo se naformátovat popis admin akce v ZakazkaAdmin.get_action_choices.", exc_info=True)
                    pass
            grouped.setdefault(group, []).append((name, text))

        choices = [default_choices[0]]
        for g in order + [g for g in grouped.keys() if g not in order]:
            opts = grouped.get(g)
            if opts:
                choices.append((g, sorted(opts, key=lambda x: x[1].lower())))
        return choices

    def get_list_display(self, request):
        """
        Přizpůsobení zobrazení sloupců v seznamu zakázek podle aktivního filtru.
        Pokud není aktivní filtr "skladem=SklademZakazkyChoice.EXPEDOVANO", odebere se sloupec kamion_vydej.
        Pokud je filtr "skladem=SklademZakazkyChoice.EXPEDOVANO", zobrazí se datum výdeje.
        """
        ld = list(super().get_list_display(request))
        skladem = request.GET.get('skladem')
        if skladem != SklademZakazkyChoice.EXPEDOVANO:
            if 'kamion_vydej_link' in ld:
                ld.remove('kamion_vydej_link')
            if 'get_datum_vydej' in ld:
                index = ld.index('get_datum_vydej')
                ld[index] = 'get_datum_prijem'
        else:
            if 'get_datum_prijem' in ld:
                index = ld.index('get_datum_prijem')
                ld[index] = 'get_datum_vydej'
        return ld

    def get_date_hierarchy(self, request):
        """Dynamicky přepne date_hierarchy podle filtru skladem."""
        if request is None:
            return 'kamion_prijem__datum'
        skladem = request.GET.get('skladem')
        if skladem == SklademZakazkyChoice.EXPEDOVANO:
            return 'kamion_vydej__datum'
        return 'kamion_prijem__datum'

    def lookup_allowed(self, key, value):
        """Povolí drilldown lookupy pro obě datové hierarchie (příjem/výdej)."""
        if key.startswith('kamion_prijem__datum__') or key.startswith('kamion_vydej__datum__'):
            return True
        return super().lookup_allowed(key, value)

    def get_changelist_instance(self, request):
        """Použije dynamickou date_hierarchy (z get_date_hierarchy)."""
        list_display = self.get_list_display(request)
        list_display_links = self.get_list_display_links(request, list_display)
        if self.get_actions(request):
            list_display = ['action_checkbox', *list_display]
        sortable_by = self.get_sortable_by(request)
        ChangeList = self.get_changelist(request)
        return ChangeList(
            request,
            self.model,
            list_display,
            list_display_links,
            self.get_list_filter(request),
            self.get_date_hierarchy(request),
            self.get_search_fields(request),
            self.get_list_select_related(request),
            self.list_per_page,
            self.list_max_show_all,
            self.list_editable,
            self,
            sortable_by,
            self.search_help_text,
        )
    # Prozatím vypnuto, při opětovné aktivaci aktivovat i test test_get_list_editable_by_filter
    # def get_list_editable(self, request):
    #     """
    #     Přizpůsobení zobrazení sloupců pro editaci v seznamu zakázek podle aktivního filtru.
    #     Pokud není aktivní filtr "skladem=SklademZakazkyChoice.EXPEDOVANO", přidá se do list_editable pole priorita.
    #     """
    #     if request.GET.get('skladem') != SklademZakazkyChoice.EXPEDOVANO:
    #         return ['priorita']
    #     return []
    #
    # def changelist_view(self, request, extra_context=None):
    #     """
    #     Přizpůsobení zobrazení seznamu zakázek podle aktivního filtru.
    #     """
    #     self.list_editable = self.get_list_editable(request)
    #     return super().changelist_view(request, extra_context)


@admin.register(Bedna)
class BednaAdmin(HistoryViewOnlyAdmin):
    """
    Admin pro model Bedna:
    
    - Detail/inline: BednaAdminForm (omezuje stavové volby dle instance).
    - Seznam (change_list): list_editable je nastavován dynamicky v get_list_editable podle aktivního filtru.
    - Pro každý řádek dropdown omezí na povolené volby podle stejné logiky.
    - Číslo bedny se generuje automaticky a je readonly
    - Akce se vybírají dynamicky v get_actions.
    - Priorita se zobrazuje barevně podle hodnoty (VYSOKA - červená, STREDNI - oranžová, NIZKA - zelená).
    """
    change_list_template = 'admin/orders/bedna/change_list.html'
    poll_interval_ms = 30000

    def save_model(self, request, obj, form, change):
        if 'stav_bedny' in form.changed_data and obj.stav_bedny == StavBednyChoice.ZKONTROLOVANO:
            obj._change_reason = RUCNI_ZKONTROLOVANO_REASON
        super().save_model(request, obj, form, change)

    actions = [
        tisk_karet_beden_action, tisk_karet_kontroly_kvality_action, tisk_karet_bedny_a_kontroly_action,
        tisk_vyplnenych_karet_kontroly_kvality_action,
        export_bedny_to_csv_customer_action, export_bedny_dl_action, export_chemie_beden_action,
        oznacit_k_navezeni_action, oznacit_navezeno_action, oznacit_prijato_navezeno_action, vratit_bedny_ze_stavu_k_navezeni_do_stavu_prijato_action,
        vratit_bedny_ze_stavu_navezeno_do_stavu_prijato_action, vratit_bedny_z_rozpracovanosti_do_stavu_prijato_action,
        oznacit_do_zpracovani_action, oznacit_zakaleno_action, oznacit_k_expedici_action, prevest_na_atypicky_prubeh_action,
        oznacit_rovna_action, oznacit_kriva_action, oznacit_kouleni_action, oznacit_rovna_se_action, oznacit_vyrovnana_action,
        oznacit_cista_action, oznacit_spinava_action, oznacit_otryskana_action,
        oznacit_k_zinkovani_action, oznacit_po_zinkovani_action, oznacit_uvolneno_action, odeslat_na_zinkovani_action, export_na_zinkovani_action,
        pridat_bedny_k_odeslani_do_zinkovny_action,
        prijmout_bedny_action, expedice_beden_action, expedice_beden_kamion_action, uvolnit_pozastavene_bedny_action, oznacit_nefakturovat_action,
    ]
    form = BednaAdminForm

    # Parametry pro zobrazení detailu v administraci (použijeme get_fieldsets)
    readonly_fields = ('cislo_bedny', 'get_obsah_ca', 'get_obsah_p', 'get_obsah_zn', 'cena_za_kg', 'cena_za_bednu', 'cena_rovnani_za_kg', 'cena_rovnani_za_bednu',
                       'cena_tryskani_za_kg', 'cena_tryskani_za_bednu', 'get_notifikace', 'get_pohyb_v_sarzich', 'get_mereni_bedny')
    autocomplete_fields = ('zakazka',)

    # Parametry pro zobrazení seznamu v administraci
    list_display = (
        'get_notif_alert', 'get_cislo_bedny', 'get_poradi_bedny_v_zakazce', 'zakazka_link', 'get_zakaznik_zkratka', 'kamion_prijem_link',
        'kamion_vydej_link', 'stav_bedny', 'rovnat', 'tryskat', 'zinkovat', 'get_pozinkovano', 'get_prumer', 'get_delka_int','get_skupina_TZ',
        'get_material', 'get_typ_hlavy', 'get_celozavit', 'get_zkraceny_popis', 'hmotnost', 'tara', 'get_hmotnost_brutto',
        'mnozstvi', 'pozice', 'get_priorita', 'get_datum_prijem', 'get_datum_vydej', 'get_postup', 'cena_za_kg', 'get_odberatel','poznamka',
        )
    # list_editable nastavován dynamicky v get_list_editable
    list_display_links = ('get_cislo_bedny', )
    list_select_related = ("zakazka", "zakazka__kamion_prijem", "zakazka__kamion_vydej")
    list_per_page = 50
    show_full_result_count = False
    search_fields = (
        'cislo_bedny',
        'behalter_nr',
        'vyrobni_zakazka',
        'zakazka__artikl',
        'zakazka__popis',
        'zakazka__kamion_prijem__zakaznik__zkratka',
    )
    search_help_text = "Dle čísla bedny, č.b. zákazníka, zakázky a popisu zakázky"
    list_filter = (
        ZakaznikBednyFilter, StavBednyFilter, UvolneniBednyFilter, AtypickyPrubehFilter, TryskaniFilter, RovnaniFilter, ZinkovaniFilter, SkupinaFilter,
        DelkaFilter, CelozavitBednyFilter, TypHlavyBednyFilter, PrioritaBednyFilter, PozastavenoFilter, AktivniNotifikaceBednyFilter,
        OdberatelBednyFilter, FakturovatFilter, 
        )
    ordering = ('id',)
    # Výchozí date_hierarchy pro povolení lookupů; skutečně se přepíná dynamicky v get_date_hierarchy
    date_hierarchy = 'zakazka__kamion_prijem__datum'
    save_on_top = True
    formfield_overrides = {
        # models.CharField: {'widget': TextInput(attrs={ 'size': '20', 'style': 'font-size: 10px;'})},
        models.DecimalField: {
            'widget': TextInput(attrs={ 'size': '3'}),
            'localize': True
        },
        models.IntegerField: {
            'widget': TextInput(attrs={ 'size': '3'}),
        },
        models.BooleanField: {'widget': RadioSelect(choices=[(True, 'Ano'), (False, 'Ne')])}
    }

    # Parametry pro historii změn
    history_list_display = ["zakazka_link", "stav_bedny", "rovnat", "tryskat", "zinkovat", "poznamka"]
    history_search_fields = ["zakazka__kamion_prijem__zakaznik__nazev", "cislo_bedny",]
    history_list_filter = ["zakazka__kamion_prijem__zakaznik__nazev", "zakazka__kamion_prijem__datum", "stav_bedny"]
    history_list_per_page = 20

    class Media:
        js = (
            'orders/js/admin_actions_target_blank.js',
            'orders/js/changelist_dirty_guard.js',
            'orders/js/admin_bedna_group_separator.js',
            'orders/js/admin_bedna_quality_warning.js',
            'orders/js/admin_bedna_billing.js',
            'orders/js/admin_model_change_poll.js',
            'orders/js/bedny_hmotnost_sum.js',
            'orders/js/bedny_netto_hmotnost_sum.js',
        )
        css = {
            'all': (
                'orders/css/admin_paused_rows.css',
                'orders/css/admin_changelist_filters_scroll.css',
                'orders/css/rack_preview.css',
                'orders/css/admin_bedna_quality_warning.css',
                'orders/css/admin_bedna_billing.css',
            )
        }

    def get_date_hierarchy(self, request):
        """Dynamicky přepne hierarchii dat podle filtru stavu bedny."""
        if request is None:
            return 'zakazka__kamion_prijem__datum'

        stav = request.GET.get('stav_bedny')
        if stav == StavBednyChoice.EXPEDOVANO:
            return 'zakazka__kamion_vydej__datum'
        return 'zakazka__kamion_prijem__datum'

    def _get_inactive_date_hierarchy_prefix(self, request):
        """Vrátí prefix neaktivní date_hierarchy větve (pro odstranění stale filtrů)."""
        active_prefix = self.get_date_hierarchy(request)
        if active_prefix == 'zakazka__kamion_vydej__datum':
            return 'zakazka__kamion_prijem__datum'
        return 'zakazka__kamion_vydej__datum'

    def _get_changelist_clean_redirect_url(self, request):
        """Vrátí URL bez neaktivních filtrů data, uvolnění a atypického průběhu."""
        inactive_prefix = self._get_inactive_date_hierarchy_prefix(request)
        stale_prefix = f'{inactive_prefix}__'
        query_params = request.GET.copy()
        removed_any = False

        for key in list(query_params.keys()):
            if key == inactive_prefix or key.startswith(stale_prefix):
                removed_any = True
                query_params.pop(key, None)

        if request.GET.get('stav_bedny') != StavBednyChoice.ZKONTROLOVANO:
            for filter_class in (UvolneniBednyFilter, AtypickyPrubehFilter):
                if filter_class.parameter_name in query_params:
                    removed_any = True
                    query_params.pop(filter_class.parameter_name)

        if not removed_any:
            return None

        encoded = query_params.urlencode()
        if encoded:
            return f'{request.path}?{encoded}'
        return request.path

    def lookup_allowed(self, key, value):
        """Povolí filtry konkrétního kamionu a drilldown lookupy pro obě datové hierarchie (příjem/výdej)."""
        if key in ('zakazka__kamion_prijem__id__exact', 'zakazka__kamion_vydej__id__exact',):
            return True
        if key.startswith('zakazka__kamion_prijem__datum__') or key.startswith('zakazka__kamion_vydej__datum__'):
            return True
        return super().lookup_allowed(key, value)

    def get_changelist(self, request, **kwargs):
        return BednaChangeList

    def _is_chemistry_view(self, request):
        return (
            request.GET.get(CHEMIE_VIEW_PARAM) == '1'
            and request.user.has_perm(CHEMIE_VIEW_PERMISSION)
            and not self._is_fauf_view(request)
        )

    def _is_fauf_view(self, request):
        return request.GET.get(FAUF_VIEW_PARAM) == '1'

    def _can_change_fauf(self, request, obj):
        if not obj.pk or not obj.zakazka_id:
            return False
        if not self.has_change_permission(request):
            return False
        if obj.zakazka.kamion_prijem.zakaznik.zkratka != 'SPX':
            return False
        state_permission = {
            StavBednyChoice.NEPRIJATO: 'orders.change_neprijata_bedna',
            StavBednyChoice.EXPEDOVANO: 'orders.change_expedovana_bedna',
        }.get(obj.stav_bedny)
        if state_permission and not request.user.has_perm(state_permission):
            return False
        return self.has_change_permission(request, obj)

    def _get_fauf_exit_url(self, request):
        query_params = request.GET.copy()
        query_params.pop(FAUF_VIEW_PARAM, None)
        encoded = query_params.urlencode()
        return f'{request.path}?{encoded}' if encoded else request.path

    def _get_chemistry_view_toggle_url(self, request):
        query_params = request.GET.copy()
        query_params.pop(FAUF_VIEW_PARAM, None)

        if self._is_chemistry_view(request):
            query_params.pop(CHEMIE_VIEW_PARAM, None)
        else:
            query_params[CHEMIE_VIEW_PARAM] = '1'
        encoded = query_params.urlencode()
        return f'{request.path}?{encoded}' if encoded else request.path

    def get_changelist_instance(self, request):
        """
        Použije dynamickou date_hierarchy (z get_date_hierarchy).
        Nastaví dynamicky list_per_page - při aktivním filtru stav_bedny = StavBednyChoice.PRIJATO nastaví 100, jinak zůstává default.
        """
        list_display = self.get_list_display(request)
        list_display_links = self.get_list_display_links(request, list_display)
        list_editable = self._get_changelist_editable_fields(request, list_display)
        if self.get_actions(request):
            list_display = ['action_checkbox', *list_display]
        sortable_by = self.get_sortable_by(request)
        ChangeList = self.get_changelist(request)

        per_page = 100 if request.GET.get('stav_bedny', None) == StavBednyChoice.PRIJATO else self.list_per_page

        return ChangeList(
            request,
            self.model,
            list_display,
            list_display_links,
            self.get_list_filter(request),
            self.get_date_hierarchy(request),
            self.get_search_fields(request),
            self.get_list_select_related(request),
            per_page,
            self.list_max_show_all,
            list_editable,
            self,
            sortable_by,
            self.search_help_text,
        )

    def get_search_results(self, request, queryset, search_term):
        """
        Ve výběru do šarže hledá pouze číslo bedny, s předností přesné shody.
        Běžné hledání v seznamu beden nadále používá všechna search_fields.
        """
        is_sarze_inline_autocomplete = (
            request.path.endswith('/autocomplete/')
            and request.GET.get('app_label') == 'orders'
            and request.GET.get('model_name') in ('sarzebedna', 'sarzekrokbedna')
            and request.GET.get('field_name') == 'bedna'
        )

        if not is_sarze_inline_autocomplete:
            return super().get_search_results(request, queryset, search_term)

        search_term = search_term.strip()
        if len(search_term) < 4 or not search_term.isascii() or not search_term.isdecimal():
            return queryset.none(), False

        queryset = queryset.filter(
            stav_bedny__in=_stav_bedny_pro_navezeni_values(),
            pozastaveno=False,
        )
        exact_matches = queryset.filter(cislo_bedny=search_term)
        if exact_matches.exists():
            return exact_matches, False
        return queryset.filter(cislo_bedny__contains=search_term), False

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                'changes/poll/',
                self.admin_site.admin_view(self.poll_changes_view),
                name='orders_bedna_poll',
            ),
        ]
        return custom_urls + urls

    @admin.display(description='Naměřené hodnoty')
    def get_mereni_bedny(self, obj):
        if not obj or not obj.pk:
            return '-'

        kontrola = (
            KontrolaBedny.objects
            .filter(bedna=obj)
            .select_related('uvolneni_zmenil')
            .prefetch_related(Prefetch(
                'mereni',
                queryset=MereniBedny.objects.select_related('zmeril').order_by('poradi', 'pk'),
            ))
            .first()
        )
        rows = []
        if kontrola:
            measurements = list(kontrola.mereni.all())
            merit_tvrdost = obj.zobrazit_tvrdost_v_kontrole
            for kind in TypZkouskyChoice:
                if merit_tvrdost or kind not in (
                    TypZkouskyChoice.TVRDOST_POVRCHU, TypZkouskyChoice.TVRDOST_JADRA,
                ):
                    items = [item for item in measurements if item.typ_zkousky == kind.value]
                    people = []
                    for item in items:
                        if item.zmeril:
                            name = item.zmeril.get_full_name() or item.zmeril.get_username()
                            if name not in people:
                                people.append(name)
                    dates = [timezone.localdate(item.zmereno_at) for item in items]
                    pozadavek = pozadavek_zkousky(obj.zakazka.predpis, kind.value)
                    pozadavek_prohyb = obj.limity_prohybu_pro_zkousku(kind)
                    rows.append({
                        'nazev': kind.label,
                        'pozadavek': pozadavek,
                        'rozsah_mereni': rozsah_mereni_zakaznika(obj.zakazka.kamion_prijem.zakaznik, kind),
                        'pozadavek_prohyb': pozadavek_prohyb,
                        'mereni': items,
                        'kontrolori': people,
                        'datum_od': min(dates, default=None),
                        'datum_do': max(dates, default=None),
                    })

        duvody_neshody = [
            str(KontrolaBedny._meta.get_field(name).verbose_name)
            for name in KontrolaBedny.NESHODA_FIELDS
            if kontrola and getattr(kontrola, name)
        ]
        return mark_safe(render_to_string('admin/orders/bedna/_quality_control_summary.html', {
            'bedna': obj,
            'kontrola': kontrola,
            'rows': rows,
            'duvody_neshody': duvody_neshody,
            'control_url': reverse('bedna_kontrola', args=[obj.cislo_bedny]),
        }))

    @admin.display(description='Uvolnění', ordering='kontrola__uvolneni')
    def get_uvolneni_kontroly(self, obj):
        kontrola = getattr(obj, 'kontrola', None)
        return kontrola.get_uvolneni_display() if kontrola else '—'

    @admin.display(description='Pohyb v šaržích')
    def get_pohyb_v_sarzich(self, obj):
        if not obj or not obj.pk:
            return '-'

        pohyb = pohyb_bedny_v_sarzich(obj, 'sarze__cislo_sarze', 'poradi')
        if not pohyb:
            return 'Bez záznamů v šaržích.'

        return mark_safe(render_to_string(
            'admin/orders/bedna/_sarze_movement.html',
            {
                'pohyb': pohyb,
                'highlighted_bedna_id': obj.pk,
            },
        ))

    def _get_latest_change_marker(self):
        history_model = Bedna.history.model
        return history_model.objects.order_by('-history_date', '-history_id').first()

    def _get_latest_change_timestamp(self):
        latest = self._get_latest_change_marker()
        return latest.history_date if latest else None

    def poll_changes_view(self, request):
        latest = self._get_latest_change_marker()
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
                if last_history_id > since_id:
                    changed = True
            elif since_value:
                if last_change > since_value:
                    changed = True

        payload = {
            'changed': changed,
            'timestamp': last_change.isoformat() if last_change else None,
            'history_id': last_history_id,
        }
        return JsonResponse(payload)

    @admin.display(description='Č. bedny', ordering='cislo_bedny')
    def get_cislo_bedny(self, obj):
        """
        Zobrazí číslo bedny a umožní třídění podle hlavičky pole.
        Číslo bedny se generuje automaticky a je readonly.
        """
        cislo = format_cislo_bedny(obj)
        if getattr(obj, 'has_quality_warning', False):
            # The list script uses this marker for both editable and read-only status cells.
            return format_html('<span data-kontrola-neshoda="true">{}</span>', cislo)
        return cislo

    @admin.display(description='Pořadí', empty_value='-')
    def get_poradi_bedny_v_zakazce(self, obj):
        """
        Zobrazí pořadí bedny v zakázce (1/7, 2/7, 3/7, ...).
        Pokud bedna není přiřazena k zakázce, vrátí '-'.
        """
        zakazka = self._safe_get_zakazka(obj)
        if zakazka:
            poradi = f"{obj.poradi_bedny}/{zakazka.pocet_beden}"
            return poradi
        return '-'

    @admin.display(description='Zák.', ordering='zakazka__kamion_prijem__zakaznik__zkratka', empty_value='-')
    def get_zakaznik_zkratka(self, obj):
        """
        Zobrazí zkratku zákazníka, ke kterému bedna patří, a umožní třídění podle hlavičky pole.
        Pokud bedna není přiřazena k zakázce nebo zakázka nemá zákazníka, vrátí '-'.
        """
        zakazka = self._safe_get_zakazka(obj)
        if zakazka and zakazka.kamion_prijem and zakazka.kamion_prijem.zakaznik:
            return zakazka.kamion_prijem.zakaznik.zkratka
        return '-'

    @admin.display(description='Odb.', ordering='zakazka__odberatel__zkratka', empty_value='-')
    def get_odberatel(self, obj):
        """Zobrazí zkratku odběratele zakázky (pokud existuje)."""
        zakazka = self._safe_get_zakazka(obj)
        if zakazka and zakazka.odberatel and zakazka.odberatel.zkratka:
            return zakazka.odberatel.zkratka
        return '-'

    @admin.display(description='Brutto', empty_value='-')        
    def get_hmotnost_brutto(self, obj):
        """
        Zobrazí brutto hmotnost bedny (hmotnost + tara), použije property hmotnost_brutto v modelu Bedna.
        """
        return obj.hmotnost_brutto.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP) if obj.hmotnost_brutto else '-'

    @admin.display(description='Dat. příjem', ordering='zakazka__kamion_prijem__datum', empty_value='-')
    def get_datum_prijem(self, obj):
        """Zobrazí datum kamionu příjmu, ke kterému bedna patří."""
        zakazka = self._safe_get_zakazka(obj)
        if zakazka and zakazka.kamion_prijem:
            return zakazka.kamion_prijem.datum.strftime('%d.%m.%Y')
        return '-'
    
    @admin.display(description='Dat. výdej', ordering='zakazka__kamion_vydej__datum', empty_value='-')
    def get_datum_vydej(self, obj):
        """Zobrazí datum kamionu výdeje, ke kterému bedna patří."""
        zakazka = self._safe_get_zakazka(obj)
        if zakazka and zakazka.kamion_vydej:
            return zakazka.kamion_vydej.datum.strftime('%d.%m.%Y')
        return '-'

    @admin.display(description='Poz.', ordering='pozice', empty_value='-')
    def get_pozice(self, obj):
        """
        Zobrazí kod pozice bedny a umožní třídění podle hlavičky pole.
        Pokud není pozice vyplněna, zobrazí se '-'.
        """
        return obj.pozice.kod if obj.pozice else '-'

    @admin.display(description="Šarže mat.", ordering='sarze', empty_value='-')
    def get_sarze(self, obj):
        """
        Zobrazí šarže materiálu bedny a umožní třídění podle hlavičky pole.
        Pokud není šarže vyplněna, zobrazí se '-'.
        """
        return obj.sarze if obj.sarze else '-'

    def _safe_get_zakazka(self, obj):
        """Bezpečně vrátí zakázku pro bednu i pro historické záznamy s osiřelým FK."""
        try:
            return obj.zakazka
        except ObjectDoesNotExist:
            obj_id = getattr(obj, 'id', None)
            history_id = getattr(obj, 'history_id', None)
            logger.debug(
                f"Nepodařilo se načíst zakázku pro bednu ID {obj_id} (history_id={history_id})."
            )
            return None

    @admin.display(description='Zakázka', ordering='zakazka__id', empty_value='-')
    def zakazka_link(self, obj):
        """
        Vytvoří odkaz na detail zakázky, ke které bedna patří a umožní třídění podle hlavičky pole.
        """
        zakazka = self._safe_get_zakazka(obj)
        if zakazka:
            return format_html('<a href="{}">{}</a>', zakazka.get_admin_url(), zakazka.artikl)

    @admin.display(boolean=True, description='VG', ordering='zakazka__celozavit')
    def get_celozavit(self, obj):
        """
        Zobrazí boolean, jestli je vrut celozávitový a umožní třídění podle hlavičky pole.
        """
        zakazka = self._safe_get_zakazka(obj)
        if zakazka is None:
            return False
        return zakazka.celozavit

    @admin.display(boolean=True, description='Zin.')
    def get_pozinkovano(self, obj):
        """
        Zobrazí boolean, jestli je bedna pozinkovaná.
        """
        pozinkovano_boolean = obj.zinkovat == ZinkovaniChoice.UVOLNENO
        return  pozinkovano_boolean
    
    @admin.display(description="Zkrácený popis", ordering='zakazka__popis')
    def get_zkraceny_popis(self, obj):
        """
        Vrátí zkrácený popis zakázky (první část před čísly) s maximální délkou 15 znaků s tooltipem celého popisu
        a umožní třídění podle hlavičky pole.
        """
        zakazka = self._safe_get_zakazka(obj)
        if not zakazka or not zakazka.popis:
            return '-'
        if len(zakazka.zkraceny_popis) <= 15:
            zkraceny_popis = zakazka.zkraceny_popis
        else:
            zkraceny_popis = f"{zakazka.zkraceny_popis[:14]} ..."
        return format_html('<span title="{}">{}</span>', zakazka.popis, zkraceny_popis)
    
    @admin.display(description='Kam. příjem', ordering='zakazka__kamion_prijem__id', empty_value='-')
    def kamion_prijem_link(self, obj):
        """
        Vytvoří odkaz na detail kamionu příjmu, ke kterému bedna patří a umožní třídění podle hlavičky pole.
        """
        zakazka = self._safe_get_zakazka(obj)
        if zakazka and zakazka.kamion_prijem:
            return format_html('<a href="{}">{}</a>', zakazka.kamion_prijem.get_admin_url(), zakazka.kamion_prijem)

    @admin.display(description='Kam. výdej', ordering='zakazka__kamion_vydej__id', empty_value='-')
    def kamion_vydej_link(self, obj):
        """
        Vytvoří odkaz na detail kamionu výdeje, ke kterému bedna patří a umožní třídění podle hlavičky pole.
        """
        zakazka = self._safe_get_zakazka(obj)
        if zakazka and zakazka.kamion_vydej:
            return format_html('<a href="{}">{}</a>', zakazka.kamion_vydej.get_admin_url(), zakazka.kamion_vydej)

    @admin.display(description='Hl.', ordering='zakazka__typ_hlavy')
    def get_typ_hlavy(self, obj):
        """
        Zobrazí typ hlavy zakázky a umožní třídění podle hlavičky pole.
        """
        zakazka = self._safe_get_zakazka(obj)
        if zakazka is None:
            return '-'
        return zakazka.typ_hlavy

    @admin.display(description='Mat.', ordering='material')
    def get_material(self, obj):
        """
        Zobrazí materiál bedny a umožní třídění podle hlavičky pole.
        """
        return obj.material


    @admin.display(description='Pr.', ordering='zakazka__priorita')
    def get_priorita(self, obj):
        """
        Zobrazí prioritu zakázky a umožní třídění podle hlavičky pole.
        Pro prioritu VYSOKA vrátí červenou barvu, STREDNI oranžovou a NIZKA zelenou.
        """
        zakazka = self._safe_get_zakazka(obj)
        priorita = zakazka.get_priorita_display() if zakazka else "-"
        barva_map = {
            PrioritaChoice.VYSOKA: 'red',
            PrioritaChoice.STREDNI: 'orange',
            PrioritaChoice.NIZKA: 'green',
        }
        barva = barva_map.get(zakazka.priorita, 'black') if zakazka else 'black'
        return format_html('<span style="color: {};">{}</span>', barva, priorita)

    @admin.display(description='Ø', ordering='zakazka__prumer')
    def get_prumer(self, obj):
        """
        Zobrazí průměr zakázky a umožní třídění podle hlavičky pole.
        """
        zakazka = self._safe_get_zakazka(obj)
        if zakazka and zakazka.prumer is not None:
            return zakazka.prumer
        return '-'

    @admin.display(description='Délka', ordering='zakazka__delka', empty_value='-')
    def get_delka_int(self, obj):
        """
        Zobrazí délku zakázky jako integer a umožní třídění podle hlavičky pole.
        Předá jako html s text bold.
        """
        zakazka = self._safe_get_zakazka(obj)
        if zakazka and zakazka.delka is not None:
            return format_html('<strong>{}</strong>', int(zakazka.delka.to_integral_value(rounding=ROUND_DOWN)))
        return '-'
    
    @admin.display(description='TZ', ordering='fake_skupina_TZ_ann', empty_value='-')
    def get_skupina_TZ(self, obj):
        """
        Zobrazí fejkovou skupinu tepelného zpracování bedny a umožní třídění podle hlavičky pole.
         - Pro zobrazení použije barevné štítky s textem a pozadím definovaným v BARVA_SKUPINY_TZ.
         - Pokud není skupina TZ definována, zobrazí se '-'.
         - Pro správné třídění v SQL preferuje anotované pole fake_skupina_TZ_ann, ale pokud není přítomna
           (např. obj byl načten bez anotace), fallbackne na property fake_skupina_TZ.
         - Pokud ani jedna není přítomna, vrátí '-'.
         - Loguje debug, pokud se nepodaří získat hodnotu pro zobrazení.
        """
        # Preferovaně se použije anotované pole z querysetu pro správné třídění v SQL.
        fake_skupina_TZ = getattr(obj, 'fake_skupina_TZ_ann', None)
        # Pokud anotace není přítomna (např. obj byl načten bez anotace), fallback na property.
        if fake_skupina_TZ is None:
            try:
                fake_skupina_TZ = getattr(obj, 'fake_skupina_TZ', None)
            except ObjectDoesNotExist:
                obj_id = getattr(obj, 'id', None)
                history_id = getattr(obj, 'history_id', None)
                logger.debug(
                    f"Nepodařilo se načíst fake_skupina_TZ pro bednu ID {obj_id} (history_id={history_id})."
                )
                return '-'
        if fake_skupina_TZ is None:
            obj_id = getattr(obj, 'id', None)
            history_id = getattr(obj, 'history_id', None)
            logger.debug(
                f"Nepodařilo se získat hodnotu fake_skupina_TZ pro bednu ID {obj_id} (history_id={history_id})."
            )
            return '-'
        return format_skupina_TZ(fake_skupina_TZ)

    @admin.display(description='Postup', ordering='postup_vyroby_value', empty_value='-')
    def get_postup(self, obj):
        """
        Zobrazí postup bedny pomocí progress barupodle stavu bedny a umožní třídění podle hlavičky pole.
        """
        # jednoduchý progress bar
        postup = obj.postup_vyroby
        barva = obj.barva_postupu_vyroby
        bar = f"""
        <div style="width:60px;border:1px solid #ddd;height:12px;border-radius:6px;overflow:hidden;">
            <div style="width:{postup}%;height:100%;background:{barva};"></div>
        </div>
        """
        return format_html(bar)

    @admin.display(description='!', ordering='has_active_notif')
    def get_notif_alert(self, obj):
        if getattr(obj, 'has_active_notif', False):
            qs = Notification.objects.filter(
                bedna=obj,
                ack_required=True,
                ack_at__isnull=True,
            )
            if not self._request_is_superuser:
                qs = qs.filter(recipient=self._current_user)

            notif_types = qs.values_list('notif_type', flat=True).distinct()

            type_labels = [
                Notification.NotificationType(t).label
                for t in notif_types
                if t in Notification.NotificationType.values
            ]

            title = ', '.join(type_labels) if type_labels else 'Aktivní notifikace'

            return format_html(
                '<span title="{}" style="color:#d97706;"><i class="fa-solid fa-triangle-exclamation"></i></span>',
                title,
            )
        return ''

    @admin.display(description='Notifikace')
    def get_notifikace(self, obj):
        if not obj:
            return '-'

        qs = Notification.objects.filter(
            bedna=obj,
            ack_required=True,
            ack_at__isnull=True,
        ).select_related('recipient')
        if not qs.exists():
            return '-'

        rows = []
        for n in qs.order_by('-created_at'):
            status = 'potvrzeno' if n.ack_at else 'nepotvrzeno'
            detail_url = reverse('admin:orders_notification_change', args=[n.pk])
            rows.append((detail_url, n.created_at.strftime('%d.%m.%Y %H:%M'), n.recipient, status, n.message))

        return format_html(
            '<ul style="margin:0;padding-left:16px;">{}</ul>',
            format_html_join(
                '',
                '<li><a href="{}">{}</a> - {} - {} - {}</li>',
                rows,
            ),
        )

    def get_queryset(self, request):
        """
        Rozšíří queryset o anotaci postup_vyroby_value (SQL ekvivalent property postup_vyroby), 
        anotaci has_active_notif, která indikuje, zda bedna má aktivní notifikace vyžadující potvrzení 
        a anotaci fake__skupina_TZ, která obsahuje fejkovou skupinu tepelného zpracování bedny.
        """
        self._current_user = request.user
        self._request_is_superuser = request.user.is_superuser
        qs = super().get_queryset(request)

        # Replikace logiky property postup_vyroby do SQL CASE
        qs = qs.annotate(
            postup_vyroby_value=Case(*build_postup_vyroby_cases(), default=Value(0), output_field=IntegerField())
        )

        # Anotace has_active_notif pomocí EXISTS subquery, která zkontroluje existenci aktivních notifikací pro každou bednu.
        notif_filter = Notification.objects.filter(
            bedna=OuterRef('pk'),
            ack_required=True,
            ack_at__isnull=True,
        )
        if not request.user.is_superuser:
            notif_filter = notif_filter.filter(recipient=request.user)

        qs = qs.annotate(
            has_active_notif=Exists(notif_filter)
        )

        # Suppress only a sole bending defect; mixed or unspecified defects still warn.
        quality_warning_filter = KontrolaBedny.objects.filter(
            bedna_id=OuterRef('pk'),
            uvolneni=UvolneniKontrolyChoice.NESHODA,
        ).exclude(
            neshoda_krivost=True,
            **{
                name: False for name in KontrolaBedny.NESHODA_FIELDS
                if name != 'neshoda_krivost'
            },
        )
        qs = qs.annotate(has_quality_warning=Exists(quality_warning_filter))

        # Anotace fake_skupina_TZ, která obsahuje fejkovou skupinu tepelného zpracování bedny, 
        # podle logiky z property fake_skupina_TZ v modelu Bedna - standardně je fake_skupina_TZ = zakazka.predpis.skupina,
        # pouze v případě, že je skupina == 1 a materiál je 10B21, 17B2 nebo C10B21, se nastaví fake_skupina_TZ na 10.
        qs = qs.annotate(
            # Používá se odlišné jméno anotace, aby nedocházelo ke kolizi s property `fake_skupina_TZ`.
            fake_skupina_TZ_ann=build_fake_skupina_TZ_annotation()
        )

        if request.GET.get('stav_bedny') == StavBednyChoice.ZKONTROLOVANO:
            qs = qs.select_related('kontrola')

        if self._is_fauf_view(request):
            qs = qs.filter(
                zakazka__kamion_prijem__zakaznik__zkratka='SPX'
            ).select_related('zakazka__kamion_prijem__zakaznik')

        return qs

    def get_fieldsets(self, request, obj=None):
        """
        Sestaví fieldsety podle požadavku a zachová logiku vylučování polí dle zákazníka a toho, zda se jedná o editaci.
        Pokud se jedná o přidání nové bedny (obj je None), vyloučí se pole cislo_bedny, které se generuje automaticky.
        Pokud se jedná o editaci (obj není None), vyloučí se pole dle zákazníka a dalších podmínek:
        - ROT: dodatecne_info, dodavatel_materialu, vyrobni_zakazka
        - SSH, SWG, HPM, FIS: behalter_nr, dodatecne_info, dodavatel_materialu, vyrobni_zakazka
        - SPX: dodatecne_info, dodavatel_materialu
        - Pokud je vyplněna tara a je větší než 0, skryje se pole brutto
        - Pokud není stav bedny ve STAV_BEDNY_SKLADEM, skryje se pole cena_za_kg, cena_za_bednu, cena_rovnani_za_kg,
          cena_rovnani_za_bednu, cena_tryskani_za_kg a cena_tryskani_za_bednu
        - Pokud není stav bedny ve STAV_BEDNY_PRO_NAVEZENI, skryje se pole pozice
        """
        groups = [
            ("Základní údaje", (
                'zakazka', 'cislo_bedny', 'behalter_nr', 'material', 'sarze', 'poznamka', 'odfosfatovat'
            )),
            ("Hmotnost a množství", (
                'hmotnost', 'tara', 'brutto', 'mnozstvi'
            )),
            ("Stavy bedny", (
                'stav_bedny', 'atypicky_prubeh', 'tryskat', 'rovnat', 'zinkovat', 'pozastaveno',
            )),
            ('Fakturace', (
                'fakturovat', 'fakturovat_kaleni', 'fakturovat_rovnani',
                'fakturovat_tryskani', 'fakturovat_zinkovani',
            )),
            ("K navezení", (
                'pozice',
            )),
            ("Speciální informace", (
                'dodatecne_info', 'dodavatel_materialu', 'vyrobni_zakazka', 'fauf'
            )),
            ('Prodejní cena', (
                'cena_za_kg', 'cena_za_bednu', 'cena_rovnani_za_kg', 'cena_rovnani_za_bednu',
                'cena_tryskani_za_kg', 'cena_tryskani_za_bednu'
            )),
            ('Notifikace', (
                'get_notifikace',
            )),
        ]
        if obj:
            groups.insert(2, ('Kontrola kvality', ('get_mereni_bedny',)))
            groups.insert(6, ('Chemické složení', ('get_obsah_ca', 'get_obsah_p', 'get_obsah_zn')))
            groups.append(('Pohyb v šaržích', ('get_pohyb_v_sarzich',)))

        # Logika vyloučení polí z původního get_fields
        exclude_fields = []
        if obj:
            zakaznik = getattr(getattr(getattr(obj, 'zakazka', None), 'kamion_prijem', None), 'zakaznik', None)
            zkratka = getattr(zakaznik, 'zkratka', None)
            if zkratka == 'ROT':
                exclude_fields = ['dodatecne_info', 'dodavatel_materialu', 'vyrobni_zakazka', 'fauf']
            elif zkratka in ('SSH', 'SWG', 'HPM', 'FIS'):
                exclude_fields = ['behalter_nr', 'dodatecne_info', 'dodavatel_materialu', 'vyrobni_zakazka', 'fauf']
            elif zkratka == 'SPX':
                exclude_fields = ['dodatecne_info', 'dodavatel_materialu']
            else:
                exclude_fields = ['fauf']
            # Pokud je vyplněna tara a je větší než 0, skryje se pole brutto
            if obj.tara is not None and obj.tara > 0:
                exclude_fields.append('brutto')
            # Pokud není stav bedny ve STAV_BEDNY_SKLADEM, skryje se pole cena_za_kg, cena_za_bednu, cena_rovnani_za_kg a cena_tryskani_za_kg
            if obj.stav_bedny and obj.stav_bedny not in STAV_BEDNY_SKLADEM:
                exclude_fields.extend(['cena_za_kg', 'cena_za_bednu', 'cena_rovnani_za_kg', 'cena_rovnani_za_bednu',
                                       'cena_tryskani_za_kg', 'cena_tryskani_za_bednu'])
            # Pokud není stav bedny ve STAV_BEDNY_PRO_NAVEZENI, skryje se pole pozice
            if obj.stav_bedny and obj.stav_bedny not in STAV_BEDNY_PRO_NAVEZENI:
                exclude_fields.append('pozice')
        else:
            # add_view: cislo_bedny se generuje automaticky, notifikace nedává smysl, protože bedna ještě neexistuje
            exclude_fields = ['cislo_bedny', 'get_notifikace', 'fakturovat_rovnani', 'fakturovat_tryskani', 'fakturovat_zinkovani']

        fieldsets = []
        for title, fields in groups:
            kept = [f for f in fields if f not in exclude_fields]
            if kept:
                options = {'fields': tuple(kept)}
                if title == 'Fakturace' and obj is None:
                    options['description'] = 'Rovnání, tryskání a zinkování se při založení převezmou ze zákazníka. Poté je můžete upravit v detailu bedny.'
                if 'cena_za_kg' in kept:
                    options['description'] = (
                        'Ceny jsou v EUR. Ceníkové sazby za kg nezávisí na fakturaci ani stavu bedny. '
                        'Částky za bednu jsou zaokrouhlené na cent. Při fakturaci po zakázkách se '
                        'částka počítá z celkové fakturované hmotnosti operace a může se o centy '
                        'lišit od součtu částek jednotlivých beden.'
                    )
                fieldsets.append((title, options))

        return fieldsets

    def get_readonly_fields(self, request, obj = None):
        """
        Přizpůsobí readonly_fields podle toho, zda je bedna expedovaná.
        Pokud je bedna expedovaná a uživatel má oprávnění 'orders.change_expedovana_bedna',
        přidají se další pole jako readonly, kvůli případným vzniklým nekonzistencím po změně těchto polí.
        """
        current_readonly_fields = list(super().get_readonly_fields(request, obj))
        if obj is None or not request.user.has_perm('orders.change_bedna_atypicky_prubeh'):
            current_readonly_fields.append('atypicky_prubeh')
        added_readonly_fields = []
        if obj and obj.stav_bedny == StavBednyChoice.NEPRIJATO:
            # Uživatel bez change_neprijata_bedna může upravit pouze poznámku, pokud má speciální oprávnění.
            if (not request.user.has_perm('orders.change_neprijata_bedna')
                    and request.user.has_perm('orders.change_poznamka_neprijata_bedna')):
                editable_fields = {'poznamka'}
                all_fields = {f.name for f in self.model._meta.fields}
                readonly_set = (set(current_readonly_fields) | all_fields) - editable_fields
                return list(readonly_set)
        if obj and obj.stav_bedny == StavBednyChoice.EXPEDOVANO:
            # Expedovanou bednu kvůli has_permission v modelu BednaAdmin normálně nelze měnit,
            # ale pokud uživatel má speciální oprávnění, povolíme zobrazení některých polí jako readonly.
            added_readonly_fields = [
                'zakazka', 'cislo_bedny', 'tryskat', 'rovnat', 'stav_bedny', 'pozastaveno',
                'pozice',
            ]
        return current_readonly_fields + added_readonly_fields

    def get_list_editable(self, request):
        """
        Dynamicky určí, která pole jsou inline-editovatelná v changelistu.
        Standarně jsou editovatelná pole: stav_bedny, tryskat, rovnát, zinkovat, hmotnost, tara, poznamka.
        Podmínky (podle původní logiky/testů):
        - V režimu FAUF jsou editovatelné FAUF a číslo bedny zákazníka. U Nepřijato a Expedováno
          se vyžaduje příslušné stávající oprávnění k úpravě bedny.
        - Pokud je zařízení mobil => žádná inline editace.
        - Filtr EXPEDOVANO vypíná běžnou inline editaci; filtr pozastaveno=True vypíná veškerou inline editaci.
        - Pokud je filtr stav_bedny = StavBednyChoice.NEPRIJATO a uživatel nemá oprávnění
          change_neprijata_bedna ani change_poznamka_neprijata_bedna => žádná inline editace.
        - Pokud je stav_bedny == StavBednyChoice.NEPRIJATO a uživatel má oprávnění change_neprijata_bedna, přidá se i mnozstvi.
        - Pokud je stav_bedny == StavBednyChoice.NEPRIJATO a uživatel má jen change_poznamka_neprijata_bedna,
          zůstane editovatelná pouze poznamka.
        - Pokud je stav_bedny v STAV_BEDNY_PRO_NAVEZENI, přidá se i pozice.
        - Pokud není stav_bedny == StavBednyChoice.ZKONTROLOVANO nebo Rozpracováno nebo není aktivní filtr zinkovani,
          odebere se zinkovat.
        - Pokud je stav_bedny == StavBednyChoice.K_EXPEDICI, odebere se hmotnost, rovnat, tryskat.
        """
        editable = ['stav_bedny', 'tryskat', 'rovnat', 'zinkovat', 'hmotnost', 'tara', 'poznamka']

        if get_user_agent(request).is_mobile:
            return []

        stav_filter = request.GET.get('stav_bedny')
        pozastaveno_filter = request.GET.get('pozastaveno')
        zinkovani_aktivni_filter = request.GET.get('zinkovani', None) is not None

        if pozastaveno_filter == 'True':
            return []

        if self._is_fauf_view(request):
            if not self.has_change_permission(request):
                return []

            state_permission = {
                StavBednyChoice.NEPRIJATO: 'orders.change_neprijata_bedna',
                StavBednyChoice.EXPEDOVANO: 'orders.change_expedovana_bedna',
            }.get(stav_filter)
            if state_permission and not request.user.has_perm(state_permission):
                return []

            return list(FAUF_EDITABLE_FIELDS)

        if stav_filter == StavBednyChoice.EXPEDOVANO:
            return []
        
        if stav_filter == StavBednyChoice.NEPRIJATO:
            if request.user.has_perm('orders.change_neprijata_bedna'):
                editable.append('mnozstvi')
                return editable
            elif request.user.has_perm('orders.change_poznamka_neprijata_bedna'):
                return ['poznamka']
            else:
                return []

        if stav_filter in STAV_BEDNY_PRO_NAVEZENI:
            editable.append('pozice')

        if stav_filter not in [StavBednyChoice.ZKONTROLOVANO, 'RO'] and not zinkovani_aktivni_filter:
            if 'zinkovat' in editable:
                editable.remove('zinkovat')

        if stav_filter == StavBednyChoice.K_EXPEDICI:
            if 'hmotnost' in editable:
                editable.remove('hmotnost')
            if 'rovnat' in editable:
                editable.remove('rovnat')
            if 'tryskat' in editable:
                editable.remove('tryskat')

        return editable

    def has_change_permission(self, request, obj=None):
        """
        Omezení změn:
        - Expedovaná bedna vyžaduje oprávnění change_expedovana_bedna
        - Pozastavená bedna vyžaduje oprávnění change_pozastavena_bedna
        - Neprijatá bedna vyžaduje oprávnění change_neprijata_bedna nebo pouze change_poznamka_neprijata_bedna (jen pro úpravu poznámky)
        Jinak platí standardní change_bedna.
        """
        if obj is not None:
            # Pozastavení má prioritu: pokud je bedna pozastavená, vyžaduj speciální oprávnění
            # a neblokuj kvůli jiným stavům (např. NEPRIJATO), pokud ho uživatel má.
            if getattr(obj, 'pozastaveno', False):
                return request.user.has_perm('orders.change_pozastavena_bedna')

            # Expedovaná vyžaduje speciální oprávnění
            if getattr(obj, 'stav_bedny', None) == StavBednyChoice.EXPEDOVANO:
                return request.user.has_perm('orders.change_expedovana_bedna')

            # Neprijatá vyžaduje speciální oprávnění
            if getattr(obj, 'stav_bedny', None) == StavBednyChoice.NEPRIJATO:
                if request.user.has_perm('orders.change_neprijata_bedna'):
                    return True
                return request.user.has_perm('orders.change_poznamka_neprijata_bedna')
            
        return super().has_change_permission(request, obj)

    def has_mark_bedna_navezeno_permission(self, request):
        return request.user.has_perm('orders.mark_bedna_navezeno')

    def has_change_pozastavena_bedna_permission(self, request):
        """Permission hook for admin actions requiring change_pozastavena_bedna."""
        return request.user.has_perm('orders.change_pozastavena_bedna')

    def has_filter_chemistry_bedna_permission(self, request):
        return request.user.has_perm(CHEMIE_VIEW_PERMISSION)
    
    def get_changelist_form(self, request, **kwargs):
        """
        Vytvoří vlastní form pro ChangeList, který omezuje volby stav_bedny, tryskat a rovnat podle instance.
        """
        return BednaChangeListForm

    def _get_changelist_editable_fields(self, request, list_display):
        links = self.get_list_display_links(request, list_display)
        return [
            field for field in self.get_list_editable(request)
            if field in list_display and field not in links
        ]

    @transaction.atomic
    def changelist_view(self, request, extra_context=None):
        """
        Přizpůsobení zobrazení seznamu beden podle aktivního filtru.
        Při uložení zpracuje pouze skutečné změny editovatelných polí.
        """
        clean_redirect_url = self._get_changelist_clean_redirect_url(request)
        if clean_redirect_url is not None:
            return HttpResponseRedirect(clean_redirect_url)

        extra_context = extra_context or {}
        latest = self._get_latest_change_marker()
        last_change = latest.history_date if latest else None
        last_history_id = latest.history_id if latest else None
        extra_context.update({
            'bedna_poll_url': reverse('admin:orders_bedna_poll'),
            'bedna_last_change': last_change.isoformat() if last_change else '',
            'bedna_last_change_id': last_history_id if last_history_id else '',
            'bedna_poll_interval': self.poll_interval_ms,
            'show_chemistry_view_button': request.user.has_perm(CHEMIE_VIEW_PERMISSION),
            'chemistry_view_active': self._is_chemistry_view(request),
            'chemistry_view_toggle_url': self._get_chemistry_view_toggle_url(request),
            'fauf_view_active': self._is_fauf_view(request),
            'fauf_view_exit_url': self._get_fauf_exit_url(request),
        })

        # Ošetření POST requestu z inline editace v changelistu,
        # aby se ukládaly pouze skutečné změny polí.
        if request.method == 'POST' and 'form-TOTAL_FORMS' in request.POST and '_save' in request.POST:
            FormSet = self.get_changelist_formset(request)
            form_prefix = FormSet.get_default_prefix() if hasattr(FormSet, 'get_default_prefix') else 'form'
            modified_queryset = self._get_list_editable_queryset(
                request,
                form_prefix,
            )
            if self._is_fauf_view(request):
                visible_queryset = self.get_changelist_instance(request).queryset
                modified_queryset = modified_queryset.filter(
                    pk__in=visible_queryset.values('pk')
                )
            touched_enabled = request.POST.get('_touched_enabled') == '1'
            touched_field_names = set(request.POST.getlist('_touched_field'))
            formset_data = request.POST
            if touched_enabled and touched_field_names:
                editable_fields = self._get_changelist_editable_fields(request, self.get_list_display(request))
                if editable_fields:
                    formset_for_initials = FormSet(queryset=modified_queryset)
                    normalized_data = request.POST.copy()
                    for form in getattr(formset_for_initials, 'forms', []):
                        for field_name in editable_fields:
                            field_key = f'{form.prefix}-{field_name}'
                            if field_key in touched_field_names:
                                continue
                            if field_key in normalized_data:
                                initial_value = form.initial.get(field_name)
                                if initial_value is None:
                                    normalized_data[field_key] = ''
                                else:
                                    prepared_value = form.fields[field_name].prepare_value(initial_value)
                                    normalized_data[field_key] = '' if prepared_value is None else str(prepared_value)
                    formset_data = normalized_data

            formset = FormSet(formset_data, request.FILES, queryset=modified_queryset)
            if formset.is_valid():
                with transaction.atomic():
                    for form in getattr(formset, 'forms', []):
                        # Pokud formulář neobsahuje změny, přeskočí se (i když je validní),
                        # aby nedocházelo k zbytečným DB operacím a potenciálním konfliktům.
                        if not form.has_changed():
                            continue
                        # Získají se pouze pole, která se skutečně změnila, a porovnají se s aktuálními hodnotami v DB.
                        changed = list(form.changed_data)
                        if touched_enabled:
                            changed = [
                                fname for fname in changed
                                if f'{form.prefix}-{fname}' in touched_field_names
                            ]
                        if not changed:
                            continue
                        try:
                            locked_queryset = self.model.objects.select_for_update()
                            if self._is_fauf_view(request):
                                locked_queryset = locked_queryset.filter(
                                    pk__in=modified_queryset.values('pk')
                                )
                            obj = locked_queryset.get(pk=form.instance.pk)
                        except self.model.DoesNotExist:
                            continue

                        if self._is_fauf_view(request):
                            if not self._can_change_fauf(request, obj):
                                raise PermissionDenied
                            update_fields = []
                            for field in FAUF_EDITABLE_FIELDS:
                                if field in changed and getattr(obj, field) != form.cleaned_data[field]:
                                    setattr(obj, field, form.cleaned_data[field])
                                    update_fields.append(field)
                            if update_fields:
                                obj.save(update_fields=update_fields)
                            continue

                        # Aplikují se změny z formuláře na objekt.
                        for fname in changed:
                            setattr(obj, fname, form.cleaned_data.get(fname))

                        if 'stav_bedny' in changed and obj.stav_bedny == StavBednyChoice.ZKONTROLOVANO:
                            # Formulář ověřil kontrolu a vypočítal technologické stavy.
                            obj.rovnat = form.instance.rovnat
                            obj.tryskat = form.instance.tryskat
                            obj._change_reason = RUCNI_ZKONTROLOVANO_REASON

                        # Uloží se objekt pouze pro formuláře s reálnými změnami.
                        obj.save()

            if formset.is_valid():
                # Pokud nebyly detekovány žádné konflikty a formulář je validní, zobrazí se informace
                # o úspěšném uložení změn a provede se redirect zpět na changelist.
                self.message_user(request, 'Uloženy změny')
                return HttpResponseRedirect(request.get_full_path())

        response = super().changelist_view(request, extra_context)
        return response

    def get_changelist_formset(self, request, **kwargs):
        """
        Vytvoří vlastní formset pro ChangeList, který zakáže editaci polí v závislosti na stavu bedny a oprávněních uživatele.
        Pokud je bedna pozastavena a uživatel má příslušná oprávnění, dojde pouze k vizuálnímu zvýraznění polí.
        Pokud je bedna pozastavena a uživatel nemá příslušná oprávnění, zakáže se editace polí.
        """
        fields = self._get_changelist_editable_fields(request, self.get_list_display(request))
        defaults = {
            'formfield_callback': partial(self.formfield_for_dbfield, request=request),
            'labels': {'behalter_nr': 'LE-Nummer'},
            **kwargs,
        }
        formset = modelformset_factory(
            self.model, self.get_changelist_form(request), extra=0, fields=fields, **defaults,
        )

        class CustomFormset(formset):
            def __init__(self_inner, *args, **kwargs):
                super().__init__(*args, **kwargs)
                for form in self_inner.forms:
                    obj = form.instance
                    if self._is_fauf_view(request) and not self._can_change_fauf(request, obj):
                        for field in FAUF_EDITABLE_FIELDS:
                            if field in form.fields:
                                form.fields[field].disabled = True
                    if obj.pozastaveno:
                        for _, field in form.fields.items():
                            # Vizuální zvýraznění pozastavených polí v changelistu
                            try:
                                existing = field.widget.attrs.get('class', '')
                                field.widget.attrs['class'] = (existing + ' paused-row').strip()
                            except Exception:
                                logger.warning("Nepodařilo se nastavit CSS třídu pro pozastavený řádek v BednaAdmin changelistu.", exc_info=True)
                                pass
                            if not request.user.has_perm('orders.change_pozastavena_bedna'):
                                # Hidden pole se přeskočí, jinak by zmizela hodnota ID bedny a nastala chyba při uložení
                                if field.widget.is_hidden:
                                    continue
                                field.required = False
                                field.disabled = True

        return CustomFormset

    def _apply_chemistry_view_columns(self, request, list_display):
        if not self._is_chemistry_view(request):
            return list_display

        removed_columns = {
            'stav_bedny', 'get_uvolneni_kontroly', 'rovnat', 'tryskat', 'zinkovat',
            'pozice', 'kamion_prijem_link',
        }
        chemistry_columns = ['get_material', 'get_sarze', 'get_obsah_ca', 'get_obsah_p', 'get_obsah_zn']
        result = [
            column for column in list_display
            if column not in removed_columns and column not in chemistry_columns
        ]

        insert_at = 0
        for anchor in ('get_zakaznik_zkratka', 'zakazka_link', 'get_poradi_bedny_v_zakazce', 'get_cislo_bedny'):
            if anchor in result:
                insert_at = result.index(anchor) + 1
                break
        result[insert_at:insert_at] = chemistry_columns
        return result

    @staticmethod
    def _format_chemistry_value(value):
        if value is None:
            return '-'
        return number_format(value, decimal_pos=2)

    @admin.display(description='Ca [%]', ordering='obsah_ca')
    def get_obsah_ca(self, obj):
        return self._format_chemistry_value(obj.obsah_ca)

    @admin.display(description='P [%]', ordering='obsah_p')
    def get_obsah_p(self, obj):
        return self._format_chemistry_value(obj.obsah_p)

    @admin.display(description='Zn [%]', ordering='obsah_zn')
    def get_obsah_zn(self, obj):
        return self._format_chemistry_value(obj.obsah_zn)
    
    def get_list_display(self, request):
        """
        Přizpůsobení zobrazení sloupců v seznamu Bedna.
        Pokud je aktivní filtr stav bedny a zároveň stav bedny != Po exspiraci, vyloučí se zobrazení sloupce get_postup.        
        Pokud není filtr stav bedny == Expedováno, vyloučí se zobrazení sloupce kamion_vydej_link a get_datum_vydej,
        jinak get_datum_prijem.
        Pokud není filtr stav bedny v STAV_BEDNY_PRO_NAVEZENI, vyloučí se zobrazení sloupce pozice.
        Pokud není filtr stav bedny == Neprijato, vyloučí se zobrazení sloupce mnozstvi a tara.
        Pokud není filtr stav bedny == Zkontrolované, Nepřijato, Rozpracováno, Expedováno a není aktivní filtr zinkovani,
        vyloučí se zobrazení sloupce zinkovat. 
        Pokud není filtr stav bedny == K_expedici, vyloučí se zobrazení sloupce cena_za_kg, hmotnost_brutto, get_odberatel a get_pozinkovano,
        jinak rovnat, tryskat a zinkovat.
        Pokud není filtr stav bedny == Neprijato, Prijato, Zkontrolováno, Rozpracováno a není aktivní filtr zinkovani,
        vyloučí se sloupce get_zakaznik_zkratka, jinak kamion_prijem_link.
        Pokud není filtr stav bedny == Prijato nebo K_expedici, vyloučí se sloupec get_poradi_bedny_v_zakazce,
        jinak kamion_prijem_link.
        Pokud není filtr stav bedny == Prijato, vyloučí se zobrazení sloupce get_material.
        """
        list_display = list(super().get_list_display(request))
        fauf_view = self._is_fauf_view(request)
        if fauf_view:
            list_display[list_display.index('kamion_prijem_link')] = 'behalter_nr'
        stav_bedny = request.GET.get('stav_bedny', None)
        stav_zinkovani = request.GET.get('zinkovani', None)
        zinkovani_aktivni_filter = stav_zinkovani is not None

        # Podmínky pro odstranění sloupců z list_display
        if stav_bedny and stav_bedny not in ['PE', 'RO']:
            if 'get_postup' in list_display:
                list_display.remove('get_postup')
        if stav_bedny != StavBednyChoice.EXPEDOVANO:
            if 'kamion_vydej_link' in list_display:
                list_display.remove('kamion_vydej_link')
            if 'get_datum_vydej' in list_display:
                list_display.remove('get_datum_vydej')
        else:
            if 'get_datum_prijem' in list_display:
                list_display.remove('get_datum_prijem')
        if stav_bedny not in STAV_BEDNY_PRO_NAVEZENI:
            if 'pozice' in list_display:
                list_display.remove('pozice')
        if stav_bedny != StavBednyChoice.NEPRIJATO:
            if 'mnozstvi' in list_display:
                list_display.remove('mnozstvi')
            if 'tara' in list_display:
                list_display.remove('tara')
        if stav_bedny not in [StavBednyChoice.NEPRIJATO, StavBednyChoice.ZKONTROLOVANO, 'RO', StavBednyChoice.EXPEDOVANO] and not zinkovani_aktivni_filter:
            if 'zinkovat' in list_display:
                list_display.remove('zinkovat')        
        if stav_bedny != StavBednyChoice.K_EXPEDICI:
            if 'cena_za_kg' in list_display:
                list_display.remove('cena_za_kg')
            if 'get_hmotnost_brutto' in list_display:
                list_display.remove('get_hmotnost_brutto')
            if 'get_odberatel' in list_display:
                list_display.remove('get_odberatel')
            if 'get_pozinkovano' in list_display:
                list_display.remove('get_pozinkovano')
        else: 
            if 'rovnat' in list_display:
                list_display.remove('rovnat')
            if 'tryskat' in list_display:
                list_display.remove('tryskat')
            if 'zinkovat' in list_display:
                list_display.remove('zinkovat')
        if stav_bedny not in [StavBednyChoice.NEPRIJATO, StavBednyChoice.PRIJATO, 'RO',
                              StavBednyChoice.ZKONTROLOVANO] and not zinkovani_aktivni_filter:
            if 'get_zakaznik_zkratka' in list_display:
                list_display.remove('get_zakaznik_zkratka')                
        else:
            if 'kamion_prijem_link' in list_display:
                list_display.remove('kamion_prijem_link')
        if stav_bedny not in [StavBednyChoice.PRIJATO, StavBednyChoice.K_EXPEDICI]:
            if 'get_poradi_bedny_v_zakazce' in list_display:
                list_display.remove('get_poradi_bedny_v_zakazce')
        if stav_bedny != StavBednyChoice.PRIJATO:
            if 'get_material' in list_display:
                list_display.remove('get_material')

        if stav_bedny == StavBednyChoice.ZKONTROLOVANO:
            if 'pozice' in list_display:
                list_display.remove('pozice')
            list_display.insert(list_display.index('stav_bedny') + 1, 'get_uvolneni_kontroly')

        if fauf_view:
            list_display = [
                column for column in list_display
                if column not in ('poznamka', 'fauf', 'vyrobni_zakazka')
            ]
            list_display.insert(
                list_display.index('get_cislo_bedny') + 1,
                'vyrobni_zakazka',
            )
            insert_at = list_display.index('zakazka_link') + 1
            list_display.insert(insert_at, 'fauf')
            return list_display
                
        return self._apply_chemistry_view_columns(request, list_display)
    
    def get_list_filter(self, request):
        """
        Přizpůsobení dostupných filtrů v administraci podle filtru stavu bedny.
        Pokud není vůbec aktivní filtr stav bedny, zruší se filtr DelkaFilter, TypHlavyBednyFilter a CelozavitBednyFilter.
        Pokud není aktivní filtr stav bedny PRIJATO, zruší se filtr DelkaFilter,
        SkupinaFilter, TypHlavyBednyFilter a CelozavitBednyFilter,
        jinak se zruší filtry TryskaniFilter, RovnaniFilter, ZinkovaniFilter a PozastavenoFilter.
        Pokud není aktivní filtr stav bedny K_EXPEDICI, zruší se filtr OdberatelBednyFilter,
        jinak TryskaniFilter a RovnaniFilter.
        UvolneniBednyFilter a AtypickyPrubehFilter jsou dostupné pouze při stavu ZKONTROLOVANO.
        """
        actual_filters = super().get_list_filter(request)
        stav_bedny = request.GET.get('stav_bedny')
        filters_to_remove = set()

        if stav_bedny != StavBednyChoice.ZKONTROLOVANO:
            filters_to_remove.update([UvolneniBednyFilter, AtypickyPrubehFilter])

        if stav_bedny is None:
            filters_to_remove.update([DelkaFilter, TypHlavyBednyFilter, CelozavitBednyFilter])
        elif stav_bedny != StavBednyChoice.PRIJATO:
            filters_to_remove.update([DelkaFilter, SkupinaFilter, TypHlavyBednyFilter, CelozavitBednyFilter])
        else:
            filters_to_remove.update([TryskaniFilter, RovnaniFilter, ZinkovaniFilter, PozastavenoFilter])

        if stav_bedny != StavBednyChoice.K_EXPEDICI:
            filters_to_remove.add(OdberatelBednyFilter)
        else:
            filters_to_remove.update([TryskaniFilter, RovnaniFilter])

        return [f for f in actual_filters if f not in filters_to_remove]

    def get_actions(self, request):
        """
        Přizpůsobí dostupné akce v administraci podle filtru stavu bedny, rovnat a tryskat.
        Pokud není aktivní filtr stav bedny NEPRIJATO, zruší se akce pro přijetí bedny.
        Pokud není vůbec aktivní filtr stav bedny, zruší se akce export_beden_to_csv_action.            
        Pokud není vůbec aktivní filtr stav bedny nebo není aktivní filtr stav bedny PRIJATO,
        zruší se akce pro změnu stavu bedny na K_NAVEZENI a pro změnu stavu bedny na ZAKALENO.
        Pokud není aktivní filtr stav bedny K_NAVEZENI, zruší se akce pro vrácení bedny ze stavu K_NAVEZENI do stavu PRIJATO
            a akce pro označení bedny jako NAVEZENO.
        Pokud není aktivní filtr stav bedny NAVEZENO nebo RO, zruší se akce pro označení bedny do stavu DO_ZPRACOVANI
            a akce pro vrácení bedny ze stavu NAVEZENO do stavu PRIJATO.
        Pokud není aktivní filtr stav bedny NAVEZENO, DO_ZPRACOVANI nebo RO, zruší se akce pro označení bedny jako ZAKALENO.
        Pokud není aktivní filtr stav bedny ZKONTROLOVANO, zruší se akce pro označení bedny jako K_EXPEDICI.
        Pokud není aktivní filtr stav bedny EXPEDOVANO nebo K_EXPEDICI, zruší se akce pro export_bedny_dl_action.
        Pokud je aktivní filtr stav bedny EXPEDOVANO, zruší se akce pro uvolnění bedny a označení nefakturovat.
        Pokud není aktivní filtr stav bedny RO, zruší se akce pro vrácení bedny z rozpracovanosti do stavu PRIJATO.
        Pokud není aktivní filtr stav bedny K_EXPEDICI, zruší se akce expedice_beden a expedice_beden_kamion.
        Pokud není aktivní filtr rovnani NEZADANO, zruší se akce pro označení bedny jako ROVNA a KŘIVÁ.
        Pokud není aktivní filtr rovnani KŘIVÁ nebo 'k_vyrovnani', zruší se akce pro označení bedny jako KOULENÍ.
        Pokud není aktivní filtr rovnani KŘIVÁ, KOULENÍ nebo 'k_vyrovnani', zruší se akce pro označení bedny jako ROVNÁ SE.
        Pokud není aktivní filtr rovnani KŘIVÁ, KOULENÍ, ROVNÁ SE nebo 'k_vyrovnani', zruší se akce pro označení bedny jako VYROVNANÁ.
        Pokud není aktivní filtr tryskani NEZADANO, zruší se akce pro označení bedny jako ČISTÁ a ŠPINAVÁ.
        Pokud není aktivní filtr tryskani ŠPINAVÁ nebo NEZADANO, zruší se akce pro označení bedny jako OTRYSKANÁ.
        Pokud není vůbec aktivní filtr stavu bedny nebo není aktivní filtr stavu bedny PRIJATO nebo K_NAVEZENI,
            nebo nemá uživatel jedno z oprávnění orders.can_change_bedna, orders.mark_bedna_navezeno,
            zruší se akce oznacit_prijato_navezeno_action.
        Pokud není aktivní filtr zinkování odpovídající definici akce, akce se skryje:
            - oznacit_k_zinkovani_action je viditelná jen při filtru zinkovani NEZADANO nebo NEZINKOVAT.
            - odeslání a přidání k odeslání jsou viditelné jen při filtru zinkovani ZINKOVAT.
            - export_na_zinkovani_action a oznacit_po_zinkovani_action jsou viditelné jen při filtru zinkovani V ZINKOVNĚ.
            - oznacit_uvolneno_action je viditelná jen při filtru zinkovani V ZINKOVNĚ nebo POZINKOVANO.
        """
        actions = super().get_actions(request)

        actions_to_remove = []

        if not request.user.has_perm('orders.mark_bedna_atypicky_prubeh'):
            actions_to_remove.append('prevest_na_atypicky_prubeh_action')

        if request.GET.get('stav_bedny') != StavBednyChoice.ZKONTROLOVANO:
            actions_to_remove.append('oznacit_k_expedici_action')

        if request.method == "GET":
            stav_filter = request.GET.get('stav_bedny', None)
            rovnani_filter = request.GET.get('rovnani', None)
            tryskani_filter = request.GET.get('tryskani', None)
            zinkovani_filter = request.GET.get('zinkovani', None)

            if not self._is_chemistry_view(request):
                actions_to_remove.append('export_chemie_beden_action')

            if stav_filter != StavBednyChoice.NEPRIJATO:
                actions_to_remove += [
                    'prijmout_bedny_action',
                ]
            if stav_filter and stav_filter != StavBednyChoice.PRIJATO:
                actions_to_remove += [
                    'oznacit_k_navezeni_action', 'prevest_na_atypicky_prubeh_action',
                ]
            if stav_filter != StavBednyChoice.K_NAVEZENI:
                actions_to_remove += [
                    'vratit_bedny_ze_stavu_k_navezeni_do_stavu_prijato_action', 'oznacit_navezeno_action',
                ]
            if stav_filter not in [StavBednyChoice.NAVEZENO, 'RO']:
                actions_to_remove += [
                    'oznacit_do_zpracovani_action', 'vratit_bedny_ze_stavu_navezeno_do_stavu_prijato_action',
                ]
            if stav_filter not in [StavBednyChoice.NAVEZENO, StavBednyChoice.DO_ZPRACOVANI, 'RO']:
                actions_to_remove += [
                    'oznacit_zakaleno_action',
                ]
            if stav_filter != 'RO':
                actions_to_remove += [
                    'vratit_bedny_z_rozpracovanosti_do_stavu_prijato_action',
                ]
            if stav_filter != StavBednyChoice.K_EXPEDICI:
                actions_to_remove += [
                    'expedice_beden_action', 'expedice_beden_kamion_action',
                ]
            if stav_filter not in [StavBednyChoice.EXPEDOVANO, StavBednyChoice.K_EXPEDICI]:
                actions_to_remove += [
                    'export_bedny_dl_action',
                ]
            if stav_filter == StavBednyChoice.EXPEDOVANO:
                actions_to_remove += [
                    'uvolnit_pozastavene_bedny_action',
                    'oznacit_nefakturovat_action',
                ]
            if rovnani_filter != RovnaniChoice.NEZADANO:
                actions_to_remove += [
                    'oznacit_rovna_action', 'oznacit_kriva_action',
                ]
            if rovnani_filter not in [RovnaniChoice.KRIVA, 'k_vyrovnani']:
                actions_to_remove += [
                    'oznacit_kouleni_action',
                ]
            if rovnani_filter not in [RovnaniChoice.KRIVA, RovnaniChoice.KOULENI, 'k_vyrovnani']:
                actions_to_remove += [
                    'oznacit_rovna_se_action',
                ]
            if rovnani_filter not in [RovnaniChoice.KRIVA, RovnaniChoice.KOULENI, RovnaniChoice.ROVNA_SE, 'k_vyrovnani']:
                actions_to_remove += [
                    'oznacit_vyrovnana_action',
                ]
            if tryskani_filter != TryskaniChoice.NEZADANO:
                actions_to_remove += [
                    'oznacit_cista_action', 'oznacit_spinava_action',
                ]
            if tryskani_filter not in [TryskaniChoice.SPINAVA, TryskaniChoice.NEZADANO]:
                actions_to_remove += [
                    'oznacit_otryskana_action',
                ]
            if zinkovani_filter not in [ZinkovaniChoice.NEZADANO, ZinkovaniChoice.NEZINKOVAT]:
                actions_to_remove += [
                    'oznacit_k_zinkovani_action',
                ]
            if zinkovani_filter != ZinkovaniChoice.ZINKOVAT:
                actions_to_remove += [
                    'odeslat_na_zinkovani_action', 'pridat_bedny_k_odeslani_do_zinkovny_action',
                ]
            if zinkovani_filter != ZinkovaniChoice.V_ZINKOVNE:
                actions_to_remove += [
                    'export_na_zinkovani_action', 'oznacit_po_zinkovani_action',
                ]
            if zinkovani_filter not in [ZinkovaniChoice.V_ZINKOVNE, ZinkovaniChoice.POZINKOVANO]:
                actions_to_remove += [
                    'oznacit_uvolneno_action',
                ]
            permissions_not_ok = not(request.user.has_perm('orders.change_bedna') or request.user.has_perm('orders.mark_bedna_navezeno'))
            if (stav_filter and stav_filter not in [StavBednyChoice.PRIJATO, StavBednyChoice.K_NAVEZENI]) or permissions_not_ok:
                actions_to_remove += [
                    'oznacit_prijato_navezeno_action',
                ]

        for action in actions_to_remove:
            if action in actions:
                del actions[action]

        return actions

    def get_action_choices(self, request, default_choices=models.BLANK_CHOICE_DASH):
        """
        Seskupení akcí beden do optgroup a formátování placeholderů.
        Skupiny:
        - Stav bedny
        - Tisk
        - Export
        - Rovnání
        - Tryskání
        - Zinkování
        - Expedice
        - Další parametry bedny        
    
        Ostatní akce (např. delete_selected) spadnou do 'Ostatní'.
        """
        actions = self.get_actions(request)
        if not actions:
            return default_choices

        group_map = {
            'export_bedny_to_csv_customer_action': 'Export',
            'export_bedny_dl_action': 'Export',
            'export_chemie_beden_action': 'Export',
            'tisk_karet_beden_action': 'Tisk',
            'tisk_karet_kontroly_kvality_action': 'Tisk',
            'tisk_vyplnenych_karet_kontroly_kvality_action': 'Tisk',
            'tisk_karet_bedny_a_kontroly_action': 'Tisk',
            'prijmout_bedny_action': 'Stav bedny',
            'oznacit_k_navezeni_action': 'Stav bedny',
            'oznacit_prijato_navezeno_action': 'Stav bedny',
            'oznacit_navezeno_action': 'Stav bedny',
            'vratit_bedny_ze_stavu_k_navezeni_do_stavu_prijato_action': 'Stav bedny',
            'oznacit_do_zpracovani_action': 'Stav bedny',
            'vratit_bedny_ze_stavu_navezeno_do_stavu_prijato_action': 'Stav bedny',
            'oznacit_zakaleno_action': 'Stav bedny',
            'oznacit_k_expedici_action': 'Stav bedny',
            'vratit_bedny_z_rozpracovanosti_do_stavu_prijato_action': 'Stav bedny',
            'oznacit_rovna_action': 'Rovnání',
            'oznacit_kriva_action': 'Rovnání',
            'oznacit_kouleni_action': 'Rovnání',
            'oznacit_rovna_se_action': 'Rovnání',
            'oznacit_vyrovnana_action': 'Rovnání',
            'oznacit_cista_action': 'Tryskání',
            'oznacit_spinava_action': 'Tryskání',
            'oznacit_otryskana_action': 'Tryskání',
            'expedice_beden_action': 'Expedice',
            'expedice_beden_kamion_action': 'Expedice',
            'oznacit_k_zinkovani_action': 'Zinkování',
            'odeslat_na_zinkovani_action': 'Zinkování',
            'pridat_bedny_k_odeslani_do_zinkovny_action': 'Zinkování',
            'export_na_zinkovani_action': 'Zinkování',
            'oznacit_po_zinkovani_action': 'Zinkování',
            'oznacit_uvolneno_action': 'Zinkování',
            'uvolnit_pozastavene_bedny_action': 'Další parametry bedny',
            'oznacit_nefakturovat_action': 'Další parametry bedny',
            'prevest_na_atypicky_prubeh_action': 'Stav bedny',
        }
        order = ['Stav bedny', 'Tisk', 'Export', 'Rovnání', 'Tryskání', 'Zinkování', 'Expedice', 'Další parametry bedny']
        grouped = {g: [] for g in order}

        for name, (_func, _action_name, desc) in actions.items():
            g = group_map.get(name, 'Ostatní')
            # Přetypovat i případný lazy překlad na str
            text = str(desc) if desc is not None else ''
            # Formátovat jen pokud obsahuje placeholdery delete_selected (bez toho by % vyhodilo chybu)
            if '%(verbose_name' in text:
                try:
                    text = text % {
                        'verbose_name': self.model._meta.verbose_name,
                        'verbose_name_plural': self.model._meta.verbose_name_plural,
                    }
                except Exception:
                    # Při chybě ponechat původní text
                    logger.warning("Nepodařilo se naformátovat popis admin akce v BednaAdmin.get_action_choices.", exc_info=True)
                    pass
            grouped.setdefault(g, []).append((name, text))

        choices = [default_choices[0]]
        for g in order + [g for g in grouped.keys() if g not in order]:
            opts = grouped.get(g)
            if opts:
                # Přidat skupinu akcí bez řazení akcí uvnitř skupiny
                choices.append((g, opts))
                # # Seřadit akce podle názvu
                # choices.append((g, sorted(opts, key=lambda x: x[1].lower())))
        return choices
    
    def formfield_for_foreignkey(self, db_field, request=None, **kwargs):
        """
        Přizpůsobí zobrazení pole pro cizí klíč v administraci.
        """
        if db_field.name == "pozice":
            kwargs['empty_label'] = "-"        
        return super().formfield_for_foreignkey(db_field, request, **kwargs)
    
    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """
        Přizpůsobení widgetů pro pole v administraci.
        - Pro ForeignKey pole zruší zobrazení ikon pro přidání, změnu, smazání a zobrazení souvisejících objektů.
        - Pro pole 'poznamka' použije TextInput s menším fontem a velikostí.
        """
        if db_field.name == 'fauf':
            formfield = super().formfield_for_dbfield(
                db_field, request, **kwargs
            )
            formfield.widget.attrs.update({
                'size': '10',
                'style': 'width: 12ch;',
                'inputmode': 'numeric',
            })
            return formfield
        if isinstance(db_field, models.ForeignKey):
            # Zruší zobrazení ikon pro ForeignKey pole v administraci, nepřidá RelatedFieldWidgetWrapper.
            formfield = self.formfield_for_foreignkey(db_field, request, **kwargs)
            # pokud už je wrapnutý? -> jen se vypnou ikonky
            if isinstance(formfield.widget, RelatedFieldWidgetWrapper):
                for attr in ("can_add_related", "can_change_related", "can_delete_related", "can_view_related"):
                    if hasattr(formfield.widget, attr):
                        setattr(formfield.widget, attr, False)
                return formfield

            # není wrapnutý? -> zabalí se a vypnou se ikonky
            rel = db_field.remote_field
            formfield.widget = RelatedFieldWidgetWrapper(
                formfield.widget, rel, self.admin_site,
                can_add_related=False,
                can_change_related=False,
                can_delete_related=False,
                can_view_related=False,
            )
            return formfield
        elif isinstance(db_field, models.CharField):
            if db_field.name in ['poznamka']:
                kwargs['widget'] = TextInput(attrs={'size': '20', 'style': 'font-size: 10px;'})
            return db_field.formfield(**kwargs)

        return super().formfield_for_dbfield(db_field, request, **kwargs)

    # --- UX blokace mazání bedny ---
    def _delete_blockers(self, obj):
        """
        Vrátí seznam důvodů, proč nelze bednu smazat (pro hlášky).
        Povoleno pouze, pokud je bedna ve stavu NEPRIJATO.
        """
        reasons = []
        if not obj:
            return reasons
        if obj.stav_bedny != StavBednyChoice.NEPRIJATO:
            reasons.append(
                f"Bednu lze smazat pouze ve stavu NEPRIJATO (aktuálně: {obj.get_stav_bedny_display()})."
            )
        return reasons

    def has_delete_permission(self, request, obj=None):
        """
        Skryje možnost mazání na detailu bedny, pokud není ve stavu NEPRIJATO.
        Hromadnou akci neblokuje (řeší se v delete_queryset s hláškou).
        """
        if obj is not None:
            if self._delete_blockers(obj):
                return False
        return super().has_delete_permission(request, obj)

    def delete_model(self, request, obj):
        """Při mazání z detailu zablokuje a vypíše důvod, pokud bedna není ve stavu NEPRIJATO."""
        reasons = self._delete_blockers(obj)
        if reasons:
            for r in reasons:
                try:
                    messages.error(request, r)
                except Exception:
                    logger.warning("Nepodařilo se zobrazit chybovou zprávu při mazání bedny (detail).", exc_info=True)
                    pass
            return  # nic nemaž
        return super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        """
        Při hromadném mazání smaže jen bedny ve stavu NEPRIJATO a pro ostatní vypíše důvod.
        """
        allowed_ids = []
        blocked_info = []

        for obj in queryset:
            reasons = self._delete_blockers(obj)
            if reasons:
                blocked_info.append((obj, reasons))
            else:
                allowed_ids.append(obj.pk)

        if blocked_info:
            for obj, reasons in blocked_info:
                for r in reasons:
                    try:
                        messages.error(request, f"{obj}: {r}")
                    except Exception:
                        logger.warning("Nepodařilo se zobrazit chybovou zprávu při hromadném mazání beden.", exc_info=True)
                        pass

        if allowed_ids:
            super().delete_queryset(request, queryset.filter(pk__in=allowed_ids))
        # Pokud nic nepovoleno, jen vrátí – akce skončí s vypsanými hláškami


class ReadOnlyAdminMixin:
    """Přehledy a detaily záznamů pouze ke čtení."""

    actions = None

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return tuple(field.name for field in self.model._meta.fields) + tuple(self.readonly_fields)


class ReadOnlySimpleHistoryAdmin(ReadOnlyAdminMixin, HistoryViewOnlyAdmin):
    """Aktuální záznamy i jejich historie pouze ke čtení."""


class ReadOnlyHistoryAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    """Samostatný přehled historických záznamů s rozdíly vůči předchozí verzi."""

    readonly_fields = ('changes',)
    history_related_fields = ()

    def get_queryset(self, request):
        instance_pk = self.model.instance_type._meta.pk.attname
        previous = self.model._default_manager.filter(
            **{instance_pk: OuterRef(instance_pk)},
        ).filter(
            Q(history_date__lt=OuterRef('history_date'))
            | Q(history_date=OuterRef('history_date'), history_id__lt=OuterRef('history_id'))
        ).order_by('-history_date', '-history_id')
        return super().get_queryset(request).annotate(
            _previous_history_id=Subquery(previous.values('history_id')[:1]),
        ).prefetch_related(*self.history_related_fields)

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context)
        context = getattr(response, 'context_data', None)
        if context and 'cl' in context:
            records = list(context['cl'].result_list)
            previous_ids = {
                record._previous_history_id for record in records
                if record._previous_history_id is not None
            }
            previous_records = self.model._default_manager.prefetch_related(
                *self.history_related_fields,
            ).in_bulk(previous_ids)
            for record in records:
                record._previous_history_record = previous_records.get(record._previous_history_id)
        return response

    @admin.display(description='Změny')
    def changes(self, obj):
        if not hasattr(obj, '_previous_history_record'):
            obj._previous_history_record = self.model._default_manager.filter(
                pk=obj._previous_history_id,
            ).prefetch_related(*self.history_related_fields).first()
        previous = obj._previous_history_record
        if previous is None:
            return '—'
        delta = obj.diff_against(previous, foreign_keys_are_objs=True)
        helper = ChoiceLabelsHistoricalRecordContextHelper(self.model.instance_type, obj)
        changes = helper.context_for_delta_changes(delta)
        return format_html_join(
            '', '<div><strong>{}:</strong> {} → {}</div>',
            ((change['field'], change['old'], change['new']) for change in changes),
        ) or '—'


@admin.register(Bedna.history.model)
class HistoricalBednaAdmin(ReadOnlyHistoryAdmin):
    list_display = (
        'cislo_bedny', 'history_date', 'history_user', 'history_type',
        'stav_bedny', 'rovnat', 'tryskat', 'zinkovat', 'poznamka', 'changes',
    )
    list_filter = ('history_type', 'history_user', 'stav_bedny')
    search_fields = ('=cislo_bedny', 'behalter_nr')
    date_hierarchy = 'history_date'
    ordering = ('-history_date', '-history_id')
    list_select_related = ('history_user',)
    history_related_fields = ('zakazka__kamion_prijem__zakaznik', 'pozice')


class MereniBednyInline(ReadOnlyAdminMixin, admin.TabularInline):
    model = MereniBedny
    fields = ('typ_zkousky', 'poradi', 'hodnota', 'zmeril', 'zmereno_at')
    ordering = ('typ_zkousky', 'poradi')
    extra = 0
    can_delete = False
    show_change_link = True

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('kontrola__bedna', 'zmeril')


@admin.register(ZaznamNeshody)
class ZaznamNeshodyAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    change_form_template = 'admin/orders/zaznamneshody/change_form.html'
    list_display = (
        'id', 'zjisteno_at', 'oznaceni_bedny', 'zakaznik_zkratka', 'zakazka',
        'dil', 'sarze_materialu', 'popis_duvodu', 'popis', 'zjistil_jmeno', 'skupina_dilu',
    )
    list_display_links = ('oznaceni_bedny',)
    list_filter = (
        SkupinaDiluZaznamuNeshodyFilter, ZakaznikZaznamuNeshodyFilter,
        DuvodZaznamuNeshodyFilter, DatumZaznamuNeshodyFilter,
    )
    search_fields = ('oznaceni_bedny', 'zakazka', 'zakaznik', 'sarze_materialu', 'popis')
    search_help_text = 'Hledejte označení bedny, zakázku, zákazníka, šarži materiálu nebo popis neshody.'
    date_hierarchy = 'zjisteno_at'
    list_per_page = 50
    fields = ()
    view_on_site = False

    def get_queryset(self, request):
        return super().get_queryset(request).defer('snapshot')

    def render_change_form(self, request, context, add=False, change=False, form_url='', obj=None):
        if obj is not None:
            context.update({
                'title': f'Neshoda {obj.pk} · {obj.oznaceni_bedny or obj.zakazka}',
                'snapshot': obj.snapshot,
                'zkousky': snapshot_zkousky_pro_zobrazeni(obj.snapshot),
                'can_view_kontrola': request.user.has_perm('orders.view_bedna') or request.user.has_perm('orders.mark_bedna_zkontrolovano'),
            })
        return super().render_change_form(request, context, add, change, form_url, obj)


@admin.register(KontrolaBedny)
class KontrolaBednyAdmin(ReadOnlySimpleHistoryAdmin):
    inlines = [MereniBednyInline]
    list_display = ('bedna', 'cistota', 'ulozeni', 'uvolneni', 'uvolneni_zmenil', 'uvolneni_zmeneno_at', 'pocet_mereni')
    list_filter = ('uvolneni', 'cistota', 'ulozeni', 'bedna__zakazka__kamion_prijem__zakaznik')
    search_fields = ('bedna__cislo_bedny', 'bedna__behalter_nr', 'bedna__zakazka__artikl')
    list_select_related = ('bedna', 'uvolneni_zmenil')
    readonly_fields = ('formular_kontroly',)
    history_list_display = ('cistota', 'ulozeni', 'uvolneni', 'uvolneni_zmenil', 'uvolneni_zmeneno_at', 'poznamka')

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_pocet_mereni=Count('mereni'))

    @admin.display(description='Počet hodnot', ordering='_pocet_mereni')
    def pocet_mereni(self, obj):
        return obj._pocet_mereni

    @admin.display(description='Formulář kontroly bedny')
    def formular_kontroly(self, obj):
        return format_html(
            '<a href="{}">Kontrola bedny {}</a>',
            reverse('bedna_kontrola', args=[obj.bedna.cislo_bedny]), obj.bedna.cislo_bedny,
        )


@admin.register(MereniBedny)
class MereniBednyAdmin(ReadOnlySimpleHistoryAdmin):
    list_display = ('cislo_bedny', 'typ_zkousky', 'hodnota', 'poradi', 'zmeril', 'zmereno_at')
    list_filter = ('typ_zkousky', 'zmereno_at', 'kontrola__bedna__zakazka__kamion_prijem__zakaznik')
    search_fields = ('kontrola__bedna__cislo_bedny', 'kontrola__bedna__behalter_nr', 'kontrola__bedna__zakazka__artikl')
    list_select_related = ('kontrola__bedna', 'zmeril')
    ordering = ('kontrola__bedna__cislo_bedny', 'typ_zkousky', 'poradi')
    readonly_fields = ('formular_mereni',)
    history_list_display = ('typ_zkousky', 'hodnota', 'poradi', 'zmeril', 'zmereno_at')

    @admin.display(description='Bedna', ordering='kontrola__bedna__cislo_bedny')
    def cislo_bedny(self, obj):
        return obj.kontrola.bedna.cislo_bedny

    @admin.display(description='Formulář měření zkoušky')
    def formular_mereni(self, obj):
        return format_html(
            '<a href="{}">{}</a>',
            reverse('bedna_mereni_zkousky', args=[obj.kontrola.bedna.cislo_bedny, obj.typ_zkousky]),
            obj.get_typ_zkousky_display(),
        )


class CenaZinkovaniInline(admin.TabularInline):
    model = CenaZinkovani
    form = CenaZinkovaniForm
    formset = CenaZinkovaniInlineFormSet
    fields = ('zinkovna', 'delka_min', 'delka_max', 'cena_za_kg')
    extra = 1
    formfield_overrides = {
        models.DecimalField: {'widget': TextInput(attrs={'size': '9', 'inputmode': 'decimal'}), 'localize': True},
    }


@admin.register(TypZinkovani)
class TypZinkovaniAdmin(admin.ModelAdmin):
    change_form_template = 'admin/orders/typzinkovani/change_form.html'
    list_display = ('popis', 'min_tloustka')
    search_fields = ('popis',)
    inlines = (CenaZinkovaniInline,)
    formfield_overrides = {models.DecimalField: {'localize': True}}


@admin.register(CenaZinkovani.history.model)
class HistoricalCenaZinkovaniAdmin(ReadOnlyHistoryAdmin):
    list_display = (
        'typ_zinkovani', 'zinkovna', 'delka_min', 'delka_max', 'cena_za_kg',
        'history_date', 'history_user', 'history_type', 'changes', 'history_change_reason',
    )
    list_filter = ('typ_zinkovani', 'zinkovna', 'history_type', 'history_user')
    search_fields = ('typ_zinkovani__popis', 'zinkovna__nazev', 'zinkovna__zkratka')
    date_hierarchy = 'history_date'
    list_select_related = ('history_user',)
    history_related_fields = ('typ_zinkovani', 'zinkovna')


@admin.register(Predpis)
class PredpisAdmin(HistoryViewOnlyAdmin):
    """
    Správa předpisů v administraci.
    """
    save_as = True
    change_form_template = 'admin/orders/predpis/change_form.html'
    formfield_overrides = {
        models.DecimalField: {
            'widget': MereniHodnotaInput(attrs={'class': 'vTextField', 'size': '10', 'inputmode': 'decimal'}),
            'localize': True,
        },
    }
    fieldsets = (
        ('Základní údaje', {
            'fields': (('nazev', 'zakaznik'), ('skupina', 'aktivni')),
            'description': (
                'Číselné meze jsou příprava pro budoucí automatické vyhodnocení zkoušek. '
                'Kontrola a tisk zatím používají původní textové požadavky. '
                'Prázdná mez neznamená nulu; maxima QS se zadávají ručně.'
            ),
        }),
        ('Ohyb', {'fields': ('ohyb', ('ohyb_min', 'ohyb_max', 'ohyb_qsmax'), 'popis_ohyb', 'popis_ohyb_2')}),
        ('Krut', {'fields': ('krut', ('krut_min', 'krut_max', 'krut_qsmax'), 'popis_krut', 'popis_krut_2')}),
        ('Tvrdost povrchu', {'fields': (
            'povrch', ('povrch_min', 'povrch_max', 'povrch_qsmax'), 'popis_povrch', 'popis_povrch_2',
        )}),
        ('Tvrdost jádra', {'fields': (
            'jadro', ('jadro_min', 'jadro_max', 'jadro_qsmax'), 'popis_jadro', 'popis_jadro_2',
        )}),
        ('Vrstva', {'fields': (
            'vrstva', 'vrstva_2', ('vrstva_min', 'vrstva_max', 'vrstva_qsmax'), 'popis_vrstva', 'popis_vrstva_2',
        ), 'description': 'Jedna společná sada číselných mezí v mm pro oba textové řádky vrstvy.'}),
        ('Technologie a poznámka', {'fields': ('popousteni', 'sarzovani', 'pletivo', 'typ_zinkovani', 'poznamka')}),
    )
    list_display = ('nazev', 'skupina', 'get_zakaznik_zkraceny_nazev', 'ohyb', 'krut', 'povrch', 'jadro', 'vrstva', 'popousteni',
                    'sarzovani', 'pletivo', 'poznamka', 'aktivni')
    list_display_links = ('nazev',)
    search_fields = ('nazev', 'zakaznik__zkraceny_nazev',)
    search_help_text = "Dle názvu předpisu a zkratky zákazníka"
    list_filter = (ZakaznikPredpisFilter, AktivniPredpisFilter)
    ordering = ['-zakaznik__zkratka', 'nazev']
    list_per_page = 25
    show_full_result_count = False

    history_list_display = ('nazev', 'skupina', 'zakaznik__zkraceny_nazev', 'ohyb', 'krut', 'povrch', 'jadro', 'vrstva', 'popousteni',
                            'sarzovani', 'pletivo', 'poznamka', 'aktivni')
    history_search_fields = ['nazev']
    history_list_filter = ['zakaznik__zkraceny_nazev']
    history_list_per_page = 20

    @admin.display(description='Zákazník', ordering='zakaznik__zkraceny_nazev', empty_value='-')
    def get_zakaznik_zkraceny_nazev(self, obj):
        return obj.zakaznik.zkraceny_nazev if obj.zakaznik else '-'
    
    def get_search_results(self, request, queryset, search_term):
        """
        Přizpůsobení výsledků hledání pro inline autocomplete pole 'predpis' v modelu Cena,
        zobrazí pouze aktivní předpisy a zároveň umožní hledat i v názvu zákazníka spojeného s předpisem.

        """
        queryset, use_distinct = super().get_search_results(request, queryset, search_term)

        is_predpis_inline_autocomplete = (
            request.path.endswith('/autocomplete/')
            and request.GET.get('app_label') == 'orders'
            and request.GET.get('model_name') in ('cena', 'zakazka')  # přizpůsobit podle toho, kde všude se používá autocomplete pro pole 'predpis'
            and request.GET.get('field_name') == 'predpis'
        )

        if is_predpis_inline_autocomplete:
            queryset = queryset.filter(aktivni=True)

        return queryset, use_distinct

    def changeform_view(self, request, object_id=None, form_url='', extra_context=None):
        if request.method == 'POST' and '_saveasnew_copy_ceny_deactivate' in request.POST:
            post_data = request.POST.copy()
            post_data['_saveasnew'] = '1'
            request.POST = post_data
        return super().changeform_view(request, object_id=object_id, form_url=form_url, extra_context=extra_context)

    def _get_source_predpis_id(self, request, predpis_obj):
        resolver_match = getattr(request, 'resolver_match', None)
        source_predpis_id = None
        if resolver_match and getattr(resolver_match, 'kwargs', None):
            source_predpis_id = resolver_match.kwargs.get('object_id')

        if not source_predpis_id or not predpis_obj or not predpis_obj.pk:
            return None
        if str(source_predpis_id) == str(predpis_obj.pk):
            return None
        return source_predpis_id

    def _copy_cena_relations_on_saveasnew_copy_ceny_deactivate(self, request, predpis_obj):
        if '_saveasnew_copy_ceny_deactivate' not in request.POST or not predpis_obj or not predpis_obj.pk:
            return

        source_predpis_id = self._get_source_predpis_id(request, predpis_obj)
        if not source_predpis_id:
            return

        through_model = Cena.predpis.through
        source_cena_ids = list(
            through_model.objects
            .filter(predpis_id=source_predpis_id)
            .values_list('cena_id', flat=True)
            .distinct()
        )
        if not source_cena_ids:
            return

        existing_cena_ids = set(
            through_model.objects
            .filter(predpis_id=predpis_obj.pk, cena_id__in=source_cena_ids)
            .values_list('cena_id', flat=True)
        )

        to_create = [
            through_model(cena_id=cena_id, predpis_id=predpis_obj.pk)
            for cena_id in source_cena_ids
            if cena_id not in existing_cena_ids
        ]
        if to_create:
            through_model.objects.bulk_create(to_create)

    def _deactivate_source_predpis_on_saveasnew_copy_ceny_deactivate(self, request, predpis_obj):
        if '_saveasnew_copy_ceny_deactivate' not in request.POST:
            return

        source_predpis_id = self._get_source_predpis_id(request, predpis_obj)
        if not source_predpis_id:
            return

        source_predpis = Predpis.objects.filter(pk=source_predpis_id, aktivni=True).first()
        if not source_predpis:
            return

        source_predpis.aktivni = False
        source_predpis.save(update_fields=['aktivni'])

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        self._copy_cena_relations_on_saveasnew_copy_ceny_deactivate(request, form.instance)
        self._deactivate_source_predpis_on_saveasnew_copy_ceny_deactivate(request, form.instance)


@admin.register(OdeslaniDoZinkovny)
class OdeslaniDoZinkovnyAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    change_form_template = 'admin/orders/odeslanidozinkovny/change_form.html'
    list_display = ('cislo_dl', 'datum', 'zinkovna_nazev', 'pocet_beden', 'vytvoril', 'odkaz_na_dl')
    list_filter = ('datum',)
    list_select_related = ('vytvoril',)
    search_fields = ('cislo_dl', 'zinkovna_nazev', '=polozky__cislo_bedny', 'polozky__artikl')
    fields = ('cislo_dl', 'datum', 'zinkovna_nazev', 'poznamka', 'vytvoril', 'vytvoreno')
    actions = ('vytisknout_dodaci_list', 'vytisknout_objednavku')

    class Media:
        js = ('orders/js/admin_actions_target_blank.js',)

    def has_view_permission(self, request, obj=None):
        return request.user.has_perm('orders.view_odeslanidozinkovny') or request.user.has_perm('orders.change_bedna')

    def has_objednavka_permission(self, request):
        return self.has_view_permission(request) and (
            request.user.has_perm('orders.view_cenazinkovani') or request.user.has_perm('orders.change_cenazinkovani')
        )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_pocet_beden=Count('polozky', distinct=True))

    def get_urls(self):
        return [
            path('<int:pk>/dodaci-list/', self.admin_site.admin_view(require_safe(self.tisk_dl_view)),
                 name='orders_odeslanidozinkovny_tisk_dl'),
            path('<int:pk>/objednavka/', self.admin_site.admin_view(require_http_methods(('GET', 'POST'))(self.objednavka_view)),
                 name='orders_odeslanidozinkovny_objednavka'),
            path('<int:pk>/odebrat-bedny/', self.admin_site.admin_view(require_POST(self.odebrat_bedny_view)),
                 name='orders_odeslanidozinkovny_odebrat_bedny'),
        ] + super().get_urls()

    def render_change_form(self, request, context, add=False, change=False, form_url='', obj=None):
        if obj is not None:
            polozky = list(obj.polozky.select_related('bedna'))
            context['polozky'] = polozky
            context['lze_odebrat_bedny'] = (
                bool(polozky) and request.user.has_perm('orders.change_bedna')
                and opravitelna_odeslani_do_zinkovny().filter(pk=obj.pk).exists()
            )
        return super().render_change_form(request, context, add, change, form_url, obj)

    @admin.display(description='Beden', ordering='_pocet_beden')
    def pocet_beden(self, obj):
        return obj._pocet_beden

    @admin.display(description='Dodací list')
    def odkaz_na_dl(self, obj):
        url = reverse('admin:orders_odeslanidozinkovny_tisk_dl', args=[obj.pk])
        return format_html('<a href="{}">Vytisknout PDF</a>', url)

    @admin.action(description='Vytisknout dodací list', permissions=('view',))
    def vytisknout_dodaci_list(self, request, queryset):
        ids = list(queryset.values_list('pk', flat=True)[:2])
        if len(ids) != 1:
            self.message_user(request, 'Pro tisk dodacího listu vyberte právě jedno odeslání.', level=messages.ERROR)
            return None
        return redirect('admin:orders_odeslanidozinkovny_tisk_dl', ids[0])

    @admin.action(description='Vytisknout objednávku', permissions=('objednavka',))
    def vytisknout_objednavku(self, request, queryset):
        ids = list(queryset.values_list('pk', flat=True)[:2])
        if len(ids) != 1:
            self.message_user(request, 'Pro tisk objednávky vyberte právě jedno odeslání.', level=messages.ERROR)
            return None
        return redirect('admin:orders_odeslanidozinkovny_objednavka', ids[0])

    def objednavka_view(self, request, pk):
        if not self.has_objednavka_permission(request):
            raise PermissionDenied
        odeslani = get_object_or_404(OdeslaniDoZinkovny, pk=pk)
        ocenene, chyby_odeslani, chyby_polozek = overit_objednavku_zinkovny(odeslani)
        form = ObjednavkaZinkovnyForm(request.POST if request.method == 'POST' else None)
        if not chyby_odeslani and not chyby_polozek and form.is_valid():
            try:
                return tisk_objednavky_zinkovny(odeslani, ocenene, request.user, **form.cleaned_data)
            except Exception:
                logger.exception('Nepodařilo se vytvořit PDF objednávky zinkování %s.', odeslani.cislo_dl)
                form.add_error(None, 'PDF objednávky se nepodařilo vytvořit. Zkuste tisk znovu.')
        return render(request, 'admin/orders/odeslanidozinkovny/objednavka.html', {
            **self.admin_site.each_context(request),
            'opts': self.model._meta,
            'title': f'Objednávka {odeslani.cislo_dl}',
            'odeslani': odeslani,
            'chyby_odeslani': chyby_odeslani,
            'chyby_polozek': chyby_polozek,
            'form': form,
        })

    def odebrat_bedny_view(self, request, pk):
        if not request.user.has_perm('orders.change_bedna'):
            raise PermissionDenied
        try:
            polozky_ids = {int(value) for value in request.POST.getlist('polozky')}
            pocet = odebrat_bedny_z_odeslani_do_zinkovny(odeslani_id=pk, polozky_ids=polozky_ids, uzivatel=request.user)
        except ValueError:
            self.message_user(request, 'Výběr beden není platný.', level=messages.ERROR)
        except ServiceValidationError as exc:
            self.message_user(request, str(exc), level=messages.ERROR)
        else:
            self.message_user(request, f'Počet beden vrácených na Zinkovat: {pocet}.', level=messages.SUCCESS)
        return redirect('admin:orders_odeslanidozinkovny_change', pk)

    def tisk_dl_view(self, request, pk):
        if not self.has_view_permission(request):
            raise PermissionDenied
        odeslani = get_object_or_404(OdeslaniDoZinkovny, pk=pk)
        try:
            return tisk_dl_zinkovny(odeslani)
        except ServiceValidationError as exc:
            self.message_user(request, str(exc), level=messages.ERROR)
        except Exception:
            logger.exception('Nepodařilo se vytvořit PDF pro odeslání do zinkovny %s.', odeslani.cislo_dl)
            self.message_user(
                request, 'PDF se nepodařilo vytvořit. Odeslání je uložené a dodací list můžete vytisknout znovu.',
                level=messages.ERROR,
            )
        return redirect('admin:orders_odeslanidozinkovny_change', pk)


@admin.register(Odberatel)
class OdberatelAdmin(HistoryViewOnlyAdmin):
    """
    Správa odběratelů v administraci.
    """
    # Parametry pro zobrazení detailu v administraci
    fieldsets = [
        ('Název a adresa', {
            'fields': ('nazev', 'adresa', 'mesto', 'psc', 'stat', 'zkratka_statu',)
        }),
        ('Kontaktní údaje', {
            'fields': ('kontaktni_osoba', 'telefon', 'email',)
        }),
        ('Doplňující parametry', {
            'fields': ('zkraceny_nazev', 'zkratka', 'nabizet_pro_zinkovani')
        })
    ]
    readonly_fields = ('zkratka',)

    list_display = ('nazev', 'zkraceny_nazev', 'zkratka', 'adresa', 'mesto', 'psc', 'stat', 'zkratka_statu', 'kontaktni_osoba', 'telefon', 'email', 'nabizet_pro_zinkovani')
    list_display_links = ('nazev',)
    list_filter = ('nabizet_pro_zinkovani',)
    ordering = ['nazev']
    list_per_page = 25

    history_list_display = ['nazev', 'zkraceny_nazev', 'zkratka', 'adresa', 'mesto', 'psc', 'stat', 'zkratka_statu', 'kontaktni_osoba', 'telefon', 'email', 'nabizet_pro_zinkovani']
    history_search_fields = ['nazev']
    history_list_per_page = 20    

    def get_readonly_fields(self, request, obj = None):
        """
        Přizpůsobení readonly_fields pro detail zákazníka.
        V případě, že se vytváří nový zákazník (obj je None), pole 'zkratka' není readonly.
        """
        currently_readonly = list(super().get_readonly_fields(request, obj)) or []
        if obj is None:
            if 'zkratka' in currently_readonly:
                currently_readonly.remove('zkratka')
        return currently_readonly    


@admin.register(TypHlavy)
class TypHlavyAdmin(HistoryViewOnlyAdmin):
    """
    Správa typů hlav v administraci.
    """
    list_display = ('nazev', 'popis')
    list_display_links = ('nazev',)
    ordering = ['nazev']
    list_per_page = 25

    history_list_display = ['nazev', 'popis']
    history_search_fields = ['nazev']
    history_list_per_page = 20
    

@admin.register(Cena)    
class CenaAdmin(HistoryViewOnlyAdmin):
    """
    Správa cen v administraci.
    """
    list_display = ('get_zakaznik', 'popis_s_delkou', 'delka_min', 'delka_max', 'cena_za_kg', 'cena_rovnani_za_kg',
                    'cena_tryskani_za_kg', 'get_predpisy')
    list_editable = ('delka_min', 'delka_max', 'cena_za_kg', 'cena_rovnani_za_kg', 'cena_tryskani_za_kg',)
    list_display_links = ('popis_s_delkou',)
    list_filter = ('zakaznik',)
    search_fields = ('popis', 'predpis__nazev',)
    search_help_text = "Dle popisu ceny a názvu předpisu"
    save_as = True
    filter_horizontal = ('predpis',)
    list_per_page = 25

    history_list_display = ['zakaznik', 'delka_min', 'delka_max', 'cena_za_kg']
    history_list_filter = ['zakaznik',]
    history_list_per_page = 20

    formfield_overrides = {
        models.DecimalField: {
            'widget': TextInput(attrs={'size': '6'}),
            'localize': True
            },
    }

    class Media:
        js = ('orders/js/changelist_dirty_guard.js',)

    def changelist_view(self, request, extra_context=None):
        # Ošetření POST requestu z inline editace v changelistu,
        # aby se ukládaly pouze skutečné změny polí.
        if request.method == 'POST' and 'form-TOTAL_FORMS' in request.POST and '_save' in request.POST:
            FormSet = self.get_changelist_formset(request)
            form_prefix = FormSet.get_default_prefix() if hasattr(FormSet, 'get_default_prefix') else 'form'
            modified_queryset = self._get_list_editable_queryset(
                request,
                form_prefix,
            )
            touched_enabled = request.POST.get('_touched_enabled') == '1'
            touched_field_names = set(request.POST.getlist('_touched_field'))
            formset_data = request.POST
            if touched_enabled and touched_field_names:
                editable_fields = tuple(self.list_editable or ())
                if editable_fields:
                    formset_for_initials = FormSet(queryset=modified_queryset)
                    normalized_data = request.POST.copy()
                    for form in getattr(formset_for_initials, 'forms', []):
                        for field_name in editable_fields:
                            field_key = f'{form.prefix}-{field_name}'
                            if field_key in touched_field_names:
                                continue
                            if field_key in normalized_data:
                                initial_value = form.initial.get(field_name)
                                if initial_value is None:
                                    normalized_data[field_key] = ''
                                else:
                                    prepared_value = form.fields[field_name].prepare_value(initial_value)
                                    normalized_data[field_key] = '' if prepared_value is None else str(prepared_value)
                    formset_data = normalized_data

            formset = FormSet(formset_data, request.FILES, queryset=modified_queryset)
            if formset.is_valid():
                with transaction.atomic():
                    for form in getattr(formset, 'forms', []):
                        # Pokud formulář neobsahuje změny, přeskočí se (i když je validní),
                        # aby nedocházelo k zbytečným DB operacím.
                        if not form.has_changed():
                            continue
                        # Získají se pouze pole, která se skutečně změnila.
                        changed = list(form.changed_data)
                        if touched_enabled:
                            changed = [
                                fname for fname in changed
                                if f'{form.prefix}-{fname}' in touched_field_names
                            ]
                        if not changed:
                            continue
                        try:
                            obj = self.model.objects.select_for_update().get(pk=form.instance.pk)
                        except self.model.DoesNotExist:
                            continue

                        # Aplikují se změny z formuláře na objekt.
                        for fname in changed:
                            setattr(obj, fname, form.cleaned_data.get(fname))

                        # Uloží se objekt pouze pro formuláře s reálnými změnami.
                        obj.save()

            if formset.is_valid():
                self.message_user(request, 'Uloženy změny')
                return HttpResponseRedirect(request.get_full_path())

        return super().changelist_view(request, extra_context)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        """
        Přizpůsobí queryset pro pole ManyToMany 'predpis' v administraci cen.
         - Pokud je k dispozici object_id (úprava existující ceny), zobrazí se pouze předpisy spojené se stejným zákazníkem
           jako má daná cena, seřazené tak, že aktivní jsou nahoře.
         - Pokud není k dispozici object_id (vytváření nové ceny), zobrazí se pouze aktivní předpisy, seřazené podle názvu.
        """
        if db_field.name == 'predpis':
            object_id = getattr(getattr(request, 'resolver_match', None), 'kwargs', {}).get('object_id')
            if object_id:
                cena = self.get_object(request, object_id)
                if cena and cena.zakaznik_id:
                    kwargs['queryset'] = Predpis.objects.filter(zakaznik_id=cena.zakaznik_id).order_by('-aktivni', 'nazev')
            else:
                # Pokud není object_id (např. při vytváření nové ceny), zobrazí se pouze aktivní předpisy.
                kwargs['queryset'] = Predpis.objects.filter(aktivni=True).order_by('nazev')


        return super().formfield_for_manytomany(db_field, request, **kwargs)


    @admin.display(description='Předpisy', ordering='predpis__nazev', empty_value='-')
    def get_predpisy(self, obj):
        """
        Zobrazí názvy předpisů spojených s cenou a umožní třídění podle hlavičky pole.
        Pokud není žádný předpis spojen, vrátí prázdný řetězec.
        """
        if obj.predpis.filter(aktivni=True).exists():
            predpisy_text = []
            for predpis in obj.predpis.filter(aktivni=True).order_by('nazev'):
                aktivni_text = "A" if predpis.aktivni else "N"
                predpis_text = f"{predpis.nazev}-{aktivni_text}"
                predpisy_text.append(predpis_text)
            predpisy_text = ", ".join(predpisy_text)
            return format_html(
                '<div style="max-width: 780px; white-space: normal;">{}</div>',
                predpisy_text
            )
        return "-"
    
    @admin.display(description='Zák.', ordering='zakaznik__nazev', empty_value='-')
    def get_zakaznik(self, obj):
        """
        Zobrazí zkratku zákazníka spojeného s cenou.
        """
        return obj.zakaznik.zkratka if obj.zakaznik else "-"
    
    @admin.display(description='Popis s délkou', ordering='popis', empty_value='-')
    def popis_s_delkou(self, obj):
        """
        Zobrazí popis ceny s přidanou délkou v jednom řádku, aby se nelámal.
        """
        text = f"{obj.popis}x{int(obj.delka_min)}-{int(obj.delka_max)}" if obj.delka_min and obj.delka_max else obj.popis
        return format_html('<div style="white-space: nowrap;">{}</div>', text)
    

class BednaPoziceInline(admin.TabularInline):
    """
    Inline pro správu beden v rámci pozice.
    """
    model = Bedna
    extra = 0
    fields = ('cislo_bedny', 'behalter_nr', 'hmotnost', 'tara', 'mnozstvi', 'material', 'sarze', 'dodatecne_info',
              'dodavatel_materialu', 'vyrobni_zakazka', 'odfosfatovat', 'tryskat', 'rovnat', 'stav_bedny', 'poznamka',)
    readonly_fields = ('cislo_bedny', 'behalter_nr', 'hmotnost', 'tara', 'mnozstvi', 'material', 'sarze', 'dodatecne_info',
                       'dodavatel_materialu', 'vyrobni_zakazka', 'odfosfatovat', 'tryskat', 'rovnat', 'stav_bedny', 'poznamka',)
    show_change_link = True


@admin.register(Pozice)
class PoziceAdmin(admin.ModelAdmin):
    """
    Správa pozic v administraci.
    """
    fields = ('kod', 'kapacita',)
    readonly_fields = ('kod',)
    list_display = ("kod", "get_pocet_beden", "get_vyuziti", "seznam_beden")
    list_per_page = 20
    search_fields = ("kod",)
    ordering = ("kod",)
    inlines = [BednaPoziceInline]

    @admin.display(description="Obsazenost")
    def get_pocet_beden(self, obj: Pozice):
        return f"{obj.pocet_beden} / {obj.kapacita}"

    @admin.display(description="Využití")
    def get_vyuziti(self, obj: Pozice):
        """
        Zobrazí procentuální využití pozice jako barevný progress bar.
        """
        vyuziti = obj.vyuziti_procent
        pozadi = "#22c55e" if vyuziti < 80 else ("#eab308" if vyuziti < 100 else "#ef4444")
        bar = f"""
        <div style="width:120px;border:1px solid #ddd;height:12px;border-radius:6px;overflow:hidden;">
            <div style="width:{vyuziti}%;height:100%;background:{pozadi};"></div>
        </div>
        """
        return format_html(bar + f" {vyuziti}%")

    @admin.display(description="Bedny na pozici")
    def seznam_beden(self, obj):
        bedny_na_pozici = obj.bedny.values_list("cislo_bedny", flat=True)
        return f"{', '.join(map(str, bedny_na_pozici))}" if bedny_na_pozici else "-"


@admin.register(Pletivo)
class PletivoAdmin(HistoryViewOnlyAdmin):
    """
    Správa pletiv v administraci.
    """
    list_display = ('nazev', 'pocet_vrutu', 'rozmer_oka', 'tloustka_dratu')
    list_display_links = ('nazev',)
    ordering = ['nazev']
    list_per_page = 25

    history_list_display = ['nazev', 'pocet_vrutu', 'rozmer_oka', 'tloustka_dratu']
    history_search_fields = ['nazev']
    history_list_per_page = 20

@admin.register(PoziceZakazkaOrder)
class PoziceZakazkaOrderAdmin(admin.ModelAdmin):
    """
    Správa pozic zakázek v administraci.
    """
    list_display = ('zakazka', 'pozice', 'poradi', 'poznamka_k_navezeni', 'nasledne')
    list_display_links = ('zakazka',)
    ordering = ['pozice', 'poradi']
    list_per_page = 25

    search_fields = ['zakazka__nazev', 'pozice__kod']
    list_filter = ['pozice']


@admin.register(PriorityNotificationRecipient)
class PriorityNotificationRecipientAdmin(admin.ModelAdmin):
    list_display = ('name', 'active', 'get_recipients_count')
    list_filter = ('active',)
    search_fields = ('name', 'users__username', 'groups__name')
    filter_horizontal = ('users', 'groups')

    @admin.display(description='Počet příjemců')
    def get_recipients_count(self, obj):
        users = obj.users.filter(is_active=True).count()
        groups = obj.groups.count()
        return f"{users} uživatelů / {groups} skupin"


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'recipient', 'zakazka', 'get_cislo_bedny', 'message', 'ack_required', 'ack_at')
    list_filter = ('ack_required', 'ack_at', ('recipient', admin.RelatedOnlyFieldListFilter))
    search_fields = ('message', 'recipient__username', 'zakazka__artikl', 'bedna__cislo_bedny')
    ordering = ('-created_at',)
    readonly_fields = ('created_at', 'created_by', 'ack_at', 'ack_by')
    autocomplete_fields = ('recipient', 'zakazka', 'bedna')
    actions = ['potvrdit_notifikace']

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        return qs.filter(recipient=request.user)

    @admin.display(description='Číslo bedny')
    def get_cislo_bedny(self, obj):
        return getattr(obj.bedna, 'cislo_bedny', '-')

    @admin.action(description='Potvrdit vybrané notifikace')
    def potvrdit_notifikace(self, request, queryset):
        now = timezone.now()
        updated = queryset.filter(ack_required=True, ack_at__isnull=True).update(
            ack_at=now,
            ack_by=request.user,
        )
        if updated:
            self.message_user(request, f"Potvrzeno: {updated} notifikací.")
        else:
            self.message_user(request, "Není co potvrdit.")

class RozpracovanostBednaInline(admin.TabularInline):
    model = Rozpracovanost.bedny.through
    fk_name = 'rozpracovanost'
    extra = 0
    can_delete = True
    verbose_name = "Bedna"
    verbose_name_plural = "Bedny v rozpracovanosti"
    fields = (
        'bedna_link', 'cislo_bedny', 'zakazka',
        'stav_snapshot', 'tryskat_snapshot', 'rovnat_snapshot', 'zinkovat_snapshot',
        'hmotnost', 'tara', 'mnozstvi',
    )
    readonly_fields = fields
    ordering = ('bedna__cislo_bedny',)

    @admin.display(description='Bedna')
    def bedna_link(self, obj):
        bedna = obj.bedna
        if not bedna:
            return '-'
        return format_html('<a href="{}">{}</a>', bedna.get_admin_url(), bedna)

    @admin.display(description='Číslo bedny')
    def cislo_bedny(self, obj):
        return getattr(obj.bedna, 'cislo_bedny', '-')

    @admin.display(description='Zakázka')
    def zakazka(self, obj):
        bedna = obj.bedna
        if not bedna or not bedna.zakazka:
            return '-'
        return format_html('<a href="{}">{}</a>', bedna.zakazka.get_admin_url(), bedna.zakazka)

    @admin.display(description='Stav (snapshot)')
    def stav_snapshot(self, obj):
        return obj.get_stav_bedny_display() if obj else '-'

    @admin.display(description='Tryskání (snapshot)')
    def tryskat_snapshot(self, obj):
        return obj.get_tryskat_display() if obj else '-'

    @admin.display(description='Rovnání (snapshot)')
    def rovnat_snapshot(self, obj):
        return obj.get_rovnat_display() if obj else '-'

    @admin.display(description='Zinkování (snapshot)')
    def zinkovat_snapshot(self, obj):
        return obj.get_zinkovat_display() if obj else '-'

    @admin.display(description='Netto kg')
    def hmotnost(self, obj):
        bedna = obj.bedna
        return bedna.hmotnost if bedna and bedna.hmotnost is not None else '-'

    @admin.display(description='Tára kg')
    def tara(self, obj):
        bedna = obj.bedna
        return bedna.tara if bedna and bedna.tara is not None else '-'

    @admin.display(description='Množství ks')
    def mnozstvi(self, obj):
        bedna = obj.bedna
        return bedna.mnozstvi if bedna and bedna.mnozstvi is not None else '-'


@admin.register(Rozpracovanost)
class RozpracovanostAdmin(admin.ModelAdmin):
    """
    Správa měsíční rozpracovanosti v administraci.
    """
    list_display = ('cas_zaznamu', 'pocet_beden',)
    list_display_links = ('cas_zaznamu',)
    ordering = ['-cas_zaznamu']
    list_per_page = 25
    date_hierarchy = 'cas_zaznamu'
    actions = (tisk_rozpracovanost_action,)
    inlines = [RozpracovanostBednaInline]

    class Media:
        js = (
            'orders/js/admin_actions_target_blank.js',
        )

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        bedny_qs = Bedna.objects.only('pk', 'cislo_bedny', 'zakazka').order_by('cislo_bedny')
        return qs.annotate(_bedny_count=Count('bedny', distinct=True)).prefetch_related(
            Prefetch('bedny', queryset=bedny_qs)
        )

    def get_action_choices(self, request, default_choices=models.BLANK_CHOICE_DASH):
        """Seskupení akcí rozpracovanosti do optgroup + formátování placeholderů.
        Skupiny:
        - Tisk dokladů
        - Ostatní - (delete_selected) spadne do 'Ostatní'.
        """
        actions = self.get_actions(request)
        if not actions:
            return default_choices

        group_map = {
            'tisk_rozpracovanost_action': 'Tisk dokladů',
        }
        order = ['Tisk dokladů']
        grouped = {g: [] for g in order}

        for name, (_func, _action_name, desc) in actions.items():
            g = group_map.get(name, 'Ostatní')
            # Přetypovat i případný lazy překlad na str
            text = str(desc) if desc is not None else ''
            # Formátovat jen pokud obsahuje placeholdery delete_selected (bez toho by % vyhodilo chybu)
            if '%(verbose_name' in text:
                try:
                    text = text % {
                        'verbose_name': self.model._meta.verbose_name,
                        'verbose_name_plural': self.model._meta.verbose_name_plural,
                    }
                except Exception:
                    # Při chybě ponechat původní text
                    logger.warning("Nepodařilo se naformátovat popis admin akce v RozpracovanostAdmin.get_action_choices.", exc_info=True)
                    pass
            grouped.setdefault(g, []).append((name, text))

        choices = [default_choices[0]]
        for g in order + [g for g in grouped.keys() if g not in order]:
            opts = grouped.get(g)
            if opts:
                # Přidat skupinu akcí bez řazení akcí uvnitř skupiny
                choices.append((g, opts))
        return choices

    def pocet_beden(self, obj):
        return getattr(obj, '_bedny_count', obj.pocet_beden)

    pocet_beden.short_description = 'Počet beden'


# Nastavení atributů AdminSite
admin.site.index_title = "Správa zakázek"
