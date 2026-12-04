from collections import Counter
from collections.abc import Iterable
from datetime import UTC, date, datetime, time
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from core.config import campus_now
from core.database import repository as repo
from core.database.connection import lock_for_write
from core.database.models import Order, OrderStatus, Venue

MAX_QUANTITY = 2**63 - 1


class OrderError(ValueError):
    """Ошибка входных данных или перехода статуса."""


class OrderNotFoundError(OrderError):
    """Заказ с указанным ID отсутствует."""


def _local_now() -> datetime:
    return campus_now()


def _validate_date(value: date) -> None:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise OrderError("Дата получения должна быть объектом date")


def _check_pickup(venue: Venue, day: date, pickup: time | None) -> None:
    _validate_date(day)
    if pickup is not None and (not isinstance(pickup, time) or pickup.tzinfo is not None):
        raise OrderError("Время получения должно быть объектом time без часового пояса")
    now = _local_now()
    if day < now.date() or (pickup is not None and datetime.combine(day, pickup) < now):
        raise OrderError("Получение заказа нельзя назначить в прошлом")
    opening, closing = venue.opening_time, venue.closing_time
    if pickup is None or opening is None or closing is None:
        return
    if opening == closing:
        raise OrderError("Уточните часы работы заведения")
    available = opening <= pickup < closing if opening < closing else pickup >= opening or pickup < closing
    if not available:
        raise OrderError("В указанное время заведение закрыто")


def create_order(
    session: Session, *, venue_id: int, dish_id: int, customer_name: str, quantity: int,
    pickup_date: date, pickup_time: time | None = None,
) -> Order:
    lock_for_write(session)
    venue = session.get(Venue, venue_id, populate_existing=True)
    if venue is None or venue.is_archived or not venue.is_active:
        raise OrderError("Заведение не найдено или неактивно")
    if not venue.supports_preorders:
        raise OrderError("Заведение не принимает предзаказы")
    item = repo.get_menu_item(session, dish_id)
    if item is None or not item.is_active:
        raise OrderError("Блюдо не найдено или неактивно")
    if item.venue_id != venue.id:
        raise OrderError("Блюдо принадлежит другому заведению")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= MAX_QUANTITY:
        raise OrderError("Укажите положительное целочисленное количество порций в диапазоне SQLite")
    if not isinstance(customer_name, str) or not customer_name.strip():
        raise OrderError("Укажите имя или демонстрационный идентификатор заказчика")
    price = item.current_price_rub
    if price is None:
        raise OrderError("Для блюда не задана цена")
    price = Decimal(str(price))
    if not price.is_finite() or not 0 <= price < 10**10:
        raise OrderError("Цена блюда выходит за допустимый диапазон")
    _check_pickup(venue, pickup_date, pickup_time)
    order = Order(
        venue_id=venue.id, menu_item_id=item.id, customer_name=customer_name.strip(),
        quantity=quantity, unit_price_rub=price.quantize(Decimal("0.01")),
        pickup_date=pickup_date, pickup_time=pickup_time,
        created_at=datetime.now(UTC).replace(tzinfo=None), status=OrderStatus.PENDING,
    )
    session.add(order)
    session.flush()
    return order


def get_orders(
    session: Session, *, venue_ids: Iterable[int] | None = None, pickup_date: date | None = None,
    status: OrderStatus | str | None = None, customer_name: str | None = None,
) -> list[Order]:
    query = select(Order)
    if venue_ids is not None:
        query = query.where(Order.venue_id.in_([int(venue_id) for venue_id in venue_ids]))
    if pickup_date is not None:
        _validate_date(pickup_date)
        query = query.where(Order.pickup_date == pickup_date)
    if status is not None:
        try:
            value = OrderStatus(status)
        except ValueError as exc:
            raise OrderError("Неизвестный статус заказа") from exc
        query = query.where(Order.status == value)
    if customer_name is not None:
        if not isinstance(customer_name, str):
            raise OrderError("Имя заказчика должно быть строкой")
        query = query.where(Order.customer_name == customer_name.strip())
    return list(session.scalars(query.order_by(Order.pickup_date, Order.pickup_time, Order.id)))


def get_order(session: Session, order_id: int) -> Order | None:
    return session.get(Order, order_id)


def _transition(
    session: Session, order_id: int, target: OrderStatus, allowed: tuple[OrderStatus, ...],
) -> Order:
    # The status predicate makes overlapping updates conditional in SQLite itself.
    session.execute(
        update(Order).where(Order.id == order_id, Order.status.in_(allowed)).values(status=target),
        execution_options={"synchronize_session": False},
    )
    order = session.get(Order, order_id, populate_existing=True)
    if order is None:
        raise OrderNotFoundError(f"Заказ №{order_id} не найден")
    if order.status != target:
        raise OrderError(f"Заказ №{order_id}: переход из {order.status} в {target} недопустим")
    return order


def confirm_order(session: Session, order_id: int) -> Order:
    return _transition(session, order_id, OrderStatus.CONFIRMED, (OrderStatus.PENDING,))


def cancel_order(session: Session, order_id: int) -> Order:
    return _transition(session, order_id, OrderStatus.CANCELLED, (OrderStatus.PENDING, OrderStatus.CONFIRMED))


def complete_order(session: Session, order_id: int) -> Order:
    return _transition(session, order_id, OrderStatus.COMPLETED, (OrderStatus.CONFIRMED,))


def _reservations(pickup_date: date):
    _validate_date(pickup_date)
    return select(Order.menu_item_id, Order.quantity).where(
        Order.pickup_date == pickup_date, Order.status == OrderStatus.CONFIRMED,
    )


def get_reserved_portions(session: Session, dish_id: int, pickup_date: date) -> int:
    rows = session.execute(_reservations(pickup_date).where(Order.menu_item_id == dish_id))
    return sum(quantity for _, quantity in rows)


def get_reserved_portions_by_venue(session: Session, venue_id: int, pickup_date: date) -> dict[int, int]:
    totals: Counter[int] = Counter()
    for dish_id, quantity in session.execute(_reservations(pickup_date).where(Order.venue_id == venue_id)):
        totals[dish_id] += quantity
    return dict(totals)
