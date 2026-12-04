from datetime import date, datetime, time
from decimal import Decimal

import pandas as pd
import pytest
from sqlalchemy.orm import Session

from core import production, recommendations as rec
from core.database import repository as repo
from core.database.models import Campus, DishSubstitute, MenuItem, Production, ReceiptItem, University


def add_campuses(session):
    university = University(name="Университет")
    session.add(university)
    session.flush()
    first, second = Campus(university_id=university.id, name="A"), Campus(university_id=university.id, name="Б")
    session.add_all([first, second])
    session.flush()
    return first.id, second.id


def create_venue(session, name, campus, capacity, **settings):
    venue = repo.add_venue(session, name=name, venue_type="cafe", campus_ids=[campus])
    repo.update_venue_settings(session, venue.id, capacity_per_hour=capacity, **settings)
    return venue


def test_recommendations_use_short_intervals_and_estimate_only_eligible_sales(session, add_receipts):
    campus, other = add_campuses(session)
    source = create_venue(session, "Столовая", campus, 20)
    crowded = create_venue(session, "Скрытый пик", campus, 20)
    target = create_venue(session, "Буфет", campus, 40, opening_time=time(12), closing_time=time(12, 15))
    inactive = create_venue(session, "Неактивное", campus, 200, is_active=False)
    closed = create_venue(session, "Закрытое", campus, 200, opening_time=time(8), closing_time=time(11))
    outside = create_venue(session, "Другой кампус", other, 200)
    missing = repo.add_venue(session, name="Без настройки", venue_type="cafe", campus_ids=[campus])
    original = MenuItem(venue_id=source.id, name="Котлета", current_price_rub=179, unit_cost_rub=93, batch_size=10)
    substitute = MenuItem(venue_id=target.id, name="Сэндвич", current_price_rub=199)
    session.add_all([original, substitute])
    session.flush()
    session.add(DishSubstitute(dish_id=original.id, substitute_dish_id=substitute.id))
    day = date(2026, 11, 9)
    stamp = datetime.combine(day, time(12, 1))
    receipts = add_receipts(source.id, stamp, 10)
    for index, receipt in enumerate(receipts):
        session.add(ReceiptItem(
            receipt_id=receipt.id, menu_item_id=original.id, quantity=1 if index < 5 else 2, unit_price_rub=170,
        ))
    session.add(ReceiptItem(receipt_id=receipts[4].id, menu_item_id=original.id, quantity=1, unit_price_rub=170))
    session.add(Production(
        menu_item_id=original.id, date=day, writeoff_time=time(15),
        prepared_portions=20, written_off_portions=0, unit_cost_rub=93,
    ))
    for venue, count in ((crowded, 5), (target, 1), (inactive, 1), (closed, 1), (outside, 1), (missing, 1)):
        add_receipts(venue.id, stamp, count)
    session.flush()

    future = date(2026, 11, 16)
    plan = production.optimize_production(session, original.id, future)
    report = rec.generate_load_recommendations(
        session, future, time(12), time(13), campus_id=campus,
        production_plans={original.id: plan},
    )
    source_row, = [row for row in report if row.venue_id == source.id]
    assert (source_row.forecast_load, source_row.peak_load, source_row.interval_load) == (.5, 2, 2)
    assert source_row.recommendation_type == "relieve"
    assert (source_row.interval_start, source_row.interval_end) == (time(12), time(12, 15))
    assert source_row.alternative_venue_id == target.id
    assert source_row.alternative_hours_status == "confirmed"
    assert len(source_row.alternative_dishes) == 1
    assert source_row.alternative_dishes[0].substitute_dish_id == substitute.id
    assert source_row.transfer.potential_transfer == 5
    assert source_row.revenue_impact.eligible_share == Decimal(".4")
    assert source_row.revenue_impact.modeled_substitutions == Decimal("2.5")
    assert source_row.revenue_impact.combined_revenue_change == 50
    assert source_row.source_waste_impact.waste_change == Decimal("2.5")
    assert not any(row.venue_id == outside.id for row in report)
    assert not {inactive.id, closed.id, missing.id} & {row.alternative_venue_id for row in report}

    # The reverse direction does not inherit the forward link.
    repo.update_venue_settings(session, source.id, capacity_per_hour=100)
    repo.update_venue_settings(session, target.id, capacity_per_hour=3)
    reverse = rec.generate_load_recommendations(
        session, future, time(12), time(12, 15), campus_id=campus, venue_ids=[source.id, target.id],
    )
    reverse_row = next(row for row in reverse if row.venue_id == target.id)
    assert reverse_row.alternative_venue_id == source.id
    assert reverse_row.alternative_dishes == ()
    assert reverse_row.revenue_impact is None
    assert "не подтверждены" in reverse_row.reason


def test_no_alternative_and_explicit_unknown_capacity(session, add_receipts):
    campus, _ = add_campuses(session)
    source = create_venue(session, "Плотный поток", campus, 12)
    other = create_venue(session, "Высокая нагрузка", campus, 12)
    unconfigured = repo.add_venue(session, name="Нет пропускной способности", venue_type="cafe", campus_ids=[campus])
    for venue, count in ((source, 4), (other, 3), (unconfigured, 1)):
        add_receipts(venue.id, datetime(2026, 11, 9, 12), count)
    with pytest.raises(ValueError, match="кампус"):
        rec.generate_load_recommendations(session, date(2026, 11, 16), time(12), time(12, 15))
    rows = rec.generate_load_recommendations(
        session, date(2026, 11, 16), time(12), time(12, 15), campus_id=campus,
    )
    indexed = {row.venue_id: row for row in rows}
    assert "альтернатив" in indexed[source.id].reason
    assert indexed[source.id].alternative_venue_id is None
    assert indexed[other.id].recommendation_type == "warn"
    assert indexed[unconfigured.id].forecast_load is None


def test_weekly_sources_share_target_reserve(session, add_receipts):
    campus, _ = add_campuses(session)
    first, second, target = [
        create_venue(session, name, campus, capacity, opening_time=time(11), closing_time=time(15))
        for name, capacity in (("А", 20), ("Б", 20), ("В", 40))
    ]
    stamp = datetime(2026, 11, 9, 12, 5)
    for venue, count in ((first, 10), (second, 11), (target, 3)):
        add_receipts(venue.id, stamp, count)
    day = date(2026, 11, 16)
    frames = rec.generate_weekly_recommendations(
        session, day, day, campus_id=campus, start_time=time(12), end_time=time(12, 30),
        shared_reserve=Decimal("0.10"),
    )
    affected = frames.loc[frames.recommendation_type.eq("relieve")]
    assert affected.alternative_venue_id.tolist() == [target.id, target.id]
    assert affected.transfer_potential_transfer.tolist() == [Decimal(5), Decimal(1)]


def test_weekly_plan_varied_venues_and_bom_export(demo_engine, tmp_path):
    with Session(demo_engine) as session:
        venues = repo.get_venues(session)
        university, = repo.get_universities(session)
        campus, = repo.get_campuses(session, university.id)
        extra = create_venue(session, "Дополнительный буфет", campus.id, 60)
        for venue in venues:
            repo.update_venue_settings(
                session, venue.id, capacity_per_hour=36 if venue.type == "cafeteria" else 80,
                opening_time=time(10), closing_time=time(16),
            )
            if venue.type == "cafeteria":
                for dish in repo.get_menu(session, venue.id):
                    repo.update_menu_item_settings(session, dish.id, batch_size=10)
        plan = rec.generate_weekly_recommendations(
            session, date(2026, 11, 30), date(2026, 12, 4), campus_id=campus.id,
            start_time=time(11), end_time=time(15),
        )
        assert set(plan.kind) == {"production", "load"}
        assert plan.date.nunique() == 5
        assert plan.loc[plan.kind == "load", "venue_id"].nunique() == 4
        assert set(plan.loc[plan.venue_id == extra.id, "recommendation_type"]) == {"unavailable"}
        daily = plan.loc[plan.recommendation_type == "produce"]
        assert len(daily) == 20
        assert daily.recommended_portions.mod(10).eq(0).all()
        assert plan["revenue_impact_combined_revenue_change"].notna().any()
        assert not any("weekly_total" in col for col in plan.columns)
        saved = rec.export_weekly_recommendations(plan, tmp_path / "неделя.csv")
        assert saved.read_bytes().startswith(b"\xef\xbb\xbf")
        assert len(pd.read_csv(saved, encoding="utf-8-sig")) == len(plan)
        with pytest.raises(FileExistsError):
            rec.export_weekly_recommendations(plan.iloc[:1], saved)
