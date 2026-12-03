from datetime import date, datetime, time
from decimal import Decimal

import pandas as pd
import pytest
from sqlalchemy.orm import Session

from core import analytics, production
from core.database import repository as repo
from core.database.models import MenuItem, Production, ReceiptItem


def test_demand_uses_quantity_availability_and_only_past(session, add_receipts):
    venue = repo.add_venue(session, name="Кухня", venue_type="cafeteria")
    dish = MenuItem(venue_id=venue.id, name="Суп")
    other = MenuItem(venue_id=venue.id, name="Пирог")
    session.add_all([dish, other])
    session.flush()
    for day, quantity in [(2, 15), (16, 19), (23, 500), (30, 999)]:
        receipt, = add_receipts(venue.id, datetime(2026, 11, day, 12), 1)
        session.add(ReceiptItem(receipt_id=receipt.id, menu_item_id=dish.id, quantity=quantity, unit_price_rub=20))
    add_receipts(venue.id, datetime(2026, 11, 9, 12), 1)
    session.add_all([
        Production(menu_item_id=dish.id, date=date(2026, 11, day), writeoff_time=time(15),
                   prepared_portions=made, written_off_portions=waste, unit_cost_rub=8)
        for day, made, waste in [(2, 15, 0), (9, 2, 2), (16, 20, 1)]
    ])
    session.flush()
    result = production.forecast_dish_demand(session, dish.id, date(2026, 11, 23), safety_stock=3)
    assert (result.historical_days_count, result.historical_min, result.historical_max) == (3, 0, 19)
    assert result.expected_demand == Decimal(34) / 3
    assert result.target_demand == 22
    assert result.sellout_days == 1
    mean = production.forecast_dish_demand(
        session, dish.id, date(2026, 11, 23), method="mean", safety_stock=3,
        observed_dates={venue.id: {date(2026, 11, 2), date(2026, 11, 16)}},
    )
    assert (mean.expected_demand, mean.target_demand) == (17, 20)
    with pytest.raises(production.ProductionError, match="недостаточно"):
        production.forecast_dish_demand(session, other.id, date(2026, 11, 23))


def test_cafe_demand_ignores_unknown_menu_history(session, add_receipts):
    venue = repo.add_venue(session, name="Кафе", venue_type="cafe")
    dish = MenuItem(venue_id=venue.id, name="Суп", batch_size=5, current_price_rub=90, unit_cost_rub=30)
    session.add(dish)
    session.flush()
    receipt, = add_receipts(venue.id, datetime(2026, 11, 9, 12), 1)
    session.add(ReceiptItem(receipt_id=receipt.id, menu_item_id=dish.id, quantity=6, unit_price_rub=90))
    add_receipts(venue.id, datetime(2026, 11, 16, 12), 1)
    session.flush()
    day = date(2026, 11, 23)
    demand = production.forecast_dish_demand(session, dish.id, day)
    assert (demand.expected_demand, demand.historical_days_count, demand.sellout_days) == (6, 1, None)
    plan = production.generate_production_plan(session, day)
    assert not plan.iloc[0].available
    assert "история производства" in plan.iloc[0].reason
    assert plan.baseline_expected_waste.isna().all()


@pytest.mark.parametrize(("allowed", "expected"), [
    (0, (3, 30, 21, 9, 0, 3759, 2790, 969)),
    (1, (2, 20, 20, 0, 1, 3580, 1860, 1720)),
])
def test_control_example(allowed, expected):
    plan = production.choose_batches(21, 21, 10, 179, 93, allowed_shortage=allowed)
    costs = plan.economics
    assert (
        plan.batches, plan.recommended_portions, costs.expected_sold, costs.expected_waste,
        costs.expected_shortage, costs.revenue, costs.production_cost, costs.financial_result,
    ) == expected
    assert isinstance(costs.financial_result, Decimal)


@pytest.mark.parametrize("size", [None, 0, -2, 1.5, True])
def test_invalid_batch_size_rejected(size):
    with pytest.raises(production.ProductionError, match="размер партии"):
        production.choose_batches(21, 21, size, 179, 93)


def test_batch_constraints_and_ties():
    safe = production.choose_batches(7, 8, 10, 10, 9, allowed_shortage=50, reserved_portions=24)
    assert (safe.expected_demand, safe.target_demand, safe.recommended_portions) == (24, 24, 30)
    constrained = production.choose_batches(10, 26, 10, 10, 9, allowed_shortage=7)
    assert (constrained.batches, constrained.recommended_portions) == (2, 20)
    tie = production.choose_batches(10, 20, 10, 0, 0, allowed_shortage=20)
    assert tie.recommended_portions == 10
    base = production.choose_batches(20, 25, 10, 10, 9)
    assert base.recommended_portions == 30


def test_demo_plan_and_backtest_keep_history_and_current_prices_separate(demo_engine):
    with Session(demo_engine) as session:
        venue = next(item for item in repo.get_venues(session) if item.type == "cafeteria")
        dishes = repo.get_menu(session, venue.id)
        selected = [venue.id]
        overrides = {dish.id: 10 for dish in dishes}
        dish = dishes[0]
        dates = date(2026, 12, 4)
        before = analytics.calculate_metrics(session)
        for item in dishes:
            repo.update_menu_item_settings(session, item.id, batch_size=10)
        plan = production.optimize_production(
            session, dish.id, dates, safety_stock=2, allowed_shortage=1, reserved_portions=5,
            baseline_production=30,
        )
        assert plan.baseline_source == "manager"
        assert plan.baseline.prepared == 30
        assert plan.batch_plan.target_demand == plan.demand.historical_max + 2
        assert plan.batch_plan.recommended_portions % 10 == 0
        assert plan.financial_result_change == plan.revenue_change - (
            plan.batch_plan.economics.production_cost - plan.baseline.production_cost
        )

        result = production.backtest_production(session, batch_sizes=overrides)
        assert result.summary.scored_dish_days.sum() == 20
        scored = result.daily.loc[result.daily.available]
        assert scored.historical_days_count.eq(2).all()
        assert scored.recommended_portions.mod(10).eq(0).all()
        assert scored.modeled_sales.le(scored.actual_sold).all()
        assert scored.apply(lambda row: row.financial_result_change == row.revenue_change
                            - row.production_cost_change, axis=1).all()
        assert result.daily.loc[~result.daily.available].actual_waste.isna().all()

        repo.update_menu_item_settings(session, dish.id, current_price_rub=Decimal("1000"), unit_cost_rub=900)
        still = production.backtest_production(session, venue_ids=selected, batch_sizes=overrides)
        assert still.daily.reason.isna().all()
        pd.testing.assert_frame_equal(
            still.daily.drop(columns="reason"), scored.reset_index(drop=True).drop(columns="reason"),
            check_dtype=False,
        )
        assert analytics.calculate_metrics(session) == before
