from decimal import Decimal

from django.contrib import admin
from django.contrib.admin.utils import flatten_fieldsets
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from orders.forms import CenaZinkovaniInlineFormSet
from orders.models import CenaZinkovani, Odberatel, Predpis, TypZinkovani


class CenyZinkovaniTests(SimpleTestCase):
    def test_nazev_typu_zobrazuje_tloustku_v_celych_mikronech(self):
        typ = TypZinkovani(popis='Zn', min_tloustka=Decimal('8.60'))
        self.assertEqual(str(typ), 'Zn · min. 9 µm')
        self.assertEqual(typ.min_tloustka, Decimal('8.60'))

    def test_navazujici_pasma_a_ruzna_pasma_podle_zinkovny(self):
        CenaZinkovaniInlineFormSet.overit_pasma([
            (1, Decimal('300'), None),
            (2, Decimal('0'), Decimal('400')),
            (1, Decimal('0'), Decimal('300')),
        ])

    def test_prekryv_vcetne_otevreneho_pasma(self):
        for horni_mez in (Decimal('300.1'), None):
            with self.subTest(horni_mez=horni_mez), self.assertRaisesMessage(ValidationError, 'překrývají'):
                CenaZinkovaniInlineFormSet.overit_pasma([
                    (1, Decimal('0'), horni_mez),
                    (1, Decimal('300'), Decimal('500')),
                ])

    def test_horni_hranice_musi_byt_vetsi_nez_dolni(self):
        for horni_mez in (Decimal('100'), Decimal('200')):
            with self.subTest(horni_mez=horni_mez), self.assertRaises(ValidationError) as error:
                CenaZinkovani(delka_min=Decimal('200'), delka_max=horni_mez).clean()
            self.assertIn('delka_max', error.exception.error_dict)

    def test_admin_nabizi_sazby_u_typu_a_volbu_typu_u_predpisu(self):
        typ_admin = admin.site._registry[TypZinkovani]
        predpis_admin = admin.site._registry[Predpis]
        self.assertIn(CenaZinkovani, [inline.model for inline in typ_admin.inlines])
        self.assertIn('typ_zinkovani', flatten_fieldsets(predpis_admin.fieldsets))

    def test_prehled_historie_ukaze_rozdil_sazby(self):
        model = CenaZinkovani.history.model
        predchozi = model(cena_za_kg=Decimal('0.4200'))
        aktualni = model(cena_za_kg=Decimal('0.4700'), history_type='~')
        aktualni._previous_history_record = predchozi

        zmeny = admin.site._registry[model].changes(aktualni)
        self.assertIn('Sazba (EUR/kg netto)', zmeny)
        self.assertIn('0.4200 → 0.4700', zmeny)


class HistorieCenZinkovaniAdminTests(TestCase):
    def test_uprava_starsi_sazby_zaznamena_puvodni_hodnoty_a_uzivatele(self):
        uzivatel = get_user_model().objects.create_superuser(username='nakup')
        self.client.force_login(uzivatel)
        typ = TypZinkovani.objects.create(popis='Zn', min_tloustka=Decimal('8'))
        zinkovna = Odberatel.objects.create(
            nazev='Zinkovna', zkraceny_nazev='Zinkovna', zkratka='CVP', nabizet_pro_zinkovani=True,
        )
        sazba = CenaZinkovani(typ_zinkovani=typ, zinkovna=zinkovna, delka_min=0, cena_za_kg=Decimal('0.4200'))
        sazba.save_without_historical_record()
        url_typu = reverse('admin:orders_typzinkovani_change', args=[typ.pk])
        url_historie = reverse('admin:orders_historicalcenazinkovani_changelist')
        self.assertContains(self.client.get(url_typu), f'{url_historie}?typ_zinkovani__id__exact={typ.pk}')

        data = {
            'popis': 'Zn', 'min_tloustka': '8', 'poznamka': '',
            'ceny-TOTAL_FORMS': '1', 'ceny-INITIAL_FORMS': '1', 'ceny-MIN_NUM_FORMS': '0', 'ceny-MAX_NUM_FORMS': '1000',
            'ceny-0-id': sazba.pk, 'ceny-0-zinkovna': zinkovna.pk, 'ceny-0-delka_min': '0',
            'ceny-0-delka_max': '', 'ceny-0-cena_za_kg': '0,4700', '_save': '1',
        }
        self.assertEqual(self.client.post(url_typu, data).status_code, 302)
        puvodni, upravena = sazba.history.order_by('history_date', 'history_id')
        self.assertEqual(puvodni.cena_za_kg, Decimal('0.4200'))
        self.assertIsNone(puvodni.history_user)
        self.assertIn('Původní stav', puvodni.history_change_reason)
        self.assertEqual(upravena.cena_za_kg, Decimal('0.4700'))
        self.assertEqual(upravena.history_user, uzivatel)
        self.assertEqual(upravena.history_type, '~')

        self.assertEqual(self.client.post(url_typu, {**data, 'ceny-0-DELETE': 'on'}).status_code, 302)
        self.assertFalse(CenaZinkovani.objects.filter(pk=sazba.pk).exists())
        self.assertEqual(sazba.history.count(), 3)
        self.assertEqual(sazba.history.first().history_type, '-')
        self.assertEqual(sazba.history.first().history_user, uzivatel)
        historie = self.client.get(url_historie, {'typ_zinkovani__id__exact': typ.pk})
        self.assertContains(historie, '0.4200 → 0.4700')
