from datetime import date, datetime, time, timedelta

import pandas as pd
import pytest
from sqlalchemy.orm import Session

from core.database.repository import add_venue, get_venues
from core.traffic import analyze_traffic_lag, find_peak_intervals, traffic_heatmap, traffic_series


def test_coverage_and_half_open_series(session, add_receipts):
    venue = add_venue(session, name="Новая точка", venue_type="cafe")
    november_9, november_16 = date(2026, 11, 9), date(2026, 11, 16)
    add_receipts(venue.id, datetime.combine(november_9, time(12, 15)), 3)
    add_receipts(venue.id, datetime.combine(november_9, time(12, 30)), 1)
    # Explicit coverage includes one Monday without sales.
    options = dict(venue_ids=[venue.id], observed_dates={venue.id: [november_9, november_16]})
    series = traffic_series(
        session, **options, start=datetime(2026, 11, 9, 12, 4), end=datetime(2026, 11, 9, 12, 30),
    )
    assert series.receipt_count.tolist() == [0, 3]
    assert series.interval_start.iloc[0] == datetime(2026, 11, 9, 12, 4)
    assert series.interval_end.iloc[-1] == datetime(2026, 11, 9, 12, 30)

    inferred = traffic_series(session, venue_ids=[venue.id])
    assert set(inferred.interval_start.dt.date) == {november_9}
    assert len(inferred) == 96
    cropped = traffic_series(session, venue_ids=[venue.id], end=datetime(2026, 11, 9, 12))
    assert len(cropped) == 48 and cropped.receipt_count.sum() == 0
    heat = traffic_heatmap(session, **options)
    slot = heat.loc[heat.interval_start_time == time(12, 15)].iloc[0]
    assert (slot.weekday, slot.observed_days, slot.mean_receipt_count) == (0, 2, 1.5)
    peak, = find_peak_intervals(session, **options, weekday=0)
    assert (peak.interval_start, peak.interval_end, peak.receipt_count, peak.aggregation) == (
        time(12, 15), time(12, 30), 1.5, "weekday_mean",
    )
    peak, = find_peak_intervals(session, **options, day=november_9)
    assert peak.receipt_count == 3
    assert find_peak_intervals(session, **options, day=date(2026, 11, 10)) == []


def test_lag_recovers_shift_and_never_crosses_midnight(session, add_receipts):
    source = add_venue(session, name="Первое", venue_type="cafeteria")
    target = add_venue(session, name="Второе", venue_type="cafe")
    days = [date(2026, 11, 9), date(2026, 11, 10)]
    for day in days:
        baseline = datetime.combine(day, time(12))
        for index, count in enumerate([1, 4, 2, 0, 6, 1, 3]):
            add_receipts(source.id, baseline + timedelta(minutes=15 * index), count)
            add_receipts(target.id, baseline + timedelta(minutes=15 * index + 30), count)
    add_receipts(source.id, datetime(2026, 11, 11, 23, 45), 9)
    add_receipts(target.id, datetime(2026, 11, 12), 9)

    result = analyze_traffic_lag(session, source.id, target.id)
    assert result.best_positive_lag_minutes == 30
    assert result.max_positive_correlation == pytest.approx(1)
    assert result.peak_difference_minutes == 30
    assert list(result.correlations.observations) == [192, 190, 188, 186, 184]


def test_lag_constant_and_disjoint_series_remain_undefined(session, add_receipts):
    first = add_venue(session, name="A", venue_type="cafe")
    second = add_venue(session, name="B", venue_type="cafe")
    add_receipts(first.id, datetime(2026, 11, 9, 12), 4)
    add_receipts(second.id, datetime(2026, 11, 10, 12), 4)
    result = analyze_traffic_lag(session, first.id, second.id)
    assert result.correlations.correlation.isna().all()
    assert not result.correlations.observations.any()
    assert result.source_peak is None
    constant = analyze_traffic_lag(
        session, first.id, second.id, observed_dates={second.id: [date(2026, 11, 9)]},
    )
    assert constant.correlations.observations.iloc[0] == 96
    assert constant.correlations.correlation.isna().all()
    assert constant.best_positive_lag_minutes is constant.max_positive_correlation is None
    assert pd.isna(constant.peak_difference_minutes)
    with pytest.raises(ValueError, match="Допустимые интервалы"):
        traffic_series(session, interval_minutes=7)


def test_demo_lag_and_coverage_per_cafe(demo_engine):
    with Session(demo_engine) as session:
        venues = get_venues(session)
        cafeteria = next(venue for venue in venues if venue.type == "cafeteria")
        cafes = [venue for venue in venues if venue.type == "cafe"]
        series = traffic_series(session)
        assert set(series.groupby("venue_id").size()) == {15 * 96}
        assert len(set(series.interval_start.dt.date)) == 15
        assert sum(series.receipt_count) == 2093
        for cafe in cafes:
            result = analyze_traffic_lag(session, cafeteria.id, cafe.id)
            assert result.best_positive_lag_minutes in (15, 30)
            assert result.max_positive_correlation > .8
            assert result.correlations.observations.iloc[0] == 15 * 96
