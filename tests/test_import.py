import shutil
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.adapters.cafeteria_csv import MAPPING_FILENAME, PRODUCTION_FILENAME, read_production
from core.config import DATASET_DIR
from core.database import repository as repo
from core.database.connection import verify_integrity
from core.database.models import DataSource, DishSubstitute, ImportBatch, MenuItem, Receipt, Venue
from core.importer import import_demo, import_standard

SALES_HEADER = "receipt_id,datetime,dish,quantity,unit_price_rub"
SAMPLE_ROW = "0001,2026-11-30 11:15:00,Какао,1,120.50"


def csv_file(path: Path, *rows: str, header: str = SALES_HEADER) -> Path:
    path.write_text("\n".join((header, *rows)) + "\n", encoding="utf-8")
    return path


def create_venue(engine, name="Буфет"):
    with Session(engine) as session, session.begin():
        return repo.add_venue(session, name=name, venue_type="buffet").id


def dataset_snapshot(engine):
    with Session(engine) as session:
        verify_integrity(session)
        production = repo.get_production(session)
        return (
            len(list(session.scalars(select(Venue)))),
            session.scalar(select(func.count()).select_from(MenuItem)),
            len(repo.get_receipts(session)),
            len(production),
            session.scalar(select(func.count()).select_from(DishSubstitute)),
            sum(row.prepared_portions for row in production),
            sum(row.written_off_portions for row in production),
            sum(row.unit_cost_rub * row.written_off_portions for row in production),
            session.scalar(select(func.count()).select_from(ImportBatch)),
            repo.get_sales_dataframe(session),
        )


def test_demo_import_counts_finances_and_repeat(engine):
    first = import_demo(engine, DATASET_DIR)
    assert [result.rows for result in first] == [1184, 1144, 60, 4]
    assert not any(result.skipped for result in first)
    *counts, sales = dataset_snapshot(engine)
    assert counts == [3, 16, 2093, 60, 8, 1681, 449, 34812, 4]
    assert len(sales) == 2328
    assert sales["receipt_id"].nunique() == 2093
    assert sum(sales.quantity * sales.unit_price_rub) == 395853

    sut = sales[sales.venue_name == "Университетская столовая"]
    entry = sales[sales.venue_name == "Кафе у входа"]
    coffee = sales[sales.venue_name == "Кофейня в корпусе Б"]
    cafes = sales[sales.venue_id != sut.venue_id.iloc[0]]
    assert sut.receipt_id.nunique() == 1084
    assert entry.receipt_id.nunique() == 543
    assert coffee.receipt_id.nunique() == 466
    assert (len(sut), len(cafes)) == (1184, 1144)
    assert (sut.quantity.sum(), cafes.quantity.sum()) == (1232, 1173)
    assert sum(sut.quantity * sut.unit_price_rub) == 191102
    assert sum(cafes.quantity * cafes.unit_price_rub) == 204751
    assert sut.service_minutes.notna().all()
    assert cafes.service_minutes.isna().all()
    with Session(engine) as session:
        assert repo.get_production(session, venue_ids=list(cafes.venue_id.unique())) == []
        assert all(
            venue.capacity_per_hour is venue.opening_time is venue.closing_time is None
            for venue in session.scalars(select(Venue))
        )
        assert all(
            item.unit_cost_rub is None and item.category_id is not None
            for item in session.scalars(select(MenuItem).where(MenuItem.venue_id != int(sut.venue_id.iloc[0])))
        )
        sources = list(session.scalars(select(DataSource)))
        assert len(sources) == 7
        assert all(source.last_import_at is not None and source.source_type == "csv" for source in sources)

    assert all(result.skipped for result in import_demo(engine, DATASET_DIR))
    *repeated_counts, repeated_sales = dataset_snapshot(engine)
    assert repeated_counts == counts
    assert repeated_sales.equals(sales)


def test_demo_venues_accept_preorders_and_reimport_keeps_settings(demo_engine):
    with Session(demo_engine) as session, session.begin():
        venues = {venue.name: venue for venue in repo.get_venues(session)}
        assert all(venue.supports_preorders for venue in venues.values())
        coffee_shop = venues["Кофейня в корпусе Б"]
        repo.update_venue_settings(session, coffee_shop.id, supports_preorders=False)

    import_demo(demo_engine, DATASET_DIR)
    with Session(demo_engine) as session:
        assert [venue.name for venue in repo.get_venues(session) if not venue.supports_preorders] == [
            "Кофейня в корпусе Б",
        ]


def test_standard_import_preserves_duplicates_and_scopes_ids(engine, tmp_path):
    first_id = create_venue(engine)
    second_id = create_venue(engine, "Второй буфет")
    source = csv_file(tmp_path / "sales.csv", SAMPLE_ROW, SAMPLE_ROW)
    assert import_standard(engine, source, first_id).receipt_items == 2
    renamed = tmp_path / "renamed.csv"
    shutil.copyfile(source, renamed)
    assert import_standard(engine, renamed, first_id).skipped
    assert import_standard(engine, source, second_id).receipt_items == 2

    # Разные байты, тот же полный чек. Новые чеки из файла добавляются.
    another_row = "0002,2026-11-30 11:20:00,Какао,2,125.25"
    combined = csv_file(
        tmp_path / "combined.csv", SAMPLE_ROW + ",", another_row + ",0", SAMPLE_ROW + ",",
        header=SALES_HEADER + ",service_minutes",
    )
    result = import_standard(engine, combined, first_id)
    assert (result.receipts, result.receipt_items) == (1, 1)
    with Session(engine) as session:
        first_sales = repo.get_sales_dataframe(session, venue_ids=[first_id])
        second_sales = repo.get_sales_dataframe(session, venue_ids=[second_id])
        assert len(first_sales) == 3
        assert len(second_sales) == 2
        assert first_sales.receipt_id.nunique() == 2
        assert second_sales.receipt_id.nunique() == 1
        assert set(first_sales.receipt_id).isdisjoint(second_sales.receipt_id)
        assert sum(first_sales.quantity * first_sales.unit_price_rub) == Decimal("491.50")
        assert first_sales.service_minutes.iloc[-1] == 0
        assert first_sales.category.isna().all()
        item, = repo.get_menu(session, first_id)
        assert item.current_price_rub == Decimal("120.50")
        assert item.unit_cost_rub is None
        assert {receipt.external_receipt_id for receipt in repo.get_receipts(session)} == {"0001", "0002"}


def test_standard_conflict_rolls_back_menu_and_batch(engine, tmp_path):
    venue_id = create_venue(engine)
    source = csv_file(tmp_path / "sales.csv", SAMPLE_ROW, SAMPLE_ROW)
    import_standard(engine, source, venue_id)
    conflict = csv_file(
        tmp_path / "conflict.csv", "0002,2026-11-30 11:20:00,Новое блюдо,1,25", SAMPLE_ROW,
    )
    with pytest.raises(ValueError, match="сохранённый чек отличается"):
        import_standard(engine, conflict, venue_id)
    with Session(engine) as session:
        assert len(repo.get_menu(session, venue_id)) == 1
        assert len(repo.get_receipts(session)) == 1
        assert len(repo.get_receipt_items(session)) == 2
        assert session.scalar(select(func.count()).select_from(ImportBatch)) == 1


def test_demo_rolls_back_on_missing_substitute(engine, tmp_path):
    dataset = tmp_path / "raw"
    shutil.copytree(DATASET_DIR, dataset)
    csv_file(
        dataset / MAPPING_FILENAME, "Борщ,Несуществующее блюдо",
        header="cafeteria_dish,cafe_dish",
    )
    with pytest.raises(ValueError, match="не найдено соответствие"):
        import_demo(engine, dataset)
    with Session(engine) as session:
        assert repo.get_universities(session) == []
        assert repo.get_receipts(session) == []
        assert repo.get_production(session) == []
        assert session.scalar(select(func.count()).select_from(ImportBatch)) == 0


@pytest.mark.parametrize(("header", "row", "error"), [
    ("receipt_id,datetime,dish,quantity", "1,2026-11-30 11:15:00,Какао,1", "отсутствуют столбцы"),
    (SALES_HEADER, SAMPLE_ROW + ",лишнее", "неверное число полей"),
    (SALES_HEADER, "1,2026-11-31 11:15:00,Какао,1,10", "datetime"),
    (SALES_HEADER, "1,2026-11-30 11:15:00,Какао,0,10", "quantity"),
    (SALES_HEADER, "1,2026-11-30 11:15:00,Какао,1.5,10", "quantity"),
    (SALES_HEADER, "1,2026-11-30 11:15:00,Какао,1,-2", "unit_price_rub"),
    (SALES_HEADER, "1,2026-11-30 11:15:00,Какао,1,NaN", "unit_price_rub"),
    (SALES_HEADER + ",service_minutes", SAMPLE_ROW + ",нет", "service_minutes"),
])
def test_standard_rejects_invalid_input(engine, tmp_path, header, row, error):
    venue_id = create_venue(engine)
    with pytest.raises(ValueError, match=error):
        import_standard(engine, csv_file(tmp_path / "bad.csv", row, header=header), venue_id)
    with Session(engine) as session:
        assert repo.get_menu(session, venue_id) == []
        assert session.scalar(select(func.count()).select_from(Receipt)) == 0


@pytest.mark.parametrize("second", [
    "0001,2026-11-30 11:16:00,Какао,1,120.50,1.5",
    SAMPLE_ROW + ",2",
    SAMPLE_ROW + ",",
])
def test_inconsistent_receipt_metadata_is_rejected(engine, tmp_path, second):
    venue_id = create_venue(engine)
    path = csv_file(
        tmp_path / "bad.csv", SAMPLE_ROW + ",1.5", second, header=SALES_HEADER + ",service_minutes",
    )
    with pytest.raises(ValueError, match="расходятся время покупки или время обслуживания"):
        import_standard(engine, path, venue_id)
    with Session(engine) as session:
        assert repo.get_menu(session, venue_id) == []
        assert repo.get_receipts(session) == []


def test_unregistered_venue(engine, tmp_path):
    source = csv_file(tmp_path / "sales.csv", SAMPLE_ROW)
    with pytest.raises(ValueError, match="не зарегистрировано"):
        import_standard(engine, source, 999)


@pytest.mark.parametrize(("row", "error"), [
    ("2026-11-30,15:00,Борщ,5,6,10", "превышает"),
    ("2026-11-30,15:00,Борщ,5,4,-10", "unit_cost_rub"),
    ("2026-11-30,25:00,Борщ,5,4,10", "writeoff_time"),
])
def test_production_validation(tmp_path, row, error):
    path = csv_file(
        tmp_path / PRODUCTION_FILENAME, row,
        header="date,writeoff_time,dish,prepared_portions,written_off_portions,unit_cost_rub",
    )
    with pytest.raises(ValueError, match=error):
        read_production(path)
