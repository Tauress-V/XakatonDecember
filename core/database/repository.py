from collections.abc import Iterable
from datetime import date, datetime
from typing import Any

import pandas as pd
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from core.config import PREORDER_VENUE_TYPES, campus_now
from core.database.connection import lock_for_write
from core.database.models import (
    Campus, CampusVenue, Category, DishSubstitute, ImportBatch, IssuedRecommendation, LunchRecommendation,
    MenuItem, Order, OrderStatus, Production, Receipt, ReceiptItem, University, Venue,
)

VENUE_SETTINGS = {
    "name", "type", "ownership_type", "address", "capacity_per_hour", "opening_time",
    "closing_time", "supports_preorders", "is_active", "recommendations_paused",
}
MENU_SETTINGS = {
    "batch_size", "batch_unit", "cooking_minutes", "unit_cost_rub", "current_price_rub",
}
SALES_COLUMNS = (
    "venue_id", "venue_name", "receipt_id", "datetime", "dish_id", "dish", "category",
    "quantity", "unit_price_rub", "service_minutes",
)


def get_universities(session: Session) -> list[University]:
    return list(session.scalars(select(University).order_by(University.name, University.id)))


def get_campuses(session: Session, university_id: int) -> list[Campus]:
    return list(session.scalars(
        select(Campus).where(Campus.university_id == university_id).order_by(Campus.name, Campus.id)
    ))


def get_campus_venues(session: Session, campus_id: int) -> list[Venue]:
    return list(session.scalars(
        select(Venue).join(CampusVenue).where(CampusVenue.campus_id == campus_id, Venue.is_archived.is_(False))
        .order_by(Venue.name, Venue.id)
    ))


def get_venue(session: Session, venue_id: int) -> Venue | None:
    return session.get(Venue, venue_id)


def get_venues(session: Session, venue_ids: Iterable[int] | None = None) -> list[Venue]:
    query = select(Venue).where(Venue.is_archived.is_(False))
    if venue_ids is not None:
        query = query.where(Venue.id.in_([int(venue_id) for venue_id in venue_ids]))
    return list(session.scalars(query.order_by(Venue.id)))


def get_import_batches(session: Session, file_hashes: Iterable[str]) -> list[ImportBatch]:
    return list(session.scalars(select(ImportBatch).where(ImportBatch.file_hash.in_(list(file_hashes)))))


def add_venue(
    session: Session, *, name: str, venue_type: str, ownership_type: str = "unknown",
    campus_ids: Iterable[int] = (),
) -> Venue:
    name = name.strip()
    if not name:
        raise ValueError("Требуется название заведения")
    venue = Venue(
        name=name, type=venue_type, ownership_type=ownership_type,
        supports_preorders=venue_type in PREORDER_VENUE_TYPES,
    )
    session.add(venue)
    session.flush()
    session.add_all(
        CampusVenue(campus_id=campus_id, venue_id=venue.id) for campus_id in set(campus_ids)
    )
    session.flush()
    return venue


def archive_venue(session: Session, venue_id: int) -> None:
    lock_for_write(session)
    venue = session.get(Venue, venue_id, populate_existing=True)
    if venue is None or venue.is_archived:
        raise LookupError("Заведение уже удалено или не найдено.")
    open_order = session.scalar(select(Order.id).where(
        Order.venue_id == venue_id, Order.status.in_((OrderStatus.PENDING, OrderStatus.CONFIRMED)),
    ).limit(1))
    if open_order is not None:
        raise ValueError("Сначала выдайте или отмените все незакрытые предзаказы этого заведения.")
    venue.is_archived = True
    venue.is_active = False
    # Clear offers for visits whose 15-minute interval has not ended.
    now = campus_now()
    current_slot = now.replace(minute=(now.minute // 15) * 15, second=0, microsecond=0)
    for model in (IssuedRecommendation, LunchRecommendation):
        session.execute(delete(model).where(model.venue_id == venue_id, model.slot >= current_slot))
    session.flush()


def get_menu(session: Session, venue_id: int) -> list[MenuItem]:
    return list(session.scalars(
        select(MenuItem).where(MenuItem.venue_id == venue_id).order_by(MenuItem.name, MenuItem.id)
    ))


def get_menu_item(session: Session, dish_id: int) -> MenuItem | None:
    return session.get(MenuItem, dish_id)


def _filter_sales(statement, venue_ids, start, end):
    if venue_ids is not None:
        statement = statement.where(Receipt.venue_id.in_([int(venue_id) for venue_id in venue_ids]))
    if start is not None:
        statement = statement.where(Receipt.datetime >= start)
    if end is not None:
        statement = statement.where(Receipt.datetime < end)
    return statement


def get_receipts(
    session: Session, *, venue_ids: Iterable[int] | None = None,
    start: datetime | None = None, end: datetime | None = None,
) -> list[Receipt]:
    query = _filter_sales(select(Receipt), venue_ids, start, end)
    return list(session.scalars(query.order_by(Receipt.datetime, Receipt.id)))


def get_receipt_items(
    session: Session, *, venue_ids: Iterable[int] | None = None,
    start: datetime | None = None, end: datetime | None = None,
) -> list[ReceiptItem]:
    query = _filter_sales(select(ReceiptItem).join(Receipt), venue_ids, start, end)
    return list(session.scalars(query.order_by(Receipt.datetime, Receipt.id, ReceiptItem.id)))


def get_production(
    session: Session, *, venue_ids: Iterable[int] | None = None,
    start: date | None = None, end: date | None = None,
) -> list[Production]:
    query = select(Production).join(MenuItem)
    if venue_ids is not None:
        query = query.where(MenuItem.venue_id.in_([int(venue_id) for venue_id in venue_ids]))
    if start is not None:
        query = query.where(Production.date >= start)
    if end is not None:
        query = query.where(Production.date < end)
    return list(session.scalars(query.order_by(Production.date, Production.menu_item_id)))


def get_dish_substitutes(session: Session, dish_id: int) -> list[MenuItem]:
    return list(session.scalars(
        select(MenuItem)
        .join(DishSubstitute, DishSubstitute.substitute_dish_id == MenuItem.id)
        .where(DishSubstitute.dish_id == dish_id)
        .order_by(MenuItem.venue_id, MenuItem.id)
    ))


def _update_settings(session: Session, entity, fields: set[str], changes: dict[str, Any]):
    unknown_fields = changes.keys() - fields
    if unknown_fields:
        raise ValueError(f"Недопустимые поля: {', '.join(sorted(unknown_fields))}")
    if entity is None:
        raise LookupError("Запись не найдена")
    for name, value in changes.items():
        setattr(entity, name, value)
    session.flush()
    return entity


def update_venue_settings(session: Session, venue_id: int, **changes: Any) -> Venue:
    if "name" in changes:
        changes["name"] = changes["name"].strip()
        if not changes["name"]:
            raise ValueError("Требуется название заведения")
    return _update_settings(session, get_venue(session, venue_id), VENUE_SETTINGS, changes)


def update_menu_item_settings(session: Session, dish_id: int, **changes: Any) -> MenuItem:
    return _update_settings(session, session.get(MenuItem, dish_id), MENU_SETTINGS, changes)


def get_sales_dataframe(
    session: Session, *, venue_ids: Iterable[int] | None = None,
    start: datetime | None = None, end: datetime | None = None,
) -> pd.DataFrame:
    """Одна строка на позицию чека. receipt_id — внутренний ключ receipts.id."""
    query = (
        select(
            Venue.id, Venue.name, Receipt.id, Receipt.datetime, MenuItem.id,
            MenuItem.name, Category.name, ReceiptItem.quantity, ReceiptItem.unit_price_rub,
            Receipt.service_minutes,
        )
        .select_from(ReceiptItem)
        .join(Receipt, Receipt.id == ReceiptItem.receipt_id)
        .join(Venue, Venue.id == Receipt.venue_id)
        .join(MenuItem, MenuItem.id == ReceiptItem.menu_item_id)
        .outerjoin(Category, Category.id == MenuItem.category_id)
    )
    query = _filter_sales(query, venue_ids, start, end).order_by(
        Receipt.datetime, Receipt.id, ReceiptItem.id,
    )
    return pd.DataFrame.from_records(session.execute(query).all(), columns=SALES_COLUMNS)
