from datetime import date, datetime, time
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from core.analytics import calculate_metrics, dish_sales, production_statistics, venue_statistics
from core.database import repository as repo
from core.database.models import MenuItem, Production, ReceiptItem


def test_demo_control_metrics(demo_engine):
    with Session(demo_engine) as session:
        overall = calculate_metrics(session)
        assert (
            overall.receipt_count, overall.line_count, overall.units_sold, overall.revenue,
        ) == (2093, 2328, 2405, Decimal("395853"))
        assert overall.average_receipt == Decimal("395853") / 2093
        assert overall.service_receipt_count == 1084
        assert overall.average_service_minutes == pytest.approx(Decimal("5.587"), abs=Decimal("0.001"))

        cafeteria = next(venue for venue in repo.get_venues(session) if venue.type == "cafeteria")
        stats = venue_statistics(session).set_index("venue_id").loc[cafeteria.id]
        assert tuple(stats[["receipt_count", "line_count", "units_sold", "revenue"]]) == (1084, 1184, 1232, 191102)
        production = production_statistics(session).set_index("venue_id")
        row = production.loc[cafeteria.id]
        assert (row.prepared_portions, row.written_off_portions, row.writeoff_cost) == (1681, 449, 34812)
        assert row.waste_rate == Decimal(449) / 1681
        assert len(production.loc[~production.has_data]) == 2
        assert production.loc[~production.has_data, ["written_off_portions", "writeoff_cost"]].isna().all().all()


def test_new_venue_receipts_service_and_historical_prices(session, add_receipts):
    venue = repo.add_venue(session, name="Новая точка", venue_type="buffet")
    dish = MenuItem(venue_id=venue.id, name="Булочка", current_price_rub=100)
    session.add(dish)
    session.flush()
    first, = add_receipts(venue.id, datetime(2026, 11, 9, 12), 1, service=2)
    second, = add_receipts(venue.id, datetime(2026, 11, 9, 12, 15), 1, service=8)
    session.add_all([
        ReceiptItem(receipt_id=first.id, menu_item_id=dish.id, quantity=2, unit_price_rub=Decimal("10.20")),
        ReceiptItem(receipt_id=first.id, menu_item_id=dish.id, quantity=1, unit_price_rub=Decimal("12.30")),
        ReceiptItem(receipt_id=second.id, menu_item_id=dish.id, quantity=1, unit_price_rub=Decimal("15.10")),
    ])
    repo.update_menu_item_settings(session, dish.id, current_price_rub=Decimal("999"))
    stats = calculate_metrics(session, venue_ids=[venue.id])
    assert (stats.receipt_count, stats.line_count, stats.units_sold) == (2, 3, 4)
    assert stats.average_service_minutes == 5
    assert stats.revenue == Decimal("47.80")
    assert stats.average_receipt == Decimal("23.90")

    end = datetime(2026, 11, 9, 12, 15)
    products = dish_sales(session, venue_ids=[venue.id], end=end, sort_by="revenue")
    row = products.iloc[0]
    assert (row.receipt_count, row.units_sold, row.revenue) == (1, 3, Decimal("32.70"))
    assert row.weighted_price == Decimal("10.90")
    assert venue_statistics(session).venue_name.tolist() == ["Новая точка"]
    assert calculate_metrics(session, venue_ids=[]).revenue is None
    with pytest.raises(ValueError, match="Конец периода"):
        calculate_metrics(session, start=end, end=end)


def test_production_grouping_weights_ratio_and_distinguishes_missing(session):
    venue = repo.add_venue(session, name="Кухня", venue_type="cafeteria")
    other = repo.add_venue(session, name="Пустая кухня", venue_type="other")
    dish = MenuItem(venue_id=venue.id, name="Борщ")
    session.add(dish)
    session.flush()
    for day, prepared, written, cost in (
        (date(2026, 11, 9), 1, 1, 3), (date(2026, 11, 16), 9, 2, 4),
        (date(2026, 11, 17), 0, 0, 5),
    ):
        session.add(Production(
            menu_item_id=dish.id, date=day, writeoff_time=time(15),
            prepared_portions=prepared, written_off_portions=written, unit_cost_rub=cost,
        ))
    session.flush()
    by_day = production_statistics(session, venue_ids=[venue.id], group_by="date")
    assert by_day.iloc[-1].has_data
    assert by_day.iloc[-1].waste_rate is None
    by_weekday = production_statistics(session, group_by="weekday")
    monday = by_weekday.loc[by_weekday.weekday == 0].iloc[0]
    assert (monday.waste_rate, monday.production_cost, monday.writeoff_cost) == (Decimal("0.3"), 39, 11)
    assert not by_weekday.loc[by_weekday.venue_id == other.id].iloc[0].has_data
    assert production_statistics(session, group_by="dish").iloc[0].dish_id == dish.id
