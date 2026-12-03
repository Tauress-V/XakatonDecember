import pytest
from sqlalchemy.orm import Session

from core.config import DATASET_DIR
from core.database.connection import initialize_database, make_engine
from core.database.models import Receipt
from core.importer import import_demo


@pytest.fixture
def engine(tmp_path):
    database = make_engine(tmp_path / "test.sqlite3")
    initialize_database(database)
    try:
        yield database
    finally:
        database.dispose()


@pytest.fixture
def demo_engine(engine):
    import_demo(engine, DATASET_DIR)
    return engine


@pytest.fixture
def session(engine):
    with Session(engine) as database, database.begin():
        yield database


@pytest.fixture
def add_receipts(session):
    def insert(venue_id, stamp, count, *, service=None):
        receipts = [
            Receipt(
                venue_id=venue_id, datetime=stamp,
                external_receipt_id=f"{stamp.isoformat()}-{index}", service_minutes=service,
            )
            for index in range(count)
        ]
        session.add_all(receipts)
        session.flush()
        return receipts
    return insert
