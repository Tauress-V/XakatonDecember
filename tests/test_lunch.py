from datetime import date, datetime, time
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from core import forecast
from core.database import repository as repo
from core.database.models import Campus, Venue
from core.lunch import menu_offers, visit_slots


def test_visit_slots_start_after_now_and_use_each_venues_hours():
    first = Venue(id=1, name="Столовая", is_active=True, opening_time=time(10), closing_time=time(11))
    second = Venue(id=2, name="Кофейня", is_active=True, opening_time=time(10, 45), closing_time=time(11, 15))
    now = datetime(2026, 12, 4, 10, 39)
    assert visit_slots(now, [first, second]) == {
        datetime(2026, 12, 4, 10, 45): {1, 2},
        datetime(2026, 12, 4, 11, 0): {2},
    }
    assert visit_slots(datetime(2026, 12, 4, 11, 1), [first, second]) == {}


def test_visit_slots_can_end_at_midnight_but_never_continue_into_tomorrow():
    venue = Venue(id=1, name="Ночное кафе", is_active=True, opening_time=time(22), closing_time=time(3))
    last_slot = datetime(2026, 12, 4, 23, 45)
    assert visit_slots(last_slot, [venue]) == {last_slot: {1}}
    assert visit_slots(datetime(2026, 12, 4, 23, 46), [venue]) == {}


def test_demo_menu_preferences_and_budget(demo_engine):
    with Session(demo_engine) as session, session.begin():
        campus_id = session.scalar(select(Campus.id))
        venues = repo.get_campus_venues(session, campus_id)
        names = {venue.id: venue.name for venue in venues}
        for venue in venues:
            repo.update_venue_settings(
                session, venue.id, capacity_per_hour=150 if venue.type == "cafeteria" else 75,
                opening_time=time(9), closing_time=time(18),
            )
        predictions = forecast.compare_load(session, date(2026, 12, 3), time(12, 45), time(13), venue_ids=names)
        cafeteria = next(venue for venue in venues if venue.type == "cafeteria")
        assert next(row for row in predictions.forecasts if row.venue_id == cafeteria.id).expected_receipts == 39

        coffee = menu_offers(session, names, "coffee", Decimal(159))
        assert len(coffee) == 2
        assert all(dish.name == "Капучино" and dish.price <= 159 for group in coffee.values() for dish in group)
        assert not menu_offers(session, names, "coffee", Decimal(140))

        lunch = menu_offers(session, names, "lunch", Decimal(270))
        assert set(lunch) == {cafeteria.id}
        cafes = {key: name for key, name in names.items() if key != cafeteria.id}
        combos = menu_offers(session, cafes, "lunch", Decimal(400))
        assert all("Суп дня" in dish.name and len(dish.item_ids) == 2 and dish.price <= 400
                   for group in combos.values() for dish in group)
