from datetime import date, datetime, timedelta, timezone as datetime_timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import RequestFactory, override_settings
from django.urls import reverse

from orders.choices import StavBednyChoice as State, UvolneniKontrolyChoice as Release, TypZkouskyChoice as Test
from orders.choices import VysledekKontrolyChoice as Result
from orders.models import Bedna, KontrolaBedny, MereniBedny
from orders.services.kontrolori_prehled_service import (
    build_kontrolori_prehled, DOKONCENI_KONTROLY_REASON, RUCNI_ZKONTROLOVANO_REASON,
)
from orders.tests.test_kontrola_bedny import KontrolaBednyTestBase
from orders.templatetags.custom_filters import duration_hms


@override_settings(TIME_ZONE='Europe/Prague', SECURE_SSL_REDIRECT=False)
class KontroloriPrehledTests(KontrolaBednyTestBase):
    today = date(2026, 11, 18)

    def setUp(self):
        self.finisher = get_user_model().objects.create_user('dokoncujici', first_name='Jan', last_name='Novák')
        self.control = KontrolaBedny.objects.create(bedna=self.bedna)
        self.templates = {}
        for model in (Bedna, KontrolaBedny):
            values = model.history.values().first()
            values.pop('history_id')
            self.templates[model] = values
            model.history.all().delete()
        self.url = reverse('kontrolori_prehled')

    def event(self, model, timestamp, value, *, user='default', kind='~', **overrides):
        values = dict(self.templates[model])
        instant = datetime.fromisoformat(timestamp)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=ZoneInfo('Europe/Prague'))
        values.update(
            history_date=instant, history_type=kind,
            history_user_id=self.user.pk if user == 'default' else user,
            history_change_reason=None,
        )
        values['stav_bedny' if model is Bedna else 'uvolneni'] = value
        values.update(overrides)
        return model.history.model.objects.create(**values)

    def report(self):
        return build_kontrolori_prehled(today=self.today)

    def qualify(self, user, timestamp='2026-11-18T12:00'):
        """Dokončení jiné bedny zařadí autora do přehledu, bez změny měřeného cyklu."""
        crate = Bedna.objects.create(zakazka=self.bedna.zakazka)
        instant = datetime.fromisoformat(timestamp)
        identity = {'id': crate.pk, 'cislo_bedny': crate.cislo_bedny}
        self.event(Bedna, (instant - timedelta(minutes=1)).isoformat(), State.ZAKALENO,
                   kind='+', **identity)
        return self.event(Bedna, timestamp, State.ZKONTROLOVANO, user=user.pk,
                          history_change_reason=DOKONCENI_KONTROLY_REASON, **identity)

    def test_each_completion_belongs_to_finisher_without_counting_saves_or_dispatch_returns(self):
        self.event(Bedna, '2026-11-01T09:00', State.ZAKALENO, kind='+')
        self.event(Bedna, '2026-11-02T09:00', State.ZAKALENO)
        self.event(Bedna, '2026-11-03T09:00', State.ZKONTROLOVANO, user=self.finisher.pk,
                   history_change_reason=DOKONCENI_KONTROLY_REASON)
        self.event(Bedna, '2026-11-04T09:00', State.ZKONTROLOVANO)
        self.event(Bedna, '2026-11-05T09:00', State.K_EXPEDICI)
        self.event(Bedna, '2026-11-06T09:00', State.ZKONTROLOVANO)
        self.event(Bedna, '2026-11-07T09:00', State.ZAKALENO)
        self.event(Bedna, '2026-11-08T09:00', State.ZKONTROLOVANO)

        report = self.report()
        self.assertEqual(report['completed'], 2)
        self.assertEqual(report['summary'], [
            {'user_id': self.finisher.pk, 'name': 'Jan Novák', 'completed': 1, 'resolved': 0, 'estimated_seconds': 0},
            {'user_id': self.user.pk, 'name': 'kontrolor', 'completed': 1, 'resolved': 0, 'estimated_seconds': 0},
        ])
        day = next(day for day in report['days'] if day['date'] == date(2026, 11, 3))
        self.assertEqual(day['rows'][0]['completed'], 1)
        self.assertEqual(sum(day['completed'] for day in report['days']), 2)
        self.assertEqual(len(report['days']), 30)
        self.assertEqual(report['days'][0]['date'], self.today)
        self.assertEqual(report['days'][-1]['date'], date(2026, 10, 20))
        self.assertEqual(report['days'][0]['rows'][0]['completed'], 0)

    def test_repeat_in_period_counts_even_when_first_completion_is_before_period(self):
        self.event(Bedna, '2026-10-01T09:00', State.ZAKALENO, kind='+')
        self.event(Bedna, '2026-10-02T09:00', State.ZKONTROLOVANO)
        self.event(Bedna, '2026-11-01T09:00', State.ZAKALENO)
        self.event(Bedna, '2026-11-02T09:00', State.ZKONTROLOVANO)
        self.assertEqual(self.report()['completed'], 1)

    def test_same_crate_can_be_completed_multiple_times_per_day_by_different_users(self):
        self.event(Bedna, '2026-11-01T09:00', State.ZAKALENO, kind='+')
        for hour, author in ((10, self.finisher.pk), (12, self.user.pk), (14, self.user.pk)):
            self.event(Bedna, f'2026-11-01T{hour:02d}:00', State.ZKONTROLOVANO, user=author,
                       history_change_reason=DOKONCENI_KONTROLY_REASON)
            self.event(Bedna, f'2026-11-01T{hour:02d}:30', State.ZKONTROLOVANO, user=author)
            self.event(Bedna, f'2026-11-01T{hour + 1:02d}:00', State.ZAKALENO)
        report = self.report()
        self.assertEqual(report['completed'], 3)
        totals = {row['user_id']: row['completed'] for row in report['summary']}
        self.assertEqual(totals, {self.finisher.pk: 1, self.user.pk: 2})
        day = next(day for day in report['days'] if day['date'] == date(2026, 11, 1))
        self.assertEqual(day['completed'], 3)
        self.assertEqual({row['user_id']: row['completed'] for row in day['rows']}, totals)

    def test_noncompletion_transitions_and_new_manual_admin_changes_are_excluded(self):
        self.event(Bedna, '2026-11-01T09:00', State.ZKONTROLOVANO, kind='+')
        self.event(Bedna, '2026-11-02T09:00', State.ZKONTROLOVANO)
        self.event(Bedna, '2026-11-03T09:00', State.PRIJATO)
        self.event(Bedna, '2026-11-04T09:00', State.ZKONTROLOVANO,
                   history_change_reason='Převod na atypický průběh.')
        self.event(Bedna, '2026-11-05T09:00', State.K_EXPEDICI)
        self.event(Bedna, '2026-11-06T09:00', State.ZKONTROLOVANO)
        self.event(Bedna, '2026-11-07T09:00', State.ZAKALENO)
        self.event(Bedna, '2026-11-08T09:00', State.ZKONTROLOVANO,
                   history_change_reason=RUCNI_ZKONTROLOVANO_REASON)
        self.event(Bedna, '2026-11-09T09:00', State.ZAKALENO)
        self.event(Bedna, '2026-11-10T09:00', State.ZKONTROLOVANO, kind='-')
        self.assertEqual(self.report()['completed'], 0)

    def test_each_resolution_cycle_counts_but_changes_between_released_states_do_not(self):
        self.qualify(self.finisher)
        self.event(KontrolaBedny, '2026-10-01T09:00', Release.NESHODA, kind='+')
        self.event(KontrolaBedny, '2026-11-01T09:00', Release.UVOLNENO, user=self.finisher.pk)
        self.event(KontrolaBedny, '2026-11-01T10:00', Release.UVOLNENO)
        self.event(KontrolaBedny, '2026-11-01T11:00', Release.UVOLNENO_S_ODCHYLKOU)
        self.event(KontrolaBedny, '2026-11-01T12:00', Release.NESHODA)
        self.event(KontrolaBedny, '2026-11-01T13:00', Release.UVOLNENO_S_ODCHYLKOU, user=self.finisher.pk)
        self.event(KontrolaBedny, '2026-11-02T09:00', Release.NEROZHODNUTO)
        self.event(KontrolaBedny, '2026-11-02T10:00', Release.UVOLNENO)
        report = self.report()
        self.assertEqual(report['resolved'], 2)
        self.assertEqual(report['summary'][0]['user_id'], self.finisher.pk)
        self.assertEqual(report['summary'][0]['resolved'], 2)

    def test_atypical_release_with_only_cleanliness_and_storage_is_not_counted(self):
        self.qualify(self.finisher)
        self.event(Bedna, '2026-11-01T08:00', State.PRIJATO, kind='+')
        self.event(Bedna, '2026-11-01T09:00', State.ZKONTROLOVANO, atypicky_prubeh=True)
        self.event(KontrolaBedny, '2026-11-01T09:00', Release.NESHODA, kind='+')
        self.event(KontrolaBedny, '2026-11-02T09:00', Release.UVOLNENO, user=self.finisher.pk,
                   cistota=Result.OK, ulozeni=Result.OK)
        self.measurement(Test.OHYB, '2026-11-03T09:00')
        self.event(Bedna, '2026-11-04T09:00', State.K_EXPEDICI, atypicky_prubeh=False)

        report = self.report()
        self.assertEqual(report['resolved'], 0)
        self.assertEqual([row['user_id'] for row in report['summary']], [self.finisher.pk])
        self.assertTrue(all(day['resolved'] == 0 for day in report['days']))

    def test_atypical_release_counts_measurements_present_at_the_time_of_release(self):
        self.qualify(self.finisher)
        self.qualify(self.user)
        self.event(Bedna, '2026-11-01T08:00', State.ZKONTROLOVANO, kind='+', atypicky_prubeh=True)
        self.event(KontrolaBedny, '2026-11-01T09:00', Release.NESHODA, kind='+')
        measurement = self.measurement(Test.OHYB, '2026-11-01T10:00')
        self.event(KontrolaBedny, '2026-11-02T10:00', Release.UVOLNENO, user=self.finisher.pk)
        self.event(KontrolaBedny, '2026-11-03T10:00', Release.NESHODA)
        self.rewrite(measurement, '2026-11-03T11:00', delete=True)
        self.event(KontrolaBedny, '2026-11-04T10:00', Release.UVOLNENO)

        report = self.report()
        self.assertEqual(report['resolved'], 1)
        self.assertEqual({row['user_id']: row['resolved'] for row in report['summary']},
                         {self.finisher.pk: 1, self.user.pk: 0})
        self.assertEqual([day['date'] for day in report['days'] if day['resolved']], [date(2026, 11, 2)])

    def test_atypical_release_counts_reasons_from_the_same_nonconformity(self):
        self.qualify(self.finisher)
        self.qualify(self.user)
        self.event(Bedna, '2026-11-01T08:00', State.ZKONTROLOVANO, kind='+', atypicky_prubeh=True)
        self.event(KontrolaBedny, '2026-11-01T09:00', Release.NESHODA, kind='+', neshoda_jine=True)
        self.event(KontrolaBedny, '2026-11-01T09:00', Release.NESHODA)
        self.event(KontrolaBedny, '2026-11-01T09:00', Release.UVOLNENO, user=self.finisher.pk)
        self.event(KontrolaBedny, '2026-11-01T09:00', Release.NESHODA)
        self.event(KontrolaBedny, '2026-11-02T09:00', Release.UVOLNENO)
        self.event(KontrolaBedny, '2026-11-02T10:00', Release.NESHODA)
        self.event(KontrolaBedny, '2026-11-03T09:00', Release.UVOLNENO_S_ODCHYLKOU,
                   user=self.finisher.pk, neshoda_chyba_v_procesu=True)

        report = self.report()
        self.assertEqual(report['resolved'], 2)
        self.assertEqual({row['user_id']: row['resolved'] for row in report['summary']},
                         {self.finisher.pk: 2, self.user.pk: 0})
        self.assertEqual([day['date'] for day in report['days'] if day['resolved']],
                         [date(2026, 11, 3), date(2026, 11, 1)])

    def test_equal_timestamps_are_ordered_by_history_id(self):
        self.event(Bedna, '2026-11-01T09:00', State.ZAKALENO, kind='+')
        self.event(Bedna, '2026-11-01T09:00', State.ZKONTROLOVANO)
        self.event(KontrolaBedny, '2026-11-01T09:00', Release.NESHODA, kind='+')
        self.event(KontrolaBedny, '2026-11-01T09:00', Release.UVOLNENO)
        self.event(KontrolaBedny, '2026-11-01T09:00', Release.NESHODA)
        self.event(KontrolaBedny, '2026-11-01T09:00', Release.UVOLNENO_S_ODCHYLKOU)
        self.assertEqual(self.report()['completed'], 1)
        self.assertEqual(self.report()['resolved'], 2)

    def test_local_date_bounds_include_30_days_across_dst_change(self):
        self.event(Bedna, '2026-10-19T20:00+00:00', State.ZAKALENO, kind='+')
        self.event(Bedna, '2026-10-19T22:00+00:00', State.ZKONTROLOVANO)
        self.event(KontrolaBedny, '2026-10-19T20:00+00:00', Release.NESHODA, kind='+')
        self.event(KontrolaBedny, '2026-10-19T21:59:59+00:00', Release.UVOLNENO)
        self.event(KontrolaBedny, '2026-11-17T21:00+00:00', Release.NESHODA)
        self.event(KontrolaBedny, '2026-11-17T23:30+00:00', Release.UVOLNENO)
        self.event(KontrolaBedny, '2026-11-18T22:00+00:00', Release.NESHODA)
        self.event(KontrolaBedny, '2026-11-18T23:00+00:00', Release.UVOLNENO)
        report = self.report()
        self.assertEqual(report['completed'], 1)
        self.assertEqual(report['resolved'], 1)
        self.assertEqual(report['days'][-1]['completed'], 1)
        self.assertEqual(report['days'][0]['resolved'], 1)
        with patch('orders.services.kontrolori_prehled_service.timezone.now', return_value=datetime(
            2026, 11, 17, 23, 30, tzinfo=datetime_timezone.utc,
        )):
            self.assertEqual(build_kontrolori_prehled()['end_date'], self.today)

    def test_unknown_author_is_not_attributed_to_creator_and_duplicate_names_stay_separate(self):
        self.qualify(self.user)
        self.qualify(self.finisher)
        self.user.first_name, self.user.last_name = 'Jan', 'Novák'
        self.user.save()
        self.event(KontrolaBedny, '2026-11-01T09:00', Release.NESHODA, kind='+')
        for hour, author in ((10, self.user.pk), (12, self.finisher.pk), (14, None)):
            self.event(KontrolaBedny, f'2026-11-01T{hour:02d}:00', Release.UVOLNENO, user=author)
            self.event(KontrolaBedny, f'2026-11-01T{hour + 1:02d}:00', Release.NESHODA)
        report = self.report()
        self.assertEqual(report['resolved'], 2)
        self.assertEqual(len(report['summary']), 2)
        self.assertEqual({row['user_id']: row['resolved'] for row in report['summary']},
                         {self.finisher.pk: 1, self.user.pk: 1})

    def test_only_users_with_completion_in_period_are_included_in_rows_and_totals(self):
        self.user.username = 'administrativa'
        self.user.save(update_fields=['username'])
        self.qualify(self.finisher, '2026-10-20T00:00')
        self.qualify(self.user, '2026-10-19T23:59:59')
        self.qualify(self.user, '2026-11-19T00:00')
        self.event(KontrolaBedny, '2026-11-01T09:00', Release.NESHODA, kind='+')
        self.event(KontrolaBedny, '2026-11-01T10:00', Release.UVOLNENO, user=self.finisher.pk)
        self.event(KontrolaBedny, '2026-11-02T09:00', Release.NESHODA)
        self.event(KontrolaBedny, '2026-11-02T10:00', Release.UVOLNENO)
        self.rates(doba_prohyb=240)
        self.measurement(Test.PROHYB_PO_KOULENI, '2026-11-01T11:00')
        self.measurement(Test.PROHYB_PO_KOULENI, '2026-11-01T11:01', user=self.finisher)

        report = self.report()
        self.assertEqual(report['summary'], [
            {'user_id': self.finisher.pk, 'name': 'Jan Novák',
             'completed': 1, 'resolved': 1, 'estimated_seconds': 120},
        ])
        self.assertEqual(report['resolved'], 1)
        self.assertEqual(report['estimated_seconds'], 120)
        self.assertEqual(sum(day['resolved'] for day in report['days']), 1)
        self.assertEqual(sum(day['estimated_seconds'] for day in report['days']), 120)
        self.assertTrue(all([row['user_id'] for row in day['rows']] == [self.finisher.pk]
                            for day in report['days']))
        self.client.force_login(self.user)
        with patch('orders.services.kontrolori_prehled_service.timezone.localdate', return_value=self.today):
            response = self.client.get(self.url)
        self.assertContains(response, 'Jan Novák')
        self.assertNotContains(response, 'administrativa')

        # Jediné dokončení v období zařadí i ostatní práci autora v tomto období.
        self.qualify(self.user)
        report = self.report()
        self.assertEqual({row['user_id'] for row in report['summary']}, {self.finisher.pk, self.user.pk})
        self.assertEqual(report['resolved'], 2)
        self.assertEqual(report['estimated_seconds'], 240)

    def test_resolutions_and_measurements_alone_leave_report_empty(self):
        self.event(KontrolaBedny, '2026-11-01T09:00', Release.NESHODA, kind='+')
        self.event(KontrolaBedny, '2026-11-01T10:00', Release.UVOLNENO)
        self.rates(doba_prohyb=240)
        self.measurement(Test.PROHYB_PO_KOULENI, '2026-11-01T11:00')
        report = self.report()
        self.assertEqual(report['summary'], [])
        self.assertEqual((report['completed'], report['resolved'], report['estimated_seconds']), (0, 0, 0))
        self.assertEqual(len(report['days']), 30)
        self.assertTrue(all(day['rows'] == [] and day['resolved'] == day['estimated_seconds'] == 0
                            for day in report['days']))

    def test_empty_report_has_all_days_and_handles_year_boundary(self):
        report = build_kontrolori_prehled(today=date(2026, 1, 10))
        self.assertEqual(report['start_date'], date(2025, 12, 12))
        self.assertEqual(len(report['days']), 30)
        self.assertEqual(report['summary'], [])
        self.assertTrue(all(day['completed'] == day['resolved'] == 0 for day in report['days']))

    def test_login_required_and_full_page_partial_navigation_and_no_cache(self):
        self.assertRedirects(self.client.get(self.url), f'/accounts/login/?next={self.url}',
                             fetch_redirect_response=False)
        self.client.force_login(self.user)
        with patch('orders.services.kontrolori_prehled_service.timezone.localdate', return_value=self.today):
            response = self.client.get(self.url, {'rok': 1999, 'od': '1999-01-01'})
            self.assertEqual(response.status_code, 200)
            self.assertTemplateUsed(response, 'orders/kontrolori_prehled.html')
            self.assertContains(response, f'href="{self.url}"')
            self.assertContains(response, '20.10.2026')
            self.assertContains(response, '18.11.2026')
            self.assertContains(response, 'nebyly zaznamenány')
            self.assertContains(response, 'hx-trigger="every 60s"')
            self.assertIn('no-store', response['Cache-Control'])
            partial = self.client.get(self.url, HTTP_HX_REQUEST='true')
            self.assertTemplateUsed(partial, 'orders/partials/kontrolori_prehled_content.html')
            self.assertContains(partial, 'Za posledních 30 dní nebyly zaznamenány žádné dokončené kontroly.')
            self.assertNotContains(partial, '<svg')
            self.assertNotContains(partial, '<html')

    def test_comparison_ranks_inspectors_by_selected_metric_and_preserves_totals(self):
        self.qualify(self.finisher)
        self.qualify(self.user, '2026-11-18T10:00')
        self.qualify(self.user, '2026-11-18T11:00')
        self.event(KontrolaBedny, '2026-11-18T08:00', Release.NESHODA, kind='+')
        self.event(KontrolaBedny, '2026-11-18T13:00', Release.UVOLNENO, user=self.finisher.pk)
        self.rates(doba_prohyb=240)
        self.measurement(Test.PROHYB_PO_KOULENI, '2026-11-18T14:00', user=self.finisher)
        self.client.force_login(self.user)
        with patch('orders.services.kontrolori_prehled_service.timezone.localdate', return_value=self.today):
            for metric, selected, htmx, expected in (
                ('neplatny', 'kontroly', 'false', [('kontrolor', 2, '100.00%'), ('Jan Novák', 1, '50.00%')]),
                ('neshody', 'neshody', 'true', [('Jan Novák', 1, '100.00%'), ('kontrolor', 0, '0.00%')]),
                ('doba', 'doba', 'true', [('Jan Novák', 240, '100.00%'), ('kontrolor', 0, '0.00%')]),
            ):
                with self.subTest(metric=metric):
                    response = self.client.get(self.url, {'ukazatel': metric}, HTTP_HX_REQUEST=htmx)
                    comparison = response.context['porovnani']
                    self.assertEqual(comparison['selected'], selected)
                    charts = {chart['key']: chart['rows'] for chart in comparison['charts']}
                    self.assertEqual(list(charts), ['kontroly', 'neshody', 'doba'])
                    self.assertEqual([
                        (row['name'], row['value'], row['width']) for row in charts[selected]
                    ], expected)
                    self.assertContains(response, 'id="kontrolori-ukazatel" class="kontrolori-metric-picker m-0" hx-preserve')
                    self.assertContains(response, f'value="{selected}" checked', count=1)
                    self.assertNotContains(response, f'hx-get="{self.url}?ukazatel=')
                    for chart_key in charts:
                        self.assertContains(response, f'data-ukazatel="{chart_key}"', count=1)
                    self.assertContains(response, '<table ', count=1)
                    self.assertContains(response, '<h3 class="h6 text-break mb-0">Celkem</h3>')
                    self.assertContains(response, '<h3 class="h6 text-break mb-0">Jan Novák</h3>')
                    self.assertContains(response, '0:04:00')
                    html = response.content.decode()
                    self.assertLess(html.index('id="kontrolori-souhrn"'), html.index('id="kontrolori-porovnani"'))
                    self.assertLess(html.index('id="kontrolori-porovnani"'), html.index('id="kontrolori-dny"'))

    def test_admin_detail_completion_is_marked_as_manual(self):
        self.bedna.stav_bedny = State.ZKONTROLOVANO
        self.bedna.hmotnost, self.bedna.tara, self.bedna.mnozstvi = 10, 1, 100
        request = RequestFactory().post('/')
        request.user = self.user
        admin.site._registry[Bedna].save_model(
            request, self.bedna, SimpleNamespace(changed_data=['stav_bedny']), change=True,
        )
        self.assertEqual(self.bedna.history.first().history_change_reason, RUCNI_ZKONTROLOVANO_REASON)

    def rates(self, **seconds):
        customer = self.bedna.zakazka.kamion_prijem.zakaznik
        for field, value in seconds.items():
            setattr(customer, field, timedelta(seconds=value) if value is not None else None)
        customer.save(update_fields=list(seconds))

    def measurement(self, kind, timestamp, *, user='default', value='1'):
        instant = datetime.fromisoformat(timestamp)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=ZoneInfo('Europe/Prague'))
        author = self.user if user == 'default' else user
        measurement = MereniBedny(
            kontrola=self.control, typ_zkousky=kind, hodnota=Decimal(value),
            poradi=self.control.mereni.filter(typ_zkousky=kind).count() + 1,
            zmeril=author, zmereno_at=instant,
        )
        measurement._history_date = instant
        measurement._history_user = author
        measurement.save()
        return measurement

    def rewrite(self, measurement, timestamp, *, value='2', user=None, delete=False):
        measurement._history_date = datetime.fromisoformat(timestamp).replace(tzinfo=ZoneInfo('Europe/Prague'))
        measurement._history_user = user or self.finisher
        if delete:
            measurement.delete()
        else:
            measurement.hodnota = Decimal(value)
            measurement.save()

    def complete(self, timestamp='2026-11-02T12:00'):
        return self.event(Bedna, timestamp, State.ZKONTROLOVANO, user=self.finisher.pk,
                          history_change_reason=DOKONCENI_KONTROLY_REASON)

    def test_second_curvature_count_adds_one_duration_to_its_author_on_save(self):
        self.rates(doba_prohyb=240)
        self.qualify(self.user)
        self.event(Bedna, '2026-11-01T08:00', State.ZAKALENO, kind='+')
        self.measurement(Test.PROHYB_PO_TZ, '2026-11-01T09:00', user=self.finisher)
        self.event(KontrolaBedny, '2026-11-01T10:00', Release.NESHODA, kind='+',
                   neshoda_krivost=True, pocet_krivych_vrutu_prvni_mereni=4)
        self.assertEqual(self.report()['estimated_seconds'], 0)

        # Půlnoc v Praze, ještě před dokončením této kontroly jiným uživatelem.
        self.event(KontrolaBedny, '2026-11-01T23:15+00:00', Release.NESHODA,
                   neshoda_krivost=True, pocet_krivych_vrutu_druhe_mereni=0)
        self.assertEqual(self.report()['estimated_seconds'], 240)
        self.complete()
        for timestamp, count in (('2026-11-03T09:00', 0), ('2026-11-03T10:00', 2),
                                 ('2026-11-03T11:00', None), ('2026-11-03T12:00', 2)):
            self.event(KontrolaBedny, timestamp, Release.NESHODA, user=self.finisher.pk,
                       neshoda_krivost=True, pocet_krivych_vrutu_druhe_mereni=count)

        report = self.report()
        self.assertEqual(report['estimated_seconds'], 480)
        durations = {
            day['date']: {row['user_id']: row['estimated_seconds'] for row in day['rows']}
            for day in report['days'] if day['estimated_seconds']
        }
        self.assertEqual(durations, {
            date(2026, 11, 1): {self.finisher.pk: 240, self.user.pk: 0},
            date(2026, 11, 2): {self.finisher.pk: 0, self.user.pk: 240},
        })

    def test_second_curvature_count_repeats_only_after_new_cycle_and_new_write(self):
        self.rates(doba_prohyb=240)
        self.qualify(self.user)
        self.event(Bedna, '2026-10-18T08:00', State.ZAKALENO, kind='+')
        self.event(KontrolaBedny, '2026-10-18T10:00', Release.NESHODA, kind='+',
                   neshoda_krivost=True, pocet_krivych_vrutu_druhe_mereni=2)
        self.complete('2026-10-19T12:00')
        self.event(KontrolaBedny, '2026-10-20T10:00', Release.NESHODA,
                   neshoda_krivost=True, pocet_krivych_vrutu_druhe_mereni=3)
        self.event(Bedna, '2026-11-01T08:00', State.ZAKALENO)
        self.event(KontrolaBedny, '2026-11-01T10:00', Release.NESHODA,
                   neshoda_krivost=True, pocet_krivych_vrutu_druhe_mereni=3)
        self.assertEqual(self.report()['estimated_seconds'], 0)
        self.event(KontrolaBedny, '2026-11-02T10:00', Release.NESHODA,
                   neshoda_krivost=True, pocet_krivych_vrutu_druhe_mereni=4)
        self.assertEqual(self.report()['estimated_seconds'], 240)
        self.complete('2026-11-03T12:00')
        self.assertEqual(self.report()['estimated_seconds'], 240)

    def test_second_curvature_count_uses_normal_curvature_nonconformity_at_save(self):
        self.rates(doba_prohyb=240)
        self.qualify(self.user)
        self.event(Bedna, '2026-11-01T08:00', State.ZAKALENO, kind='+', atypicky_prubeh=True)
        self.event(KontrolaBedny, '2026-11-01T10:00', Release.NESHODA, kind='+',
                   neshoda_krivost=True, pocet_krivych_vrutu_druhe_mereni=1)
        self.event(Bedna, '2026-11-02T08:00', State.ZAKALENO, atypicky_prubeh=False)
        self.event(KontrolaBedny, '2026-11-02T09:00', Release.UVOLNENO_S_ODCHYLKOU,
                   neshoda_krivost=True, pocet_krivych_vrutu_druhe_mereni=2)
        self.event(KontrolaBedny, '2026-11-02T10:00', Release.NESHODA,
                   neshoda_krivost=False, pocet_krivych_vrutu_druhe_mereni=3)
        self.event(KontrolaBedny, '2026-11-02T11:00', Release.NESHODA,
                   neshoda_krivost=True, pocet_krivych_vrutu_druhe_mereni=3)
        self.assertEqual(self.report()['estimated_seconds'], 0)
        self.event(KontrolaBedny, '2026-11-02T12:00', Release.NESHODA,
                   neshoda_krivost=True, pocet_krivych_vrutu_druhe_mereni=4)
        self.assertEqual(self.report()['estimated_seconds'], 240)

    def test_durations_use_whole_sample_for_mechanical_tests_and_each_hardness_or_layer_value(self):
        self.qualify(self.user)
        self.rates(doba_ohyb=120, doba_krut=180, doba_prohyb=240,
                   doba_tvrdost_jadra=30, doba_tvrdost_povrchu=45, doba_vrstva=60)
        self.event(Bedna, '2026-11-01T08:00', State.ZAKALENO, kind='+')
        for kind in (Test.OHYB, Test.KRUT, Test.PROHYB_PO_TZ, Test.TVRDOST_JADRA, Test.TVRDOST_POVRCHU, Test.VRSTVA):
            for _ in range(2):
                self.measurement(kind, '2026-11-01T10:00')
        self.complete()
        report = self.report()
        self.assertEqual(report['estimated_seconds'], 810)
        people = {row['user_id']: row for row in report['summary']}
        self.assertEqual(people[self.user.pk]['estimated_seconds'], 810)
        self.assertEqual(people[self.user.pk]['completed'], 1)
        self.assertEqual(people[self.finisher.pk]['estimated_seconds'], 0)
        self.assertEqual(people[self.finisher.pk]['completed'], 1)
        day = next(day for day in report['days'] if day['date'] == date(2026, 11, 1))
        self.assertEqual(day['estimated_seconds'], 810)
        self.assertEqual(sum(day['estimated_seconds'] for day in report['days']), 810)

    def test_whole_sample_is_shared_between_measurers_and_days_without_multiplying_the_rate(self):
        self.qualify(self.user)
        self.rates(doba_ohyb=101)
        self.event(Bedna, '2026-11-01T08:00', State.ZAKALENO, kind='+')
        self.measurement(Test.OHYB, '2026-11-01T10:00')
        self.measurement(Test.OHYB, '2026-11-02T10:00', user=self.finisher)
        self.complete()
        report = self.report()
        self.assertEqual(report['estimated_seconds'], 101)
        self.assertEqual(sorted(row['estimated_seconds'] for row in report['summary']), [50, 51])
        self.assertEqual(sum(day['estimated_seconds'] for day in report['days']), 101)

    def test_corrections_and_later_deletion_do_not_move_or_erase_completed_work(self):
        self.qualify(self.user)
        self.rates(doba_tvrdost_jadra=30)
        self.event(Bedna, '2026-11-01T08:00', State.ZAKALENO, kind='+')
        item = self.measurement(Test.TVRDOST_JADRA, '2026-11-01T10:00')
        self.rewrite(item, '2026-11-01T11:00')
        self.complete()
        self.rewrite(item, '2026-11-03T11:00', delete=True)
        report = self.report()
        self.assertEqual(report['estimated_seconds'], 30)
        self.assertEqual(next(row for row in report['summary'] if row['user_id'] == self.user.pk)['estimated_seconds'], 30)
        self.assertEqual(next(row for row in report['summary'] if row['user_id'] == self.finisher.pk)['estimated_seconds'], 0)

    def test_values_deleted_before_completion_and_future_writes_are_excluded(self):
        self.qualify(self.user)
        self.rates(doba_tvrdost_jadra=30)
        self.event(Bedna, '2026-11-01T08:00', State.ZAKALENO, kind='+')
        item = self.measurement(Test.TVRDOST_JADRA, '2026-11-01T10:00')
        self.rewrite(item, '2026-11-01T11:00', delete=True)
        self.complete()
        self.measurement(Test.TVRDOST_JADRA, '2026-11-03T10:00')
        self.assertEqual(self.report()['estimated_seconds'], 0)

    def test_repeat_cycle_counts_rewritten_values_for_the_new_author_but_not_untouched_old_values(self):
        self.qualify(self.user)
        self.rates(doba_tvrdost_jadra=30)
        self.event(Bedna, '2026-11-01T08:00', State.ZAKALENO, kind='+')
        item = self.measurement(Test.TVRDOST_JADRA, '2026-11-01T10:00')
        self.measurement(Test.TVRDOST_JADRA, '2026-11-01T10:01')
        self.complete()
        self.rewrite(item, '2026-11-03T10:00', value='2')  # Oprava před návratem do výroby.
        self.event(Bedna, '2026-11-04T08:00', State.ZAKALENO)
        self.event(Bedna, '2026-11-04T08:30', State.ZAKALENO)  # Běžné uložení nezačíná cyklus.
        self.rewrite(item, '2026-11-04T09:00', value='2')  # Nezměněné save není měření.
        self.rewrite(item, '2026-11-04T10:00', value='3')
        self.rewrite(item, '2026-11-04T11:00', value='4', user=self.user)
        self.assertEqual(self.report()['estimated_seconds'], 60)
        self.complete('2026-11-05T12:00')
        report = self.report()
        self.assertEqual(report['estimated_seconds'], 90)
        people = {row['user_id']: row['estimated_seconds'] for row in report['summary']}
        self.assertEqual(people, {self.finisher.pk: 30, self.user.pk: 60})
        item.refresh_from_db()
        self.assertEqual(item.zmeril, self.user)  # Historii ani původní měření přehled nepřepisuje.
        self.assertEqual(item.zmereno_at.date(), date(2026, 11, 1))

    def test_repeat_after_first_completion_outside_period_does_not_recharge_old_work(self):
        self.rates(doba_ohyb=120)
        self.event(Bedna, '2026-10-01T08:00', State.ZAKALENO, kind='+')
        item = self.measurement(Test.OHYB, '2026-10-01T10:00')
        self.complete('2026-10-02T12:00')
        self.event(Bedna, '2026-11-01T08:00', State.ZAKALENO)
        self.rewrite(item, '2026-11-01T10:00')
        self.complete()
        report = self.report()
        self.assertEqual(report['estimated_seconds'], 120)
        self.assertEqual(report['summary'], [
            {'user_id': self.finisher.pk, 'name': 'Jan Novák', 'completed': 1, 'resolved': 0, 'estimated_seconds': 120},
        ])

    def test_manual_completion_dispatch_returns_and_resolutions_add_no_measurement_time(self):
        self.qualify(self.user)
        self.rates(doba_ohyb=120)
        self.event(Bedna, '2026-11-01T08:00', State.ZAKALENO, kind='+')
        self.measurement(Test.OHYB, '2026-11-01T10:00')
        self.event(Bedna, '2026-11-02T12:00', State.ZKONTROLOVANO,
                   history_change_reason=RUCNI_ZKONTROLOVANO_REASON)
        self.event(Bedna, '2026-11-03T08:00', State.K_EXPEDICI)
        self.event(Bedna, '2026-11-04T08:00', State.ZKONTROLOVANO)
        self.event(KontrolaBedny, '2026-11-01T08:00', Release.NESHODA, kind='+')
        self.event(KontrolaBedny, '2026-11-03T08:00', Release.UVOLNENO)
        self.assertEqual(self.report()['estimated_seconds'], 0)

    def test_rolling_and_straightening_count_immediately_without_completion_or_resolution(self):
        self.qualify(self.user)
        self.qualify(self.finisher)
        self.rates(doba_ohyb=120, doba_prohyb=240)
        self.measurement(Test.OHYB, '2026-11-01T10:00')
        first = self.measurement(Test.PROHYB_PO_KOULENI, '2026-11-01T10:01')
        self.measurement(Test.PROHYB_PO_KOULENI, '2026-11-01T10:02')
        self.measurement(Test.PROHYB_PO_ROVNANI, '2026-11-02T10:01', user=self.finisher)
        self.rewrite(first, '2026-11-03T10:00')
        report = self.report()
        self.assertEqual(report['completed'], 2)
        self.assertEqual(report['resolved'], 0)
        self.assertEqual(report['estimated_seconds'], 480)
        self.assertEqual({row['user_id']: row['estimated_seconds'] for row in report['summary']},
                         {self.finisher.pk: 240, self.user.pk: 240})

    def test_followup_time_is_not_added_again_on_completion_or_resolution(self):
        self.qualify(self.user)
        self.rates(doba_prohyb=240)
        self.event(Bedna, '2026-11-01T08:00', State.ZAKALENO, kind='+')
        item = self.measurement(Test.PROHYB_PO_KOULENI, '2026-11-01T10:00')
        self.complete()
        self.event(KontrolaBedny, '2026-11-01T08:00', Release.NESHODA, kind='+')
        self.event(KontrolaBedny, '2026-11-03T08:00', Release.UVOLNENO)
        self.assertEqual(self.report()['estimated_seconds'], 240)
        self.event(Bedna, '2026-11-04T08:00', State.ZAKALENO)
        self.rewrite(item, '2026-11-04T10:00')
        self.complete('2026-11-05T12:00')
        self.assertEqual(self.report()['estimated_seconds'], 480)

    def test_followup_date_limits_use_prague_time_and_do_not_recount_old_values(self):
        self.qualify(self.user)
        self.rates(doba_prohyb=240)
        self.measurement(Test.PROHYB_PO_KOULENI, '2026-10-19T21:59:59+00:00')
        self.measurement(Test.PROHYB_PO_ROVNANI, '2026-10-19T22:00:00+00:00')
        self.measurement(Test.PROHYB_PO_TZ, '2026-11-17T23:30:00+00:00')
        self.measurement(Test.PROHYB_PO_ROVNANI, '2026-11-18T23:00:00+00:00')
        report = self.report()
        self.assertEqual(report['estimated_seconds'], 240)
        self.assertEqual(report['days'][-1]['estimated_seconds'], 240)

    def test_missing_rates_are_silent_zero_and_unknown_measurers_stay_unknown(self):
        self.qualify(self.user)
        self.measurement(Test.PROHYB_PO_KOULENI, '2026-11-01T10:00', user=None)
        self.measurement(Test.PROHYB_PO_ROVNANI, '2026-11-01T11:00')
        self.assertEqual(self.report()['estimated_seconds'], 0)
        self.rates(doba_prohyb=240)
        report = self.report()
        self.assertEqual(report['summary'], [
            {'user_id': self.user.pk, 'name': 'kontrolor', 'completed': 1, 'resolved': 0, 'estimated_seconds': 240},
        ])
        self.client.force_login(self.user)
        with patch('orders.services.kontrolori_prehled_service.timezone.localdate', return_value=self.today):
            response = self.client.get(self.url)
        self.assertContains(response, 'Orientační doba měření (h:mm:ss)')
        self.assertContains(response, '0:04:00')
        self.assertNotContains(response, 'neúplný odhad')
        self.assertEqual(duration_hms(25 * 3600 + 61), '25:01:01')

    def test_deleted_measurer_does_not_crash_or_transfer_work_to_the_finisher(self):
        self.rates(doba_tvrdost_jadra=30)
        author = get_user_model().objects.create_user('smazany')
        self.event(Bedna, '2026-11-01T08:00', State.ZAKALENO, kind='+')
        self.measurement(Test.TVRDOST_JADRA, '2026-11-01T10:00', user=author)
        self.complete()
        author.delete()
        report = self.report()
        self.assertEqual(report['estimated_seconds'], 0)
        self.assertEqual([row['user_id'] for row in report['summary']], [self.finisher.pk])
        self.assertEqual(report['summary'][0]['estimated_seconds'], 0)

    def test_sample_shared_across_period_boundary_is_not_charged_in_full(self):
        self.qualify(self.user)
        self.rates(doba_ohyb=120)
        self.event(Bedna, '2026-10-19T08:00', State.ZAKALENO, kind='+')
        self.measurement(Test.OHYB, '2026-10-19T10:00')
        self.measurement(Test.OHYB, '2026-10-20T10:00')
        self.complete()
        report = self.report()
        self.assertEqual(report['estimated_seconds'], 60)
        self.assertEqual(report['days'][-1]['estimated_seconds'], 60)

    def test_current_rates_recalculate_old_measurements_without_modifying_history(self):
        self.qualify(self.user)
        item = self.measurement(Test.PROHYB_PO_KOULENI, '2026-11-01T10:00')
        histories = list(item.history.values())
        self.assertEqual(self.report()['estimated_seconds'], 0)
        self.rates(doba_prohyb=120)
        self.assertEqual(self.report()['estimated_seconds'], 120)
        self.rates(doba_prohyb=180)
        self.assertEqual(self.report()['estimated_seconds'], 180)
        self.assertEqual(list(item.history.values()), histories)
