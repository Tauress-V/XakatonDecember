from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from math import ceil, floor
from random import Random, choices
from uuid import UUID

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from core import forecast
from core.database import repository as repo
from core.database.models import Campus, IssuedRecommendation, LunchRecommendation, RecommendationSettings
from core.traffic import bucket_start

INTERVAL_MINUTES = 15
FORECAST_WEEKDAY_SAMPLES = 3
DEFAULT_RESERVE = Decimal("0.10")
DEFAULT_HOURLY_LIMIT = 20


@dataclass(frozen=True, slots=True)
class VenueQuota:
    venue_id: int
    name: str
    forecast: forecast.LoadForecast | None
    paused: bool
    initial: int | None
    issued: int
    remaining: int | None
    potential_load: float | None
    error: str | None


@dataclass(frozen=True, slots=True)
class CampusQuota:
    venues: dict[int, VenueQuota]
    safety_reserve: Decimal
    total_excess: float
    interval_limit: int
    interval_issued: int
    hourly_limit: int
    hourly_issued: int

    @property
    def available(self) -> int:
        return max(0, min(
            self.interval_limit - self.interval_issued,
            self.hourly_limit - self.hourly_issued,
        ))


def initial_quota(capacity: float, expected: float, safety_reserve: Decimal = DEFAULT_RESERVE) -> int:
    safe_capacity = Decimal(str(capacity)) * (1 - safety_reserve)
    return max(0, floor(safe_capacity - Decimal(str(expected))))


def get_settings(session: Session, campus_id: int) -> tuple[Decimal, int]:
    settings = session.get(RecommendationSettings, campus_id)
    return (settings.safety_reserve, settings.hourly_limit) if settings else (DEFAULT_RESERVE, DEFAULT_HOURLY_LIMIT)


def save_settings(session: Session, campus_id: int, reserve: Decimal, hourly_limit: int) -> None:
    if session.get(Campus, campus_id) is None or not 0 <= reserve <= 1 or hourly_limit < 0:
        raise ValueError("Проверьте кампус, страховой резерв и часовой потолок.")
    session.merge(RecommendationSettings(campus_id=campus_id, safety_reserve=reserve, hourly_limit=hourly_limit))


def _slot_end(slot: datetime) -> datetime:
    if slot.tzinfo is not None or slot != bucket_start(slot, INTERVAL_MINUTES):
        raise ValueError("Укажите начало стандартного 15-минутного интервала по местному времени.")
    return slot + timedelta(minutes=INTERVAL_MINUTES)


def forecast_slot(session: Session, slot: datetime, *, venue_ids: Iterable[int]) -> forecast.ForecastComparison:
    end = _slot_end(slot)
    return forecast.compare_load(
        session, slot.date(), slot.time(), end.time(), venue_ids=venue_ids,
        max_weekday_samples=FORECAST_WEEKDAY_SAMPLES, ends_at_midnight=end.date() != slot.date(),
    )


def _campus_issued(session: Session, campus_id: int, venue_ids: list[int], start: datetime, stop: datetime) -> int:
    issued = session.scalar(select(func.count()).select_from(IssuedRecommendation).where(
        IssuedRecommendation.campus_id == campus_id,
        IssuedRecommendation.slot >= start, IssuedRecommendation.slot < stop,
    ))
    # Prototype rows have no campus ID. Count them wherever the venue is linked.
    legacy = session.scalar(select(func.count()).select_from(LunchRecommendation).where(
        LunchRecommendation.venue_id.in_(venue_ids),
        LunchRecommendation.slot >= start, LunchRecommendation.slot < stop,
    ))
    return issued + legacy


def campus_quota(session: Session, campus_id: int, slot: datetime) -> CampusQuota:
    end = _slot_end(slot)
    venues = repo.get_campus_venues(session, campus_id)
    ids = [venue.id for venue in venues]
    comparison = forecast_slot(session, slot, venue_ids=ids)
    forecasts = {row.venue_id: row for row in comparison.forecasts}
    reserve, hourly_limit = get_settings(session, campus_id)
    issued = {}
    for model in (IssuedRecommendation, LunchRecommendation):
        for venue_id, count in session.execute(
            select(model.venue_id, func.count()).where(model.slot == slot, model.venue_id.in_(ids))
            .group_by(model.venue_id)
        ):
            issued[venue_id] = issued.get(venue_id, 0) + count

    quotas = {}
    excess = 0.0
    for venue in venues:
        prediction = forecasts.get(venue.id)
        known = prediction is not None and prediction.hours_status == "confirmed"
        count = issued.get(venue.id, 0)
        initial = initial_quota(prediction.interval_capacity, prediction.expected_receipts, reserve) if known else None
        remaining = None
        potential = None
        if known:
            remaining = max(0, initial - count)
            potential = (prediction.expected_receipts + count) / prediction.interval_capacity
            excess += prediction.overload
        error = comparison.errors.get(venue.id)
        if prediction is not None and not known:
            error = "Часы работы не подтверждены."
        quotas[venue.id] = VenueQuota(
            venue.id, venue.name, prediction, venue.recommendations_paused, initial, count, remaining, potential, error,
        )
    interval_issued = _campus_issued(session, campus_id, ids, slot, end)
    available_reserve = sum(row.remaining or 0 for row in quotas.values() if not row.paused)
    interval_limit = min(ceil(excess), interval_issued + available_reserve)
    hour = slot.replace(minute=0)
    return CampusQuota(
        quotas, reserve, excess, interval_limit, interval_issued,
        hourly_limit, _campus_issued(session, campus_id, ids, hour, hour + timedelta(hours=1)),
    )


def get_assignment(session: Session, campus_id: int, slot: datetime, visitor_id: str) -> int | None:
    record = session.get(IssuedRecommendation, (UUID(visitor_id).hex, campus_id, slot))
    return record.venue_id if record is not None else None


def issue_recommendation(
    engine: Engine, *, campus_id: int, slot: datetime, visitor_id: str,
    eligible_venue_ids: Collection[int] | None = None, rng: Random | None = None,
) -> int | None:
    _slot_end(slot)
    visitor_id = UUID(visitor_id).hex
    with Session(engine) as session, session.begin():
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        existing = get_assignment(session, campus_id, slot, visitor_id)
        if existing is not None:
            return existing
        quota = campus_quota(session, campus_id, slot)
        if quota.available == 0:
            return None
        eligible = [
            row for row in quota.venues.values() if row.remaining and not row.paused
            and (eligible_venue_ids is None or row.venue_id in eligible_venue_ids)
        ]
        if not eligible:
            return None
        pick = choices if rng is None else rng.choices
        selected, = pick(eligible, weights=[row.remaining for row in eligible])
        # The write lock still covers the quota read, draw and insert.
        session.add(IssuedRecommendation(
            visitor_id=visitor_id, campus_id=campus_id, slot=slot, venue_id=selected.venue_id,
            created_at=datetime.now(UTC).replace(tzinfo=None),
        ))
        return selected.venue_id
