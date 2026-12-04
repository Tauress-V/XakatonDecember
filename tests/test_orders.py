from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pandas as pd
import pytest
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from core import analytics, forecast, orders, production, recommendations
from core.database import repository as repo
from core.database.connection import initialize_database
from core.database.models import (
    Campus, CampusVenue, MenuItem, Order, OrderStatus, Production, ReceiptItem, University,
)
from test_cli import run_cli

PICKUP = date(2026, 11, 30)


@pytest.fixture(autouse=True)
def freeze_local_date(monkeypatch):
    monkeypatch.setattr(orders, "_local_now", lambda: datetime(2026, 11, 8, 11, 30))


def add_menu(session):
    venue = repo.add_venue(session, name="Кафе", venue_type="cafe")
    repo.update_venue_settings(
        session, venue.id, supports_preorders=True, opening_time=time(9), closing_time=time(17),
    )
    dish = MenuItem(
        venue_id=venue.id, name="Суп", current_price_rub=Decimal("125.50"),
        unit_cost_rub=Decimal("50.00"), batch_size=10,
    )
    session.add(dish)
    session.flush()
    return venue, dish


def place(session, venue, dish, **changes):
    params = dict(
        venue_id=venue.id, dish_id=dish.id, customer_name="Заказчик", quantity=2,
        pickup_date=PICKUP, pickup_time=time(12),
    )
    return orders.create_order(session, **(params | changes))


def test_create_filters_price_snapshot_and_new_session(engine):
    with Session(engine) as session, session.begin():
        venue, dish = add_menu(session)
        order = place(session, venue, dish, customer_name="  id-01  ")
        assert order.status == OrderStatus.PENDING
        assert order.unit_price_rub == Decimal("125.50")
        assert order.total_price_rub == Decimal("251.00")
        assert order.created_at.tzinfo is None
        assert order.customer_name == "id-01"
        repo.update_menu_item_settings(session, dish.id, current_price_rub=Decimal("130.00"))
        venue_id, order_id = venue.id, order.id

    with Session(engine) as session:
        order = orders.get_order(session, order_id)
        assert order.unit_price_rub == Decimal("125.50")
        assert orders.get_orders(
            session, venue_ids=[venue_id], pickup_date=PICKUP, status="pending", customer_name="id-01",
        ) == [order]
        assert orders.get_orders(session, venue_ids=[]) == []
        assert orders.get_orders(session, status=OrderStatus.CONFIRMED) == []
        assert orders.get_orders(session, pickup_date=PICKUP + timedelta(days=1)) == []
        assert orders.get_orders(session, customer_name="другой") == []
        assert orders.get_order(session, 5_000_000) is None
        with pytest.raises(orders.OrderError, match="статус"):
            orders.get_orders(session, status="waiting")


@pytest.mark.parametrize("quantity", [0, -4, 1.5, True, "2", 2**63])
def test_invalid_order_quantity(session, quantity):
    venue, dish = add_menu(session)
    with pytest.raises(orders.OrderError, match="положительное целочисленное"):
        place(session, venue, dish, quantity=quantity)
    assert orders.get_orders(session) == []


def test_menu_venue_checks(session):
    venue, dish = add_menu(session)
    second = repo.add_venue(session, name="Другой буфет", venue_type="buffet")
    repo.update_venue_settings(session, second.id, supports_preorders=True)
    with pytest.raises(orders.OrderError, match="другому заведению"):
        place(session, second, dish)
    with pytest.raises(orders.OrderError, match="Заведение не найдено"):
        place(session, venue, dish, venue_id=999)
    with pytest.raises(orders.OrderError, match="Блюдо не найдено"):
        place(session, venue, dish, dish_id=999)
    repo.update_venue_settings(session, venue.id, supports_preorders=False)
    with pytest.raises(orders.OrderError, match="не принимает предзаказы"):
        place(session, venue, dish)
    repo.update_venue_settings(session, venue.id, supports_preorders=True, is_active=False)
    with pytest.raises(orders.OrderError, match="неактивно"):
        place(session, venue, dish)
    repo.update_venue_settings(session, venue.id, is_active=True)
    dish.is_active = False
    with pytest.raises(orders.OrderError, match="Блюдо не найдено или неактивно"):
        place(session, venue, dish)
    dish.is_active = True
    repo.update_menu_item_settings(session, dish.id, current_price_rub=None)
    with pytest.raises(orders.OrderError, match="не задана цена"):
        place(session, venue, dish)


@pytest.mark.parametrize(("changes", "reason"), [
    ({"customer_name": "   "}, "идентификатор"),
    ({"pickup_date": "2026-11-30"}, "объектом date"),
    ({"pickup_date": datetime(2026, 11, 30, 12)}, "объектом date"),
    ({"pickup_time": time(12, tzinfo=UTC)}, "без часового пояса"),
    ({"pickup_date": date(2026, 11, 7)}, "в прошлом"),
    ({"pickup_date": date(2026, 11, 8), "pickup_time": time(10)}, "в прошлом"),
    ({"pickup_time": time(17)}, "закрыто"),
])
def test_invalid_customer_and_pickup(session, changes, reason):
    venue, dish = add_menu(session)
    with pytest.raises(orders.OrderError, match=reason):
        place(session, venue, dish, **changes)


def test_optional_and_overnight_pickup(session):
    venue, dish = add_menu(session)
    assert place(session, venue, dish, pickup_time=None).pickup_time is None
    repo.update_venue_settings(session, venue.id, opening_time=time(20), closing_time=time(3))
    assert place(session, venue, dish, pickup_time=time(2)).pickup_time == time(2)
    assert place(session, venue, dish, pickup_time=time(23)).pickup_time == time(23)
    with pytest.raises(orders.OrderError, match="закрыто"):
        place(session, venue, dish, pickup_time=time(12))
    repo.update_venue_settings(session, venue.id, closing_time=None)
    assert place(session, venue, dish, pickup_time=time(12)).pickup_time == time(12)


def test_status_machine_and_reserves(session):
    venue, dish = add_menu(session)
    pending = place(session, venue, dish, quantity=4)
    first = place(session, venue, dish, quantity=5)
    second = place(session, venue, dish, quantity=20)
    separate = place(session, venue, dish, quantity=15, pickup_date=PICKUP + timedelta(days=1))
    orders.confirm_order(session, separate.id)
    assert orders.get_reserved_portions(session, dish.id, PICKUP) == 0
    with pytest.raises(orders.OrderError, match="недопустим"):
        orders.complete_order(session, pending.id)
    assert orders.confirm_order(session, first.id).status == OrderStatus.CONFIRMED
    assert orders.confirm_order(session, first.id).status == OrderStatus.CONFIRMED
    orders.confirm_order(session, second.id)
    assert orders.get_reserved_portions_by_venue(session, venue.id, PICKUP) == {dish.id: 25}
    assert orders.get_reserved_portions(session, dish.id, PICKUP) == 25
    assert orders.cancel_order(session, pending.id).status == OrderStatus.CANCELLED
    assert orders.cancel_order(session, first.id).status == OrderStatus.CANCELLED
    assert orders.get_reserved_portions(session, dish.id, PICKUP) == 20
    assert orders.complete_order(session, second.id).status == OrderStatus.COMPLETED
    assert orders.complete_order(session, second.id).status == OrderStatus.COMPLETED
    assert orders.get_reserved_portions_by_venue(session, venue.id, PICKUP) == {}
    with pytest.raises(orders.OrderError, match="недопустим"):
        orders.confirm_order(session, first.id)
    with pytest.raises(orders.OrderError, match="недопустим"):
        orders.cancel_order(session, second.id)
    with pytest.raises(orders.OrderNotFoundError):
        orders.confirm_order(session, 9999)
    assert analytics.calculate_metrics(session).receipt_count == 0


def test_status_transition_uses_database_state(engine):
    with Session(engine) as session, session.begin():
        venue, dish = add_menu(session)
        order_id = place(session, venue, dish).id
    with Session(engine) as stale:
        entry = orders.get_order(stale, order_id)
        assert entry.status == OrderStatus.PENDING
        with Session(engine) as another, another.begin():
            orders.cancel_order(another, order_id)
        with pytest.raises(orders.OrderError, match="из cancelled"):
            orders.confirm_order(stale, order_id)
        assert entry.status == OrderStatus.CANCELLED


def test_daily_and_weekly_plan_reserve_floor(session, add_receipts):
    venue, dish = add_menu(session)
    university = University(name="Университет")
    session.add(university)
    session.flush()
    campus = Campus(university_id=university.id, name="Кампус")
    session.add(campus)
    session.flush()
    session.add(CampusVenue(campus_id=campus.id, venue_id=venue.id))
    for day, sold in [(16, 16), (23, 20)]:
        stamp = datetime(2026, 11, day, 12)
        receipt, = add_receipts(venue.id, stamp, 1)
        session.add_all([
            ReceiptItem(receipt_id=receipt.id, menu_item_id=dish.id, quantity=sold, unit_price_rub=125),
            Production(menu_item_id=dish.id, date=stamp.date(), writeoff_time=time(17),
                       prepared_portions=24, written_off_portions=24 - sold, unit_cost_rub=50),
        ])
    session.flush()
    placed = place(session, venue, dish, quantity=25)
    baseline = production.optimize_production(session, dish.id, PICKUP).batch_plan
    assert (baseline.expected_demand, baseline.target_demand, baseline.recommended_portions) == (18, 20, 20)

    orders.confirm_order(session, placed.id)
    plan = production.optimize_production(
        session, dish.id, PICKUP, allowed_shortage=100, reserved_portions=10,
    ).batch_plan
    assert (plan.expected_demand, plan.target_demand, plan.recommended_portions, plan.batches,
            plan.reserved_portions, plan.remaining_planned_portions) == (25, 25, 30, 3, 25, 5)
    manual = production.optimize_production(session, dish.id, PICKUP, reserved_portions=31).batch_plan
    assert manual.reserved_portions == 31
    assert manual.recommended_portions == 40
    daily = production.generate_production_plan(session, PICKUP).iloc[0]
    assert (daily.reserved_portions, daily.remaining_planned_portions) == (25, 5)
    assert (daily.historical_expected_demand, daily.expected_demand) == (18, 25)
    week = recommendations.generate_weekly_recommendations(
        session, PICKUP, PICKUP, campus_id=campus.id, start_time=time(12), end_time=time(13),
    )
    row = week.loc[week.kind == "production"].iloc[0]
    assert (row.recommended_portions, row.reserved_portions, row.remaining_planned_portions) == (30, 25, 5)
    orders.cancel_order(session, placed.id)
    assert production.generate_production_plan(session, PICKUP).iloc[0].recommended_portions == 20


def test_existing_database_is_extended_and_historical_calculations_unchanged(demo_engine):
    Order.__table__.drop(demo_engine)
    assert not inspect(demo_engine).has_table("orders")
    with Session(demo_engine) as session:
        historical = analytics.calculate_metrics(session)
    initialize_database(demo_engine)
    initialize_database(demo_engine)
    with Session(demo_engine) as session, session.begin():
        assert analytics.calculate_metrics(session) == historical
        assert orders.get_orders(session) == []
        venue = next(item for item in repo.get_venues(session) if item.type == "cafeteria")
        repo.update_venue_settings(session, venue.id, supports_preorders=True)
        dish = repo.get_menu(session, venue.id)[0]
        sizes = {dish.id: 10}
        before = production.backtest_production(session, batch_sizes=sizes)
        traffic_before = forecast.backtest_forecast(session).daily
        waste_before = analytics.production_statistics(session)
        entry = place(session, venue, dish, quantity=500, pickup_date=date(2026, 11, 23), pickup_time=None)
        orders.confirm_order(session, entry.id)
        after = production.backtest_production(session, batch_sizes=sizes)
        pd.testing.assert_frame_equal(before.daily, after.daily)
        pd.testing.assert_frame_equal(before.summary, after.summary)
        orders.complete_order(session, entry.id)
        assert analytics.calculate_metrics(session) == historical
        pd.testing.assert_frame_equal(traffic_before, forecast.backtest_forecast(session).daily)
        pd.testing.assert_frame_equal(waste_before, analytics.production_statistics(session))


def test_cli_confirms_mutations_and_preserves_order_on_restart(demo_engine):
    with Session(demo_engine) as session:
        venue = next(item for item in repo.get_venues(session) if item.type == "cafeteria")
        venue_id = str(venue.id)
        dish_id = str(repo.get_menu(session, venue.id)[0].id)
    pickup = (date.today() + timedelta(days=14)).isoformat()
    order_inputs = [venue_id, dish_id, "Тест", "2", pickup, ""]
    output = run_cli(demo_engine, [
        "9", venue_id, "4", "1", "",  # Cancel enabling.
        "9", venue_id, "4", "1", "да",
        "19", *order_inputs, "",     # Cancel creation.
        "19", *order_inputs, "да",
        "20", venue_id, pickup, "pending", "Тест",
        "21", "1", "1", "",           # Cancel confirmation.
        "21", "1", "1", "да",
        "22", venue_id, pickup,
        "0",
    ])
    assert "Не удалось выполнить действие" not in output
    assert output.count("Настройка предзаказов сохранена") == 1
    assert output.count("Заказ №1 создан") == 1
    assert "Подтверждённые резервы по блюдам" in output
    restarted = run_cli(demo_engine, ["20", venue_id, pickup, "confirmed", "Тест", "21", "1", "3", "да", "0"])
    assert "Подтверждён" in restarted
    assert "Статус — Выдан" in restarted
    with Session(demo_engine) as session:
        order, = orders.get_orders(session)
        assert order.status == OrderStatus.COMPLETED
        assert analytics.calculate_metrics(session).receipt_count == 2093
