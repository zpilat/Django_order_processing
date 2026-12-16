from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

from orders.choices import StavBednyChoice, ZinkovaniChoice
from orders.models import Bedna, KontrolaBedny, Odberatel, OdeslaniDoZinkovny, Zakazka
from orders.services.exceptions import ServiceValidationError
from orders.services.zinkovani_service import (
    odebrat_bedny_z_odeslani_do_zinkovny,
    opravitelna_odeslani_do_zinkovny,
    pridat_bedny_k_odeslani_do_zinkovny,
    tisk_dl_zinkovny,
    ulozit_odeslani_do_zinkovny,
)
from orders.tests.tests_actions import ActionsBase


class OpravaOdeslaniDoZinkovnyTests(ActionsBase):
    def setUp(self):
        self.odberatel.nabizet_pro_zinkovani = True
        self.odberatel.zkratka = 'CVP'
        self.odberatel.save(update_fields=['nabizet_pro_zinkovani', 'zkratka'])
        self.prvni = self.vytvorit_bednu_k_zinkovani()
        self.odeslani = self.odeslat(self.prvni)
        self.detail = reverse('admin:orders_odeslanidozinkovny_change', args=[self.odeslani.pk])
        self.odebrat = reverse('admin:orders_odeslanidozinkovny_odebrat_bedny', args=[self.odeslani.pk])

    def vytvorit_bednu_k_zinkovani(self, zakazka=None):
        bedna = self._create_bedna_in_state(StavBednyChoice.ZKONTROLOVANO, zinkovat=ZinkovaniChoice.ZINKOVAT)
        if zakazka is not None:
            bedna.zakazka = zakazka
            bedna.save(update_fields=['zakazka'])
        KontrolaBedny.objects.create(bedna=bedna, cistota='OK', ulozeni='OK', uvolneni='UV')
        return bedna

    def odeslat(self, bedna, *, odberatel=None, datum=date(2026, 12, 15)):
        return ulozit_odeslani_do_zinkovny(
            ids={bedna.pk}, zinkovna_id=(odberatel or self.odberatel).pk, datum=datum, poznamka='', uzivatel=self.user,
        )

    def test_cislo_dl_vede_samostatnou_radu_podle_zinkovny_a_roku(self):
        self.assertEqual(self.odeslani.cislo_dl, 'CVP-2026-0001')
        with patch('orders.services.zinkovani_service.HTML') as tvorba_pdf:
            tvorba_pdf.return_value.write_pdf.return_value = b'%PDF'
            pdf = tisk_dl_zinkovny(self.odeslani)
        self.assertEqual(pdf['Content-Disposition'], 'inline; filename="dodaci_list_CVP-2026-0001.pdf"')
        self.assertIn('CVP-2026-0001', tvorba_pdf.call_args.kwargs['string'])

        OdeslaniDoZinkovny.objects.filter(pk=self.odeslani.pk).update(cislo_dl='ZIN-2026-0075')
        jina = Odberatel.objects.create(nazev='Jiná zinkovna', zkraceny_nazev='Jiná', zkratka='JIN', nabizet_pro_zinkovani=True)
        for odberatel, datum, cislo_dl in (
            (jina, date(2026, 12, 15), 'JIN-2026-0001'),
            (self.odberatel, date(2026, 12, 15), 'CVP-2026-0002'),
            (self.odberatel, date(2027, 1, 1), 'CVP-2027-0001'),
            (self.odberatel, date(2026, 12, 16), 'CVP-2026-0003'),
        ):
            odeslani = self.odeslat(self.vytvorit_bednu_k_zinkovani(), odberatel=odberatel, datum=datum)
            self.assertEqual(odeslani.cislo_dl, cislo_dl)

    def test_pridani_a_odebrani_pres_admin_zachova_cislo_a_historii(self):
        druha_zakazka = Zakazka.objects.create(
            kamion_prijem=self.kamion_prijem, artikl='A2', popis='Další zakázka',
            prumer=1, delka=1, predpis=self.predpis, typ_hlavy=self.typ_hlavy,
        )
        jina = self.vytvorit_bednu_k_zinkovani(druha_zakazka)
        pridat_bedny_k_odeslani_do_zinkovny(odeslani_id=self.odeslani.pk, ids={jina.pk}, uzivatel=self.user)
        doplnena = self.vytvorit_bednu_k_zinkovani()
        cislo_dl = self.odeslani.cislo_dl

        self.client.force_login(self.user)
        seznam = reverse('admin:orders_bedna_changelist') + '?zinkovani=KZ'
        data = {'action': 'pridat_bedny_k_odeslani_do_zinkovny_action', '_selected_action': [doplnena.pk]}
        formular = self.client.post(seznam, {**data, 'index': '0'})
        self.assertContains(formular, 'Přidat vybrané bedny')
        self.assertContains(formular, cislo_dl)
        response = self.client.post(seznam, {**data, 'apply': '1', 'odeslani': self.odeslani.pk})
        self.assertRedirects(response, self.detail, fetch_redirect_response=False)
        self.assertEqual(OdeslaniDoZinkovny.objects.get().cislo_dl, cislo_dl)
        doplnena.refresh_from_db()
        self.assertEqual(doplnena.zinkovat, ZinkovaniChoice.V_ZINKOVNE)
        self.assertEqual(doplnena.history.first().history_change_reason, f'Přidání k odeslání do zinkovny, DL {cislo_dl}.')
        self.assertEqual(doplnena.history.first().history_user, self.user)

        with patch('orders.services.zinkovani_service.HTML') as tvorba_pdf:
            tvorba_pdf.return_value.write_pdf.return_value = b'%PDF'
            tisk_dl_zinkovny(self.odeslani)
        html = tvorba_pdf.call_args.kwargs['string']
        self.assertEqual(html.count('<tbody class="zakazka">'), 2)
        self.assertEqual(html.count('rowspan="2"'), 1)

        polozka = self.odeslani.polozky.get(bedna=doplnena)
        self.assertContains(self.client.get(self.detail), 'Odebrat vybrané bedny a vrátit na Zinkovat')
        response = self.client.post(self.odebrat, {'polozky': [polozka.pk, polozka.pk + 1000]})
        self.assertRedirects(response, self.detail, fetch_redirect_response=False)
        self.assertTrue(self.odeslani.polozky.filter(pk=polozka.pk).exists())
        self.client.post(self.odebrat, {'polozky': [polozka.pk]})
        doplnena.refresh_from_db()
        self.assertEqual(doplnena.zinkovat, ZinkovaniChoice.ZINKOVAT)
        self.assertFalse(self.odeslani.polozky.filter(pk=polozka.pk).exists())
        self.assertEqual(doplnena.history.first().history_change_reason, f'Odebrání z odeslání do zinkovny, DL {cislo_dl}.')
        self.assertEqual(doplnena.history.first().history_user, self.user)

    def test_opravu_nelze_provest_po_navratu_nebo_v_drivejsim_odeslani(self):
        dalsi = self.vytvorit_bednu_k_zinkovani()
        polozka = self.odeslani.polozky.get()
        Bedna.objects.filter(pk=self.prvni.pk).update(zinkovat=ZinkovaniChoice.POZINKOVANO)
        self.assertFalse(opravitelna_odeslani_do_zinkovny().filter(pk=self.odeslani.pk).exists())
        Bedna.objects.filter(pk=self.prvni.pk).update(zinkovat=ZinkovaniChoice.ZINKOVAT)
        nove_odeslani = self.odeslat(self.prvni)
        self.assertTrue(opravitelna_odeslani_do_zinkovny().filter(pk=nove_odeslani.pk).exists())

        with self.assertRaisesMessage(ServiceValidationError, 'v tomto odeslání'):
            pridat_bedny_k_odeslani_do_zinkovny(odeslani_id=self.odeslani.pk, ids={dalsi.pk}, uzivatel=self.user)
        with self.assertRaisesMessage(ServiceValidationError, 'v tomto odeslání'):
            odebrat_bedny_z_odeslani_do_zinkovny(odeslani_id=self.odeslani.pk, polozky_ids={polozka.pk}, uzivatel=self.user)
        self.assertEqual(list(self.odeslani.polozky.all()), [polozka])
        dalsi.refresh_from_db()
        self.assertEqual(dalsi.zinkovat, ZinkovaniChoice.ZINKOVAT)

    def test_dodaci_list_vypise_cislo_chybejici_bedny(self):
        self.odeslani.polozky.update(bedna=None)
        with self.assertRaisesMessage(ServiceValidationError, f'chybí bedny č. {self.prvni.cislo_bedny}'):
            tisk_dl_zinkovny(self.odeslani)

    def test_prava_a_opakovane_naplneni_prazdneho_odeslani(self):
        polozka = self.odeslani.polozky.get()
        prohlizejici = get_user_model().objects.create_user('pouze-tisk', is_staff=True)
        prohlizejici.user_permissions.add(Permission.objects.get(codename='view_odeslanidozinkovny'))
        self.client.force_login(prohlizejici)
        self.assertNotContains(self.client.get(self.detail), 'Odebrat vybrané bedny')
        self.assertEqual(self.client.post(self.odebrat, {'polozky': [polozka.pk]}).status_code, 403)
        self.assertTrue(self.odeslani.polozky.filter(pk=polozka.pk).exists())

        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.odebrat).status_code, 405)
        self.client.post(self.odebrat, {'polozky': [polozka.pk]})
        self.assertFalse(self.odeslani.polozky.exists())
        with self.assertRaisesMessage(ServiceValidationError, 'alespoň jednu bednu'):
            tisk_dl_zinkovny(self.odeslani)
        pridat_bedny_k_odeslani_do_zinkovny(odeslani_id=self.odeslani.pk, ids={self.prvni.pk}, uzivatel=self.user)
        self.assertEqual(self.odeslani.polozky.get().bedna, self.prvni)
