import argparse
from pathlib import Path

from core.config import DATABASE_PATH
from core.database.connection import initialize_database, make_engine


def main() -> None:
    parser = argparse.ArgumentParser(description="Создать таблицы и заполнить справочник категорий")
    parser.add_argument("--db", type=Path, default=DATABASE_PATH, help="путь к SQLite")
    args = parser.parse_args()
    engine = make_engine(args.db)
    try:
        initialize_database(engine)
    finally:
        engine.dispose()
    print(f"База готова: {args.db.resolve()}")


if __name__ == "__main__":
    main()
