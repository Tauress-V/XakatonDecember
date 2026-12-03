from pathlib import Path

from core.adapters.common import SALES_COLUMNS, CsvFile, SaleLine, read_csv, required_text, sale_line

FILENAME = "adjacent_cafes_transactions.csv"


def read_sales(path: Path) -> tuple[CsvFile, dict[str, list[SaleLine]]]:
    info, rows = read_csv(
        path, (*SALES_COLUMNS, "location"),
        lambda row: (required_text(row, "location"), sale_line(row)),
    )
    by_location: dict[str, list[SaleLine]] = {}
    for location, line in rows:
        by_location.setdefault(location, []).append(line)
    return info, by_location
