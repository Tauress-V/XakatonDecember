from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from core.database import repository as repo
from core.database.models import DishSubstitute, MenuItem, ReceiptItem
from core.substitutes import analyze_substitutes


def test_demo_substitutes_use_directional_links(demo_engine):
    with Session(demo_engine) as session:
        observed = analyze_substitutes(session, sort_by="units_sold")
        assert len(observed) == 8
        assert observed.source_venue_id.nunique() == 1
        assert observed.target_venue_id.nunique() == 2
        assert observed.groupby("substitute_dish").size().eq(2).all()
        assert observed.units_sold.is_monotonic_decreasing
        assert observed.correlation.notna().all()
        assert set(observed.lag_minutes) == {15}
        assert observed.high_traffic_mean_units.gt(observed.low_traffic_mean_units).all()
        for row in observed.itertuples():
            assert row.price_difference == row.substitute_weighted_price - row.source_weighted_price
            assert row.observations == 1440
            assert row.low_traffic_observations + row.high_traffic_observations <= row.observations
        targets = list(observed.target_venue_id.unique())
        assert analyze_substitutes(session, venue_ids=targets).empty


def test_substitute_pairs_keep_venues_and_prices_separate(session, add_receipts):
    original = repo.add_venue(session, name="Столовая", venue_type="cafeteria")
    first = repo.add_venue(session, name="Первое кафе", venue_type="cafe")
    second = repo.add_venue(session, name="Второе кафе", venue_type="cafe")
    dishes = [MenuItem(venue_id=venue.id, name="Суп") for venue in (original, first, second)]
    session.add_all(dishes)
    session.flush()
    session.add_all([
        DishSubstitute(dish_id=dishes[0].id, substitute_dish_id=dish.id) for dish in dishes[1:]
    ])
    start = datetime(2026, 11, 9, 12)
    for index, count in enumerate([1, 3, 6, 2]):
        stamp = start + timedelta(minutes=15 * index)
        receipt = add_receipts(original.id, stamp, count)[0]
        session.add(ReceiptItem(receipt_id=receipt.id, menu_item_id=dishes[0].id, quantity=1, unit_price_rub=10))
        for venue, dish, units, price in (
            (first, dishes[1], count, Decimal("20.25")), (second, dishes[2], 10 - count, Decimal("32.50")),
        ):
            receipt, = add_receipts(venue.id, stamp, 1)
            session.add(ReceiptItem(
                receipt_id=receipt.id, menu_item_id=dish.id, quantity=units, unit_price_rub=price,
            ))
    session.flush()
    report = analyze_substitutes(
        session, start=start, end=start + timedelta(hours=1), lag_minutes=15,
    ).set_index("target_venue_id")
    assert report.loc[first.id, "units_sold"] == 12
    assert report.loc[second.id, "units_sold"] == 28
    assert report.loc[first.id, "price_difference"] == Decimal("10.25")
    assert report.loc[second.id, "price_difference"] == Decimal("22.50")
    assert report.loc[first.id, "correlation"] == pytest.approx(1)
    assert report.loc[second.id, "correlation"] == pytest.approx(-1)
    assert report.loc[first.id, "lag_observations"] == 3
    assert report.loc[first.id, "high_traffic_mean_units"] == 6
    assert report.loc[first.id, "low_traffic_mean_units"] == 1
    with pytest.raises(ValueError, match="кратным"):
        analyze_substitutes(session, lag_minutes=7)
