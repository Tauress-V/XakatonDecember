from datetime import date, time
from pathlib import Path

from sqlalchemy.orm import Session

from core.config import DATASET_DIR, DemoSettings
from core.database import repository as repo
from core.database.connection import initialize_database, make_engine
from core.importer import import_demo

DEMO_DAY = date(2026, 12, 3)
VENUES = {
    DemoSettings().cafeteria: (150, time(7), time(19)),
    "Кафе у входа": (60, time(9), time(20)),
    "Кофейня в корпусе Б": (75, time(8), time(21)),
}
BATCHES = {"Котлета с пюре": 10, "Борщ": 10, "Паста с курицей": 10, "Овощной салат": 5}


def configure_demo(engine):
    with Session(engine) as session, session.begin():
        for university in repo.get_universities(session):
            if university.name != DemoSettings().university:
                continue
            for campus in repo.get_campuses(session, university.id):
                for venue in repo.get_campus_venues(session, campus.id):
                    if venue.name not in VENUES:
                        continue
                    capacity, opens, closes = VENUES[venue.name]
                    defaults = dict(capacity_per_hour=capacity, opening_time=opens, closing_time=closes)
                    changes = {key: value for key, value in defaults.items() if getattr(venue, key) is None}
                    if changes:
                        repo.update_venue_settings(session, venue.id, **changes)
                    if venue.name == DemoSettings().cafeteria:
                        for dish in repo.get_menu(session, venue.id):
                            if dish.name in BATCHES and dish.batch_size is None:
                                repo.update_menu_item_settings(
                                    session, dish.id, batch_size=BATCHES[dish.name],
                                    batch_unit=dish.batch_unit or "порция",
                                )


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Установка учебных настроек FoodFlow")
    parser.add_argument("--db", type=Path)
    args = parser.parse_args()
    engine = make_engine(args.db) if args.db else make_engine()
    initialize_database(engine)
    import_demo(engine, DATASET_DIR)
    configure_demo(engine)
    print("Учебные данные импортированы, отсутствующие настройки заполнены.")


if __name__ == "__main__":
    main()

