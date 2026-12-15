from django.db import models, transaction, IntegrityError
from django.conf import settings
from django.contrib.auth.models import Group
from django.db.models.deletion import ProtectedError
from django.utils.translation import gettext_lazy as _
from django.urls import reverse
from django.core.exceptions import ValidationError, ObjectDoesNotExist
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db.models import Sum
from django.db.models import Q, Max, F, Exists, OuterRef
from django.db.models.functions import ExtractYear
from django.utils import timezone
from datetime import datetime, timedelta

from simple_history.models import HistoricalRecords

import re
from decimal import Decimal

from .billing import (
    billed_amount, is_operation_billable, operation_conditions,
    operation_unit_price, summarize_operation,
)

from .choices import (
    StavBednyChoice,
    StavSarzeChoice,
    RovnaniChoice,
    TryskaniChoice,
    ZinkovaniChoice,
    PrioritaChoice,
    KamionChoice,
    AlphabetChoice,
    TypZarizeniChoice,
    TypZkouskyChoice,
    VysledekKontrolyChoice,
    UvolneniKontrolyChoice,
    STAV_BEDNY_SKLADEM,
    STAV_BEDNY_PRO_NAVEZENI,
    STAV_BEDNY_ROZPRACOVANOST,
)

import logging
logger = logging.getLogger('orders')

DOBA_ZKOUSKY_FIELDS = (
    'doba_prohyb', 'doba_krut', 'doba_ohyb',
    'doba_tvrdost_jadra', 'doba_tvrdost_povrchu', 'doba_vrstva',
)

class Zakaznik(models.Model):
    nazev = models.CharField(max_length=100, verbose_name='Název zákazníka', unique=True)
    zkraceny_nazev = models.CharField(max_length=15, verbose_name='Zkrácený název', unique=True,
                                       help_text='Zkrácený název zákazníka, např. pro zobrazení v kartě bedny a v přehledech.')
    zkratka = models.CharField(max_length=3, verbose_name='Zkratka', unique=True,
                               help_text='Zkratka zákazníka, např. pro automatické číslování beden a kamionů a pro programové použití.'
                               ' Zkratka po vytvoření nemůže být změněna.')
    adresa = models.CharField(max_length=100, blank=True, null=True, verbose_name='Adresa')
    mesto = models.CharField(max_length=50, blank=True, null=True, verbose_name='Město')
    psc = models.CharField(max_length=10, blank=True, null=True, verbose_name='PSČ')
    stat = models.CharField(max_length=50, blank=True, null=True, verbose_name='Stát')
    zkratka_statu = models.CharField(max_length=3, blank=True, null=True, verbose_name='Zkratka státu')
    kontaktni_osoba = models.CharField(max_length=50, blank=True, null=True, verbose_name='Kontaktní osoba')
    telefon = models.CharField(max_length=50, blank=True, null=True, verbose_name='Telefon')
    email = models.EmailField(max_length=100, blank=True, null=True, verbose_name='E-mail')
    proforma_po_bednach = models.BooleanField(default=False, verbose_name='Proforma po bednách',
                                              help_text='Zákazník požaduje vystavení faktury po jednotlivých bednách.')
    vse_tryskat = models.BooleanField(default=False, verbose_name='Vše tryskat',
                                        help_text='Zákazník požaduje všechny bedny tryskat')
    pouze_komplet = models.BooleanField(default=False, verbose_name='Pouze komplet',
                                        help_text='Zákazník může expedovat pouze kompletní zakázky, které mají všechny bedny ve stavu K_EXPEDICI.')
    fakturovat_rovnani = models.BooleanField(default=False, verbose_name='Fakturovat rovnání',
                                             help_text='Výchozí volba nových beden. Pozdější změna nepřepíše existující bedny.')
    fakturovat_tryskani = models.BooleanField(default=False, verbose_name='Fakturovat tryskání',
                                              help_text='Výchozí volba nových beden. Pozdější změna nepřepíše existující bedny.')
    fakturovat_zinkovani = models.BooleanField(
        default=False, verbose_name='Fakturovat zinkování',
        help_text='Výchozí volba nových beden. Evidenční údaj; cena zinkování zatím není zavedena.',
    )
    pocet_vrutu_pro_kontrolu_prohybu = models.PositiveSmallIntegerField(
        verbose_name='Celkový počet vrutů odebraných pro kontrolu prohybu',
        help_text='Celkový počet vrutů odebraných z každé bedny. Minimum hodnot zapisovaných do KKK se nastavuje samostatně.',
        validators=[MinValueValidator(1)], blank=True, null=True,
    )
    max_krivych_vrutu = models.PositiveSmallIntegerField(
        verbose_name='Maximální počet křivých vrutů při kontrole prohybu',
        help_text='Nejvyšší povolený počet křivých vrutů z kontrolovaného vzorku.',
        blank=True, null=True,
    )
    min_hodnot_mechanicke = models.PositiveSmallIntegerField(
        verbose_name='Minimum hodnot mechanických zkoušek',
        help_text='Minimální počet zapsaných hodnot pro každou zkoušku zvlášť: ohyb a krut. Prázdné pole znamená neuvedené minimum.',
        validators=[MinValueValidator(1)], blank=True, null=True,
    )
    min_hodnot_prohyb = models.PositiveSmallIntegerField(
        verbose_name='Minimum hodnot prohybu',
        help_text='Minimální počet zapsaných hodnot pro každou prováděnou fázi kontroly prohybu. Liší se od celkového počtu odebraných vrutů. Prázdné pole znamená neuvedené minimum.',
        validators=[MinValueValidator(1)], blank=True, null=True,
    )
    min_hodnot_tvrdost = models.PositiveSmallIntegerField(
        verbose_name='Minimum hodnot tvrdosti',
        help_text='Minimální počet zapsaných hodnot zvlášť pro povrch a jádro u beden určených k měření tvrdosti. Prázdné pole znamená neuvedené minimum.',
        validators=[MinValueValidator(1)], blank=True, null=True,
    )
    doba_prohyb = models.DurationField(
        verbose_name='Doba zkoušky prohybu', blank=True, null=True,
        validators=[MinValueValidator(timedelta(seconds=1))],
        help_text='Čas pro všechny vzorky z jedné bedny. Formát mm:ss, např. 02:30. Prázdné pole znamená nenastaveno.',
    )
    doba_krut = models.DurationField(
        verbose_name='Doba zkoušky krutu', blank=True, null=True,
        validators=[MinValueValidator(timedelta(seconds=1))],
        help_text='Čas pro všechny vzorky z jedné bedny. Formát mm:ss, např. 02:30. Prázdné pole znamená nenastaveno.',
    )
    doba_ohyb = models.DurationField(
        verbose_name='Doba zkoušky ohybu', blank=True, null=True,
        validators=[MinValueValidator(timedelta(seconds=1))],
        help_text='Čas pro všechny vzorky z jedné bedny. Formát mm:ss, např. 02:30. Prázdné pole znamená nenastaveno.',
    )
    doba_tvrdost_jadra = models.DurationField(
        verbose_name='Doba měření tvrdosti jádra', blank=True, null=True,
        validators=[MinValueValidator(timedelta(seconds=1))],
        help_text='Čas jednoho měření na jednom vrutu. Formát mm:ss, např. 00:30. Prázdné pole znamená nenastaveno.',
    )
    doba_tvrdost_povrchu = models.DurationField(
        verbose_name='Doba měření tvrdosti povrchu', blank=True, null=True,
        validators=[MinValueValidator(timedelta(seconds=1))],
        help_text='Čas jednoho měření na jednom vrutu. Formát mm:ss, např. 00:30. Prázdné pole znamená nenastaveno.',
    )
    doba_vrstva = models.DurationField(
        verbose_name='Doba měření vrstvy', blank=True, null=True,
        validators=[MinValueValidator(timedelta(seconds=1))],
        help_text='Čas jednoho měření na jednom vrutu. Formát mm:ss, např. 00:30. Prázdné pole znamená nenastaveno.',
    )
    nazev_protokolu = models.TextField(
        verbose_name='Název protokolu', blank=True, default='',
        help_text='Označení v záhlaví vyplněné KKK. Více označení zadejte na samostatné řádky. Při nevyplnění se použije HPM - F XXX.',
    )
    vyplnene_kkk_po_zakazkach = models.BooleanField(
        default=False, verbose_name='Vyplněné KKK po zakázkách',
        help_text='Tisk z kamionu výdej stáhne ZIP se samostatným PDF pro každou zakázku. Název PDF obsahuje Artikl / Zakázka.',
    )
    ciselna_rada = models.PositiveIntegerField(verbose_name='Číselná řada', default=100000, unique=True,
                                               help_text='Číselná řada pro automatické číslování beden - např. 100000, 200000, 300000 atd.')
    history = HistoricalRecords()

    class Meta:
        verbose_name = 'Zákazník'
        verbose_name_plural = 'zákazníci'
        ordering = ['nazev']
        constraints = [
            models.CheckConstraint(
                condition=Q(**{f'{field}__isnull': True}) | Q(**{f'{field}__gte': 1}),
                name=f'{field}_gte_1',
            )
            for field in ('min_hodnot_mechanicke', 'min_hodnot_prohyb', 'min_hodnot_tvrdost')
        ] + [
            models.CheckConstraint(
                condition=Q(**{f'{field}__isnull': True}) | Q(**{f'{field}__gte': timedelta(seconds=1)}),
                name=f'zakaznik_{field}_gte_1s',
            )
            for field in DOBA_ZKOUSKY_FIELDS
        ]

    def __str__(self):
        return self.zkraceny_nazev
    

class Odberatel(models.Model):
    """
    Model pro odběratele, který je spojen s kamionem výdej.
    Může se nastavit i jako položka pro zakázku, pokud je předem určeno,
    ke kterému odběrateli musí zakázka odejít.
    """
    nazev = models.CharField(max_length=100, verbose_name='Název odběratele')
    zkraceny_nazev = models.CharField(max_length=15, verbose_name='Zkrácený název', unique=True,
                                       help_text='Zkrácený název odběratele.')
    zkratka = models.CharField(max_length=3, verbose_name='Zkratka', unique=True,
                               help_text='Zkratka odběratele, např. pro programové použití.'
                               ' Zkratka po vytvoření nemůže být změněna.')
    adresa = models.CharField(max_length=100, blank=True, null=True, verbose_name='Adresa')
    mesto = models.CharField(max_length=50, blank=True, null=True, verbose_name='Město')
    psc = models.CharField(max_length=10, blank=True, null=True, verbose_name='PSČ')
    stat = models.CharField(max_length=50, blank=True, null=True, verbose_name='Stát')
    zkratka_statu = models.CharField(max_length=3, blank=True, null=True, verbose_name='Zkratka státu')
    kontaktni_osoba = models.CharField(max_length=50, blank=True, null=True, verbose_name='Kontaktní osoba')
    telefon = models.CharField(max_length=50, blank=True, null=True, verbose_name='Telefon')
    email = models.EmailField(max_length=100, blank=True, null=True, verbose_name='E-mail')
    nabizet_pro_zinkovani = models.BooleanField(
        default=False, verbose_name='Nabízet pro naše zinkování',
        help_text='Nabídne odběratele při odesílání zakázky do zinkovny, které zajišťujeme my.',
    )
    history = HistoricalRecords()

    class Meta:
        verbose_name = 'Odběratel'
        verbose_name_plural = 'odběratelé'
        ordering = ['nazev']

    def __str__(self):
        return  f"{self.zkraceny_nazev} ({self.adresa}, {self.zkratka_statu}-{self.psc} {self.mesto})"


class Kamion(models.Model):
    zakaznik = models.ForeignKey(Zakaznik, on_delete=models.PROTECT, related_name='kamiony', verbose_name='Zákazník')
    odberatel = models.ForeignKey(Odberatel, on_delete=models.SET_NULL, related_name='kamiony', verbose_name='Odběratel', blank=True, null=True)
    datum = models.DateField(verbose_name='Datum')
    cislo_dl = models.CharField(max_length=50, verbose_name='Číslo DL', blank=True, null=True)
    prijem_vydej = models.CharField(choices=KamionChoice.choices, max_length=1, verbose_name='Přijem/Výdej', default=KamionChoice.PRIJEM)
    poradove_cislo = models.PositiveIntegerField(verbose_name='Pořadové číslo', blank=True, null=True)
    poznamka = models.TextField(verbose_name='Poznámka do DL', blank=True, null=True)
    text_upozorneni = models.CharField(max_length=100, verbose_name='Text upozornění na DL', blank=True, null=True,
                                        help_text='Text upozornění pro bedny, které se nefakturují. Je stejně podbarven jako tyto bedny v dodacím listu.')
    prepsani_hmotnosti_brutto = models.DecimalField(max_digits=8, decimal_places=1, verbose_name='Přepsání hmotnosti brutto', blank=True, null=True,
                                                    help_text='Pokud je vyplněno, použije se tato hmotnost brutto na dodacím listu místo vypočtené hodnoty.')
    history = HistoricalRecords()

    class Meta:
        verbose_name = 'Kamión'
        verbose_name_plural = 'kamióny'
        ordering = ['-id']
        constraints = [
            models.UniqueConstraint(
                F('zakaznik'),
                F('prijem_vydej'),
                ExtractYear('datum'),
                F('poradove_cislo'),
                name='uniq_kamion_poradove_per_year',
            ),
        ]

    def __str__(self):
        """
        Vrací řetězec reprezentující kamion. Datum je upraveno do formátu YY-MM.
        """
        return f'{self.poradove_cislo}.{self.prijem_vydej} {self.zakaznik.zkratka} {self.datum.strftime("%Y")}'

    @property
    def celkova_hmotnost_netto(self):
        """
        Vrací celkovou hmotnost netto všech beden spojených s tímto kamionem.
        """
        # Pokud je kamion pro výdej, vrací hmotnost beden spojených s výdejem.
        if self.prijem_vydej == KamionChoice.VYDEJ:
            return Bedna.objects.filter(
                zakazka__kamion_vydej=self
            ).aggregate(suma=Sum('hmotnost'))['suma'] or Decimal('0.0')
        # Pokud je kamion pro příjem, vrací hmotnost beden spojených s příjmem.
        elif self.prijem_vydej == KamionChoice.PRIJEM:
            return Bedna.objects.filter(
                zakazka__kamion_prijem=self
            ).aggregate(suma=Sum('hmotnost'))['suma'] or Decimal('0.0')
        else:
            raise ValidationError(_("Neplatný typ kamionu. Musí být buď 'Přijem' nebo 'Výdej'."))
        
    @property
    def celkova_hmotnost_fakturovanych_netto(self):
        """
        Vrací celkovou hmotnost netto všech beden spojených s tímto kamionem,
        které jsou označeny jako fakturovat == True.
        """
        # Pokud je kamion pro výdej, vrací hmotnost beden spojených s výdejem.
        if self.prijem_vydej == KamionChoice.VYDEJ:
            return Bedna.objects.filter(
                zakazka__kamion_vydej=self,
                fakturovat=True
            ).aggregate(suma=Sum('hmotnost'))['suma'] or Decimal('0.0')
        # Pokud je kamion pro příjem, vrací hmotnost beden spojených s příjmem.
        elif self.prijem_vydej == KamionChoice.PRIJEM:
            return Bedna.objects.filter(
                zakazka__kamion_prijem=self,
                fakturovat=True
            ).aggregate(suma=Sum('hmotnost'))['suma'] or Decimal('0.0')
        else:
            raise ValidationError(_("Neplatný typ kamionu. Musí být buď 'Přijem' nebo 'Výdej'."))

    @property
    def hmotnost_fakturovaneho_kaleni(self):
        """Hmotnost beden účtovaných za kalení, bez vlivu ostatních operací."""
        return self._bedny_fakturovane_operace('kaleni').aggregate(
            suma=Sum('hmotnost'),
        )['suma'] or Decimal('0.0')

    @property
    def pocet_beden_fakturovaneho_kaleni(self):
        """Počet beden zahrnutých do fakturace kalení tohoto kamionu."""
        return self._bedny_fakturovane_operace('kaleni').count()

    def _bedny_fakturovane_operace(self, operation):
        """Stejné podmínky zahrnutí jako při výpočtu částky dané operace."""
        if self.prijem_vydej not in (KamionChoice.PRIJEM, KamionChoice.VYDEJ):
            raise ValidationError('Neplatný typ kamionu.')
        relation = 'zakazka__kamion_vydej' if self.prijem_vydej == KamionChoice.VYDEJ else 'zakazka__kamion_prijem'
        return Bedna.objects.filter(**{relation: self}, **operation_conditions(operation))

    def _cena_operace_za_kamion_vydej(self, operation):
        """Součet částek řádků zakázek ve způsobu fakturace zákazníka výdeje.

        Po bednách zahrnují částky zakázek součet zaokrouhlených beden;
        po zakázkách součin hmotnosti a sazby zaokrouhlený za každou zakázku.
        Celý kamion se znovu neoceňuje souhrnnou hmotností ani průměrnou sazbou.
        """
        if self.prijem_vydej != KamionChoice.VYDEJ:
            return Decimal('0.00')
        return sum(
            (order.get_billing_summary(operation, per_crate=self.zakaznik.proforma_po_bednach).total
             for order in self.zakazky_vydej.select_related('kamion_prijem__zakaznik').prefetch_related('bedny')),
            Decimal('0.00'),
        )

    @property
    def fakturovat_rovnani(self):
        return Bedna.objects.filter(zakazka__kamion_vydej=self, fakturovat=True, fakturovat_rovnani=True).exists()

    @property
    def fakturovat_tryskani(self):
        return Bedna.objects.filter(zakazka__kamion_vydej=self, fakturovat=True, fakturovat_tryskani=True).exists()
    
    @property
    def celkova_hmotnost_brutto(self):
        """
        Vrací celkovou hmotnost brutto všech beden ve všech zakázkách spojených s tímto kamionem.
        """
        # Pokud je kamion pro výdej, vrací hmotnost beden spojených s výdejem.
        if self.prijem_vydej == KamionChoice.VYDEJ:
            celkova_tara = Bedna.objects.filter(
                zakazka__kamion_vydej=self
            ).aggregate(suma=Sum('tara'))['suma'] or Decimal('0.0')
        # Pokud je kamion pro příjem, vrací hmotnost beden spojených s příjmem.
        elif self.prijem_vydej == KamionChoice.PRIJEM:
            celkova_tara = Bedna.objects.filter(
                zakazka__kamion_prijem=self
            ).aggregate(suma=Sum('tara'))['suma'] or Decimal('0.0')
        else:
            raise ValidationError(_("Neplatný typ kamionu. Musí být buď 'Přijem' nebo 'Výdej'."))
        return celkova_tara + self.celkova_hmotnost_netto
    
    @property
    def cena_za_kamion_vydej(self):
        """Účtované kalení výdeje v EUR, součet řádků podle režimu zákazníka."""
        return self._cena_operace_za_kamion_vydej('kaleni')
    
    @property
    def cena_rovnani_za_kamion_vydej(self):
        """Účtované rovnání výdeje v EUR, součet řádků podle režimu zákazníka."""
        return self._cena_operace_za_kamion_vydej('rovnani')

    @property
    def pocet_vyrovnanych_beden(self):
        """Počet vyrovnaných beden výdeje s hlavním i dílčím Fakturovat = Ano."""
        if self.prijem_vydej == KamionChoice.VYDEJ:
            return self._bedny_fakturovane_operace('rovnani').count()
        return 0
    
    @property
    def cena_tryskani_za_kamion_vydej(self):
        """Účtované tryskání výdeje v EUR, součet řádků podle režimu zákazníka."""
        return self._cena_operace_za_kamion_vydej('tryskani')
    
    @property
    def pocet_otryskanych_beden(self):
        """Počet otryskaných beden výdeje s hlavním i dílčím Fakturovat = Ano."""
        if self.prijem_vydej == KamionChoice.VYDEJ:
            return self._bedny_fakturovane_operace('tryskani').count()
        return 0

    @property
    def pocet_beden_skladem(self):
        """
        Vrací celkový počet beden spojených s tímto kamionem, které jsou ve stavu STAV_BEDNY_SKLADEM.
        """
        if self.prijem_vydej == KamionChoice.PRIJEM:
            return Bedna.objects.filter(
                zakazka__kamion_prijem=self,
                stav_bedny__in=STAV_BEDNY_SKLADEM,
            ).count()
        return 0

    @property
    def pocet_beden_expedovano(self):
        """
        Vrací počet beden spojených s tímto kamionem, které jsou ve stavu EXPEDOVANO.
        """
        # Pokud je kamion pro příjem, vrací počet beden ve stavu expedováno.
        if self.prijem_vydej == KamionChoice.PRIJEM:
            return Bedna.objects.filter(
                zakazka__kamion_prijem=self,
                stav_bedny=StavBednyChoice.EXPEDOVANO
            ).count()
        # Pokud je kamion pro výdej, vrací všechny bedny - všechny jsou expedovány.
        if self.prijem_vydej == KamionChoice.VYDEJ:
            return Bedna.objects.filter(
                zakazka__kamion_vydej=self,
            ).count()
        raise ValidationError(_("Neplatný typ kamionu. Musí být buď 'Přijem' nebo 'Výdej'."))
    
    @property
    def pocet_beden_expedovano_fakturovanych(self):
        """
        Vrací počet beden spojených s tímto kamionem, které jsou ve stavu EXPEDOVANO a mají fakturovat=True.
        """
        # Pokud je kamion pro příjem, vrací počet beden ve stavu expedováno.
        if self.prijem_vydej == KamionChoice.PRIJEM:
            return Bedna.objects.filter(
                zakazka__kamion_prijem=self,
                stav_bedny=StavBednyChoice.EXPEDOVANO,
                fakturovat=True
            ).count()
        # Pokud je kamion pro výdej, vrací všechny bedny s fakturovat=True - všechny jsou expedovány.
        if self.prijem_vydej == KamionChoice.VYDEJ:
            return Bedna.objects.filter(
                zakazka__kamion_vydej=self,
                fakturovat=True
            ).count()
        raise ValidationError(_("Neplatný typ kamionu. Musí být buď 'Přijem' nebo 'Výdej'."))
    
    @property
    def obsahuje_bedny_s_priznakem_nefakturovat(self):
        """
        Vrací True, pokud kamion obsahuje alespoň jednu bednu, která má fakturovat=False.
        Jinak vrací False.
        """
        if self.prijem_vydej == KamionChoice.VYDEJ:
            return Bedna.objects.filter(
                zakazka__kamion_vydej=self,
                fakturovat=False
            ).exists()
        elif self.prijem_vydej == KamionChoice.PRIJEM:
            return Bedna.objects.filter(
                zakazka__kamion_prijem=self,
                fakturovat=False
            ).exists()
        else:
            raise ValidationError(_("Neplatný typ kamionu. Musí být buď 'Přijem' nebo 'Výdej'."))

    @property
    def hmotnost_otryskanych_beden(self):
        """Hmotnost otryskaných beden výdeje s hlavním i dílčím Fakturovat = Ano."""
        if self.prijem_vydej == KamionChoice.VYDEJ:
            return self._bedny_fakturovane_operace('tryskani').aggregate(suma=Sum('hmotnost'))['suma'] or Decimal('0.0')
        raise ValidationError(_("Neplatný typ kamionu. Musí být buď 'Přijem' nebo 'Výdej'."))

    @property
    def hmotnost_vyrovnanych_beden(self):
        """Hmotnost vyrovnaných beden výdeje s hlavním i dílčím Fakturovat = Ano."""
        if self.prijem_vydej == KamionChoice.VYDEJ:
            return self._bedny_fakturovane_operace('rovnani').aggregate(suma=Sum('hmotnost'))['suma'] or Decimal('0.0')
        raise ValidationError(_("Neplatný typ kamionu. Musí být buď 'Přijem' nebo 'Výdej'."))  

    def get_admin_url(self):
        """
        Vrací URL pro zobrazení detailu kamionu v administraci.
        """
        return reverse("admin:orders_kamion_change", args=[self.pk])    
    
    def save(self, *args, **kwargs):
        """
        Uloží instanci Kamion.
        - Pokud se jedná o novou instanci (bez PK), před uložením:
          * nastaví `poradove_cislo` na další číslo v řadě pro daného zákazníka, typ kamionu (prijem_vydej) a daný rok.
          * pokud je vytvářený kamion pro výdej, nastaví cislo_dl na požadovaný řetězec.
        """
        is_existing_instance = bool(self.pk)

        if is_existing_instance:
            return super().save(*args, **kwargs)

        max_attempts = 5
        last_error = None

        for attempt in range(max_attempts):
            try:
                with transaction.atomic():
                    zakaznik = Zakaznik.objects.select_for_update().get(pk=self.zakaznik_id)
                    typ_kamionu = self.prijem_vydej
                    rok = self.datum.year

                    posledni_cislo = (
                        self.__class__.objects
                        .filter(zakaznik_id=zakaznik.pk, prijem_vydej=typ_kamionu, datum__year=rok)
                        .aggregate(max_cislo=Max('poradove_cislo'))
                        .get('max_cislo')
                    ) or 0

                    self.poradove_cislo = posledni_cislo + 1

                    if typ_kamionu == KamionChoice.VYDEJ:
                        self.cislo_dl = f"EXP-{int(self.poradove_cislo):03d}-{self.datum.year}-{zakaznik.zkratka}"

                    return super().save(*args, **kwargs)
            except IntegrityError as error:
                last_error = error
                logger.warning(
                    f"Kolize pořadového čísla kamionu při ukládání (pokus {attempt + 1}/{max_attempts}), opakuji.",
                    exc_info=True,
                )
                self.poradove_cislo = None

        raise last_error
    
    # --- Delete guards ---
    def delete(self, using=None, keep_parents=False):
        """
        Zamezí mazání kamionu příjem, pokud má bedny v jiném stavu než NEPRIJATO.
        """
        if self.prijem_vydej == KamionChoice.PRIJEM:
            if Bedna.objects.filter(zakazka__kamion_prijem=self).exclude(stav_bedny=StavBednyChoice.NEPRIJATO).exists():
                raise ProtectedError(
                    "Mazání zablokováno: Kamión příjem obsahuje bedny v jiném stavu než NEPRIJATO.",
                    [self],
                )
        return super().delete(using=using, keep_parents=keep_parents)
    

class Pletivo(models.Model):
    """
    Pletivo použité v předpisech.
    """
    nazev = models.CharField(max_length=1, verbose_name='Název pletiva', choices=AlphabetChoice.choices, unique=True)
    pocet_vrutu = models.PositiveSmallIntegerField(verbose_name='Počet vrutů', validators=[MinValueValidator(1)], blank=True, null=True)
    rozmer_oka = models.PositiveSmallIntegerField(verbose_name='Rozměr oka', validators=[MaxValueValidator(30)], blank=True, null=True)
    tloustka_dratu = models.DecimalField(verbose_name='Tloušťka drátu', max_digits=3, decimal_places=1, blank=True, null=True)
    history = HistoricalRecords()

    class Meta:
        verbose_name = 'Pletivo'
        verbose_name_plural = 'pletiva'
        ordering = ['nazev']

    def __str__(self):
        return self.nazev


class TypZinkovani(models.Model):
    popis = models.CharField(max_length=100, verbose_name='Popis')
    min_tloustka = models.DecimalField(
        max_digits=7, decimal_places=2, validators=[MinValueValidator(Decimal('0'))],
        verbose_name='Minimální tloušťka (µm)',
    )
    poznamka = models.TextField(blank=True, verbose_name='Poznámka')

    class Meta:
        verbose_name = 'Typ zinkování'
        verbose_name_plural = 'typy zinkování'
        ordering = ('popis', 'min_tloustka')
        constraints = [
            models.CheckConstraint(condition=Q(min_tloustka__gte=0), name='typ_zinkovani_nezaporna_tloustka'),
        ]

    def __str__(self):
        return f'{self.popis} · min. {self.min_tloustka:.0f} µm'


class Predpis(models.Model):
    """
    Předpis zákazníka pro tepelné zpracování pro přiřazení skupiny TZ.
    """
    nazev = models.CharField(max_length=50, verbose_name='Název předpisu',)
    skupina = models.PositiveSmallIntegerField(verbose_name='Skupina TZ', blank=True, null=True)
    ohyb = models.CharField(max_length=50, verbose_name='Ohyb', blank=True, null=True)
    krut = models.CharField(max_length=50, verbose_name='Krut', blank=True, null=True)
    povrch = models.CharField(max_length=50, verbose_name='Povrch', blank=True, null=True)
    jadro = models.CharField(max_length=50, verbose_name='Jádro', blank=True, null=True)
    vrstva = models.CharField(max_length=50, verbose_name='Vrstva', blank=True, null=True)
    vrstva_2 = models.CharField(max_length=50, verbose_name='Vrstva 2', blank=True, null=True)
    ohyb_min = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Ohyb min. [°]',
    )
    ohyb_max = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Ohyb max. [°]',
    )
    ohyb_qsmax = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Ohyb max. QS [°]',
    )
    krut_min = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Krut min. [Nm]',
    )
    krut_max = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Krut max. [Nm]',
    )
    krut_qsmax = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Krut max. QS [Nm]',
    )
    povrch_min = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Tvrdost povrchu min. [HV]',
    )
    povrch_max = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Tvrdost povrchu max. [HV]',
    )
    povrch_qsmax = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Tvrdost povrchu max. QS [HV]',
    )
    jadro_min = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Tvrdost jádra min. [HV]',
    )
    jadro_max = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Tvrdost jádra max. [HV]',
    )
    jadro_qsmax = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Tvrdost jádra max. QS [HV]',
    )
    vrstva_min = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Vrstva min. [mm]',
    )
    vrstva_max = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Vrstva max. [mm]',
    )
    vrstva_qsmax = models.DecimalField(
        max_digits=12, decimal_places=4, blank=True, null=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name='Vrstva max. QS [mm]',
    )
    popousteni = models.CharField(max_length=50, verbose_name='Popouštění', blank=True, null=True)
    sarzovani = models.CharField(max_length=50, verbose_name='Šaržování', blank=True, null=True)
    pletivo = models.ForeignKey(Pletivo, on_delete=models.SET_NULL, related_name='predpisy', verbose_name='Pletivo', blank=True, null=True)
    typ_zinkovani = models.ForeignKey(
        TypZinkovani, on_delete=models.PROTECT, related_name='predpisy',
        null=True, blank=True, verbose_name='Typ zinkování',
    )
    popis_povrch = models.CharField(max_length=50, verbose_name='Povrch - popis', blank=True, null=True)
    popis_povrch_2 = models.CharField(max_length=50, verbose_name='Povrch - popis 2', blank=True, null=True)
    popis_jadro = models.CharField(max_length=50, verbose_name='Jádro - popis', blank=True, null=True)
    popis_jadro_2 = models.CharField(max_length=50, verbose_name='Jádro - popis 2', blank=True, null=True)
    popis_vrstva = models.CharField(max_length=50, verbose_name='Vrstva - popis', blank=True, null=True)
    popis_vrstva_2 = models.CharField(max_length=50, verbose_name='Vrstva - popis 2', blank=True, null=True)
    popis_ohyb = models.CharField(max_length=50, verbose_name='Ohyb - popis', blank=True, null=True)
    popis_ohyb_2 = models.CharField(max_length=50, verbose_name='Ohyb - popis 2', blank=True, null=True)
    popis_krut = models.CharField(max_length=50, verbose_name='Krut - popis', blank=True, null=True)
    popis_krut_2 = models.CharField(max_length=50, verbose_name='Krut - popis 2', blank=True, null=True)
    poznamka = models.CharField(max_length=50, verbose_name='Poznámka', blank=True, null=True)
    aktivni = models.BooleanField(default=True, verbose_name='Aktivní',
                                   help_text='Zda je předpis aktivní a může být přiřazen k zakázce.')
    zakaznik = models.ForeignKey(Zakaznik, on_delete=models.CASCADE, related_name='predpisy', verbose_name='Zákazník')
    history = HistoricalRecords()

    class Meta:
        verbose_name = 'Předpis'
        verbose_name_plural = 'předpisy'
        ordering = ['-zakaznik__zkratka', 'nazev']

    def __str__(self):
        aktivni_text = 'A' if self.aktivni else 'N'
        return f'{self.nazev} ({self.zakaznik.zkratka}) - {aktivni_text}'
    
    def get_admin_url(self):
        """
        Vrací URL pro zobrazení detailu předpisu v administraci.
        """
        return reverse("admin:orders_predpis_change", args=[self.pk])    

    def clean(self):
        super().clean()
        errors = {}
        for kind in ('ohyb', 'krut', 'povrch', 'jadro', 'vrstva'):
            minimum = getattr(self, f'{kind}_min')
            maximum = getattr(self, f'{kind}_max')
            qsmax = getattr(self, f'{kind}_qsmax')
            if all(isinstance(value, Decimal) and value.is_finite() for value in (minimum, maximum)) and minimum > maximum:
                errors[f'{kind}_max'] = 'Maximum nesmí být menší než minimum.'
            if all(isinstance(value, Decimal) and value.is_finite() for value in (maximum, qsmax)) and qsmax < maximum:
                errors[f'{kind}_qsmax'] = 'Maximum QS nesmí být menší než standardní maximum.'
        if errors:
            raise ValidationError(errors)
        

class TypHlavy(models.Model):
    """
    Model pro typ hlavy.
    Umožňuje definovat různé typy hlav, které mohou být použity v zakázkách.
    """
    nazev = models.CharField(max_length=10, verbose_name='Typ hlavy', unique=True)
    popis = models.CharField(max_length=50, blank=True, null=True, verbose_name='Popis')
    history = HistoricalRecords()

    class Meta:
        verbose_name = 'Typ hlavy'
        verbose_name_plural = 'typy hlav'
        ordering = ['nazev']

    def __str__(self):
        return self.nazev    
    
    def get_admin_url(self):
        """
        Vrací URL pro zobrazení detailu typu hlavy v administraci.
        """
        return reverse("admin:orders_typhlavy_change", args=[self.pk])  


def _zkratit_popis_zakazky(popis):
    match = re.match(r"^(.*?)(\s+\d+.*)?$", popis)
    return match.group(1).strip() if match else popis


class Zakazka(models.Model):
    kamion_prijem = models.ForeignKey(Kamion, on_delete=models.CASCADE, related_name='zakazky_prijem', verbose_name='Kamión příjem')
    kamion_vydej = models.ForeignKey(Kamion, on_delete=models.PROTECT, related_name='zakazky_vydej', verbose_name='Kamión výdej', null=True, blank=True)
    puvodni_zakazka = models.ForeignKey('self', on_delete=models.SET_NULL, related_name='oddelene_zakazky', verbose_name='Původní zakázka', null=True, blank=True, help_text='Odkaz na původní zakázku, ze které byla tato oddělena při expedici.')
    artikl = models.CharField(max_length=50, verbose_name='Artikl / Zakázka')
    prumer = models.DecimalField(max_digits=4, decimal_places=1, verbose_name='Průměr')
    delka = models.DecimalField(max_digits=6, decimal_places=1, verbose_name='Délka')
    predpis = models.ForeignKey(Predpis, on_delete=models.PROTECT, related_name='zakazky', verbose_name='Předpis / Výkres')
    typ_hlavy = models.ForeignKey(TypHlavy, on_delete=models.PROTECT, related_name='zakazky', verbose_name='Typ hlavy')
    celozavit = models.BooleanField(default=False, verbose_name='VG')
    popis = models.CharField(max_length=100, verbose_name='Popis')
    vrstva = models.CharField(max_length=20, null=True, blank=True, verbose_name='Beschichtung')
    povrch = models.CharField(max_length=20, null=True, blank=True, verbose_name='Oberfläche')
    prubeh = models.CharField(max_length=20, null=True, blank=True, verbose_name='Vorgang+')
    priorita = models.CharField(choices=PrioritaChoice.choices, max_length=5, default=PrioritaChoice.NIZKA, verbose_name='Priorita')
    odberatel = models.ForeignKey(Odberatel, on_delete=models.SET_NULL, related_name='zakazky', verbose_name='Odběratel', blank=True, null=True)
    expedovano = models.BooleanField(default=False, verbose_name='Expedováno')
    tvrdost_povrchu = models.CharField(max_length=50, blank=True, null=True, verbose_name='Tvrdost povrchu')
    tvrdost_jadra = models.CharField(max_length=50, blank=True, null=True, verbose_name='Tvrdost jádra')
    ohyb = models.CharField(max_length=50, blank=True, null=True, verbose_name='Ohyb')
    krut = models.CharField(max_length=50, blank=True, null=True, verbose_name='Krut')
    hazeni = models.CharField(max_length=50, blank=True, null=True, verbose_name='Házení')
    history = HistoricalRecords()

    class Meta:
        verbose_name = 'Zakázka'
        verbose_name_plural = 'zakázky'
        ordering = ['id']
        permissions = (
            ('change_expedovana_zakazka', 'Může upravovat expedované zakázky'),
            ('change_mereni_zakazky', 'Může upravovat měření v zakázce'),
        )

    def __str__(self):
        return f'{self.artikl}-{self.kamion_prijem.datum.strftime("%d.%m.%y")}-{self.kamion_prijem.poradove_cislo}. {self.kamion_prijem.zakaznik.zkratka}'

    @property
    def celkova_hmotnost(self):
        return self.bedny.aggregate(suma=Sum('hmotnost'))['suma'] or 0
    
    @property
    def celkova_hmotnost_fakturovanych(self):
        return self.bedny.filter(fakturovat=True).aggregate(suma=Sum('hmotnost'))['suma'] or 0

    @property
    def hmotnost_fakturovaneho_kaleni(self):
        """Hmotnost týchž beden, které vstupují do účtované částky kalení."""
        return self.bedny.filter(**operation_conditions('kaleni')).aggregate(suma=Sum('hmotnost'))['suma'] or Decimal('0.0')

    @property
    def pocet_beden_fakturovaneho_kaleni(self):
        """Počet beden zahrnutých do fakturace kalení této zakázky."""
        return self.bedny.filter(**operation_conditions('kaleni')).count()
    
    @property
    def pocet_beden(self):
        """
        Vrací počet beden spojených s touto zakázkou.
        """
        if not hasattr(self, 'bedny'):
            return 0
        return self.bedny.count()
    
    @property
    def pocet_beden_fakturovanych(self):
        """
        Vrací počet beden spojených s touto zakázkou, které mají fakturovat=True.
        """
        if not hasattr(self, 'bedny'):
            return 0
        return self.bedny.filter(fakturovat=True).count()

    def get_admin_url(self):
        """
        Vrací URL pro zobrazení detailu zakázky v administraci.
        """
        return reverse("admin:orders_zakazka_change", args=[self.pk])
    
    @property
    def zkraceny_popis(self):
        """
        Vrátí vše do prvního výskytu čísla v popisu zakázky.
        """
        return _zkratit_popis_zakazky(self.popis)

    @property
    def cena_za_kg(self):
        """
        Ceníková cena kalení v EUR/kg podle předpisu, zákazníka a délky.

        Přepínače fakturace ani stavy beden sazbu nemění. Délka spadá do
        intervalu od včetně / do vyjma. Chybějící nebo nejednoznačný ceník
        vrací pro zobrazení nulu; vydání proformy pro účtovanou operaci blokuje.
        """
        predpis = self.predpis
        zakaznik = self.kamion_prijem.zakaznik
        delka = self.delka

        # Pokud není předpis nebo zákazník, vrací 0
        if not predpis or not zakaznik:
            return Decimal('0.00')

        try:
            cena = Cena.objects.get(
                predpis=predpis,
                delka_min__lte=delka,
                delka_max__gt=delka,
                zakaznik=zakaznik
            )
        except Cena.DoesNotExist:
            return Decimal('0.00')
        except Cena.MultipleObjectsReturned:
            logger.warning(
                f"Nalezeno více cen pro zakázku {self.pk} "
                f"(predpis={getattr(predpis, 'id', predpis)}, delka={delka}, zakaznik={getattr(zakaznik, 'id', zakaznik)})"
            )
            return Decimal('0.00')

        return cena.cena_za_kg or Decimal('0.00')
           
    def get_billing_summary(self, operation, *, crates=None, per_crate=None):
        """Počet, hmotnost a účtovaná částka jedné operace v režimu zákazníka.

        Po zakázkách se zaokrouhlí až součin hmotnosti a sazby. Po bednách
        se sčítají již zaokrouhlené částky beden. Volitelný výběr crates umožní
        ocenit jen část zakázky; explicitní režim per_crate určuje proforma výdeje.
        """
        if per_crate is None:
            per_crate = self.kamion_prijem.zakaznik.proforma_po_bednach
        return summarize_operation(
            self.bedny.all() if crates is None else crates,
            operation, operation_unit_price(self, operation), per_crate=per_crate,
        )

    @property
    def cena_za_zakazku(self):
        """Účtované kalení zakázky v EUR, zaokrouhlené dle způsobu fakturace."""
        return self.get_billing_summary('kaleni').total

    @property
    def prvni_bedna_v_zakazce(self):
        """
        Vrací první bednu v zakázce podle nejnižšího cisla_bedny.
        Pokud zakázka nemá žádné bedny, vrací None.
        """
        return self.bedny.order_by('cislo_bedny').first()

    @property
    def cena_rovnani_za_kg(self):
        """Ceníková sazba rovnání EUR/kg, nezávislá na stavech a fakturaci beden."""
        predpis = self.predpis
        zakaznik = self.kamion_prijem.zakaznik
        delka = self.delka

        if not predpis or not zakaznik:
            return Decimal('0.00')

        try:
            cena = Cena.objects.get(
                predpis=predpis,
                delka_min__lte=delka,
                delka_max__gt=delka,
                zakaznik=zakaznik
            )
        except Cena.DoesNotExist:
            return Decimal('0.00')
        except Cena.MultipleObjectsReturned:
            logger.warning(
                f"Nalezeno více cen rovnání pro zakázku {self.pk} "
                f"(predpis={getattr(predpis, 'id', predpis)}, delka={delka}, zakaznik={getattr(zakaznik, 'id', zakaznik)})"
            )
            return Decimal('0.00')

        return cena.cena_rovnani_za_kg or Decimal('0.00')    

    @property
    def cena_rovnani_za_zakazku(self):
        """Účtované rovnání zakázky v EUR, pouze zapnuté a vyrovnané bedny."""
        return self.get_billing_summary('rovnani').total

    @property
    def cena_tryskani_za_kg(self):
        """Ceníková sazba tryskání EUR/kg, nezávislá na stavech a fakturaci beden."""
        predpis = self.predpis
        zakaznik = self.kamion_prijem.zakaznik
        delka = self.delka

        if not predpis or not zakaznik:
            return Decimal('0.00')

        try:
            cena = Cena.objects.get(
                predpis=predpis,
                delka_min__lte=delka,
                delka_max__gt=delka,
                zakaznik=zakaznik
            )
        except Cena.DoesNotExist:
            return Decimal('0.00')
        except Cena.MultipleObjectsReturned:
            logger.warning(
                f"Nalezeno více cen tryskání pro zakázku {self.pk} "
                f"(predpis={getattr(predpis, 'id', predpis)}, delka={delka}, zakaznik={getattr(zakaznik, 'id', zakaznik)})"
            )
            return Decimal('0.00')

        return cena.cena_tryskani_za_kg or Decimal('0.00')
            
    @property
    def cena_tryskani_za_zakazku(self):
        """Účtované tryskání zakázky v EUR, pouze zapnuté a otryskané bedny."""
        return self.get_billing_summary('tryskani').total

    cena_za_kg.fget.short_description = 'Ceníková cena kalení za kg'
    cena_rovnani_za_kg.fget.short_description = 'Ceníková cena rovnání za kg'
    cena_tryskani_za_kg.fget.short_description = 'Ceníková cena tryskání za kg'

    @property
    def hmotnost_vyrovnanych_beden(self):
        """Hmotnost vyrovnaných beden zakázky s hlavním i dílčím Fakturovat = Ano."""
        return self.bedny.filter(**operation_conditions('rovnani')).aggregate(suma=Sum('hmotnost'))['suma'] or Decimal('0.0')
    
    @property
    def hmotnost_otryskanych_beden(self):
        """Hmotnost otryskaných beden zakázky s hlavním i dílčím Fakturovat = Ano."""
        return self.bedny.filter(**operation_conditions('tryskani')).aggregate(suma=Sum('hmotnost'))['suma'] or Decimal('0.0')

    @property
    def pocet_vyrovnanych_beden(self):
        """Počet vyrovnaných beden zakázky s hlavním i dílčím Fakturovat = Ano."""
        return self.bedny.filter(**operation_conditions('rovnani')).count()
    
    @property
    def pocet_otryskanych_beden(self):
        """Počet otryskaných beden zakázky s hlavním i dílčím Fakturovat = Ano."""
        return self.bedny.filter(**operation_conditions('tryskani')).count()
    
    @property
    def vyrobni_zakazky_beden(self):
        """
        Vrací seznam výrobních zakázek všech beden v zakázce jako řetězec oddělený čárkami.
        Pokud bedna nemá výrobní zakázku, je v seznamu nahrazeno textem "N/A".
        """
        vyrobni_zakazky = [
            bedna.vyrobni_zakazka if bedna.vyrobni_zakazka else "N/A"
            for bedna in self.bedny.all()
        ]
        return ", ".join(vyrobni_zakazky)

    # --- Delete guards ---
    def delete(self, using=None, keep_parents=False):
        """
        Zamezí mazání zakázky, pokud má bedny v jiném stavu než NEPRIJATO.
        """        
        if Bedna.objects.filter(zakazka=self).exclude(stav_bedny=StavBednyChoice.NEPRIJATO).exists():
            raise ProtectedError(
                "Mazání zablokováno: Zakázka obsahuje bedny v jiném stavu než NEPRIJATO.",
                [self],
            )
        return super().delete(using=using, keep_parents=keep_parents)
    

class CenaZinkovani(models.Model):
    """Aktuální nákupní sazba v EUR za kg netto pro jedno délkové pásmo."""

    typ_zinkovani = models.ForeignKey(TypZinkovani, on_delete=models.CASCADE, related_name='ceny', verbose_name='Typ zinkování')
    zinkovna = models.ForeignKey(
        Odberatel, on_delete=models.PROTECT, related_name='ceny_zinkovani',
        verbose_name='Zinkovna',
    )
    delka_min = models.DecimalField(
        max_digits=6, decimal_places=1, validators=[MinValueValidator(Decimal('0'))],
        verbose_name='Délka od (mm, včetně)',
    )
    delka_max = models.DecimalField(
        max_digits=6, decimal_places=1, blank=True, null=True, verbose_name='Délka do (mm, vyjma)',
        help_text='Prázdné pole označuje pásmo bez horní hranice.',
    )
    cena_za_kg = models.DecimalField(
        max_digits=10, decimal_places=4, validators=[MinValueValidator(Decimal('0'))],
        verbose_name='Sazba (EUR/kg netto)',
    )
    history = HistoricalRecords(
        verbose_name='Historický záznam nákupní ceny zinkování',
        verbose_name_plural='historie nákupních cen zinkování',
    )

    class Meta:
        verbose_name = 'Nákupní cena zinkování'
        verbose_name_plural = 'nákupní ceny zinkování'
        ordering = ('zinkovna__nazev', 'delka_min')
        constraints = [
            models.CheckConstraint(
                condition=Q(delka_min__gte=0) & (Q(delka_max__isnull=True) | Q(delka_max__gt=F('delka_min'))),
                name='cena_zinkovani_platne_pasmo',
            ),
            models.CheckConstraint(condition=Q(cena_za_kg__gte=0), name='cena_zinkovani_nezaporna_sazba'),
        ]

    def __str__(self):
        return f'{self.typ_zinkovani.popis} · {self.zinkovna.zkratka} · od {self.delka_min} mm'

    def clean(self):
        super().clean()
        hranice = (self.delka_min, self.delka_max)
        if all(isinstance(hodnota, Decimal) and hodnota.is_finite() for hodnota in hranice) and self.delka_max <= self.delka_min:
            raise ValidationError({'delka_max': 'Horní hranice musí být větší než dolní hranice.'})


class Cena(models.Model):
    """Aktuální ceníkové sazby EUR/kg pro zákazníka, předpisy a interval délek.

    Interval délky je od včetně / do vyjma. Sazba neurčuje povinnost účtovat;
    tu určují uložené přepínače a technologické stavy konkrétní bedny.
    """
    popis = models.CharField(max_length=50, verbose_name='Popis ceny')
    zakaznik = models.ForeignKey(Zakaznik, on_delete=models.CASCADE, related_name='ceny', verbose_name='Zákazník')
    predpis = models.ManyToManyField(Predpis, related_name='ceny', verbose_name='Předpisy', blank=True,
                                        help_text='Předpisy, ke kterým se cena vztahuje. Může být více předpisů pro daný průměr a cenu.')
    delka_min = models.DecimalField(max_digits=6, decimal_places=1, verbose_name='Délka od (včetně)')
    delka_max = models.DecimalField(max_digits=6, decimal_places=1, verbose_name='Délka do (vyjma)')
    cena_za_kg = models.DecimalField(max_digits=10, decimal_places=2, verbose_name='Cena kalení (EUR/kg)')
    cena_rovnani_za_kg = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name='Cena rovnání (EUR/kg)')
    cena_tryskani_za_kg = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name='Cena tryskání (EUR/kg)')
    history = HistoricalRecords()

    class Meta:
        verbose_name = 'Cena'
        verbose_name_plural = 'ceny'
        ordering = ['popis', 'delka_min']

    def __str__(self):
        return f'{self.zakaznik.zkratka} {self.popis}x{int(self.delka_min)}-{int(self.delka_max)}'    


class Pozice(models.Model):
    kod = models.CharField(max_length=1, choices=AlphabetChoice.choices, verbose_name='Kód pozice', unique=True)
    kapacita = models.PositiveIntegerField(verbose_name='Kapacita', default=15)
    poznamka_k_pozici = models.TextField(blank=True, null=True, verbose_name='Poznámka k pozici')

    class Meta:
        verbose_name = 'Pozice'
        verbose_name_plural = 'pozice'
        ordering = ['kod']

    def __str__(self):
        return f'{self.kod}'

    def get_admin_url(self):
        return reverse('admin:orders_pozice_change', args=[self.pk])

    @property
    def pocet_beden(self):
        return self.bedny.count()
    
    @property
    def vyuziti_procent(self):
        if self.kapacita == 0:
            return 0
        return round((self.pocet_beden / self.kapacita) * 100, 1)


class PoziceZakazkaOrder(models.Model):
    """
    Ukládá preferované umístění a pořadí zakázky v rámci konkrétní pozice
    pro potřeby řazení v dashboardu "Bedny k navezení" a tisku.

    Unikátní pro dvojici (pozice, zakazka).
    """
    pozice = models.ForeignKey('Pozice', on_delete=models.CASCADE, related_name='zakazky_poradi')
    zakazka = models.ForeignKey('Zakazka', on_delete=models.CASCADE, related_name='pozice_poradi')
    poradi = models.PositiveIntegerField(default=1, verbose_name='Pořadí v pozici')
    poznamka_k_navezeni = models.CharField(max_length=50, blank=True, null=True, verbose_name='Poznámka k navezení')
    nasledne = models.BooleanField(default=False, verbose_name='Následně?')

    class Meta:
        verbose_name = 'Pořadí zakázky v pozici'
        verbose_name_plural = 'Pořadí zakázek v pozici'
        constraints = [
            models.UniqueConstraint(fields=['pozice', 'zakazka'], name='uniq_pozice_zakazka'),
            models.UniqueConstraint(fields=['pozice', 'poradi'], name='uniq_pozice_poradi'),
        ]
        ordering = ['pozice__kod', 'poradi', 'zakazka_id']

    def __str__(self):
        return f"{self.pozice.kod if self.pozice_id else '?'} – {self.zakazka_id}: #{self.poradi}"


hmotnost_validator = MinValueValidator(Decimal('0.0'), message='Hmotnost a tára musí být kladné číslo.')

class Bedna(models.Model):
    NESHODA_EXPEDICE_MESSAGE = _(
        "Bednu nelze uložit ve stavu K expedici nebo Expedováno, "
        "pokud má ve výstupní kontrole uvolnění Neshoda."
    )
    NEPOTVRZENA_KONTROLA_EXPEDICE_MESSAGE = _(
        "Před označením K expedici nebo expedicí uložte výstupní kontrolu "
        "po změně měření."
    )

    zakazka = models.ForeignKey(Zakazka, on_delete=models.CASCADE, related_name='bedny', verbose_name='Zakázka')
    pozice = models.ForeignKey(Pozice, on_delete=models.SET_NULL, null=True, blank=True, related_name='bedny', verbose_name='Pozice')
    cislo_bedny = models.PositiveIntegerField(blank=True, verbose_name='Číslo bedny', unique=True,)
    hmotnost = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True, verbose_name='Netto kg', validators=[hmotnost_validator],)
    tara = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True, verbose_name='Tára kg', validators=[hmotnost_validator],)
    material = models.CharField(max_length=20, null=True, blank=True, verbose_name='Materiál')
    sarze = models.CharField(max_length=20, null=True, blank=True, verbose_name='Šarže mat. / Charge')
    behalter_nr = models.CharField(max_length=20, null=True, blank=True, verbose_name='Č. b. zák.')
    dodatecne_info = models.CharField(max_length=100, null=True, blank=True, verbose_name='Sonder / Zusatzinfo')
    dodavatel_materialu = models.CharField(max_length=10, null=True, blank=True, verbose_name='Lief.')
    vyrobni_zakazka = models.CharField(max_length=20, null=True, blank=True, verbose_name='FA / Bestell-Nr.')
    fauf = models.PositiveIntegerField(blank=True, null=True, verbose_name='FAUF')
    tryskat = models.CharField(choices=TryskaniChoice.choices, max_length=5, default=TryskaniChoice.NEZADANO, verbose_name='Tryskání')
    rovnat = models.CharField(choices=RovnaniChoice.choices, max_length=5, default=RovnaniChoice.NEZADANO, verbose_name='Rovnání')
    # zatím default pro zinkovat je NEZINKOVAT, protože většina beden se nezinkuje, po rozjetí externího zinkování změnit na NEZADANO
    zinkovat = models.CharField(choices=ZinkovaniChoice.choices, max_length=5, default=ZinkovaniChoice.NEZINKOVAT, verbose_name='Zinkování')
    stav_bedny = models.CharField(choices=StavBednyChoice.choices, max_length=2, default=StavBednyChoice.NEPRIJATO, verbose_name='Stav bedny')
    mnozstvi = models.PositiveIntegerField(null=True, blank=True, verbose_name='Množ. ks')
    poznamka = models.CharField(max_length=100, null=True, blank=True, verbose_name='Poznámka HPM')
    odfosfatovat = models.BooleanField(default=False, verbose_name='Odfos.?')
    pozastaveno = models.BooleanField(default=False, verbose_name='Pozastaveno?',
                                       help_text='Pokud je bedna pozastavena, nelze s ní pracovat, dokud ji odpovědná osoba neuvolní.')
    fakturovat = models.BooleanField(default=True, verbose_name='Fakturovat?',
                                     help_text='Pokud není bedna určena k fakturaci, nebude zahrnuta do proforma faktury pro zákazníka.')
    atypicky_prubeh = models.BooleanField(
        default=False, verbose_name='Atypický průběh',
        help_text='Pro reklamace a samostatné operace. Měření nejsou povinná; zadané výsledky se nadále vyhodnocují.',
    )
    fakturovat_kaleni = models.BooleanField(default=True, verbose_name='Fakturovat kalení')
    fakturovat_rovnani = models.BooleanField(default=None, verbose_name='Fakturovat rovnání')
    fakturovat_tryskani = models.BooleanField(default=None, verbose_name='Fakturovat tryskání')
    fakturovat_zinkovani = models.BooleanField(
        default=None, verbose_name='Fakturovat zinkování',
        help_text='Evidenční údaj; samostatný výpočet ceny zinkování zatím není zaveden.',
    )
    obsah_ca = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal('0')), MaxValueValidator(Decimal('100'))],
        verbose_name='Ca [%]',
    )
    obsah_p = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal('0')), MaxValueValidator(Decimal('100'))],
        verbose_name='P [%]',
    )
    obsah_zn = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal('0')), MaxValueValidator(Decimal('100'))],
        verbose_name='Zn [%]',
    )
    history = HistoricalRecords(
        excluded_fields=['obsah_ca', 'obsah_p', 'obsah_zn'],
        verbose_name='Historie Beden',
        verbose_name_plural='Historie Beden',
    )

    class Meta:
        verbose_name = 'Bedna'
        verbose_name_plural = 'bedny'
        ordering = ['id']
        permissions = (
            ('change_expedovana_bedna', 'Může upravovat expedované bedny'),
            ('change_pozastavena_bedna', 'Může upravovat a uvolnit pozastavené bedny'),
            ('change_neprijata_bedna', 'Může upravovat bedny ve stavu NEPŘIJATO'),
            ('change_poznamka_neprijata_bedna', 'Může upravovat poznámku u bedny ve stavu NEPŘIJATO'),
            ('mark_bedna_navezeno', 'Může označit bednu jako navezenou a vrátit ji zpět na příjem'),
            ('mark_bedna_zakaleno', 'Může označit bednu jako zakalenou přímo z příjmu (např. při reklamaci)'),
            ('scan_mark_bedna_zakaleno', 'Může označit bednu jako zakalenou přes skenování'),
            ('mark_bedna_zkontrolovano', 'Může označit bednu jako zkontrolovanou přes skenování'),
            ('mark_bedna_atypicky_prubeh', 'Může převést bednu na atypický průběh'),
            ('change_bedna_atypicky_prubeh', 'Může ručně změnit příznak Atypický průběh bedny'),
            ('filter_chemistry_bedna', 'Filtr chemie a export chemických údajů beden'),
        )
        constraints = [models.CheckConstraint(
            name="bedna_valid_when_not_neprijato",
            check= Q(stav_bedny=StavBednyChoice.NEPRIJATO) | ( Q(hmotnost__isnull=False, tara__isnull=False, mnozstvi__isnull=False) & Q(hmotnost__gt=0, tara__gt=0, mnozstvi__gt=0) ),
            ),
        ]

    def __str__(self):
        try:
            return f'{self.cislo_bedny} ({self.zakazka.kamion_prijem.zakaznik.zkratka}-{self.zakazka.artikl}-{self.zakazka.prumer}x{self.zakazka.delka})'
        except ObjectDoesNotExist:
            return f'{self.cislo_bedny} (bez zakazky)'
    
    def get_admin_url(self):
        """
        Vrací URL pro zobrazení detailu bedny v administraci.
        """
        return reverse("admin:orders_bedna_change", args=[self.pk])
    
    @property
    def poradi_bedny(self):
        """
        Vrací pořadí bedny v rámci zakázky - dle čísla bedny z celkového počtu beden v zakázce.
        """
        cisla_beden = self.zakazka.bedny.values_list('cislo_bedny', flat=True).order_by('cislo_bedny')
        if len(cisla_beden) == 0:
            return 0
        for i, cislo in enumerate(cisla_beden, start=1):
            if cislo == self.cislo_bedny:
                return i 
            
        return 0  # pokud není nalezeno, vrací 0
    
    @property
    def hmotnost_brutto(self):
        """
        Vrací hmotnost brutto bedny (hmotnost + tára).
        Pokud není hmotnost nebo tára zadána, vrací 0.
        """
        if self.hmotnost is not None and self.hmotnost > 0 and self.tara is not None and self.tara > 0:
            return self.hmotnost + self.tara
        return 0

    @property
    def fake_skupina_TZ(self):
        """
        Vrací falešnou skupinu TZ, standardně vrací skupinu TZ zakázky, pokud je ale skupina
        TZ == 1 a materiál bedny má hodnotu v ("10B21", "17B2", "C10B21"), vrátí skupinu TZ = 10.
        Při úpravě této property je potřeba změnit i fake_skupina_TZ_ann při tvorbě querysetu pro BednaAdmin,
        aby se správně zobrazovala v administraci.
        """
        # najde aktuální skupinu TZ zakázky pokud existuje
        skupina = None
        try:
            zakazka = self.zakazka
        except ObjectDoesNotExist:
            return None

        if zakazka and getattr(zakazka, "predpis", None) and getattr(zakazka.predpis, "skupina", None):
            skupina = zakazka.predpis.skupina
        
        # pokud je skupina 1 a materiál 10B21, 17B2 nebo C10B21, přemapuje na 10, jinak ponechá
        if skupina == 1 and str(self.material).upper() in ("10B21", "17B2", "C10B21"):
            return 10
        return skupina

    @property
    def postup_vyroby(self):
        """
        Vrací procenta postupu výroby bedny na základě stavu bedny, případně stavu rovnání a tryskání.

        PO ZMĚNĚ TÉTO PROPERTY AKTUALIZOVAT I FUNKCI build_postup_vyroby_cases v utils.py!!!
        
        - NEPRIJATO: 0%
        - PRIJATO: 10%
        - K_NAVEZENI: 20%
        - NAVEZENO: 30%
        - DO_ZPRACOVANI: 40%
        - ZAKALENO: 50%
        - ZKONTROLOVANO, rovnat není ROVNA nebo VYROVNANA a tryskat není CISTA nebo OTRYSKANA: 60%
        - ZKONTROLOVANO, rovnat není ROVNA nebo VYROVNANA nebo tryskat není CISTA nebo OTRYSKANA: 75%
        - ZKONTROLOVANO, rovnat je ROVNA nebo VYROVNANA a tryskat je CISTA nebo OTRYSKANA: 90%
        - K_EXPEDICI nebo EXPEDOVANO: 100%
        """
        if self.stav_bedny == StavBednyChoice.NEPRIJATO:
            return 0
        elif self.stav_bedny == StavBednyChoice.PRIJATO:
            return 10
        elif self.stav_bedny == StavBednyChoice.K_NAVEZENI:
            return 20
        elif self.stav_bedny == StavBednyChoice.NAVEZENO:
            return 30
        elif self.stav_bedny == StavBednyChoice.DO_ZPRACOVANI:
            return 40
        elif self.stav_bedny == StavBednyChoice.ZAKALENO:
            return 50
        elif self.stav_bedny == StavBednyChoice.ZKONTROLOVANO:
            final_rovnani = self.rovnat in [RovnaniChoice.ROVNA, RovnaniChoice.VYROVNANA]
            final_tryskani = self.tryskat in [TryskaniChoice.CISTA, TryskaniChoice.OTRYSKANA]
            final_zinkovani = self.zinkovat in [ZinkovaniChoice.NEZINKOVAT, ZinkovaniChoice.UVOLNENO]

            if final_rovnani and final_tryskani and final_zinkovani:
                return 95
            if (final_rovnani and final_tryskani) or (final_rovnani and final_zinkovani) or (final_tryskani and final_zinkovani):
                return 85
            if final_tryskani or final_rovnani or final_zinkovani:
                return 75
            return 60
        elif self.stav_bedny in [StavBednyChoice.K_EXPEDICI, StavBednyChoice.EXPEDOVANO]:
            return 100
        else:
            return 0  # Pro případ neznámého stavu bedny vrací 0%

    @property
    def barva_postupu_vyroby(self):
        """
        Vrací barvu postupu výroby bedny na základě stavu bedny.
        - NEPRIJATO: bez barvy
        - PRIJATO: světle zelená
        - K_NAVEZENI a NAVEZENO: světle modrá
        - DO_ZPRACOVANI: světle šedá
        - ZAKALENO: žlutá
        - ZKONTROLOVANO a zároveň rovnat je ROVNA nebo VYROVNANA a tryskat je CISTA nebo OTRYSKANA: trochu tmavější zelená
        - ZKONTROLOVANO ostatní případy: oranžová
        - K_EXPEDICI nebo EXPEDOVANO: tmavě zelená
        """
        if self.stav_bedny == StavBednyChoice.NEPRIJATO:
            return ''
        elif self.stav_bedny == StavBednyChoice.PRIJATO:
            return 'lightgreen'
        elif self.stav_bedny in [StavBednyChoice.K_NAVEZENI, StavBednyChoice.NAVEZENO]:
            return 'lightblue'
        elif self.stav_bedny == StavBednyChoice.DO_ZPRACOVANI:
            return 'lightgray'
        elif self.stav_bedny == StavBednyChoice.ZAKALENO:
            return 'yellow'
        elif self.stav_bedny == StavBednyChoice.ZKONTROLOVANO:
            final_rovnani = self.rovnat in [RovnaniChoice.ROVNA, RovnaniChoice.VYROVNANA]
            final_tryskani = self.tryskat in [TryskaniChoice.CISTA, TryskaniChoice.OTRYSKANA]
            final_zinkovani = self.zinkovat in [ZinkovaniChoice.NEZINKOVAT, ZinkovaniChoice.UVOLNENO]
            if final_rovnani and final_tryskani and final_zinkovani:
                return 'darkseagreen'
            else:
                return 'orange'
        elif self.stav_bedny in [StavBednyChoice.K_EXPEDICI, StavBednyChoice.EXPEDOVANO]:
            return 'darkgreen'
        else:
            return ''  # Pro případ neznámého stavu bedny vrací bez barvy

    @property
    def poradi_a_pocet_beden_v_puvodni_zakazce(self):
        """Pořadí a počet pro měření zahrnují i všechny části oddělené při expedici."""
        puvodni_zakazka_id = self.zakazka.puvodni_zakazka_id or self.zakazka_id
        bedny_ids = list(
            Bedna.objects.filter(
                Q(zakazka_id=puvodni_zakazka_id)
                | Q(zakazka__puvodni_zakazka_id=puvodni_zakazka_id)
            ).order_by('cislo_bedny', 'pk').values_list('pk', flat=True)
        )
        try:
            poradi = bedny_ids.index(self.pk) + 1
        except ValueError:
            poradi = 0
        return poradi, len(bedny_ids)

    def _containers_for_measurement_SSH(self, total):
        """Vrátí seznam vybraných čísel beden pro měření podle celkového počtu beden u zákazníka SSH a SWG."""
        if total <= 0:
            return []

        selected = {1, total}

        if total > 8:
            lower_middle = total // 2
            selected.update({lower_middle, lower_middle + 1})
        elif total >= 5:
            selected.add((total + 1) // 2)

        return sorted(selected)

    def _containers_for_measurement_ROT(self, total):
        """Vrátí seznam vybraných čísel beden pro měření podle celkového počtu beden u zákazníka ROT."""
        if total <= 0:
            return []

        selected = {1, total}

        if total > 5:
            selected.add((total + 1) // 2)

        return sorted(selected)

    @property
    def bedna_k_mereni_tvrdosti_a_povrchu(self):
        """
        Vrací True, pokud je bedna určena k měření tvrdosti a povrchu, pro jednotlivé zákazníky se výběr liší.
        Počet i pořadí se určují v původní zakázce včetně všech oddělených částí
        a již expedovaných beden, seřazených podle čísla bedny.
        SSH, SWG: Výběr beden k měření je založen na celkovém počtu beden v zakázce podle těchto pravidel:
            - Pokud je celkový počet beden menší nebo roven 0, žádná bedna není určena k měření.
            - Vždy se měří první a poslední bedna.
            - Pokud je celkový počet beden větší než 8, měří se také dvě střední bedny (dolní a horní střed).
            - Pokud je celkový počet beden mezi 5 a 8 (včetně), měří se prostřední bedna.
        ROT: Výběr beden k měření je založen na celkovém počtu beden v zakázce podle těchto pravidel:
            - Pokud je celkový počet beden menší nebo roven 0, žádná bedna není určena k měření.
            - Vždy se měří první a poslední bedna.
            - Pokud je celkový počet beden větší než 5, měří se i prostřední bedna.
        SPX: Měří se všechny bedny.
        EUR: U celozávitových zakázek se měří všechny bedny, jinak první bedna původní zakázky.
        Ostatní zákazníci: Měří se první bedna původní zakázky.
        """
        zkratka_zakaznika = self.zakazka.kamion_prijem.zakaznik.zkratka
        if zkratka_zakaznika == 'SPX' or (zkratka_zakaznika == 'EUR' and self.zakazka.celozavit):
            return True

        poradi_bedny, total_bedny = self.poradi_a_pocet_beden_v_puvodni_zakazce

        if zkratka_zakaznika in ('SSH', 'SWG'):
            selected_bedny = self._containers_for_measurement_SSH(total_bedny)
        elif zkratka_zakaznika == 'ROT':
            selected_bedny = self._containers_for_measurement_ROT(total_bedny)
        else:
            selected_bedny = [1]
        return poradi_bedny in selected_bedny

    @property
    def zobrazit_tvrdost_v_kontrole(self):
        """Atypický průběh zpřístupní tvrdosti i mimo běžný výběr vzorkování."""
        return self.atypicky_prubeh or self.bedna_k_mereni_tvrdosti_a_povrchu

    @property
    def limity_prohybu(self):
        """Vrátí horní meze prohybu v mm; hodnota rovná mezi je přípustná.

        U ROT je QS mez 0,006 x délka; pro fázi po rovnání ji metoda
        limity_prohybu_pro_zkousku vypíná.
        U ostatních zákazníků není samostatná mez pro uvolnění s odchylkou (None).
        Pro zákazníka bez pravidla vrací obě hodnoty None.
        """
        zakaznik = self.zakazka.kamion_prijem.zakaznik.zkratka
        delka = self.zakazka.delka

        if zakaznik in ('EUR', 'HPM', 'FIS'):
            bezny = Decimal('0.006') * delka
        elif zakaznik in ('SPX', 'SSH', 'ROT'):
            bezny = Decimal('0.004') * delka
        elif zakaznik == 'SWG':
            bezny = Decimal('0.006') * delka if delka <= Decimal('300') else Decimal('1.8')
        else:
            return {'bezny': None, 'pro_uvolneni_s_odchylkou': None}

        return {
            'bezny': bezny,
            'pro_uvolneni_s_odchylkou': Decimal('0.006') * delka if zakaznik == 'ROT' else None,
        }

    def doplnit_vychozi_fakturaci(self):
        """Pouze nové bedně doplní nevybrané operace podle zákazníka."""
        fields = ('fakturovat_rovnani', 'fakturovat_tryskani', 'fakturovat_zinkovani')
        if not self._state.adding or not self.zakazka_id or all(getattr(self, name) is not None for name in fields):
            return
        try:
            customer = self.zakazka.kamion_prijem.zakaznik
        except ObjectDoesNotExist:
            return  # Neplatný cizí klíč ohlásí standardní validace.
        for name in fields:
            if getattr(self, name) is None:
                setattr(self, name, False if self.atypicky_prubeh else getattr(customer, name))

    def full_clean(self, *args, **kwargs):
        self.doplnit_vychozi_fakturaci()
        return super().full_clean(*args, **kwargs)

    def limity_prohybu_pro_zkousku(self, typ_zkousky):
        """Meze konkrétní fáze prohybu; po rovnání platí jen běžné maximum."""
        if typ_zkousky not in (
            TypZkouskyChoice.PROHYB_PO_TZ, TypZkouskyChoice.PROHYB_PO_KOULENI,
            TypZkouskyChoice.PROHYB_PO_ROVNANI,
        ):
            return None
        limity = self.limity_prohybu
        if typ_zkousky == TypZkouskyChoice.PROHYB_PO_ROVNANI:
            return {**limity, 'pro_uvolneni_s_odchylkou': None}
        return limity

    def clean(self):
        """
        Validace stavu bedny, technologických stavů a uvolnění výstupní kontroly.

        - Pokud je stav bedny K_EXPEDICI nebo EXPEDOVANO, musí být tryskání buď Čistá nebo Otryskaná,
          rovnání buď Rovná nebo Vyrovnaná a zinkování buď Nezinkovat nebo Uvolněno (pozinkováno).
          Příslušná uložená kontrola nesmí čekat na potvrzení měření ani mít uvolnění NESHODA; chybějící kontrola ani
          uvolnění NEROZHODNUTO se tímto pravidlem neblokují.
        - Pokud je stav bedny K_NAVEZENI nebo NAVEZENO, musí být zadána pozice.
        - Pokud je stav bedny jakýkoliv jiný než NEPRIJATO, musí být zadána hmotnost, tára a množství a tyto nesmí být nula
          a musí existovat předpis a jeho hodnota nesmí být 'Neznámý předpis'.
        - Pokud je zinkovat V ZINKOVNĚ, musí být stav bedny ZKONTROLOVANO.
        """
        super().clean()
        self.doplnit_vychozi_fakturaci()
        if self.fakturovat and not any((
            self.fakturovat_kaleni, self.fakturovat_rovnani,
            self.fakturovat_tryskani, self.fakturovat_zinkovani,
        )):
            raise ValidationError('Při Fakturovat = Ano vyberte alespoň jednu operaci k fakturaci, nebo nastavte Fakturovat = Ne.')
        if self.stav_bedny in [StavBednyChoice.K_EXPEDICI, StavBednyChoice.EXPEDOVANO]:
            if self.pk and KontrolaBedny.objects.filter(
                bedna_id=self.pk, vyzaduje_potvrzeni=True,
            ).exists():
                raise ValidationError(self.NEPOTVRZENA_KONTROLA_EXPEDICE_MESSAGE)
            if self.pk and KontrolaBedny.objects.filter(
                bedna_id=self.pk, uvolneni=UvolneniKontrolyChoice.NESHODA,
            ).exists():
                logger.warning(f'Uzivatel se pokusil uložit bednu ve stavu {self.stav_bedny} s neshodou')
                raise ValidationError(self.NESHODA_EXPEDICE_MESSAGE)
            if self.atypicky_prubeh and not KontrolaBedny.objects.filter(
                bedna_id=self.pk,
                uvolneni__in=(UvolneniKontrolyChoice.UVOLNENO, UvolneniKontrolyChoice.UVOLNENO_S_ODCHYLKOU),
                cistota=VysledekKontrolyChoice.OK, ulozeni=VysledekKontrolyChoice.OK,
            ).exists():
                raise ValidationError('U atypických beden nejprve uložte Čistotu a Uložení OK a rozhodnutí o uvolnění.')
            text = _("Pro zadání stavu 'K expedici' nebo 'Expedováno' musí být tryskání buď Čistá nebo Otryskaná, rovnání buď Rovná nebo Vyrovnaná a zinkování buď Nezinkovat nebo Uvolněno (pozinkováno).")
            if self.tryskat not in [TryskaniChoice.CISTA, TryskaniChoice.OTRYSKANA]:
                logger.warning(f'Uzivatel se pokusil uložit bednu ve stavu {self.stav_bedny} s neplatným stavem tryskání: {self.tryskat}')
                raise ValidationError(text)
            if self.rovnat not in [RovnaniChoice.ROVNA, RovnaniChoice.VYROVNANA]:
                logger.warning(f'Uzivatel se pokusil uložit bednu ve stavu {self.stav_bedny} s neplatným stavem rovnání: {self.rovnat}')
                raise ValidationError(text)
            if self.zinkovat not in [ZinkovaniChoice.NEZINKOVAT, ZinkovaniChoice.UVOLNENO]:
                logger.warning(f'Uzivatel se pokusil uložit bednu ve stavu {self.stav_bedny} s neplatným stavem zinkování: {self.zinkovat}')
                raise ValidationError(text)
        
        if self.stav_bedny in [StavBednyChoice.K_NAVEZENI, StavBednyChoice.NAVEZENO]:
            if not self.pozice:
                logger.warning(f'Uzivatel se pokusil uložit bednu ve stavu {self.stav_bedny} bez pozice.')
                raise ValidationError(_("Pro stav 'K navezení' a 'Navezeno' musí být zadána pozice."))

        if self.stav_bedny != StavBednyChoice.NEPRIJATO:
            warning_list = []
            if self.hmotnost is None or self.hmotnost <= 0:
                warning_list.append(f'neplatná hmotnost: {self.hmotnost}')
            if self.tara is None or self.tara <= 0:
                warning_list.append(f'neplatná tára: {self.tara}')
            if self.mnozstvi is None or self.mnozstvi <= 0:
                warning_list.append(f'neplatné množství: {self.mnozstvi}')
            if not self.zakazka or not self.zakazka.predpis or self.zakazka.predpis.nazev == 'Neznámý předpis':
                if not self.zakazka:
                    warning_list.append(f'neexistující zakázka')
                elif not self.zakazka.predpis:
                    warning_list.append(f'neexistující předpis')
                elif self.zakazka.predpis.nazev == 'Neznámý předpis':
                    warning_list.append(f'neplatný předpis: {self.zakazka.predpis.nazev}')
            if warning_list:
                logger.warning(f'Uživatel se pokusil uložit bednu ve stavu {self.stav_bedny} s neplatnými hodnotami: {", ".join(warning_list)}.')
                raise ValidationError(_(f'V jiném stavu než "NEPŘIJATO" nelze uložit bednu bez hmotnosti, táry, množství a předpisu: {", ".join(warning_list)}.'))
        
        if self.zinkovat == ZinkovaniChoice.V_ZINKOVNE and self.stav_bedny != StavBednyChoice.ZKONTROLOVANO:
            logger.warning(f'Uživatel se pokusil uložit bednu se zinkováním V ZINKOVNĚ ve stavu {self.stav_bedny}, což není povoleno.')
            raise ValidationError(_("Při změně zinkování na 'V zinkovně' musí být stav bedny 'Zkontrolováno'."))

    def save(self, *args, **kwargs):
        """
        Uloží instanci Bedna.
        - Pokud se jedná o novou instanci (bez PK):
          * Před uložením nastaví `cislo_bedny` na další číslo v řadě pro daného zákazníka.
          * Pro zákazníka s příznakem `vse_tryskat` nastaví `tryskat` na `SPINAVA`, ale pouze
            pokud je délka bedny menší než 900mm - delší díly se nevlezou do tryskače.
        - Pokud je stav bedny jiný než K_NAVEZENI nebo NAVEZENO, vymaže pozici.
        """
        self.doplnit_vychozi_fakturaci()
        is_existing_instance = bool(self.pk)

        if self.stav_bedny not in [StavBednyChoice.K_NAVEZENI, StavBednyChoice.NAVEZENO]:
            self.pozice = None

        if is_existing_instance:
            return super().save(*args, **kwargs)

        max_attempts = 5
        last_error = None

        for attempt in range(max_attempts):
            try:
                with transaction.atomic():
                    zakaznik = Zakaznik.objects.select_for_update().get(pk=self.zakazka.kamion_prijem.zakaznik_id)

                    posledni_cislo = (
                        self.__class__.objects
                        .filter(zakazka__kamion_prijem__zakaznik_id=zakaznik.pk)
                        .aggregate(max_cislo=Max('cislo_bedny'))
                        .get('max_cislo')
                    )
                    self.cislo_bedny = (posledni_cislo + 1) if posledni_cislo else zakaznik.ciselna_rada + 1

                    if zakaznik.vse_tryskat and self.zakazka.delka and self.zakazka.delka < 900:
                        self.tryskat = TryskaniChoice.SPINAVA

                    return super().save(*args, **kwargs)
            except IntegrityError as error:
                last_error = error
                logger.warning(
                    f"Kolize čísla bedny při ukládání (pokus {attempt + 1}/{max_attempts}), opakuji.",
                    exc_info=True,
                )
                self.cislo_bedny = None

        raise last_error

    def get_allowed_stav_bedny_choices(self):
        """
        Vrátí seznam tuple (value,label) pro pole `stav_bedny`
        podle aktuálního stavu a hodnot `tryskat`/`rovnat`.
        Pravidla pro výběr:
        - Pokud je stav `EXPEDOVANO`, nabídne pouze tento stav.
        - Pokud je stav `K_EXPEDICI`, nabídne předchozí stav a aktuální stav.
        - Pokud je stav `ZAKALENO`, `DO_ZPRACOVANI` nebo `NAVEZENO` nabídne předchozí, aktuální stav
          a všechny následující až do K_EXPEDICI.
        - Pokud je stav `PRIJATO`, nabídne předchozí stav, aktuální stav a dva následující stavy.
        - Pokud je stav `NEPRIJATO`, nabídne tento stav a následující stav.
        - Ve všech ostatních stavech nabídne předchozí, aktuální a následující stav.
        """
        choices = list(StavBednyChoice.choices)
        curr = self.stav_bedny

        # najdi index
        try:
            idx = next(i for i, (val, _) in enumerate(choices) if val == curr)
        except StopIteration:
            return choices  # fallback: všechno
        # EXPEDOVANO
        if curr == StavBednyChoice.EXPEDOVANO:
            return [choices[idx]]
        # K_EXPEDICI
        if curr == StavBednyChoice.K_EXPEDICI:
            return [choices[idx - 1], choices[idx]]
        # ZAKALENO, DO_ZPRACOVANI, NAVEZENO
        if curr in (StavBednyChoice.ZAKALENO, StavBednyChoice.DO_ZPRACOVANI, StavBednyChoice.NAVEZENO):
            return choices[idx - 1 : choices.index((StavBednyChoice.K_EXPEDICI, 'K expedici')) + 1]
        # PRIJATO
        if curr == StavBednyChoice.PRIJATO:
            return choices[idx - 1 : idx + 3]
        # ostatní
        before = [choices[idx - 1]] if idx > 0 else []
        after  = [choices[idx + 1]] if idx < len(choices) - 1 else []
        return before + [choices[idx]] + after
    
    def get_allowed_tryskat_choices(self):
        """
        Vrátí seznam tuple (value,label) pro pole `tryskat` podle aktuálního stavu.
        Pravidla pro výběr:
        - Pokud je stav_bedny K_EXPEDICI nebo EXPEDOVANO, nabídne pouze aktuální stav, stav tryskání už nejde měnit.
        - Pokud je tryskání nezadáno ('-------'), nabídne všechny možnosti (může přijít z výroby rovnou otryskaná).
        - Pokud je tryskání špinavá, nabídne nezadáno, špinavá a otryskaná.
        - Pokud je tryskání čistá, nabídne nezadáno a čistá.
        - Pokud je tryskání otryskaná, nabídne špinavá a otryskaná.
        """
        curr = self.tryskat
        curr_choice = (curr, dict(TryskaniChoice.choices).get(curr, 'Neznámý stav'))

        # stav bedny K_EXPEDICI
        if self.stav_bedny == StavBednyChoice.K_EXPEDICI or self.stav_bedny == StavBednyChoice.EXPEDOVANO:
            return [curr_choice]
        # NEZADANO
        if curr == TryskaniChoice.NEZADANO:
            return TryskaniChoice.choices    
        # SPINAVA
        if curr == TryskaniChoice.SPINAVA:
            return [choice for choice in TryskaniChoice.choices if choice[0] != TryskaniChoice.CISTA]
        # CISTA
        if curr == TryskaniChoice.CISTA:
            return [choice for choice in TryskaniChoice.choices if choice[0] not in (TryskaniChoice.SPINAVA, TryskaniChoice.OTRYSKANA)]
        # OTRYSKANA
        if curr == TryskaniChoice.OTRYSKANA:
            return [choice for choice in TryskaniChoice.choices if choice[0] not in (TryskaniChoice.CISTA, TryskaniChoice.NEZADANO)]
        # fallback: všechno
        return list(TryskaniChoice.choices)

    def get_allowed_rovnat_choices(self):
        """
        Vrátí seznam tuple (value,label) pro pole `rovnat`
        podle aktuálního stavu.
        Pravidla pro výběr:
        - Pokud je stav_bedny K_EXPEDICI nebo EXPEDOVANO, nabídne pouze aktuální stav, stav rovnání už nejde měnit.
        - Pokud je rovnat nezadáno ('--------'), nabídne možnosti nezadáno, rovná a křivá.
        - Pokud je rovnat křivá, nabídne nezadáno, křivá, koulení, rovná se a vyrovnaná.
        - Pokud je rovnat koulení, nabídne křivá, koulení, rovná se a vyrovnaná.
        - Pokud je rovnat rovná se, nabídne křivá, koulení, rovná se a vyrovnaná.
        - Pokud je rovnat rovná, nabídne nezadáno a rovná.
        - Pokud je rovnat vyrovnaná, nabídne rovná se a vyrovnaná.
        """
        curr = self.rovnat
        curr_choice = (curr, dict(RovnaniChoice.choices).get(curr, 'Neznámý stav'))

        # stav bedny K_EXPEDICI
        if self.stav_bedny == StavBednyChoice.K_EXPEDICI or self.stav_bedny == StavBednyChoice.EXPEDOVANO:
            return [curr_choice]        
        # NEZADANO
        if curr == RovnaniChoice.NEZADANO:
            return [choice for choice in RovnaniChoice.choices if choice[0] in (RovnaniChoice.NEZADANO, RovnaniChoice.ROVNA, RovnaniChoice.KRIVA)]
        # KRIVA
        if curr == RovnaniChoice.KRIVA:
            return [choice for choice in RovnaniChoice.choices if choice[0] in (RovnaniChoice.NEZADANO, RovnaniChoice.KRIVA, RovnaniChoice.KOULENI, RovnaniChoice.ROVNA_SE, RovnaniChoice.VYROVNANA)]
        # KOULENI
        if curr == RovnaniChoice.KOULENI:
            return [choice for choice in RovnaniChoice.choices if choice[0] in (RovnaniChoice.KRIVA, RovnaniChoice.KOULENI, RovnaniChoice.ROVNA_SE, RovnaniChoice.VYROVNANA)]
        # ROVNA_SE
        if curr == RovnaniChoice.ROVNA_SE:
            return [choice for choice in RovnaniChoice.choices if choice[0] in (RovnaniChoice.KRIVA, RovnaniChoice.KOULENI, RovnaniChoice.ROVNA_SE, RovnaniChoice.VYROVNANA)]
        # ROVNA
        if curr == RovnaniChoice.ROVNA:
            return [choice for choice in RovnaniChoice.choices if choice[0] in (RovnaniChoice.NEZADANO, RovnaniChoice.ROVNA)]
        # VYROVNANA
        if curr == RovnaniChoice.VYROVNANA:
            return [choice for choice in RovnaniChoice.choices if choice[0] in (RovnaniChoice.ROVNA_SE, RovnaniChoice.VYROVNANA)]
        # fallback: všechno
        return list(RovnaniChoice.choices)

    def get_allowed_zinkovat_choices(self):
        """
        Vrátí seznam tuple (value,label) pro pole `zinkovat` podle aktuálního stavu.
        Pravidla pro výběr:
        - Pokud je stav_bedny K_EXPEDICI nebo EXPEDOVANO, nabídne pouze aktuální stav (zinkování už nejde měnit).
        - Pokud je zinkovat nezadáno, nabídne nezadáno, nezinkovat, zinkovat.
        - Pokud je zinkovat nezinkovat, nabídne nezadáno, zinkovat a nezinkovat.
        - Pokud je zinkovat zinkovat, nabídne nezadáno, nezinkovat a zinkovat. K odeslání slouží akce s dodacím listem.
        - Pokud je zinkovat v zinkovně, nabídne zinkovat, v zinkovně, pozinkováno a uvolněno.
        - Pokud je zinkovat pozinkováno, nabídne v zinkovně, pozinkováno a uvolněno.
        - Pokud je zinkovat uvolněno, nabídne pozinkováno a uvolněno.
        """
        curr = self.zinkovat
        curr_choice = (curr, dict(ZinkovaniChoice.choices).get(curr, 'Neznámý stav'))

        if self.stav_bedny in (StavBednyChoice.K_EXPEDICI, StavBednyChoice.EXPEDOVANO):
            return [curr_choice]
        if curr == ZinkovaniChoice.NEZADANO:
            return [choice for choice in ZinkovaniChoice.choices if choice[0] in (
                ZinkovaniChoice.NEZADANO,
                ZinkovaniChoice.NEZINKOVAT,
                ZinkovaniChoice.ZINKOVAT,
            )]
        if curr == ZinkovaniChoice.NEZINKOVAT:
            return [choice for choice in ZinkovaniChoice.choices if choice[0] in (
                ZinkovaniChoice.NEZADANO,
                ZinkovaniChoice.ZINKOVAT,
                ZinkovaniChoice.NEZINKOVAT,
            )]
        if curr == ZinkovaniChoice.ZINKOVAT:
            return [choice for choice in ZinkovaniChoice.choices if choice[0] in (
                ZinkovaniChoice.NEZADANO,
                ZinkovaniChoice.NEZINKOVAT,
                ZinkovaniChoice.ZINKOVAT,
            )]
        if curr == ZinkovaniChoice.V_ZINKOVNE:
            return [choice for choice in ZinkovaniChoice.choices if choice[0] in (
                ZinkovaniChoice.ZINKOVAT,
                ZinkovaniChoice.V_ZINKOVNE,
                ZinkovaniChoice.POZINKOVANO,
                ZinkovaniChoice.UVOLNENO,
            )]
        if curr == ZinkovaniChoice.POZINKOVANO:
            return [choice for choice in ZinkovaniChoice.choices if choice[0] in (
                ZinkovaniChoice.V_ZINKOVNE,
                ZinkovaniChoice.POZINKOVANO,
                ZinkovaniChoice.UVOLNENO,
            )]
        if curr == ZinkovaniChoice.UVOLNENO:
            return [choice for choice in ZinkovaniChoice.choices if choice[0] in (
                ZinkovaniChoice.POZINKOVANO,
                ZinkovaniChoice.UVOLNENO
            )]
        # fallback: všechno
        return list(ZinkovaniChoice.choices)
    
    @property
    def cena_za_kg(self):
        """Ceníková cena kalení EUR/kg, i při vypnuté fakturaci bedny/operace."""
        return self.zakazka.cena_za_kg

    @property
    def cena_za_bednu(self):
        """Účtované kalení bedny v EUR, HALF_UP na cent; vypnutá fakturace = 0."""
        if not is_operation_billable(self, 'kaleni'):
            return Decimal('0.00')
        return billed_amount(self.hmotnost, self.cena_za_kg)
    
    @property
    def cena_rovnani_za_kg(self):
        """Ceníková cena rovnání EUR/kg bez ohledu na stav a fakturaci bedny."""
        return self.zakazka.cena_rovnani_za_kg

    @property
    def cena_rovnani_za_bednu(self):
        """Účtované rovnání v EUR: hlavní i dílčí Ano a stav Vyrovnaná, jinak 0."""
        if not is_operation_billable(self, 'rovnani'):
            return Decimal('0.00')
        return billed_amount(self.hmotnost, self.cena_rovnani_za_kg)

    @property
    def cena_tryskani_za_kg(self):
        """Ceníková cena tryskání EUR/kg bez ohledu na stav a fakturaci bedny."""
        return self.zakazka.cena_tryskani_za_kg

    @property
    def cena_tryskani_za_bednu(self):
        """Účtované tryskání v EUR: hlavní i dílčí Ano a stav Otryskaná, jinak 0."""
        if not is_operation_billable(self, 'tryskani'):
            return Decimal('0.00')
        return billed_amount(self.hmotnost, self.cena_tryskani_za_kg)

    cena_za_kg.fget.short_description = 'Ceníková cena kalení za kg'
    cena_rovnani_za_kg.fget.short_description = 'Ceníková cena rovnání za kg'
    cena_tryskani_za_kg.fget.short_description = 'Ceníková cena tryskání za kg'
    cena_za_bednu.fget.short_description = 'Účtovaná cena kalení za bednu'
    cena_rovnani_za_bednu.fget.short_description = 'Účtovaná cena rovnání za bednu'
    cena_tryskani_za_bednu.fget.short_description = 'Účtovaná cena tryskání za bednu'

    # --- Delete guards ---
    def delete(self, using=None, keep_parents=False):
        """
        Zamezí mazání bedny, pokud má jiný stav než NEPRIJATO.
        """
        if self.stav_bedny != StavBednyChoice.NEPRIJATO:
            raise ProtectedError(
                "Mazání zablokováno: Bedna má jiný stav než NEPRIJATO.",
                [self],
            )
        return super().delete(using=using, keep_parents=keep_parents)

class OdeslaniDoZinkovny(models.Model):
    """Záznam jednoho odeslání s údaji použitými na dodacím listu."""

    cislo_dl = models.CharField(max_length=32, unique=True, null=True, editable=False, verbose_name='Číslo DL')
    datum = models.DateField(verbose_name='Datum odeslání')
    odberatel = models.ForeignKey(Odberatel, on_delete=models.SET_NULL, null=True, verbose_name='Odběratel')
    zinkovna_nazev = models.CharField(max_length=100, verbose_name='Zinkovna')
    zinkovna = models.JSONField(verbose_name='Adresa a kontakty zinkovny')
    odesilatel = models.JSONField(verbose_name='Údaje odesílatele')
    poznamka = models.TextField(blank=True, verbose_name='Poznámka do DL')
    vytvoreno = models.DateTimeField(auto_now_add=True, verbose_name='Vytvořeno')
    vytvoril = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, verbose_name='Vytvořil')

    class Meta:
        verbose_name = 'Odeslání do zinkovny'
        verbose_name_plural = 'Odeslání do zinkovny'
        ordering = ('-datum', '-pk')

    def __str__(self):
        return self.cislo_dl or self.zinkovna_nazev


class PolozkaOdeslaniDoZinkovny(models.Model):
    """Údaje bedny při odeslání, včetně vazeb pro následné doklady."""

    odeslani = models.ForeignKey(OdeslaniDoZinkovny, on_delete=models.CASCADE, related_name='polozky')
    bedna = models.ForeignKey(Bedna, on_delete=models.SET_NULL, null=True, related_name='odeslani_do_zinkovny')
    zakazka = models.ForeignKey(Zakazka, on_delete=models.SET_NULL, null=True)
    zakaznik = models.ForeignKey(Zakaznik, on_delete=models.SET_NULL, null=True)
    cislo_bedny = models.PositiveIntegerField(verbose_name='Číslo bedny')
    behalter_nr = models.CharField(max_length=20, blank=True, verbose_name='Č. b. zák.')
    vyrobni_zakazka = models.CharField(max_length=20, blank=True, verbose_name='FA / Bestell-Nr.')
    artikl = models.CharField(max_length=50, verbose_name='Artikl')
    popis = models.CharField(max_length=100, verbose_name='Popis')
    prumer = models.DecimalField(max_digits=4, decimal_places=1, verbose_name='Průměr (mm)')
    delka = models.DecimalField(max_digits=6, decimal_places=1, verbose_name='Délka (mm)')
    hmotnost = models.DecimalField(max_digits=5, decimal_places=1, null=True, verbose_name='Netto kg')
    mnozstvi = models.PositiveIntegerField(null=True, verbose_name='Množství (ks)')
    vrstva = models.CharField(max_length=20, blank=True, verbose_name='Vrstva')
    povrch = models.CharField(max_length=20, blank=True, verbose_name='Povrch')

    class Meta:
        verbose_name = 'Položka odeslání do zinkovny'
        verbose_name_plural = 'Položky odeslání do zinkovny'
        ordering = ('pk',)
        constraints = [
            models.UniqueConstraint(fields=('odeslani', 'cislo_bedny'), name='uniq_bedna_v_odeslani_do_zinkovny'),
        ]

    def __str__(self):
        return str(self.cislo_bedny)

    @property
    def zkraceny_popis(self):
        return _zkratit_popis_zakazky(self.popis)


class KontrolaBedny(models.Model):
    """Společné výsledky výstupní kontroly a rozhodnutí o uvolnění bedny."""

    NESHODA_FIELDS = (
        'neshoda_cistota', 'neshoda_krut_nizky', 'neshoda_krut_vysoky',
        'neshoda_ohyb_nizky', 'neshoda_tvrdost_povrchu_nizka',
        'neshoda_tvrdost_povrchu_vysoka', 'neshoda_tvrdost_jadra_nizka',
        'neshoda_tvrdost_jadra_vysoka', 'neshoda_vrstva', 'neshoda_krivost',
        'neshoda_pomichane_vruty', 'neshoda_chyba_v_procesu', 'neshoda_jine',
    )

    bedna = models.OneToOneField(
        Bedna, on_delete=models.PROTECT, related_name='kontrola', verbose_name='Bedna',
    )
    cistota = models.CharField(
        max_length=3, choices=VysledekKontrolyChoice.choices,
        default=VysledekKontrolyChoice.NEZADANO, verbose_name='Čistota',
    )
    ulozeni = models.CharField(
        max_length=3, choices=VysledekKontrolyChoice.choices,
        default=VysledekKontrolyChoice.NEZADANO, verbose_name='Uložení',
    )
    uvolneni = models.CharField(
        max_length=2, choices=UvolneniKontrolyChoice.choices,
        default=UvolneniKontrolyChoice.NEROZHODNUTO, verbose_name='Uvolnění',
    )
    uvolneni_zmenil = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='zmenene_kontroly_beden', verbose_name='Stav uvolnění změnil',
    )
    uvolneni_zmeneno_at = models.DateTimeField(null=True, blank=True, verbose_name='Datum změny uvolnění')
    poznamka = models.TextField(blank=True, verbose_name='Poznámka')
    vyzaduje_potvrzeni = models.BooleanField(
        default=False, editable=False, verbose_name='Měření čekají na potvrzení kontroly',
    )
    neshoda_cistota = models.BooleanField(default=False, verbose_name='Čistota')
    neshoda_krut_nizky = models.BooleanField(default=False, verbose_name='Krut nízký')
    neshoda_krut_vysoky = models.BooleanField(default=False, verbose_name='Krut vysoký')
    neshoda_ohyb_nizky = models.BooleanField(default=False, verbose_name='Ohyb nízký')
    neshoda_tvrdost_povrchu_nizka = models.BooleanField(default=False, verbose_name='Tvrdost povrchu nízká')
    neshoda_tvrdost_povrchu_vysoka = models.BooleanField(default=False, verbose_name='Tvrdost povrchu vysoká')
    neshoda_tvrdost_jadra_nizka = models.BooleanField(default=False, verbose_name='Tvrdost jádra nízká')
    neshoda_tvrdost_jadra_vysoka = models.BooleanField(default=False, verbose_name='Tvrdost jádra vysoká')
    neshoda_vrstva = models.BooleanField(default=False, verbose_name='Vrstva')
    neshoda_krivost = models.BooleanField(default=False, verbose_name='Křivost')
    neshoda_pomichane_vruty = models.BooleanField(default=False, verbose_name='Pomíchané vruty')
    neshoda_chyba_v_procesu = models.BooleanField(default=False, verbose_name='Chyba v procesu')
    neshoda_jine = models.BooleanField(default=False, verbose_name='Jiné')
    pocet_krivych_vrutu_prvni_mereni = models.PositiveSmallIntegerField(
        blank=True, null=True, verbose_name='Počet křivých 1. měření',
        help_text='Počet křivých vrutů z prvního měření u bedny s nevyhovujícím prohybem.',
    )
    pocet_krivych_vrutu_druhe_mereni = models.PositiveSmallIntegerField(
        blank=True, null=True, verbose_name='Počet křivých 2. měření',
        help_text='Počet křivých vrutů z druhého měření u bedny s nevyhovujícím prohybem.',
    )
    # Technický příznak není změnou výsledků kontroly; měření mají vlastní historii.
    history = HistoricalRecords(excluded_fields=['vyzaduje_potvrzeni'])

    class Meta:
        verbose_name = 'Kontrola bedny'
        verbose_name_plural = 'kontroly beden'
        ordering = ['bedna__cislo_bedny']

    def __str__(self):
        return f'Kontrola bedny {self.bedna.cislo_bedny}'


class ZaznamNeshody(models.Model):
    """Výchozí stav jednoho případu neshody, nezávislý na další kontrole bedny."""

    class SkupinaDilu(models.TextChoices):
        VRUTY = 'vruty', 'Vruty'
        OSTATNI = 'ostatni', 'Ostatní'

    bedna = models.ForeignKey(
        Bedna, on_delete=models.PROTECT, related_name='zaznamy_neshod',
        null=True, blank=True, verbose_name='Bedna',
    )
    zdroj_historie_id = models.PositiveBigIntegerField(
        unique=True, null=True, blank=True, editable=False,
        verbose_name='Zdrojový záznam historie kontroly',
    )
    zjisteno_at = models.DateTimeField(default=timezone.now, db_index=True, verbose_name='Datum zjištění')
    zjistil = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='zaznamenane_neshody', verbose_name='Zaznamenal',
    )
    zjistil_jmeno = models.CharField(max_length=350, blank=True, verbose_name='Jméno při zjištění')
    skupina_dilu = models.CharField(max_length=10, choices=SkupinaDilu.choices, default=SkupinaDilu.VRUTY, verbose_name='Skupina dílů')
    oddeleni = models.CharField(max_length=50, default='Výstupní kontrola', verbose_name='Oddělení')
    zakaznik = models.CharField(max_length=100, blank=True, verbose_name='Zákazník')
    zakaznik_zkratka = models.CharField(max_length=3, blank=True, db_index=True, verbose_name='Zkratka zákazníka')
    zakazka = models.CharField(max_length=50, blank=True, verbose_name='Zakázka / artikl')
    oznaceni_bedny = models.CharField(max_length=50, blank=True, verbose_name='Označení bedny')
    dil = models.CharField(max_length=150, blank=True, verbose_name='Díl / rozměr')
    sarze_materialu = models.CharField(max_length=50, blank=True, verbose_name='Šarže materiálu')
    duvody = models.JSONField(default=list, verbose_name='Důvody neshody')
    popis = models.TextField(blank=True, verbose_name='Popis neshody')
    snapshot = models.JSONField(default=dict, verbose_name='Výchozí stav kontroly a měření')

    class Meta:
        verbose_name = 'Záznam neshody'
        verbose_name_plural = 'Evidence neshod'
        ordering = ['-zjisteno_at', '-pk']
        default_permissions = ('view',)

    def __str__(self):
        return f'Neshoda {self.pk} – {self.oznaceni_bedny}'

    @property
    def popis_duvodu(self):
        return ', '.join(item['nazev'] for item in self.duvody)

    def get_absolute_url(self):
        return reverse('admin:orders_zaznamneshody_change', args=[self.pk])

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError('Výchozí záznam neshody nelze přepisovat.')
        return super().save(*args, **kwargs)


class MereniBedny(models.Model):
    """Jedna naměřená hodnota; počet hodnot pro zkoušku není omezen."""

    kontrola = models.ForeignKey(
        KontrolaBedny, on_delete=models.CASCADE, related_name='mereni',
        verbose_name='Kontrola bedny',
    )
    typ_zkousky = models.CharField(
        max_length=20, choices=TypZkouskyChoice.choices, verbose_name='Typ zkoušky',
    )
    hodnota = models.DecimalField(max_digits=12, decimal_places=4, verbose_name='Naměřená hodnota')
    poradi = models.PositiveIntegerField(
        validators=[MinValueValidator(1)], verbose_name='Pořadí hodnoty',
        help_text='Pořadí v rámci daného typu zkoušky a kontroly bedny, počínaje 1.',
    )
    zmeril = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='mereni_beden', verbose_name='Změřil',
    )
    zmereno_at = models.DateTimeField(default=timezone.now, verbose_name='Datum měření')
    history = HistoricalRecords()

    class Meta:
        verbose_name = 'Měření bedny'
        verbose_name_plural = 'měření beden'
        ordering = ['typ_zkousky', 'poradi']
        constraints = [
            models.UniqueConstraint(
                fields=['kontrola', 'typ_zkousky', 'poradi'],
                name='uniq_mereni_kontrola_typ_poradi',
            ),
            models.CheckConstraint(
                condition=Q(poradi__gte=1), name='mereni_poradi_gte_1',
            ),
        ]

    def __str__(self):
        return f'{self.kontrola} – {self.get_typ_zkousky_display()}: {self.hodnota}'


# Model je v UI přejmenován na "Pracoviště"
class Zarizeni(models.Model):
    kod_zarizeni = models.CharField(max_length=10, verbose_name='Kód pracoviště', unique=True)
    nazev_zarizeni = models.CharField(max_length=100, verbose_name='Název pracoviště')
    zkraceny_nazev_zarizeni = models.CharField(max_length=50, verbose_name='Zkrácený název')
    umisteni = models.CharField(max_length=20, blank=True, null=True, verbose_name='Umístění')
    typ_zarizeni = models.CharField(max_length=2, choices=TypZarizeniChoice.choices, blank=True, null=True, verbose_name='Typ pracoviště')
    history = HistoricalRecords()

    class Meta:
        verbose_name = 'Pracoviště'
        verbose_name_plural = 'pracoviště'
        ordering = ['kod_zarizeni']

    def __str__(self):
        return self.zkraceny_nazev_zarizeni
    

class Sarze(models.Model):
    cislo_sarze = models.PositiveIntegerField(blank=True, verbose_name='Číslo šarže')
    cislo_pracoviste = models.PositiveSmallIntegerField(
        blank=True,
        null=True,
        validators=[MinValueValidator(1), MaxValueValidator(6)],
        verbose_name='Číslo pracoviště')
    datum_zalozeni = models.DateField(verbose_name='Datum založení')
    cislo_pripravku = models.PositiveSmallIntegerField(blank=True, null=True, verbose_name='Číslo přípravku')
    stav_sarze = models.CharField(choices=StavSarzeChoice.choices, max_length=2, default=StavSarzeChoice.VYTVORENA, verbose_name='Stav šarže')
    poznamka = models.CharField(max_length=100, blank=True, null=True, verbose_name='Poznámka')
    popousteni = models.CharField(max_length=30, blank=True, null=True, verbose_name='Popouštění')
    history = HistoricalRecords()

    class Meta:
        verbose_name = 'Šarže'
        verbose_name_plural = 'šarže'
        ordering = ['-datum_zalozeni', '-cislo_sarze']
        permissions = (
            ('can_move_sarze', 'Může přesouvat šarže mezi kroky'),
            ('can_move_sarze_limited', 'Může přesouvat šarže na vybrané typy pracovišť'),
            ('change_stav_sarze_operator', 'Může měnit stav šarže jako operátor'),
            ('change_stav_sarze_kontrolor', 'Může měnit stav šarže jako kontrolor'),
        )

    def __str__(self):
        return f"S{self.cislo_sarze:05d}"

    @classmethod
    def with_typ_sarze(cls, queryset=None):
        """Doplní queryset o příznaky pro výpočet typu šarže bez dalších dotazů."""
        if queryset is None:
            queryset = cls.objects.all()

        db_items = SarzeKrokBedna.objects.filter(
            krok__sarze=OuterRef('pk'),
            bedna__isnull=False,
        )
        mimo_db_items = (
            SarzeKrokBedna.objects
            .filter(krok__sarze=OuterRef('pk'), popis_mimo_db__isnull=False)
            .exclude(popis_mimo_db='')
        )
        return queryset.annotate(
            _has_sarze_bedna_db=Exists(db_items),
            _has_sarze_bedna_mimo_db=Exists(mimo_db_items),
        )

    @property
    def typ_sarze(self):
        """Vrátí typ šarže podle obsahu jejího deníku."""
        has_db_items = getattr(self, '_has_sarze_bedna_db', None)
        has_mimo_db_items = getattr(self, '_has_sarze_bedna_mimo_db', None)

        if has_db_items is None:
            has_db_items = SarzeKrokBedna.objects.filter(
                krok__sarze=self,
                bedna__isnull=False,
            ).exists()
        if has_mimo_db_items is None:
            has_mimo_db_items = (
                SarzeKrokBedna.objects
                .filter(krok__sarze=self, popis_mimo_db__isnull=False)
                .exclude(popis_mimo_db='')
                .exists()
            )

        if has_db_items and has_mimo_db_items:
            return 'Smíšená'
        if has_db_items:
            return 'Vruty'
        if has_mimo_db_items:
            return 'Železo'
        return 'Prázdná'

    def has_mimo_db_items(self):
        return (
            SarzeKrokBedna.objects
            .filter(krok__sarze=self)
            .filter(Q(bedna__isnull=True) | Q(popis_mimo_db__isnull=False))
            .exclude(bedna__isnull=False, popis_mimo_db__isnull=True)
            .exclude(bedna__isnull=False, popis_mimo_db='')
            .exists()
        )

    def has_only_db_items(self):
        return (
            SarzeKrokBedna.objects
            .filter(krok__sarze=self, bedna__isnull=False)
            .exists()
            and not self.has_mimo_db_items()
        )

    def save(self, *args, **kwargs):
        if self.pk or self.cislo_sarze:
            return super().save(*args, **kwargs)

        max_attempts = 5
        last_error = None

        for attempt in range(max_attempts):
            try:
                with transaction.atomic():
                    last_number = (
                        Sarze.objects
                        .aggregate(max_cislo=Max('cislo_sarze'))
                        .get('max_cislo')
                    ) or 0
                    self.cislo_sarze = last_number + 1
                    return super().save(*args, **kwargs)
            except IntegrityError as error:
                last_error = error
                logger.warning(
                    f"Kolize čísla šarže při ukládání (pokus {attempt + 1}/{max_attempts}), opakuji.",
                    exc_info=True,
                )
                self.cislo_sarze = None

        raise last_error

class SarzeKrok(models.Model):
    sarze = models.ForeignKey(Sarze, on_delete=models.CASCADE, related_name='kroky', verbose_name='Šarže')
    poradi = models.PositiveIntegerField(verbose_name='Pořadí')
    action_token = models.CharField(
        max_length=32,
        blank=True,
        null=True,
        unique=True,
        editable=False,
        verbose_name='Token akce',
    )
    datum = models.DateField(blank=True, null=True, verbose_name='Datum začátku')
    zarizeni = models.ForeignKey(
        Zarizeni,
        on_delete=models.PROTECT,
        related_name='sarze_kroky',
        verbose_name='Pracoviště',
        blank=False,
        null=False,
    )
    zacatek = models.TimeField(blank=False, null=False, verbose_name='Začátek')
    datum_konce = models.DateField(blank=True, null=True, verbose_name='Datum konce')
    konec = models.TimeField(blank=True, null=True, verbose_name='Konec')
    operator = models.CharField(max_length=30, blank=False, null=False, verbose_name='Operátor')
    program = models.CharField(max_length=20, blank=True, null=True, verbose_name='Program')
    alarm = models.CharField(max_length=50, blank=True, null=True, verbose_name='Alarm')
    poznamka = models.CharField(max_length=100, blank=True, null=True, verbose_name='Poznámka')
    history = HistoricalRecords()

    class Meta:
        verbose_name = 'Krok šarže'
        verbose_name_plural = 'kroky šarže'
        ordering = ['sarze_id', 'poradi']
        constraints = [
            models.UniqueConstraint(fields=['sarze', 'poradi'], name='uniq_sarzekrok_sarze_poradi'),
            models.CheckConstraint(
                condition=(
                    Q(datum_konce__isnull=True, konec__isnull=True)
                    | Q(datum_konce__isnull=False, konec__isnull=False)
                ),
                name='sarzekrok_konec_a_datum_konce_spolecne',
            ),
        ]

    def __str__(self):
        kod_zarizeni = self.zarizeni.kod_zarizeni if self.zarizeni_id else '-'
        return f"{self.sarze} / krok {self.poradi} ({kod_zarizeni})"

    def clean(self):
        super().clean()
        errors = {}
        if self.konec is not None and self.datum_konce is None:
            errors['datum_konce'] = 'Při vyplnění konce je nutné zadat datum konce.'
        elif self.datum_konce is not None and self.konec is None:
            errors['konec'] = 'Při vyplnění data konce je nutné zadat čas konce.'
        elif (
            self.konec is not None
            and self.datum_konce is not None
            and self.datum is not None
            and self.zacatek is not None
        ):
            if self.datum_konce < self.datum or (
                self.datum_konce == self.datum and self.konec < self.zacatek
            ):
                errors['datum_konce'] = 'Konec kroku nesmí být před jeho začátkem.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        # Pokud není datum zadáno, nastaví se na aktuální datum. 
        if not self.datum:
            self.datum = timezone.localdate()

        update_fields = kwargs.get('update_fields')
        if self.konec is not None and self.datum_konce is None:
            self.datum_konce = self.datum
            if self.zacatek is not None and self.konec < self.zacatek:
                self.datum_konce += timedelta(days=1)
            if update_fields is not None:
                kwargs['update_fields'] = set(update_fields) | {'datum_konce'}
        elif self.konec is None and self.datum_konce is not None:
            self.datum_konce = None
            if update_fields is not None:
                kwargs['update_fields'] = set(update_fields) | {'datum_konce'}

        if self.pk or self.poradi:
            result = super().save(*args, **kwargs)
            self._finish_vruty_sarze_if_terminal_step_finished()
            return result

        max_attempts = 5
        last_error = None

        for attempt in range(max_attempts):
            try:
                with transaction.atomic():
                    Sarze.objects.select_for_update().get(pk=self.sarze_id)
                    last_number = (
                        SarzeKrok.objects
                        .filter(sarze_id=self.sarze_id)
                        .aggregate(max_poradi=Max('poradi'))
                        .get('max_poradi')
                    ) or 0
                    self.poradi = last_number + 1
                    result = super().save(*args, **kwargs)
                    self._finish_vruty_sarze_if_terminal_step_finished()
                    return result
            except IntegrityError as error:
                if self.action_token and SarzeKrok.objects.filter(action_token=self.action_token).exists():
                    raise
                last_error = error
                logger.warning(
                    f"Kolize pořadí kroku při ukládání (pokus {attempt + 1}/{max_attempts}), opakuji.",
                    exc_info=True,
                )
                self.poradi = None

        raise last_error

    def _finish_vruty_sarze_if_terminal_step_finished(self):
        if not self.konec or not self.sarze_id or not self.zarizeni_id:
            return
        if not Zarizeni.objects.filter(
            pk=self.zarizeni_id,
            typ_zarizeni__in=(
                TypZarizeniChoice.VYKLADANI,
                TypZarizeniChoice.TRYSKAC,
            ),
        ).exists():
            return

        sarze = Sarze.objects.filter(pk=self.sarze_id).first()
        if (
            sarze
            and sarze.stav_sarze != StavSarzeChoice.UKONCENA
            and sarze.has_only_db_items()
        ):
            sarze.stav_sarze = StavSarzeChoice.UKONCENA
            sarze.save(update_fields=['stav_sarze'])

    @property
    def prodleva(self):
        """
        Rozdíl mezi začátkem aktuálního kroku a koncem předchozího kroku
        na stejném zařízení v minutách.
        Počítá se pouze pro zařízení typu VICEUCELOVKA.
        """
        if (
            not self.zarizeni_id
            or self.zarizeni.typ_zarizeni != TypZarizeniChoice.VICEUCELOVKA
            or not self.datum
            or not self.zacatek
        ):
            return '-'

        predchozi_krok = (
            SarzeKrok.objects
            .filter(zarizeni=self.zarizeni)
            .exclude(pk=self.pk)
            .filter(
                Q(datum__lt=self.datum)
                | Q(datum=self.datum, zacatek__lt=self.zacatek)
                | Q(
                    datum=self.datum,
                    zacatek=self.zacatek,
                    poradi__lt=self.poradi,
                )
            )
            .order_by('-datum', '-zacatek', '-poradi', 'pk')
            .first()
        )

        return self._prodleva_od(predchozi_krok)

    def _prodleva_od(self, predchozi_krok):
        if (
            not predchozi_krok
            or not predchozi_krok.konec
            or not predchozi_krok.datum_konce
            or not predchozi_krok.zacatek
            or not predchozi_krok.datum
        ):
            return '-'

        datum_predchoziho_kroku = predchozi_krok.datum_konce

        # Dlouhá odstávka stroje (více než 1 den) se do prostoje nepočítá.
        if datum_predchoziho_kroku < (self.datum - timedelta(days=1)):
            return 0

        prodleva = (
            datetime.combine(self.datum, self.zacatek)
            - datetime.combine(datum_predchoziho_kroku, predchozi_krok.konec)
        ).total_seconds() / 60
        return int(prodleva)

    @property
    def takt(self):
        """
        Celkový čas kroku v hodinách.
        Počítá se pouze pro zařízení typu VICEUCELOVKA.
        """
        if (
            not self.zarizeni_id
            or self.zarizeni.typ_zarizeni != TypZarizeniChoice.VICEUCELOVKA
            or not self.datum
            or not self.zacatek
            or not self.datum_konce
            or not self.konec
        ):
            return '-'

        takt = (
            datetime.combine(self.datum_konce, self.konec)
            - datetime.combine(self.datum, self.zacatek)
        ).total_seconds() / 3600
        return round(takt, 1)


class SarzeKrokBedna(models.Model):
    krok = models.ForeignKey(SarzeKrok, on_delete=models.CASCADE, related_name='krok_bedny', verbose_name='Krok šarže')
    bedna = models.ForeignKey(
        Bedna, on_delete=models.PROTECT, related_name='sarze_krok_bedny', verbose_name='Bedna', blank=True, null=True,
        help_text='Při zpracování vrutů vyberte bednu z databáze.',
    )
    popis_mimo_db = models.CharField(
        max_length=50, blank=True, null=True, verbose_name='Popis mimo DB',
        help_text='Při zpracování "železa" zadejte popis zakázky.',
    )
    zakaznik_mimo_db = models.CharField(
        max_length=50, blank=True, null=True, verbose_name='Zákazník mimo DB',
        help_text='Při zpracování "železa" zadejte název zákazníka.',
    )
    zakazka_mimo_db = models.CharField(
        max_length=30, blank=True, null=True, verbose_name='Zakázka mimo DB',
        help_text='Při zpracování "železa" zadejte zakázku.',
    )
    cislo_bedny_mimo_db = models.CharField(
        max_length=30, blank=True, null=True, verbose_name='Číslo bedny mimo DB',
        help_text='Při zpracování "železa" zadejte číslo bedny.',
    )
    patro = models.PositiveSmallIntegerField(verbose_name='Patro')
    procent_z_patra = models.PositiveSmallIntegerField(
        verbose_name='Procent z patra', blank=True, null=True, validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text='Podíl využití patra pro danou bednu (0-100).',
    )  
    history = HistoricalRecords()

    class Meta:
        verbose_name = 'Bedna v kroku šarže'
        verbose_name_plural = 'deník'
        ordering = ['krok_id', 'patro', 'pk']
        permissions = (
            ('delete_sarzekrokbedna_patro', 'Může smazat celé patro v kroku šarže'),
        )
        constraints = [
            models.CheckConstraint(
                check=Q(procent_z_patra__isnull=True) | Q(procent_z_patra__gte=0, procent_z_patra__lte=100),
                name='ck_sarzekrokbedna_procent_0_100',
            ),
        ]

    def __str__(self):
        if self.bedna_id:
            popis_text = self.bedna.cislo_bedny
        else:
            popis_text = self.popis_mimo_db or '-'
        return f"{self.krok} - {popis_text} ({self.patro}.patro)"

    def clean(self):
        """
        Validace zajišťuje, že je vyplněna buď bedna, nebo popis mimo DB.
        """
        super().clean()
        if not self.bedna and not self.popis_mimo_db:
            raise ValidationError(_("Musí být vyplněna buď bedna, nebo popis mimo DB."))
        if self.bedna and self.popis_mimo_db:
            raise ValidationError(_("Nelze vyplnit současně bednu i popis mimo DB."))

        mutually_exclusive_with_bedna = [
            (
                "cislo_bedny_mimo_db",
                "Nelze vyplnit současně bednu i číslo bedny mimo DB.",
            ),
            (
                "zakaznik_mimo_db",
                "Nelze vyplnit současně bednu i zákazníka mimo DB.",
            ),
            (
                "zakazka_mimo_db",
                "Nelze vyplnit současně bednu i zakázku mimo DB.",
            ),
        ]
        for field_name, error_message in mutually_exclusive_with_bedna:
            if self.bedna and getattr(self, field_name):
                raise ValidationError(_(error_message))

        if self.bedna:
            allowed_states = {
                state.value if hasattr(state, 'value') else state
                for state in STAV_BEDNY_PRO_NAVEZENI
            }
            if self.bedna.stav_bedny not in allowed_states:
                raise ValidationError(
                    _(
                        "Vybraná bedna musí být ve stavu povoleném pro přesun do zpracování."
                    )
                )
            if self.bedna.pozastaveno:
                raise ValidationError(
                    _("Pozastavenou bednu nelze vložit do šarže.")
                )

        required_with_popis = [
            (
                "zakaznik_mimo_db",
                "Při vyplnění popisu mimo DB musí být také vyplněn zákazník mimo DB.",
            ),
            (
                "zakazka_mimo_db",
                "Při vyplnění popisu mimo DB musí být také vyplněna zakázka mimo DB.",
            ),
        ]
        for field_name, error_message in required_with_popis:
            if self.popis_mimo_db and not getattr(self, field_name):
                raise ValidationError(_(error_message))

        # Ochrana proti "polovičním" záznamům mimo DB bez popisu.
        if not self.popis_mimo_db and any([
            self.zakaznik_mimo_db,
            self.zakazka_mimo_db,
            self.cislo_bedny_mimo_db,
        ]):
            raise ValidationError(
                _("Pole zákazník/zakázka/číslo bedny mimo DB lze vyplnit pouze společně s popisem mimo DB.")
            )

        if self.krok_id and self.patro and self.procent_z_patra is not None:
            existing_total = (
                SarzeKrokBedna.objects
                .filter(krok_id=self.krok_id, patro=self.patro)
                .exclude(pk=self.pk)
                .aggregate(total=Sum('procent_z_patra'))
                .get('total')
            ) or 0
            if existing_total + self.procent_z_patra > 100:
                raise ValidationError(
                    {
                        'procent_z_patra': _(
                            "Součet procent v rámci stejného kroku a patra nesmí překročit 100 %."
                        )
                    }
                )

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        bedna_will_be_saved = self._state.adding or update_fields is None or 'bedna' in update_fields
        previous_bedna_id = None
        if bedna_will_be_saved and self.pk:
            previous_bedna_id = (
                type(self).objects
                .filter(pk=self.pk)
                .values_list('bedna_id', flat=True)
                .first()
            )

        bedna_added = (
            bedna_will_be_saved
            and self.bedna_id is not None
            and self.bedna_id != previous_bedna_id
        )
        super().save(*args, **kwargs)

        if not bedna_added or not self.krok_id:
            return

        typ_zarizeni = (
            SarzeKrok.objects
            .filter(pk=self.krok_id)
            .values_list('zarizeni__typ_zarizeni', flat=True)
            .first()
        )
        if typ_zarizeni != TypZarizeniChoice.NAKLADANI:
            return

        allowed_states = [
            state.value if hasattr(state, 'value') else state
            for state in STAV_BEDNY_PRO_NAVEZENI
        ]
        with transaction.atomic():
            bedna = Bedna.objects.select_for_update().filter(
                pk=self.bedna_id,
                stav_bedny__in=allowed_states,
            ).first()
            if bedna and (
                bedna.stav_bedny != StavBednyChoice.DO_ZPRACOVANI
                or bedna.pozice_id is not None
            ):
                bedna.stav_bedny = StavBednyChoice.DO_ZPRACOVANI
                bedna.pozice = None
                bedna.save(update_fields=['stav_bedny', 'pozice'])

    @property
    def prvni_pouziti(self):
        """
        True, pokud je tato bedna na daném zařízení poprvé použita v tomto kroku.
        Počítá se pouze pro zařízení typu VICEUCELOVKA.
        """
        if (
            not self.krok
            or not self.bedna
            or not self.krok.zarizeni
            or self.krok.zarizeni.typ_zarizeni != TypZarizeniChoice.VICEUCELOVKA
            or not self.krok.datum
            or not self.krok.zacatek
        ):
            return False

        same_krok_prior_qs = SarzeKrokBedna.objects.filter(
            krok_id=self.krok_id,
            bedna_id=self.bedna_id,
        )
        if self.pk:
            same_krok_prior_qs = same_krok_prior_qs.exclude(pk=self.pk)

        same_krok_prior_filter = Q(patro__lt=self.patro)
        if self.pk:
            same_krok_prior_filter |= Q(patro=self.patro, pk__lt=self.pk)

        if same_krok_prior_qs.filter(same_krok_prior_filter).exists():
            return False

        return not SarzeKrokBedna.objects.filter(
            bedna=self.bedna,
            krok__zarizeni=self.krok.zarizeni,
        ).exclude(krok_id=self.krok_id).filter(
            Q(krok__datum__lt=self.krok.datum)
            | Q(
                krok__datum=self.krok.datum,
                krok__zacatek__lt=self.krok.zacatek,
            )
            | Q(
                krok__datum=self.krok.datum,
                krok__zacatek=self.krok.zacatek,
                krok__poradi__lt=self.krok.poradi,
            )
        ).exists()


# Dočasný alias pro postupný refaktor dalších vrstev (admin/filtry/views/testy).
SarzeBedna = SarzeKrokBedna


class PriorityNotificationRecipient(models.Model):
    name = models.CharField(max_length=50, default='Výchozí příjemci', verbose_name='Název')
    users = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        related_name='priority_notification_recipients',
        blank=True,
        verbose_name='Uživatelé',
    )
    groups = models.ManyToManyField(
        Group,
        related_name='priority_notification_recipients',
        blank=True,
        verbose_name='Skupiny',
    )
    active = models.BooleanField(default=True, verbose_name='Aktivní')

    class Meta:
        verbose_name = 'Příjemci notifikací priority'
        verbose_name_plural = 'příjemci notifikací priority'

    def __str__(self):
        return self.name


class Notification(models.Model):
    class NotificationType(models.TextChoices):
        PRIORITA = 'PRIORITA', 'Změna priority'

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notifications',
        verbose_name='Příjemce',
    )
    zakazka = models.ForeignKey(
        'Zakazka',
        on_delete=models.CASCADE,
        related_name='priority_notifications',
        verbose_name='Zakázka',
    )
    bedna = models.ForeignKey(
        'Bedna',
        on_delete=models.CASCADE,
        related_name='priority_notifications',
        verbose_name='Bedna',
    )
    notif_type = models.CharField(
        max_length=20,
        choices=NotificationType.choices,
        default=NotificationType.PRIORITA,
        verbose_name='Typ notifikace',
    )
    message = models.CharField(max_length=255, verbose_name='Zpráva')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Vytvořeno')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='created_notifications',
        blank=True,
        null=True,
        verbose_name='Vytvořil',
    )
    ack_required = models.BooleanField(default=True, verbose_name='Vyžaduje potvrzení')
    ack_at = models.DateTimeField(blank=True, null=True, verbose_name='Potvrzeno')
    ack_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='acknowledged_notifications',
        blank=True,
        null=True,
        verbose_name='Potvrdil',
    )

    class Meta:
        verbose_name = 'Notifikace'
        verbose_name_plural = 'notifikace'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.recipient} - {self.message}"


class Rozpracovanost(models.Model):
    cas_zaznamu = models.DateTimeField(auto_now_add=True, verbose_name='Čas záznamu')
    bedny = models.ManyToManyField(
        'Bedna',
        through='RozpracovanostBednaSnapshot',
        related_name='rozpracovanost_zaznamy',
        verbose_name='Bedny',
    )

    class Meta:
        verbose_name = 'Rozpracovanost'
        verbose_name_plural = 'rozpracovanosti'
        ordering = ['-cas_zaznamu']

    def __str__(self):
        return f"{self.cas_zaznamu:%Y.%m.%d %H:%M} - {self.bedny.count()} beden"

    @property
    def pocet_beden(self):
        return self.bedny.count()


class RozpracovanostBednaSnapshot(models.Model):
    rozpracovanost = models.ForeignKey('Rozpracovanost', on_delete=models.CASCADE, related_name='snapshots', verbose_name='Rozpracovanost')
    bedna = models.ForeignKey('Bedna', on_delete=models.SET_NULL, null=True, related_name='rozpracovanost_snapshots', verbose_name='Bedna')
    stav_bedny = models.CharField(choices=StavBednyChoice.choices, max_length=2, verbose_name='Stav bedny')
    tryskat = models.CharField(choices=TryskaniChoice.choices, max_length=5, verbose_name='Tryskání')
    rovnat = models.CharField(choices=RovnaniChoice.choices, max_length=5, verbose_name='Rovnání')
    zinkovat = models.CharField(choices=ZinkovaniChoice.choices, max_length=5, verbose_name='Zinkování')

    class Meta:
        verbose_name = 'Snapshot rozpracovanosti'
        verbose_name_plural = 'snapshoty rozpracovanosti'
        unique_together = ('rozpracovanost', 'bedna')

    def __str__(self):
        return f"{self.rozpracovanost_id}: {self.bedna_id}"
