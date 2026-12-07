"""Denní počty dokončených kontrol a vyřešení neshod z auditní historie."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.db.models import Count, Exists, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from orders.choices import StavBednyChoice, UvolneniKontrolyChoice
from orders.models import Bedna, KontrolaBedny, MereniBedny
from orders.services.history_service import history_transitions_to_qs
from orders.services.kontrolori_casy_service import build_kontrolori_casy


DOKONCENI_KONTROLY_REASON = 'Dokončení kontroly bedny tlačítkem.'
RUCNI_ZKONTROLOVANO_REASON = 'Ruční nastavení Zkontrolováno v administraci.'
REPORT_TIMEZONE = ZoneInfo('Europe/Prague')


def _empty_counts():
    return {'completed': 0, 'resolved': 0, 'estimated_seconds': 0}


def _counted_resolutions():
    neshoda = UvolneniKontrolyChoice.NESHODA
    resolutions = history_transitions_to_qs(
        model=KontrolaBedny, field_name='uvolneni',
        target_value=(UvolneniKontrolyChoice.UVOLNENO, UvolneniKontrolyChoice.UVOLNENO_S_ODCHYLKOU),
    ).filter(previous_field_value=neshoda)
    crate_at_release = Bedna.history.filter(
        id=OuterRef('bedna_id'), history_date__lte=OuterRef('history_date'),
    ).order_by('-history_date', '-history_id')

    reason_recorded = Q()
    for field in KontrolaBedny.NESHODA_FIELDS:
        reason_recorded |= Q(**{field: True})
    # Poslední důvod v Neshodě se počítá jen od posledního rozhodnutí mimo Neshodu.
    last_reason_or_other_decision = KontrolaBedny.history.filter(id=OuterRef('id')).filter(
        Q(history_date__lt=OuterRef('history_date'))
        | Q(history_date=OuterRef('history_date'), history_id__lt=OuterRef('history_id')),
        reason_recorded | ~Q(uvolneni=neshoda),
    ).order_by('-history_date', '-history_id')

    later_measurement_record = MereniBedny.history.filter(
        id=OuterRef('id'), history_date__lte=OuterRef(OuterRef('history_date')),
    ).filter(
        Q(history_date__gt=OuterRef('history_date'))
        | Q(history_date=OuterRef('history_date'), history_id__gt=OuterRef('history_id')),
    )
    measurements_at_release = MereniBedny.history.filter(
        kontrola_id=OuterRef('id'), history_date__lte=OuterRef('history_date'),
    ).exclude(history_type='-').filter(~Exists(later_measurement_record))

    return resolutions.alias(
        atypical_at_release=Coalesce(Subquery(crate_at_release.values('atypicky_prubeh')[:1]), False),
        last_reason_or_other_status=Subquery(last_reason_or_other_decision.values('uvolneni')[:1]),
    ).filter(
        Q(atypical_at_release=False)
        | Q(last_reason_or_other_status=neshoda)
        | reason_recorded
        | Q(Exists(measurements_at_release)),
    )


def build_kontrolori_prehled(*, today=None):
    today = today or timezone.localdate(timezone=REPORT_TIMEZONE)
    start = today - timedelta(days=29)
    start_dt = datetime.combine(start, time.min, tzinfo=REPORT_TIMEZONE)
    end_dt = datetime.combine(today + timedelta(days=1), time.min, tzinfo=REPORT_TIMEZONE)

    completions = history_transitions_to_qs(
        model=Bedna, field_name='stav_bedny', target_value=StavBednyChoice.ZKONTROLOVANO,
    ).filter(previous_field_value=StavBednyChoice.ZAKALENO)
    # Starší historie nerozlišuje tlačítko a ruční přechod v administraci.
    completions = completions.filter(
        Q(history_change_reason=DOKONCENI_KONTROLY_REASON)
        | Q(history_change_reason__isnull=True)
        | Q(history_change_reason='')
    )
    resolutions = _counted_resolutions()

    daily_counts = {}
    totals = {}
    for field, events in (('completed', completions), ('resolved', resolutions)):
        counts = (
            events.filter(history_date__gte=start_dt, history_date__lt=end_dt)
            .order_by()
            .annotate(day=TruncDate('history_date', tzinfo=REPORT_TIMEZONE))
            .values('day', 'history_user_id')
            .annotate(count=Count('history_id'))
        )
        for row in counts:
            user_id = row['history_user_id']
            daily_counts.setdefault((row['day'], user_id), _empty_counts())[field] += row['count']
            totals.setdefault(user_id, _empty_counts())[field] += row['count']

    estimated = build_kontrolori_casy(
        completions=completions, start_dt=start_dt, end_dt=end_dt, report_timezone=REPORT_TIMEZONE,
    )
    user_ids = set(totals) | {user_id for day, user_id in estimated}
    users = get_user_model().objects.in_bulk(user_id for user_id in user_ids if user_id is not None)
    for (day, user_id), seconds in estimated.items():
        # Historická vazba na měřiče může přežít smazání jeho účtu.
        user_id = user_id if user_id in users else None
        daily_counts.setdefault((day, user_id), _empty_counts())['estimated_seconds'] += seconds
        totals.setdefault(user_id, _empty_counts())['estimated_seconds'] += seconds

    names = {
        user_id: (user.get_full_name().strip() or user.get_username())
        for user_id, user in users.items()
    }
    names[None] = 'Neznámý uživatel'
    # O zařazení do přehledu rozhoduje dokončení kontroly ve stejném období.
    # Neshody ani samotná měření další pracovníky do přehledu nepřidávají.
    user_ids = sorted(
        (user_id for user_id, counts in totals.items() if counts['completed'] > 0),
        key=lambda user_id: (user_id is None, names[user_id].casefold(), user_id or 0),
    )
    summary = [{'user_id': user_id, 'name': names[user_id], **totals[user_id]} for user_id in user_ids]
    days = []
    for offset in range(30):
        day = today - timedelta(days=offset)
        rows = [
            {'user_id': user_id, 'name': names[user_id],
             **daily_counts.get((day, user_id), _empty_counts())}
            for user_id in user_ids
        ]
        days.append({
            'date': day, 'rows': rows,
            'completed': sum(row['completed'] for row in rows),
            'resolved': sum(row['resolved'] for row in rows),
            'estimated_seconds': sum(row['estimated_seconds'] for row in rows),
        })
    return {
        'start_date': start, 'end_date': today, 'summary': summary, 'days': days,
        'completed': sum(row['completed'] for row in summary),
        'resolved': sum(row['resolved'] for row in summary),
        'estimated_seconds': sum(row['estimated_seconds'] for row in summary),
    }
