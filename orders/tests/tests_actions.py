from django.test import TestCase, RequestFactory
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.admin.sites import AdminSite
from django.http import HttpResponse
from django.urls import reverse
from django.core.management import call_command
from django.db import IntegrityError
from django.template.loader import render_to_string

from decimal import Decimal
from unittest.mock import patch, Mock
from datetime import date, datetime, time
from zoneinfo import ZoneInfo
import csv
import io
import json

from orders.models import (
    Zakaznik, Kamion, Zakazka, Bedna, Predpis, TypHlavy,
    Odberatel, Pozice, PoziceZakazkaOrder, Rozpracovanost, RozpracovanostBednaSnapshot, Cena,
    Zarizeni, Sarze, SarzeKrok, SarzeKrokBedna, KontrolaBedny, MereniBedny, OdeslaniDoZinkovny,
)
from orders.choices import (
    KamionChoice,
    StavBednyChoice,
    RovnaniChoice,
    TryskaniChoice,
    TypZarizeniChoice,
    ZinkovaniChoice,
    STAV_BEDNY_ROZPRACOVANOST,
)
from orders import actions
from orders.admin import BednaAdmin
from orders.services.zinkovani_service import tisk_dl_zinkovny


class ActionsBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.factory = RequestFactory()
        User = get_user_model()
        cls.user = User.objects.create_superuser('admin', 'a@example.com', 'pass')
        cls.site = AdminSite()
        cls.zakaznik = Zakaznik.objects.create(
            nazev='Test',
            zkraceny_nazev='T',
            zkratka='EUR',
            ciselna_rada=100000,
            fakturovat_tryskani=True,
        )
        cls.odberatel = Odberatel.objects.create(
            nazev='O1', zkraceny_nazev='O1', zkratka='OD1'
        )
        cls.kamion_prijem = Kamion.objects.create(zakaznik=cls.zakaznik, datum=date.today())
        cls.kamion_vydej = Kamion.objects.create(
            zakaznik=cls.zakaznik,
            datum=date.today(),
            prijem_vydej=KamionChoice.VYDEJ,
            odberatel=cls.odberatel
        )
        cls.predpis = Predpis.objects.create(nazev='Predpis', skupina=1, zakaznik=cls.zakaznik)
        cls.typ_hlavy = TypHlavy.objects.create(nazev='SK', popis='popis')
        cls.zakazka = Zakazka.objects.create(
            kamion_prijem=cls.kamion_prijem,
            artikl='A1', prumer=1, delka=1,
            predpis=cls.predpis, typ_hlavy=cls.typ_hlavy,
            popis='p'
        )
        cls.bedna = Bedna.objects.create(zakazka=cls.zakazka, hmotnost=Decimal(1), tara=Decimal(1), mnozstvi=1, stav_bedny=StavBednyChoice.PRIJATO)

    def _create_bedna_in_state(self, state, *, rovnat=RovnaniChoice.ROVNA, tryskat=TryskaniChoice.CISTA, zinkovat=ZinkovaniChoice.NEZINKOVAT):
        kwargs = {
            'zakazka': self.zakazka,
            'hmotnost': Decimal('1.0'),
            'tara': Decimal('1.0'),
            'mnozstvi': 1,
            'stav_bedny': state,
            'rovnat': rovnat,
            'tryskat': tryskat,
            'zinkovat': zinkovat,
        }
        if state in {StavBednyChoice.K_NAVEZENI, StavBednyChoice.NAVEZENO}:
            pozice, _ = Pozice.objects.get_or_create(kod='Z', defaults={'kapacita': 10})
            kwargs['pozice'] = pozice
        return Bedna.objects.create(**kwargs)

    def _add_cena(self, zakaznik, predpis, *, cena_za_kg, cena_rovnani=None, cena_tryskani=None):
        cena = Cena.objects.create(
            popis='Test cena',
            zakaznik=zakaznik,
            delka_min=Decimal('0.0'),
            delka_max=Decimal('100.0'),
            cena_za_kg=Decimal(str(cena_za_kg)),
            cena_rovnani_za_kg=None if cena_rovnani is None else Decimal(str(cena_rovnani)),
            cena_tryskani_za_kg=None if cena_tryskani is None else Decimal(str(cena_tryskani)),
        )
        cena.predpis.add(predpis)
        return cena

    def get_request(self, method='get', data=None):
        req = getattr(self.factory, method)('/', data or {})
        req.user = self.user
        req.session = {}
        req._messages = FallbackStorage(req)
        return req
    

class DummyAdmin:
    def message_user(self, request, message, level=None):
        pass  # Dummy method to avoid errors in tests


class ActionsTests(ActionsBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.admin = DummyAdmin()

    # Helpers for tests that need to assert messages
    def _messaging_admin(self):
        from django.contrib import messages as dj_messages

        class _Admin:
            def message_user(self, request, message, level=None):
                dj_messages.add_message(request, level or dj_messages.INFO, message)

        return _Admin()


    def _messages_texts(self, request):
        return [m.message for m in list(request._messages)]

    @patch('orders.services.sarze_print_service.render_to_string', return_value='<html></html>')
    @patch('orders.services.sarze_print_service.HTML')
    def test_tisk_pruvodky_vruty_sarze_action_success(self, html_mock, render_mock):
        html_mock.return_value.write_pdf.return_value = b'%PDF-test'
        admin_obj = self._messaging_admin()
        request = self.get_request()
        nakladani = Zarizeni.objects.create(
            kod_zarizeni='NAK',
            nazev_zarizeni='Nakládání',
            zkraceny_nazev_zarizeni='Nakládání',
            typ_zarizeni=TypZarizeniChoice.NAKLADANI,
        )
        sarze = Sarze.objects.create(datum_zalozeni=date.today(), cislo_pripravku=1)
        krok = SarzeKrok.objects.create(
            sarze=sarze,
            poradi=1,
            datum=date.today(),
            zarizeni=nakladani,
            zacatek=time(6, 0),
            operator='Novak',
        )
        item = SarzeKrokBedna.objects.create(
            krok=krok,
            bedna=self.bedna,
            patro=1,
            procent_z_patra=100,
        )

        response = actions.tisk_pruvodky_vruty_sarze_action(
            admin_obj,
            request,
            Sarze.objects.filter(pk=sarze.pk),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertEqual(
            response['Content-Disposition'],
            f'inline; filename="sarze_{sarze.pk}_pruvodka_vruty.pdf"',
        )
        self.assertEqual(response.content, b'%PDF-test')
        render_mock.assert_called_once()
        context = render_mock.call_args.args[1]
        self.assertEqual(context['krok'], krok)
        self.assertIn(item, list(context['items']))
        html_mock.return_value.write_pdf.assert_called_once()

    def test_tisk_pruvodky_vruty_sarze_action_requires_single_sarze(self):
        admin_obj = self._messaging_admin()
        request = self.get_request()
        Sarze.objects.create(datum_zalozeni=date.today(), cislo_pripravku=1)
        Sarze.objects.create(datum_zalozeni=date.today(), cislo_pripravku=2)

        response = actions.tisk_pruvodky_vruty_sarze_action(admin_obj, request, Sarze.objects.all())

        self.assertIsNone(response)
        self.assertIn('Vyberte prosím právě jednu šarži.', self._messages_texts(request))

    def test_tisk_pruvodky_vruty_sarze_action_rejects_non_nakladani_first_step(self):
        admin_obj = self._messaging_admin()
        request = self.get_request()
        predehrev = Zarizeni.objects.create(
            kod_zarizeni='PRED',
            nazev_zarizeni='Předehřev',
            zkraceny_nazev_zarizeni='Předehřev',
            typ_zarizeni=TypZarizeniChoice.PREDEHREV,
        )
        sarze = Sarze.objects.create(datum_zalozeni=date.today(), cislo_pripravku=1)
        SarzeKrok.objects.create(
            sarze=sarze,
            poradi=1,
            datum=date.today(),
            zarizeni=predehrev,
            zacatek=time(6, 0),
            operator='Novak',
        )

        response = actions.tisk_pruvodky_vruty_sarze_action(
            admin_obj,
            request,
            Sarze.objects.filter(pk=sarze.pk),
        )

        self.assertIsNone(response)
        self.assertTrue(any('není pracoviště Nakládání' in message for message in self._messages_texts(request)))

    def test_tisk_pruvodky_vruty_sarze_action_rejects_sarze_without_vruty(self):
        admin_obj = self._messaging_admin()
        request = self.get_request()
        nakladani = Zarizeni.objects.create(
            kod_zarizeni='NAK',
            nazev_zarizeni='Nakládání',
            zkraceny_nazev_zarizeni='Nakládání',
            typ_zarizeni=TypZarizeniChoice.NAKLADANI,
        )
        sarze = Sarze.objects.create(datum_zalozeni=date.today(), cislo_pripravku=1)
        SarzeKrok.objects.create(
            sarze=sarze,
            poradi=1,
            datum=date.today(),
            zarizeni=nakladani,
            zacatek=time(6, 0),
            operator='Novak',
        )

        response = actions.tisk_pruvodky_vruty_sarze_action(
            admin_obj,
            request,
            Sarze.objects.filter(pk=sarze.pk),
        )

        self.assertIsNone(response)
        self.assertTrue(any('žádné vruty' in message for message in self._messages_texts(request)))

    @patch('orders.actions.render_to_string', return_value='<html></html>')
    @patch('orders.actions.finders.find', return_value=None)
    @patch('orders.actions.HTML')
    def test_tisk_rozpracovanost_action_success(self, html_mock, find_mock, render_mock):
        self.zakaznik.fakturovat_rovnani = True
        self.zakaznik.fakturovat_tryskani = True
        self.zakaznik.save(update_fields=['fakturovat_rovnani', 'fakturovat_tryskani'])

        cena = Cena.objects.create(
            popis='Test cena',
            zakaznik=self.zakaznik,
            delka_min=Decimal('0.0'),
            delka_max=Decimal('10.0'),
            cena_za_kg=Decimal('2.50'),
            cena_rovnani_za_kg=Decimal('1.20'),
            cena_tryskani_za_kg=Decimal('0.80'),
        )
        cena.predpis.add(self.predpis)

        self.zakazka.celozavit = True
        self.zakazka.popis = 'Popis 123'
        self.zakazka.save()

        self.bedna.hmotnost = Decimal('3.2')
        self.bedna.rovnat = RovnaniChoice.VYROVNANA
        self.bedna.tryskat = TryskaniChoice.OTRYSKANA
        self.bedna.fakturovat_rovnani = True
        self.bedna.fakturovat = True
        self.bedna.save(update_fields=['hmotnost', 'rovnat', 'tryskat', 'fakturovat', 'fakturovat_rovnani'])

        snapshot = Rozpracovanost.objects.create()
        RozpracovanostBednaSnapshot.objects.create(
            rozpracovanost=snapshot,
            bedna=self.bedna,
            stav_bedny=self.bedna.stav_bedny,
            tryskat=self.bedna.tryskat,
            rovnat=self.bedna.rovnat,
            zinkovat=self.bedna.zinkovat,
        )

        request = self.get_request('post')
        queryset = Rozpracovanost.objects.filter(pk=snapshot.pk)

        pdf_bytes = b'%PDF-1.4%'
        html_instance = html_mock.return_value
        html_instance.write_pdf.return_value = pdf_bytes

        response = actions.tisk_rozpracovanost_action(self.admin, request, queryset)

        self.assertIsNotNone(response)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, pdf_bytes)
        self.assertIn('application/pdf', response['Content-Type'])
        self.assertIn('rozpracovanost_', response['Content-Disposition'])

        render_mock.assert_called_once()
        html_instance.write_pdf.assert_called_once()
        find_mock.assert_called_once_with('orders/css/pdf_shared.css')

        context = render_mock.call_args[0][1]
        self.assertEqual(context['snapshot'], snapshot)
        self.assertEqual(context['prepared_by'], 'admin')
        self.assertEqual(len(context['sections']), 1)

        section = context['sections'][0]
        self.assertEqual(section['zakaznik'], self.zakaznik)
        self.assertTrue(section['zakaznik'].fakturovat_rovnani)
        self.assertTrue(section['zakaznik'].fakturovat_tryskani)
        self.assertEqual(section['sum_beden'], 1)
        self.assertEqual(section['sum_hmotnost'], Decimal('3.2').quantize(Decimal('0.1')))
        self.assertEqual(section['zakazky'][0]['artikl'], self.zakazka.artikl)
        self.assertNotIn('fakturovat_rovnani', section['zakazky'][0])
        self.assertNotIn('fakturovat_tryskani', section['zakazky'][0])
        self.assertEqual(section['zakazky'][0]['cena_netto'], Decimal('8.00'))
        self.assertEqual(section['zakazky'][0]['tryskani_pocet_beden'], 1)
        self.assertEqual(section['zakazky'][0]['tryskani_hmotnost'], Decimal('3.2').quantize(Decimal('0.1')))
        self.assertEqual(section['zakazky'][0]['tryskani_cena_kg'], Decimal('0.80'))
        self.assertEqual(section['zakazky'][0]['tryskani_cena_netto'], Decimal('2.56'))
        self.assertEqual(section['zakazky'][0]['rovnani_pocet_beden'], 1)
        self.assertEqual(section['zakazky'][0]['rovnani_hmotnost'], Decimal('3.2').quantize(Decimal('0.1')))
        self.assertEqual(section['zakazky'][0]['rovnani_cena_kg'], Decimal('1.20'))
        self.assertEqual(section['zakazky'][0]['rovnani_cena_netto'], Decimal('3.84'))
        self.assertEqual(section['sum_tryskani_hmotnost'], Decimal('3.2').quantize(Decimal('0.1')))
        self.assertEqual(section['sum_tryskani_beden'], 1)
        self.assertEqual(section['sum_tryskani_cena_kg'], Decimal('0.80'))
        self.assertEqual(section['sum_tryskani_cena_netto'], Decimal('2.56'))
        self.assertEqual(section['sum_rovnani_hmotnost'], Decimal('3.2').quantize(Decimal('0.1')))
        self.assertEqual(section['sum_rovnani_beden'], 1)
        self.assertEqual(section['sum_rovnani_cena_kg'], Decimal('1.20'))
        self.assertEqual(section['sum_rovnani_cena_netto'], Decimal('3.84'))
        self.assertEqual(section['sum_cena_netto'], Decimal('8.00'))

    @patch('orders.actions.render_to_string', return_value='<html></html>')
    @patch('orders.actions.finders.find', return_value=None)
    @patch('orders.actions.HTML')
    def test_tisk_rozpracovanost_action_ignores_non_fakturovat_bedny(self, html_mock, find_mock, render_mock):
        cena = Cena.objects.create(
            popis='Test cena',
            zakaznik=self.zakaznik,
            delka_min=Decimal('0.0'),
            delka_max=Decimal('10.0'),
            cena_za_kg=Decimal('2.50'),
        )
        cena.predpis.add(self.predpis)

        self.bedna.hmotnost = Decimal('2.0')
        self.bedna.fakturovat = True
        self.bedna.save(update_fields=['hmotnost', 'fakturovat'])

        nefakturovana = self._create_bedna_in_state(StavBednyChoice.PRIJATO)
        nefakturovana.hmotnost = Decimal('9.0')
        nefakturovana.fakturovat = False
        nefakturovana.save(update_fields=['hmotnost', 'fakturovat'])

        snapshot = Rozpracovanost.objects.create()
        RozpracovanostBednaSnapshot.objects.create(
            rozpracovanost=snapshot,
            bedna=self.bedna,
            stav_bedny=self.bedna.stav_bedny,
            tryskat=self.bedna.tryskat,
            rovnat=self.bedna.rovnat,
            zinkovat=self.bedna.zinkovat,
        )
        RozpracovanostBednaSnapshot.objects.create(
            rozpracovanost=snapshot,
            bedna=nefakturovana,
            stav_bedny=nefakturovana.stav_bedny,
            tryskat=nefakturovana.tryskat,
            rovnat=nefakturovana.rovnat,
            zinkovat=nefakturovana.zinkovat,
        )

        request = self.get_request('post')
        queryset = Rozpracovanost.objects.filter(pk=snapshot.pk)

        html_instance = html_mock.return_value
        html_instance.write_pdf.return_value = b'%PDF-1.4%'

        response = actions.tisk_rozpracovanost_action(self.admin, request, queryset)

        self.assertEqual(response.status_code, 200)
        context = render_mock.call_args[0][1]
        self.assertEqual(len(context['sections']), 1)
        section = context['sections'][0]
        self.assertEqual(section['sum_beden'], 1)
        self.assertEqual(section['sum_hmotnost'], Decimal('2.0'))
        self.assertEqual(len(section['zakazky']), 1)
        self.assertEqual(section['zakazky'][0]['pocet_beden'], 1)
        self.assertEqual(section['zakazky'][0]['hmotnost'], Decimal('2.0'))

    def test_tisk_rozpracovanost_action_requires_single_selection(self):
        admin_obj = self._messaging_admin()
        request = self.get_request('post')
        qset = Rozpracovanost.objects.none()

        response = actions.tisk_rozpracovanost_action(admin_obj, request, qset)

        self.assertIsNone(response)
        self.assertIn('Vyberte prosím právě jeden', ' '.join(self._messages_texts(request)))

    def test_tisk_rozpracovanost_action_no_bedny(self):
        admin_obj = self._messaging_admin()
        snapshot = Rozpracovanost.objects.create()
        request = self.get_request('post')

        response = actions.tisk_rozpracovanost_action(
            admin_obj,
            request,
            Rozpracovanost.objects.filter(pk=snapshot.pk),
        )

        self.assertIsNone(response)
        self.assertTrue(any('neobsahuje žádné bedny' in msg for msg in self._messages_texts(request)))

    def test_tisk_rozpracovanost_action_missing_data(self):
        orphan_zakazka = Zakazka.objects.create(
            kamion_prijem=self.kamion_prijem,
            artikl='OR1',
            prumer=Decimal('5.0'),
            delka=Decimal('5.0'),
            predpis=self.predpis,
            typ_hlavy=self.typ_hlavy,
            popis='Bez napojení',
        )

        orphan_zakazka.kamion_prijem = None
        with self.assertRaises(IntegrityError):
            orphan_zakazka.save(update_fields=['kamion_prijem'])

    @patch('orders.actions.render_to_string', return_value='<html></html>')
    @patch('orders.actions.finders.find', return_value=None)
    @patch('orders.actions.HTML')
    def test_tisk_rozpracovanost_action_warns_on_missing_pricing(self, html_mock, find_mock, render_mock):
        admin_obj = self._messaging_admin()

        unknown = Predpis.objects.create(nazev='Neznámý předpis', skupina=1, zakaznik=self.zakaznik)
        self.zakazka.predpis = unknown
        self.zakazka.save(update_fields=['predpis'])

        self.bedna.hmotnost = Decimal('2.0')
        self.bedna.fakturovat = True
        self.bedna.save(update_fields=['hmotnost', 'fakturovat'])

        snapshot = Rozpracovanost.objects.create()
        RozpracovanostBednaSnapshot.objects.create(
            rozpracovanost=snapshot,
            bedna=self.bedna,
            stav_bedny=self.bedna.stav_bedny,
            tryskat=self.bedna.tryskat,
            rovnat=self.bedna.rovnat,
            zinkovat=self.bedna.zinkovat,
        )

        request = self.get_request('post')
        queryset = Rozpracovanost.objects.filter(pk=snapshot.pk)

        html_instance = html_mock.return_value
        html_instance.write_pdf.return_value = b'%PDF-1.4%'

        response = actions.tisk_rozpracovanost_action(admin_obj, request, queryset)

        self.assertEqual(response.status_code, 200)

        context = render_mock.call_args[0][1]
        self.assertIn('pricing_warnings', context)
        self.assertTrue(context['pricing_warnings'])
        self.assertIn('chybí předpis', ' '.join(context['pricing_warnings']))

    def test_tisk_protokolu_kamionu_vydej_action_success(self):
        self.zakaznik.zkratka = 'SPX'
        self.zakaznik.save(update_fields=['zkratka'])
        self.kamion_vydej.cislo_dl = 'DL123'
        self.kamion_vydej.save()

        order = Zakazka.objects.create(
            kamion_prijem=self.kamion_prijem,
            kamion_vydej=self.kamion_vydej,
            artikl='ART1',
            prumer=10,
            delka=100,
            predpis=self.predpis,
            typ_hlavy=self.typ_hlavy,
            popis='Výdej',
            tvrdost_povrchu='720 HV',
            tvrdost_jadra='340 HV',
            ohyb='OK',
            krut='OK',
            hazeni='0,1 mm',
        )

        self.bedna.zakazka = order
        self.bedna.save(update_fields=['zakazka'])
        control = KontrolaBedny.objects.create(bedna=self.bedna, uvolneni='UV')
        for kind, value in (('tvrdost_povrchu', 350), ('tvrdost_jadra', 340), ('prohyb_po_tz', '0.1')):
            MereniBedny.objects.create(kontrola=control, typ_zkousky=kind, poradi=1, hodnota=value)

        request = self.get_request('post')
        queryset = Kamion.objects.filter(pk=self.kamion_vydej.pk)

        response = actions.tisk_protokolu_kamionu_vydej_action(self.admin, request, queryset)

        self.assertIsNotNone(response)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/protokol/kamion-vydej/', response.url)

    def test_tisk_protokolu_kamionu_vydej_action_requires_vydej(self):
        admin_obj = self._messaging_admin()
        request = self.get_request('post')
        queryset = Kamion.objects.filter(pk=self.kamion_prijem.pk)

        response = actions.tisk_protokolu_kamionu_vydej_action(admin_obj, request, queryset)

        self.assertIsNone(response)
        self.assertIn('Tisk protokolu je možný pouze pro kamiony výdej.', self._messages_texts(request))

    def test_tisk_protokolu_kamionu_vydej_action_requires_single_selection(self):
        extra_kamion = Kamion.objects.create(
            zakaznik=self.zakaznik,
            datum=date.today(),
            prijem_vydej=KamionChoice.VYDEJ,
        )

        admin_obj = self._messaging_admin()
        request = self.get_request('post')
        queryset = Kamion.objects.filter(pk__in=[self.kamion_vydej.pk, extra_kamion.pk])

        response = actions.tisk_protokolu_kamionu_vydej_action(admin_obj, request, queryset)

        self.assertIsNone(response)
        self.assertIn('Vyberte pouze jeden kamion.', self._messages_texts(request))

    @patch('orders.actions.utilita_tisk_dokumentace')
    def test_tisk_karet_beden_action(self, mock_util):
        mock_util.return_value = HttpResponse('ok')
        req = self.get_request()
        qs = Bedna.objects.all()
        resp = actions.tisk_karet_beden_action(self.admin, req, qs)
        mock_util.assert_called_once_with(self.admin, req, qs,
                                          'orders/karta_bedny/karta_bedny_eur.html', 'karty_beden_eur.pdf')
        self.assertIsInstance(resp, HttpResponse)

    def test_tisk_karet_beden_action_empty(self):
        resp = actions.tisk_karet_beden_action(self.admin, self.get_request(), Bedna.objects.none())
        self.assertIsNone(resp)

    @patch('orders.actions.utilita_tisk_dokumentace')
    def test_tisk_karet_kontroly_kvality_action(self, mock_util):
        mock_util.return_value = HttpResponse('ok')
        resp = actions.tisk_karet_kontroly_kvality_action(self.admin, self.get_request(), Bedna.objects.all())
        mock_util.assert_called_once()
        self.assertIsInstance(resp, HttpResponse)

    @patch('orders.actions.utilita_tisk_dokumentace_sablony')
    def test_tisk_karet_bedny_a_kontroly_action(self, mock_util):
        mock_util.return_value = HttpResponse('ok')
        req = self.get_request()
        qs = Bedna.objects.all()
        resp = actions.tisk_karet_bedny_a_kontroly_action(self.admin, req, qs)
        self.assertIsInstance(resp, HttpResponse)
        mock_util.assert_called_once_with(
            self.admin,
            req,
            qs,
            [
                'orders/karta_bedny/karta_bedny_eur.html',
                'orders/karta_kontroly_kvality/karta_kontroly_kvality_eur.html',
            ],
            'karty_bedny_a_kontroly_eur.pdf',
        )

    @patch('orders.actions.utilita_tisk_dokumentace')
    def test_tisk_karet_beden_action_rejects_unknown_predpis(self, mock_util):
        admin_obj = self._messaging_admin()
        self.bedna.hmotnost = Decimal('2.5')
        self.bedna.save(update_fields=['hmotnost'])
        self.assertGreater(self.bedna.hmotnost, 0)
        unknown = Predpis.objects.create(nazev='Neznámý předpis', skupina=1, zakaznik=self.zakaznik)
        self.zakazka.predpis = unknown
        self.zakazka.save(update_fields=['predpis'])

        req = self.get_request('post')
        qs = Bedna.objects.filter(id=self.bedna.id)
        resp = actions.tisk_karet_beden_action(admin_obj, req, qs)

        self.assertIsNone(resp)
        mock_util.assert_not_called()
        msgs = self._messages_texts(req)
        self.assertTrue(any('nelze provést' in m for m in msgs))

    @patch('orders.actions.utilita_tisk_dokumentace')
    def test_tisk_karet_beden_action_rejects_invalid_hmotnost(self, mock_util):
        admin_obj = self._messaging_admin()
        self.bedna.stav_bedny = StavBednyChoice.NEPRIJATO
        self.bedna.hmotnost = Decimal('0')
        self.bedna.save(update_fields=['stav_bedny', 'hmotnost'])
        self.assertLessEqual(self.bedna.hmotnost, 0)

        req = self.get_request('post')
        qs = Bedna.objects.filter(id=self.bedna.id)
        resp = actions.tisk_karet_beden_action(admin_obj, req, qs)

        self.assertIsNone(resp)
        mock_util.assert_not_called()
        msgs = self._messages_texts(req)
        self.assertTrue(any('nelze provést' in m for m in msgs))

    @patch('orders.actions.utilita_tisk_dokumentace')
    def test_tisk_karet_beden_action_reject_message_contains_bedna_details(self, mock_util):
        admin_obj = self._messaging_admin()

        self.bedna.stav_bedny = StavBednyChoice.NEPRIJATO
        self.bedna.hmotnost = Decimal('0')
        self.bedna.save(update_fields=['stav_bedny', 'hmotnost'])

        unknown = Predpis.objects.create(nazev='Neznámý předpis', skupina=1, zakaznik=self.zakaznik)
        zakazka_unknown = Zakazka.objects.create(
            kamion_prijem=self.kamion_prijem,
            artikl='A2',
            prumer=1,
            delka=1,
            predpis=unknown,
            typ_hlavy=self.typ_hlavy,
            popis='p2',
        )
        bedna_unknown = Bedna.objects.create(
            zakazka=zakazka_unknown,
            hmotnost=Decimal('1'),
            tara=Decimal('1'),
            mnozstvi=1,
            stav_bedny=StavBednyChoice.NEPRIJATO,
        )

        req = self.get_request('post')
        qs = Bedna.objects.filter(id__in=[self.bedna.id, bedna_unknown.id])
        resp = actions.tisk_karet_beden_action(admin_obj, req, qs)

        self.assertIsNone(resp)
        mock_util.assert_not_called()
        msgs = self._messages_texts(req)
        joined = ' | '.join(str(msg) for msg in msgs)
        self.assertIn(str(self.bedna.cislo_bedny), joined)
        self.assertIn('neplatná hmotnost', joined)
        self.assertIn(str(bedna_unknown.cislo_bedny), joined)
        self.assertIn('neplatný předpis', joined)

    @patch('orders.actions.utilita_tisk_dokumentace')
    def test_tisk_karet_kontroly_kvality_action_rejects_unknown_predpis(self, mock_util):
        admin_obj = self._messaging_admin()
        self.bedna.hmotnost = Decimal('2.5')
        self.bedna.save(update_fields=['hmotnost'])
        self.assertGreater(self.bedna.hmotnost, 0)
        unknown = Predpis.objects.create(nazev='Neznámý předpis', skupina=1, zakaznik=self.zakaznik)
        self.zakazka.predpis = unknown
        self.zakazka.save(update_fields=['predpis'])

        req = self.get_request('post')
        qs = Bedna.objects.filter(id=self.bedna.id)
        resp = actions.tisk_karet_kontroly_kvality_action(admin_obj, req, qs)

        self.assertIsNone(resp)
        mock_util.assert_not_called()
        msgs = self._messages_texts(req)
        self.assertTrue(any('nelze provést' in m for m in msgs))

    @patch('orders.actions.utilita_tisk_dokumentace')
    def test_tisk_karet_kontroly_kvality_action_rejects_invalid_hmotnost(self, mock_util):
        admin_obj = self._messaging_admin()
        self.bedna.stav_bedny = StavBednyChoice.NEPRIJATO
        self.bedna.hmotnost = Decimal('0')
        self.bedna.save(update_fields=['stav_bedny', 'hmotnost'])
        self.assertLessEqual(self.bedna.hmotnost, 0)

        req = self.get_request('post')
        qs = Bedna.objects.filter(id=self.bedna.id)
        resp = actions.tisk_karet_kontroly_kvality_action(admin_obj, req, qs)

        self.assertIsNone(resp)
        mock_util.assert_not_called()
        msgs = self._messages_texts(req)
        self.assertTrue(any('nelze provést' in m for m in msgs))

    @patch('orders.actions.utilita_tisk_dokumentace_sablony')
    def test_tisk_karet_bedny_a_kontroly_action_rejects_unknown_predpis(self, mock_util):
        admin_obj = self._messaging_admin()
        self.bedna.hmotnost = Decimal('2.5')
        self.bedna.save(update_fields=['hmotnost'])
        self.assertGreater(self.bedna.hmotnost, 0)
        unknown = Predpis.objects.create(nazev='Neznámý předpis', skupina=1, zakaznik=self.zakaznik)
        self.zakazka.predpis = unknown
        self.zakazka.save(update_fields=['predpis'])

        req = self.get_request('post')
        qs = Bedna.objects.filter(id=self.bedna.id)
        resp = actions.tisk_karet_bedny_a_kontroly_action(admin_obj, req, qs)

        self.assertIsNone(resp)
        mock_util.assert_not_called()
        msgs = self._messages_texts(req)
        self.assertTrue(any('nelze provést' in m for m in msgs))

    @patch('orders.actions.utilita_tisk_dokumentace_sablony')
    def test_tisk_karet_bedny_a_kontroly_action_rejects_invalid_hmotnost(self, mock_util):
        admin_obj = self._messaging_admin()
        self.bedna.stav_bedny = StavBednyChoice.NEPRIJATO
        self.bedna.hmotnost = Decimal('0')
        self.bedna.save(update_fields=['stav_bedny', 'hmotnost'])
        self.assertLessEqual(self.bedna.hmotnost, 0)

        req = self.get_request('post')
        qs = Bedna.objects.filter(id=self.bedna.id)
        resp = actions.tisk_karet_bedny_a_kontroly_action(admin_obj, req, qs)

        self.assertIsNone(resp)
        mock_util.assert_not_called()
        msgs = self._messages_texts(req)
        self.assertTrue(any('nelze provést' in m for m in msgs))

    @patch('orders.actions.expedice_zakazek_do_noveho_kamionu')
    @patch('orders.actions.utilita_kontrola_zakazek')
    def test_expedice_zakazek_action(self, mock_kontrola, mock_expedice):
        data = {'apply': '1', 'odberatel': self.odberatel.id}
        req = self.get_request('post', data)
        mock_expedice.return_value = Mock(created_kamiony=[self.kamion_vydej.cislo_dl])
        qs = Zakazka.objects.all()
        resp = actions.expedice_zakazek_action(self.admin, req, qs)
        self.assertIsNone(resp)
        mock_expedice.assert_called_once()

    def test_expedice_zakazek_action_empty(self):
        resp = actions.expedice_zakazek_action(self.admin, self.get_request('post'), Zakazka.objects.none())
        self.assertIsNone(resp)

    @patch('orders.actions.utilita_expedice_zakazek')
    @patch('orders.actions.utilita_kontrola_zakazek')
    def test_expedice_zakazek_kamion_action(self, mock_kontrola, mock_expedice):
        data = {'apply': '1', 'kamion': self.kamion_vydej.id}
        req = self.get_request('post', data)
        qs = Zakazka.objects.all()
        resp = actions.expedice_zakazek_kamion_action(self.admin, req, qs)
        self.assertIsNone(resp)
        mock_expedice.assert_called_with(self.admin, req, qs, self.kamion_vydej)

    @patch('orders.actions.expedice_beden_do_noveho_kamionu')
    def test_expedice_beden_action_success(self, mock_expedice):
        self.bedna.stav_bedny = StavBednyChoice.K_EXPEDICI
        self.bedna.rovnat = RovnaniChoice.ROVNA
        self.bedna.tryskat = TryskaniChoice.CISTA
        self.bedna.save()
        data = {'apply': '1', 'odberatel': self.odberatel.id}
        req = self.get_request('post', data)
        qs = Bedna.objects.filter(id=self.bedna.id)
        mock_expedice.return_value = Mock(created_kamiony=[self.kamion_vydej.cislo_dl])
        resp = actions.expedice_beden_action(self.admin, req, qs)
        self.assertIsNone(resp)
        mock_expedice.assert_called_once()

    @patch('orders.actions.Kamion.objects.create')
    @patch('orders.actions.utilita_expedice_beden')
    def test_expedice_beden_action_pouze_komplet_must_select_all(self, mock_expedice, mock_create):
        admin_obj = self._messaging_admin()
        self.zakaznik.pouze_komplet = True
        self.zakaznik.save()
        # Přidej druhou bednu v K_EXPEDICI a vyber jen jednu
        self.bedna.stav_bedny = StavBednyChoice.K_EXPEDICI
        self.bedna.save()
        self._create_bedna_in_state(StavBednyChoice.K_EXPEDICI)

        data = {'apply': '1', 'odberatel': self.odberatel.id}
        req = self.get_request('post', data)
        qs = Bedna.objects.filter(id=self.bedna.id)  # jen jedna z více
        resp = actions.expedice_beden_action(admin_obj, req, qs)
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('musí být expedována celá' in m for m in msgs))
        mock_create.assert_not_called()
        mock_expedice.assert_not_called()

    def test_expedice_beden_action_partial_selection_moves_rest(self):
        admin_obj = self._messaging_admin()
        b1 = self._create_bedna_in_state(StavBednyChoice.K_EXPEDICI)
        b2 = self._create_bedna_in_state(StavBednyChoice.K_EXPEDICI)
        b3 = self._create_bedna_in_state(StavBednyChoice.K_EXPEDICI)

        data = {'apply': '1', 'odberatel': self.odberatel.id}
        req = self.get_request('post', data)
        qs = Bedna.objects.filter(id__in=[b1.id])

        with patch('orders.actions.Kamion.objects.create', return_value=self.kamion_vydej):
            actions.expedice_beden_action(admin_obj, req, qs)

        b1.refresh_from_db()
        b2.refresh_from_db()
        b3.refresh_from_db()
        self.zakazka.refresh_from_db()

        self.assertEqual(b1.stav_bedny, StavBednyChoice.EXPEDOVANO)
        self.assertEqual(b2.stav_bedny, StavBednyChoice.K_EXPEDICI)
        self.assertEqual(b3.stav_bedny, StavBednyChoice.K_EXPEDICI)
        self.assertIsNone(self.zakazka.kamion_vydej)
        self.assertFalse(self.zakazka.expedovano)

        nove_zakazky = Zakazka.objects.exclude(id=self.zakazka.id)
        self.assertTrue(nove_zakazky.exists())
        nova = nove_zakazky.latest('id')
        self.assertEqual(b1.zakazka, nova)
        self.assertEqual(b2.zakazka, self.zakazka)
        self.assertEqual(b3.zakazka, self.zakazka)
        self.assertEqual(nova.puvodni_zakazka, self.zakazka)
        self.assertTrue(nova.expedovano)
        self.assertEqual(nova.kamion_vydej, self.kamion_vydej)

    def test_expedice_zakazek_action_sets_puvodni_zakazka_on_split(self):
        admin_obj = self._messaging_admin()

        # připrav zakázku: jedna bedna k expedici, ostatní nikoliv => vznikne nová zakázka
        expedovana = self._create_bedna_in_state(StavBednyChoice.K_EXPEDICI)
        neexpedovatelna = self._create_bedna_in_state(
            StavBednyChoice.PRIJATO,
            rovnat=RovnaniChoice.NEZADANO,
            tryskat=TryskaniChoice.NEZADANO,
        )

        data = {'apply': '1', 'odberatel': self.odberatel.id}
        req = self.get_request('post', data)

        with patch('orders.actions.Kamion.objects.create', return_value=self.kamion_vydej):
            actions.expedice_zakazek_action(admin_obj, req, Zakazka.objects.filter(id=self.zakazka.id))

        neexpedovatelna.refresh_from_db()
        expedovana.refresh_from_db()

        puvodni = Zakazka.objects.get(id=self.zakazka.id)
        nova = Zakazka.objects.exclude(id=puvodni.id).latest('id')

        self.assertEqual(neexpedovatelna.zakazka, puvodni)
        self.assertEqual(expedovana.zakazka, nova)
        self.assertEqual(expedovana.stav_bedny, StavBednyChoice.EXPEDOVANO)
        self.assertEqual(nova.puvodni_zakazka, puvodni)
        self.assertEqual(nova.kamion_vydej, self.kamion_vydej)
        self.assertTrue(nova.expedovano)
        self.assertIsNone(puvodni.kamion_vydej)
        self.assertFalse(puvodni.expedovano)

    @patch('orders.actions.utilita_expedice_beden')
    def test_expedice_beden_kamion_action_success(self, mock_expedice):
        self.bedna.stav_bedny = StavBednyChoice.K_EXPEDICI
        self.bedna.rovnat = RovnaniChoice.ROVNA
        self.bedna.tryskat = TryskaniChoice.CISTA
        self.bedna.save()

        data = {'apply': '1', 'kamion': self.kamion_vydej.id}
        req = self.get_request('post', data)
        qs = Bedna.objects.filter(id=self.bedna.id)

        resp = actions.expedice_beden_kamion_action(self.admin, req, qs)

        self.assertIsNone(resp)
        mock_expedice.assert_called_once_with(self.admin, req, qs, self.kamion_vydej)

    @patch('orders.actions.utilita_expedice_beden')
    def test_expedice_beden_kamion_action_requires_single_customer(self, mock_expedice):
        admin_obj = self._messaging_admin()
        self.bedna.stav_bedny = StavBednyChoice.K_EXPEDICI
        self.bedna.rovnat = RovnaniChoice.ROVNA
        self.bedna.tryskat = TryskaniChoice.CISTA
        self.bedna.save()

        druhy_zakaznik = Zakaznik.objects.create(
            nazev='Druhy',
            zkraceny_nazev='D2',
            zkratka='DRU',
            ciselna_rada=200000,
        )
        druhy_kamion_prijem = Kamion.objects.create(zakaznik=druhy_zakaznik, datum=date.today())
        druha_zakazka = Zakazka.objects.create(
            kamion_prijem=druhy_kamion_prijem,
            artikl='B1',
            prumer=1,
            delka=1,
            predpis=self.predpis,
            typ_hlavy=self.typ_hlavy,
            popis='p',
        )
        druha_bedna = Bedna.objects.create(
            zakazka=druha_zakazka,
            hmotnost=Decimal('1.0'),
            tara=Decimal('1.0'),
            mnozstvi=1,
            stav_bedny=StavBednyChoice.K_EXPEDICI,
            rovnat=RovnaniChoice.ROVNA,
            tryskat=TryskaniChoice.CISTA,
        )

        data = {'apply': '1', 'kamion': self.kamion_vydej.id}
        req = self.get_request('post', data)
        qs = Bedna.objects.filter(id__in=[self.bedna.id, druha_bedna.id])

        resp = actions.expedice_beden_kamion_action(admin_obj, req, qs)

        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('musí patřit jednomu zákazníkovi' in m for m in msgs))
        mock_expedice.assert_not_called()

    @patch('orders.actions.utilita_expedice_beden')
    def test_expedice_beden_kamion_action_pouze_komplet_must_select_all(self, mock_expedice):
        admin_obj = self._messaging_admin()
        self.zakaznik.pouze_komplet = True
        self.zakaznik.save()
        self.bedna.stav_bedny = StavBednyChoice.K_EXPEDICI
        self.bedna.rovnat = RovnaniChoice.ROVNA
        self.bedna.tryskat = TryskaniChoice.CISTA
        self.bedna.save()
        self._create_bedna_in_state(
            StavBednyChoice.K_EXPEDICI,
            rovnat=RovnaniChoice.ROVNA,
            tryskat=TryskaniChoice.CISTA,
        )

        data = {'apply': '1', 'kamion': self.kamion_vydej.id}
        req = self.get_request('post', data)
        qs = Bedna.objects.filter(id=self.bedna.id)

        resp = actions.expedice_beden_kamion_action(admin_obj, req, qs)

        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('musí být expedována celá' in m for m in msgs))
        mock_expedice.assert_not_called()

    @patch('orders.actions.utilita_tisk_dokumentace')
    def test_tisk_karet_beden_zakazek_action(self, mock_util):
        mock_util.return_value = HttpResponse('ok')
        resp = actions.tisk_karet_beden_zakazek_action(self.admin, self.get_request(), Zakazka.objects.all())
        self.assertIsInstance(resp, HttpResponse)

    @patch('orders.actions.utilita_tisk_dokumentace')
    def test_tisk_karet_kontroly_kvality_zakazek_action(self, mock_util):
        mock_util.return_value = HttpResponse('ok')
        resp = actions.tisk_karet_kontroly_kvality_zakazek_action(self.admin, self.get_request(), Zakazka.objects.all())
        self.assertIsInstance(resp, HttpResponse)

    def test_vratit_zakazky_z_expedice_action_restore_current(self):
        self.zakazka.expedovano = True
        self.zakazka.kamion_vydej = self.kamion_vydej
        self.zakazka.save()
        self.bedna.stav_bedny = StavBednyChoice.EXPEDOVANO
        self.bedna.save()

        actions.vratit_zakazky_z_expedice_action(self.admin, self.get_request('post'), Zakazka.objects.all())

        self.zakazka.refresh_from_db()
        self.bedna.refresh_from_db()
        self.assertFalse(self.zakazka.expedovano)
        self.assertIsNone(self.zakazka.kamion_vydej)
        self.assertEqual(self.bedna.stav_bedny, StavBednyChoice.K_EXPEDICI)

    def test_vratit_zakazky_z_expedice_action_requires_all_bedny_expedovano(self):
        admin_obj = self._messaging_admin()
        self.zakazka.expedovano = True
        self.zakazka.kamion_vydej = self.kamion_vydej
        self.zakazka.save()
        # bedna zůstane v jiném stavu -> akce musí skončit chybou
        req = self.get_request('post')

        actions.vratit_zakazky_z_expedice_action(admin_obj, req, Zakazka.objects.filter(id=self.zakazka.id))

        msgs = self._messages_texts(req)
        self.assertTrue(any('nejsou ve stavu EXPEDOVANO' in m for m in msgs))
        self.zakazka.refresh_from_db()
        self.assertTrue(self.zakazka.expedovano)
        self.assertEqual(self.zakazka.kamion_vydej, self.kamion_vydej)

    def test_vratit_zakazky_z_expedice_action_move_to_original_and_delete(self):
        admin_obj = self._messaging_admin()

        puvodni = Zakazka.objects.create(
            kamion_prijem=self.kamion_prijem,
            artikl='P1',
            prumer=1,
            delka=1,
            predpis=self.predpis,
            typ_hlavy=self.typ_hlavy,
            popis='puvodni',
        )

        oddelena = Zakazka.objects.create(
            kamion_prijem=self.kamion_prijem,
            puvodni_zakazka=puvodni,
            artikl='O1',
            prumer=1,
            delka=1,
            predpis=self.predpis,
            typ_hlavy=self.typ_hlavy,
            popis='oddelena',
            expedovano=True,
            kamion_vydej=self.kamion_vydej,
        )

        bedna_oddelena = Bedna.objects.create(
            zakazka=oddelena,
            hmotnost=Decimal('1.0'),
            tara=Decimal('1.0'),
            mnozstvi=1,
            stav_bedny=StavBednyChoice.EXPEDOVANO,
        )

        req = self.get_request('post')
        actions.vratit_zakazky_z_expedice_action(admin_obj, req, Zakazka.objects.filter(id=oddelena.id))

        msgs = self._messages_texts(req)
        self.assertTrue(any('Úspěšně vráceno z expedice' in m for m in msgs))
        self.assertFalse(Zakazka.objects.filter(id=oddelena.id).exists())

        bedna_oddelena.refresh_from_db()
        self.assertEqual(bedna_oddelena.zakazka, puvodni)
        self.assertEqual(bedna_oddelena.stav_bedny, StavBednyChoice.K_EXPEDICI)
        puvodni.refresh_from_db()
        self.assertFalse(puvodni.expedovano)

    def test_import_kamionu_action(self):
        kamion = Kamion.objects.create(zakaznik=self.zakaznik, datum=date.today())
        resp = actions.import_kamionu_action(self.site, self.get_request('post'), Kamion.objects.filter(id=kamion.id))
        self.assertIsNotNone(resp)

    def test_import_kamionu_action_multiple_selected_error(self):
        admin_obj = self._messaging_admin()
        k1 = Kamion.objects.create(zakaznik=self.zakaznik, datum=date.today())
        k2 = Kamion.objects.create(zakaznik=self.zakaznik, datum=date.today())
        req = self.get_request('post')
        resp = actions.import_kamionu_action(admin_obj, req, Kamion.objects.filter(id__in=[k1.id, k2.id]))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('Vyber pouze jeden kamion' in m for m in msgs))

    def test_import_kamionu_action_not_prijem_error(self):
        admin_obj = self._messaging_admin()
        req = self.get_request('post')
        resp = actions.import_kamionu_action(admin_obj, req, Kamion.objects.filter(id=self.kamion_vydej.id))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('Import je možný pouze pro kamiony příjem' in m for m in msgs))

    def test_import_kamionu_action_has_orders_error(self):
        admin_obj = self._messaging_admin()
        req = self.get_request('post')
        resp = actions.import_kamionu_action(admin_obj, req, Kamion.objects.filter(id=self.kamion_prijem.id))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('Kamion již obsahuje zakázky' in m for m in msgs))

    @patch('orders.actions.utilita_tisk_dl_a_proforma_faktury')
    def test_tisk_dodaciho_listu_kamionu_action(self, mock_util):
        resp = actions.tisk_dodaciho_listu_kamionu_action(self.site, self.get_request(), Kamion.objects.filter(id=self.kamion_vydej.id))
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/dodaci-list/kamion-vydej/', resp.url)

    def test_tisk_dodaciho_listu_kamionu_action_not_vydej_error(self):
        admin_obj = self._messaging_admin()
        req = self.get_request('get')
        resp = actions.tisk_dodaciho_listu_kamionu_action(admin_obj, req, Kamion.objects.filter(id=self.kamion_prijem.id))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('Tisk DL je možný pouze pro kamiony výdej' in m for m in msgs))

    @patch('orders.actions.utilita_tisk_dl_a_proforma_faktury')
    def test_tisk_proforma_faktury_kamionu_action(self, mock_util):
        self._add_cena(
            self.zakaznik,
            self.predpis,
            cena_za_kg='2.50',
            cena_tryskani='0.80',
        )
        self.zakazka.kamion_vydej = self.kamion_vydej
        self.zakazka.save()
        resp = actions.tisk_proforma_faktury_kamionu_action(self.site, self.get_request(), Kamion.objects.filter(id=self.kamion_vydej.id))
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/proforma/kamion-vydej/', resp.url)

    def test_tisk_proforma_faktury_kamionu_action_not_vydej_error(self):
        admin_obj = self._messaging_admin()
        req = self.get_request('get')
        resp = actions.tisk_proforma_faktury_kamionu_action(admin_obj, req, Kamion.objects.filter(id=self.kamion_prijem.id))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('Tisk proforma faktury je možný pouze pro kamiony výdej' in m for m in msgs))

    def test_tisk_proforma_faktury_kamionu_action_missing_pricing_error(self):
        admin_obj = self._messaging_admin()
        self.zakazka.kamion_vydej = self.kamion_vydej
        self.zakazka.save()
        req = self.get_request('get')
        resp = actions.tisk_proforma_faktury_kamionu_action(admin_obj, req, Kamion.objects.filter(id=self.kamion_vydej.id))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('nenalezena cena pro předpis' in m for m in msgs))

    def test_tisk_proforma_faktury_kamionu_action_missing_rovnani_error(self):
        admin_obj = self._messaging_admin()
        zak_rot = Zakaznik.objects.create(
            nazev='ROT s.r.o.',
            zkraceny_nazev='ROT',
            zkratka='ROT',
            ciselna_rada=200000,
            fakturovat_rovnani=True,
        )
        kamion_prijem_rot = Kamion.objects.create(zakaznik=zak_rot, datum=date.today())
        kamion_vydej_rot = Kamion.objects.create(
            zakaznik=zak_rot,
            datum=date.today(),
            prijem_vydej=KamionChoice.VYDEJ,
        )
        predpis_rot = Predpis.objects.create(nazev='Predpis ROT', skupina=1, zakaznik=zak_rot)
        zakazka_rot = Zakazka.objects.create(
            kamion_prijem=kamion_prijem_rot,
            kamion_vydej=kamion_vydej_rot,
            artikl='ROT-1',
            prumer=Decimal('1.0'),
            delka=Decimal('1.0'),
            predpis=predpis_rot,
            typ_hlavy=self.typ_hlavy,
            popis='rot',
        )
        self._add_cena(
            zak_rot,
            predpis_rot,
            cena_za_kg='5.00',
            cena_rovnani='0.00',
        )
        Bedna.objects.create(
            zakazka=zakazka_rot, hmotnost=Decimal('1.0'),
            fakturovat_rovnani=True, rovnat=RovnaniChoice.VYROVNANA,
        )

        req = self.get_request('get')
        resp = actions.tisk_proforma_faktury_kamionu_action(
            admin_obj,
            req,
            Kamion.objects.filter(id=kamion_vydej_rot.id),
        )
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('cena rovnání' in m for m in msgs))

    @patch('orders.actions.utilita_tisk_dl_a_proforma_faktury')
    def test_tisk_prehledu_zakazek_kamionu_action(self, mock_util):
        mock_util.return_value = HttpResponse('ok')
        req = self.get_request()
        resp = actions.tisk_prehledu_zakazek_kamionu_action(
            self.admin,
            req,
            Kamion.objects.filter(id=self.kamion_prijem.id),
        )

        self.assertIsInstance(resp, HttpResponse)
        mock_util.assert_called_once()
        args, _ = mock_util.call_args
        self.assertEqual(args[0], self.admin)
        self.assertEqual(args[1], req)
        self.assertEqual(args[2], self.kamion_prijem)
        self.assertEqual(args[3], 'orders/prehled_zakazek.html')
        self.assertTrue(args[4].startswith('prehled_zakazek_'))

    def test_tisk_prehledu_zakazek_kamionu_action_wrong_direction_error(self):
        admin_obj = self._messaging_admin()
        req = self.get_request('get')
        resp = actions.tisk_prehledu_zakazek_kamionu_action(
            admin_obj,
            req,
            Kamion.objects.filter(id=self.kamion_vydej.id),
        )
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('Tisk přehledu zakázek je možný pouze pro kamiony příjem' in m for m in msgs))

    def test_tisk_prehledu_zakazek_kamionu_action_neprijato_error(self):
        admin_obj = self._messaging_admin()
        req = self.get_request('get')
        self.bedna.stav_bedny = StavBednyChoice.NEPRIJATO
        self.bedna.save(update_fields=['stav_bedny'])
        resp = actions.tisk_prehledu_zakazek_kamionu_action(
            admin_obj,
            req,
            Kamion.objects.filter(id=self.kamion_prijem.id),
        )
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('Některé bedny v označeném kamionu nejsou přijaty' in m for m in msgs))

    def test_tisk_prehledu_zakazek_kamionu_action_no_bedny_error(self):
        admin_obj = self._messaging_admin()
        empty_kamion = Kamion.objects.create(zakaznik=self.zakaznik, datum=date.today(), prijem_vydej=KamionChoice.PRIJEM)
        req = self.get_request('get')
        resp = actions.tisk_prehledu_zakazek_kamionu_action(
            admin_obj,
            req,
            Kamion.objects.filter(id=empty_kamion.id),
        )
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('V označeném kamionu nejsou žádné bedny' in m for m in msgs))

    @patch('orders.actions.utilita_tisk_dl_a_proforma_faktury')
    def test_tisk_karty_kontroly_prohybu_kamionu_action(self, mock_util):
        mock_util.return_value = HttpResponse('ok')
        req = self.get_request()
        resp = actions.tisk_karty_kontroly_prohybu_kamionu_action(
            self.admin,
            req,
            Kamion.objects.filter(id=self.kamion_prijem.id),
        )

        self.assertIsInstance(resp, HttpResponse)
        mock_util.assert_called_once()
        args, _ = mock_util.call_args
        self.assertEqual(args[0], self.admin)
        self.assertEqual(args[1], req)
        self.assertEqual(args[2], self.kamion_prijem)
        self.assertEqual(args[3], 'orders/karta_kontroly_prohybu.html')
        self.assertTrue(args[4].startswith('karta_kontroly_prohybu_'))

    @patch('orders.actions.utilita_tisk_dl_a_proforma_faktury')
    def test_tisk_karty_kontroly_prohybu_kamionu_action_uses_spx_template(self, mock_util):
        mock_util.return_value = HttpResponse('ok')
        spx = Zakaznik.objects.create(
            nazev='SPAX',
            zkraceny_nazev='SPX',
            zkratka='SPX',
            ciselna_rada=300000,
        )
        kamion = Kamion.objects.create(
            zakaznik=spx,
            datum=date.today(),
            prijem_vydej=KamionChoice.PRIJEM,
        )
        zakazka = Zakazka.objects.create(
            kamion_prijem=kamion,
            artikl='SPX-1',
            prumer=1,
            delka=1,
            predpis=self.predpis,
            typ_hlavy=self.typ_hlavy,
            popis='spx',
        )
        Bedna.objects.create(
            zakazka=zakazka,
            hmotnost=Decimal('1.0'),
            tara=Decimal('1.0'),
            mnozstvi=1,
            stav_bedny=StavBednyChoice.PRIJATO,
        )
        req = self.get_request()

        resp = actions.tisk_karty_kontroly_prohybu_kamionu_action(
            self.admin,
            req,
            Kamion.objects.filter(id=kamion.id),
        )

        self.assertIsInstance(resp, HttpResponse)
        mock_util.assert_called_once()
        args, _ = mock_util.call_args
        self.assertEqual(args[2], kamion)
        self.assertEqual(args[3], 'orders/karta_kontroly_prohybu_spx.html')
        self.assertTrue(args[4].endswith('_SPX.pdf'))

    def test_tisk_karty_kontroly_prohybu_kamionu_action_multiple_selection_error(self):
        admin_obj = self._messaging_admin()
        req = self.get_request('get')
        resp = actions.tisk_karty_kontroly_prohybu_kamionu_action(
            admin_obj,
            req,
            Kamion.objects.filter(id__in=[self.kamion_prijem.id, self.kamion_vydej.id]),
        )

        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('Vyberte pouze jeden kamion' in m for m in msgs))

    def test_tisk_karty_kontroly_prohybu_kamionu_action_wrong_direction_error(self):
        admin_obj = self._messaging_admin()
        req = self.get_request('get')
        resp = actions.tisk_karty_kontroly_prohybu_kamionu_action(
            admin_obj,
            req,
            Kamion.objects.filter(id=self.kamion_vydej.id),
        )

        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('prohybu' in m and 'kamiony' in m for m in msgs))

    def test_tisk_karty_kontroly_prohybu_kamionu_action_no_bedny_error(self):
        admin_obj = self._messaging_admin()
        empty_kamion = Kamion.objects.create(
            zakaznik=self.zakaznik,
            datum=date.today(),
            prijem_vydej=KamionChoice.PRIJEM,
        )
        req = self.get_request('get')
        resp = actions.tisk_karty_kontroly_prohybu_kamionu_action(
            admin_obj,
            req,
            Kamion.objects.filter(id=empty_kamion.id),
        )

        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('nejsou' in m and 'bedny' in m for m in msgs))

    @patch('orders.actions.utilita_tisk_dokumentace')
    def test_tisk_karet_beden_kamionu_action(self, mock_util):
        mock_util.return_value = HttpResponse('ok')
        resp = actions.tisk_karet_beden_kamionu_action(self.admin, self.get_request(), Kamion.objects.filter(id=self.kamion_prijem.id))
        self.assertIsInstance(resp, HttpResponse)

    @patch('orders.actions.utilita_tisk_dokumentace_sablony')
    def test_tisk_karet_bedny_a_kontroly_kamionu_action(self, mock_util):
        mock_util.return_value = HttpResponse('ok')
        expedovana_bedna = Bedna.objects.create(
            zakazka=self.zakazka,
            hmotnost=Decimal('1.0'),
            tara=Decimal('1.0'),
            mnozstvi=1,
            stav_bedny=StavBednyChoice.EXPEDOVANO,
        )

        req = self.get_request()
        resp = actions.tisk_karet_bedny_a_kontroly_kamionu_action(
            self.admin,
            req,
            Kamion.objects.filter(id=self.kamion_prijem.id),
        )

        self.assertIsInstance(resp, HttpResponse)
        mock_util.assert_called_once()
        args = mock_util.call_args.args
        self.assertEqual(args[0], self.admin)
        self.assertEqual(args[1], req)
        self.assertEqual(list(args[2].order_by('id').values_list('id', flat=True)), [self.bedna.id])
        self.assertNotIn(expedovana_bedna.id, list(args[2].values_list('id', flat=True)))
        self.assertEqual(
            args[3],
            [
                'orders/karta_bedny/karta_bedny_eur.html',
                'orders/karta_kontroly_kvality/karta_kontroly_kvality_eur.html',
            ],
        )
        self.assertEqual(args[4], 'karty_bedny_a_kontroly_eur.pdf')

    def test_tisk_karet_beden_kamionu_action_wrong_direction_error(self):
        admin_obj = self._messaging_admin()
        req = self.get_request('get')
        resp = actions.tisk_karet_beden_kamionu_action(admin_obj, req, Kamion.objects.filter(id=self.kamion_vydej.id))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('Tisk karet beden je možný pouze pro kamiony příjem' in m for m in msgs))

    def test_tisk_karet_bedny_a_kontroly_kamionu_action_wrong_direction_error(self):
        admin_obj = self._messaging_admin()
        req = self.get_request('get')
        resp = actions.tisk_karet_bedny_a_kontroly_kamionu_action(admin_obj, req, Kamion.objects.filter(id=self.kamion_vydej.id))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('Tisk kombinovaných karet je možný pouze pro kamiony příjem' in m for m in msgs))

    def test_tisk_karet_beden_kamionu_action_no_bedny_error(self):
        admin_obj = self._messaging_admin()
        empty_k = Kamion.objects.create(zakaznik=self.zakaznik, datum=date.today())
        req = self.get_request('get')
        resp = actions.tisk_karet_beden_kamionu_action(admin_obj, req, Kamion.objects.filter(id=empty_k.id))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('V označeném kamionu nejsou žádné bedny' in m for m in msgs))

    @patch('orders.actions.utilita_tisk_dokumentace')
    def test_tisk_karet_kontroly_kvality_kamionu_action(self, mock_util):
        mock_util.return_value = HttpResponse('ok')
        resp = actions.tisk_karet_kontroly_kvality_kamionu_action(self.admin, self.get_request(), Kamion.objects.filter(id=self.kamion_prijem.id))
        self.assertIsInstance(resp, HttpResponse)

    def test_tisk_karet_kontroly_kvality_kamionu_action_wrong_direction_error(self):
        admin_obj = self._messaging_admin()
        req = self.get_request('get')
        resp = actions.tisk_karet_kontroly_kvality_kamionu_action(admin_obj, req, Kamion.objects.filter(id=self.kamion_vydej.id))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('Tisk karet beden je možný pouze pro kamiony příjem' in m for m in msgs))

    def test_tisk_karet_kontroly_kvality_kamionu_action_no_bedny_error(self):
        admin_obj = self._messaging_admin()
        empty_k = Kamion.objects.create(zakaznik=self.zakaznik, datum=date.today())
        req = self.get_request('get')
        resp = actions.tisk_karet_kontroly_kvality_kamionu_action(admin_obj, req, Kamion.objects.filter(id=empty_k.id))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('V označeném kamionu nejsou žádné bedny' in m for m in msgs))

    def test_expedice_zakazek_kamion_action_multiple_customers_error(self):
        admin_obj = self._messaging_admin()
        z2 = Zakaznik.objects.create(nazev='Z2', zkraceny_nazev='Z2', zkratka='E2', ciselna_rada=200000)
        k2 = Kamion.objects.create(zakaznik=z2, datum=date.today())
        predpis2 = Predpis.objects.create(nazev='P2', skupina=1, zakaznik=z2)
        zak2 = Zakazka.objects.create(
            kamion_prijem=k2, artikl='B1', prumer=1, delka=1,
            predpis=predpis2, typ_hlavy=self.typ_hlavy, popis='p2'
        )
        req = self.get_request('post')
        qs = Zakazka.objects.filter(id__in=[self.zakazka.id, zak2.id])
        resp = actions.expedice_zakazek_kamion_action(admin_obj, req, qs)
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('Všechny vybrané zakázky musí patřit jednomu zákazníkovi' in m for m in msgs))


class ExportBednyCsvActionTests(ActionsBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

    def setUp(self):
        super().setUp()
        self.bedna_admin = BednaAdmin(Bedna, self.site)
        self.msg_admin = self._messaging_admin()

    def _messaging_admin(self):
        from django.contrib import messages as dj_messages

        class _Admin:
            def message_user(self, request, message, level=None):
                dj_messages.add_message(request, level or dj_messages.INFO, message)

        return _Admin()

    def _messages_texts(self, request):
        return [m.message for m in list(request._messages)]

    def test_export_chemie_beden_action_uses_czech_columns_and_full_name(self):
        self.zakazka.prumer = Decimal('10.9')
        self.zakazka.delka = Decimal('20.5')
        self.zakazka.popis = 'Celý dlouhý název výrobku 12345'
        self.zakazka.save(update_fields=['prumer', 'delka', 'popis'])
        self.bedna.material = '16MnCr5'
        self.bedna.sarze = 'MAT-2026-08'
        self.bedna.save(update_fields=['material', 'sarze'])

        response = actions.export_chemie_beden_action(
            self.bedna_admin,
            self.get_request('post'),
            Bedna.objects.filter(pk=self.bedna.pk),
        )

        self.assertIsInstance(response, HttpResponse)
        self.assertEqual(response['Content-Type'], 'text/csv; charset=utf-8')
        self.assertIn('bedny_chemie_', response['Content-Disposition'])
        rows = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual(
            rows,
            [
                ['Číslo bedny', 'Rozměr', 'Název', 'Materiál', 'Šarže materiálu'],
                [
                    str(self.bedna.cislo_bedny),
                    '10,9 x 20',
                    'Celý dlouhý název výrobku 12345',
                    '16MnCr5',
                    'MAT-2026-08',
                ],
            ],
        )

    def test_export_chemie_beden_action_empty_selection_returns_none(self):
        response = actions.export_chemie_beden_action(
            self.bedna_admin,
            self.get_request('post'),
            Bedna.objects.none(),
        )

        self.assertIsNone(response)

    def test_export_bedny_to_csv_customer_action_single_customer_only(self):
        z2 = Zakaznik.objects.create(nazev='Z2', zkraceny_nazev='Z2', zkratka='E2', ciselna_rada=200000)
        k2 = Kamion.objects.create(zakaznik=z2, datum=date.today())
        predpis2 = Predpis.objects.create(nazev='P2', skupina=1, zakaznik=z2)
        zak2 = Zakazka.objects.create(
            kamion_prijem=k2,
            artikl='B1',
            prumer=1,
            delka=1,
            predpis=predpis2,
            typ_hlavy=self.typ_hlavy,
            popis='p2'
        )
        Bedna.objects.create(
            zakazka=zak2,
            hmotnost=Decimal('1.0'),
            tara=Decimal('1.0'),
            mnozstvi=1,
            stav_bedny=StavBednyChoice.PRIJATO,
        )
        req = self.get_request('get')
        qs = Bedna.objects.all()
        resp = actions.export_bedny_to_csv_customer_action(self.bedna_admin, req, qs)
        self.assertIsNone(resp)
        msgs = [m.message for m in list(req._messages)]
        self.assertTrue(any('pouze od jednoho zákazníka' in m for m in msgs))

    def test_customer_csv_export_sanitizes_formula(self):
        self.zakazka.artikl = '=1+1'
        self.zakazka.prubeh = '=2+2'
        self.zakazka.save(update_fields=['artikl', 'prubeh'])
        self.bedna.sarze = '+SUM(A1:A2)'
        self.bedna.vyrobni_zakazka = '@SUM(A1:A2)'
        self.bedna.save(update_fields=['sarze', 'vyrobni_zakazka'])

        response = actions.export_bedny_to_csv_customer_action(
            self.bedna_admin,
            self.get_request('get'),
            Bedna.objects.filter(pk=self.bedna.pk),
        )
        rows = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig')), delimiter=';'))

        self.assertEqual(rows[1][:4], ["'=2+2", "'=1+1", "'+SUM(A1:A2)", "'@SUM(A1:A2)"])

    def test_export_bedny_to_csv_customer_action_eur_includes_order_details(self):
        bedna = self.bedna
        bedna.behalter_nr = 42
        bedna.sarze = 'MAT-123'
        bedna.vyrobni_zakazka = 'FA-456'
        bedna.save()

        self.zakazka.prumer = Decimal('10.5')
        self.zakazka.delka = Decimal('20.0')
        self.zakazka.artikl = 'ART1'
        self.zakazka.prubeh = 'VG-789'
        self.zakazka.save()

        req = self.get_request('post')
        resp = actions.export_bedny_to_csv_customer_action(self.bedna_admin, req, Bedna.objects.filter(id=bedna.id))
        self.assertIsInstance(resp, HttpResponse)
        content = resp.content.decode('utf-8-sig')
        rows = list(csv.reader(io.StringIO(content), delimiter=';'))

        self.assertEqual(rows[0], ['Vorgang+', 'Artikel-Nr.', 'Materialcharge', 'Fertigungsauftrags-Nr.', 'Behälter-Nr.', 'Abmessung', 'Kopf', 'Bezeichnung', 'HPM-Nr.', 'kg'])
        self.assertEqual(
            rows[1],
            [
                'VG-789',
                'ART1',
                'MAT-123',
                'FA-456',
                str(bedna.behalter_nr),
                '10,5 x 20',
                str(self.zakazka.typ_hlavy),
                self.zakazka.zkraceny_popis,
                str(bedna.cislo_bedny),
                '1',
            ],
        )

    def test_customer_csv_order_details_missing_values_and_other_customer(self):
        self.zakazka.prubeh = None
        self.zakazka.save(update_fields=['prubeh'])
        self.bedna.sarze = None
        self.bedna.vyrobni_zakazka = None
        self.bedna.save(update_fields=['sarze', 'vyrobni_zakazka'])
        for customer in ('EUR', 'SSH'):
            with self.subTest(customer=customer):
                self.zakaznik.zkratka = customer
                self.zakaznik.save(update_fields=['zkratka'])
                response = actions.export_bedny_to_csv_customer_action(
                    self.bedna_admin, self.get_request('post'),
                    Bedna.objects.filter(pk=self.bedna.pk),
                )
                rows = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig')), delimiter=';'))
                if customer == 'EUR':
                    self.assertEqual(rows[1][:4], ['', self.zakazka.artikl, '', ''])
                    self.assertEqual(len(rows[0]), 10)
                else:
                    self.assertEqual(rows[0], ['Artikel-Nr.', 'Behälter-Nr.', 'Abmessung', 'Kopf', 'Bezeichnung', 'HPM-Nr.', 'kg'])
                    self.assertEqual(rows[1][0], self.zakazka.artikl)
                self.assertEqual(len(rows[0]), len(rows[1]))

    def test_customer_csv_chemistry_appends_columns_for_all_variants(self):
        self.bedna.obsah_ca = Decimal('0.123456')
        self.bedna.obsah_p = Decimal('0.002300')
        self.bedna.obsah_zn = Decimal('12.340000')
        self.bedna.save(update_fields=['obsah_ca', 'obsah_p', 'obsah_zn'])
        queryset = Bedna.objects.filter(pk=self.bedna.pk)

        for customer in ('EUR', 'SPX', 'ROT'):
            self.zakaznik.zkratka = customer
            self.zakaznik.save(update_fields=['zkratka'])
            for straightening in (False, True):
                with self.subTest(customer=customer, straightening=straightening):
                    params = {'rovnani': 'k_vyrovnani'} if straightening else {}
                    baseline_response = actions.export_bedny_to_csv_customer_action(
                        self.bedna_admin, self.get_request('get', params), queryset,
                    )
                    params['chemie'] = '1'
                    response = actions.export_bedny_to_csv_customer_action(
                        self.bedna_admin, self.get_request('get', params), queryset,
                    )
                    baseline = list(csv.reader(
                        io.StringIO(baseline_response.content.decode('utf-8-sig')), delimiter=';',
                    ))
                    rows = list(csv.reader(
                        io.StringIO(response.content.decode('utf-8-sig')), delimiter=';',
                    ))
                    self.assertEqual(rows[0], baseline[0] + ['Ca [%]', 'P [%]', 'Zn [%]'])
                    self.assertEqual(rows[1], baseline[1] + ['0,123456', '0,0023', '12,34'])

    def test_customer_csv_chemistry_preserves_zero_and_missing_measurements(self):
        self.bedna.obsah_ca = None
        self.bedna.obsah_p = Decimal('0')
        self.bedna.obsah_zn = None
        self.bedna.save(update_fields=['obsah_ca', 'obsah_p', 'obsah_zn'])

        response = actions.export_bedny_to_csv_customer_action(
            self.bedna_admin,
            self.get_request('get', {'chemie': '1'}),
            Bedna.objects.filter(pk=self.bedna.pk),
        )
        rows = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig')), delimiter=';'))

        self.assertEqual(rows[0][-3:], ['Ca [%]', 'P [%]', 'Zn [%]'])
        self.assertEqual(rows[1][-3:], ['', '0', ''])
        self.assertEqual(len(rows[0]), len(rows[1]))

    def test_customer_csv_chemistry_requires_active_toggle_and_permission(self):
        from django.contrib.auth.models import Permission

        user = get_user_model().objects.create_user('customer-export', is_staff=True)
        self.bedna.obsah_ca = Decimal('1.5')
        self.bedna.save(update_fields=['obsah_ca'])
        queryset = Bedna.objects.filter(pk=self.bedna.pk)

        for has_permission in (False, True):
            if has_permission:
                user.user_permissions.add(Permission.objects.get(
                    content_type__app_label='orders', codename='filter_chemistry_bedna',
                ))
                user = get_user_model().objects.get(pk=user.pk)
            for toggle in (None, '0', '1', 'true'):
                with self.subTest(has_permission=has_permission, toggle=toggle):
                    params = {} if toggle is None else {'chemie': toggle}
                    request = self.get_request('get', params)
                    request.user = user
                    response = actions.export_bedny_to_csv_customer_action(
                        self.bedna_admin, request, queryset,
                    )
                    rows = list(csv.reader(
                        io.StringIO(response.content.decode('utf-8-sig')), delimiter=';',
                    ))
                    if has_permission and toggle == '1':
                        self.assertEqual(rows[0][-3:], ['Ca [%]', 'P [%]', 'Zn [%]'])
                        self.assertEqual(rows[1][-3:], ['1,5', '', ''])
                    else:
                        self.assertEqual(rows[0][-2:], ['HPM-Nr.', 'kg'])
                        self.assertEqual(len(rows[0]), 10)
                    self.assertEqual(len(rows[0]), len(rows[1]))

    def test_export_bedny_to_csv_customer_action_spx_includes_charge(self):
        self.zakaznik.zkratka = 'SPX'
        self.zakaznik.save(update_fields=['zkratka'])

        bedna = self.bedna
        bedna.behalter_nr = 42
        bedna.sarze = 'CH-123'
        bedna.vyrobni_zakazka = 'BZ-456'
        bedna.save(update_fields=['behalter_nr', 'sarze', 'vyrobni_zakazka'])

        self.zakazka.prumer = Decimal('10.5')
        self.zakazka.delka = Decimal('20.0')
        self.zakazka.artikl = 'ART1'
        self.zakazka.save(update_fields=['prumer', 'delka', 'artikl'])

        req = self.get_request('post')
        resp = actions.export_bedny_to_csv_customer_action(self.bedna_admin, req, Bedna.objects.filter(id=bedna.id))
        self.assertIsInstance(resp, HttpResponse)

        rows = list(csv.reader(io.StringIO(resp.content.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual(
            rows[0],
            ['Artikel-Nr.', 'Charge', 'Belegnummer', 'Behälter-Nr.', 'Abmessung', 'Kopf', 'Bezeichnung', 'HPM-Nr.', 'kg'],
        )
        self.assertEqual(
            rows[1],
            [
                'ART1',
                'CH-123',
                'BZ-456',
                str(bedna.behalter_nr),
                '10,5 x 20',
                str(self.zakazka.typ_hlavy),
                self.zakazka.zkraceny_popis,
                str(bedna.cislo_bedny),
                '1',
            ],
        )

        req_rovnani = self.get_request('get', {'rovnani': 'k_vyrovnani'})
        bedna.rovnat = RovnaniChoice.KRIVA
        bedna.save(update_fields=['rovnat'])
        resp_rovnani = actions.export_bedny_to_csv_customer_action(
            self.bedna_admin,
            req_rovnani,
            Bedna.objects.filter(id=bedna.id),
        )
        self.assertIsInstance(resp_rovnani, HttpResponse)

        rows_rovnani = list(csv.reader(io.StringIO(resp_rovnani.content.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual(
            rows_rovnani[0],
            ['Artikel-Nr.', 'Charge', 'Belegnummer', 'Behälter-Nr.', 'Abmessung', 'Kopf', 'Bezeichnung', 'Stand', 'Priorität', 'Fertigstellungsdatum', 'HPM-Nr.', 'kg'],
        )
        self.assertEqual(rows_rovnani[1][1], 'CH-123')
        self.assertEqual(rows_rovnani[1][2], 'BZ-456')
        self.assertEqual(rows_rovnani[1][7], 'Krumm')

    def test_export_bedny_to_csv_customer_action_with_rovnani_filter_columns(self):
        bedna = self.bedna
        bedna.behalter_nr = 42
        bedna.rovnat = RovnaniChoice.KRIVA
        bedna.save()

        self.zakazka.prumer = Decimal('10.5')
        self.zakazka.delka = Decimal('20.0')
        self.zakazka.artikl = 'ART1'
        self.zakazka.save()

        req = self.get_request('get', {'rovnani': 'k_vyrovnani'})
        resp = actions.export_bedny_to_csv_customer_action(self.bedna_admin, req, Bedna.objects.filter(id=bedna.id))
        self.assertIsInstance(resp, HttpResponse)

        content = resp.content.decode('utf-8-sig')
        rows = list(csv.reader(io.StringIO(content), delimiter=';'))

        self.assertEqual(
            rows[0],
            ['Artikel-Nr.', 'Behälter-Nr.', 'Abmessung', 'Kopf', 'Bezeichnung', 'Stand', 'Priorität', 'Fertigstellungsdatum', 'HPM-Nr.', 'kg'],
        )
        self.assertEqual(
            rows[1],
            [
                'ART1',
                str(bedna.behalter_nr),
                '10,5 x 20',
                str(self.zakazka.typ_hlavy),
                self.zakazka.zkraceny_popis,
                'Krumm',
                '',
                '',
                str(bedna.cislo_bedny),
                '1',
            ],
        )

    @patch(
        'orders.actions.timezone.now',
        return_value=datetime(2026, 6, 2, 12, 0, tzinfo=ZoneInfo('Europe/Prague')),
    )
    def test_rovnani_export_uses_transition_date_not_later_update(self, _mock_now):
        bedna = self.bedna
        bedna.rovnat = RovnaniChoice.KRIVA
        bedna.save(update_fields=['rovnat'])
        bedna.rovnat = RovnaniChoice.ROVNA_SE
        bedna.save(update_fields=['rovnat'])
        transition_history_id = (
            bedna.history
            .filter(rovnat=RovnaniChoice.ROVNA_SE, poznamka__isnull=True)
            .order_by('-history_id')
            .values_list('history_id', flat=True)
            .first()
        )
        bedna.poznamka = 'Pozdější změna jiného pole'
        bedna.save(update_fields=['poznamka'])
        later_history_id = (
            bedna.history
            .filter(poznamka='Pozdější změna jiného pole')
            .values_list('history_id', flat=True)
            .first()
        )

        Bedna.history.filter(id=bedna.pk).update(
            history_date=datetime(2026, 5, 30, 12, 0, tzinfo=ZoneInfo('Europe/Prague')),
        )
        Bedna.history.filter(history_id=transition_history_id).update(
            history_date=datetime(2026, 6, 1, 12, 0, tzinfo=ZoneInfo('Europe/Prague')),
        )
        Bedna.history.filter(history_id=later_history_id).update(
            history_date=datetime(2026, 6, 3, 12, 0, tzinfo=ZoneInfo('Europe/Prague')),
        )

        response = actions.export_bedny_to_csv_customer_action(
            self.bedna_admin,
            self.get_request('get', {'rovnani': 'k_vyrovnani'}),
            Bedna.objects.filter(pk=bedna.pk),
        )
        rows = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig')), delimiter=';'))

        self.assertEqual(rows[1][5], 'Richten')
        self.assertEqual(rows[1][7], '08.06.2026')

    def test_export_bedny_to_csv_customer_action_rot_uses_italian_headers(self):
        self.zakaznik.zkratka = 'ROT'
        self.zakaznik.save(update_fields=['zkratka'])

        bedna = self.bedna
        bedna.behalter_nr = 42
        bedna.rovnat = RovnaniChoice.KRIVA
        bedna.save(update_fields=['behalter_nr', 'rovnat'])

        self.zakazka.prumer = Decimal('10.5')
        self.zakazka.delka = Decimal('20.0')
        self.zakazka.artikl = 'ART1'
        self.zakazka.save(update_fields=['prumer', 'delka', 'artikl'])

        req_default = self.get_request('get')
        resp_default = actions.export_bedny_to_csv_customer_action(
            self.bedna_admin,
            req_default,
            Bedna.objects.filter(id=bedna.id),
        )
        self.assertIsInstance(resp_default, HttpResponse)
        rows_default = list(csv.reader(io.StringIO(resp_default.content.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual(
            rows_default[0],
            ['Batch', 'Nr. Cass', 'Dimensione', '', 'Descrizione', 'HPM-Nr.', 'kg'],
        )

        req_rovnani = self.get_request('get', {'rovnani': 'k_vyrovnani'})
        resp_rovnani = actions.export_bedny_to_csv_customer_action(
            self.bedna_admin,
            req_rovnani,
            Bedna.objects.filter(id=bedna.id),
        )
        self.assertIsInstance(resp_rovnani, HttpResponse)
        rows_rovnani = list(csv.reader(io.StringIO(resp_rovnani.content.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual(
            rows_rovnani[0],
            ['Batch', 'Nr. Cass', 'Dimensione', '', 'Descrizione', 'Stato', 'Priorità', 'Data di completamento', 'HPM-Nr.', 'kg'],
        )

    def test_export_bedny_to_csv_customer_action_orders_like_dl(self):
        zak2 = Zakazka.objects.create(
            kamion_prijem=self.kamion_prijem,
            artikl='A2',
            prumer=1,
            delka=1,
            predpis=self.predpis,
            typ_hlavy=self.typ_hlavy,
            popis='p2',
        )
        b1 = Bedna.objects.create(
            zakazka=self.zakazka,
            hmotnost=Decimal('1.0'),
            tara=Decimal('1.0'),
            mnozstvi=1,
            cislo_bedny=999,
            stav_bedny=StavBednyChoice.PRIJATO,
        )
        b2 = Bedna.objects.create(
            zakazka=zak2,
            hmotnost=Decimal('1.0'),
            tara=Decimal('1.0'),
            mnozstvi=1,
            cislo_bedny=100,
            stav_bedny=StavBednyChoice.PRIJATO,
        )

        req = self.get_request('post')
        qs = Bedna.objects.filter(id__in=[b1.id, b2.id]).order_by('-id')
        resp = actions.export_bedny_to_csv_customer_action(self.bedna_admin, req, qs)
        self.assertIsInstance(resp, HttpResponse)

        rows = list(csv.reader(io.StringIO(resp.content.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual(rows[1][1], self.zakazka.artikl)
        self.assertEqual(rows[2][1], zak2.artikl)

    def test_export_bedny_dl_action_requires_allowed_status_and_single_customer(self):
        self.bedna.stav_bedny = StavBednyChoice.PRIJATO
        self.bedna.save()
        req = self.get_request('get')
        resp = actions.export_bedny_dl_action(self.msg_admin, req, Bedna.objects.filter(id=self.bedna.id))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('K_EXPEDICI' in m or 'EXPEDOVANO' in m for m in msgs))

        # Směs zákazníků není povolená
        self.bedna.stav_bedny = StavBednyChoice.EXPEDOVANO
        self.bedna.save()
        z2 = Zakaznik.objects.create(nazev='Z2', zkraceny_nazev='Z2', zkratka='E2', ciselna_rada=200000)
        k2 = Kamion.objects.create(zakaznik=z2, datum=date.today())
        predpis2 = Predpis.objects.create(nazev='P2', skupina=1, zakaznik=z2)
        zak2 = Zakazka.objects.create(
            kamion_prijem=k2,
            artikl='B1',
            prumer=1,
            delka=1,
            predpis=predpis2,
            typ_hlavy=self.typ_hlavy,
            popis='p2'
        )
        b2 = Bedna.objects.create(
            zakazka=zak2,
            hmotnost=Decimal('1.0'),
            tara=Decimal('1.0'),
            mnozstvi=1,
            stav_bedny=StavBednyChoice.EXPEDOVANO,
        )
        req = self.get_request('get')
        resp = actions.export_bedny_dl_action(self.msg_admin, req, Bedna.objects.filter(id__in=[self.bedna.id, b2.id]))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('pouze pro bedny jednoho zákazníka' in m for m in msgs))

    def test_export_bedny_dl_action_generates_expected_columns(self):
        bedna = self.bedna
        bedna.stav_bedny = StavBednyChoice.EXPEDOVANO
        bedna.tryskat = TryskaniChoice.OTRYSKANA
        bedna.sarze = 'S1'
        bedna.behalter_nr = 99
        bedna.dodatecne_info = 'Info'
        bedna.dodavatel_materialu = 'L1'
        bedna.vyrobni_zakazka = 'FA1'
        bedna.hmotnost = Decimal('3.2')
        bedna.save()

        self.zakazka.prubeh = 'P1'
        self.zakazka.artikl = 'A99'
        self.zakazka.prumer = Decimal('5.5')
        self.zakazka.delka = Decimal('10.0')
        self.zakazka.popis = 'Pop'
        self.zakazka.povrch = 'OBR'
        self.zakazka.vrstva = 'VR'
        self.zakazka.save()

        req = self.get_request('post')
        resp = actions.export_bedny_dl_action(self.bedna_admin, req, Bedna.objects.filter(id=bedna.id))
        self.assertIsInstance(resp, HttpResponse)
        rows = list(csv.reader(io.StringIO(resp.content.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual(rows[0], [
            'Vorgang+', 'Artikel-Nr.', 'Materialcharge', '∑', 'Gewicht', 'Abmess.', 'Kopf', 'Bezeichnung',
            'Oberfläche', 'Beschicht.', 'Behälter-Nr.', 'Sonder Zusatzinfo', 'Lief.', 'Fertigungsauftrags Nr.', 'Reinheit'
        ])
        self.assertEqual(rows[1], [
            'P1', 'A99', 'S1', '', '3,2', '5,5 x 10', str(self.zakazka.typ_hlavy), 'Pop',
            'OBR', 'VR', '99', 'Info', 'L1', 'FA1', 'sandgestrahlt'
        ])

    def test_dl_csv_export_sanitizes_formula(self):
        self.bedna.stav_bedny = StavBednyChoice.EXPEDOVANO
        self.bedna.save(update_fields=['stav_bedny'])
        self.zakazka.popis = '+SUM(A1:A2)'
        self.zakazka.save(update_fields=['popis'])

        response = actions.export_bedny_dl_action(
            self.bedna_admin,
            self.get_request('get'),
            Bedna.objects.filter(pk=self.bedna.pk),
        )
        rows = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig')), delimiter=';'))

        self.assertEqual(rows[1][7], "'+SUM(A1:A2)")

    def test_export_bedny_dl_action_orders_like_dl(self):
        self.bedna.stav_bedny = StavBednyChoice.EXPEDOVANO
        self.bedna.cislo_bedny = 999
        self.bedna.save(update_fields=['stav_bedny', 'cislo_bedny'])

        zak2 = Zakazka.objects.create(
            kamion_prijem=self.kamion_prijem,
            artikl='B2',
            prumer=1,
            delka=1,
            predpis=self.predpis,
            typ_hlavy=self.typ_hlavy,
            popis='p2',
        )
        b2 = Bedna.objects.create(
            zakazka=zak2,
            hmotnost=Decimal('1.0'),
            tara=Decimal('1.0'),
            mnozstvi=1,
            cislo_bedny=100,
            stav_bedny=StavBednyChoice.EXPEDOVANO,
        )

        req = self.get_request('post')
        qs = Bedna.objects.filter(id__in=[self.bedna.id, b2.id]).order_by('-id')
        resp = actions.export_bedny_dl_action(self.bedna_admin, req, qs)
        self.assertIsInstance(resp, HttpResponse)

        rows = list(csv.reader(io.StringIO(resp.content.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual(rows[1][1], self.zakazka.artikl)
        self.assertEqual(rows[2][1], zak2.artikl)


class BednaAdminPollingTests(ActionsBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

    def setUp(self):
        super().setUp()
        self.bedna_admin = BednaAdmin(Bedna, self.site)

    def test_poll_changes_view_without_since(self):
        request = self.get_request('get')
        response = self.bedna_admin.poll_changes_view(request)
        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content.decode('utf-8'))
        self.assertIn('timestamp', payload)
        self.assertIn('history_id', payload)
        self.assertIn('changed', payload)
        self.assertFalse(payload['changed'])

    def test_poll_changes_view_detects_updates(self):
        initial_request = self.get_request('get')
        initial_payload = json.loads(
            self.bedna_admin.poll_changes_view(initial_request).content.decode('utf-8')
        )
        baseline_timestamp = initial_payload.get('timestamp')
        baseline_history_id = initial_payload.get('history_id')
        self.assertIsNotNone(baseline_timestamp)
        self.assertIsNotNone(baseline_history_id)

        # Provede změnu na bedně, aby vznikl nový historický záznam
        self.bedna.poznamka = 'Změna pro polling'
        self.bedna.save()

        request = self.get_request('get', data={'since_id': baseline_history_id})
        response = self.bedna_admin.poll_changes_view(request)
        payload = json.loads(response.content.decode('utf-8'))
        self.assertIn('timestamp', payload)
        self.assertIn('history_id', payload)
        self.assertTrue(payload['changed'])
        self.assertIsNotNone(payload['timestamp'])

class KNavezeniActionTests(ActionsBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # Vytvoří výchozí skladovou pozici
        cls.pozice_A = Pozice.objects.create(kod='A', kapacita=10)

    def _minimal_admin(self):
        # Minimální stub s atributy používanými renderem akce
        class _Site:
            def each_context(self, request):
                return {}

        class _Admin:
            admin_site = _Site()
            model = Bedna

            def message_user(self, request, message, level=None):
                # žádná akce pro testy
                return None

        return _Admin()

    def test_get_renders_formset(self):
        # Přidá druhou bednu ve stavu PRIJATO
        Bedna.objects.create(zakazka=self.zakazka, hmotnost=Decimal(2), tara=Decimal(1), mnozstvi=1, stav_bedny=StavBednyChoice.PRIJATO)
        req = self.get_request('get')
        admin_obj = self._minimal_admin()
        qs = Bedna.objects.all().order_by('id')
        resp = actions.oznacit_k_navezeni_action(admin_obj, req, qs)
        # Měl by vrátit TemplateResponse s formsetem pro obě bedny
        from django.template.response import TemplateResponse
        self.assertIsInstance(resp, TemplateResponse)
        self.assertIn('formset', resp.context_data)
        formset = resp.context_data['formset']
        self.assertEqual(len(formset.forms), qs.count())

    def test_position_choice_shows_both_states_and_crate_count_in_map(self):
        Pozice.objects.create(kod='Z', kapacita=5)
        delivered, planned = [
            Bedna.objects.create(
                zakazka=self.zakazka,
                hmotnost=Decimal(2),
                tara=Decimal(1),
                mnozstvi=1,
                stav_bedny=state,
                pozice=self.pozice_A,
            )
            for state in (StavBednyChoice.NAVEZENO, StavBednyChoice.K_NAVEZENI)
        ]
        self.client.force_login(self.user)

        response = self.client.post(reverse('admin:orders_bedna_changelist'), {
            'action': 'oznacit_k_navezeni_action',
            '_selected_action': [self.bedna.pk],
            'index': '0',
        })

        self.assertTemplateUsed(response, 'admin/bedna/oznacit_k_navezeni.html')
        self.assertContains(response, 'Obsazenost pozic')
        self.assertContains(response, 'class="pozice-beden-legenda"')
        self.assertContains(response, f'<li class="pozice-beden-bedna" title="Navezeno">{delivered.cislo_bedny}</li>')
        self.assertContains(
            response,
            f'<li class="pozice-beden-bedna pozice-beden-k-navezeni" title="K navezení">{planned.cislo_bedny}</li>',
        )
        self.assertContains(response, '<p class="pozice-beden-pocet">Počet: 2</p>', count=1, html=True)
        self.assertContains(response, '<h3 class="pozice-beden-kod" aria-label="Pozice Z">Z</h3>', html=True)
        self.assertNotContains(response, '>Využití</th>')

    def test_post_success_updates_bedny(self):
        admin_obj = self._minimal_admin()
        qs = Bedna.objects.all().order_by('id')
        from django.contrib import admin as dj_admin
        data = {
            'apply': '1',
            'ozn-TOTAL_FORMS': str(qs.count()),
            'ozn-INITIAL_FORMS': str(qs.count()),
            'ozn-MIN_NUM_FORMS': '0',
            'ozn-MAX_NUM_FORMS': '1000',
        }
        for i, b in enumerate(qs):
            data[f'ozn-{i}-bedna_id'] = str(b.id)
            data[f'ozn-{i}-pozice'] = str(self.pozice_A.id)
            data[f'ozn-{i}-poznamka_k_navezeni'] = 'pozn'
        for b in qs:
            data.setdefault(dj_admin.helpers.ACTION_CHECKBOX_NAME, [])
            data[dj_admin.helpers.ACTION_CHECKBOX_NAME].append(str(b.id))

        req = self.get_request('post', data)
        resp = actions.oznacit_k_navezeni_action(admin_obj, req, qs)
        self.assertIsNone(resp)
        for b in qs:
            b.refresh_from_db()
            self.assertEqual(b.stav_bedny, StavBednyChoice.K_NAVEZENI)
            self.assertEqual(b.pozice_id, self.pozice_A.id)

        unique_pairs = set((b.pozice_id, b.zakazka_id) for b in qs)
        for pozice_id, zakazka_id in unique_pairs:
            order = PoziceZakazkaOrder.objects.get(pozice_id=pozice_id, zakazka_id=zakazka_id)
            self.assertEqual(order.poznamka_k_navezeni, 'pozn')

    def test_post_redirects_to_dashboard_when_requested(self):
        admin_obj = self._minimal_admin()
        qs = Bedna.objects.all().order_by('id')
        from django.contrib import admin as dj_admin
        data = {
            'apply_open_dashboard': '1',
            'ozn-TOTAL_FORMS': str(qs.count()),
            'ozn-INITIAL_FORMS': str(qs.count()),
            'ozn-MIN_NUM_FORMS': '0',
            'ozn-MAX_NUM_FORMS': '1000',
        }
        for i, b in enumerate(qs):
            data[f'ozn-{i}-bedna_id'] = str(b.id)
            data[f'ozn-{i}-pozice'] = str(self.pozice_A.id)
            data[f'ozn-{i}-poznamka_k_navezeni'] = 'pozn'
        for b in qs:
            data.setdefault(dj_admin.helpers.ACTION_CHECKBOX_NAME, [])
            data[dj_admin.helpers.ACTION_CHECKBOX_NAME].append(str(b.id))

        req = self.get_request('post', data)
        resp = actions.oznacit_k_navezeni_action(admin_obj, req, qs)
        self.assertIsNotNone(resp)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp['Location'], reverse('dashboard_bedny_k_navezeni'))
        for b in qs:
            b.refresh_from_db()
            self.assertEqual(b.stav_bedny, StavBednyChoice.K_NAVEZENI)

    def test_post_keeps_non_empty_note_when_same_pair_has_later_empty_row(self):
        admin_obj = self._minimal_admin()
        second = Bedna.objects.create(
            zakazka=self.zakazka,
            hmotnost=Decimal(2),
            tara=Decimal(1),
            mnozstvi=1,
            stav_bedny=StavBednyChoice.PRIJATO,
        )
        qs = Bedna.objects.filter(pk__in=[self.bedna.pk, second.pk]).order_by('id')
        from django.contrib import admin as dj_admin

        data = {
            'apply': '1',
            'ozn-TOTAL_FORMS': str(qs.count()),
            'ozn-INITIAL_FORMS': str(qs.count()),
            'ozn-MIN_NUM_FORMS': '0',
            'ozn-MAX_NUM_FORMS': '1000',
        }

        first = qs[0]
        second_bedna = qs[1]
        data['ozn-0-bedna_id'] = str(first.id)
        data['ozn-0-pozice'] = str(self.pozice_A.id)
        data['ozn-0-poznamka_k_navezeni'] = 'pozn'

        data['ozn-1-bedna_id'] = str(second_bedna.id)
        data['ozn-1-pozice'] = ''
        data['ozn-1-poznamka_k_navezeni'] = ''

        data[dj_admin.helpers.ACTION_CHECKBOX_NAME] = [str(first.id), str(second_bedna.id)]

        req = self.get_request('post', data)
        resp = actions.oznacit_k_navezeni_action(admin_obj, req, qs)
        self.assertIsNone(resp)

        order = PoziceZakazkaOrder.objects.get(pozice_id=self.pozice_A.id, zakazka_id=self.zakazka.id)
        self.assertEqual(order.poznamka_k_navezeni, 'pozn')

    def test_post_invalid_form_returns_template(self):
        admin_obj = self._minimal_admin()
        qs = Bedna.objects.all()[:1]
        from django.contrib import admin as dj_admin
        data = {
            'apply': '1',
            'ozn-TOTAL_FORMS': '1',
            'ozn-INITIAL_FORMS': '1',
            'ozn-MIN_NUM_FORMS': '0',
            'ozn-MAX_NUM_FORMS': '1000',
            'ozn-0-bedna_id': str(qs[0].id),
            'ozn-0-pozice': '',  # invalid (required)
            'ozn-0-poznamka': '',
            dj_admin.helpers.ACTION_CHECKBOX_NAME: [str(qs[0].id)],
        }
        req = self.get_request('post', data)
        resp = actions.oznacit_k_navezeni_action(admin_obj, req, qs)
        from django.template.response import TemplateResponse
        self.assertIsInstance(resp, TemplateResponse)


class StatusChangeActionsTests(ActionsBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

    def _messaging_admin(self):
        from django.contrib import messages as dj_messages

        class _Admin:
            def message_user(self, request, message, level=None):
                dj_messages.add_message(request, level or dj_messages.INFO, message)

        return _Admin()

    def _messages_texts(self, request):
        return [m.message for m in list(request._messages)]

    def test_abort_if_paused_bedny_blocks_queryset(self):
        admin_obj = self._messaging_admin()
        self.bedna.stav_bedny = StavBednyChoice.NEPRIJATO
        self.bedna.pozastaveno = True
        self.bedna.save()
        req = self.get_request('post')
        result = actions._abort_if_paused_bedny(admin_obj, req, Bedna.objects.all(), "Test akce")
        self.assertTrue(result)
        msgs = self._messages_texts(req)
        self.assertTrue(any('pozastavených beden' in m for m in msgs))

    def test_abort_if_paused_bedny_allows_clean_queryset(self):
        admin_obj = self._messaging_admin()
        self.bedna.stav_bedny = StavBednyChoice.NEPRIJATO
        self.bedna.pozastaveno = False
        self.bedna.save()
        req = self.get_request('post')
        result = actions._abort_if_paused_bedny(admin_obj, req, Bedna.objects.all(), "Test akce")
        self.assertFalse(result)
        self.assertEqual(self._messages_texts(req), [])

    def test_abort_if_paused_bedny_handles_iterable_without_filter(self):
        admin_obj = self._messaging_admin()
        self.bedna.pozastaveno = True
        self.bedna.save()
        req = self.get_request('post')
        class _Broken(list):
            def filter(self, *args, **kwargs):
                raise TypeError("no filter on plain iterable")
        broken = _Broken([self.bedna])
        result = actions._abort_if_paused_bedny(admin_obj, req, broken, "Test akce")
        self.assertTrue(result)
        msgs = self._messages_texts(req)
        self.assertTrue(any('pozastavených beden' in m for m in msgs))

    def test_abort_if_zakazky_maji_pozastavene_bedny_blocks(self):
        admin_obj = self._messaging_admin()
        self.bedna.pozastaveno = True
        self.bedna.save()
        req = self.get_request('post')
        result = actions._abort_if_zakazky_maji_pozastavene_bedny(
            admin_obj,
            req,
            Zakazka.objects.filter(id=self.zakazka.id),
            "Test akce",
        )
        self.assertTrue(result)
        msgs = self._messages_texts(req)
        self.assertTrue(any('pozastavených beden' in m for m in msgs))

    def test_abort_if_zakazky_maji_pozastavene_bedny_allows_clean(self):
        admin_obj = self._messaging_admin()
        self.bedna.pozastaveno = False
        self.bedna.save()
        req = self.get_request('post')
        result = actions._abort_if_zakazky_maji_pozastavene_bedny(
            admin_obj,
            req,
            Zakazka.objects.filter(id=self.zakazka.id),
            "Test akce",
        )
        self.assertFalse(result)
        self.assertEqual(self._messages_texts(req), [])

    def test_abort_if_kamiony_maji_pozastavene_bedny_blocks(self):
        admin_obj = self._messaging_admin()
        self.bedna.pozastaveno = True
        self.bedna.save()
        req = self.get_request('post')
        result = actions._abort_if_kamiony_maji_pozastavene_bedny(
            admin_obj,
            req,
            Kamion.objects.filter(id=self.kamion_prijem.id),
            "Test akce",
        )
        self.assertTrue(result)
        msgs = self._messages_texts(req)
        self.assertTrue(any('pozastavených beden' in m for m in msgs))

    def test_abort_if_kamiony_maji_pozastavene_bedny_allows_clean(self):
        admin_obj = self._messaging_admin()
        self.bedna.pozastaveno = False
        self.bedna.save()
        req = self.get_request('post')
        result = actions._abort_if_kamiony_maji_pozastavene_bedny(
            admin_obj,
            req,
            Kamion.objects.filter(id=self.kamion_prijem.id),
            "Test akce",
        )
        self.assertFalse(result)
        self.assertEqual(self._messages_texts(req), [])

    def test_oznacit_navezeno_action_wrong_state(self):
        # připraví bednu, která není v K_NAVEZENI
        admin_obj = self._messaging_admin()
        self.bedna.stav_bedny = StavBednyChoice.PRIJATO
        self.bedna.save()
        req = self.get_request('post')
        resp = actions.oznacit_navezeno_action(admin_obj, req, Bedna.objects.filter(id=self.bedna.id))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('nejsou ve stavu K NAVEZENÍ' in m for m in msgs))

    def test_oznacit_navezeno_action_success(self):
        admin_obj = self._messaging_admin()
        # nastaví správný počáteční stav
        self.bedna.stav_bedny = StavBednyChoice.K_NAVEZENI
        self.bedna.save()
        req = self.get_request('post')
        resp = actions.oznacit_navezeno_action(admin_obj, req, Bedna.objects.filter(id=self.bedna.id))
        self.assertIsNone(resp)
        self.bedna.refresh_from_db()
        self.assertEqual(self.bedna.stav_bedny, StavBednyChoice.NAVEZENO)

    def test_prijmout_bedny_action_blocked_by_paused(self):
        admin_obj = self._messaging_admin()
        self.bedna.stav_bedny = StavBednyChoice.NEPRIJATO
        self.bedna.pozastaveno = True
        self.bedna.save()
        req = self.get_request('post')
        resp = actions.prijmout_bedny_action(admin_obj, req, Bedna.objects.filter(id=self.bedna.id))
        self.assertIsNone(resp)
        self.bedna.refresh_from_db()
        self.assertEqual(self.bedna.stav_bedny, StavBednyChoice.NEPRIJATO)
        msgs = self._messages_texts(req)
        self.assertTrue(any('pozastavených beden' in m for m in msgs))

    def test_prijmout_zakazku_action_blocked_by_paused_bedna(self):
        admin_obj = self._messaging_admin()
        self.bedna.stav_bedny = StavBednyChoice.NEPRIJATO
        self.bedna.pozastaveno = True
        self.bedna.save()
        req = self.get_request('post')
        resp = actions.prijmout_zakazku_action(admin_obj, req, Zakazka.objects.filter(id=self.zakazka.id))
        self.assertIsNone(resp)
        self.bedna.refresh_from_db()
        self.assertEqual(self.bedna.stav_bedny, StavBednyChoice.NEPRIJATO)
        msgs = self._messages_texts(req)
        self.assertTrue(any('pozastavených beden' in m for m in msgs))

    @patch('orders.actions.utilita_kontrola_zakazek')
    def test_expedice_zakazek_action_blocked_by_paused_bedna(self, mock_kontrola):
        admin_obj = self._messaging_admin()
        self.bedna.pozastaveno = True
        self.bedna.save()
        req = self.get_request('get')
        resp = actions.expedice_zakazek_action(admin_obj, req, Zakazka.objects.filter(id=self.zakazka.id))
        self.assertIsNone(resp)
        mock_kontrola.assert_not_called()
        msgs = self._messages_texts(req)
        self.assertTrue(any('pozastavených beden' in m for m in msgs))

    @patch('orders.actions.utilita_kontrola_zakazek')
    def test_expedice_zakazek_kamion_action_blocked_by_paused_bedna(self, mock_kontrola):
        admin_obj = self._messaging_admin()
        self.bedna.pozastaveno = True
        self.bedna.save()
        req = self.get_request('get')
        resp = actions.expedice_zakazek_kamion_action(admin_obj, req, Zakazka.objects.filter(id=self.zakazka.id))
        self.assertIsNone(resp)
        mock_kontrola.assert_not_called()
        msgs = self._messages_texts(req)
        self.assertTrue(any('pozastavených beden' in m for m in msgs))

    def test_prijmout_kamion_action_blocked_by_paused_bedna(self):
        admin_obj = self._messaging_admin()
        self.bedna.stav_bedny = StavBednyChoice.NEPRIJATO
        self.bedna.pozastaveno = True
        self.bedna.save()
        req = self.get_request('post')
        resp = actions.prijmout_kamion_action(admin_obj, req, Kamion.objects.filter(id=self.kamion_prijem.id))
        self.assertIsNone(resp)
        self.bedna.refresh_from_db()
        self.assertEqual(self.bedna.stav_bedny, StavBednyChoice.NEPRIJATO)
        msgs = self._messages_texts(req)
        self.assertTrue(any('pozastavených beden' in m for m in msgs))

    def test_prijmout_kamion_action_success(self):
        admin_obj = self._messaging_admin()
        # vytvoří NEPRIJATO bednu s platnými daty pro přechod do PRIJATO
        from decimal import Decimal
        b = Bedna.objects.create(
            zakazka=self.zakazka,
            hmotnost=Decimal('1'),
            tara=Decimal('1'),
            mnozstvi=1,
            stav_bedny=StavBednyChoice.NEPRIJATO,
        )
        req = self.get_request('post')
        resp = actions.prijmout_kamion_action(admin_obj, req, Kamion.objects.filter(id=self.kamion_prijem.id))
        self.assertIsNone(resp)
        b.refresh_from_db()
        self.assertEqual(b.stav_bedny, StavBednyChoice.PRIJATO)

    def test_prijmout_kamion_action_validation_error(self):
        admin_obj = self._messaging_admin()
        # vytvoří NEPRIJATO bednu bez hmotnosti/tary/mnozstvi (validní pro NEPRIJATO, neprojde validací při přechodu)
        b = Bedna.objects.create(
            zakazka=self.zakazka,
            hmotnost=None,
            tara=None,
            mnozstvi=None,
            stav_bedny=StavBednyChoice.NEPRIJATO,
        )
        req = self.get_request('post')
        resp = actions.prijmout_kamion_action(admin_obj, req, Kamion.objects.filter(id=self.kamion_prijem.id))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any('neprošla validací' in m for m in msgs))
        b.refresh_from_db()
        self.assertEqual(b.stav_bedny, StavBednyChoice.NEPRIJATO)

    def test_oznacit_k_expedici_action_invalid_conditions(self):
        admin_obj = self._messaging_admin()
        # nastaví stav tak, aby nesplňoval podmínku rovnání
        self.bedna.stav_bedny = StavBednyChoice.ZKONTROLOVANO
        self.bedna.rovnat = RovnaniChoice.NEZADANO
        self.bedna.tryskat = TryskaniChoice.CISTA
        self.bedna.save()
        req = self.get_request('post')
        resp = actions.oznacit_k_expedici_action(admin_obj, req, Bedna.objects.filter(id=self.bedna.id))
        self.assertIsNone(resp)
        msgs = self._messages_texts(req)
        self.assertTrue(any("'K expedici'" in m for m in msgs))

    def test_oznacit_k_expedici_action_success(self):
        admin_obj = self._messaging_admin()
        # Splní podmínky: Zkontrolováno + rovnání a tryskání v povolených hodnotách.
        self.bedna.stav_bedny = StavBednyChoice.ZKONTROLOVANO
        self.bedna.rovnat = RovnaniChoice.ROVNA
        self.bedna.tryskat = TryskaniChoice.CISTA
        self.bedna.save()
        req = self.get_request('post')
        resp = actions.oznacit_k_expedici_action(admin_obj, req, Bedna.objects.filter(id=self.bedna.id))
        self.assertIsNone(resp)
        self.bedna.refresh_from_db()
        self.assertEqual(self.bedna.stav_bedny, StavBednyChoice.K_EXPEDICI)

    def test_oznacit_do_zpracovani_action_accepts_all_rozpracovanost_states(self):
        admin_obj = self._messaging_admin()
        bedny = [self._create_bedna_in_state(state) for state in STAV_BEDNY_ROZPRACOVANOST]
        ids = [b.id for b in bedny]
        req = self.get_request('post')
        resp = actions.oznacit_do_zpracovani_action(admin_obj, req, Bedna.objects.filter(id__in=ids))
        self.assertIsNone(resp)
        for bedna in bedny:
            bedna.refresh_from_db()
            self.assertEqual(bedna.stav_bedny, StavBednyChoice.DO_ZPRACOVANI)

    def test_oznacit_zakaleno_action_accepts_all_rozpracovanost_states(self):
        admin_obj = self._messaging_admin()
        bedny = [self._create_bedna_in_state(state) for state in STAV_BEDNY_ROZPRACOVANOST]
        ids = [b.id for b in bedny]
        req = self.get_request('post')
        resp = actions.oznacit_zakaleno_action(admin_obj, req, Bedna.objects.filter(id__in=ids))
        self.assertIsNone(resp)
        for bedna in bedny:
            bedna.refresh_from_db()
            self.assertEqual(bedna.stav_bedny, StavBednyChoice.ZAKALENO)

    def test_bulk_inspection_completion_action_is_removed(self):
        self.assertFalse(hasattr(actions, 'oznacit_zkontrolovano_action'))

    def test_oznacit_k_expedici_action_rejects_entire_selection_with_unchecked_crate(self):
        for state in StavBednyChoice:
            if state == StavBednyChoice.ZKONTROLOVANO:
                continue
            with self.subTest(state=state):
                checked = self._create_bedna_in_state(StavBednyChoice.ZKONTROLOVANO)
                other = self._create_bedna_in_state(state)
                counts = {bedna.pk: bedna.history.count() for bedna in (checked, other)}
                req = self.get_request('post')
                resp = actions.oznacit_k_expedici_action(
                    self._messaging_admin(), req, Bedna.objects.filter(pk__in=counts),
                )
                self.assertIsNone(resp)
                for bedna, expected_state in ((checked, StavBednyChoice.ZKONTROLOVANO), (other, state)):
                    bedna.refresh_from_db()
                    self.assertEqual(bedna.stav_bedny, expected_state)
                    self.assertEqual(bedna.history.count(), counts[bedna.pk])
                self.assertTrue(any('Zkontrolováno' in message for message in self._messages_texts(req)))

    def test_oznacit_kouleni_action_success_from_kriva(self):
        admin_obj = self._messaging_admin()
        self.bedna.rovnat = RovnaniChoice.KRIVA
        self.bedna.save(update_fields=['rovnat'])

        req = self.get_request('post')
        resp = actions.oznacit_kouleni_action(admin_obj, req, Bedna.objects.filter(id=self.bedna.id))

        self.assertIsNone(resp)
        self.bedna.refresh_from_db()
        self.assertEqual(self.bedna.rovnat, RovnaniChoice.KOULENI)

    def test_oznacit_kouleni_action_rejects_non_kriva(self):
        admin_obj = self._messaging_admin()
        self.bedna.rovnat = RovnaniChoice.NEZADANO
        self.bedna.save(update_fields=['rovnat'])

        req = self.get_request('post')
        resp = actions.oznacit_kouleni_action(admin_obj, req, Bedna.objects.filter(id=self.bedna.id))

        self.assertIsNone(resp)
        self.bedna.refresh_from_db()
        self.assertEqual(self.bedna.rovnat, RovnaniChoice.NEZADANO)
        self.assertTrue(any('KRIVA' in m for m in self._messages_texts(req)))

    def test_oznacit_rovna_se_action_requires_kouleni_or_kriva(self):
        admin_obj = self._messaging_admin()
        self.bedna.rovnat = RovnaniChoice.NEZADANO
        self.bedna.save(update_fields=['rovnat'])

        req = self.get_request('post')
        resp = actions.oznacit_rovna_se_action(admin_obj, req, Bedna.objects.filter(id=self.bedna.id))

        self.assertIsNone(resp)
        self.bedna.refresh_from_db()
        self.assertEqual(self.bedna.rovnat, RovnaniChoice.NEZADANO)
        self.assertTrue(any('KOULENI' in m for m in self._messages_texts(req)))

    def test_oznacit_vyrovnana_action_accepts_kouleni(self):
        admin_obj = self._messaging_admin()
        self.bedna.rovnat = RovnaniChoice.KOULENI
        self.bedna.save(update_fields=['rovnat'])

        req = self.get_request('post')
        resp = actions.oznacit_vyrovnana_action(admin_obj, req, Bedna.objects.filter(id=self.bedna.id))

        self.assertIsNone(resp)
        self.bedna.refresh_from_db()
        self.assertEqual(self.bedna.rovnat, RovnaniChoice.VYROVNANA)

    def test_odeslani_do_zinkovny_tiskne_udaje_zavozu_a_aktualni_mnozstvi_beden(self):
        self.client.force_login(self.user)
        self.odberatel.nabizet_pro_zinkovani = True
        self.odberatel.adresa = 'Původní 12'
        self.odberatel.save()
        jina_firma = Odberatel.objects.create(nazev='Jiná firma', zkraceny_nazev='Jiná', zkratka='JIN')
        self.zakazka.povrch = 'Zn'
        self.zakazka.popis = 'Popis Z'
        self.zakazka.save(update_fields=['povrch', 'popis'])

        bedna = self._create_bedna_in_state(
            StavBednyChoice.ZKONTROLOVANO,
            zinkovat=ZinkovaniChoice.ZINKOVAT,
        )
        KontrolaBedny.objects.create(bedna=bedna, cistota='OK', ulozeni='OK', uvolneni='UV')
        bedna.cislo_bedny = 123
        bedna.hmotnost = Decimal('2.5')
        bedna.mnozstvi = 4
        bedna.save(update_fields=['cislo_bedny', 'hmotnost', 'mnozstvi'])

        bedny_url = reverse('admin:orders_bedna_changelist') + '?zinkovani=KZ'
        data = {'action': 'odeslat_na_zinkovani_action', '_selected_action': [bedna.pk]}
        potvrzeni = self.client.post(bedny_url, {**data, 'index': '0'})
        self.assertContains(potvrzeni, 'Potvrdit odeslání a otevřít PDF')
        self.assertEqual(potvrzeni.context['form'].initial['zinkovna'], self.odberatel.pk)
        self.assertFalse(OdeslaniDoZinkovny.objects.exists())
        data.update(apply='1', datum='2026-12-14', poznamka='Poznámka k závozu')
        neplatne = self.client.post(bedny_url, {**data, 'zinkovna': jina_firma.pk})
        self.assertTrue(neplatne.context['form'].has_error('zinkovna', 'invalid_choice'))
        self.assertFalse(OdeslaniDoZinkovny.objects.exists())

        resp = self.client.post(bedny_url, {**data, 'zinkovna': self.odberatel.pk})
        odeslani = OdeslaniDoZinkovny.objects.get()
        polozka = odeslani.polozky.get()
        pdf_url = reverse('admin:orders_odeslanidozinkovny_tisk_dl', args=[odeslani.pk])
        self.assertRedirects(resp, pdf_url, fetch_redirect_response=False)
        self.assertEqual(odeslani.datum, date(2026, 12, 14))
        self.assertEqual(odeslani.vytvoril, self.user)
        self.assertEqual(polozka.bedna, bedna)
        self.assertEqual(polozka.zakazka, self.zakazka)
        self.assertEqual(polozka.zakaznik, self.zakaznik)
        self.assertEqual(polozka.povrch, 'Zn')
        bedna.refresh_from_db()
        self.assertEqual(bedna.zinkovat, ZinkovaniChoice.V_ZINKOVNE)

        self.client.post(bedny_url, {**data, 'zinkovna': self.odberatel.pk})
        self.assertEqual(OdeslaniDoZinkovny.objects.count(), 1)
        self.odberatel.delete()
        Zakazka.objects.filter(pk=self.zakazka.pk).update(popis='Opravený popis')
        Bedna.objects.filter(pk=bedna.pk).update(
            zinkovat=ZinkovaniChoice.POZINKOVANO, hmotnost=8, mnozstvi=9,
            behalter_nr='AktualniCislo', vyrobni_zakazka='AktualniBestell',
        )
        with patch('orders.services.zinkovani_service.render_to_string', wraps=render_to_string) as render_dl:
            pdf = self.client.get(pdf_url)
        self.assertEqual(pdf['Content-Type'], 'application/pdf')
        self.assertTrue(pdf.content.startswith(b'%PDF'))
        self.assertIn(odeslani.cislo_dl, pdf['Content-Disposition'])
        context = render_dl.call_args.args[1]
        self.assertEqual(context['odeslani'].zinkovna['adresa'], 'Původní 12')
        self.assertEqual(context['zakazky'][0]['bedny'][0].popis, 'Popis Z')
        self.assertEqual(context['soucty']['netto'], Decimal('8.0'))
        self.assertEqual(context['soucty']['kusy'], 9)
        self.assertEqual(context['zakazky'][0]['hmotnost_vrutu_g'], Decimal('8000') / 9)

        prehled = reverse('admin:orders_odeslanidozinkovny_changelist')
        detail = reverse('admin:orders_odeslanidozinkovny_change', args=[odeslani.pk])
        seznam_odeslani = self.client.get(prehled, {'q': bedna.cislo_bedny})
        self.assertContains(seznam_odeslani, odeslani.cislo_dl)
        self.assertContains(seznam_odeslani, 'orders/js/admin_actions_target_blank.js')
        detail_response = self.client.get(detail)
        self.assertContains(detail_response, 'Původní 12')
        self.assertContains(detail_response, 'AktualniCislo')
        self.assertContains(detail_response, 'AktualniBestell')
        opakovany_tisk = self.client.post(prehled, {
            'action': 'vytisknout_dodaci_list', 'index': '0', '_selected_action': [odeslani.pk],
        })
        self.assertRedirects(opakovany_tisk, pdf_url, fetch_redirect_response=False)

        pracovnik = get_user_model().objects.create_user('tisk-zinkovny', is_staff=True)
        self.client.force_login(pracovnik)
        self.assertEqual(self.client.get(pdf_url).status_code, 403)
        pracovnik.user_permissions.add(Permission.objects.get(codename='change_bedna'))
        self.assertContains(self.client.get(prehled), odeslani.cislo_dl)
        self.assertContains(self.client.get(detail), 'Původní 12')
        self.assertEqual(self.client.post(detail, {'poznamka': 'Změna'}).status_code, 403)

    def test_pdf_zinkovny_seskupi_bedny_podle_zakazky_a_spocita_hmotnost_vrutu(self):
        druha_zakazka = Zakazka.objects.create(
            kamion_prijem=self.kamion_prijem, artikl=self.zakazka.artikl, popis=self.zakazka.popis,
            prumer=1, delka=1, predpis=self.predpis, typ_hlavy=self.typ_hlavy,
        )
        odeslani = OdeslaniDoZinkovny.objects.create(
            cislo_dl='ZIN-2026-0010', datum=date(2026, 12, 14),
            zinkovna_nazev='Zinkovna', zinkovna={}, odesilatel={},
        )
        for cislo, zakazka, hmotnost, mnozstvi in (
            (1001, self.zakazka, '2.5', 201),
            (1002, self.zakazka, '2.0', 300),
            (1003, druha_zakazka, '5.0', 0),
            (1004, druha_zakazka, None, None),
        ):
            bedna = Bedna.objects.create(
                zakazka=zakazka, behalter_nr='ZakaznickeCislo', vyrobni_zakazka='SKRYTA-FA',
                hmotnost=Decimal(hmotnost) if hmotnost is not None else None, mnozstvi=mnozstvi,
            )
            odeslani.polozky.create(
                bedna=bedna, zakazka=zakazka, cislo_bedny=bedna.cislo_bedny,
                artikl=zakazka.artikl, popis='Vrut do dřeva', prumer=1, delka=1,
                vrstva=f'L-{cislo}', povrch=f'P-{cislo}',
            )

        with patch('orders.services.zinkovani_service.HTML') as tvorba_pdf:
            tvorba_pdf.return_value.write_pdf.return_value = b'%PDF'
            tisk_dl_zinkovny(odeslani)
        html = tvorba_pdf.call_args.kwargs['string']
        skupiny = html.split('<tbody class="zakazka">')[1:]
        self.assertEqual(len(skupiny), 2)
        for skupina in skupiny:
            self.assertEqual(skupina.count('rowspan="2"'), 1)
            self.assertEqual(skupina.count(f'<td>{self.zakazka.artikl}</td>'), 2)
            self.assertEqual(skupina.count('<td>Vrut do dřeva</td>'), 2)
            self.assertEqual(skupina.count('<td>1 × 1</td>'), 2)
        self.assertEqual(html.count('<thead>'), 1)
        self.assertNotIn('<caption', html)
        self.assertNotIn('ZakaznickeCislo', html)
        for skryty_udaj in ('FA / Bestell', '>Vrstva<', '>Povrch<', 'SKRYTA-FA', 'L-1001', 'P-1001'):
            self.assertNotIn(skryty_udaj, html)
        self.assertIn('Hmotnost vrutu (g)', html)
        self.assertIn('rowspan="2">8,98</td>', skupiny[0])
        self.assertIn('rowspan="2">—</td>', skupiny[1])
        souhrn = html.split('<div class="souhrn">', 1)[1].split('</div>', 1)[0]
        self.assertLess(souhrn.index('4</strong> bedny'), souhrn.index('9,5</strong> kg (vyplněné)'))
        self.assertLess(souhrn.index('9,5</strong> kg (vyplněné)'), souhrn.index('501</strong> ks (vyplněné)'))

    def test_export_na_zinkovani_action_exports_without_state_change(self):
        admin_obj = self._messaging_admin()
        bedna = self._create_bedna_in_state(
            StavBednyChoice.ZKONTROLOVANO,
            zinkovat=ZinkovaniChoice.V_ZINKOVNE,
        )
        bedna.cislo_bedny = 321
        bedna.save(update_fields=['cislo_bedny'])

        req = self.get_request('post')
        resp = actions.export_na_zinkovani_action(admin_obj, req, Bedna.objects.filter(id=bedna.id))

        self.assertIsNotNone(resp)
        bedna.refresh_from_db()
        self.assertEqual(bedna.zinkovat, ZinkovaniChoice.V_ZINKOVNE)
        rows = list(csv.reader(io.StringIO(resp.content.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual(rows[1][0], '321')

    def test_export_na_zinkovani_action_orders_like_dl(self):
        admin_obj = self._messaging_admin()

        b1 = self._create_bedna_in_state(
            StavBednyChoice.ZKONTROLOVANO,
            zinkovat=ZinkovaniChoice.V_ZINKOVNE,
        )
        b1.cislo_bedny = 999
        b1.save(update_fields=['cislo_bedny'])

        zak2 = Zakazka.objects.create(
            kamion_prijem=self.kamion_prijem,
            artikl='A2',
            prumer=1,
            delka=1,
            predpis=self.predpis,
            typ_hlavy=self.typ_hlavy,
            popis='p2',
        )
        b2 = Bedna.objects.create(
            zakazka=zak2,
            hmotnost=Decimal('1.0'),
            tara=Decimal('1.0'),
            mnozstvi=1,
            cislo_bedny=100,
            stav_bedny=StavBednyChoice.ZKONTROLOVANO,
            zinkovat=ZinkovaniChoice.V_ZINKOVNE,
        )

        req = self.get_request('post')
        qs = Bedna.objects.filter(id__in=[b1.id, b2.id]).order_by('-id')
        resp = actions.export_na_zinkovani_action(admin_obj, req, qs)

        self.assertIsNotNone(resp)
        b1.refresh_from_db()
        b2.refresh_from_db()
        rows = list(csv.reader(io.StringIO(resp.content.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual(rows[1][0], str(b1.cislo_bedny))
        self.assertEqual(rows[2][0], str(b2.cislo_bedny))

    def test_odeslat_na_zinkovani_action_requires_correct_state(self):
        admin_obj = self._messaging_admin()
        bedna = self._create_bedna_in_state(
            StavBednyChoice.DO_ZPRACOVANI,
            zinkovat=ZinkovaniChoice.ZINKOVAT,
        )
        req = self.get_request('post')
        resp = actions.odeslat_na_zinkovani_action(admin_obj, req, Bedna.objects.filter(id=bedna.id))

        self.assertIsNone(resp)
        bedna.refresh_from_db()
        self.assertEqual(bedna.zinkovat, ZinkovaniChoice.ZINKOVAT)
        msgs = self._messages_texts(req)
        self.assertTrue(any('ZKONTROLOVANO' in m for m in msgs))

    def test_oznacit_k_zinkovani_action_success(self):
        admin_obj = self._messaging_admin()
        b1 = self._create_bedna_in_state(
            StavBednyChoice.PRIJATO,
            zinkovat=ZinkovaniChoice.NEZADANO,
        )
        b2 = self._create_bedna_in_state(
            StavBednyChoice.PRIJATO,
            zinkovat=ZinkovaniChoice.NEZINKOVAT,
        )
        req = self.get_request('post')
        resp = actions.oznacit_k_zinkovani_action(admin_obj, req, Bedna.objects.filter(id__in=[b1.id, b2.id]))

        self.assertIsNone(resp)
        b1.refresh_from_db()
        b2.refresh_from_db()
        self.assertEqual(b1.zinkovat, ZinkovaniChoice.ZINKOVAT)
        self.assertEqual(b2.zinkovat, ZinkovaniChoice.ZINKOVAT)

    def test_oznacit_k_zinkovani_action_rejects_invalid(self):
        admin_obj = self._messaging_admin()
        bedna = self._create_bedna_in_state(
            StavBednyChoice.PRIJATO,
            zinkovat=ZinkovaniChoice.V_ZINKOVNE,
        )
        req = self.get_request('post')
        resp = actions.oznacit_k_zinkovani_action(admin_obj, req, Bedna.objects.filter(id=bedna.id))

        self.assertIsNone(resp)
        bedna.refresh_from_db()
        self.assertEqual(bedna.zinkovat, ZinkovaniChoice.V_ZINKOVNE)
        self.assertTrue(any('NEZADANO' in m or 'NEZINKOVAT' in m for m in self._messages_texts(req)))

    def test_oznacit_po_zinkovani_action_requires_state(self):
        admin_obj = self._messaging_admin()
        bedna = self._create_bedna_in_state(
            StavBednyChoice.ZKONTROLOVANO,
            zinkovat=ZinkovaniChoice.ZINKOVAT,
        )
        req = self.get_request('post')
        resp = actions.oznacit_po_zinkovani_action(admin_obj, req, Bedna.objects.filter(id=bedna.id))

        self.assertIsNone(resp)
        bedna.refresh_from_db()
        self.assertEqual(bedna.zinkovat, ZinkovaniChoice.ZINKOVAT)
        self.assertTrue(any('V ZINKOVNĚ' in m for m in self._messages_texts(req)))

    def test_oznacit_uvolneno_action_transitions(self):
        admin_obj = self._messaging_admin()
        b1 = self._create_bedna_in_state(
            StavBednyChoice.ZKONTROLOVANO,
            zinkovat=ZinkovaniChoice.V_ZINKOVNE,
        )
        b2 = self._create_bedna_in_state(
            StavBednyChoice.ZKONTROLOVANO,
            zinkovat=ZinkovaniChoice.POZINKOVANO,
        )
        req = self.get_request('post')
        resp = actions.oznacit_uvolneno_action(admin_obj, req, Bedna.objects.filter(id__in=[b1.id, b2.id]))

        self.assertIsNone(resp)
        b1.refresh_from_db()
        b2.refresh_from_db()
        self.assertEqual(b1.zinkovat, ZinkovaniChoice.UVOLNENO)
        self.assertEqual(b2.zinkovat, ZinkovaniChoice.UVOLNENO)

    def test_uvolnit_pozastavene_bedny_action_success(self):
        admin_obj = self._messaging_admin()
        b1 = self._create_bedna_in_state(StavBednyChoice.PRIJATO)
        b2 = self._create_bedna_in_state(StavBednyChoice.K_EXPEDICI)
        b1.pozastaveno = True
        b2.pozastaveno = True
        b1.save(update_fields=['pozastaveno'])
        b2.save(update_fields=['pozastaveno'])

        req = self.get_request('post')
        resp = actions.uvolnit_pozastavene_bedny_action(
            admin_obj,
            req,
            Bedna.objects.filter(id__in=[b1.id, b2.id]),
        )

        self.assertIsNone(resp)
        b1.refresh_from_db()
        b2.refresh_from_db()
        self.assertFalse(b1.pozastaveno)
        self.assertFalse(b2.pozastaveno)
        self.assertTrue(any('Uvolněno: 2 beden.' in m for m in self._messages_texts(req)))

    def test_uvolnit_pozastavene_bedny_action_rejects_non_paused(self):
        admin_obj = self._messaging_admin()
        b1 = self._create_bedna_in_state(StavBednyChoice.PRIJATO)
        b2 = self._create_bedna_in_state(StavBednyChoice.PRIJATO)
        b1.pozastaveno = True
        b2.pozastaveno = False
        b1.save(update_fields=['pozastaveno'])
        b2.save(update_fields=['pozastaveno'])

        req = self.get_request('post')
        resp = actions.uvolnit_pozastavene_bedny_action(
            admin_obj,
            req,
            Bedna.objects.filter(id__in=[b1.id, b2.id]),
        )

        self.assertIsNone(resp)
        b1.refresh_from_db()
        b2.refresh_from_db()
        self.assertTrue(b1.pozastaveno)
        self.assertFalse(b2.pozastaveno)
        self.assertTrue(any('Některé vybrané bedny nejsou pozastavené.' in m for m in self._messages_texts(req)))

    def test_uvolnit_pozastavene_bedny_action_rejects_expedovano(self):
        admin_obj = self._messaging_admin()
        bedna = self._create_bedna_in_state(StavBednyChoice.EXPEDOVANO)
        bedna.pozastaveno = True
        bedna.save(update_fields=['pozastaveno'])

        req = self.get_request('post')
        resp = actions.uvolnit_pozastavene_bedny_action(
            admin_obj,
            req,
            Bedna.objects.filter(id=bedna.id),
        )

        self.assertIsNone(resp)
        bedna.refresh_from_db()
        self.assertTrue(bedna.pozastaveno)
        self.assertTrue(any('Některé vybrané bedny jsou ve stavu EXPEDOVANO a nelze je uvolnit.' in m for m in self._messages_texts(req)))

    def test_oznacit_nefakturovat_action_success(self):
        admin_obj = self._messaging_admin()
        b1 = self._create_bedna_in_state(StavBednyChoice.PRIJATO)
        b2 = self._create_bedna_in_state(StavBednyChoice.ZAKALENO)
        b1.fakturovat = True
        b2.fakturovat = True
        b1.save(update_fields=['fakturovat'])
        b2.save(update_fields=['fakturovat'])

        req = self.get_request('post')
        resp = actions.oznacit_nefakturovat_action(
            admin_obj,
            req,
            Bedna.objects.filter(id__in=[b1.id, b2.id]),
        )

        self.assertIsNone(resp)
        b1.refresh_from_db()
        b2.refresh_from_db()
        self.assertFalse(b1.fakturovat)
        self.assertFalse(b2.fakturovat)
        self.assertTrue(any('Označeno nefakturovat: 2 beden.' in m for m in self._messages_texts(req)))

    def test_oznacit_nefakturovat_action_rejects_already_non_fakturovat(self):
        admin_obj = self._messaging_admin()
        b1 = self._create_bedna_in_state(StavBednyChoice.PRIJATO)
        b2 = self._create_bedna_in_state(StavBednyChoice.PRIJATO)
        b1.fakturovat = True
        b2.fakturovat = False
        b1.save(update_fields=['fakturovat'])
        b2.save(update_fields=['fakturovat'])

        req = self.get_request('post')
        resp = actions.oznacit_nefakturovat_action(
            admin_obj,
            req,
            Bedna.objects.filter(id__in=[b1.id, b2.id]),
        )

        self.assertIsNone(resp)
        b1.refresh_from_db()
        b2.refresh_from_db()
        self.assertTrue(b1.fakturovat)
        self.assertFalse(b2.fakturovat)
        self.assertTrue(any('Některé vybrané bedny už jsou označené jako nefakturovat.' in m for m in self._messages_texts(req)))

    def test_oznacit_nefakturovat_action_rejects_expedovano(self):
        admin_obj = self._messaging_admin()
        bedna = self._create_bedna_in_state(StavBednyChoice.EXPEDOVANO)
        bedna.fakturovat = True
        bedna.save(update_fields=['fakturovat'])

        req = self.get_request('post')
        resp = actions.oznacit_nefakturovat_action(
            admin_obj,
            req,
            Bedna.objects.filter(id=bedna.id),
        )

        self.assertIsNone(resp)
        bedna.refresh_from_db()
        self.assertTrue(bedna.fakturovat)
        self.assertTrue(any('Některé vybrané bedny jsou ve stavu EXPEDOVANO a nelze je označit jako nefakturovat.' in m for m in self._messages_texts(req)))


class RozpracovanostCommandTests(ActionsBase):
    def test_rozpracovanost_command_uses_only_fakturovat_true(self):
        fakturovana = self._create_bedna_in_state(StavBednyChoice.ZKONTROLOVANO)
        nefakturovana = self._create_bedna_in_state(StavBednyChoice.ZKONTROLOVANO)
        nefakturovana.fakturovat = False
        nefakturovana.save(update_fields=['fakturovat'])

        call_command('rozpracovanost')

        snapshot = Rozpracovanost.objects.latest('cas_zaznamu')
        snapshots = RozpracovanostBednaSnapshot.objects.filter(rozpracovanost=snapshot)
        self.assertEqual(snapshots.count(), 1)
        self.assertEqual(snapshots.first().bedna_id, fakturovana.id)

    def test_rozpracovanost_command_creates_snapshot_with_status_fields(self):
        bedna = self._create_bedna_in_state(
            StavBednyChoice.ZKONTROLOVANO,
            tryskat=TryskaniChoice.OTRYSKANA,
            rovnat=RovnaniChoice.ROVNA,
            zinkovat=ZinkovaniChoice.ZINKOVAT,
        )

        call_command('rozpracovanost')

        snapshot = Rozpracovanost.objects.latest('cas_zaznamu')
        snapshots = RozpracovanostBednaSnapshot.objects.filter(rozpracovanost=snapshot)
        self.assertEqual(snapshots.count(), 1)
        snap = snapshots.first()
        self.assertEqual(snap.bedna_id, bedna.id)
        self.assertEqual(snap.stav_bedny, StavBednyChoice.ZKONTROLOVANO)
        self.assertEqual(snap.tryskat, TryskaniChoice.OTRYSKANA)
        self.assertEqual(snap.rovnat, RovnaniChoice.ROVNA)
        self.assertEqual(snap.zinkovat, ZinkovaniChoice.ZINKOVAT)

    def test_rozpracovanost_command_dry_run_creates_no_snapshot(self):
        self._create_bedna_in_state(
            StavBednyChoice.ZAKALENO,
            tryskat=TryskaniChoice.SPINAVA,
            rovnat=RovnaniChoice.KRIVA,
            zinkovat=ZinkovaniChoice.V_ZINKOVNE,
        )

        call_command('rozpracovanost', '--dry-run')

        self.assertEqual(Rozpracovanost.objects.count(), 0)
        self.assertEqual(RozpracovanostBednaSnapshot.objects.count(), 0)

