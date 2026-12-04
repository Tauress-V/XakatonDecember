from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT_DIR = Path(__file__).resolve().parents[1]
DATASET_DIR = ROOT_DIR / "data" / "raw"
DATABASE_PATH = ROOT_DIR / "data" / "processed" / "foodflow.sqlite3"
CAMPUS_TIMEZONE = ZoneInfo("Europe/Saratov")
PREORDER_VENUE_TYPES = frozenset({"cafeteria", "cafe"})


def campus_now() -> datetime:
    return datetime.now(CAMPUS_TIMEZONE).replace(tzinfo=None)

# Coverage applies only to venues that received these exact files.
DEMO_SALES_HASHES = {
    "6303160277aafc6750b9d2448e77fd3890c6e312aeed013170180ef15c0bdbba": "cafeteria_sales",
    "e178f499fc07df0e1adc6cda632610586750d604eab7d7ea514bec5ed4c43f08": "cafe_sales",
}
DEMO_OBSERVATION_DATES = frozenset(
    day for offset in range(19)
    if (day := date(2026, 11, 9) + timedelta(days=offset)).weekday() < 5
)


@dataclass(frozen=True, slots=True)
class DemoSettings:
    university: str = "Демонстрационный университет"
    campus: str = "Основной кампус"
    cafeteria: str = "Университетская столовая"


CATEGORIES = (
    "Супы",
    "Горячие блюда",
    "Салаты",
    "Гарниры",
    "Быстрые перекусы",
    "Выпечка и десерты",
    "Напитки",
    "Прочее",
)

DEMO_DISH_CATEGORIES = {
    "Борщ": "Супы",
    "Суп дня": "Супы",
    "Котлета с пюре": "Горячие блюда",
    "Паста с курицей": "Горячие блюда",
    "Овощной салат": "Салаты",
    "Салат с овощами": "Салаты",
    "Ролл с курицей": "Быстрые перекусы",
    "Сэндвич с курицей": "Быстрые перекусы",
    "Булочка с корицей": "Выпечка и десерты",
    "Капучино": "Напитки",
}
