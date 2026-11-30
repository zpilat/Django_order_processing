"""Orientační práce měřičů z historie, bez změn původních měření."""

from bisect import bisect_right
from collections import Counter, defaultdict

from django.utils import timezone

from orders.choices import StavBednyChoice, TypZkouskyChoice as Test
from orders.models import Bedna, KontrolaBedny, MereniBedny


TEST_DURATION_FIELDS = {
    Test.OHYB: 'doba_ohyb',
    Test.KRUT: 'doba_krut',
    Test.PROHYB_PO_TZ: 'doba_prohyb',
    Test.PROHYB_PO_KOULENI: 'doba_prohyb',
    Test.PROHYB_PO_ROVNANI: 'doba_prohyb',
    Test.TVRDOST_JADRA: 'doba_tvrdost_jadra',
    Test.TVRDOST_POVRCHU: 'doba_tvrdost_povrchu',
    Test.VRSTVA: 'doba_vrstva',
}
PER_VALUE_TESTS = {Test.TVRDOST_JADRA, Test.TVRDOST_POVRCHU, Test.VRSTVA}
FOLLOWUP_TESTS = {Test.PROHYB_PO_KOULENI, Test.PROHYB_PO_ROVNANI}


def _completion_cycles(states, completion_ids):
    """Další cyklus začíná návratem do Zakaleno po předchozím dokončení."""
    cycles = []
    previous_state = None
    start = None
    for state in states:
        if (
            cycles and state['stav_bedny'] == StavBednyChoice.ZAKALENO
            and previous_state != StavBednyChoice.ZAKALENO
            and state['history_type'] != '-'
        ):
            start = state['history_date']
        if state['history_id'] in completion_ids:
            cycles.append((start, state['history_date']))
            start = state['history_date']
        previous_state = state['stav_bedny']
    return cycles


def _is_measurement_write(row, previous):
    return row['history_type'] == '+' or (
        row['history_type'] == '~' and previous is not None
        and (row['hodnota'], row['typ_zkousky']) != (previous['hodnota'], previous['typ_zkousky'])
    )


def _measurement_author(row):
    if row['history_type'] == '+':
        return row['zmereno_at'], row['zmeril_id']
    # Přepis v dalším výrobním cyklu má původní zmeril/zmereno_at.
    return row['history_date'], row['history_user_id']


def _completed_measurements(records, cycles):
    """Snímek při dokončení; při opakování pouze nové zápisy daného cyklu."""
    active = {}
    index = 0
    for start, end in cycles:
        written = {}
        while index < len(records) and records[index]['history_date'] <= end:
            row = records[index]
            index += 1
            previous = active.get(row['id'])
            if row['history_type'] == '-':
                active.pop(row['id'], None)
                continue
            active[row['id']] = row
            if (start is None or row['history_date'] >= start) and _is_measurement_write(row, previous):
                written.setdefault(row['id'], _measurement_author(row))
        groups = defaultdict(list)
        for pk, author in written.items():
            if pk in active and active[pk]['typ_zkousky'] not in FOLLOWUP_TESTS:
                groups[active[pk]['typ_zkousky']].append(author)
        yield from groups.items()


def _followup_measurements(records, cycles):
    # První provedení navazující fáze nečeká na dokončení nebo vyřešení neshody.
    # Další započtení stejné fáze umožní až další uznaný výrobní cyklus.
    boundaries = [start for start, end in cycles[1:]]
    previous = {}
    written = {}
    for row in records:
        old = previous.get(row['id'])
        if row['history_type'] == '-':
            previous.pop(row['id'], None)
            continue
        previous[row['id']] = row
        if row['typ_zkousky'] not in FOLLOWUP_TESTS or not _is_measurement_write(row, old):
            continue
        cycle = bisect_right(boundaries, row['history_date'])
        if cycle == 0 and row['history_type'] != '+':
            continue
        written.setdefault((cycle, row['id']), (row['typ_zkousky'], _measurement_author(row)))
    groups = defaultdict(list)
    for (cycle, pk), (kind, author) in written.items():
        groups[cycle, kind].append(author)
    for (cycle, kind), authors in groups.items():
        yield kind, authors


def _add_duration(totals, kind, authors, customer, start_dt, end_dt, report_timezone):
    field = TEST_DURATION_FIELDS.get(kind)
    duration = getattr(customer, field, None) if field else None
    seconds = int(duration.total_seconds()) if duration else 0
    counts = Counter((timezone.localdate(instant, report_timezone), user_id) for instant, user_id in authors)
    if kind in PER_VALUE_TESTS:
        shares = {key: seconds * count for key, count in counts.items()}
    else:
        # Jedna sazba za celý vzorek, rozdělená mezi měřiče/dny podle počtu hodnot.
        # Rozdělení celých sekund zachovává celkovou zákaznickou dobu zkoušky.
        total = sum(counts.values())
        shares = {key: seconds * count // total for key, count in counts.items()}
        remainders = sorted(counts, key=lambda key: -(seconds * counts[key] % total))
        for key in remainders[:seconds - sum(shares.values())]:
            shares[key] += 1
    for (day, user_id), share in shares.items():
        if start_dt.date() <= day < end_dt.date():
            totals[day, user_id] += share


def build_kontrolori_casy(*, completions, start_dt, end_dt, report_timezone):
    """Vrátí sekundy podle dne měření a měřiče; počet dotazů nezávisí na počtu beden."""
    crate_ids = set(completions.filter(
        history_date__gte=start_dt, history_date__lt=end_dt,
    ).values_list('id', flat=True))
    followup_controls = MereniBedny.history.filter(
        typ_zkousky__in=FOLLOWUP_TESTS,
        history_date__gte=start_dt, history_date__lt=end_dt,
    ).exclude(history_type='-').values('kontrola_id')
    crate_ids.update(KontrolaBedny.history.filter(
        id__in=followup_controls,
    ).values_list('bedna_id', flat=True))
    crate_ids.update(KontrolaBedny.objects.filter(
        pk__in=followup_controls,
    ).values_list('bedna_id', flat=True))
    if not crate_ids:
        return {}

    crates = Bedna.objects.filter(pk__in=crate_ids).select_related('zakazka__kamion_prijem__zakaznik').in_bulk()
    controls = dict(KontrolaBedny.history.filter(
        bedna_id__in=crate_ids,
    ).order_by().values_list('id', 'bedna_id').distinct())
    controls.update(KontrolaBedny.objects.filter(bedna_id__in=crate_ids).values_list('id', 'bedna_id'))
    completion_ids = set(completions.filter(
        id__in=crate_ids, history_date__lt=end_dt,
    ).values_list('history_id', flat=True))
    states = defaultdict(list)
    for row in Bedna.history.filter(id__in=crate_ids, history_date__lt=end_dt).order_by(
        'history_date', 'history_id',
    ).values('id', 'history_id', 'history_date', 'history_type', 'stav_bedny'):
        states[row['id']].append(row)
    measurements = defaultdict(list)
    for row in MereniBedny.history.filter(kontrola_id__in=controls, history_date__lt=end_dt).order_by(
        'history_date', 'history_id',
    ).values('id', 'kontrola_id', 'typ_zkousky', 'hodnota', 'zmeril_id', 'zmereno_at',
             'history_date', 'history_type', 'history_user_id'):
        measurements[controls[row['kontrola_id']]].append(row)

    totals = defaultdict(int)
    for crate_id, crate in crates.items():
        cycles = _completion_cycles(states[crate_id], completion_ids)
        records = measurements[crate_id]
        customer = crate.zakazka.kamion_prijem.zakaznik
        for kind, authors in _completed_measurements(records, cycles):
            _add_duration(totals, kind, authors, customer, start_dt, end_dt, report_timezone)
        for kind, authors in _followup_measurements(records, cycles):
            _add_duration(totals, kind, authors, customer, start_dt, end_dt, report_timezone)
    return dict(totals)
