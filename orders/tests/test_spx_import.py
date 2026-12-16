from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
from io import BytesIO
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from openpyxl import Workbook

from orders.import_strategies import SPXImportStrategy
from orders.forms import ImportZakazekForm
from orders.models import Bedna, Kamion, Predpis, TypHlavy, Zakaznik


HEADERS = ['Bestellnr.', 'Material', 'Kurztext', 'Menge', 'ME Gewicht', 'GE']


def workbook_bytes(crates, extra_headers=('FAUF', 'LE-Nummer')):
    workbook = Workbook()
    sheet = workbook.active
    for row in range(1, 6):
        sheet.cell(row, 1, 'Import SPX')
    sheet.append(HEADERS + list(extra_headers))
    for index, crate in enumerate(crates):
        values = {
            'Bestellnr.': f'450156{index:04}', 'Material': '0641000801800',
            'Kurztext': 'SPAX-3 SMK TSP40', 'Menge': 5000,
            'ME Gewicht': 200, 'GE': 313, **crate,
        }
        sheet.append([values.get(header) for header in HEADERS + list(extra_headers)])
        sheet.append([
            '5087693', None, 'TGW 8,0*180,00', None, None, None,
            *[crate.get(f'lower_{header}') for header in extra_headers],
        ])
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


class PreviewCells(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.rows.append(0)
        elif tag in ('td', 'th') and self.rows:
            self.rows[-1] += 1


class SPXImportParsingTests(SimpleTestCase):
    def parse(self, crates, extra_headers=('FAUF', 'LE-Nummer')):
        return SPXImportStrategy().parse_excel(
            BytesIO(workbook_bytes(crates, extra_headers)), SimpleNamespace(user='test'), None,
        )

    def test_old_six_column_workbook_remains_supported(self):
        frame, preview, errors, warnings, required = self.parse([{}], extra_headers=())
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
        self.assertIsNone(frame.iloc[0]['fauf'])
        self.assertIsNone(frame.iloc[0]['behalter_nr'])
        self.assertNotIn('fauf', required)
        self.assertEqual(SPXImportStrategy().map_row_to_bedna_kwargs(frame.iloc[0])['fauf'], None)

    def test_optional_identifiers_stay_with_their_crates_after_sorting(self):
        frame, preview, errors, _, _ = self.parse([
            {'Material': '0641000802400', 'Bestellnr.': 'WO-B',
             'FAUF': 2345395, 'LE-Nummer': '0004497174'},
            {'Bestellnr.': 'WO-A', 'FAUF': ' 2345397 ', 'LE-Nummer': ' 0004497177 '},
        ])
        self.assertEqual(errors, [])
        self.assertEqual(list(frame['vyrobni_zakazka']), ['WO-A', 'WO-B'])
        for row, expected_fauf, expected_le in zip(
            [frame.iloc[0], frame.iloc[1]], [2345397, 2345395], ['0004497177', '0004497174'],
        ):
            values = SPXImportStrategy().map_row_to_bedna_kwargs(row)
            self.assertEqual(values['fauf'], expected_fauf)
            self.assertIsInstance(values['fauf'], int)
            self.assertEqual(values['behalter_nr'], expected_le)
        self.assertEqual(preview[0]['behalter_nr'], '0004497177')

    def test_blank_identifiers_and_zero_fauf(self):
        frame, preview, errors, _, _ = self.parse([
            {}, {'FAUF': 0, 'LE-Nummer': '0000000000'},
        ])
        self.assertEqual(errors, [])
        self.assertIsNone(frame.iloc[0]['fauf'])
        self.assertEqual(frame.iloc[1]['fauf'], 0)
        self.assertEqual(preview[1]['fauf'], 0)

    def test_each_new_column_can_be_used_independently(self):
        for header, field, value in [('FAUF', 'fauf', 2345395), ('LE-Nummer', 'behalter_nr', '0004497174')]:
            with self.subTest(header=header):
                frame, _, errors, _, _ = self.parse([{header: value}], extra_headers=(header,))
                self.assertEqual(errors, [])
                self.assertEqual(frame.iloc[0][field], value)

    def test_invalid_fauf_values_fail_during_preview(self):
        for value in ('-1', '1.5', '123.0', '1e6', 'text', '2147483648', True):
            with self.subTest(value=value):
                _, _, errors, _, _ = self.parse([{'FAUF': value}])
                self.assertTrue(any('Řádek 7' in e and 'FAUF' in e for e in errors), errors)

    def test_maximum_fauf_and_twenty_character_le_are_valid(self):
        frame, _, errors, _, _ = self.parse([{'FAUF': 2147483647, 'LE-Nummer': '0' * 20}])
        self.assertEqual(errors, [])
        self.assertEqual(frame.iloc[0]['fauf'], 2147483647)
        self.assertEqual(frame.iloc[0]['behalter_nr'], '0' * 20)

    def test_le_number_is_not_truncated(self):
        _, _, errors, _, _ = self.parse([{'LE-Nummer': '0' * 21}])
        self.assertTrue(any('Řádek 7' in e and 'LE-Nummer' in e for e in errors), errors)

    def test_identifiers_in_lower_row_are_rejected_instead_of_discarded(self):
        _, _, errors, _, _ = self.parse([{'lower_FAUF': 2345395, 'lower_LE-Nummer': '0004497174'}])
        self.assertEqual(len(errors), 2)
        self.assertTrue(all('Řádek 8' in e and 'horní řádek' in e for e in errors))

    def test_zero_and_negative_tare_remain_rejected(self):
        for gross in (200, 199):
            with self.subTest(gross=gross):
                _, _, errors, _, _ = self.parse([{'GE': gross}])
                self.assertTrue(any('Řádek 7' in e and '4501560000' in e and 'tára musí být kladná' in e for e in errors))

    def test_preview_columns_align_when_first_identifiers_are_blank(self):
        _, preview, errors, _, _ = self.parse([{}, {'FAUF': 0, 'LE-Nummer': '0004497174'}])
        self.assertEqual(errors, [])
        html = render_to_string('admin/import_zakazky.html', {
            'preview': preview, 'form': ImportZakazekForm(),
        })
        self.assertIn('LE-Nummer', html)
        self.assertIn('FAUF', html)
        self.assertIn('<td>0</td>', html)
        self.assertIn('0004497174', html)
        parser = PreviewCells()
        parser.feed(html)
        self.assertEqual(len(parser.rows), 3)
        self.assertEqual(len(set(parser.rows)), 1)


class SPXImportSavingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser('spx-import-admin', password='test')
        cls.customer = Zakaznik.objects.create(
            nazev='SPX import', zkraceny_nazev='SPX', zkratka='SPX', ciselna_rada=300000,
        )
        cls.truck = Kamion.objects.create(zakaznik=cls.customer, datum=date.today())
        TypHlavy.objects.create(nazev='SK')
        Predpis.objects.create(nazev='SPAX-3 Ø8_SK', zakaznik=cls.customer)

    def setUp(self):
        self.client.force_login(self.user)
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.settings_override = self.settings(MEDIA_ROOT=temporary.name)
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.url = reverse('admin:import_zakazek_beden') + f'?kamion={self.truck.pk}'

    def upload(self, crates, extra_headers=('FAUF', 'LE-Nummer')):
        file = SimpleUploadedFile(
            'spx.xlsx', workbook_bytes(crates, extra_headers),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        return self.client.post(self.url, {'file': file})

    def test_preview_then_confirmation_saves_identifiers_and_initial_history(self):
        response = self.upload([{}, {'FAUF': 2345395, 'LE-Nummer': '0004497174'}])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['errors'], [])
        self.assertFalse(Bedna.objects.exists())
        self.assertContains(response, '0004497174')
        response = self.client.post(self.url, {'tmp_token': response.context['tmp_token']})
        self.assertEqual(response.status_code, 302)
        crates = list(Bedna.objects.order_by('vyrobni_zakazka'))
        self.assertEqual(len(crates), 2)
        self.assertEqual(crates[0].zakazka_id, crates[1].zakazka_id)
        self.assertIsNone(crates[0].fauf)
        self.assertIsNone(crates[0].behalter_nr)
        self.assertEqual(crates[1].fauf, 2345395)
        self.assertEqual(crates[1].behalter_nr, '0004497174')
        self.assertEqual(crates[1].tara, Decimal('113.0'))
        initial = crates[1].history.first()
        self.assertEqual(initial.fauf, crates[1].fauf)
        self.assertEqual(initial.behalter_nr, crates[1].behalter_nr)

    def test_legacy_workbook_can_still_be_saved(self):
        response = self.upload([{}], extra_headers=())
        self.assertEqual(response.context['errors'], [])
        result = self.client.post(self.url, {'tmp_token': response.context['tmp_token']})
        self.assertEqual(result.status_code, 302)
        crate = Bedna.objects.get()
        self.assertIsNone(crate.fauf)
        self.assertIsNone(crate.behalter_nr)

    def test_invalid_identifier_prevents_any_crates_being_saved(self):
        response = self.upload([{}, {'FAUF': '-1'}])
        self.assertTrue(response.context['errors'])
        self.assertFalse(Bedna.objects.exists())
        response = self.client.post(self.url, {'tmp_token': response.context['tmp_token']})
        self.assertTrue(response.context['errors'])
        self.assertFalse(Bedna.objects.exists())
