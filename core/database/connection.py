from pathlib import Path

from sqlalchemy import URL, Engine, create_engine, event, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from core.config import CATEGORIES, DATABASE_PATH, DEMO_SALES_HASHES, PREORDER_VENUE_TYPES
from core.database.models import Base, Category, DataSource, MenuItem, Receipt, ReceiptItem, Venue

DATABASE_SCHEMA_VERSION = 2


def make_engine(database: str | Path = DATABASE_PATH) -> Engine:
    if database != ":memory:":
        database = Path(database).resolve()
        database.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(URL.create("sqlite", database=str(database)))

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record):
        cursor = connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()

    return engine


def initialize_database(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        Base.metadata.create_all(connection)
        columns = {row.name for row in connection.exec_driver_sql("PRAGMA table_info(venues)")}
        if "recommendations_paused" not in columns:
            connection.exec_driver_sql(
                "ALTER TABLE venues ADD COLUMN recommendations_paused BOOLEAN NOT NULL DEFAULT 0"
            )
        if "is_archived" not in columns:
            connection.exec_driver_sql("ALTER TABLE venues ADD COLUMN is_archived BOOLEAN NOT NULL DEFAULT 0")
        version = connection.exec_driver_sql("PRAGMA user_version").scalar_one()
        if version == 0:
            # Upgrade demo data once so later changes in the venue settings are retained.
            demo_venues = select(DataSource.venue_id).where(DataSource.name.in_(DEMO_SALES_HASHES.values()))
            connection.execute(
                update(Venue).where(Venue.id.in_(demo_venues), Venue.type.in_(PREORDER_VENUE_TYPES))
                .values(supports_preorders=True)
            )
        if version < DATABASE_SCHEMA_VERSION:
            connection.exec_driver_sql(f"PRAGMA user_version = {DATABASE_SCHEMA_VERSION}")
        connection.execute(
            insert(Category).on_conflict_do_nothing(index_elements=[Category.name]),
            [{"name": name} for name in CATEGORIES],
        )


def lock_for_write(session: Session) -> None:
    """Заблокировать другие записи до завершения транзакции с проверкой перед записью."""
    connection = session.connection()
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def verify_integrity(session: Session) -> None:
    foreign_key_violation = session.connection().exec_driver_sql("PRAGMA foreign_key_check").first()
    if foreign_key_violation:
        raise ValueError(f"Нарушена внешняя ссылка: {tuple(foreign_key_violation)}")

    mismatched_item = session.scalar(
        select(ReceiptItem.id)
        .join(Receipt, Receipt.id == ReceiptItem.receipt_id)
        .join(MenuItem, MenuItem.id == ReceiptItem.menu_item_id)
        .where(Receipt.venue_id != MenuItem.venue_id)
        .limit(1)
    )
    if mismatched_item is not None:
        raise ValueError(f"Блюдо и чек позиции {mismatched_item} относятся к разным заведениям")
