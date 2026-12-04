import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database.models import Category, MenuItem

PREFERENCES = {
    "any": "Без разницы",
    "lunch": "Полноценный обед",
    "snack": "Перекус",
    "coffee": "Кофе",
}
COFFEE_NAME = re.compile(
    r"\b(кофе|капучино|латте|эспрессо|американо|флэт\s*уайт|раф|мокка|coffee|latte|cappuccino|espresso|americano)\b",
    re.IGNORECASE,
)
SNACK_CATEGORIES = {"Салаты", "Быстрые перекусы", "Выпечка и десерты"}


@dataclass(frozen=True, slots=True)
class LunchOffer:
    venue_id: int
    venue_name: str
    item_ids: tuple[int, ...]
    name: str
    price: Decimal


def menu_offers(
    session: Session, venues: dict[int, str], preference: str = "any", budget: Decimal | None = None,
    *, category_id: int | None = None,
) -> dict[int, list[LunchOffer]]:
    if preference not in PREFERENCES or (budget is not None and budget < 0):
        raise ValueError("Проверьте формат обеда и бюджет.")
    query = (
        select(MenuItem, Category.name)
        .outerjoin(Category, MenuItem.category_id == Category.id)
        .where(MenuItem.venue_id.in_(venues), MenuItem.is_active, MenuItem.current_price_rub.is_not(None))
        .order_by(MenuItem.id)
    )
    if budget is not None:
        query = query.where(MenuItem.current_price_rub <= budget)
    if category_id is not None:
        query = query.where(MenuItem.category_id == category_id)
    offers = defaultdict(list)
    soups = defaultdict(list)
    sides = defaultdict(list)
    for item, category in session.execute(query):
        option = LunchOffer(item.venue_id, venues[item.venue_id], (item.id,), item.name, item.current_price_rub)
        if preference == "lunch":
            if category == "Горячие блюда":
                offers[item.venue_id].append(option)
            elif category == "Супы":
                soups[item.venue_id].append(option)
            elif category in {"Салаты", "Быстрые перекусы"}:
                sides[item.venue_id].append(option)
            continue
        if (
            preference == "any"
            or (preference == "snack" and category in SNACK_CATEGORIES)
            or (preference == "coffee" and category == "Напитки" and COFFEE_NAME.search(item.name))
        ):
            offers[item.venue_id].append(option)
    for venue_id, starters in soups.items():
        for soup in starters:
            for side in sides[venue_id]:
                if budget is None or soup.price + side.price <= budget:
                    offers[venue_id].append(LunchOffer(
                        venue_id, soup.venue_name, soup.item_ids + side.item_ids,
                        f"{soup.name} + {side.name}", soup.price + side.price,
                    ))
    return {
        venue_id: sorted(dishes, key=lambda dish: (dish.price, dish.name, dish.item_ids))
        for venue_id, dishes in offers.items()
    }
