from collections import defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal

import pandas as pd
from sqlalchemy.orm import Session

from core._observations import validate_period
from core.database import repository as repo
from core.database.models import Production, Receipt

ZERO = Decimal("0")
DISH_COLUMNS = (
    "venue_id", "venue_name", "dish_id", "dish", "category", "units_sold",
    "receipt_count", "revenue", "weighted_price",
)
PRODUCTION_COLUMNS = (
    "venue_id", "venue_name", "dish_id", "dish", "date", "weekday", "has_data",
    "prepared_portions", "written_off_portions", "waste_rate", "production_cost", "writeoff_cost",
)


@dataclass(frozen=True, slots=True)
class SalesMetrics:
    receipt_count: int
    line_count: int
    units_sold: int
    revenue: Decimal | None
    average_receipt: Decimal | None
    average_service_minutes: Decimal | None
    service_receipt_count: int


def _sales_metrics(receipts: Iterable[Receipt], sales: pd.DataFrame) -> SalesMetrics:
    unique_receipts = {receipt.id: receipt for receipt in receipts}
    service = [
        receipt.service_minutes for receipt in unique_receipts.values()
        if receipt.service_minutes is not None
    ]
    revenue = sum((int(qty) * price for qty, price in zip(sales.quantity, sales.unit_price_rub)), ZERO)
    count = len(unique_receipts)
    return SalesMetrics(
        count, len(sales), sum(int(qty) for qty in sales.quantity),
        revenue if len(sales) else None,
        revenue / count if count and len(sales) else None,
        sum(service, ZERO) / len(service) if service else None,
        len(service),
    )


def calculate_metrics(
    session: Session, *, venue_ids: Iterable[int] | None = None,
    start: datetime | None = None, end: datetime | None = None,
) -> SalesMetrics:
    validate_period(start, end)
    filters = dict(venue_ids=None if venue_ids is None else list(venue_ids), start=start, end=end)
    return _sales_metrics(repo.get_receipts(session, **filters), repo.get_sales_dataframe(session, **filters))


def venue_statistics(
    session: Session, *, venue_ids: Iterable[int] | None = None,
    start: datetime | None = None, end: datetime | None = None,
) -> pd.DataFrame:
    validate_period(start, end)
    venues = repo.get_venues(session, venue_ids)
    filters = dict(venue_ids=[venue.id for venue in venues], start=start, end=end)
    receipts = defaultdict(list)
    for receipt in repo.get_receipts(session, **filters):
        receipts[receipt.venue_id].append(receipt)
    sales = repo.get_sales_dataframe(session, **filters)
    return pd.DataFrame([
        {"venue_id": venue.id, "venue_name": venue.name, **asdict(
            _sales_metrics(receipts[venue.id], sales.loc[sales.venue_id == venue.id])
        )}
        for venue in venues
    ], columns=["venue_id", "venue_name", *SalesMetrics.__dataclass_fields__])


def dish_sales(
    session: Session, *, venue_ids: Iterable[int] | None = None,
    start: datetime | None = None, end: datetime | None = None, sort_by: str = "units_sold",
) -> pd.DataFrame:
    validate_period(start, end)
    if sort_by not in {"units_sold", "revenue"}:
        raise ValueError("Сортируйте по units_sold или revenue")
    sales = repo.get_sales_dataframe(session, venue_ids=venue_ids, start=start, end=end)
    return _summarize_dishes(sales).sort_values(
        [sort_by, "venue_id", "dish_id"], ascending=[False, True, True], ignore_index=True,
    )


def _summarize_dishes(sales: pd.DataFrame) -> pd.DataFrame:
    records = []
    for (venue_id, dish_id), rows in sales.groupby(["venue_id", "dish_id"], sort=False):
        first = rows.iloc[0]
        units = sum(int(qty) for qty in rows.quantity)
        revenue = sum((int(qty) * price for qty, price in zip(rows.quantity, rows.unit_price_rub)), ZERO)
        records.append((
            venue_id, first.venue_name, dish_id, first.dish, first.category,
            units, rows.receipt_id.nunique(), revenue, revenue / units,
        ))
    return pd.DataFrame(records, columns=DISH_COLUMNS)


def production_statistics(
    session: Session, *, venue_ids: Iterable[int] | None = None,
    start: date | None = None, end: date | None = None, group_by: str = "venue",
) -> pd.DataFrame:
    if group_by not in {"venue", "dish", "date", "weekday"}:
        raise ValueError("Группировка должна быть venue, dish, date или weekday")
    if start is not None and end is not None and end <= start:
        raise ValueError("Конец периода должен быть позже начала")
    venues = repo.get_venues(session, venue_ids)
    names = {venue.id: venue.name for venue in venues}
    menu = {
        item.id: item
        for venue in venues for item in repo.get_menu(session, venue.id)
    }
    groups: dict[tuple, list[Production]] = defaultdict(list)
    for row in repo.get_production(session, venue_ids=names, start=start, end=end):
        item = menu[row.menu_item_id]
        dish = item.id if group_by == "dish" else None
        day = row.date if group_by == "date" else None
        weekday = row.date.weekday() if group_by == "weekday" else None
        groups[(item.venue_id, dish, day, weekday)].append(row)

    for venue_id in names.keys() - {key[0] for key in groups}:
        groups[(venue_id, None, None, None)] = []
    records = []
    for (venue_id, dish_id, day, weekday), rows in sorted(groups.items()):
        prepared = sum(row.prepared_portions for row in rows)
        written_off = sum(row.written_off_portions for row in rows)
        records.append((
            venue_id, names[venue_id], dish_id, menu[dish_id].name if dish_id is not None else None,
            day, weekday, bool(rows),
            prepared if rows else None, written_off if rows else None,
            Decimal(written_off) / prepared if prepared else None,
            sum((row.prepared_portions * row.unit_cost_rub for row in rows), ZERO) if rows else None,
            sum((row.written_off_portions * row.unit_cost_rub for row in rows), ZERO) if rows else None,
        ))
    frame = pd.DataFrame(records, columns=PRODUCTION_COLUMNS)
    return frame.astype({
        col: "Int64" for col in ("dish_id", "weekday", "prepared_portions", "written_off_portions")
    })
