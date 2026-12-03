import pytest

from core.database.connection import initialize_database, make_engine


@pytest.fixture
def engine(tmp_path):
    database = make_engine(tmp_path / "test.sqlite3")
    initialize_database(database)
    try:
        yield database
    finally:
        database.dispose()
