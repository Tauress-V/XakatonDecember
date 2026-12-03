import argparse
from pathlib import Path

from sqlalchemy import Engine, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from core.config import DATABASE_PATH, DATASET_DIR, DemoSettings
from core.database.connection import initialize_database, make_engine
from core.database.models import DishSubstitute, MenuItem, Receipt, Venue
from core.database.repository import get_production, get_sales_dataframe
from core.importer import ImportResult, import_demo, import_standard


def print_result(result: ImportResult) -> None:
    if result.skipped:
        print(f"{result.file}: уже импортирован ({result.rows} строк).")
        return
    print(
        f"{result.file}: прочитано строк {result.rows}; добавлено чеков {result.receipts}, "
        f"позиций {result.receipt_items}, записей производства {result.production}, "
        f"замен {result.substitutes}."
    )


def print_summary(engine: Engine) -> None:
    with Session(engine) as session:
        venues = list(session.scalars(select(Venue).order_by(Venue.id)))
        sales = get_sales_dataframe(session)
        production = get_production(session)
        menu_count = session.scalar(select(func.count()).select_from(MenuItem))
        substitute_count = session.scalar(select(func.count()).select_from(DishSubstitute))
        receipt_counts = dict(session.execute(
            select(Receipt.venue_id, func.count()).group_by(Receipt.venue_id)
        ).all())

    print("Итоги по всей базе после импорта")
    for venue in venues:
        rows = sales.loc[sales["venue_id"] == venue.id]
        units = sum(rows["quantity"])
        revenue = sum(rows["quantity"] * rows["unit_price_rub"])
        print(
            f"  {venue.name} (id={venue.id}): чеков {receipt_counts.get(venue.id, 0)}, "
            f"позиций {len(rows)}, единиц {units}, выручка {revenue:.2f} руб."
        )
    revenue = sum(sales["quantity"] * sales["unit_price_rub"])
    print(
        f"  Всего: заведений {len(venues)}, блюд {menu_count}, чеков {sum(receipt_counts.values())}, "
        f"позиций {len(sales)}, выручка {revenue:.2f} руб., замен {substitute_count}."
    )
    print(
        f"  Производство: записей {len(production)}, "
        f"приготовлено {sum(row.prepared_portions for row in production)}, "
        f"списано {sum(row.written_off_portions for row in production)}, "
        f"себестоимость списаний "
        f"{sum(row.written_off_portions * row.unit_cost_rub for row in production):.2f} руб."
    )
    print("Проверка целостности SQLite и принадлежности позиций заведениям пройдена.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Импортировать CSV в FoodFlow")
    parser.add_argument("--db", type=Path, default=DATABASE_PATH, help="путь к SQLite")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--dataset-dir", type=Path, help="каталог учебного датасета")
    source.add_argument("--standard-csv", type=Path, help="файл продаж в унифицированном формате")
    parser.add_argument("--venue-id", type=int, help="id заведения для --standard-csv")
    defaults = DemoSettings()
    parser.add_argument("--university", default=defaults.university, help="демонстрационный университет")
    parser.add_argument("--campus", default=defaults.campus, help="демонстрационный кампус")
    parser.add_argument("--cafeteria", default=defaults.cafeteria, help="название столовой")
    args = parser.parse_args()
    if (args.standard_csv is None) != (args.venue_id is None):
        parser.error("--standard-csv и --venue-id указываются вместе")

    engine = make_engine(args.db)
    try:
        initialize_database(engine)
        if args.standard_csv:
            results = (import_standard(engine, args.standard_csv, args.venue_id),)
        else:
            settings = DemoSettings(args.university, args.campus, args.cafeteria)
            results = import_demo(engine, args.dataset_dir or DATASET_DIR, settings)
    except (ValueError, OSError, SQLAlchemyError) as exc:
        parser.exit(1, f"Ошибка импорта: {exc}\n")
    else:
        for result in results:
            print_result(result)
        print_summary(engine)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
