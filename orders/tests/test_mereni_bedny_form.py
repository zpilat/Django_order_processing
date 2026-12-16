from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import override_settings
from django.urls import reverse

from orders.choices import RovnaniChoice, StavBednyChoice, TryskaniChoice, TypZkouskyChoice, UvolneniKontrolyChoice
from orders.models import Bedna, KontrolaBedny, MereniBedny
from orders.tests.test_kontrola_bedny import KontrolaBednyTestBase


class MereniBednyFormTests(KontrolaBednyTestBase):
    def setUp(self):
        self.bedna.stav_bedny = StavBednyChoice.ZAKALENO
        self.bedna.hmotnost = Decimal('10')
        self.bedna.tara = Decimal('1')
        self.bedna.mnozstvi = 100
        self.bedna.save(update_fields=['stav_bedny', 'hmotnost', 'tara', 'mnozstvi'])
        self.user.user_permissions.add(Permission.objects.get(codename='mark_bedna_zkontrolovano'))
        self.client.force_login(self.user)
        self.url = self.url_for(TypZkouskyChoice.TVRDOST_POVRCHU)

    def url_for(self, kind):
        return reverse('bedna_mereni_zkousky', args=[self.bedna.cislo_bedny, kind])

    def create_measurement(self, *, kind=TypZkouskyChoice.TVRDOST_POVRCHU, order=1, value='580'):
        kontrola, _ = KontrolaBedny.objects.get_or_create(bedna=self.bedna)
        return MereniBedny.objects.create(
            kontrola=kontrola, typ_zkousky=kind, poradi=order,
            hodnota=Decimal(value), zmeril=self.user,
        )

    def payload(self, response, rows):
        data = {
            'snapshot': response.context['snapshot'],
            'mereni-TOTAL_FORMS': str(len(rows)),
            'mereni-INITIAL_FORMS': str(len(response.context['formset'].measurements)),
        }
        for index, row in enumerate(rows):
            data.update({f'mereni-{index}-{key}': str(value) for key, value in row.items()})
        return data

    def test_save_and_continue_follows_inspection_order_even_with_failed_deflection(self):
        customer = self.bedna.zakazka.kamion_prijem.zakaznik
        customer.zkratka = 'EUR'
        customer.max_krivych_vrutu = 0
        customer.save(update_fields=['zkratka', 'max_krivych_vrutu'])
        steps = (
            (TypZkouskyChoice.PROHYB_PO_TZ, '0.9', TypZkouskyChoice.OHYB, 'Ohyb'),
            (TypZkouskyChoice.OHYB, '45', TypZkouskyChoice.KRUT, 'Krut'),
            (TypZkouskyChoice.KRUT, '12', TypZkouskyChoice.TVRDOST_POVRCHU, 'Tvrdost povrchu'),
            (TypZkouskyChoice.TVRDOST_POVRCHU, '580', TypZkouskyChoice.TVRDOST_JADRA, 'Tvrdost jádra'),
            (TypZkouskyChoice.TVRDOST_JADRA, '390', TypZkouskyChoice.VRSTVA, 'Vrstvu'),
        )
        for kind, value, next_kind, next_label in steps:
            with self.subTest(kind=kind):
                url = self.url_for(kind)
                page = self.client.get(url)
                self.assertContains(page, f'Uložit a přejít na <span class="d-inline-block">{next_label}</span>')
                data = self.payload(page, [{'hodnota': value}])
                data['action'] = 'save_and_continue'
                self.assertRedirects(self.client.post(url, data), self.url_for(next_kind))
                item = MereniBedny.objects.get(kontrola__bedna=self.bedna, typ_zkousky=kind)
                self.assertEqual(item.hodnota, Decimal(value))
                self.assertEqual(item.zmeril, self.user)

        overview_url = reverse('bedna_kontrola', args=[self.bedna.cislo_bedny])
        overview = self.client.get(overview_url)
        follow_ups = (TypZkouskyChoice.PROHYB_PO_KOULENI, TypZkouskyChoice.PROHYB_PO_ROVNANI)
        self.assertEqual(
            [row['typ'] for row in overview.context['zkousky']],
            [kind for kind, *_ in steps] + [TypZkouskyChoice.VRSTVA, *follow_ups],
        )
        for kind in (TypZkouskyChoice.VRSTVA, *follow_ups):
            with self.subTest(kind=kind):
                url = self.url_for(kind)
                page = self.client.get(url)
                self.assertNotContains(page, 'save_and_continue')
                self.assertRedirects(self.client.post(url, self.payload(page, [{'hodnota': '1'}])), overview_url)

    def test_save_and_continue_skips_hardness_on_unselected_crate(self):
        other = Bedna.objects.create(
            zakazka=self.bedna.zakazka, stav_bedny=StavBednyChoice.ZAKALENO,
            hmotnost=10, tara=1, mnozstvi=100,
        )
        url = reverse('bedna_mereni_zkousky', args=[other.cislo_bedny, TypZkouskyChoice.KRUT])
        page = self.client.get(url)
        self.assertContains(page, 'Uložit a přejít na <span class="d-inline-block">Vrstvu</span>')
        data = self.payload(page, [{'hodnota': '12'}])
        data['action'] = 'save_and_continue'
        self.assertRedirects(
            self.client.post(url, data),
            reverse('bedna_mereni_zkousky', args=[other.cislo_bedny, TypZkouskyChoice.VRSTVA]),
        )
        self.assertTrue(MereniBedny.objects.filter(kontrola__bedna=other, typ_zkousky=TypZkouskyChoice.KRUT).exists())

    def test_saved_straightening_locks_heat_treatment_get_and_stale_post(self):
        item = self.create_measurement(kind=TypZkouskyChoice.PROHYB_PO_TZ, value='0.9')
        url = self.url_for(TypZkouskyChoice.PROHYB_PO_TZ)
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.create_measurement(kind=TypZkouskyChoice.PROHYB_PO_ROVNANI, value='0.1')
        history = MereniBedny.history.count()
        self.assertEqual(self.client.get(url).status_code, 403)
        for rows in (
            [{'id': item.pk, 'hodnota': '0.2'}],
            [{'id': item.pk, 'DELETE': 'on'}],
            [{'id': item.pk, 'hodnota': '0.9'}, {'hodnota': '0.2'}],
        ):
            with self.subTest(rows=rows):
                result = self.client.post(url, self.payload(page, rows))
                self.assertEqual(result.status_code, 403)
                item.refresh_from_db()
                self.assertEqual(item.hodnota, Decimal('0.9'))
                self.assertEqual(item.kontrola.mereni.count(), 2)
                self.assertEqual(MereniBedny.history.count(), history)

    def test_removing_last_straightening_value_unlocks_heat_treatment(self):
        self.create_measurement(kind=TypZkouskyChoice.PROHYB_PO_TZ, value='0.9')
        item = self.create_measurement(kind=TypZkouskyChoice.PROHYB_PO_ROVNANI, value='0.1')
        tz_url = self.url_for(TypZkouskyChoice.PROHYB_PO_TZ)
        self.assertEqual(self.client.get(tz_url).status_code, 403)
        straightening_url = self.url_for(TypZkouskyChoice.PROHYB_PO_ROVNANI)
        page = self.client.get(straightening_url)
        result = self.client.post(straightening_url, self.payload(page, [{'id': item.pk, 'DELETE': 'on'}]))
        self.assertRedirects(result, reverse('bedna_kontrola', args=[self.bedna.cislo_bedny]))
        self.assertEqual(self.client.get(tz_url).status_code, 200)
        self.assertTrue(MereniBedny.history.filter(id=item.pk, history_type='-').exists())

    def test_straightening_of_another_crate_does_not_lock_heat_treatment(self):
        other = Bedna.objects.create(zakazka=self.bedna.zakazka)
        kontrola = KontrolaBedny.objects.create(bedna=other)
        MereniBedny.objects.create(
            kontrola=kontrola, typ_zkousky=TypZkouskyChoice.PROHYB_PO_ROVNANI,
            poradi=1, hodnota=Decimal('0.1'),
        )
        self.assertEqual(self.client.get(self.url_for(TypZkouskyChoice.PROHYB_PO_TZ)).status_code, 200)

    def test_get_shows_requirement_and_descriptions_without_creating_control(self):
        customer = self.bedna.zakazka.kamion_prijem.zakaznik
        customer.min_hodnot_tvrdost = 2
        customer.save(update_fields=['min_hodnot_tvrdost'])
        predpis = self.bedna.zakazka.predpis
        predpis.povrch = '550–650 HV'
        predpis.popis_povrch = 'Zkouška na hlavě'
        predpis.popis_povrch_2 = '[3 ks z první bedny ze zakázky]'
        predpis.save()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '550–650 HV')
        self.assertContains(response, 'Zkouška na hlavě')
        self.assertContains(response, '[3 ks z první bedny ze zakázky]')
        self.assertContains(response, f'Požadavek z předpisu {predpis.nazev}')
        self.assertNotContains(response, 'Požadavek zákazníka')
        self.assertNotContains(response, 'QS max.')
        self.assertEqual(len(response.context['formset'].forms), 2)
        self.assertFalse(KontrolaBedny.objects.exists())
        html = response.content.decode('utf-8')
        requirement = html.split('Požadavek z předpisu', 1)[1].split('</section>', 1)[0]
        form = html.split('id="measurement-form"', 1)[1]
        self.assertIn('[3 ks z první bedny ze zakázky]', requirement)
        self.assertNotIn('Rozsah měření podle zákazníka', requirement)
        self.assertIn('Rozsah měření podle zákazníka:', form)
        self.assertIn('Min. 2 vzorky', form)
        self.assertNotIn('[3 ks z první bedny ze zakázky]', form)
        self.assertLess(form.index('Min. 2 vzorky'), form.index('id="measurement-rows"'))

    def test_saving_straightening_measurements_does_not_update_checked_crate_states(self):
        self.bedna.stav_bedny = StavBednyChoice.ZKONTROLOVANO
        self.bedna.rovnat = RovnaniChoice.KRIVA
        self.bedna.tryskat = TryskaniChoice.SPINAVA
        self.bedna.save()
        self.url = self.url_for(TypZkouskyChoice.PROHYB_PO_ROVNANI)
        response = self.client.get(self.url)
        count = self.bedna.history.count()
        result = self.client.post(self.url, self.payload(response, [{'poradi': 1, 'hodnota': '0.1'}]))
        self.assertRedirects(result, reverse('bedna_kontrola', args=[self.bedna.cislo_bedny]))
        self.bedna.refresh_from_db()
        self.assertEqual(self.bedna.rovnat, RovnaniChoice.KRIVA)
        self.assertEqual(self.bedna.tryskat, TryskaniChoice.SPINAVA)
        self.assertEqual(self.bedna.history.count(), count)
        self.assertEqual(MereniBedny.objects.get().hodnota, Decimal('0.1'))

    def test_both_prescription_descriptions_appear_in_requirement_card(self):
        predpis = self.bedna.zakazka.predpis
        description_fields = (
            (TypZkouskyChoice.OHYB, 'popis_ohyb', 'popis_ohyb_2'),
            (TypZkouskyChoice.KRUT, 'popis_krut', 'popis_krut_2'),
            (TypZkouskyChoice.TVRDOST_POVRCHU, 'popis_povrch', 'popis_povrch_2'),
            (TypZkouskyChoice.TVRDOST_JADRA, 'popis_jadro', 'popis_jadro_2'),
            (TypZkouskyChoice.VRSTVA, 'popis_vrstva', 'popis_vrstva_2'),
        )
        for kind, first_field, second_field in description_fields:
            first = f'První popis {kind.value}'
            second = f'Druhý popis {kind.value}'
            setattr(predpis, first_field, first)
            setattr(predpis, second_field, second)
        predpis.save(update_fields=[field for _, first, second in description_fields for field in (first, second)])

        for kind, _, _ in description_fields:
            with self.subTest(kind=kind):
                response = self.client.get(self.url_for(kind))
                html = response.content.decode('utf-8')
                header = html.split('<h1 class="h3 mt-2">', 1)[1].split('</section>', 1)[0]
                requirement = html.split('Požadavek z předpisu', 1)[1].split('</section>', 1)[0]
                self.assertNotIn(f'První popis {kind.value}', header)
                self.assertNotIn(f'Druhý popis {kind.value}', header)
                self.assertIn(f'První popis {kind.value}', requirement)
                self.assertIn(f'Druhý popis {kind.value}', requirement)

    def test_each_type_has_its_own_form(self):
        customer = self.bedna.zakazka.kamion_prijem.zakaznik
        customer.min_hodnot_mechanicke = 7
        customer.min_hodnot_tvrdost = 2
        customer.min_hodnot_prohyb = 3
        customer.pocet_vrutu_pro_kontrolu_prohybu = 25
        customer.zkratka = 'EUR'
        customer.max_krivych_vrutu = 0
        fields = (
            'min_hodnot_mechanicke', 'min_hodnot_tvrdost', 'min_hodnot_prohyb',
            'pocet_vrutu_pro_kontrolu_prohybu',
        )
        customer.save(update_fields=fields + ('zkratka', 'max_krivych_vrutu'))
        self.create_measurement(kind=TypZkouskyChoice.PROHYB_PO_TZ, value='0.9')
        expected = {
            TypZkouskyChoice.OHYB: ('Min. 7 vzorků', 7),
            TypZkouskyChoice.KRUT: ('Min. 7 vzorků', 7),
            TypZkouskyChoice.PROHYB_PO_TZ: ('Min. 3 hodnoty z 25 vzorků', 2),
            TypZkouskyChoice.PROHYB_PO_KOULENI: ('Min. 3 hodnoty z 25 vzorků', 3),
            TypZkouskyChoice.PROHYB_PO_ROVNANI: ('Min. 3 hodnoty z 25 vzorků', 3),
            TypZkouskyChoice.TVRDOST_POVRCHU: ('Min. 2 vzorky', 2),
            TypZkouskyChoice.TVRDOST_JADRA: ('Min. 2 vzorky', 2),
            TypZkouskyChoice.VRSTVA: ('', 1),
        }
        overview_url = reverse('bedna_kontrola', args=[self.bedna.cislo_bedny])
        overview = self.client.get(overview_url)
        self.assertEqual(
            {item['typ']: item['rozsah_mereni'] for item in overview.context['zkousky']},
            {kind: scope for kind, (scope, _) in expected.items()},
        )
        overview_rows = overview.content.decode('utf-8').split('<div class="list-group-item')[1:]
        for item, row in zip(overview.context['zkousky'], overview_rows, strict=True):
            kind = TypZkouskyChoice(item['typ'])
            scope, form_count = expected[kind]
            response = self.client.get(self.url_for(kind))
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, kind.label)
            self.assertContains(response, 'autofocus', count=1)
            self.assertContains(response, '<form method="post" novalidate autocomplete="off" id="measurement-form">')
            self.assertEqual(response.context['formset'].empty_form.fields['hodnota'].widget.attrs['autocomplete'], 'off')
            self.assertEqual(response.context['formset'].total_form_count(), form_count)
            self.assertEqual(response.context['rozsah_mereni'], scope)
            if scope:
                self.assertNotIn('Rozsah měření podle zákazníka:', row)
                self.assertIn(scope, row)
                self.assertContains(response, scope)
                self.assertContains(response, 'Rozsah měření podle zákazníka:')
            else:
                self.assertNotIn('Rozsah měření podle zákazníka:', row)
                self.assertNotContains(response, 'Rozsah měření podle zákazníka:')
            self.assertNotContains(response, 'name="pocet_krivych_vrutu_prvni_mereni"')
            self.assertNotContains(response, 'name="pocet_krivych_vrutu_druhe_mereni"')
        customer.zkratka = 'TST'
        customer.save(update_fields=['zkratka'])
        response = self.client.get(self.url_for(TypZkouskyChoice.PROHYB_PO_TZ))
        self.assertContains(response, 'Požadavek zákazníka')
        self.assertContains(response, 'Limit prohybu pro tohoto zákazníka není definován.')
        customer.pocet_vrutu_pro_kontrolu_prohybu = None
        customer.save(update_fields=['pocet_vrutu_pro_kontrolu_prohybu'])
        response = self.client.get(self.url_for(TypZkouskyChoice.PROHYB_PO_TZ))
        self.assertEqual(response.context['rozsah_mereni'], 'Min. 3 hodnoty')
        for field in fields:
            setattr(customer, field, None)
        customer.pocet_vrutu_pro_kontrolu_prohybu = 25
        customer.save(update_fields=fields)
        self.assertNotContains(self.client.get(overview_url), 'Rozsah měření podle zákazníka:')
        expected_counts = {
            TypZkouskyChoice.PROHYB_PO_TZ: 2,
            TypZkouskyChoice.VRSTVA: 1,
        }
        for kind in TypZkouskyChoice:
            response = self.client.get(self.url_for(kind))
            self.assertNotContains(response, 'Rozsah měření podle zákazníka:')
            self.assertEqual(response.context['formset'].total_form_count(), expected_counts.get(kind, 5))

    @override_settings(DATA_UPLOAD_MAX_NUMBER_FIELDS=16)
    def test_new_measurement_rows_fit_the_request_field_limit(self):
        customer = self.bedna.zakazka.kamion_prijem.zakaznik
        customer.min_hodnot_tvrdost = 10
        customer.save(update_fields=['min_hodnot_tvrdost'])
        page = self.client.get(self.url)
        self.assertEqual(page.context['formset'].total_form_count(), 3)
        rows = [{'id': '', 'hodnota': '580'}, {'id': '', 'hodnota': ''}, {'id': '', 'hodnota': ''}]
        data = self.payload(page, rows)
        data['action'] = 'save_and_continue'
        result = self.client.post(self.url, data)
        self.assertRedirects(result, self.url_for(TypZkouskyChoice.TVRDOST_JADRA))
        self.assertEqual(MereniBedny.objects.count(), 1)

    def test_native_autofocus_skips_filled_zero_values_and_deleted_rows(self):
        first = self.create_measurement(value='0')
        second = self.create_measurement(order=2)
        response = self.client.get(self.url)
        self.assertContains(response, 'autofocus', count=1)
        formset = response.context['formset']
        self.assertEqual([
            form.fields['hodnota'].widget.attrs.get('autofocus', False)
            for form in formset.forms
        ], [False, False, True])
        self.assertNotIn('autofocus', formset.empty_form.fields['hodnota'].widget.attrs)

        result = self.client.post(self.url, self.payload(response, [
            {'id': first.pk, 'hodnota': '0'},
            {'id': second.pk, 'hodnota': '', 'DELETE': 'on'},
            {'hodnota': ''},
            {'hodnota': 'abc'},
        ]))
        self.assertEqual(result.status_code, 200)
        self.assertContains(result, 'autofocus', count=1)
        self.assertEqual([
            form.fields['hodnota'].widget.attrs.get('autofocus', False)
            for form in result.context['formset'].forms
        ], [False, False, True, False])
        self.assertTrue(MereniBedny.objects.filter(pk=second.pk).exists())

    def test_layer_form_shows_both_requirements_and_saves_measurement(self):
        predpis = self.bedna.zakazka.predpis
        predpis.vrstva = '7–10 µm'
        predpis.vrstva_2 = '15–20 µm'
        predpis.popis_vrstva = 'Měření A'
        predpis.popis_vrstva_2 = 'Měření B'
        predpis.save(update_fields=['vrstva', 'vrstva_2', 'popis_vrstva', 'popis_vrstva_2'])
        url = self.url_for(TypZkouskyChoice.VRSTVA)

        response = self.client.get(url)
        self.assertContains(response, '7–10 µm')
        self.assertContains(response, '15–20 µm')
        self.assertContains(response, 'Měření A')
        self.assertContains(response, 'Měření B')
        self.assertNotContains(response, 'Požadavek pro tuto zkoušku není v předpisu uveden.')
        requirement = response.content.decode('utf-8').split('Požadavek z předpisu', 1)[1].split('</section>', 1)[0]
        self.assertLess(requirement.index('Měření A'), requirement.index('7–10 µm'))
        self.assertLess(requirement.index('Měření B'), requirement.index('7–10 µm'))
        self.assertNotContains(self.client.get(self.url_for(TypZkouskyChoice.TVRDOST_POVRCHU)), '15–20 µm')
        result = self.client.post(url, self.payload(response, [{'hodnota': '8,5'}]))
        self.assertRedirects(result, reverse('bedna_kontrola', args=[self.bedna.cislo_bedny]))
        measurement = MereniBedny.objects.get(typ_zkousky=TypZkouskyChoice.VRSTVA)
        self.assertEqual(measurement.hodnota, Decimal('8.5'))

        predpis.vrstva = None
        predpis.save(update_fields=['vrstva'])
        response = self.client.get(url)
        self.assertContains(response, '15–20 µm')
        self.assertNotContains(response, 'Požadavek pro tuto zkoušku není v předpisu uveden.')

    def test_bending_forms_show_customer_limits_and_optional_release_limit(self):
        customer = self.bedna.zakazka.kamion_prijem.zakaznik
        for code, length, normal, release in (
            ('EUR', '100', '0,6', None), ('ROT', '123.4', '0,4936', '0,7404'),
            ('SWG', '300', '1,8', None), ('SWG', '400', '1,8', None),
            ('TST', '100', None, None),
        ):
            customer.zkratka = code
            customer.save(update_fields=['zkratka'])
            self.bedna.zakazka.delka = Decimal(length)
            self.bedna.zakazka.save(update_fields=['delka'])
            for kind in (
                TypZkouskyChoice.PROHYB_PO_TZ, TypZkouskyChoice.PROHYB_PO_KOULENI,
                TypZkouskyChoice.PROHYB_PO_ROVNANI,
            ):
                with self.subTest(customer=code, length=length, kind=kind):
                    response = self.client.get(self.url_for(kind))
                    self.assertContains(response, 'Požadavek zákazníka')
                    self.assertNotContains(response, 'Požadavek z předpisu')
                    self.assertContains(response, 'Hodnoty zadávejte v mm')
                    if normal is None:
                        self.assertContains(response, 'Limit prohybu pro tohoto zákazníka není definován.')
                        self.assertNotContains(response, 'max.')
                    else:
                        self.assertContains(response, f'max. {normal} mm')
                    if release is None or kind == TypZkouskyChoice.PROHYB_PO_ROVNANI:
                        self.assertNotContains(response, 'QS max.')
                    else:
                        self.assertContains(response, f'QS max. {release} mm')
                    self.assertNotContains(response, 'None')
        self.assertFalse(KontrolaBedny.objects.exists())

    def test_decimal_comma_multiple_rows_blanks_and_zero(self):
        response = self.client.get(self.url)
        result = self.client.post(self.url, self.payload(response, [
            {'hodnota': '580,25'}, {'hodnota': '592.1234'}, {'hodnota': ''}, {'hodnota': '0'},
        ]))
        self.assertRedirects(result, reverse('bedna_kontrola', args=[self.bedna.cislo_bedny]))
        measurements = list(MereniBedny.objects.order_by('poradi'))
        self.assertEqual([item.hodnota for item in measurements], [Decimal('580.25'), Decimal('592.1234'), Decimal('0')])
        self.assertEqual([item.poradi for item in measurements], [1, 2, 3])
        self.assertTrue(all(item.zmeril == self.user for item in measurements))
        self.assertEqual(measurements[0].history.first().history_user, self.user)
        self.assertEqual(KontrolaBedny.objects.get().history.first().history_user, self.user)
        self.assertEqual(KontrolaBedny.objects.get().uvolneni, UvolneniKontrolyChoice.NEROZHODNUTO)

    def test_all_blank_rows_do_not_create_control(self):
        response = self.client.get(self.url)
        result = self.client.post(self.url, self.payload(response, [{'hodnota': ''}] * 5))
        self.assertEqual(result.status_code, 302)
        self.assertFalse(KontrolaBedny.objects.exists())

    def test_edit_delete_and_append_preserve_order_other_tests_and_original_metadata(self):
        first = self.create_measurement()
        second = self.create_measurement(order=2, value='590')
        other = self.create_measurement(kind=TypZkouskyChoice.KRUT, value='12')
        original_date = first.zmereno_at
        editor = get_user_model().objects.create_user(username='druhy_kontrolor')
        editor.user_permissions.add(Permission.objects.get(codename='mark_bedna_zkontrolovano'))
        self.client.force_login(editor)
        response = self.client.get(self.url)
        self.assertEqual(len(response.context['formset'].measurements), 2)
        self.assertEqual(len(response.context['formset'].forms), 3)
        result = self.client.post(self.url, self.payload(response, [
            {'id': first.pk, 'hodnota': '581'},
            {'id': second.pk, 'hodnota': '', 'DELETE': 'on'},
            {'hodnota': '595'},
        ]))
        self.assertEqual(result.status_code, 302)
        first.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(first.hodnota, Decimal('581'))
        self.assertEqual(first.zmeril, self.user)
        self.assertEqual(first.zmereno_at, original_date)
        self.assertEqual(first.history.first().history_user, editor)
        self.assertEqual(other.hodnota, Decimal('12'))
        self.assertEqual(other.history.count(), 1)
        self.assertFalse(MereniBedny.objects.filter(pk=second.pk).exists())
        self.assertEqual(MereniBedny.history.filter(id=second.pk).first().history_type, '-')
        new = MereniBedny.objects.get(typ_zkousky=TypZkouskyChoice.TVRDOST_POVRCHU, poradi=3)
        self.assertEqual(new.zmeril, editor)

    def test_unchanged_submission_does_not_add_history(self):
        item = self.create_measurement()
        response = self.client.get(self.url)
        self.assertIn('value="580"', str(response.context['formset'].forms[0]['hodnota']))
        result = self.client.post(self.url, self.payload(response, [{'id': item.pk, 'hodnota': '580'}]))
        self.assertEqual(result.status_code, 302)
        self.assertEqual(item.history.count(), 1)

    def test_edit_shows_values_without_trailing_zeros_and_preserves_precision(self):
        values = [('12.5000', '12,5'), ('592.1234', '592,1234'), ('0.0000', '0'), ('100.0100', '100,01')]
        items = [self.create_measurement(order=index, value=value) for index, (value, _) in enumerate(values, 1)]
        response = self.client.get(self.url)
        forms = response.context['formset'].forms
        for form, (_, displayed) in zip(forms, values):
            self.assertIn(f'value="{displayed}"', str(form['hodnota']))
        self.assertNotIn('value=', str(forms[len(items)]['hodnota']))
        result = self.client.post(self.url, self.payload(response, [
            {'id': item.pk, 'hodnota': displayed} for item, (_, displayed) in zip(items, values)
        ]))
        self.assertEqual(result.status_code, 302)
        for item, (value, _) in zip(items, values):
            item.refresh_from_db()
            self.assertEqual(item.hodnota, Decimal(value))
            self.assertEqual(item.history.count(), 1)

    def test_invalid_number_or_precision_saves_nothing_and_preserves_input(self):
        for value in ['abc', '580.12345', '100000000']:
            response = self.client.get(self.url)
            data = self.payload(response, [{'hodnota': '580'}, {'hodnota': value}])
            data['action'] = 'save_and_continue'
            result = self.client.post(self.url, data)
            self.assertEqual(result.status_code, 200)
            self.assertTrue(result.context['formset'].errors[1])
            self.assertContains(result, value)
            self.assertFalse(MereniBedny.objects.exists())
            self.assertFalse(KontrolaBedny.objects.exists())

    def test_foreign_test_id_cannot_be_modified_or_deleted(self):
        item = self.create_measurement(kind=TypZkouskyChoice.KRUT, value='12')
        for extra in [{}, {'DELETE': 'on'}]:
            response = self.client.get(self.url)
            result = self.client.post(self.url, self.payload(response, [
                {'id': item.pk, 'hodnota': '999', **extra},
            ]))
            self.assertEqual(result.status_code, 200)
            self.assertTrue(result.context['formset'].non_form_errors())
            item.refresh_from_db()
            self.assertEqual(item.hodnota, Decimal('12'))

    def test_omitted_or_duplicate_existing_ids_are_rejected(self):
        item = self.create_measurement()
        for rows in [[], [{'id': item.pk, 'hodnota': '581'}, {'id': item.pk, 'hodnota': '582'}]]:
            response = self.client.get(self.url)
            result = self.client.post(self.url, self.payload(response, rows))
            self.assertEqual(result.status_code, 200)
            self.assertTrue(result.context['formset'].non_form_errors())
            item.refresh_from_db()
            self.assertEqual(item.hodnota, Decimal('580'))

    def test_stale_form_cannot_overwrite_a_concurrent_edit(self):
        item = self.create_measurement()
        response = self.client.get(self.url)
        item.hodnota = Decimal('599')
        item.save()
        data = self.payload(response, [{'id': item.pk, 'hodnota': '581'}])
        data['action'] = 'save_and_continue'
        result = self.client.post(self.url, data)
        self.assertEqual(result.status_code, 200)
        self.assertContains(result, 'Měření mezitím změnil jiný uživatel.')
        item.refresh_from_db()
        self.assertEqual(item.hodnota, Decimal('599'))

    def test_stale_empty_form_cannot_append_after_concurrent_addition(self):
        response = self.client.get(self.url)
        self.create_measurement()
        result = self.client.post(self.url, self.payload(response, [{'hodnota': '581'}]))
        self.assertEqual(result.status_code, 200)
        self.assertEqual(MereniBedny.objects.count(), 1)

    def test_missing_management_or_snapshot_is_rejected(self):
        response = self.client.get(self.url)
        for data in [{}, {'mereni-TOTAL_FORMS': '1', 'mereni-INITIAL_FORMS': '0', 'mereni-0-hodnota': '580'}]:
            result = self.client.post(self.url, data)
            self.assertEqual(result.status_code, 200)
            self.assertTrue(result.context['formset'].non_form_errors())
            self.assertFalse(MereniBedny.objects.exists())

    def test_login_and_permission_required_for_get_and_post(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        ordinary = get_user_model().objects.create_user(username='bez_opravneni')
        self.client.force_login(ordinary)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, {}).status_code, 403)

    def test_paused_requires_permission_but_dispatched_measurements_stay_locked(self):
        self.bedna.pozastaveno = True
        self.bedna.save()
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, {}).status_code, 403)
        self.user.user_permissions.add(Permission.objects.get(codename='change_pozastavena_bedna'))
        self.assertEqual(self.client.get(self.url).status_code, 200)
        # QuerySet update isolates the permissions check from manufacturing prerequisites.
        type(self.bedna).objects.filter(pk=self.bedna.pk).update(
            pozastaveno=False, stav_bedny=StavBednyChoice.EXPEDOVANO,
            hmotnost=1, tara=1, mnozstvi=1,
        )
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.user.user_permissions.add(Permission.objects.get(codename='change_expedovana_bedna'))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, {}).status_code, 403)

    def test_manufacturing_state_is_checked_for_every_measurement_type(self):
        self.user.user_permissions.add(Permission.objects.get(codename='change_expedovana_bedna'))
        for state in StavBednyChoice:
            Bedna.objects.filter(pk=self.bedna.pk).update(stav_bedny=state)
            editable = state in (
                StavBednyChoice.ZAKALENO, StavBednyChoice.ZKONTROLOVANO,
            )
            for kind in TypZkouskyChoice:
                with self.subTest(state=state, kind=kind):
                    url = self.url_for(kind)
                    response = self.client.get(url)
                    self.assertEqual(response.status_code, 200 if editable else 403)
                    if editable:
                        result = self.client.post(url, self.payload(response, []))
                        self.assertEqual(result.status_code, 302)
                    else:
                        self.assertEqual(self.client.post(url, {}).status_code, 403)
        self.assertFalse(MereniBedny.objects.exists())
        self.assertFalse(KontrolaBedny.objects.exists())

    def test_measurements_cannot_be_saved_after_manufacturing_state_changes(self):
        response = self.client.get(self.url)
        for state in (StavBednyChoice.DO_ZPRACOVANI, StavBednyChoice.K_EXPEDICI, StavBednyChoice.EXPEDOVANO):
            with self.subTest(state=state):
                Bedna.objects.filter(pk=self.bedna.pk).update(stav_bedny=state)
                result = self.client.post(self.url, self.payload(response, [{'hodnota': '580'}]))
                self.assertEqual(result.status_code, 403)
                self.assertFalse(MereniBedny.objects.exists())
                self.assertFalse(KontrolaBedny.objects.exists())

    def test_unknown_type_is_not_found(self):
        self.assertEqual(self.client.get(self.url_for('unknown')).status_code, 404)

    def test_detail_shows_values_and_links_without_row_numbers(self):
        customer = self.bedna.zakazka.kamion_prijem.zakaznik
        customer.zkratka = 'SSH'
        customer.save(update_fields=['zkratka'])
        self.create_measurement(value='580.25')
        self.create_measurement(order=3, value='590')
        response = self.client.get(reverse('bedna_kontrola', args=[self.bedna.cislo_bedny]))
        self.assertContains(response, self.url)
        self.assertContains(response, '>580,25</span>')
        self.assertContains(response, '>590</span>')
        self.assertNotContains(response, '1: 580,25')
        self.assertNotContains(response, '2: 590')
        self.assertNotContains(response, '3: 590')

    def test_admin_detail_links_to_measurements(self):
        admin_user = get_user_model().objects.create_user(
            username='admin_mereni', is_staff=True, is_superuser=True,
        )
        self.client.force_login(admin_user)
        response = self.client.get(reverse('admin:orders_bedna_change', args=[self.bedna.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('bedna_kontrola', args=[self.bedna.cislo_bedny]))
