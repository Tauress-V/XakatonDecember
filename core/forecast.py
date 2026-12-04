from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from fractions import Fraction
from statistics import mean

import pandas as pd
from sqlalchemy.orm import Session

from core._observations import ObservationDates, observation_dates
from core.database import repository as repo
from core.database.models import Receipt, Venue
from core.traffic import bucket_start, interval_delta

LOAD_THRESHOLDS = (
    (0.50, "низкая"), (0.75, "средняя"), (1.00, "высокая"),
)
MICROSECOND = timedelta(microseconds=1)
HOUR_MICROSECONDS = timedelta(hours=1) // MICROSECOND
ReceiptTimes = dict[int, dict[date, list[time]]]


class ForecastError(ValueError):
    """Недостаточно данных или настроек для прогноза заведения."""


@dataclass(frozen=True, slots=True)
class LoadForecast:
    venue_id: int
    venue_name: str
    forecast_date: date
    start_time: time
    end_time: time
    historical_days_count: int
    expected_receipts: float
    capacity_per_hour: int
    interval_capacity: float
    load_ratio: float
    load_status: str
    free_capacity: float
    overload: float
    hours_status: str


@dataclass(frozen=True, slots=True)
class ForecastComparison:
    forecasts: list[LoadForecast]
    errors: dict[int, str]


@dataclass(frozen=True, slots=True)
class BacktestResult:
    daily: pd.DataFrame
    mae: pd.DataFrame


def _validate_times(start: time, end: time) -> None:
    if start.tzinfo is not None or end.tzinfo is not None:
        raise ValueError("Укажите местное время без часового пояса")
    if end <= start:
        raise ValueError("Конец интервала должен быть позже начала в пределах одной даты")


def _receipt_times(receipts: Iterable[Receipt]) -> ReceiptTimes:
    times: ReceiptTimes = defaultdict(lambda: defaultdict(list))
    for receipt in receipts:
        times[receipt.venue_id][receipt.datetime.date()].append(receipt.datetime.time())
    for days in times.values():
        for daily_times in days.values():
            daily_times.sort()
    return times


def _count(stamps: list[time], start: time, end: time | None) -> int:
    upper = len(stamps) if end is None else bisect_left(stamps, end)
    return upper - bisect_left(stamps, start)


def venue_availability(venue: Venue, start: time, end: time, *, ends_at_midnight: bool = False) -> str:
    """Return confirmed or unknown for an available interval, otherwise raise ForecastError."""
    opening, closing = venue.opening_time, venue.closing_time
    if not venue.is_active:
        raise ForecastError(f"{venue.name} (ID {venue.id}): заведение неактивно")
    if opening is not None and closing is not None:
        if opening == closing:
            raise ForecastError(f"{venue.name} (ID {venue.id}): требуется уточнить часы работы")
        if ends_at_midnight:
            available = closing < opening <= start
        else:
            available = (
                opening <= start and end <= closing
                if opening < closing else opening <= start or end <= closing
            )
        status = "confirmed"
    else:
        available = (opening is None or opening <= start) and (
            closing is None or (closing == time.min if ends_at_midnight else end <= closing)
        )
        status = "unknown"
    if not available:
        raise ForecastError(f"{venue.name} (ID {venue.id}): интервал выходит за часы работы")
    return status


def _forecast_windows(
    session: Session, venue_ids: Iterable[int] | None, forecast_date: date,
    windows: list[tuple[time, time]], observed_dates: ObservationDates | None,
    *, allow_partial_hours: bool = False, history_days: int | None = None,
    max_weekday_samples: int | None = None, ends_at_midnight: bool = False,
) -> ForecastComparison:
    ids = None if venue_ids is None else list(dict.fromkeys(int(venue_id) for venue_id in venue_ids))
    venues = repo.get_venues(session, ids)
    found = {venue.id for venue in venues}
    errors = {venue_id: f"Заведение ID {venue_id} не найдено" for venue_id in (ids or []) if venue_id not in found}
    if history_days is not None and history_days <= 0:
        raise ValueError("Глубина истории должна быть положительной")
    if max_weekday_samples is not None and max_weekday_samples <= 0:
        raise ValueError("Число исторических наблюдений должно быть положительным")
    first_day = forecast_date - timedelta(days=history_days) if history_days is not None else date.min
    receipts = repo.get_receipts(
        session, venue_ids=found, start=datetime.combine(first_day, time.min),
        end=datetime.combine(forecast_date, time.min),
    )
    dates = observation_dates(session, found, receipts, observed_dates)
    times = _receipt_times(receipts)
    results = []
    for venue in venues:
        try:
            if allow_partial_hours:
                available_windows = []
                availability_error = None
                for start, end in windows:
                    try:
                        hours = venue_availability(venue, start, end)
                    except ForecastError as exc:
                        availability_error = exc
                    else:
                        available_windows.append((start, end, hours))
                if not available_windows and availability_error is not None:
                    raise availability_error
            else:
                hours = venue_availability(venue, windows[0][0], windows[-1][1], ends_at_midnight=ends_at_midnight)
                available_windows = [(start, end, hours) for start, end in windows]
            capacity = venue.capacity_per_hour
            if capacity is None or capacity <= 0:
                raise ForecastError(
                    f"{venue.name} (ID {venue.id}): укажите положительную пропускную "
                    "способность в настройках заведения"
                )
            comparable_days = (
                day for day in dates[venue.id]
                if first_day <= day < forecast_date and day.weekday() == forecast_date.weekday()
            )
            days = sorted(comparable_days, reverse=True)[:max_weekday_samples]
            if not days:
                raise ForecastError(
                    f"{venue.name} (ID {venue.id}): недостаточно исторических наблюдений для этого дня недели"
                )
        except ForecastError as exc:
            errors[venue.id] = str(exc)
            continue

        stamps = times.get(venue.id, {})
        for start, end, hours in available_windows:
            total = sum(_count(stamps.get(day, []), start, None if ends_at_midnight else end) for day in days)
            expected = Fraction(total, len(days))
            duration = (datetime.combine(forecast_date, end) - datetime.combine(forecast_date, start))
            if ends_at_midnight:
                duration += timedelta(days=1)
            interval_capacity = capacity * Fraction(duration // MICROSECOND, HOUR_MICROSECONDS)
            ratio = expected / interval_capacity
            status = next((label for limit, label in LOAD_THRESHOLDS if ratio <= limit), "перегрузка")
            results.append(LoadForecast(
                venue.id, venue.name, forecast_date, start, end, len(days), float(expected),
                capacity, float(interval_capacity), float(ratio), status,
                float(max(0, interval_capacity - expected)), float(max(0, expected - interval_capacity)), hours,
            ))
    return ForecastComparison(sorted(results, key=lambda row: (row.start_time, row.load_ratio, row.venue_id)), errors)


def compare_load(
    session: Session, forecast_date: date, start_time: time, end_time: time, *,
    venue_ids: Iterable[int] | None = None, observed_dates: ObservationDates | None = None,
    history_days: int | None = None, max_weekday_samples: int | None = None, ends_at_midnight: bool = False,
) -> ForecastComparison:
    if ends_at_midnight:
        if start_time.tzinfo is not None or end_time != time.min or end_time.tzinfo is not None:
            raise ValueError("Укажите местное время и полночь как конец интервала")
    else:
        _validate_times(start_time, end_time)
    return _forecast_windows(
        session, venue_ids, forecast_date, [(start_time, end_time)], observed_dates,
        history_days=history_days, max_weekday_samples=max_weekday_samples, ends_at_midnight=ends_at_midnight,
    )


def forecast_load(
    session: Session, venue_id: int, forecast_date: date, start_time: time, end_time: time, *,
    observed_dates: ObservationDates | None = None,
) -> LoadForecast:
    result = compare_load(
        session, forecast_date, start_time, end_time, venue_ids=[venue_id], observed_dates=observed_dates,
    )
    if result.errors:
        raise ForecastError(result.errors[venue_id])
    return result.forecasts[0]


def forecast_series(
    session: Session, forecast_date: date, start_time: time, end_time: time, *,
    venue_ids: Iterable[int] | None = None, interval_minutes: int = 15,
    observed_dates: ObservationDates | None = None,
    allow_partial_hours: bool = False, history_days: int | None = None, align_to_clock: bool = False,
) -> ForecastComparison:
    _validate_times(start_time, end_time)
    step = interval_delta(interval_minutes)
    tick, stop = datetime.combine(forecast_date, start_time), datetime.combine(forecast_date, end_time)
    windows = []
    while tick < stop:
        boundary = bucket_start(tick, interval_minutes) if align_to_clock else tick
        next_tick = min(stop, boundary + step)
        windows.append((tick.time(), next_tick.time()))
        tick = next_tick
    return _forecast_windows(
        session, venue_ids, forecast_date, windows, observed_dates,
        allow_partial_hours=allow_partial_hours, history_days=history_days,
    )


def backtest_forecast(
    session: Session, *, venue_ids: Iterable[int] | None = None,
    train_start: date = date(2026, 11, 9), train_end: date = date(2026, 11, 21),
    test_start: date = date(2026, 11, 23), test_end: date = date(2026, 11, 28),
    start_time: time | None = None, end_time: time | None = None,
    observed_dates: ObservationDates | None = None,
) -> BacktestResult:
    if not train_start < train_end <= test_start < test_end:
        raise ValueError("Обучающий период должен завершаться до проверочного периода")
    if (start_time is None) != (end_time is None):
        raise ValueError("Для проверки укажите обе границы времени или оставьте целые сутки")
    if start_time is not None and end_time is not None:
        _validate_times(start_time, end_time)
    lower = start_time if start_time is not None else time.min
    venues = repo.get_venues(session, venue_ids)
    ids = [venue.id for venue in venues]
    receipts = repo.get_receipts(
        session, venue_ids=ids, start=datetime.combine(train_start, time.min),
        end=datetime.combine(test_end, time.min),
    )
    dates = observation_dates(session, ids, receipts, observed_dates)
    times = _receipt_times(receipts)
    daily, summary = [], []
    for venue in venues:
        stamps = times.get(venue.id, {})
        training: dict[int, list[int]] = defaultdict(list)
        for day in dates[venue.id]:
            if train_start <= day < train_end:
                training[day.weekday()].append(_count(stamps.get(day, []), lower, end_time))
        errors = []
        tested = 0
        for offset in range((test_end - test_start).days):
            day = test_start + timedelta(days=offset)
            if day not in dates[venue.id]:
                continue
            tested += 1
            actual = _count(stamps.get(day, []), lower, end_time)
            history = training[day.weekday()]
            expected = mean(history) if history else None
            error = abs(actual - expected) if expected is not None else None
            if error is not None:
                errors.append(error)
            daily.append((venue.id, venue.name, day, lower, end_time, len(history), actual, expected, error))
        summary.append((venue.id, venue.name, tested, len(errors), mean(errors) if errors else None))
    return BacktestResult(
        pd.DataFrame(daily, columns=[
            "venue_id", "venue_name", "date", "start_time", "end_time", "historical_days_count",
            "actual_receipts", "expected_receipts", "absolute_error",
        ]),
        pd.DataFrame(summary, columns=["venue_id", "venue_name", "observed_days", "scored_days", "mae"]),
    )
