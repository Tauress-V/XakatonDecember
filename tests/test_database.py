from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import orders
from core.config import CATEGORIES, DATASET_DIR
from core.database import repository as repo
from core.database.connection import initialize_database, verify_integrity
from core.database.models import (
    Campus, CampusVenue, Category, IssuedRecommendation, LunchRecommendation, OrderStatus, Receipt, ReceiptItem,
    University,
)
from core.importer import import_demo


def test_schema_and_foreign_keys(engine):
    assert set(inspect(engine).get_table_names()) == {
        "universities", "campuses", "venues", "campus_venues", "categories", "menu_items",
        "receipts", "receipt_items", "production", "dish_substitutes", "data_sources",
        "import_batches", "orders", "lunch_recommendations", "issued_recommendations", "recommendation_settings",
    }
    initialize_database(engine)
    with Session(engine) as session:
        assert session.connection().exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert set(session.scalars(select(Category.name))) == set(CATEGORIES)
    with pytest.raises(IntegrityError), Session(engine) as session, session.begin():
        session.add(Campus(university_id=999, name="Недействительный кампус"))


def test_demo_preorder_migration_runs_once_and_keeps_other_venue_settings(demo_engine):
    with Session(demo_engine) as session, session.begin():
        session.connection().exec_driver_sql("PRAGMA user_version = 0")
        for venue in repo.get_venues(session):
            if venue.type == "cafe":
                repo.update_venue_settings(session, venue.id, supports_preorders=False)
        custom = repo.add_venue(session, name="Своя кофейня", venue_type="cafe")
        assert custom.supports_preorders is True
        repo.update_venue_settings(session, custom.id, supports_preorders=False)
        custom_id = custom.id

    initialize_database(demo_engine)
    with Session(demo_engine) as session, session.begin():
        assert [venue.id for venue in repo.get_venues(session) if not venue.supports_preorders] == [custom_id]
        cafeteria = next(venue for venue in repo.get_venues(session) if venue.type == "cafeteria")
        repo.update_venue_settings(session, cafeteria.id, supports_preorders=False)
        cafeteria_id = cafeteria.id

    initialize_database(demo_engine)
    with Session(demo_engine) as session:
        assert {venue.id for venue in repo.get_venues(session) if not venue.supports_preorders} == {
            custom_id, cafeteria_id,
        }


def test_archive_migration_keeps_existing_venues_visible(demo_engine):
    with Session(demo_engine) as session:
        venue_ids = [venue.id for venue in repo.get_venues(session)]
    with demo_engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE venues DROP COLUMN is_archived")
    initialize_database(demo_engine)
    with Session(demo_engine) as session:
        assert [venue.id for venue in repo.get_venues(session)] == venue_ids


def test_archive_venue_preserves_history_and_releases_live_recommendations(demo_engine, monkeypatch):
    slot = datetime(2026, 12, 4, 12)
    now = slot + timedelta(minutes=5)
    monkeypatch.setattr(repo, "campus_now", lambda: now)
    monkeypatch.setattr(orders, "_local_now", lambda: now)
    with Session(demo_engine) as session, session.begin():
        university, = repo.get_universities(session)
        campus, = repo.get_campuses(session, university.id)
        other = Campus(university_id=university.id, name="Другой кампус")
        session.add(other)
        session.flush()
        venue = next(venue for venue in repo.get_campus_venues(session, campus.id) if venue.type == "cafeteria")
        session.add(CampusVenue(campus_id=other.id, venue_id=venue.id))
        dish = next(dish for dish in repo.get_menu(session, venue.id) if dish.current_price_rub is not None)
        order_params = dict(venue_id=venue.id, dish_id=dish.id, customer_name="Студент", quantity=1,
                            pickup_date=now.date(), pickup_time=time(13))
        order = orders.create_order(session, **order_params)
        with pytest.raises(ValueError, match="незакрытые предзаказы"):
            repo.archive_venue(session, venue.id)
        orders.confirm_order(session, order.id)
        with pytest.raises(ValueError, match="незакрытые предзаказы"):
            repo.archive_venue(session, venue.id)
        orders.complete_order(session, order.id)

        previous = slot - timedelta(minutes=15)
        for offered_slot in (previous, slot):
            session.add(IssuedRecommendation(
                visitor_id="test", campus_id=campus.id, slot=offered_slot, venue_id=venue.id, created_at=previous,
            ))
            session.add(LunchRecommendation(session_token="test", slot=offered_slot, venue_id=venue.id))
        venue_id, campus_id, other_id, order_id = venue.id, campus.id, other.id, order.id

    with Session(demo_engine) as session, session.begin():
        repo.archive_venue(session, venue_id)

    with Session(demo_engine) as session, session.begin():
        assert venue_id not in [venue.id for venue in repo.get_campus_venues(session, campus_id)]
        assert repo.get_campus_venues(session, other_id) == []
        assert repo.get_venues(session, [venue_id]) == []
        assert not repo.get_venue(session, venue_id).is_active
        assert repo.get_sales_dataframe(session, venue_ids=[venue_id]).shape[0] > 0
        assert orders.get_order(session, order_id).status == OrderStatus.COMPLETED
        for model in (IssuedRecommendation, LunchRecommendation):
            assert list(session.scalars(select(model.slot).where(model.venue_id == venue_id))) == [previous]
        with pytest.raises(LookupError, match="уже удалено"):
            repo.archive_venue(session, venue_id)
        with pytest.raises(orders.OrderError, match="неактивно"):
            orders.create_order(session, **order_params)
        verify_integrity(session)


def test_repository_queries_and_updates(engine):
    import_demo(engine, DATASET_DIR)
    with Session(engine) as session, session.begin():
        university, = repo.get_universities(session)
        campus, = repo.get_campuses(session, university.id)
        venues = repo.get_campus_venues(session, campus.id)
        cafeteria = next(venue for venue in venues if venue.type == "cafeteria")
        assert repo.get_venue(session, cafeteria.id) == cafeteria
        assert repo.get_venue(session, 999) is None

        partner = University(name="Другой университет")
        session.add(partner)
        session.flush()
        other_campus = Campus(university_id=partner.id, name="Другой кампус")
        session.add(other_campus)
        session.flush()
        new_venue = repo.add_venue(
            session, name="Буфет", venue_type="buffet", campus_ids=[campus.id, other_campus.id],
        )
        assert new_venue in repo.get_campus_venues(session, campus.id)
        assert repo.get_campus_venues(session, other_campus.id) == [new_venue]
        assert new_venue.capacity_per_hour is None
        assert new_venue.supports_preorders is False

        repo.update_venue_settings(session, new_venue.id, capacity_per_hour=25, opening_time=time(9))
        assert new_venue.capacity_per_hour == 25
        assert new_venue.opening_time == time(9)
        repo.update_venue_settings(session, new_venue.id, opening_time=None)
        assert new_venue.opening_time is None

        soup = next(dish for dish in repo.get_menu(session, cafeteria.id) if dish.name == "Борщ")
        alternatives = repo.get_dish_substitutes(session, soup.id)
        assert [dish.name for dish in alternatives] == ["Суп дня", "Суп дня"]
        assert repo.get_dish_substitutes(session, alternatives[0].id) == []
        assert alternatives[0].unit_cost_rub is None
        assert soup.batch_size is soup.batch_unit is soup.cooking_minutes is None

        start, end = datetime(2026, 11, 9), datetime(2026, 11, 10)
        filters = dict(venue_ids=[cafeteria.id], start=start, end=end)
        receipts = repo.get_receipts(session, **filters)
        assert receipts and all(start <= receipt.datetime < end for receipt in receipts)
        items = repo.get_receipt_items(session, **filters)
        sales = repo.get_sales_dataframe(session, **filters)
        assert list(sales.columns) == list(repo.SALES_COLUMNS)
        assert set(sales.receipt_id) == {receipt.id for receipt in receipts}
        assert len(sales) == len(items) > len(receipts)
        assert repo.get_sales_dataframe(session, venue_ids=sales.venue_id.unique()).shape[0] >= len(sales)
        assert repo.get_sales_dataframe(session, venue_ids=[]).empty
        assert len(repo.get_production(
            session, venue_ids=[cafeteria.id], start=date(2026, 11, 9), end=date(2026, 11, 10),
        )) == 4

        repo.update_menu_item_settings(
            session, soup.id, batch_size=30, batch_unit="котёл", cooking_minutes=45,
            current_price_rub=Decimal("150.00"),
        )
        assert (soup.batch_size, soup.batch_unit, soup.cooking_minutes) == (30, "котёл", 45)
        assert repo.get_sales_dataframe(session, **filters).equals(sales)

        session.add(ReceiptItem(
            receipt_id=receipts[0].id, menu_item_id=alternatives[0].id, quantity=1, unit_price_rub=1,
        ))
        session.flush()
        with pytest.raises(ValueError, match="разным заведениям"):
            verify_integrity(session)
        session.rollback()
