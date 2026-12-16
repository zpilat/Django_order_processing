from django import forms
from django.conf import settings
from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Q
from django.forms import BaseFormSet, formset_factory
from django.utils import timezone
from django.utils.formats import get_format
from django.utils.translation import gettext_lazy as _
from django.contrib.admin.widgets import AdminDateWidget
from django.core.exceptions import ValidationError

from decimal import Decimal, ROUND_HALF_UP
from datetime import timedelta
import re

from orders.utils import parse_sarze_search_term
from orders.services.mereni_bedny_service import omezeni_uvolneni_prohybem
from orders.services.stav_bedny_service import duvody_neuplne_kontroly, vyhodnotit_stavy_pri_zkontrolovani
from orders.services.zinkovani_service import opravitelna_odeslani_do_zinkovny

from .models import (
    Sarze, SarzeKrok, Zakaznik, Kamion, Zakazka, Bedna, Predpis, Odberatel, Pozice, Zarizeni, KontrolaBedny,
    DOBA_ZKOUSKY_FIELDS, TypZinkovani, CenaZinkovani,
)
from .choices import (
    StavBednyChoice,
    StavSarzeChoice,
    RovnaniChoice,
    TryskaniChoice,
    PrioritaChoice,
    KamionChoice,
    TypZarizeniChoice,
    ZinkovaniChoice,
    STAV_BEDNY_PRO_NAVEZENI,
    UvolneniKontrolyChoice,
    VysledekKontrolyChoice,
)

import logging
logger = logging.getLogger('orders')


def _current_local_time_without_seconds():
    return timezone.localtime().time().replace(second=0, microsecond=0)


def _validate_sarzekrok_end(cleaned_data):
    datum = cleaned_data.get('datum')
    zacatek = cleaned_data.get('zacatek')
    datum_konce = cleaned_data.get('datum_konce')
    konec = cleaned_data.get('konec')
    errors = {}

    if konec is not None and datum_konce is None:
        errors['datum_konce'] = 'Při vyplnění konce je nutné zadat datum konce.'
    elif datum_konce is not None and konec is None:
        errors['konec'] = 'Při vyplnění data konce je nutné zadat čas konce.'
    elif (
        datum is not None
        and zacatek is not None
        and datum_konce is not None
        and konec is not None
        and (datum_konce < datum or (datum_konce == datum and konec < zacatek))
    ):
        errors['datum_konce'] = 'Konec kroku nesmí být před jeho začátkem.'

    if errors:
        raise ValidationError(errors)


class MinutySekundyField(forms.DurationField):
    """Délka trvání v minutách a sekundách, včetně časů nad 59 minut."""

    default_error_messages = {
        'invalid': 'Zadejte dobu ve formátu mm:ss, např. 02:30. Sekundy musí být 00–59.',
    }

    def __init__(self, *args, **kwargs):
        kwargs.setdefault('widget', forms.TextInput(attrs={
            'placeholder': 'mm:ss', 'pattern': '[0-9]+:[0-5][0-9]', 'size': 8,
        }))
        super().__init__(*args, **kwargs)

    def prepare_value(self, value):
        if isinstance(value, timedelta):
            minutes, seconds = divmod(value // timedelta(seconds=1), 60)
            return f'{minutes:02d}:{seconds:02d}'
        return value

    def to_python(self, value):
        if value in self.empty_values:
            return None
        if isinstance(value, timedelta):
            return value
        match = re.fullmatch(r'([0-9]+):([0-5][0-9])', str(value).strip())
        if match:
            try:
                return timedelta(minutes=int(match[1]), seconds=int(match[2]))
            except (OverflowError, ValueError):
                pass
        raise ValidationError(self.error_messages['invalid'], code='invalid')


class ZakaznikAdminForm(forms.ModelForm):
    class Meta:
        model = Zakaznik
        fields = '__all__'
        field_classes = {field: MinutySekundyField for field in DOBA_ZKOUSKY_FIELDS}


class ImportZakazekForm(forms.Form):
    file = forms.FileField(
        label="Soubor (pouze XLSX)",
        required=False,
        widget=forms.ClearableFileInput(attrs={
            "accept": ".xlsx",
            "style": "padding:.4rem .6rem; border:1px solid var(--hairline-color); "
                     "border-radius:6px; height:1.35rem; width:350px; max-width:450px;"
        }),
    )


class ZakazkaMeasurementForm(forms.ModelForm):
    """Formulář pro zápis měření zakázky v rámci akce kamionu výdej."""

    class Meta:
        model = Zakazka
        fields = ("tvrdost_povrchu", "tvrdost_jadra", "ohyb", "krut", "hazeni")
        widgets = {
            "tvrdost_povrchu": forms.TextInput(attrs={"size": "20"}),
            "tvrdost_jadra": forms.TextInput(attrs={"size": "20"}),
            "ohyb": forms.TextInput(attrs={"size": "20"}),
            "krut": forms.TextInput(attrs={"size": "20"}),
            "hazeni": forms.TextInput(attrs={"size": "20"}),
        }


class KontrolaBednyForm(forms.ModelForm):
    neshoda_fields = KontrolaBedny.NESHODA_FIELDS
    automaticke_duvody = ('neshoda_krivost', 'neshoda_cistota')

    def __init__(self, *args, can_edit=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.can_edit = can_edit
        # Zachovat hodnoty z DB dříve, než se předvyplní automatické důvody a uvolnění.
        self.ulozene_hodnoty = {
            name: getattr(self.instance, name) for name in self.Meta.fields
        }
        self.puvodni_duvody = {name: getattr(self.instance, name) for name in self.neshoda_fields}
        self.omezeni_prohybu = (
            omezeni_uvolneni_prohybem(self.instance.bedna)
            if self.instance.bedna_id else None
        )
        self.upozorneni_prohybu = ''
        if self.instance.bedna_id:
            bedna = self.instance.bedna
            chybi = []
            if bedna.limity_prohybu['bezny'] is None:
                chybi.append('standardní mez prohybu pro zákazníka a délku')
            if bedna.zakazka.kamion_prijem.zakaznik.max_krivych_vrutu is None:
                chybi.append('maximální povolený počet křivých vrutů ve vzorku')
            if chybi:
                self.upozorneni_prohybu = (
                    'Křivost nelze automaticky vyhodnotit. Není nastaveno: '
                    + '; '.join(chybi)
                    + '. Uvolnění se podle prohybu neomezuje; nejde o potvrzení vyhovujícího prohybu.'
                )
        self.cistota_nok = self['cistota'].value() == VysledekKontrolyChoice.NOK
        self.ulozeni_nok = self['ulozeni'].value() == VysledekKontrolyChoice.NOK
        self.povolene_stavy_prohybu = (
            self.omezeni_prohybu.povolene_stavy
            if self.omezeni_prohybu is not None else tuple(UvolneniKontrolyChoice.values)
        )
        povolene_stavy = (
            (UvolneniKontrolyChoice.NESHODA,)
            if self.cistota_nok or self.ulozeni_nok else self.povolene_stavy_prohybu
        )
        if can_edit or self.is_bound:
            field = self.fields['uvolneni']
            field.choices = [
                (value, label) for value, label in UvolneniKontrolyChoice.choices
                if value in povolene_stavy
            ]
            if self.cistota_nok:
                field.error_messages['invalid_choice'] = 'Při čistotě NOK lze uložit pouze Neshodu.'
            elif self.ulozeni_nok:
                field.error_messages['invalid_choice'] = 'Při uložení NOK lze uložit pouze Neshodu.'
            elif self.omezeni_prohybu is not None:
                field.error_messages['invalid_choice'] = self.omezeni_prohybu.zprava
            if not self.is_bound and self.initial.get('uvolneni') not in povolene_stavy:
                self.initial['uvolneni'] = povolene_stavy[0]
            self.initial['neshoda_krivost'] = self.omezeni_prohybu is not None
            self.initial['neshoda_cistota'] = self.cistota_nok
            if self.ulozeni_nok:
                self.initial['neshoda_jine'] = True
                self.fields['neshoda_jine'].disabled = True
            if (
                self['uvolneni'].value() == UvolneniKontrolyChoice.UVOLNENO
                and UvolneniKontrolyChoice.UVOLNENO in povolene_stavy
            ):
                for name in self.neshoda_fields:
                    self.initial[name] = False
                    self.fields[name].disabled = True
        for name in self.automaticke_duvody:
            self.fields[name].disabled = True

    def clean(self):
        cleaned_data = super().clean()
        uvolneni = cleaned_data.get('uvolneni')
        if uvolneni == UvolneniKontrolyChoice.UVOLNENO:
            for name in self.neshoda_fields:
                cleaned_data[name] = False
        if (
            self.ulozene_hodnoty['ulozeni'] == VysledekKontrolyChoice.NOK
            and cleaned_data.get('ulozeni') in (VysledekKontrolyChoice.OK, VysledekKontrolyChoice.NEZADANO)
            and not cleaned_data.get('poznamka')
        ):
            cleaned_data['neshoda_jine'] = False
        if (
            uvolneni in (
                UvolneniKontrolyChoice.NESHODA,
                UvolneniKontrolyChoice.UVOLNENO_S_ODCHYLKOU,
            )
            and not (uvolneni == UvolneniKontrolyChoice.NESHODA and self.instance.bedna.atypicky_prubeh)
            and not any(cleaned_data.get(name) for name in self.neshoda_fields)
        ):
            self.add_error('uvolneni', (
                'Při neshodě vyberte alespoň jeden důvod neshody.'
                if uvolneni == UvolneniKontrolyChoice.NESHODA
                else 'Při uvolnění QS s odchylkou vyberte alespoň jeden důvod odchylky.'
            ))
        if cleaned_data.get('neshoda_jine') and not cleaned_data.get('poznamka'):
            self.add_error('poznamka', 'Při typu neshody "Jiné" uveďte do poznámky, o jakou neshodu se jedná.')
        return cleaned_data

    @property
    def duvody_neshody(self):
        return [self[name] for name in self.neshoda_fields]

    @property
    def zobrazit_duvody_neshody(self):
        return self['uvolneni'].value() in (
            UvolneniKontrolyChoice.NESHODA,
            UvolneniKontrolyChoice.UVOLNENO_S_ODCHYLKOU,
            UvolneniKontrolyChoice.UVOLNENO,
        )

    @property
    def duvody_neshody_zmeneny(self):
        # Disabled fields do not contribute to Django's has_changed().
        return any(self.cleaned_data.get(name) != value for name, value in self.puvodni_duvody.items())

    @property
    def pravidla_pro_js(self):
        return {
            'can_edit': self.can_edit,
            'puvodni_ulozeni': self.ulozene_hodnoty['ulozeni'],
            'krivost': self.omezeni_prohybu is not None,
            'povolene_stavy_prohybu': self.povolene_stavy_prohybu,
            'uvolneni': list(UvolneniKontrolyChoice.choices),
        }

    class Meta:
        model = KontrolaBedny
        fields = (
            'cistota', 'ulozeni', 'pocet_krivych_vrutu_prvni_mereni',
            'pocet_krivych_vrutu_druhe_mereni', 'uvolneni',
            *KontrolaBedny.NESHODA_FIELDS, 'poznamka',
        )
        widgets = {
            'cistota': forms.Select(attrs={'class': 'form-select'}),
            'ulozeni': forms.Select(attrs={'class': 'form-select'}),
            'pocet_krivych_vrutu_prvni_mereni': forms.NumberInput(attrs={'class': 'form-control', 'inputmode': 'numeric', 'autocomplete': 'off'}),
            'pocet_krivych_vrutu_druhe_mereni': forms.NumberInput(attrs={'class': 'form-control', 'inputmode': 'numeric', 'autocomplete': 'off'}),
            'uvolneni': forms.Select(attrs={'class': 'form-select'}),
            'poznamka': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'autocomplete': 'off'}),
            **{
                name: forms.CheckboxInput(attrs={'class': 'form-check-input'})
                for name in KontrolaBedny.NESHODA_FIELDS
            },
        }


class MereniHodnotaInput(forms.TextInput):
    def format_value(self, value):
        formatted = super().format_value(value)
        if isinstance(value, Decimal):
            separator = get_format('DECIMAL_SEPARATOR') if self.is_localized else '.'
            if separator in formatted:
                formatted = formatted.rstrip('0').rstrip(separator)
        return formatted


class MereniBednyForm(forms.Form):
    id = forms.IntegerField(required=False, widget=forms.HiddenInput)
    hodnota = forms.DecimalField(
        label='Naměřená hodnota', max_digits=12, decimal_places=4, localize=True,
        widget=MereniHodnotaInput(attrs={'class': 'form-control form-control-sm', 'inputmode': 'decimal', 'autocomplete': 'off'}),
    )


class BaseMereniBednyFormSet(BaseFormSet):
    def __init__(self, *args, measurements=(), first_entry_rows=None, **kwargs):
        self.measurements = list(measurements)
        if self.measurements:
            self.extra = 1
        elif first_entry_rows is not None:
            self.extra = min(first_entry_rows, self.max_num)
            field_limit = settings.DATA_UPLOAD_MAX_NUMBER_FIELDS
            if field_limit is not None:
                # The POST may include four management fields, the snapshot, CSRF token and submit action.
                fields_per_row = len(self.form.base_fields) + int(self.can_delete)
                self.extra = min(self.extra, max(0, (field_limit - 7) // fields_per_row))
        kwargs['initial'] = [
            {'id': item.pk, 'hodnota': item.hodnota}
            for item in self.measurements
        ]
        super().__init__(*args, **kwargs)
        for form in self.forms:
            value = form['hodnota'].value()
            deleted = self.can_delete and form['DELETE'].value()
            if not deleted and (value is None or str(value).strip() == ''):
                form.fields['hodnota'].widget.attrs['autofocus'] = True
                break

    @classmethod
    def get_deletion_widget(cls):
        return forms.CheckboxInput(attrs={
            'class': 'form-check-input mt-2', 'title': 'Smazat při uložení',
        })

    def clean(self):
        super().clean()
        # Deleted forms must also belong to this bedna and type of test.
        expected = {item.pk for item in self.measurements}
        submitted = []
        for form in self.forms:
            item_id = form.cleaned_data.get('id')
            if form.errors and 'id' in form.errors:
                raise forms.ValidationError('Neplatný odkaz na měření.')
            if item_id is not None:
                submitted.append(item_id)
        if len(submitted) != len(set(submitted)) or set(submitted) != expected:
            raise forms.ValidationError(
                'Seznam měření se změnil nebo obsahuje neplatný odkaz. Načtěte formulář znovu.',
            )


MereniBednyFormSet = formset_factory(
    MereniBednyForm, formset=BaseMereniBednyFormSet, extra=5, can_delete=True,
    max_num=1000, validate_max=True,
)


class ZakazkaPredpisValidatorMixin:
    """
    Mixin pro validaci předpisu v rámci zakázky.
    Zajišťuje, že předpis patří ke stejnému zákazníkovi jako kamion,
    ke kterému je zakázka přiřazena.
    """
    def clean(self):
        cleaned_data = super().clean()
        predpis = cleaned_data.get("predpis")
        kamion = cleaned_data.get("kamion_prijem")

        if predpis and kamion and predpis.zakaznik != kamion.zakaznik:
            logger.error(f"Pokud o přiřazení předpisu „{predpis}“, který nepatří zákazníkovi „{kamion.zakaznik}“ zakázky.")
            raise forms.ValidationError(f"Předpis „{predpis}“ nepatří zákazníkovi „{kamion.zakaznik}“.")
        return cleaned_data


class ZakazkaAdminForm(ZakazkaPredpisValidatorMixin, forms.ModelForm):
    material = forms.CharField(required=False, label="Materiál")
    sarze = forms.CharField(required=False, label="Šarže materiálu")
    dodatecne_info = forms.CharField(required=False, label="Sonder / Zusatzinfo")
    dodavatel_materialu = forms.CharField(required=False, label="Lief.")
    vyrobni_zakazka = forms.CharField(required=False, label="Fertigungs-auftrags Nr.")
    poznamka = forms.CharField(required=False, label="Poznámka HPM")

    class Meta:
        model = Zakazka
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        """
        Inicializace formuláře ZakazkaAdminForm.
        Jsou vyfiltrovány pouze aktivní předpisy zákazníka, pokud je zakázka přiřazena ke kamionu s zákazníkem.
        Jinak jsou zobrazeny všechny aktivní předpisy.
        Jsou vyfiltrovány pouze kamiony, které mají stav 'P' (příjem) a obsahují aspoň jednu zakázku, která
        nemá stav expedováno.
        """
        super().__init__(*args, **kwargs)
        inst = getattr(self, "instance", None)

        # Nastavení querysetu pro pole 'predpis' podle kontextu zakázky
        if 'predpis' in self.fields:
            if inst and inst.pk:
                if not inst.expedovano and inst.kamion_prijem and inst.kamion_prijem.zakaznik:
                    predpis_qs = inst.kamion_prijem.zakaznik.predpisy.filter(aktivni=True)
                    # Při editaci zachová ve výběru i aktuálně přiřazený (potenciálně neaktivní) předpis.
                    if inst.predpis_id:
                        predpis_qs = inst.kamion_prijem.zakaznik.predpisy.filter(
                            Q(aktivni=True) | Q(pk=inst.predpis_id)
                        )
                    self.fields['predpis'].queryset = predpis_qs
            else:
                self.fields['predpis'].queryset = Predpis.objects.filter(aktivni=True)
         
        # Nastavení querysetu pro pole 'kamion_prijem'
        if 'kamion_prijem' in self.fields:
            zakazka_qs = Zakazka.objects.filter(kamion_prijem=OuterRef('pk'), expedovano=False)
            self.fields['kamion_prijem'].queryset = Kamion.objects.filter(
                prijem_vydej=KamionChoice.PRIJEM,
            ).select_related(
                'zakaznik',
            ).annotate(
                ma_neexpedovanou=Exists(zakazka_qs)
            ).filter(
                ma_neexpedovanou=True
            )


class ZakazkaInlineForm(ZakazkaPredpisValidatorMixin, forms.ModelForm):
    """
    Inline formulář pro model Zakazka v Django Adminu, slouží pro automatické vytvoření beden pro jednotlivé zakázky.
    Umožní rozpočítat celkovou hmotnost zakázky na jednotlivé bedny. Přidá všem bedná v zakázce táru a typ materiálu.
    """
    celkova_hmotnost = forms.DecimalField(
        label="Celk. hmotn.",
        min_value=0.0,
        localize=True,
        required=False,
        widget=forms.TextInput(attrs={'size': '8', 'style': 'width: 60px;'})
    )
    celkove_mnozstvi = forms.IntegerField(
        label="Celk. množ.",
        min_value=0,
        required=False,
        widget=forms.NumberInput(attrs={'size': '5', 'style': 'width: 60px;'})
    )
    pocet_beden = forms.IntegerField(
        label="Počet beden",
        min_value=0,
        required=False,
        widget=forms.NumberInput(attrs={'size': '5', 'style': 'width: 40px;'})
    )
    tara = forms.DecimalField(
        label="Tára",
        min_value=0.0,
        localize=True,
        required=False,
        widget=forms.TextInput(attrs={'size': '8', 'style': 'width: 40px;'})
    )
    material = forms.CharField(
        label="Materiál",
        required=False,
        widget=forms.TextInput(attrs={'size': '10', 'style': 'width: 60px;'})
    )
    sarze = forms.CharField(
        label="Šarže",
        required=False,
        widget=forms.TextInput(attrs={'size': '10', 'style': 'width: 60px;'})
    )
    odfosfatovat = forms.BooleanField(
        label="Odfos.",
        required=False,
        widget=forms.CheckboxInput()
    )

    class Meta:
        model = Zakazka
        fields = "__all__"            

    def __init__(self, *args, zakaznik=None, **kwargs):
        """
        Inicializace formuláře ZakazkaInlineForm.
        Pokud existuje instance zakázky nebo kamion, nastaví se queryset pro pole 'predpis'
        """
        super().__init__(*args, **kwargs)
        inst = getattr(self, "instance", None)

        if inst and inst.pk and inst.kamion_prijem and inst.kamion_prijem.zakaznik:
            predpis_qs = inst.kamion_prijem.zakaznik.predpisy.filter(aktivni=True)
            # Při editaci zachová ve výběru i aktuálně přiřazený (potenciálně neaktivní) předpis.
            if inst.predpis_id:
                predpis_qs = inst.kamion_prijem.zakaznik.predpisy.filter(
                    Q(aktivni=True) | Q(pk=inst.predpis_id)
                )
            self.fields['predpis'].queryset = predpis_qs
        elif zakaznik:
            self.fields['predpis'].queryset = zakaznik.predpisy.filter(aktivni=True)
        else:
            self.fields['predpis'].queryset = Predpis.objects.filter(aktivni=True)


class BednaModelForm(forms.ModelForm):
    overit_nezmenenou_kontrolu = True

    def clean(self):
        cleaned = super().clean()
        # Admin ukládá v transakci. Zámek držíme od validace do uložení,
        # aby kontrola nemohla souběžně uložit Neshodu před přechodem K expedici.
        if self.instance.pk and connection.in_atomic_block:
            Bedna.objects.select_for_update().filter(pk=self.instance.pk).exists()
        return cleaned

    def _post_clean(self):
        super()._post_clean()
        # ModelForm už promítl odeslanou zakázku a stav do instance. Platí pro
        # detail, inline i list editaci; zámek z clean() trvá až do zápisu.
        if (
            not self.errors and self.instance.stav_bedny == StavBednyChoice.ZKONTROLOVANO
            and (self.overit_nezmenenou_kontrolu or self.has_changed())
        ):
            puvodni_stav = self.initial.get('stav_bedny', self.instance.stav_bedny)
            if (
                puvodni_stav == StavBednyChoice.ZKONTROLOVANO and self.instance.atypicky_prubeh
                and KontrolaBedny.objects.filter(
                    bedna_id=self.instance.pk, uvolneni=UvolneniKontrolyChoice.NESHODA,
                ).exists()
            ):
                # Provozní úprava rozpracované atypické bedny nepotvrzuje její kontrolu.
                return
            duvody = duvody_neuplne_kontroly(self.instance)
            if puvodni_stav != StavBednyChoice.ZKONTROLOVANO and self.instance.pozastaveno:
                duvody.append('Bedna je pozastavená. Nejprve je nutné zrušit pozastavení.')
            if duvody:
                field = 'stav_bedny' if 'stav_bedny' in self.fields else None
                self.add_error(field, ValidationError(duvody))
            elif puvodni_stav != StavBednyChoice.ZKONTROLOVANO:
                stavy = vyhodnotit_stavy_pri_zkontrolovani(self.instance)
                self.instance.rovnat = stavy['rovnat']
                self.instance.tryskat = stavy['tryskat']


class BednaAdminForm(BednaModelForm):
    """
    Formulář pro model Bedna v Django Adminu. Použití v detailu bedny i v inline bedny.

    Omezuje výběr stavu bedny polí stav_bedny, tryskani, rovnani a zinkovat podle pravidel
    v modelu Bedna v metodách `get_allowed_xxxxx_choices`):

    1. NOVÁ instance (bez PK):
       - Pro stav_bedny nabídne všechny stavy kromě EXPEDOVANO a nastaví `initial` na hodnotu `NEPRIJATO`.
       - Pro tryskat nabídne všechny hodnoty a nastaví `initial` na hodnotu `NEZADANO`.
       - Pro rovnat nabídne všechny hodnoty a nastaví `initial` na hodnotu `NEZADANO`.
       - Pro zinkovat nabídne všechny hodnoty a nastaví `initial` zatím na hodnotu NEZINKOVAT, po rozjezdu externího zinkování `NEZADANO`.

    2. EXISTUJÍCÍ instance:
       - Pro stav_bedny nabídne všechny možné stavy, které jsou povoleny pro danou bednu a nastaví `initial` na aktuální stav.
       - Pro tryskat, rovnat a zinkovat nabídne všechny možné stavy, které jsou povoleny pro danou bednu a nastaví `initial` na aktuální stav.

    Omezuje jak při tvorbě, tak při změně výběr zakázky na ty zakázky, které ještě nejsou expedované.
    """
    brutto = forms.DecimalField(
        label="Brutto kg",
        min_value=0.0,
        decimal_places=1,
        max_digits=5,
        localize=True,
        required=False,
        help_text="Zadejte brutto pro výpočet táry pouze v případě, že není zadána.",
        widget=forms.TextInput(attrs={'size': '8', 'style': 'width: 60px;'})
    )

    class Meta:
        model = Bedna
        fields = "__all__"
        help_texts = {
            'atypicky_prubeh': (
                'Ruční změna upraví pouze příznak. Pro standardní převod použijte akci '
                '„Převést na atypický průběh“. Měření jsou u atypické bedny nepovinná '
                'a zadané výsledky se dál vyhodnocují.'
            ),
        }
        
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Pokud je stav_bedny EXPEDOVANO, zobrazí se v detailu kvůli has_change_permission v adminu bedny ne jako formulář,
        # ale pouze čistý text. Objekt pak nemá fields ve formuláři, takže není potřeba ho inicializovat.
        # Pozor: Nefunguje v případě, že existuje nemodelové pole (brutto), proto je potřeba ještě další validace
        # existence jednotlivých polí v self.fields.
        if not self.fields:
            return

        field_stav_bedny = self.fields.get("stav_bedny")
        field_tryskat = self.fields.get("tryskat")
        field_rovnat = self.fields.get("rovnat")
        field_zinkovat = self.fields.get("zinkovat")

        # nová bedna
        if not self.instance or not self.instance.pk:
            # Nastaví pro stav bedny všechny možné stavy kromě EXPEDOVANO
            allowed_stav_bedny = [choice for choice in StavBednyChoice.choices if choice[0] != StavBednyChoice.EXPEDOVANO]
            if field_stav_bedny:
                field_stav_bedny.choices = allowed_stav_bedny
                field_stav_bedny.initial = StavBednyChoice.NEPRIJATO
            if field_tryskat:
                field_tryskat.initial = TryskaniChoice.NEZADANO
            if field_rovnat:
                field_rovnat.initial = RovnaniChoice.NEZADANO
            if field_zinkovat:
                field_zinkovat.initial = ZinkovaniChoice.NEZINKOVAT  # zatím NEZINKOVAT, po rozjezdu externího zinkování NEZADANO
            

        # editace: vrátí dle logiky v modelu v případě, že existují příslušná pole
        else:
            if field_stav_bedny:
                field_stav_bedny.choices = self.instance.get_allowed_stav_bedny_choices()
                field_stav_bedny.initial = self.instance.stav_bedny

            if field_tryskat:
                field_tryskat.choices = self.instance.get_allowed_tryskat_choices()
                field_tryskat.initial = self.instance.tryskat

            if field_rovnat:
                field_rovnat.choices = self.instance.get_allowed_rovnat_choices()
                field_rovnat.initial = self.instance.rovnat

            if field_zinkovat:
                field_zinkovat.choices = self.instance.get_allowed_zinkovat_choices()
                field_zinkovat.initial = self.instance.zinkovat

        if 'zakazka' in self.fields:
            # Nastavení querysetu pro pole 'zakazka' na zakázky, které nejsou expedované
            self.fields['zakazka'].queryset = Zakazka.objects.filter(expedovano=False).order_by('-id')

    def clean(self):
        """
        Výpočet táry pro formulář BednaAdminForm.
        """
        cleaned = super().clean()

        # Pole 'brutto' se díky get_fieldsets zobrazuje pouze v případě, že zatím není v db uložena tára
        if 'brutto' in self.fields:
            # Načtení hodnot pro výpočet táry
            hmotnost = cleaned.get('hmotnost')
            tara = cleaned.get('tara')
            brutto = cleaned.get('brutto')

            # Pokud není zadáno brutto, není co počítat, vrátí se
            if brutto is None or brutto <= 0:
                return cleaned

            # Výpočet táry z brutto hmotnosti proběhne pouze v případě, že tára není zadána nebo není nula
            # Pokud je zadána tára > 0, je to chyba, protože nesmí být zadáno současně brutto i tára. 
            if tara is not None and tara > 0:
                self.add_error('brutto', "Pokud je zadána tára, nesmí být zadáno brutto.")
            
            # Pokud není zadána hmotnost, dá chybovou hlášku, protože bez hmotnosti nelze táru spočítat
            if hmotnost is None or hmotnost <= 0:
                self.add_error('hmotnost', "Pro výpočet táry z brutto musí být zadána platná hmotnost (>0).")

            # Pokud je brutto menší nebo rovno hmotnosti, je to chyba, protože tára by byla záporná nebo nula
            if hmotnost is not None and brutto <= hmotnost:
                self.add_error('brutto', "Brutto musí být větší než hmotnost pro výpočet kladné táry.")
            
            # Výpočet táry pokud nebyly nalezeny chyby
            if not self.errors:
                vypocet = brutto - hmotnost
                cleaned['tara'] = (vypocet).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)

        return cleaned


class BednaChangeListForm(BednaModelForm):
    """
    Formulář pro model Bedna v Changelistu Django Adminu.

    Omezuje výběr stavu bedny polí stav_bedny, tryskani a rovnani podle pravidel
    v modelu Bedna v metodách `get_allowed_xxxxx_choices`):

       - Pro stav_bedny nabídne všechny možné stavy, které jsou povoleny pro danou bednu a nastaví `initial` na aktuální stav.
       - Pro tryskat, rovnat a zinkovat nabídne všechny možné stavy, které jsou povoleny pro danou bednu a nastaví `initial` na aktuální stav.
    """
    # Nezměněný řádek se neukládá a nesmí blokovat změny jiných beden.
    overit_nezmenenou_kontrolu = False

    class Meta:
        model = Bedna
        fields = "__all__"

    CONCURRENT_CHANGE_MESSAGE = _(
        'Hodnota už není platná (záznam se mezitím změnil v jiné záložce nebo jiným uživatelem). '
        'Vyberte z aktuálně dostupných možností.'
    )
        
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Pokud je stav_bedny EXPEDOVANO, zobrazí se v detailu kvůli has_change_permission v adminu bedny ne jako formulář, ale pouze čistý text.
        # Objekt pak nemá fields ve formuláři, takže není potřeba ho inicializovat.
        if not self.fields:
            return

        field_stav_bedny = self.fields.get("stav_bedny")
        field_tryskat = self.fields.get("tryskat")
        field_rovnat = self.fields.get("rovnat")
        field_zinkovat = self.fields.get("zinkovat")

        for field in (field_stav_bedny, field_tryskat, field_rovnat, field_zinkovat):
            if field:
                field.error_messages['invalid_choice'] = self.CONCURRENT_CHANGE_MESSAGE

        # V changelistu vždy pouze editace: vrátí dle logiky v modelu v případě, že existují příslušná pole
        if field_stav_bedny:
            field_stav_bedny.choices = self.instance.get_allowed_stav_bedny_choices()
            field_stav_bedny.initial = self.instance.stav_bedny

        if field_tryskat:
            field_tryskat.choices = self.instance.get_allowed_tryskat_choices()
            field_tryskat.initial = self.instance.tryskat

        if field_rovnat:
            field_rovnat.choices = self.instance.get_allowed_rovnat_choices()
            field_rovnat.initial = self.instance.rovnat

        if field_zinkovat:
            field_zinkovat.choices = self.instance.get_allowed_zinkovat_choices()
            field_zinkovat.initial = self.instance.zinkovat


class VyberKamionVydejForm(forms.Form):
    """
    Formulář pro výběr kamionu pro expedici zakázek.
    Umožňuje vybrat kamion, který má stav 'V' (výdej).
    Při inicializaci se nastaví queryset kamionů podle zadaného zákazníka.
    """
    kamion = forms.ModelChoiceField(
        queryset=Kamion.objects.none(),
        label="Vyberte kamion pro expedici",
        required=True
    )

    def __init__(self, *args, **kwargs):
        zakaznik = kwargs.pop('zakaznik', None)
        super().__init__(*args, **kwargs)
        if zakaznik:
            self.fields['kamion'].queryset = Kamion.objects.filter(
                prijem_vydej=KamionChoice.VYDEJ,
                zakaznik=zakaznik,
                datum__gte=timezone.now()-timezone.timedelta(days=10)
            ).order_by('-id')


class OdberatelForm(forms.Form):
    """
    Formulář pro výběr odběratele.
    Umožňuje vybrat odběratele při expedici zakázky.
    """
    odberatel = forms.ModelChoiceField(
        queryset=Odberatel.objects.all(),
        label="Vyberte odběratele",
    )


class OdeslaniDoZinkovnyForm(forms.Form):
    zinkovna = forms.ModelChoiceField(
        queryset=Odberatel.objects.filter(nabizet_pro_zinkovani=True), label='Zinkovna',
    )
    datum = forms.DateField(
        label='Datum odeslání', initial=timezone.localdate, input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}),
    )
    poznamka = forms.CharField(label='Poznámka do dodacího listu', required=False, widget=forms.Textarea(attrs={'rows': 3}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        zinkovna = self.fields['zinkovna']
        zinkovna.label_from_instance = lambda firma: f'{firma.nazev} ({firma.mesto})' if firma.mesto else firma.nazev
        if not self.is_bound:
            zinkovny = list(zinkovna.queryset.values_list('pk', flat=True)[:2])
            if len(zinkovny) == 1:
                self.initial.setdefault('zinkovna', zinkovny[0])


class PridatBednyKOdeslaniDoZinkovnyForm(forms.Form):
    odeslani = forms.ModelChoiceField(queryset=opravitelna_odeslani_do_zinkovny(), label='Odeslání do zinkovny')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['odeslani'].label_from_instance = lambda odeslani: (
            f'{odeslani.cislo_dl} · {odeslani.zinkovna_nazev} · {odeslani.datum:%d. %m. %Y}'
        )


class ObjednavkaZinkovnyForm(forms.Form):
    dodaci_termin = forms.DateField(
        label='Dodací termín', required=False, input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}),
    )


class CenaZinkovaniForm(forms.ModelForm):
    class Meta:
        model = CenaZinkovani
        fields = ('zinkovna', 'delka_min', 'delka_max', 'cena_za_kg')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        zinkovna = self.fields.get('zinkovna')
        if zinkovna is not None:
            zinkovna.queryset = zinkovna.queryset.filter(
                Q(nabizet_pro_zinkovani=True) | Q(pk=self.instance.zinkovna_id),
            )


class CenaZinkovaniInlineFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        zmenene_formulare = [form for form in self.forms if form.has_changed() and form.cleaned_data]
        if not zmenene_formulare:
            return

        pasma = []
        if self.instance.pk is not None:
            # Admin ukládá typ i pásma v jedné transakci. Další editace téhož typu počká na její konec.
            if not TypZinkovani.objects.select_for_update().filter(pk=self.instance.pk).exists():
                raise ValidationError('Typ zinkování již neexistuje.')
            zmenene_ids = [form.instance.pk for form in zmenene_formulare if form.instance.pk is not None]
            pasma = list(
                CenaZinkovani.objects.filter(typ_zinkovani=self.instance).exclude(pk__in=zmenene_ids)
                .values_list('zinkovna_id', 'delka_min', 'delka_max')
            )

        for form in zmenene_formulare:
            data = form.cleaned_data
            if not data.get('DELETE'):
                pasma.append((data['zinkovna'].pk, data['delka_min'], data['delka_max']))
        self.overit_pasma(pasma)

    def save_existing_objects(self, commit=True):
        if commit:
            menene_ids = [
                form.instance.pk for form in self.initial_forms if form.instance.pk is not None and form.has_changed()
            ]
            if menene_ids:
                # Sazby založené před zavedením historie získají při první úpravě i původní hodnoty.
                historie = CenaZinkovani.history.model.objects.filter(id=OuterRef('pk'))
                puvodni = list(self.instance.ceny.filter(pk__in=menene_ids).filter(~Exists(historie)))
                if puvodni:
                    for sazba in puvodni:
                        sazba._history_user = None
                    CenaZinkovani.history.bulk_history_create(
                        puvodni, default_change_reason='Původní stav sazby před první zaznamenanou změnou.',
                    )
        return super().save_existing_objects(commit=commit)

    @staticmethod
    def overit_pasma(pasma):
        serazena = sorted(pasma, key=lambda pasmo: pasmo[:2])
        for predchozi, aktualni in zip(serazena, serazena[1:]):
            zinkovna, _, horni_hrana = predchozi
            aktualni_zinkovna, dolni_hrana, _ = aktualni
            if zinkovna == aktualni_zinkovna and (horni_hrana is None or dolni_hrana < horni_hrana):
                raise ValidationError('Délková pásma pro stejnou zinkovnu se překrývají. Upravte jejich hranice.')


class KNavezeniForm(forms.Form):
    """
    Formulář pro výběr pozice pro bednu při změně stavu na k navezení.
    """
    bedna_id = forms.IntegerField(widget=forms.HiddenInput())
    poznamka_k_navezeni = forms.CharField(label="Poznámka k navezení", required=False)
    pozice = forms.ModelChoiceField(
        queryset=Pozice.objects.all(),
        label="Pozice",
        required=False
    )

class NavezenoForm(forms.Form):
    """
    Formulář pro výběr pozice pro bednu při změně stavu na NAVEZENO.
    """
    bedna_id = forms.IntegerField(widget=forms.HiddenInput())
    pozice = forms.ModelChoiceField(
        queryset=Pozice.objects.all(),
        label="Pozice",
        required=False
    )


class SarzeSkenerCteckaForm(forms.Form):
    
    cislo_sarze = forms.CharField(
        required=True,
        label='Šarže',
        max_length=10,
        widget=forms.TextInput(attrs={
            'class': 'form-control form-control-lg text-center',
            'size': '10',
            'autocomplete': 'off',
            'autofocus': 'autofocus',
            'placeholder': 'Zadej číslo šarže (např. 25, 00025, S00025)',
        }),
    )

    def clean_cislo_sarze(self):
        value = parse_sarze_search_term(self.cleaned_data.get('cislo_sarze'))
        if value is None:
            raise ValidationError('Zadaná šarže není ve správném formátu (např. S00025 nebo 00025).')
        return value


class BednaSkenerCteckaForm(forms.Form):
    cislo_bedny = forms.IntegerField(
        required=True,
        label='Bedna',
        min_value=1,
        widget=forms.NumberInput(attrs={
            'class': 'form-control form-control-lg text-center',
            'size': '10',
            'autocomplete': 'off',
            'autofocus': 'autofocus',
            'placeholder': 'Zadej číslo bedny',
        }),
    )


class SarzeKrokActionInitForm(forms.Form):
    datum = forms.DateField(
        required=True,
        label='Datum začátku',
        input_formats=['%d.%m.%Y', '%Y-%m-%d'],
        widget=AdminDateWidget(),
    )
    zarizeni = forms.ModelChoiceField(
        queryset=Zarizeni.objects.order_by('kod_zarizeni', 'nazev_zarizeni'),
        required=True,
        label='Pracoviště',
    )
    zacatek = forms.TimeField(required=True, label='Začátek', input_formats=['%H:%M', '%H.%M'])
    datum_konce = forms.DateField(
        required=False,
        label='Datum konce',
        input_formats=['%d.%m.%Y', '%Y-%m-%d'],
        widget=AdminDateWidget(),
    )
    konec = forms.TimeField(required=False, label='Konec', input_formats=['%H:%M', '%H.%M'])
    operator = forms.CharField(max_length=30, required=True, label='Operátor')
    program = forms.CharField(max_length=20, required=False, label='Program')
    alarm = forms.CharField(max_length=50, required=False, label='Alarm')
    poznamka = forms.CharField(max_length=100, required=False, label='Poznámka')

    def __init__(self, *args, **kwargs):
        self.sarze = kwargs.pop('sarze', None)
        super().__init__(*args, **kwargs)
        # Nastavení upozornění pro zarizeni, které už mají v této sarži krok.
        if 'zarizeni' in self.fields and self.sarze:
            # Získání všech zařízení, které už mají v této šarži krok
            existing_zarizeni_ids = set(self.sarze.kroky.values_list('zarizeni_id', flat=True))
            self.fields["zarizeni"].label_from_instance = (
                lambda obj: (
                        f"{obj.zkraceny_nazev_zarizeni} - Pro toto pracoviště již existuje krok v této šarži."
                ) if obj.id in existing_zarizeni_ids else f"{obj.zkraceny_nazev_zarizeni}"
            )             

    def clean_operator(self):
        operator = (self.cleaned_data.get('operator') or '').strip()
        if not operator:
            raise ValidationError('Pole Operátor je povinné.')
        return operator

    def clean(self):
        cleaned_data = super().clean()
        _validate_sarzekrok_end(cleaned_data)
        return cleaned_data


class SarzeScanKrokChangeForm(forms.ModelForm):
    class Meta:
        model = SarzeKrok
        fields = (
            'datum', 'zarizeni', 'zacatek', 'datum_konce', 'konec',
            'operator', 'program', 'alarm', 'poznamka',
        )
        widgets = {
            'datum': forms.DateInput(
                attrs={'class': 'form-control', 'type': 'date'},
                format='%Y-%m-%d',
            ),
            'zarizeni': forms.Select(attrs={'class': 'form-select'}),
            'zacatek': forms.TimeInput(
                attrs={'class': 'form-control', 'type': 'time'},
                format='%H:%M',
            ),
            'datum_konce': forms.DateInput(
                attrs={'class': 'form-control', 'type': 'date'},
                format='%Y-%m-%d',
            ),
            'konec': forms.TimeInput(
                attrs={'class': 'form-control', 'type': 'time'},
                format='%H:%M',
            ),
            'operator': forms.TextInput(attrs={'class': 'form-control'}),
            'program': forms.TextInput(attrs={'class': 'form-control'}),
            'alarm': forms.TextInput(attrs={'class': 'form-control'}),
            'poznamka': forms.TextInput(attrs={'class': 'form-control'}),
        }


class RychleZalozeniSarzeForm(forms.Form):
    cislo_pripravku = forms.IntegerField(
        required=True,
        min_value=0,
        label='Číslo přípravku',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': '0'}),
    )
    cislo_pracoviste = forms.IntegerField(
        required=True,
        min_value=1,
        max_value=6,
        label='Číslo pracoviště',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': '1', 'max': '6'}),
    )
    popousteni = forms.CharField(
        required=False,
        max_length=30,
        label='Popouštění',
        widget=forms.TextInput(attrs={'class': 'form-control'}),
    )
    poznamka_sarze = forms.CharField(
        required=False,
        max_length=100,
        label='Poznámka šarže',
        widget=forms.TextInput(attrs={'class': 'form-control'}),
    )
    datum = forms.DateField(
        required=True,
        label='Datum začátku',
        input_formats=['%Y-%m-%d', '%d.%m.%Y'],
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
    )
    zacatek = forms.TimeField(
        required=True,
        label='Začátek',
        input_formats=['%H:%M', '%H.%M'],
        initial=_current_local_time_without_seconds,
        widget=forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}, format='%H:%M'),
    )
    konec = forms.TimeField(
        required=False, # konec kroku není povinný, protože při rychlém založení šarže nemusí být hned zadán
        label='Konec',
        input_formats=['%H:%M', '%H.%M'],
        widget=forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}, format='%H:%M'),
    )
    datum_konce = forms.DateField(
        required=False,
        label='Datum konce',
        input_formats=['%Y-%m-%d', '%d.%m.%Y'],
        widget=forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
    )
    operator = forms.CharField(
        required=True,
        max_length=30,
        label='Operátor',
        widget=forms.TextInput(attrs={'class': 'form-control', 'autocomplete': 'on'}),
    )
    poznamka_kroku = forms.CharField(
        required=False,
        max_length=100,
        label='Poznámka kroku nakládání',
        widget=forms.TextInput(attrs={'class': 'form-control'}),
    )

    def __init__(self, *args, sarze=None, krok=None, locked_cislo_pracoviste=None, **kwargs):
        if (sarze is None) != (krok is None):
            raise ValueError('Pro úpravu musí být předána šarže i krok.')
        if krok is not None and krok.sarze_id != sarze.pk:
            raise ValueError('Krok nepatří k předané šarži.')

        self.sarze = sarze
        self.krok = krok
        self.locked_cislo_pracoviste = locked_cislo_pracoviste
        if sarze is not None:
            initial = kwargs.setdefault('initial', {})
            initial.setdefault('cislo_pripravku', sarze.cislo_pripravku)
            initial.setdefault('cislo_pracoviste', sarze.cislo_pracoviste)
            initial.setdefault('popousteni', sarze.popousteni)
            initial.setdefault('poznamka_sarze', sarze.poznamka)
            initial.setdefault('datum', krok.datum)
            initial.setdefault('zacatek', krok.zacatek)
            initial.setdefault('datum_konce', krok.datum_konce)
            initial.setdefault('konec', krok.konec)
            initial.setdefault('operator', krok.operator)
            initial.setdefault('poznamka_kroku', krok.poznamka)

        super().__init__(*args, **kwargs)
        if self.krok is None:
            self.fields.pop('datum_konce', None)
            self.fields.pop('konec', None)
        if self.locked_cislo_pracoviste is not None:
            self.initial['cislo_pracoviste'] = self.locked_cislo_pracoviste
            self.fields['cislo_pracoviste'].widget.attrs['readonly'] = 'readonly'

    def clean_operator(self):
        operator = (self.cleaned_data.get('operator') or '').strip()
        if not operator:
            raise ValidationError('Pole Operátor je povinné.')
        return operator

    def clean_poznamka_kroku(self):
        return (self.cleaned_data.get('poznamka_kroku') or '').strip()
    
    def clean_poznamka_sarze(self):
        return (self.cleaned_data.get('poznamka_sarze') or '').strip()

    def clean(self):
        cleaned_data = super().clean()
        zarizeni = self._get_nakladani_zarizeni()
        if zarizeni is None:
            raise ValidationError(
                'Pracoviště Nakládání nebylo nalezeno jednoznačně. Zkontrolujte číselník pracovišť.'
            )
        cleaned_data['zarizeni'] = zarizeni
        if self.krok is None and any(
            (self.data.get(self.add_prefix(field_name)) or '').strip()
            for field_name in ('datum_konce', 'konec')
        ):
            raise ValidationError('Při rychlém založení šarže se konec kroku nezadává.')

        _validate_sarzekrok_end(cleaned_data)

        cislo_pracoviste = cleaned_data.get('cislo_pracoviste')
        if self.locked_cislo_pracoviste is not None and cislo_pracoviste != self.locked_cislo_pracoviste:
            self.add_error(
                'cislo_pracoviste',
                f'Šarži lze založit pouze pro pracoviště č.{self.locked_cislo_pracoviste}.',
            )

        if self.krok is not None and cleaned_data.get('konec') is not None:
            ma_zadanou_bednu = self.krok.krok_bedny.filter(bedna__isnull=False).exists()
            if not ma_zadanou_bednu:
                self.add_error(
                    'konec',
                    'Konec kroku lze zadat až po zadání alespoň jedné bedny do šarže.',
                )

        uklada_se_otevreny_krok = cleaned_data.get('konec') is None
        if cislo_pracoviste and uklada_se_otevreny_krok:
            otevrene_kroky = SarzeKrok.objects.filter(
                sarze__cislo_pracoviste=cislo_pracoviste,
                zarizeni__typ_zarizeni=TypZarizeniChoice.NAKLADANI,
                konec__isnull=True,
            )
            if self.krok is not None:
                otevrene_kroky = otevrene_kroky.exclude(pk=self.krok.pk)
            if otevrene_kroky.exists():
                self.add_error(
                    'cislo_pracoviste',
                    f'Pro pracoviště č.{cislo_pracoviste} už existuje otevřený krok nakládání.',
                )
        return cleaned_data

    def save(self):
        if not self.is_valid():
            raise ValueError('Formulář musí být před uložením validní.')

        data = self.cleaned_data
        with transaction.atomic():
            if self.sarze is not None:
                sarze = Sarze.objects.select_for_update().get(pk=self.sarze.pk)
                krok = SarzeKrok.objects.select_for_update().get(
                    pk=self.krok.pk,
                    sarze=sarze,
                )
                sarze.cislo_pripravku = data['cislo_pripravku']
                sarze.cislo_pracoviste = data['cislo_pracoviste']
                sarze.popousteni = data['popousteni'] or None
                sarze.poznamka = data['poznamka_sarze'] or None
                sarze.save(
                    update_fields=[
                        'cislo_pripravku',
                        'cislo_pracoviste',
                        'popousteni',
                        'poznamka'
                    ]
                )

                krok.datum = data['datum']
                krok.zarizeni = data['zarizeni']
                krok.zacatek = data['zacatek']
                krok.datum_konce = data['datum_konce']
                krok.konec = data['konec']
                krok.operator = data['operator']
                krok.poznamka = data['poznamka_kroku'] or None
                krok.save(
                    update_fields=[
                        'datum',
                        'zarizeni',
                        'zacatek',
                        'datum_konce',
                        'konec',
                        'operator',
                        'poznamka',
                    ]
                )
                return sarze, krok

            sarze = Sarze.objects.create(
                datum_zalozeni=timezone.localdate(),
                cislo_pripravku=data['cislo_pripravku'],
                cislo_pracoviste=data['cislo_pracoviste'],
                stav_sarze=StavSarzeChoice.NALOZENA,
                popousteni=data['popousteni'] or None,
                poznamka=data['poznamka_sarze'] or None,
            )
            krok = SarzeKrok.objects.create(
                sarze=sarze,
                poradi=1,
                datum=data['datum'],
                zarizeni=data['zarizeni'],
                zacatek=data['zacatek'],
                datum_konce=None,
                konec=None,
                operator=data['operator'],
                poznamka=data['poznamka_kroku'] or None,
            )
        return sarze, krok

    def _get_nakladani_zarizeni(self):
        qs = Zarizeni.objects.filter(typ_zarizeni=TypZarizeniChoice.NAKLADANI)
        if qs.count() == 1:
            return qs.first()
        return None


class SarzeKrokPatroPolozkaForm(forms.Form):
    bedna = forms.ModelChoiceField(
        queryset=Bedna.objects.none(),
        required=False,
        label='Bedna',
        widget=forms.Select(attrs={'class': 'form-select form-select-sm js-bedna'}),
    )
    popis_mimo_db = forms.CharField(
        required=False,
        max_length=50,
        label='Popis mimo DB',
        widget=forms.TextInput(attrs={'class': 'form-control form-control-sm js-iron-label'}),
    )
    zakaznik_mimo_db = forms.CharField(
        required=False,
        max_length=50,
        label='Zákazník mimo DB',
        widget=forms.TextInput(attrs={'class': 'form-control form-control-sm js-iron-label'}),
    )
    zakazka_mimo_db = forms.CharField(
        required=False,
        max_length=30,
        label='Zakázka mimo DB',
        widget=forms.TextInput(attrs={'class': 'form-control form-control-sm js-iron-label'}),
    )
    cislo_bedny_mimo_db = forms.CharField(
        required=False,
        max_length=30,
        label='Číslo bedny mimo DB',
        widget=forms.TextInput(attrs={'class': 'form-control form-control-sm js-iron-label'}),
    )
    procent_z_patra = forms.IntegerField(
        required=False,
        min_value=5,
        max_value=100,
        widget=forms.HiddenInput(attrs={'class': 'js-percentage'}),
    )

    def __init__(self, *args, **kwargs):
        self.bedna_only = kwargs.pop('bedna_only', False)
        super().__init__(*args, **kwargs)
        allowed_states = [
            state.value if hasattr(state, 'value') else state
            for state in STAV_BEDNY_PRO_NAVEZENI
        ]
        self.fields['bedna'].queryset = (
            Bedna.objects
            .filter(stav_bedny__in=allowed_states)
            .filter(pozastaveno=False)
            .select_related('zakazka', 'zakazka__kamion_prijem', 'zakazka__kamion_prijem__zakaznik')
            .order_by('-cislo_bedny')
        )
        if self.bedna_only:
            for field_name in (
                'popis_mimo_db',
                'zakaznik_mimo_db',
                'zakazka_mimo_db',
                'cislo_bedny_mimo_db',
            ):
                self.fields.pop(field_name, None)

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('DELETE'):
            return cleaned_data

        bedna = cleaned_data.get('bedna')
        if bedna and bedna.pozastaveno:
            self.add_error('bedna', 'Pozastavenou bednu nelze vložit do šarže.')

        if self.bedna_only:
            return cleaned_data

        iron_fields = (
            'popis_mimo_db',
            'zakaznik_mimo_db',
            'zakazka_mimo_db',
            'cislo_bedny_mimo_db',
        )
        iron_field_mandatory = (
            'popis_mimo_db',
            'zakaznik_mimo_db',
            'zakazka_mimo_db',
        )
        iron_values = {
            field_name: (cleaned_data.get(field_name) or '').strip()
            for field_name in iron_fields
        }
        for field_name, value in iron_values.items():
            cleaned_data[field_name] = value

        has_iron_value = any(iron_values.values())
        if not bedna and not has_iron_value:
            return cleaned_data

        if bedna and has_iron_value:
            raise ValidationError('Vyplňte buď bednu, nebo údaje železa mimo DB, ne obojí.')

        iron_values_for_mandatory = {
            field_name: iron_values[field_name]
            for field_name in iron_field_mandatory
        }

        if has_iron_value:
            missing_labels = [
                self.fields[field_name].label
                for field_name, value in iron_values_for_mandatory.items()
                if not value
            ]
            if missing_labels:
                raise ValidationError(
                    f"Pro železo vyplňte povinná pole. Chybí: {', '.join(missing_labels)}."
                )

        return cleaned_data

    def has_item(self):
        if not hasattr(self, 'cleaned_data') or self.cleaned_data.get('DELETE'):
            return False
        if self.bedna_only:
            return bool(self.cleaned_data.get('bedna'))
        return bool(
            self.cleaned_data.get('bedna')
            or self.cleaned_data.get('popis_mimo_db')
            or self.cleaned_data.get('zakaznik_mimo_db')
            or self.cleaned_data.get('zakazka_mimo_db')
            or self.cleaned_data.get('cislo_bedny_mimo_db')
        )


class BaseSarzeKrokPatroFormSet(BaseFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return

        active_forms = [form for form in self.forms if form.has_item()]
        if not active_forms:
            if all(getattr(form, 'bedna_only', False) for form in self.forms):
                raise ValidationError('Vyplňte alespoň jednu bednu.')
            raise ValidationError('Vyplňte alespoň jednu bednu nebo jeden řádek železa.')
        if len(active_forms) > 5:
            raise ValidationError('Jedno patro může obsahovat nejvýše 5 položek.')

        percentages = [
            form.cleaned_data.get('procent_z_patra')
            for form in active_forms
        ]
        if any(value is None for value in percentages):
            raise ValidationError('Nastavte rozdělení roštu pro všechny položky.')
        if sum(percentages) > 100:
            raise ValidationError('Součet procent všech položek v patře nesmí překročit 100 %.')

    def active_forms(self):
        return [form for form in self.forms if form.has_item()]


def get_sarze_krok_patro_formset(*, extra=5):
    return formset_factory(
        SarzeKrokPatroPolozkaForm,
        formset=BaseSarzeKrokPatroFormSet,
        extra=extra,
        can_delete=True,
        max_num=5,
        validate_max=True,
    )
