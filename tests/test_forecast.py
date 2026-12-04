from datetime import UTC, date, datetime, time

import pytest
from sqlalchemy.orm import Session

from core.balancing import forecast_slot
from core.database.repository import add_venue, get_venues, update_venue_settings
from core.forecast import (
    ForecastError, backtest_forecast, compare_load, forecast_load, forecast_series,
)


def test_exact_forecast_math_and_future_exclusion(session, add_receipts):
    venue = add_venue(session, name="Точка", venue_type="cafe")
    update_venue_settings(session, venue.id, capacity_per_hour=60)
    for day, total in [(9, 12), (16, 18), (23, 15), (30, 90)]:
        add_receipts(venue.id, datetime(2026, 11, day, 12, 40), total)
        add_receipts(venue.id, datetime(2026, 11, day, 12, 39), 1)
        add_receipts(venue.id, datetime(2026, 11, day, 13), 2)
    add_receipts(venue.id, datetime(2026, 12, 7, 12, 45), 100)

    day = date(2026, 11, 30)
    result = forecast_load(session, venue.id, day, time(12, 40), time(13))
    assert result.historical_days_count == 3
    assert result.expected_receipts == 15
    assert result.interval_capacity == 20
    assert result.load_ratio == .75
    assert result.load_status == "средняя"
    assert result.free_capacity == 5
    assert result.overload == 0
    assert result.hours_status == "unknown"

    series = forecast_series(session, day, time(12, 40), time(13), venue_ids=[venue.id])
    assert [(row.start_time, row.end_time, row.interval_capacity) for row in series.forecasts] == [
        (time(12, 40), time(12, 55), 15), (time(12, 55), time(13), 5),
    ]
    assert sum(row.expected_receipts for row in series.forecasts) == result.expected_receipts
    assert [row.load_status for row in series.forecasts] == ["высокая", "низкая"]

    aligned = forecast_series(
        session, day, time(12, 40), time(13, 5), venue_ids=[venue.id], align_to_clock=True,
    )
    assert [(row.start_time, row.end_time) for row in aligned.forecasts] == [
        (time(12, 40), time(12, 45)), (time(12, 45), time(13)), (time(13), time(13, 5)),
    ]
    assert [row.expected_receipts for row in aligned.forecasts] == [15, 0, 2]


def test_load_errors_opening_hours_and_overload(session, add_receipts):
    first = add_venue(session, name="Настроенное кафе", venue_type="cafe")
    second = add_venue(session, name="Не настроено", venue_type="cafe")
    third = add_venue(session, name="Ночное", venue_type="cafe")
    day = date(2026, 11, 16)
    add_receipts(first.id, datetime(2026, 11, 9, 12), 5)
    add_receipts(third.id, datetime(2026, 11, 9, 23, 30), 2)
    update_venue_settings(session, first.id, capacity_per_hour=12, opening_time=time(12), closing_time=time(15))
    update_venue_settings(session, third.id, capacity_per_hour=60, opening_time=time(22), closing_time=time(5))
    result = compare_load(session, day, time(12), time(12, 15))
    row, = result.forecasts
    assert row.load_ratio == pytest.approx(5 / 3)
    assert (row.load_status, row.free_capacity, row.overload, row.hours_status) == (
        "перегрузка", 0, 2, "confirmed",
    )
    assert "пропускную способность" in result.errors[second.id]
    assert "часы работы" in result.errors[third.id]
    with pytest.raises(ForecastError, match="Не настроено"):
        forecast_load(session, second.id, day, time(12), time(12, 15))
    with pytest.raises(ForecastError, match="недостаточно"):
        forecast_load(session, first.id, date(2026, 11, 17), time(12), time(12, 15))
    assert forecast_load(session, third.id, day, time(23), time(23, 59)).hours_status == "confirmed"
    with pytest.raises(ValueError, match="Конец интервала"):
        forecast_series(session, day, time(13), time(12))
    with pytest.raises(ValueError, match="часового пояса"):
        compare_load(session, day, time(12, tzinfo=UTC), time(13))


def test_backtest_disjoint_training_and_test_exact_hours(session, add_receipts):
    venue = add_venue(session, name="Без пропускной способности", venue_type="cafe")
    for day, count in [(9, 2), (16, 6), (23, 20), (30, 10)]:
        add_receipts(venue.id, datetime(2026, 11, day, 12, 10), count)
        add_receipts(venue.id, datetime(2026, 11, day, 12, 15), 3)
    rows = backtest_forecast(
        session, test_end=date(2026, 12, 1), start_time=time(12, 10), end_time=time(12, 15),
    )
    assert rows.daily.expected_receipts.tolist() == [4, 4]
    assert rows.daily.actual_receipts.tolist() == [20, 10]
    assert rows.daily.historical_days_count.tolist() == [2, 2]
    assert rows.mae.mae.tolist() == [11]
    with pytest.raises(ValueError, match="Обучающий период"):
        backtest_forecast(session, train_end=date(2026, 11, 24))


def test_demo_backtest_and_forecast_day_with_coverage(demo_engine):
    with Session(demo_engine) as session:
        venues = get_venues(session)
        check = backtest_forecast(session)
        assert len(check.daily) == 15
        assert check.mae.mae.tolist() == pytest.approx([4.7, 3.2, 2.0])
        assert check.daily.historical_days_count.eq(2).all()
        cafeteria = next(venue for venue in venues if venue.type == "cafeteria")
        update_venue_settings(session, cafeteria.id, capacity_per_hour=60)
        result = forecast_load(session, cafeteria.id, date(2026, 12, 4), time(12, 40), time(13, 20))
        assert result.historical_days_count == 3
        assert result.interval_capacity == 40


def test_slot_forecast_remembers_last_three_observed_weekdays(session, add_receipts):
    venue = add_venue(session, name="Столовая", venue_type="cafeteria")
    update_venue_settings(session, venue.id, capacity_per_hour=60, opening_time=time(10), closing_time=time(16))
    samples = (
        (date(2026, 10, 30), 2),
        (date(2026, 11, 6), 6),
        (date(2026, 11, 13), 9),
        (date(2026, 11, 26), 24),
        (date(2026, 11, 27), 12),
        (date(2026, 12, 25), 90),
    )
    lunch = time(12, 45)
    for day, count in samples:
        add_receipts(venue.id, datetime.combine(day, lunch), count)

    friday, = forecast_slot(session, datetime(2026, 12, 25, 12, 45), venue_ids=[venue.id]).forecasts
    thursday, = forecast_slot(session, datetime(2026, 12, 24, 12, 45), venue_ids=[venue.id]).forecasts
    earlier, = forecast_slot(session, datetime(2026, 11, 27, 12, 45), venue_ids=[venue.id]).forecasts
    saturday = forecast_slot(session, datetime(2026, 12, 26, 12, 45), venue_ids=[venue.id])

    assert (friday.expected_receipts, friday.historical_days_count, friday.load_ratio) == (9, 3, .6)
    assert (thursday.expected_receipts, thursday.historical_days_count) == (24, 1)
    assert earlier.expected_receipts == pytest.approx((2 + 6 + 9) / 3)
    assert not saturday.forecasts and "этого дня недели" in saturday.errors[venue.id]


def test_comparison_sorting_and_explicit_zero_day(session, add_receipts):
    first = add_venue(session, name="Малая точка", venue_type="cafe")
    second = add_venue(session, name="Большая точка", venue_type="cafe")
    update_venue_settings(session, first.id, capacity_per_hour=20)
    update_venue_settings(session, second.id, capacity_per_hour=40)
    first_monday, zero_monday = date(2026, 11, 9), date(2026, 11, 16)
    for venue in (first, second):
        add_receipts(venue.id, datetime.combine(first_monday, time(12)), 10)
    comparison = compare_load(
        session, date(2026, 11, 23), time(12), time(12, 30),
        venue_ids=[first.id, second.id, 999],
        observed_dates={venue.id: [first_monday, zero_monday] for venue in (first, second)},
    )
    assert list(comparison.errors) == [999]
    assert [row.venue_id for row in comparison.forecasts] == [second.id, first.id]
    assert [row.expected_receipts for row in comparison.forecasts] == [5, 5]
    assert [row.load_ratio for row in comparison.forecasts] == [.25, .5]
    assert all(row.load_status == "низкая" for row in comparison.forecasts)
