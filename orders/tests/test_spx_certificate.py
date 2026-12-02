from decimal import Decimal
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth.models import Permission
from django.contrib.messages.storage.fallback import FallbackStorage
from django.template.loader import render_to_string
from django.test import RequestFactory, override_settings
from django.urls import reverse

from orders.actions import tisk_protokolu_kamionu_vydej_action
from orders.admin import KamionAdmin
from orders.choices import KamionChoice, TypZkouskyChoice, UvolneniKontrolyChoice
from orders.models import Bedna, Kamion, KontrolaBedny, MereniBedny, Zakazka
from orders.services.exceptions import ServiceValidationError
from orders.services.spx_certificate_service import DEVIATION_LABELS, build_spx_certificate_rows
from orders.tests.test_kontrola_bedny import KontrolaBednyTestBase


@override_settings(SECURE_SSL_REDIRECT=False)
class SpxCertificateTests(KontrolaBednyTestBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.order = cls.bedna.zakazka
        customer = cls.order.kamion_prijem.zakaznik
        customer.zkratka = 'SPX'
        customer.save(update_fields=['zkratka'])
        cls.truck = Kamion.objects.create(
            zakaznik=customer, datum=cls.order.kamion_prijem.datum,
            prijem_vydej=KamionChoice.VYDEJ,
        )
        cls.order.kamion_vydej = cls.truck
        cls.order.save(update_fields=['kamion_vydej'])
        cls.control = KontrolaBedny.objects.create(
            bedna=cls.bedna, uvolneni=UvolneniKontrolyChoice.UVOLNENO,
        )
        for kind, value in (
            (TypZkouskyChoice.TVRDOST_POVRCHU, '350.1234'),
            (TypZkouskyChoice.TVRDOST_JADRA, '340'),
            (TypZkouskyChoice.PROHYB_PO_TZ, '0.25'),
        ):
            MereniBedny.objects.create(kontrola=cls.control, typ_zkousky=kind, poradi=1, hodnota=value)
        cls.user.is_staff = True
        cls.user.save(update_fields=['is_staff'])
        cls.user.user_permissions.add(Permission.objects.get(
            content_type__app_label='orders', codename='view_kamion',
        ))
        cls.url = reverse('protokol_kamion_vydej_pdf', args=[cls.truck.pk])

    def add_crate(self, *, order=None, number=None, measured=True):
        crate = Bedna.objects.create(zakazka=order or self.order)
        if number is not None:
            crate.cislo_bedny = number
            crate.save(update_fields=['cislo_bedny'])
        control = KontrolaBedny.objects.create(bedna=crate, uvolneni=UvolneniKontrolyChoice.UVOLNENO)
        if measured:
            for kind, value in (
                (TypZkouskyChoice.TVRDOST_POVRCHU, 360),
                (TypZkouskyChoice.TVRDOST_JADRA, 345),
                (TypZkouskyChoice.PROHYB_PO_TZ, '0.3'),
            ):
                MereniBedny.objects.create(kontrola=control, typ_zkousky=kind, poradi=1, hodnota=value)
        return crate, control

    def action(self, queryset=None):
        request = RequestFactory().post('/admin/orders/kamion/')
        request.user = self.user
        request.session = {}
        request._messages = FallbackStorage(request)
        response = tisk_protokolu_kamionu_vydej_action(
            KamionAdmin(Kamion, admin.site), request,
            queryset if queryset is not None else Kamion.objects.filter(pk=self.truck.pk),
        )
        return response, [str(message) for message in request._messages]

    def test_one_two_and_three_crates_use_first_values_only(self):
        """Skutečný počet beden určuje počet hodnot; další měření se netisknou."""
        MereniBedny.objects.create(
            kontrola=self.control, typ_zkousky=TypZkouskyChoice.TVRDOST_POVRCHU,
            poradi=2, hodnota=999,
        )
        for count in range(1, 4):
            with self.subTest(crates=count):
                row = build_spx_certificate_rows(self.truck)[0]
                self.assertEqual(len(row['tvrdost_povrchu']), count)
                self.assertEqual(len(row['tvrdost_jadra']), count)
                self.assertEqual(len(row['hazeni']), count)
                self.assertEqual(row['tvrdost_povrchu'][0], Decimal('350.1234'))
                self.assertNotIn(Decimal('999'), row['tvrdost_povrchu'])
                self.assertEqual((row['ohyb'], row['krut']), ('OK', 'OK'))
            self.add_crate(measured=count < 3)
        self.assertEqual(len(build_spx_certificate_rows(self.truck)[0]['hazeni']), 3)

    def test_crates_are_selected_by_number_instead_of_creation_order(self):
        """První tři bedny se určují číslem bedny, nezávisle na ID."""
        last, _ = self.add_crate(number=self.bedna.cislo_bedny + 10, measured=False)
        third, _ = self.add_crate(number=self.bedna.cislo_bedny + 5)
        second, _ = self.add_crate(number=self.bedna.cislo_bedny + 1)
        row = build_spx_certificate_rows(self.truck)[0]
        self.assertEqual([crate.pk for crate in row['bedny']], [self.bedna.pk, second.pk, third.pk, last.pk])
        self.assertEqual(row['tvrdost_jadra'], [Decimal(340), Decimal(345), Decimal(345)])

    def test_deflection_prefers_straightening_including_zero_and_preserves_precision(self):
        """Fáze prohybu se volí samostatně pro každou bednu, včetně nuly."""
        second, control = self.add_crate()
        third, third_control = self.add_crate()
        MereniBedny.objects.create(
            kontrola=control, typ_zkousky=TypZkouskyChoice.PROHYB_PO_ROVNANI, poradi=3, hodnota=0,
        )
        MereniBedny.objects.create(
            kontrola=control, typ_zkousky=TypZkouskyChoice.PROHYB_PO_ROVNANI, poradi=4, hodnota=99,
        )
        MereniBedny.objects.create(
            kontrola=third_control, typ_zkousky=TypZkouskyChoice.PROHYB_PO_ROVNANI,
            poradi=1, hodnota='0.1234',
        )
        MereniBedny.objects.create(
            kontrola=self.control, typ_zkousky=TypZkouskyChoice.PROHYB_PO_KOULENI,
            poradi=1, hodnota=99,
        )
        self.assertEqual(build_spx_certificate_rows(self.truck)[0]['hazeni'], [Decimal('.25'), 0, Decimal('.1234')])

    def test_missing_measurements_are_reported_without_substitution_from_later_crates(self):
        """Chybějící zkoušky prvních beden se nenahradí čtvrtou bednou ani ručními poli."""
        self.add_crate()
        third, control = self.add_crate(measured=False)
        self.add_crate()
        self.order.tvrdost_povrchu = 'legacy'
        self.order.tvrdost_jadra = 'legacy'
        self.order.hazeni = 'legacy'
        self.order.save()
        with self.assertRaises(ServiceValidationError) as caught:
            build_spx_certificate_rows(self.truck)
        message = str(caught.exception)
        self.assertIn(str(third.cislo_bedny), message)
        self.assertIn('Tvrdost povrchu', message)
        self.assertIn('Tvrdost jádra', message)
        self.assertIn('Prohyb po rovnání i Prohyb po TZ', message)

    def test_missing_control_blocks_selected_crate(self):
        """Chybějící kontrola vede k přehlednému hlášení chybějících měření."""
        self.control.delete()
        with self.assertRaisesMessage(ServiceValidationError, f'bedna {self.bedna.cislo_bedny}'):
            build_spx_certificate_rows(self.truck)

    def test_each_mechanical_reason_on_fourth_crate_blocks_entire_certificate(self):
        """Neshoda ohybu i obou krutů blokuje tisk také mimo tři vzorkované bedny."""
        self.add_crate()
        self.add_crate()
        fourth, control = self.add_crate(measured=False)
        control.uvolneni = UvolneniKontrolyChoice.NESHODA
        for field, label in (
            ('neshoda_ohyb_nizky', 'Ohyb nízký'),
            ('neshoda_krut_nizky', 'Krut nízký'),
            ('neshoda_krut_vysoky', 'Krut vysoký'),
        ):
            with self.subTest(reason=field):
                setattr(control, field, True)
                control.save()
                with self.assertRaises(ServiceValidationError) as caught:
                    build_spx_certificate_rows(self.truck)
                self.assertIn(str(fourth.cislo_bedny), str(caught.exception))
                self.assertIn(label, str(caught.exception))
                setattr(control, field, False)

    def test_qs_release_and_resolved_historical_nonconformity_give_ok(self):
        """QS s odchylkou ani starší vyřešená neshoda neblokují mechanické OK."""
        self.control.neshoda_krut_nizky = True
        self.control.neshoda_ohyb_nizky = True
        for status in (
            UvolneniKontrolyChoice.NESHODA, UvolneniKontrolyChoice.UVOLNENO_S_ODCHYLKOU,
            UvolneniKontrolyChoice.UVOLNENO,
        ):
            self.control.uvolneni = status
            self.control.save()
            if status != UvolneniKontrolyChoice.NESHODA:
                row = build_spx_certificate_rows(self.truck)[0]
                self.assertEqual((row['ohyb'], row['krut']), ('OK', 'OK'))
        self.assertTrue(self.control.history.filter(uvolneni=UvolneniKontrolyChoice.NESHODA).exists())

    def test_unrelated_nonconformity_does_not_change_mechanical_result(self):
        """Ohyb a krut se odvozují pouze z odpovídajících důvodů neshody."""
        self.control.uvolneni = UvolneniKontrolyChoice.NESHODA
        self.control.neshoda_vrstva = True
        self.control.save()
        row = build_spx_certificate_rows(self.truck)[0]
        self.assertEqual((row['ohyb'], row['krut']), ('OK', 'OK'))

    def test_partial_outbound_order_is_independent_from_original_and_other_shipments(self):
        """Původní část a jiný výdej stejného artiklu nemění výběr ani neshody."""
        original = self.order
        original.kamion_vydej = None
        original.save(update_fields=['kamion_vydej'])
        self.control.uvolneni = UvolneniKontrolyChoice.NESHODA
        self.control.neshoda_krut_vysoky = True
        self.control.save()
        shipped = Zakazka.objects.create(
            kamion_prijem=original.kamion_prijem, kamion_vydej=self.truck,
            puvodni_zakazka=original, artikl=original.artikl, predpis=original.predpis,
            typ_hlavy=original.typ_hlavy, prumer=original.prumer, delka=original.delka, popis='Výdej části',
        )
        crate, _ = self.add_crate(order=shipped)
        other_truck = Kamion.objects.create(
            zakaznik=self.truck.zakaznik, datum=self.truck.datum, prijem_vydej=KamionChoice.VYDEJ,
        )
        other_order = Zakazka.objects.create(
            kamion_prijem=original.kamion_prijem, kamion_vydej=other_truck,
            puvodni_zakazka=original, artikl=original.artikl, predpis=original.predpis,
            typ_hlavy=original.typ_hlavy, prumer=original.prumer, delka=original.delka, popis='Jiný výdej',
        )
        _, other_control = self.add_crate(order=other_order)
        other_control.uvolneni = UvolneniKontrolyChoice.NESHODA
        other_control.neshoda_ohyb_nizky = True
        other_control.save()
        rows = build_spx_certificate_rows(self.truck)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['zakazka'].pk, shipped.pk)
        self.assertEqual([bedna.pk for bedna in rows[0]['bedny']], [crate.pk])
        self.assertEqual(rows[0]['tvrdost_povrchu'], [Decimal(360)])

    def test_rendering_stacks_values_and_does_not_write_manual_fields_or_history(self):
        """Každá hodnota má vlastní řádek; tisk nepřepisuje ruční pole ani audit."""
        self.add_crate()
        self.add_crate()
        self.order.tvrdost_povrchu = 'LEGACY_VALUE'
        self.order.save(update_fields=['tvrdost_povrchu'])
        history_count = self.order.history.count()
        rows = build_spx_certificate_rows(self.truck)
        html = render_to_string('orders/protokol_kamion_vydej_spx.html', {
            'kamion': self.truck, 'certificate_rows': rows,
        })
        self.assertIn('<td><div>350,1234</div><div>360</div><div>360</div></td>', html)
        self.assertIn('<td><div>340</div><div>345</div><div>345</div></td>', html)
        self.assertIn('<td><div>0,25</div><div>0,3</div><div>0,3</div></td>', html)
        self.assertNotIn('LEGACY_VALUE', html)
        self.order.refresh_from_db()
        self.assertEqual(self.order.tvrdost_povrchu, 'LEGACY_VALUE')
        self.assertEqual(self.order.history.count(), history_count)

    def test_pdf_lists_qs_deviations_by_reason_for_all_included_crates(self):
        """PDF seskupí důvody napříč výdejem a zachová identifikaci beden."""
        self.bedna.vyrobni_zakazka = '000123456'
        self.bedna.save(update_fields=['vyrobni_zakazka'])
        self.control.uvolneni = UvolneniKontrolyChoice.UVOLNENO_S_ODCHYLKOU
        self.control.neshoda_tvrdost_povrchu_vysoka = True
        self.control.neshoda_krut_vysoky = True
        self.control.save()

        duplicate, duplicate_control = self.add_crate()
        duplicate.vyrobni_zakazka = self.bedna.vyrobni_zakazka
        duplicate.save(update_fields=['vyrobni_zakazka'])
        duplicate_control.uvolneni = UvolneniKontrolyChoice.UVOLNENO_S_ODCHYLKOU
        duplicate_control.neshoda_tvrdost_povrchu_vysoka = True
        duplicate_control.neshoda_vrstva = True
        duplicate_control.save()

        _, released_control = self.add_crate()
        released_control.neshoda_krivost = True
        released_control.save()
        fourth, fourth_control = self.add_crate(measured=False)
        fourth_control.uvolneni = UvolneniKontrolyChoice.UVOLNENO_S_ODCHYLKOU
        fourth_control.neshoda_tvrdost_povrchu_vysoka = True
        fourth_control.save()

        other_order = self.make_unshipped_order()
        other_order.kamion_vydej = self.truck
        other_order.save(update_fields=['kamion_vydej'])
        other_crate, other_control = self.add_crate(order=other_order)
        other_crate.vyrobni_zakazka = '987654321'
        other_crate.save(update_fields=['vyrobni_zakazka'])
        other_control.uvolneni = UvolneniKontrolyChoice.UVOLNENO_S_ODCHYLKOU
        other_control.neshoda_tvrdost_povrchu_vysoka = True
        other_control.save()

        atypical, atypical_control = self.add_crate(measured=False)
        Bedna.objects.filter(pk=atypical.pk).update(atypicky_prubeh=True)
        atypical_control.uvolneni = UvolneniKontrolyChoice.UVOLNENO_S_ODCHYLKOU
        atypical_control.neshoda_tvrdost_jadra_nizka = True
        atypical_control.save()

        self.client.force_login(self.user)
        with patch('orders.views.HTML') as renderer:
            renderer.return_value.write_pdf.return_value = b'%PDF-test'
            self.assertEqual(self.client.get(self.url).status_code, 200)
        html = renderer.call_args.kwargs['string']
        notices = ' '.join(html[html.index('We hereby confirm that the parts listed above'):].split('<hr>', 1)[0].split())
        self.assertIn(
            'The deviations <strong>torsional strength high</strong> for the orders <strong>000123456</strong>, '
            '<strong>surface hardness high</strong> for the orders '
            f'<strong>000123456, 987654321</strong> and crates <strong>{fourth.cislo_bedny}</strong> '
            'and <strong>nonconforming CHD</strong> for the orders <strong>000123456</strong> '
            'were accepted by the customer under special authorisation.',
            notices,
        )
        self.assertNotIn('throwing out of tolerance', notices)
        self.assertNotIn('core hardness low', notices)
        self.assertEqual(notices.count('accepted by the customer under special authorisation.'), 1)
        self.assertEqual(notices.count('does not constitute a permanent amendment to the technical specification.'), 1)

    def test_single_deviation_uses_singular_approval_sentence(self):
        """U jedné odchylky se tiskne původní věta s důvodem i číslem uvnitř."""
        html = render_to_string('orders/protokol_kamion_vydej_spx.html', {
            'kamion': self.truck,
            'certificate_deviations': [{'label': 'surface hardness high', 'orders': ['123456789'], 'crates': []}],
        })
        self.assertIn(
            'The deviation <strong>surface hardness high</strong> for the orders <strong>123456789</strong> '
            'was accepted by the customer under special authorisation. '
            'This authorisation applies exclusively to the specified batches '
            'and does not constitute a permanent amendment to the technical specification.',
            ' '.join(html.split()),
        )

    def test_every_deviation_reason_has_an_english_certificate_label(self):
        """Přidání dalšího důvodu vyžaduje doplnění překladu certifikátu."""
        self.assertCountEqual(DEVIATION_LABELS, KontrolaBedny.NESHODA_FIELDS)

    def test_action_redirects_only_with_valid_measurements(self):
        """Akce otevře PDF a při chybě zůstane v adminu s vysvětlením."""
        response, messages = self.action()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, self.url)
        self.control.mereni.all().delete()
        response, messages = self.action()
        self.assertIsNone(response)
        self.assertIn(f'bedna {self.bedna.cislo_bedny}', ' '.join(messages))

    def test_other_customers_are_rejected_by_action_and_direct_link(self):
        """Omezení na SPX platí pro akci i přímý odkaz bez chybějící šablony."""
        customer = self.truck.zakaznik
        customer.zkratka = 'EUR'
        customer.save(update_fields=['zkratka'])
        response, messages = self.action()
        self.assertIsNone(response)
        self.assertIn('pouze pro kamiony výdej zákazníka SPX', ' '.join(messages))
        self.client.force_login(self.user)
        with patch('orders.views.HTML') as renderer:
            self.assertContains(self.client.get(self.url), 'SPX', status_code=400)
            renderer.assert_not_called()

    def test_empty_truck_and_empty_order_are_rejected(self):
        """Certifikát nepotvrdí prázdný kamion ani zakázku bez beden."""
        Bedna.objects.filter(pk=self.bedna.pk).update(zakazka=self.make_unshipped_order())
        with self.assertRaisesMessage(ServiceValidationError, 'nemá žádné bedny'):
            build_spx_certificate_rows(self.truck)
        self.order.kamion_vydej = None
        self.order.save(update_fields=['kamion_vydej'])
        with self.assertRaisesMessage(ServiceValidationError, 'nemá žádné výdejové zakázky'):
            build_spx_certificate_rows(self.truck)

    def test_mixed_shipment_excludes_atypical_crates_from_measurements_and_pdf(self):
        """Atypické bedny ani čistě atypické zakázky se do certifikátu nezahrnou."""
        Bedna.objects.filter(pk=self.bedna.pk).update(
            atypicky_prubeh=True, hmotnost=300, vyrobni_zakazka='ATYP-1',
        )
        self.control.uvolneni = UvolneniKontrolyChoice.NESHODA
        self.control.neshoda_krut_vysoky = True
        self.control.save()
        Bedna.objects.create(zakazka=self.order, atypicky_prubeh=True, hmotnost=400, vyrobni_zakazka='ATYP-2')
        standard_crates = [self.add_crate()[0] for _ in range(3)]
        for crate, weight in zip(standard_crates, (10, 20, 60)):
            crate.hmotnost = weight
            crate.vyrobni_zakazka = f'BEZNA-{weight}'
            crate.save(update_fields=['hmotnost', 'vyrobni_zakazka'])

        atypical_order = self.make_unshipped_order()
        atypical_order.artikl = 'ATYP-ARTIKL'
        atypical_order.kamion_vydej = self.truck
        atypical_order.save(update_fields=['artikl', 'kamion_vydej'])
        Bedna.objects.create(zakazka=atypical_order, atypicky_prubeh=True, hmotnost=500)

        self.assertEqual(self.action()[0].url, self.url)
        self.client.force_login(self.user)
        with patch('orders.views.HTML') as renderer:
            renderer.return_value.write_pdf.return_value = b'%PDF-test'
            self.assertEqual(self.client.get(self.url).status_code, 200)
        html = renderer.call_args.kwargs['string']
        self.assertIn('<td class="value">90 kg</td>', html)
        self.assertIn('<td><div>360</div><div>360</div><div>360</div></td>', html)
        for weight in (10, 20, 60):
            self.assertIn(f'<li>BEZNA-{weight}</li>', html)
        self.assertNotIn('ATYP-', html)
        self.assertNotIn('350,1234', html)

    def test_only_atypical_crates_give_clear_message_without_rendering_pdf(self):
        """I uložená měření atypické bedny neposkytují podklad pro tento certifikát."""
        Bedna.objects.filter(pk=self.bedna.pk).update(atypicky_prubeh=True)
        response, messages = self.action()
        reason = 'Kamion obsahuje pouze bedny s atypickým průběhem.'
        self.assertIsNone(response)
        self.assertIn(reason, ' '.join(messages))

        self.client.force_login(self.user)
        with patch('orders.views.HTML') as renderer:
            self.assertContains(self.client.get(self.url), reason, status_code=400)
            renderer.assert_not_called()

    def make_unshipped_order(self):
        return Zakazka.objects.create(
            kamion_prijem=self.order.kamion_prijem, artikl='Nevydaná', predpis=self.order.predpis,
            typ_hlavy=self.order.typ_hlavy, prumer=8, delka=100, popis='Nevydaná',
        )

    def test_direct_link_revalidates_after_action(self):
        """Změna měření nebo neshody po akci zablokuje následné otevření PDF."""
        self.assertEqual(self.action()[0].status_code, 302)
        self.control.uvolneni = UvolneniKontrolyChoice.NESHODA
        self.control.neshoda_krut_vysoky = True
        self.control.save()
        self.client.force_login(self.user)
        with patch('orders.views.HTML') as renderer:
            response = self.client.get(self.url)
            self.assertContains(response, 'Krut vysoký', status_code=400)
            renderer.assert_not_called()
        self.control.uvolneni = UvolneniKontrolyChoice.UVOLNENO
        self.control.save()
        self.control.mereni.filter(typ_zkousky=TypZkouskyChoice.TVRDOST_JADRA).delete()
        self.assertContains(self.client.get(self.url), 'Tvrdost jádra', status_code=400)

    def test_direct_link_requires_permission_and_produces_pdf(self):
        """PDF je dostupné po přihlášení s oprávněním prohlížet kamiony."""
        self.truck.cislo_dl = 'EXP-024-2026-SPX'
        self.truck.save(update_fields=['cislo_dl'])
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.user)
        with patch('orders.views.HTML') as renderer:
            renderer.return_value.write_pdf.return_value = b'%PDF-test'
            response = self.client.get(self.url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response['Content-Type'], 'application/pdf')
            self.assertEqual(
                response['Content-Disposition'],
                "inline; filename=\"3_1_EXP_024_2026.pdf\"; filename*=UTF-8''3_1_EXP_024_2026.pdf",
            )
            self.assertEqual(response.content, b'%PDF-test')
            renderer.return_value.write_pdf.assert_called_once()
            self.assertNotIn('class="deviation-notice"', renderer.call_args.kwargs['string'])
        self.user.user_permissions.clear()
        self.assertEqual(self.client.get(self.url).status_code, 403)
