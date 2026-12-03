from pathlib import Path

from core.adapters.common import SALES_COLUMNS, CsvFile, SaleLine, read_csv, sale_line


def read_sales(path: Path) -> tuple[CsvFile, list[SaleLine]]:
    return read_csv(path, SALES_COLUMNS, sale_line)
