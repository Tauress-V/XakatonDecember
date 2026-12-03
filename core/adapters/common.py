import csv
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from io import StringIO
from pathlib import Path
from typing import Callable, TypeVar

import pandas as pd

SALES_COLUMNS = ("receipt_id", "datetime", "dish", "quantity", "unit_price_rub")
Row = dict[str, str]
T = TypeVar("T")


class CsvError(ValueError):
    """Ошибка формата внешнего CSV."""


@dataclass(frozen=True, slots=True)
class CsvFile:
    name: str
    file_hash: str
    rows_count: int


@dataclass(frozen=True, slots=True)
class SaleLine:
    external_receipt_id: str
    datetime: datetime
    dish: str
    quantity: int
    unit_price_rub: Decimal
    service_minutes: Decimal | None


def read_csv(
    path: Path, required: tuple[str, ...], convert: Callable[[Row], T],
) -> tuple[CsvFile, list[T]]:
    payload = path.read_bytes()
    try:
        content = payload.decode("utf-8-sig")
        if "\x00" in content:
            raise CsvError("CSV содержит нулевой символ")
        reader = csv.reader(StringIO(content, newline=""), strict=True)
        header = next(reader, [])
        if not header or "" in header or len(set(header)) != len(header):
            raise CsvError("пустой или неоднозначный заголовок CSV")
        missing = set(required).difference(header)
        if missing:
            raise CsvError(f"отсутствуют столбцы: {', '.join(sorted(missing))}")

        line_numbers = []
        for fields in reader:
            if not fields:
                continue
            if len(fields) != len(header):
                raise CsvError(f"строка {reader.line_num}: неверное число полей")
            line_numbers.append(reader.line_num)

        frame = pd.read_csv(StringIO(content), dtype=str, keep_default_na=False)
        records = frame.to_dict(orient="records")
        rows = []
        for line_number, record in zip(line_numbers, records, strict=True):
            try:
                rows.append(convert(record))
            except ValueError as exc:
                raise CsvError(f"строка {line_number}: {exc}") from exc
    except (csv.Error, ValueError) as exc:
        raise CsvError(f"{path.name}: {exc}") from exc
    return CsvFile(path.name, hashlib.sha256(payload).hexdigest(), len(rows)), rows


def required_text(row: Row, column: str) -> str:
    value = row[column].strip()
    if not value:
        raise CsvError(f"{column}: требуется непустое значение")
    return value


def count(row: Row, column: str, minimum: int = 0) -> int:
    value = required_text(row, column)
    if not re.fullmatch(r"[0-9]{1,19}", value) or not minimum <= int(value) <= 2**63 - 1:
        raise CsvError(f"{column}: требуется целое число от {minimum} до {2**63 - 1}")
    return int(value)


def decimal_value(raw: str, column: str, places: int = 2) -> Decimal:
    value = raw.strip()
    max_whole_digits = 12 - places
    if not re.fullmatch(rf"[0-9]{{1,{max_whole_digits}}}(?:\.[0-9]{{1,{places}}})?", value):
        raise CsvError(f"{column}: требуется неотрицательное число, до {places} знаков после точки")
    return Decimal(value)


def parse_time(row: Row, column: str, pattern: str, date_format: str) -> datetime:
    value = required_text(row, column)
    if re.fullmatch(pattern, value):
        try:
            return datetime.strptime(value, date_format)
        except ValueError:
            pass
    raise CsvError(f"{column}: недопустимое значение {value!r}, формат {date_format}")


def sale_line(row: Row) -> SaleLine:
    service = row.get("service_minutes", "").strip()
    return SaleLine(
        external_receipt_id=required_text(row, "receipt_id"),
        datetime=parse_time(
            row, "datetime", r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}",
            "%Y-%m-%d %H:%M:%S",
        ),
        dish=required_text(row, "dish"),
        quantity=count(row, "quantity", minimum=1),
        unit_price_rub=decimal_value(row["unit_price_rub"], "unit_price_rub"),
        service_minutes=decimal_value(service, "service_minutes", places=3) if service else None,
    )
