from datetime import time, timedelta

from django.contrib.auth.models import Permission
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from orders.choices import (
    RovnaniChoice, StavBednyChoice, StavSarzeChoice, TryskaniChoice,
    TypZarizeniChoice, TypZkouskyChoice, UvolneniKontrolyChoice, VysledekKontrolyChoice, ZinkovaniChoice,
)
from orders.models import Bedna, KontrolaBedny, MereniBedny, Pozice, Sarze, SarzeKrok, SarzeKrokBedna, Zarizeni
from orders.services.atypicky_prubeh_service import prevest_na_atypicky_prubeh
from orders.services.mapa_vyroby_service import build_mapa_vyroby
from orders.tests.tests_views import ViewsTestBase


class MapaVyrobyTests(ViewsTestBase):
    def _bedna(self, stav=StavBednyChoice.ZKONTROLOVANO, **kwargs):
        return Bedna.objects.create(
            zakazka=self.zak_eur, stav_bedny=stav, hmotnost=5, tara=1, mnozstvi=1,
            **kwargs,
        )

    def _zona(self, mapa, skupina, nazev):
        return next(zona['bedny'] for zona in mapa[skupina] if zona['nazev'] == nazev)

    def test_staff_sidebar_places_map_above_app_list_with_required_permissions(self):
        self.user.is_staff = True
        self.user.save(update_fields=['is_staff'])
        permissions = Permission.objects.filter(content_type__app_label='orders')
        self.user.user_permissions.add(permissions.get(codename='view_bedna'))
        url = reverse('admin:orders_bedna_changelist')
        map_link = f'href="{reverse("mapa_vyroby")}"'

        self.assertNotContains(self.client.get(url), map_link)

        self.user.user_permissions.add(*permissions.filter(codename__in=('view_sarzekrok', 'view_sarzekrokbedna')))
        response = self.client.get(url)
        self.assertContains(response, map_link, count=1)
        html = response.content.decode(response.charset)
        sidebar = html[html.index('id="nav-sidebar"'):].split('</nav>', 1)[0]
        self.assertLess(sidebar.index(map_link), sidebar.index('class="app-orders module'))
        self.assertContains(self.client.get(reverse('admin:index')), map_link, count=1)

    def test_map_page_and_refresh_require_crates_and_step_contents(self):
        url = reverse('mapa_vyroby')
        self.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='orders', codename__in=('view_bedna', 'view_sarzekrok'),
        ))
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.get(url, HTTP_HX_REQUEST='true').status_code, 403)
        self.user.user_permissions.add(Permission.objects.get(
            content_type__app_label='orders', codename='view_sarzekrokbedna',
        ))
        pos = Pozice.objects.create(kod='A')
        planned = self._bedna(StavBednyChoice.K_NAVEZENI, pozice=pos)
        delivered = self._bedna(StavBednyChoice.NAVEZENO, pozice=pos)
        paused = self._bedna(StavBednyChoice.PRIJATO, pozastaveno=True)
        bez_sarze = self._bedna(StavBednyChoice.DO_ZPRACOVANI)

        response = self.client.get(url)
        self.assertTemplateUsed(response, 'orders/mapa_vyroby.html')
        self.assertContains(response, reverse('bedna_scan', args=[self.b_eur_pr.cislo_bedny]))
        partial = self.client.get(url, HTTP_HX_REQUEST='true')
        self.assertTemplateUsed(partial, 'orders/partials/mapa_vyroby_content.html')
        self.assertTemplateNotUsed(partial, 'orders/mapa_vyroby.html')
        self.assertEqual(self._zona(partial.context, 'k_navezeni', 'A'), [planned])
        self.assertEqual(self._zona(partial.context, 'navezeno', 'A'), [delivered])
        self.assertEqual(self._zona(partial.context, 'kontrola', 'Pozastaveno'), [paused])
        self.assertEqual([zona['nazev'] for zona in partial.context['kontrola']], [
            'Zpracováno - ke kontrole', 'Kontrola – probíhá', 'Neshoda – mimo křivost', 'Pozastaveno',
        ])
        self.assertEqual(partial.context['prijem'], [{'nazev': 'EUR', 'bedny': [self.b_eur_pr]}])
        self.assertEqual(partial.context['expedice'], [{'nazev': 'EUR', 'bedny': [self.b_vydej]}])
        self.assertContains(partial, '<details id="mapa-zakaznik-prijem-EUR" class="mapa-skupina" open>', count=1)
        self.assertContains(partial, '<details id="mapa-zakaznik-expedice-EUR" class="mapa-skupina" open>', count=1)
        self.assertNotContains(partial, reverse('bedna_scan', args=[self.b_abc_ex.cislo_bedny]))
        self.assertContains(partial, reverse('bedna_scan', args=[bez_sarze.cislo_bedny]))
        self.assertNotContains(partial, 'K dořešení')
        self.assertNotContains(partial, 'Atypické bedny')
        self.assertNotContains(partial, 'Čeká jen na zinkování')
        self.assertNotContains(partial, 'Kontrola po zinkování')
        html = partial.content.decode(partial.charset)
        pozice_prvku = [html.index(prvek) for prvek in (
            'mapa-stroje-horni', 'Odkládací stoly - šarže před kalením',
            'mapa-stroje-po-kaleni', 'Odkládací stoly - šarže po kalení', 'mapa-stroje-dolni',
        )]
        self.assertEqual(pozice_prvku, sorted(pozice_prvku))

        paused.pozastaveno = False
        paused.save(update_fields=['pozastaveno'])
        refreshed = self.client.get(url, HTTP_HX_REQUEST='true')
        self.assertNotContains(refreshed, 'Pozastaveno')

    def test_blasting_precedes_waiting_for_straightening_but_not_ongoing_work(self):
        bedna = self._bedna(rovnat=RovnaniChoice.KRIVA, tryskat=TryskaniChoice.SPINAVA)
        KontrolaBedny.objects.create(
            bedna=bedna, uvolneni=UvolneniKontrolyChoice.NESHODA, neshoda_cistota=True, neshoda_krivost=True,
        )
        for state, expected in (
            (RovnaniChoice.KRIVA, 'K tryskání'),
            (RovnaniChoice.KOULENI, 'Koulení'),
            (RovnaniChoice.ROVNA_SE, 'Rovná se'),
            (RovnaniChoice.VYROVNANA, 'K tryskání'),
        ):
            with self.subTest(state=state):
                bedna.rovnat = state
                bedna.save(update_fields=['rovnat'])
                mapa = build_mapa_vyroby(timezone.now())
                zony = mapa['rovnani'] + mapa['tryskani']
                self.assertEqual([zona['nazev'] for zona in zony if bedna in zona['bedny']], [expected])

        bedna_k_rovnani = self._bedna(rovnat=RovnaniChoice.KRIVA, tryskat=TryskaniChoice.CISTA)
        mapa = build_mapa_vyroby(timezone.now())
        self.assertEqual(mapa['k_rovnani'], [bedna_k_rovnani])

    def test_started_inspection_matches_control_overview_before_pending_operations(self):
        bedna = self._bedna(StavBednyChoice.ZAKALENO, rovnat=RovnaniChoice.KRIVA, tryskat=TryskaniChoice.SPINAVA)
        kontrola = KontrolaBedny.objects.create(bedna=bedna)
        url = reverse('kontrola_prehled')

        mapa = build_mapa_vyroby(timezone.now())
        self.assertEqual(self._zona(mapa, 'tryskani', 'K tryskání'), [bedna])
        self.assertFalse(self.client.get(url).context['items'][0]['rozkontrolovano'])

        MereniBedny.objects.create(kontrola=kontrola, typ_zkousky=TypZkouskyChoice.OHYB, hodnota=0, poradi=1, zmeril=self.user)

        mapa = build_mapa_vyroby(timezone.now())
        self.assertTrue(self.client.get(url).context['items'][0]['rozkontrolovano'])
        self.assertEqual(self._zona(mapa, 'kontrola', 'Kontrola – probíhá'), [bedna])
        self.assertEqual(self._zona(mapa, 'tryskani', 'K tryskání'), [])

        bedna.rovnat = RovnaniChoice.ROVNA_SE
        bedna.save(update_fields=['rovnat'])
        mapa = build_mapa_vyroby(timezone.now())
        self.assertEqual(self._zona(mapa, 'rovnani', 'Rovná se'), [bedna])
        self.assertEqual(self._zona(mapa, 'kontrola', 'Kontrola – probíhá'), [])

    def test_galvanizing_and_inspected_zones(self):
        udaje = {'rovnat': RovnaniChoice.ROVNA, 'tryskat': TryskaniChoice.CISTA}
        hotovo = self._bedna(**udaje, zinkovat=ZinkovaniChoice.NEZINKOVAT)
        ceka = self._bedna(**udaje, zinkovat=ZinkovaniChoice.ZINKOVAT)
        u_zinkovny = self._bedna(**udaje, zinkovat=ZinkovaniChoice.V_ZINKOVNE)
        vracena = self._bedna(**udaje, zinkovat=ZinkovaniChoice.POZINKOVANO)
        neuplna = self._bedna(rovnat=RovnaniChoice.NEZADANO, tryskat=TryskaniChoice.CISTA)
        neshoda = self._bedna(**udaje)
        KontrolaBedny.objects.create(bedna=neshoda, uvolneni=UvolneniKontrolyChoice.NESHODA, neshoda_jine=True)
        ceka_na_tryskani = self._bedna(
            rovnat=RovnaniChoice.ROVNA, tryskat=TryskaniChoice.SPINAVA, zinkovat=ZinkovaniChoice.ZINKOVAT,
        )

        mapa = build_mapa_vyroby(timezone.now())

        self.assertEqual(mapa['zinkovna'], [u_zinkovny])
        self.assertEqual(self._zona(mapa, 'zkontrolovano', 'Hotové operace'), [hotovo])
        self.assertEqual(self._zona(mapa, 'zkontrolovano', 'Čeká jen na zinkování'), [ceka])
        self.assertEqual(self._zona(mapa, 'zkontrolovano', 'Kontrola po zinkování'), [vracena])
        self.assertEqual(self._zona(mapa, 'zkontrolovano', 'K dořešení'), [neuplna])
        self.assertEqual(self._zona(mapa, 'tryskani', 'K tryskání'), [ceka_na_tryskani])
        self.assertEqual(self._zona(mapa, 'kontrola', 'Neshoda – mimo křivost'), [neshoda])

    def test_atypical_crate_appears_in_control_until_release_or_further_operation(self):
        self.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='orders', codename__in=('change_bedna', 'mark_bedna_atypicky_prubeh'),
        ))
        bedna = self.b_eur_pr
        prevest_na_atypicky_prubeh(Bedna.objects.filter(pk=bedna.pk), user=self.user)
        bedna.refresh_from_db()

        mapa = build_mapa_vyroby(timezone.now())
        self.assertEqual(self._zona(mapa, 'kontrola', 'Atypické bedny'), [bedna])
        self.assertEqual(self._zona(mapa, 'kontrola', 'Neshoda – mimo křivost'), [])

        bedna.tryskat = TryskaniChoice.SPINAVA
        bedna.save(update_fields=['tryskat'])
        mapa = build_mapa_vyroby(timezone.now())
        self.assertEqual(self._zona(mapa, 'tryskani', 'K tryskání'), [bedna])
        self.assertNotIn('Atypické bedny', [zona['nazev'] for zona in mapa['kontrola']])

        kontrola = bedna.kontrola
        kontrola.uvolneni = UvolneniKontrolyChoice.UVOLNENO
        kontrola.cistota = kontrola.ulozeni = VysledekKontrolyChoice.OK
        kontrola.save()
        bedna.rovnat = RovnaniChoice.ROVNA
        bedna.tryskat = TryskaniChoice.OTRYSKANA
        bedna.zinkovat = ZinkovaniChoice.NEZINKOVAT
        bedna.save()
        mapa = build_mapa_vyroby(timezone.now())
        self.assertEqual(self._zona(mapa, 'zkontrolovano', 'Hotové operace'), [bedna])
        self.assertNotIn('Atypické bedny', [zona['nazev'] for zona in mapa['kontrola']])

        bedna.stav_bedny = StavBednyChoice.K_EXPEDICI
        bedna.save(update_fields=['stav_bedny'])
        mapa = build_mapa_vyroby(timezone.now())
        self.assertIn(bedna, self._zona(mapa, 'expedice', 'EUR'))
        self.assertNotIn('Atypické bedny', [zona['nazev'] for zona in mapa['kontrola']])

    def test_pure_iron_is_only_shown_at_an_open_workplace(self):
        pec = Zarizeni.objects.create(
            kod_zarizeni='TQF_XL1', nazev_zarizeni='TQF XL 1',
            zkraceny_nazev_zarizeni='TQF XL 1', typ_zarizeni=TypZarizeniChoice.VICEUCELOVKA,
        )
        vcera = timezone.localdate() - timedelta(days=1)
        kroky = []
        for ma_konec in (True, False, True):
            sarze = Sarze.objects.create(datum_zalozeni=vcera, stav_sarze=StavSarzeChoice.NALOZENA)
            krok = SarzeKrok.objects.create(
                sarze=sarze, poradi=1, datum=vcera, zacatek=time(8), zarizeni=pec,
                datum_konce=vcera if ma_konec else None, konec=time(9) if ma_konec else None,
            )
            SarzeKrokBedna.objects.create(krok=krok, popis_mimo_db='Železo', patro=1)
            kroky.append(krok)
        smiseny = kroky[2]
        bedna = self._bedna(StavBednyChoice.DO_ZPRACOVANI)
        SarzeKrokBedna.objects.create(krok=smiseny, bedna=bedna, patro=2)

        mapa = build_mapa_vyroby(timezone.now())

        self.assertEqual([karta['krok'] for karta in mapa['stoly_po_kaleni']], [smiseny])
        self.assertEqual([karta['krok'] for karta in mapa['rady_pracovist'][1][0]['sarze']], [kroky[1]])
        self.assertEqual(mapa['stoly_po_kaleni'][0]['bedny'], [bedna])

    def test_multipurpose_furnace_shows_later_batch_above_separator(self):
        predehrev = Zarizeni.objects.create(
            kod_zarizeni='PREDEHREV', nazev_zarizeni='Předehřev',
            zkraceny_nazev_zarizeni='Předehřev', typ_zarizeni=TypZarizeniChoice.PREDEHREV,
        )
        pec = Zarizeni.objects.create(
            kod_zarizeni='TQF_XL1', nazev_zarizeni='TQF XL 1',
            zkraceny_nazev_zarizeni='TQF XL 1', typ_zarizeni=TypZarizeniChoice.VICEUCELOVKA,
        )
        vcera = timezone.localdate() - timedelta(days=1)
        kroky = {}
        for zarizeni in (predehrev, pec):
            kroky[zarizeni.pk] = [
                SarzeKrok.objects.create(
                    sarze=Sarze.objects.create(datum_zalozeni=datum, stav_sarze=StavSarzeChoice.NALOZENA),
                    datum=datum, zacatek=zacatek, zarizeni=zarizeni,
                )
                for datum, zacatek in ((vcera - timedelta(days=1), time(23, 45)), (vcera, time(0, 15)))
            ]

        mapa = build_mapa_vyroby(timezone.now())
        predehrev_na_mape, pec_na_mape = (rada[0] for rada in mapa['rady_pracovist'])
        self.assertEqual([karta['krok'] for karta in predehrev_na_mape['sarze']], kroky[predehrev.pk])
        drivejsi, pozdejsi = kroky[pec.pk]
        self.assertEqual([karta['krok'] for karta in pec_na_mape['sarze']], [pozdejsi, drivejsi])

        html = render_to_string('orders/partials/mapa_vyroby_pracoviste.html', {
            'pracoviste': [predehrev_na_mape, pec_na_mape],
        })
        oddeleni = '<hr class="mapa-oddeleni-sarzi">'
        self.assertEqual(html.count(oddeleni), 1)
        self.assertLess(html.index(f'id="mapa-krok-{pozdejsi.pk}"'), html.index(oddeleni))
        self.assertLess(html.index(oddeleni), html.index(f'id="mapa-krok-{drivejsi.pk}"'))
        self.assertNotIn('<details', html)
        url = reverse('sarze_scan', args=[pozdejsi.sarze.cislo_sarze])
        self.assertIn(f'<a href="{url}">Šarže {pozdejsi.sarze}</a>', html)
        self.assertNotIn('Detail šarže', html)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_empty_batch_and_batch_with_shipped_crate_are_hidden_between_steps(self):
        pec = Zarizeni.objects.create(
            kod_zarizeni='TQF_XL1', nazev_zarizeni='TQF XL 1',
            zkraceny_nazev_zarizeni='TQF XL 1', typ_zarizeni=TypZarizeniChoice.VICEUCELOVKA,
        )
        vcera = timezone.localdate() - timedelta(days=1)
        for obsah in ('cast_expedovana', 'rozpracovany', 'prazdny'):
            sarze = Sarze.objects.create(datum_zalozeni=vcera, stav_sarze=StavSarzeChoice.NALOZENA)
            prvni = SarzeKrok.objects.create(
                sarze=sarze, poradi=1, datum=vcera, zacatek=time(8),
                datum_konce=vcera, konec=time(9), zarizeni=pec,
            )
            posledni = SarzeKrok.objects.create(
                sarze=sarze, poradi=2, datum=vcera, zacatek=time(9),
                datum_konce=vcera, konec=time(10), zarizeni=pec,
            )
            if obsah == 'prazdny':
                continue
            aktivni = self._bedna(StavBednyChoice.DO_ZPRACOVANI)
            SarzeKrokBedna.objects.create(krok=posledni, bedna=aktivni, patro=1)
            if obsah == 'cast_expedovana':
                SarzeKrokBedna.objects.create(krok=prvni, bedna=self.b_abc_ex, patro=1)
                samostatne_zobrazena = aktivni
            else:
                SarzeKrokBedna.objects.create(krok=prvni, bedna=aktivni, patro=1)
                zobrazeny_krok = posledni

        mapa = build_mapa_vyroby(timezone.now())

        self.assertEqual([karta['krok'] for karta in mapa['stoly_po_kaleni']], [zobrazeny_krok])
        self.assertEqual(mapa['bedny_bez_umisteni'], [samostatne_zobrazena])

    def test_partial_transfer_only_moves_copied_contents_to_new_workplace(self):
        naklad = Zarizeni.objects.create(
            kod_zarizeni='NAKLAD', nazev_zarizeni='Nakládání',
            zkraceny_nazev_zarizeni='Nakládání', typ_zarizeni=TypZarizeniChoice.NAKLADANI,
        )
        pec = Zarizeni.objects.create(
            kod_zarizeni='TQF_XL1', nazev_zarizeni='TQF XL 1',
            zkraceny_nazev_zarizeni='TQF XL 1', typ_zarizeni=TypZarizeniChoice.VICEUCELOVKA,
        )
        vcera = timezone.localdate() - timedelta(days=1)
        sarze = Sarze.objects.create(
            cislo_pracoviste=6, datum_zalozeni=vcera, stav_sarze=StavSarzeChoice.NALOZENA,
        )
        first = SarzeKrok.objects.create(sarze=sarze, poradi=1, datum=vcera, zacatek=time(8), zarizeni=naklad)
        second = SarzeKrok.objects.create(sarze=sarze, poradi=2, datum=vcera, zacatek=time(9), zarizeni=pec)
        with_transfer = self._bedna(StavBednyChoice.DO_ZPRACOVANI)
        left_at_loading = self._bedna(StavBednyChoice.DO_ZPRACOVANI)
        SarzeKrokBedna.objects.create(krok=first, bedna=with_transfer, patro=1, procent_z_patra=100)
        SarzeKrokBedna.objects.create(krok=first, bedna=left_at_loading, patro=2, procent_z_patra=100)
        SarzeKrokBedna.objects.create(krok=second, bedna=with_transfer, patro=1, procent_z_patra=100)

        mapa = build_mapa_vyroby(timezone.now())

        self.assertEqual(mapa['nakladani'][0]['sarze'][0]['bedny'], [left_at_loading])
        self.assertEqual(mapa['rady_pracovist'][1][0]['sarze'][0]['bedny'], [with_transfer])
        self.assertEqual(mapa['stoly_pred_kalenim'], [])
        self.assertEqual(mapa['stoly_po_kaleni'], [])
        self.assertEqual(mapa['bedny_bez_umisteni'], [])

    def test_batch_cards_follow_current_crate_locations(self):
        pec = Zarizeni.objects.create(
            kod_zarizeni='TQF_XL1', nazev_zarizeni='TQF XL 1',
            zkraceny_nazev_zarizeni='TQF XL 1', typ_zarizeni=TypZarizeniChoice.VICEUCELOVKA,
        )
        vcera = timezone.localdate() - timedelta(days=1)
        aktivni_bedna = self._bedna(StavBednyChoice.DO_ZPRACOVANI)
        bedna_ke_kontrole = self._bedna(StavBednyChoice.ZAKALENO)
        pozastavena_bedna = self._bedna(StavBednyChoice.DO_ZPRACOVANI, pozastaveno=True)

        for bedny, ma_konec in (
            ([aktivni_bedna, bedna_ke_kontrole, pozastavena_bedna], True),
            ([bedna_ke_kontrole], True),
            ([bedna_ke_kontrole], False),
        ):
            sarze = Sarze.objects.create(datum_zalozeni=vcera, stav_sarze=StavSarzeChoice.NALOZENA)
            krok = SarzeKrok.objects.create(
                sarze=sarze, poradi=1, datum=vcera, zacatek=time(8), zarizeni=pec,
                datum_konce=vcera if ma_konec else None, konec=time(9) if ma_konec else None,
            )
            for patro, bedna in enumerate(bedny, start=1):
                SarzeKrokBedna.objects.create(krok=krok, bedna=bedna, patro=patro)

        mapa = build_mapa_vyroby(timezone.now())

        self.assertEqual([karta['bedny'] for karta in mapa['stoly_po_kaleni']], [[aktivni_bedna]])
        self.assertEqual([karta['bedny'] for karta in mapa['rady_pracovist'][1][0]['sarze']], [[]])
        self.assertEqual(self._zona(mapa, 'kontrola', 'Zpracováno - ke kontrole'), [bedna_ke_kontrole])
        self.assertEqual(self._zona(mapa, 'kontrola', 'Pozastaveno'), [pozastavena_bedna])
        self.assertEqual(mapa['bedny_bez_umisteni'], [])

    def test_benches_use_furnace_steps_of_current_batch(self):
        predehrev = Zarizeni.objects.create(
            kod_zarizeni='PREDEHREV', nazev_zarizeni='Předehřev',
            zkraceny_nazev_zarizeni='Předehřev', typ_zarizeni=TypZarizeniChoice.PREDEHREV,
        )
        pec = Zarizeni.objects.create(
            kod_zarizeni='TQF_XL2', nazev_zarizeni='TQF XL 2',
            zkraceny_nazev_zarizeni='TQF XL 2', typ_zarizeni=TypZarizeniChoice.VICEUCELOVKA,
        )
        vcera = timezone.localdate() - timedelta(days=1)
        bedna_pred = self._bedna(StavBednyChoice.DO_ZPRACOVANI)
        bedna_po = self._bedna(StavBednyChoice.DO_ZPRACOVANI)

        # Vruty ze stejné bedny byly dříve v jiné šarži.
        puvodni = Sarze.objects.create(datum_zalozeni=vcera, stav_sarze=StavSarzeChoice.UKONCENA)
        starsi_kaleni = SarzeKrok.objects.create(
            sarze=puvodni, poradi=1, datum=vcera, zacatek=time(6), konec=time(7), zarizeni=pec,
        )
        SarzeKrokBedna.objects.create(krok=starsi_kaleni, bedna=bedna_pred, patro=1)

        sarze_pred = Sarze.objects.create(datum_zalozeni=vcera, stav_sarze=StavSarzeChoice.NALOZENA)
        krok_pred = SarzeKrok.objects.create(
            sarze=sarze_pred, poradi=1, datum=vcera, zacatek=time(8), konec=time(9), zarizeni=predehrev,
        )
        SarzeKrokBedna.objects.create(krok=krok_pred, bedna=bedna_pred, patro=1)

        sarze_po = Sarze.objects.create(datum_zalozeni=vcera, stav_sarze=StavSarzeChoice.NALOZENA)
        krok_pec = SarzeKrok.objects.create(
            sarze=sarze_po, poradi=1, datum=vcera, zacatek=time(9), konec=time(10), zarizeni=pec,
        )
        posledni_krok = SarzeKrok.objects.create(
            sarze=sarze_po, poradi=2, datum=vcera, zacatek=time(10), konec=time(11), zarizeni=predehrev,
        )
        for krok in (krok_pec, posledni_krok):
            SarzeKrokBedna.objects.create(krok=krok, bedna=bedna_po, patro=1)

        mapa = build_mapa_vyroby(timezone.now())

        self.assertEqual(mapa['stoly_pred_kalenim'], [
            {'krok': krok_pred, 'bedny': [bedna_pred], 'mimo_db': []},
        ])
        self.assertEqual(mapa['stoly_po_kaleni'], [
            {'krok': posledni_krok, 'bedny': [bedna_po], 'mimo_db': []},
        ])
