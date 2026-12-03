from dataclasses import dataclass
from datetime import date, time
from decimal import Decimal
from pathlib import Path

from core.adapters.common import (
    SALES_COLUMNS, CsvError, CsvFile, Row, SaleLine, count, decimal_value, parse_time,
    read_csv, required_text, sale_line,
)

SALES_FILENAME = "cafeteria_transactions.csv"
PRODUCTION_FILENAME = "cafeteria_production.csv"
MAPPING_FILENAME = "menu_mapping.csv"


@dataclass(frozen=True, slots=True)
class ProductionLine:
    dish: str
    date: date
    writeoff_time: time
    prepared_portions: int
    written_off_portions: int
    unit_cost_rub: Decimal


def read_sales(path: Path) -> tuple[CsvFile, list[SaleLine]]:
    return read_csv(path, (*SALES_COLUMNS, "service_minutes"), sale_line)


def production_line(row: Row) -> ProductionLine:
    prepared = count(row, "prepared_portions")
    written_off = count(row, "written_off_portions")
    if written_off > prepared:
        raise CsvError("written_off_portions превышает prepared_portions")
    return ProductionLine(
        dish=required_text(row, "dish"),
        date=parse_time(row, "date", r"[0-9]{4}-[0-9]{2}-[0-9]{2}", "%Y-%m-%d").date(),
        writeoff_time=parse_time(row, "writeoff_time", r"[0-9]{2}:[0-9]{2}", "%H:%M").time(),
        prepared_portions=prepared,
        written_off_portions=written_off,
        unit_cost_rub=decimal_value(row["unit_cost_rub"], "unit_cost_rub"),
    )


def read_production(path: Path) -> tuple[CsvFile, list[ProductionLine]]:
    columns = (
        "date", "writeoff_time", "dish", "prepared_portions", "written_off_portions",
        "unit_cost_rub",
    )
    return read_csv(path, columns, production_line)


def read_mapping(path: Path) -> tuple[CsvFile, list[tuple[str, str]]]:
    return read_csv(
        path,
        ("cafeteria_dish", "cafe_dish"),
        lambda row: (required_text(row, "cafeteria_dish"), required_text(row, "cafe_dish")),
    )
