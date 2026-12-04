from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import pandas as pd
from sqlalchemy.orm import Session

from core._observations import ObservationDates, observation_dates, validate_period
from core.database import repository as repo

INTERVALS = (5, 10, 15, 30, 60)
TRAFFIC_COLUMNS = ("venue_id", "venue_name", "interval_start", "interval_end", "receipt_count")
HEATMAP_COLUMNS = (
    "venue_id", "venue_name", "weekday", "interval_start_time", "mean_receipt_count", "observed_days",
)
CAUSALITY_NOTE = (
    "Корреляция и временной лаг сами по себе не доказывают переход покупателей между заведениями."
)


@dataclass(frozen=True, slots=True)
class PeakInterval:
    venue_id: int
    venue_name: str
    interval_start: datetime | time
    interval_end: datetime | time
    receipt_count: int | float
    aggregation: str
    observed_days: int = 1


@dataclass(frozen=True, slots=True)
class TrafficLag:
    source_venue_id: int
    target_venue_id: int
    correlations: pd.DataFrame
    best_positive_lag_minutes: int | None
    max_positive_correlation: float | None
    source_peak: PeakInterval | None
    target_peak: PeakInterval | None
    peak_difference_minutes: float | None


def interval_delta(minutes: int) -> timedelta:
    if not isinstance(minutes, int) or minutes not in INTERVALS:
        raise ValueError(f"Допустимые интервалы в минутах: {', '.join(map(str, INTERVALS))}")
    return timedelta(minutes=minutes)


def bucket_start(stamp: datetime, minutes: int) -> datetime:
    midnight = datetime.combine(stamp.date(), time.min)
    return midnight + timedelta(minutes=((stamp.hour * 60 + stamp.minute) // minutes) * minutes)


def traffic_series(
    session: Session, *, venue_ids: Iterable[int] | None = None,
    start: datetime | None = None, end: datetime | None = None, interval_minutes: int = 15,
    observed_dates: ObservationDates | None = None, time_range: tuple[time, time] | None = None,
) -> pd.DataFrame:
    validate_period(start, end)
    step = interval_delta(interval_minutes)
    if time_range is not None and time_range[0] >= time_range[1]:
        raise ValueError("Конец ежедневного интервала должен быть позже начала")
    venues = repo.get_venues(session, venue_ids)
    ids = [venue.id for venue in venues]
    # Infer coverage from the whole calendar day, even for subday filters.
    coverage_start = datetime.combine(start.date(), time.min) if start is not None else None
    coverage_end = None
    if end is not None:
        coverage_end = datetime.combine(end.date(), time.min)
        if end > coverage_end:
            coverage_end += timedelta(days=1)
    receipts = repo.get_receipts(session, venue_ids=ids, start=coverage_start, end=coverage_end)
    dates = observation_dates(session, ids, receipts, observed_dates)
    counts = Counter(
        (receipt.venue_id, bucket_start(receipt.datetime, interval_minutes))
        for receipt in receipts
        if (start is None or receipt.datetime >= start) and (end is None or receipt.datetime < end)
        and (time_range is None or time_range[0] <= receipt.datetime.time() < time_range[1])
    )
    records = []
    for venue in venues:
        for day in sorted(dates[venue.id]):
            midnight = datetime.combine(day, time.min)
            lower = max(midnight, start) if start is not None else midnight
            upper = min(midnight + timedelta(days=1), end) if end is not None else midnight + timedelta(days=1)
            if time_range is not None:
                lower = max(lower, datetime.combine(day, time_range[0]))
                upper = min(upper, datetime.combine(day, time_range[1]))
            if lower >= upper:
                continue
            tick = bucket_start(lower, interval_minutes)
            while tick < upper:
                records.append((
                    venue.id, venue.name, max(tick, lower), min(tick + step, upper),
                    counts[venue.id, tick],
                ))
                tick += step
    frame = pd.DataFrame(records, columns=TRAFFIC_COLUMNS)
    return frame.astype({"interval_start": "datetime64[ns]", "interval_end": "datetime64[ns]"})


def _full_bins(series: pd.DataFrame, minutes: int) -> pd.DataFrame:
    return series.loc[series.interval_end - series.interval_start == interval_delta(minutes)]


def _profile(series: pd.DataFrame, *, by_weekday: bool) -> pd.DataFrame:
    if series.empty:
        return pd.DataFrame(columns=HEATMAP_COLUMNS if by_weekday else [
            col for col in HEATMAP_COLUMNS if col != "weekday"
        ])
    keys = ["venue_id", "venue_name"]
    series = series.assign(interval_start_time=series.interval_start.dt.time)
    if by_weekday:
        series = series.assign(weekday=series.interval_start.dt.day_of_week)
        keys.append("weekday")
    keys.append("interval_start_time")
    return series.groupby(keys, as_index=False).agg(
        mean_receipt_count=("receipt_count", "mean"), observed_days=("receipt_count", "size"),
    )


def traffic_heatmap(
    session: Session, *, venue_ids: Iterable[int] | None = None,
    start: datetime | None = None, end: datetime | None = None, interval_minutes: int = 15,
    observed_dates: ObservationDates | None = None, time_range: tuple[time, time] | None = None,
) -> pd.DataFrame:
    series = traffic_series(
        session, venue_ids=venue_ids, start=start, end=end, interval_minutes=interval_minutes,
        observed_dates=observed_dates, time_range=time_range,
    )
    return _profile(_full_bins(series, interval_minutes), by_weekday=True)


def _profile_peak(group: pd.DataFrame, minutes: int, aggregation: str) -> PeakInterval:
    row = group.sort_values(["mean_receipt_count", "interval_start_time"], ascending=[False, True]).iloc[0]
    start = row.interval_start_time
    end = (datetime.combine(date.min, start) + interval_delta(minutes)).time()
    return PeakInterval(
        int(row.venue_id), row.venue_name, start, end, float(row.mean_receipt_count),
        aggregation, int(row.observed_days),
    )


def find_peak_intervals(
    session: Session, *, venue_ids: Iterable[int] | None = None,
    start: datetime | None = None, end: datetime | None = None, interval_minutes: int = 15,
    weekday: int | None = None, day: date | None = None, observed_dates: ObservationDates | None = None,
    time_range: tuple[time, time] | None = None,
) -> list[PeakInterval]:
    validate_period(start, end)
    if weekday is not None and (weekday not in range(7) or day is not None):
        raise ValueError("Выберите одну дату или день недели от 0 до 6")
    if day is not None:
        midnight = datetime.combine(day, time.min)
        start = max(start, midnight) if start is not None else midnight
        next_day = midnight + timedelta(days=1)
        end = min(end, next_day) if end is not None else next_day
        if end <= start:
            return []
    series = traffic_series(
        session, venue_ids=venue_ids, start=start, end=end, interval_minutes=interval_minutes,
        observed_dates=observed_dates, time_range=time_range,
    )
    if weekday is not None:
        heatmap = _profile(_full_bins(series, interval_minutes), by_weekday=True)
        selected = heatmap.loc[heatmap.weekday == weekday]
        return [
            _profile_peak(group, interval_minutes, "weekday_mean")
            for _, group in selected.groupby("venue_id")
        ]
    ranked = series.sort_values(["receipt_count", "interval_start"], ascending=[False, True])
    return [
        PeakInterval(row.venue_id, row.venue_name, row.interval_start.to_pydatetime(),
                     row.interval_end.to_pydatetime(), row.receipt_count, "interval_count")
        for row in ranked.drop_duplicates("venue_id").itertuples(index=False)
    ]


def interval_pairs(source: pd.Series, target: pd.Series, lag_minutes: int) -> pd.DataFrame:
    """Pair source at t with target at t + lag within a single local date."""
    shifted_index = target.index - pd.Timedelta(minutes=lag_minutes)
    same_day = shifted_index.normalize() == target.index.normalize()
    shifted = pd.Series(target.to_numpy()[same_day], index=shifted_index[same_day], name="target")
    return source.rename("source").to_frame().join(shifted, how="inner")


def pearson(pairs: pd.DataFrame) -> float | None:
    if len(pairs) < 3 or any(pairs[column].nunique() < 2 for column in ("source", "target")):
        return None
    return float(pairs.source.astype(float).corr(pairs.target.astype(float)))


def _lag_result(
    series: pd.DataFrame, source_id: int, target_id: int, interval_minutes: int, max_lag_minutes: int,
) -> TrafficLag:
    full = _full_bins(series, interval_minutes)
    source = full.loc[full.venue_id == source_id].set_index("interval_start")
    target = full.loc[full.venue_id == target_id].set_index("interval_start")
    scores = []
    for lag in range(0, max_lag_minutes + 1, interval_minutes):
        pairs = interval_pairs(source.receipt_count, target.receipt_count, lag)
        scores.append((lag, pearson(pairs), len(pairs)))
    table = pd.DataFrame(scores, columns=["lag_minutes", "correlation", "observations"])
    positive = [(lag, value) for lag, value, _ in scores if value is not None and value > 0]
    best = max(positive, key=lambda result: (round(result[1], 12), -result[0]), default=None)

    common = source.index.intersection(target.index)
    peaks = []
    for values in (source, target):
        profile = _profile(values.loc[common].reset_index(), by_weekday=False)
        peak = _profile_peak(profile, interval_minutes, "mean_common_dates") if len(profile) else None
        peaks.append(peak if peak and peak.receipt_count > 0 else None)
    source_peak, target_peak = peaks
    difference = None
    if source_peak is not None and target_peak is not None:
        difference = (
            datetime.combine(date.min, target_peak.interval_start)
            - datetime.combine(date.min, source_peak.interval_start)
        ).total_seconds() / 60
    return TrafficLag(
        source_id, target_id, table, best[0] if best and best[0] else None,
        max((value for _, value in positive), default=None), source_peak, target_peak, difference,
    )


def analyze_traffic_lag(
    session: Session, source_venue_id: int, target_venue_id: int, *,
    start: datetime | None = None, end: datetime | None = None, interval_minutes: int = 15,
    max_lag_minutes: int = 60, observed_dates: ObservationDates | None = None,
    time_range: tuple[time, time] | None = None,
) -> TrafficLag:
    if source_venue_id == target_venue_id:
        raise ValueError("Выберите два разных заведения")
    if not isinstance(max_lag_minutes, int) or max_lag_minutes < 0:
        raise ValueError("Максимальное смещение должно быть целым неотрицательным числом")
    if len(repo.get_venues(session, [source_venue_id, target_venue_id])) != 2:
        raise ValueError("Одно из сравниваемых заведений не найдено")
    series = traffic_series(
        session, venue_ids=[source_venue_id, target_venue_id], start=start, end=end,
        interval_minutes=interval_minutes, observed_dates=observed_dates, time_range=time_range,
    )
    return _lag_result(series, source_venue_id, target_venue_id, interval_minutes, max_lag_minutes)
