from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from core.adapters import cafe_csv, cafeteria_csv, standard_csv
from core.adapters.cafeteria_csv import ProductionLine
from core.adapters.common import CsvFile, SaleLine
from core.config import DEMO_DISH_CATEGORIES, PREORDER_VENUE_TYPES, DemoSettings
from core.database.connection import verify_integrity
from core.database.models import (
    Campus, CampusVenue, Category, DataSource, DishSubstitute, ImportBatch, MenuItem,
    Production, Receipt, ReceiptItem, University, Venue,
)


@dataclass(frozen=True, slots=True)
class ImportResult:
    file: str
    rows: int
    skipped: bool = False
    receipts: int = 0
    receipt_items: int = 0
    production: int = 0
    substitutes: int = 0


@contextmanager
def import_transaction(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session, session.begin():
        # Serializes the duplicate check and the writes across SQLite importers.
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        yield session
        session.flush()
        verify_integrity(session)


def batch_exists(session: Session, info: CsvFile, scope: str) -> bool:
    return session.scalar(
        select(ImportBatch.id).where(
            ImportBatch.scope == scope, ImportBatch.file_hash == info.file_hash,
        )
    ) is not None


def record_batch(
    session: Session, info: CsvFile, scope: str, kind: str, venues: tuple[int, ...],
) -> None:
    imported_at = datetime.now(UTC).replace(tzinfo=None)
    session.add(ImportBatch(
        source_name=info.name, scope=scope, file_hash=info.file_hash,
        imported_at=imported_at, rows_count=info.rows_count,
    ))
    for venue_id in venues:
        source = session.scalar(select(DataSource).where(
            DataSource.venue_id == venue_id,
            DataSource.source_type == "csv",
            DataSource.name == kind,
        ))
        if source is None:
            source = DataSource(venue_id=venue_id, source_type="csv", name=kind)
            session.add(source)
        source.last_import_at = imported_at


def batch_scope(kind: str, venues: tuple[int, ...]) -> str:
    return kind + ":" + ",".join(str(venue_id) for venue_id in venues)


def venue_menu(session: Session, venue_id: int) -> dict[str, MenuItem]:
    return {
        dish.name: dish
        for dish in session.scalars(select(MenuItem).where(MenuItem.venue_id == venue_id))
    }


def import_sales(
    session: Session,
    info: CsvFile,
    sales: dict[int, list[SaleLine]],
    kind: str,
    categories: dict[str, int],
) -> ImportResult:
    venues = tuple(sorted(sales))
    scope = batch_scope(kind, venues)
    if batch_exists(session, info, scope):
        return ImportResult(info.name, info.rows_count, skipped=True)

    receipts = positions = 0
    for venue_id, lines in sales.items():
        added_receipts, added_positions = save_venue_sales(session, venue_id, lines, categories)
        receipts += added_receipts
        positions += added_positions
    record_batch(session, info, scope, kind, venues)
    return ImportResult(info.name, info.rows_count, receipts=receipts, receipt_items=positions)


def save_venue_sales(
    session: Session, venue_id: int, lines: list[SaleLine], categories: dict[str, int],
) -> tuple[int, int]:
    groups: dict[str, list[SaleLine]] = defaultdict(list)
    latest: dict[str, SaleLine] = {}
    for line in lines:
        groups[line.external_receipt_id].append(line)
        previous = latest.get(line.dish)
        if previous is None or line.datetime >= previous.datetime:
            latest[line.dish] = line

    menu = venue_menu(session, venue_id)
    for name, line in latest.items():
        if name not in menu:
            dish = MenuItem(venue_id=venue_id, name=name, category_id=categories.get(name))
            session.add(dish)
            menu[name] = dish
        if menu[name].current_price_rub is None:
            menu[name].current_price_rub = line.unit_price_rub
    session.flush()

    existing = existing_receipts(session, venue_id, list(groups))
    new_receipts: list[tuple[Receipt, list[SaleLine]]] = []
    for external_id, items in groups.items():
        first = items[0]
        receipt_metadata = (first.datetime, first.service_minutes)
        label = f"Заведение {venue_id}, чек {external_id!r}"
        if any((item.datetime, item.service_minutes) != receipt_metadata for item in items):
            raise ValueError(f"{label}: расходятся время покупки или время обслуживания")

        if external_id in existing:
            receipt, stored_lines = existing[external_id]
            incoming = Counter((menu[line.dish].id, line.quantity, line.unit_price_rub) for line in items)
            if (receipt.datetime, receipt.service_minutes) != receipt_metadata or stored_lines != incoming:
                raise ValueError(f"{label}: ранее сохранённый чек отличается от входного")
            continue

        receipt = Receipt(
            venue_id=venue_id, external_receipt_id=external_id,
            datetime=first.datetime, service_minutes=first.service_minutes,
        )
        session.add(receipt)
        new_receipts.append((receipt, items))
    session.flush()

    positions = [
        ReceiptItem(
            receipt_id=receipt.id, menu_item_id=menu[line.dish].id,
            quantity=line.quantity, unit_price_rub=line.unit_price_rub,
        )
        for receipt, items in new_receipts
        for line in items
    ]
    session.add_all(positions)
    return len(new_receipts), len(positions)


def existing_receipts(
    session: Session, venue_id: int, external_ids: list[str],
) -> dict[str, tuple[Receipt, Counter]]:
    known: dict[str, tuple[Receipt, Counter]] = {}
    for start in range(0, len(external_ids), 500):
        rows = session.execute(
            select(Receipt, ReceiptItem)
            .outerjoin(ReceiptItem, ReceiptItem.receipt_id == Receipt.id)
            .where(Receipt.venue_id == venue_id, Receipt.external_receipt_id.in_(external_ids[start:start + 500]))
        )
        for receipt, item in rows:
            if receipt.external_receipt_id not in known:
                known[receipt.external_receipt_id] = (receipt, Counter())
            if item is not None:
                known[receipt.external_receipt_id][1][(item.menu_item_id, item.quantity, item.unit_price_rub)] += 1
    return known


def import_production(
    session: Session, info: CsvFile, lines: list[ProductionLine], venue_id: int,
    categories: dict[str, int],
) -> ImportResult:
    kind = "cafeteria_production"
    scope = batch_scope(kind, (venue_id,))
    if batch_exists(session, info, scope):
        return ImportResult(info.name, info.rows_count, skipped=True)

    menu = venue_menu(session, venue_id)
    existing = {
        (row.menu_item_id, row.date): row
        for row in session.scalars(
            select(Production).join(MenuItem).where(MenuItem.venue_id == venue_id)
        )
    }
    added = 0
    seen = set()
    for line in sorted(lines, key=lambda row: row.date, reverse=True):
        key = (line.dish, line.date)
        if key in seen:
            raise ValueError(f"{info.name}: повторяется запись {line.dish!r} за {line.date}")
        seen.add(key)

        if line.dish not in menu:
            dish = MenuItem(venue_id=venue_id, name=line.dish, category_id=categories.get(line.dish))
            session.add(dish)
            session.flush()
            menu[line.dish] = dish
        dish = menu[line.dish]
        if dish.unit_cost_rub is None:
            dish.unit_cost_rub = line.unit_cost_rub

        values = {
            "writeoff_time": line.writeoff_time,
            "prepared_portions": line.prepared_portions,
            "written_off_portions": line.written_off_portions,
            "unit_cost_rub": line.unit_cost_rub,
        }
        previous = existing.get((dish.id, line.date))
        if previous is None:
            session.add(Production(menu_item_id=dish.id, date=line.date, **values))
            added += 1
        elif any(getattr(previous, name) != value for name, value in values.items()):
            raise ValueError(f"{info.name}: ранее сохранённая запись {line.dish!r} за {line.date} отличается")
    record_batch(session, info, scope, kind, (venue_id,))
    return ImportResult(info.name, info.rows_count, production=added)


def import_substitutes(
    session: Session, info: CsvFile, mapping: list[tuple[str, str]],
    cafeteria_id: int, cafe_ids: tuple[int, ...],
) -> ImportResult:
    kind = "menu_mapping"
    venues = (cafeteria_id, *sorted(cafe_ids))
    scope = batch_scope(kind, venues)
    if batch_exists(session, info, scope):
        return ImportResult(info.name, info.rows_count, skipped=True)
    if len(set(mapping)) != len(mapping):
        raise ValueError(f"{info.name}: повторяется соответствие блюд")
    if mapping and not cafe_ids:
        raise ValueError(f"{info.name}: для соответствий требуется хотя бы одно кафе")

    main_menu = venue_menu(session, cafeteria_id)
    existing = session.execute(
        select(DishSubstitute.dish_id, DishSubstitute.substitute_dish_id)
        .join(MenuItem, MenuItem.id == DishSubstitute.dish_id)
        .where(MenuItem.venue_id == cafeteria_id)
    )
    known = {(dish_id, substitute_id) for dish_id, substitute_id in existing}
    added = 0
    for cafe_id in cafe_ids:
        cafe_menu = venue_menu(session, cafe_id)
        for original, substitute in mapping:
            if original not in main_menu or substitute not in cafe_menu:
                raise ValueError(
                    f"{info.name}: не найдено соответствие {original!r} → {substitute!r} "
                    f"для кафе {cafe_id}"
                )
            pair = (main_menu[original].id, cafe_menu[substitute].id)
            if pair not in known:
                session.add(DishSubstitute(dish_id=pair[0], substitute_dish_id=pair[1]))
                known.add(pair)
                added += 1
    record_batch(session, info, scope, kind, venues)
    return ImportResult(info.name, info.rows_count, substitutes=added)


def demo_campus(session: Session, settings: DemoSettings) -> Campus:
    university = session.scalar(select(University).where(University.name == settings.university))
    if university is None:
        university = University(name=settings.university)
        session.add(university)
        session.flush()
    campus = session.scalar(select(Campus).where(
        Campus.university_id == university.id, Campus.name == settings.campus,
    ))
    if campus is None:
        campus = Campus(university_id=university.id, name=settings.campus)
        session.add(campus)
        session.flush()
    return campus


def demo_venue(session: Session, campus_id: int, name: str, venue_type: str) -> int:
    matches = list(session.scalars(
        select(Venue.id).join(CampusVenue).where(
            CampusVenue.campus_id == campus_id, Venue.name == name, Venue.type == venue_type,
        )
    ))
    if len(matches) > 1:
        raise ValueError(f"Кампус {campus_id}: несколько заведений с именем {name!r} и типом {venue_type}")
    if matches:
        return matches[0]

    venue = Venue(
        name=name, type=venue_type,
        ownership_type="university" if venue_type == "cafeteria" else "unknown",
        supports_preorders=venue_type in PREORDER_VENUE_TYPES,
    )
    session.add(venue)
    session.flush()
    session.add(CampusVenue(campus_id=campus_id, venue_id=venue.id))
    return venue.id


def import_demo(
    engine: Engine, dataset_dir: Path, settings: DemoSettings = DemoSettings(),
) -> tuple[ImportResult, ...]:
    cafeteria_info, cafeteria = cafeteria_csv.read_sales(dataset_dir / cafeteria_csv.SALES_FILENAME)
    cafe_info, cafes = cafe_csv.read_sales(dataset_dir / cafe_csv.FILENAME)
    production_info, production = cafeteria_csv.read_production(dataset_dir / cafeteria_csv.PRODUCTION_FILENAME)
    mapping_info, mapping = cafeteria_csv.read_mapping(dataset_dir / cafeteria_csv.MAPPING_FILENAME)

    with import_transaction(engine) as session:
        campus = demo_campus(session, settings)
        cafeteria_id = demo_venue(session, campus.id, settings.cafeteria, "cafeteria")
        cafe_sales = {
            demo_venue(session, campus.id, name, "cafe"): lines
            for name, lines in sorted(cafes.items())
        }
        category_ids = dict(session.execute(select(Category.name, Category.id)).all())
        categories = {
            dish: category_ids[category] for dish, category in DEMO_DISH_CATEGORIES.items()
        }
        results = (
            import_sales(session, cafeteria_info, {cafeteria_id: cafeteria}, "cafeteria_sales", categories),
            import_sales(session, cafe_info, cafe_sales, "cafe_sales", categories),
            import_production(session, production_info, production, cafeteria_id, categories),
            import_substitutes(session, mapping_info, mapping, cafeteria_id, tuple(cafe_sales)),
        )
    return results


def import_standard(engine: Engine, path: Path, venue_id: int) -> ImportResult:
    info, lines = standard_csv.read_sales(path)
    with import_transaction(engine) as session:
        venue = session.get(Venue, venue_id)
        if venue is None or venue.is_archived:
            raise ValueError(f"Заведение с id={venue_id} не зарегистрировано")
        result = import_sales(session, info, {venue_id: lines}, "standard_sales", {})
    return result
