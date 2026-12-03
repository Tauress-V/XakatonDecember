from collections.abc import Collection, Iterable, Mapping
from datetime import date, datetime

from sqlalchemy.orm import Session

from core.config import DEMO_OBSERVATION_DATES, DEMO_SALES_HASHES
from core.database import repository as repo
from core.database.models import Receipt

ObservationDates = Mapping[int, Collection[date]]


def validate_period(start: datetime | None, end: datetime | None) -> None:
    if any(value is not None and value.tzinfo is not None for value in (start, end)):
        raise ValueError("Укажите местное время без часового пояса")
    if start is not None and end is not None and end <= start:
        raise ValueError("Конец периода должен быть позже начала")


def observation_dates(
    session: Session, venue_ids: Iterable[int], receipts: Iterable[Receipt],
    explicit_dates: ObservationDates | None,
) -> dict[int, set[date]]:
    days: dict[int, set[date]] = {venue_id: set() for venue_id in venue_ids}
    for receipt in receipts:
        if receipt.venue_id in days:
            days[receipt.venue_id].add(receipt.datetime.date())

    for batch in repo.get_import_batches(session, DEMO_SALES_HASHES):
        kind, _, identifiers = batch.scope.partition(":")
        if kind == DEMO_SALES_HASHES[batch.file_hash] and identifiers:
            for value in identifiers.split(","):
                venue_id = int(value)
                if venue_id in days:
                    days[venue_id].update(DEMO_OBSERVATION_DATES)

    if explicit_dates is not None:
        for venue_id in days.keys() & explicit_dates.keys():
            days[venue_id] = set(explicit_dates[venue_id])
    return days
