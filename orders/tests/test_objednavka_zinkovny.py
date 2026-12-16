from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

from orders.models import Bedna, CenaZinkovani, Odberatel, OdeslaniDoZinkovny, Predpis, TypZinkovani, Zakazka
from orders.services.zinkovani_service import ODESILATEL
from orders.tests.tests_actions import ActionsBase


class ObjednavkaZinkovnyTests(ActionsBase):
    def setUp(self):
        self.odeslani = OdeslaniDoZinkovny.objects.create(
            cislo_dl='CVP-2026-0012', datum=date(2026, 12, 14), odberatel=self.odberatel,
            zinkovna_nazev='CVP Galvanika', zinkovna={'adresa': 'Nádražní 912'}, odesilatel=ODESILATEL,
        )
        self.typ = TypZinkovani.objects.create(popis='EN ISO 4042', min_tloustka=8, poznamka='na hlavě min. 8 µm')
        self.predpis.typ_zinkovani = self.typ
        self.predpis.save(update_fields=['typ_zinkovani'])
        self.seznam = reverse('admin:orders_odeslanidozinkovny_changelist')
        self.objednavka = reverse('admin:orders_odeslanidozinkovny_objednavka', args=[self.odeslani.pk])
        self.client.force_login(self.user)

    def polozka(self, cislo, *, zakazka=None, delka=100, netto=10, kusy=400):
        zakazka = zakazka or self.zakazka
        bedna = Bedna.objects.create(zakazka=zakazka, hmotnost=netto, mnozstvi=kusy)
        bedna.cislo_bedny = cislo
        bedna.save(update_fields=['cislo_bedny'])
        return self.odeslani.polozky.create(
            bedna=bedna, zakazka=zakazka, cislo_bedny=cislo, artikl=zakazka.artikl, popis='Vrut 8x100',
            prumer=8, delka=delka,
        )

    def sazba(self, cena, *, zinkovna=None, delka_min=100, delka_max=None):
        return CenaZinkovani.objects.create(
            typ_zinkovani=self.typ, zinkovna=zinkovna or self.odberatel,
            delka_min=delka_min, delka_max=delka_max, cena_za_kg=cena,
        )

    def test_akce_tiskne_bedny_po_radku_a_opakovany_tisk_bere_aktualni_sazbu(self):
        jina_zakazka = Zakazka.objects.create(
            kamion_prijem=self.kamion_prijem, artikl='A2', popis='Vrut', prumer=8, delka=100,
            predpis=self.predpis, typ_hlavy=self.typ_hlavy,
        )
        self.polozka(321, netto=Decimal('10.1'), kusy=400)
        self.polozka(323, zakazka=jina_zakazka, netto=Decimal('1.1'), kusy=40)
        self.polozka(322, netto=Decimal('20.1'), kusy=600)
        self.sazba('0.9900', delka_min=0, delka_max=100)
        jina = Odberatel.objects.create(nazev='Jiná', zkraceny_nazev='Jiná', zkratka='JIN')
        self.sazba('0.8800', zinkovna=jina)
        sazba = self.sazba('0.6200')

        response = self.client.post(self.seznam, {
            'action': 'vytisknout_objednavku', '_selected_action': [self.odeslani.pk], 'index': '0',
        })
        self.assertRedirects(response, self.objednavka, fetch_redirect_response=False)
        self.assertContains(self.client.get(self.objednavka), 'Dodací termín')
        for aktualni_cena, castky, celkem in (
            ('0.6200', ('6,26', '12,46', '0,68'), '19,40'),
            ('0.7500', ('7,58', '15,08', '0,83'), '23,49'),
        ):
            sazba.cena_za_kg = Decimal(aktualni_cena)
            sazba.save(update_fields=['cena_za_kg'])
            with patch('orders.services.objednavka_zinkovny_service.HTML') as tvorba_pdf:
                tvorba_pdf.return_value.write_pdf.return_value = b'%PDF'
                response = self.client.post(self.objednavka, {'dodaci_termin': '2026-12-30'})
            self.assertEqual(response['Content-Type'], 'application/pdf')
            self.assertEqual(response['Content-Disposition'], 'inline; filename="objednavka_CVP-2026-0012.pdf"')
            html = tvorba_pdf.call_args.kwargs['string']
            self.assertEqual(html.count('<td>A1</td>'), 2)
            self.assertEqual(html.count('<td>Vrut</td>'), 3)
            self.assertNotIn('Vrut 8x100', html)
            self.assertEqual(html.count('<tr class="zacatek-zakazky">'), 1)
            self.assertLess(html.index('<td>321</td>'), html.index('<td>322</td>'))
            self.assertLess(html.index('<td>322</td>'), html.index('<tr class="zacatek-zakazky">'))
            self.assertLess(html.index('<tr class="zacatek-zakazky">'), html.index('<td>323</td>'))
            self.assertIn('8 × 100', html)
            self.assertIn('25,25', html)
            self.assertIn('33,50', html)
            self.assertIn('Celková netto hmotnost 31,3 kg', html)
            for castka in castky:
                self.assertIn(f'<td>{castka}</td>', html)
            self.assertIn(f'Celková cena {celkem} EUR', html)
            self.assertIn('30. 12. 2026', html)
            self.assertIn('Galvanický zinek podle EN ISO 4042 (na hlavě min. 8 µm)', html)
            self.assertIn('Kluzný lak SurTec 522', html)
            self.assertIn(self.user.email, html)
            self.assertNotIn(ODESILATEL['telefon'], html)

    def test_tisk_po_oprave_bedny_prepocita_hmotnost_vrutu_a_cenu(self):
        polozka = self.polozka(321, netto=10, kusy=400)
        self.sazba('0.6200')
        self.assertContains(self.client.get(self.objednavka), 'Dodací termín')
        bedna = polozka.bedna
        bedna.hmotnost = Decimal('12.0')
        bedna.mnozstvi = 600
        bedna.save(update_fields=['hmotnost', 'mnozstvi'])

        with patch('orders.services.objednavka_zinkovny_service.HTML') as tvorba_pdf:
            tvorba_pdf.return_value.write_pdf.return_value = b'%PDF'
            response = self.client.post(self.objednavka, {})
        self.assertEqual(response['Content-Type'], 'application/pdf')
        html = tvorba_pdf.call_args.kwargs['string']
        self.assertIn('<td>12,0</td>', html)
        self.assertIn('<td>20,00</td>', html)
        self.assertIn('<td>7,44</td>', html)
        self.assertIn('Celková netto hmotnost 12,0 kg', html)
        self.assertIn('Celková cena 7,44 EUR', html)

    def test_kontrola_vypise_vsechny_dotcene_bedny_a_zastavi_tisk(self):
        predpis = Predpis.objects.create(nazev='Bez typu', zakaznik=self.zakaznik)
        zakazka = Zakazka.objects.create(
            kamion_prijem=self.kamion_prijem, artikl='A2', popis='Vrut', prumer=8, delka=100,
            predpis=predpis, typ_hlavy=self.typ_hlavy,
        )
        self.polozka(321, zakazka=zakazka)
        self.polozka(322, delka=50, kusy=0)
        self.polozka(323, delka=200)
        polozka_bez_bedny = self.polozka(324)
        polozka_bez_bedny.bedna = None
        polozka_bez_bedny.save(update_fields=['bedna'])
        self.sazba('0.6200')
        self.sazba('0.7500', delka_min=150)

        with patch('orders.services.objednavka_zinkovny_service.HTML') as tvorba_pdf:
            response = self.client.post(self.objednavka, {})
        tvorba_pdf.assert_not_called()
        chyby = response.context['chyby_polozek']
        self.assertEqual([chyba['polozka'].cislo_bedny for chyba in chyby], [321, 322, 323, 324])
        self.assertContains(response, 'V předpisu chybí typ zinkování.')
        self.assertContains(response, 'V ceníku zinkovny chybí sazba')
        self.assertContains(response, 'Na bedně chybí kladný počet kusů.')
        self.assertContains(response, 'Bedna v evidenci chybí.')
        self.assertContains(response, 'překrývá více pásem')

    def test_tisk_vyzaduje_pristup_k_nakupnim_sazbam(self):
        uzivatel = get_user_model().objects.create_user('logistika', is_staff=True)
        uzivatel.user_permissions.add(Permission.objects.get(codename='view_odeslanidozinkovny'))
        self.client.force_login(uzivatel)
        self.assertNotContains(self.client.get(self.seznam), 'Vytisknout objednávku')
        self.assertEqual(self.client.get(self.objednavka).status_code, 403)
        uzivatel.user_permissions.add(Permission.objects.get(codename='view_cenazinkovani'))
        self.assertContains(self.client.get(self.seznam), 'Vytisknout objednávku')
        self.assertContains(self.client.get(self.objednavka), 'Odeslání neobsahuje žádné bedny.')
