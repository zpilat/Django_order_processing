from collections import defaultdict

from django.db.models import Exists, OuterRef, Prefetch

from orders.choices import KamionChoice, TypZkouskyChoice, UvolneniKontrolyChoice
from orders.models import Bedna, KontrolaBedny, MereniBedny

from .exceptions import ServiceValidationError


MEASUREMENT_TYPES = (
    TypZkouskyChoice.TVRDOST_POVRCHU, TypZkouskyChoice.TVRDOST_JADRA,
    TypZkouskyChoice.PROHYB_PO_ROVNANI, TypZkouskyChoice.PROHYB_PO_TZ,
)
MECHANICAL_REASONS = (
    'neshoda_ohyb_nizky', 'neshoda_krut_nizky', 'neshoda_krut_vysoky',
)
DEVIATION_LABELS = {
    'neshoda_cistota': 'insufficient cleanliness',
    'neshoda_krut_nizky': 'torsional strength low',
    'neshoda_krut_vysoky': 'torsional strength high',
    'neshoda_ohyb_nizky': 'bending angle low',
    'neshoda_tvrdost_povrchu_nizka': 'surface hardness low',
    'neshoda_tvrdost_povrchu_vysoka': 'surface hardness high',
    'neshoda_tvrdost_jadra_nizka': 'core hardness low',
    'neshoda_tvrdost_jadra_vysoka': 'core hardness high',
    'neshoda_vrstva': 'nonconforming case depth',
    'neshoda_krivost': 'deflection out of tolerance',
    'neshoda_pomichane_vruty': 'mixed screws',
    'neshoda_chyba_v_procesu': 'process error',
    'neshoda_jine': 'other',
}


def build_spx_certificate_rows(kamion):
    """Sestaví certifikát z kontrol běžných beden výdejových zakázek."""
    if kamion.prijem_vydej != KamionChoice.VYDEJ or kamion.zakaznik.zkratka != 'SPX':
        raise ServiceValidationError('Certifikát 3.1 lze tisknout pouze pro kamiony výdej zákazníka SPX.')

    measurements = MereniBedny.objects.filter(typ_zkousky__in=MEASUREMENT_TYPES).order_by('poradi', 'pk')
    crates = Bedna.objects.filter(atypicky_prubeh=False).select_related('kontrola')
    crates = crates.order_by('cislo_bedny', 'pk').prefetch_related(
        Prefetch('kontrola__mereni', queryset=measurements, to_attr='certificate_measurements'),
    )
    atypical_crates = Bedna.objects.filter(zakazka_id=OuterRef('pk'), atypicky_prubeh=True)
    orders = kamion.zakazky_vydej.order_by('pk').annotate(
        has_atypical_crates=Exists(atypical_crates),
    ).prefetch_related(
        Prefetch('bedny', queryset=crates, to_attr='certificate_crates'),
    )
    rows = []
    errors = []
    for order in orders:
        if not order.certificate_crates:
            if not order.has_atypical_crates:
                errors.append(f'Zakázka {order.artikl} (ID {order.pk}) nemá žádné bedny.')
            continue

        row = {
            'zakazka': order, 'bedny': order.certificate_crates,
            'tvrdost_povrchu': [], 'tvrdost_jadra': [], 'hazeni': [],
            'ohyb': 'OK', 'krut': 'OK',
        }
        for index, crate in enumerate(row['bedny']):
            control = getattr(crate, 'kontrola', None)
            label = f'Zakázka {order.artikl} (ID {order.pk}), bedna {crate.cislo_bedny}'
            if control and control.uvolneni == UvolneniKontrolyChoice.NESHODA:
                reasons = [
                    str(control._meta.get_field(field).verbose_name)
                    for field in MECHANICAL_REASONS if getattr(control, field)
                ]
                if reasons:
                    errors.append(f'{label}: Neshoda – {", ".join(reasons)}.')
            if index >= 3:
                continue

            first_values = {}
            for measurement in (control.certificate_measurements if control else ()):
                first_values.setdefault(measurement.typ_zkousky, measurement.hodnota)
            for kind in (TypZkouskyChoice.TVRDOST_POVRCHU, TypZkouskyChoice.TVRDOST_JADRA):
                value = first_values.get(kind)
                if value is None:
                    errors.append(f'{label}: chybí měření {kind.label}.')
                else:
                    row[kind].append(value)
            deflection = first_values.get(TypZkouskyChoice.PROHYB_PO_ROVNANI)
            if deflection is None:
                deflection = first_values.get(TypZkouskyChoice.PROHYB_PO_TZ)
            if deflection is None:
                errors.append(f'{label}: chybí Prohyb po rovnání i Prohyb po TZ.')
            else:
                row['hazeni'].append(deflection)
        rows.append(row)

    if not orders:
        errors.append('Kamion nemá žádné výdejové zakázky.')
    elif not rows and not errors:
        errors.append('Kamion obsahuje pouze bedny s atypickým průběhem.')
    if errors:
        raise ServiceValidationError('Certifikát 3.1 nelze vytvořit:\n' + '\n'.join(errors))
    return rows


def build_spx_certificate_deviations(rows):
    """Seskupí aktuální QS odchylky všech beden zahrnutých do certifikátu."""
    orders_by_reason = defaultdict(set)
    crates_by_reason = defaultdict(set)
    reasons = KontrolaBedny.NESHODA_FIELDS
    for row in rows:
        for crate in row['bedny']:
            control = getattr(crate, 'kontrola', None)
            if not control or control.uvolneni != UvolneniKontrolyChoice.UVOLNENO_S_ODCHYLKOU:
                continue
            order_number = (crate.vyrobni_zakazka or '').strip()
            for reason in reasons:
                if getattr(control, reason):
                    if order_number:
                        orders_by_reason[reason].add(order_number)
                    else:
                        crates_by_reason[reason].add(crate.cislo_bedny)

    return [
        {
            'label': DEVIATION_LABELS[reason],
            'orders': sorted(orders_by_reason[reason]),
            'crates': sorted(crates_by_reason[reason]),
        }
        for reason in reasons if reason in orders_by_reason or reason in crates_by_reason
    ]
