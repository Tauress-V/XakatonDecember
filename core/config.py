from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
DATASET_DIR = ROOT_DIR / "data" / "raw"
DATABASE_PATH = ROOT_DIR / "data" / "processed" / "foodflow.sqlite3"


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
