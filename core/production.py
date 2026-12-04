from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from math import ceil

import pandas as pd
from sqlalchemy.orm import Session

from core import orders
from core._observations import ObservationDates, observation_dates
from core.database import repository as repo
from core.database.models import MenuItem, Production
from core.economics import Number, ProductionEconomics, ZERO, nonnegative, production_economics


class ProductionError(ValueError):
    """Для блюда отсутствуют данные или действующая настройка производства."""


@dataclass(frozen=True, slots=True)
class DishDemand:
    venue_id: int
    dish_id: int
    dish_name: str
    forecast_date: date
    historical_days_count: int
    historical_min: int
    historical_max: int
    historical_mean: Decimal
    expected_demand: Decimal
    target_demand: Decimal
    safety_stock: Decimal
    method: str
    sellout_days: int | None
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BatchPlan:
    batches: int
    batch_size: int
    recommended_portions: int
    expected_demand: Decimal
    target_demand: Decimal
    allowed_shortage: Decimal
    reserved_portions: int
    economics: ProductionEconomics

    @property
    def remaining_planned_portions(self) -> int:
        return self.recommended_portions - self.reserved_portions


@dataclass(frozen=True, slots=True)
class ProductionPlan:
    demand: DishDemand
    batch_plan: BatchPlan
    batch_unit: str | None
    price: Decimal
    unit_cost: Decimal
    baseline_source: str
    baseline: ProductionEconomics
    revenue_change: Decimal
    financial_result_change: Decimal
    reason: str


@dataclass(frozen=True, slots=True)
class ProductionBacktest:
    daily: pd.DataFrame
    summary: pd.DataFrame


PLAN_COLUMNS = (
    "date", "venue_id", "venue_name", "dish_id", "dish_name", "available", "reason",
    "historical_expected_demand", "expected_demand", "target_demand", "historical_days_count",
    "batch_size", "batch_unit", "batches",
    "baseline_source", "recommended_portions", "reserved_portions", "remaining_planned_portions",
    "revenue_change", "financial_result_change",
    *(f"{prefix}_{name}" for prefix in ("baseline", "planned")
      for name in ProductionEconomics.__dataclass_fields__),
)
PLAN_INTEGER_COLUMNS = (
    "venue_id", "dish_id", "historical_days_count", "batch_size", "batches", "recommended_portions",
)
PLAN_RESERVATION_COLUMNS = ("reserved_portions", "remaining_planned_portions")
BACKTEST_COLUMNS = (
    "date", "venue_id", "venue_name", "dish_id", "dish_name", "available", "reason",
    "historical_days_count", "expected_demand", "target_demand", "batch_size", "batches",
    "actual_sold", "actual_prepared", "actual_waste", "recommended_portions",
    "modeled_sales", "modeled_waste", "modeled_shortage", "actual_revenue", "modeled_revenue",
    "actual_production_cost", "modeled_production_cost", "actual_writeoff_cost", "modeled_writeoff_cost",
    "revenue_change", "production_cost_change", "financial_result_change",
)
BACKTEST_TOTALS = (
    "actual_prepared", "recommended_portions", "actual_waste", "modeled_waste",
    "modeled_shortage", "revenue_change", "production_cost_change", "financial_result_change",
)


@dataclass(slots=True)
class _History:
    sales: dict[tuple[int, date], tuple[int, Decimal]]
    production: dict[tuple[int, date], Production]
    observed: dict[int, set[date]]


def _history(
    session: Session, venue_ids: Iterable[int], end: date, observed_dates: ObservationDates | None,
    start: date | None = None,
) -> _History:
    ids = list(venue_ids)
    bounds = dict(
        venue_ids=ids, start=datetime.combine(start, time.min) if start else None,
        end=datetime.combine(end, time.min),
    )
    receipts = repo.get_receipts(session, **bounds)
    observed = observation_dates(session, ids, receipts, observed_dates)
    sales: dict[tuple[int, date], tuple[int, Decimal]] = {}
    for row in repo.get_sales_dataframe(session, **bounds).itertuples(index=False):
        key = (row.dish_id, row.datetime.date())
        units, revenue = sales.get(key, (0, ZERO))
        quantity = int(row.quantity)
        sales[key] = (units + quantity, revenue + quantity * row.unit_price_rub)

    # Production can identify availability of a dish on a date without recorded sales.
    production = {}
    venue_by_dish = {item.id: venue_id for venue_id in ids for item in repo.get_menu(session, venue_id)}
    for row in repo.get_production(session, venue_ids=ids, start=start, end=end):
        production[row.menu_item_id, row.date] = row
        venue_id = venue_by_dish[row.menu_item_id]
        if observed_dates is None or venue_id not in observed_dates:
            observed[venue_id].add(row.date)
    for venue_id, days in observed.items():
        observed[venue_id] = {day for day in days if day < end and (start is None or day >= start)}
    return _History(sales, production, observed)


def _method(method: str, safety_stock: Number) -> Decimal:
    if method not in {"max", "mean"}:
        raise ValueError("Метод должен быть max или mean")
    return nonnegative(safety_stock, "Страховой запас")


def _dish(session: Session, dish_id: int) -> MenuItem:
    dish = repo.get_menu_item(session, dish_id)
    if dish is None:
        raise ProductionError(f"Блюдо ID {dish_id} не найдено")
    return dish


def _weekday_days(history: _History, venue_id: int, forecast_date: date) -> list[date]:
    return sorted(
        day for day in history.observed[venue_id]
        if day < forecast_date and day.weekday() == forecast_date.weekday()
    )


def _dish_history(history: _History, dish: MenuItem, day: date) -> tuple[date, ...]:
    days = []
    for previous in _weekday_days(history, dish.venue_id, day):
        key = (dish.id, previous)
        made = history.production.get(key)
        if key in history.sales or (made is not None and made.prepared_portions > 0):
            days.append(previous)
    return tuple(days)


def _demand(
    history: _History, dish: MenuItem, forecast_date: date, method: str, stock: Decimal,
) -> DishDemand:
    days = _dish_history(history, dish, forecast_date)
    if not days:
        raise ProductionError(f"{dish.name}: недостаточно наблюдений продаж или доступности блюда для этого дня недели")
    counts = [history.sales.get((dish.id, day), (0, ZERO))[0] for day in days]
    average = Decimal(sum(counts)) / len(counts)
    recorded_production = [
        (made, sold)
        for day, sold in zip(days, counts)
        if (made := history.production.get((dish.id, day))) is not None and made.prepared_portions > 0
    ]
    sellouts = sum(
        sold >= row.prepared_portions and row.written_off_portions == 0 for row, sold in recorded_production
    )
    warnings = ["Исторические продажи служат приближением спроса."]
    if sellouts:
        warnings.append(f"Дней с полной распродажей: {sellouts}. Спрос мог превышать продажи.")
    if len(days) < len(_weekday_days(history, dish.venue_id, forecast_date)):
        warnings.append("Дни без подтверждённой доступности блюда исключены.")
    return DishDemand(
        dish.venue_id, dish.id, dish.name, forecast_date, len(counts), min(counts), max(counts),
        average, average, (Decimal(max(counts)) if method == "max" else average) + stock,
        stock, method, sellouts if recorded_production else None, tuple(warnings),
    )


def forecast_dish_demand(
    session: Session, dish_id: int, forecast_date: date, *, method: str = "max",
    safety_stock: Number = 0, observed_dates: ObservationDates | None = None,
) -> DishDemand:
    stock = _method(method, safety_stock)
    dish = _dish(session, dish_id)
    return _demand(_history(session, [dish.venue_id], forecast_date, observed_dates),
                   dish, forecast_date, method, stock)


def _batch_size(size: int | None) -> int:
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise ProductionError("Задайте положительный целочисленный размер партии в настройках блюда")
    return size


def _validate_reservation(reserved_portions: int) -> None:
    if isinstance(reserved_portions, bool) or not isinstance(reserved_portions, int) or reserved_portions < 0:
        raise ValueError("Количество зарезервированных порций должно быть целым неотрицательным")


def choose_batches(
    expected_demand: Number, target_demand: Number, batch_size: int, price: Number, unit_cost: Number,
    *, allowed_shortage: Number = 0, reserved_portions: int = 0,
) -> BatchPlan:
    size = _batch_size(batch_size)
    _validate_reservation(reserved_portions)
    expected = max(nonnegative(expected_demand, "Ожидаемый спрос"), Decimal(reserved_portions))
    target = max(nonnegative(target_demand, "Целевой объём"), Decimal(reserved_portions))
    shortage = nonnegative(allowed_shortage, "Допустимый дефицит")
    price, unit_cost = nonnegative(price, "Цена"), nonnegative(unit_cost, "Себестоимость")
    minimum = max(Decimal(reserved_portions), target - shortage)
    best = None
    for batches in range(ceil(minimum / size), ceil(target / size) + 1):
        result = production_economics(batches * size, expected, price, unit_cost)
        score = (result.financial_result, -result.expected_shortage, -result.expected_waste)
        if best is None or score > best[0]:
            best = (score, batches, result)
    _, batches, result = best
    return BatchPlan(batches, size, batches * size, expected, target, shortage, reserved_portions, result)


def _optimized(
    history: _History, dish: MenuItem, forecast_date: date, *, method: str, stock: Decimal,
    allowed_shortage: Number, reserved_portions: int = 0, baseline_production: Number | None = None,
) -> ProductionPlan:
    historical = [
        history.production[dish.id, day].prepared_portions
        for day in _weekday_days(history, dish.venue_id, forecast_date)
        if (dish.id, day) in history.production
    ]
    missing = []
    try:
        size = _batch_size(dish.batch_size)
    except ProductionError as exc:
        missing.append(str(exc))
    if dish.current_price_rub is None or dish.unit_cost_rub is None:
        missing.append("Задайте цену и себестоимость порции в настройках блюда")
    if baseline_production is None and not historical:
        missing.append("Отсутствует история производства за этот день недели. Укажите базовый план")
    if missing:
        raise ProductionError(". ".join(missing))
    demand = _demand(history, dish, forecast_date, method, stock)
    baseline_source = "manager" if baseline_production is not None else "historical_mean"
    baseline_quantity = (
        nonnegative(baseline_production, "Базовый объём") if baseline_production is not None
        else Decimal(sum(historical)) / len(historical)
    )
    price, cost = dish.current_price_rub, dish.unit_cost_rub
    batch_plan = choose_batches(
        demand.expected_demand, demand.target_demand, size, price, cost,
        allowed_shortage=allowed_shortage, reserved_portions=reserved_portions,
    )
    if (batch_plan.expected_demand, batch_plan.target_demand) != (demand.expected_demand, demand.target_demand):
        demand = replace(
            demand, expected_demand=batch_plan.expected_demand, target_demand=batch_plan.target_demand,
            warnings=(*demand.warnings, "Прогноз повышен до количества зарезервированных порций."),
        )
    baseline = production_economics(baseline_quantity, batch_plan.expected_demand, price, cost)
    result = batch_plan.economics
    return ProductionPlan(
        demand, batch_plan, dish.batch_unit, price, cost, baseline_source, baseline,
        result.revenue - baseline.revenue, result.financial_result - baseline.financial_result,
        "Выбран допустимый целочисленный план с максимальным финансовым результатом "
        "при одинаковом ожидаемом спросе в обоих сценариях.",
    )


def optimize_production(
    session: Session, dish_id: int, forecast_date: date, *, method: str = "max",
    safety_stock: Number = 0, allowed_shortage: Number = 0, reserved_portions: int = 0,
    baseline_production: Number | None = None, observed_dates: ObservationDates | None = None,
) -> ProductionPlan:
    stock = _method(method, safety_stock)
    dish = _dish(session, dish_id)
    _validate_reservation(reserved_portions)
    confirmed = orders.get_reserved_portions(session, dish.id, forecast_date)
    return _optimized(
        _history(session, [dish.venue_id], forecast_date, observed_dates), dish, forecast_date,
        method=method, stock=stock, allowed_shortage=allowed_shortage,
        reserved_portions=max(reserved_portions, confirmed), baseline_production=baseline_production,
    )


def production_plan_record(plan: ProductionPlan) -> dict:
    batch = plan.batch_plan
    return {
        "historical_expected_demand": plan.demand.historical_mean,
        "expected_demand": batch.expected_demand, "target_demand": batch.target_demand,
        "historical_days_count": plan.demand.historical_days_count, "batch_size": batch.batch_size,
        "batch_unit": plan.batch_unit, "batches": batch.batches, "baseline_source": plan.baseline_source,
        "recommended_portions": batch.recommended_portions, "revenue_change": plan.revenue_change,
        "reserved_portions": batch.reserved_portions,
        "remaining_planned_portions": batch.remaining_planned_portions,
        "financial_result_change": plan.financial_result_change, "reason": plan.reason,
        **{f"baseline_{name}": value for name, value in asdict(plan.baseline).items()},
        **{f"planned_{name}": value for name, value in asdict(batch.economics).items()},
    }


def _daily_plans(
    session: Session, forecast_date: date, *, venue_ids: Iterable[int] | None,
    method: str, safety_stock: Number, allowed_shortage: Number, observed_dates: ObservationDates | None,
) -> list[tuple[MenuItem, ProductionPlan | None, str | None, int]]:
    stock = _method(method, safety_stock)
    nonnegative(allowed_shortage, "Допустимый дефицит")
    ids = [venue.id for venue in repo.get_venues(session, venue_ids)]
    history = _history(session, ids, forecast_date, observed_dates)
    result = []
    for venue_id in ids:
        reserved = orders.get_reserved_portions_by_venue(session, venue_id, forecast_date)
        for dish in repo.get_menu(session, venue_id):
            portions = reserved.get(dish.id, 0)
            if not dish.is_active and not portions:
                continue
            try:
                plan = _optimized(history, dish, forecast_date, method=method, stock=stock,
                                  allowed_shortage=allowed_shortage, reserved_portions=portions)
            except ProductionError as exc:
                result.append((dish, None, str(exc), portions))
            else:
                result.append((dish, plan, None, portions))
    return result


def generate_production_plan(
    session: Session, forecast_date: date, *, venue_ids: Iterable[int] | None = None,
    method: str = "max", safety_stock: Number = 0, allowed_shortage: Number = 0,
    observed_dates: ObservationDates | None = None,
) -> pd.DataFrame:
    venues = {venue.id: venue.name for venue in repo.get_venues(session, venue_ids)}
    records = [
        {"date": forecast_date, "venue_id": dish.venue_id, "venue_name": venues[dish.venue_id],
         "dish_id": dish.id, "dish_name": dish.name, "available": plan is not None,
         **(production_plan_record(plan) if plan else {"reason": error, "reserved_portions": portions})}
        for dish, plan, error, portions in _daily_plans(
            session, forecast_date, venue_ids=venues, method=method, safety_stock=safety_stock,
            allowed_shortage=allowed_shortage, observed_dates=observed_dates,
        )
    ]
    return pd.DataFrame(records, columns=PLAN_COLUMNS).astype(
        {column: "Int64" for column in (*PLAN_INTEGER_COLUMNS, *PLAN_RESERVATION_COLUMNS)},
    )


def backtest_production(
    session: Session, *, venue_ids: Iterable[int] | None = None,
    train_start: date = date(2026, 11, 9), train_end: date = date(2026, 11, 21),
    test_start: date = date(2026, 11, 23), test_end: date = date(2026, 11, 28),
    batch_sizes: Mapping[int, int] | None = None, method: str = "max",
    safety_stock: Number = 0, allowed_shortage: Number = 0,
    observed_dates: ObservationDates | None = None,
) -> ProductionBacktest:
    if not train_start < train_end <= test_start < test_end:
        raise ValueError("Обучающий период должен завершаться до проверочного периода")
    stock = _method(method, safety_stock)
    nonnegative(allowed_shortage, "Допустимый дефицит")
    overrides = batch_sizes or {}
    for size in overrides.values():
        _batch_size(size)
    venues = {venue.id: venue.name for venue in repo.get_venues(session, venue_ids)}
    training = _history(session, venues, train_end, observed_dates, train_start)
    actual = _history(session, venues, test_end, observed_dates, test_start)
    records = []
    for venue_id, name in venues.items():
        for dish in repo.get_menu(session, venue_id):
            for offset in range((test_end - test_start).days):
                day = test_start + timedelta(days=offset)
                if day not in actual.observed[venue_id]:
                    continue
                key = (dish.id, day)
                made = actual.production.get(key)
                sold, revenue = actual.sales.get(key, (0, ZERO))
                record = dict(
                    date=day, venue_id=venue_id, venue_name=name, dish_id=dish.id, dish_name=dish.name,
                    actual_sold=sold if made is not None or key in actual.sales else None,
                    actual_prepared=made.prepared_portions if made is not None else None,
                    actual_waste=made.written_off_portions if made is not None else None,
                )
                try:
                    if made is None:
                        raise ProductionError("Нет фактических данных о производстве за эту дату")
                    demand = _demand(training, dish, day, method, stock)
                    learned_days = _dish_history(training, dish, day)
                    learned_costs = [
                        training.production[dish.id, previous].unit_cost_rub for previous in learned_days
                        if (dish.id, previous) in training.production
                    ]
                    learned_sales = [training.sales.get((dish.id, previous), (0, ZERO)) for previous in learned_days]
                    learned_units = sum(units for units, _ in learned_sales)
                    if not learned_costs or not learned_units:
                        raise ProductionError("Для подбора плана нет исторической цены или себестоимости в обучении")
                    price = sum((amount for _, amount in learned_sales), ZERO) / learned_units
                    cost = sum(learned_costs, ZERO) / len(learned_costs)
                    result = choose_batches(
                        demand.expected_demand, demand.target_demand, overrides.get(dish.id, dish.batch_size),
                        price, cost, allowed_shortage=allowed_shortage,
                    )
                except ProductionError as exc:
                    records.append({**record, "available": False, "reason": str(exc)})
                    continue

                proposed = production_economics(
                    result.recommended_portions, sold, revenue / sold if sold else ZERO, made.unit_cost_rub,
                )
                proposed_revenue = revenue if proposed.expected_sold == sold else proposed.revenue
                actual_cost = made.prepared_portions * made.unit_cost_rub
                cost_change = proposed.production_cost - actual_cost
                change = proposed_revenue - revenue
                records.append(dict(
                    **record, available=True, reason=None, historical_days_count=demand.historical_days_count,
                    expected_demand=demand.expected_demand, target_demand=demand.target_demand,
                    batch_size=result.batch_size, batches=result.batches,
                    recommended_portions=result.recommended_portions, modeled_sales=proposed.expected_sold,
                    modeled_waste=proposed.expected_waste, modeled_shortage=proposed.expected_shortage,
                    actual_revenue=revenue, modeled_revenue=proposed_revenue,
                    actual_production_cost=actual_cost, modeled_production_cost=proposed.production_cost,
                    actual_writeoff_cost=made.written_off_portions * made.unit_cost_rub,
                    modeled_writeoff_cost=proposed.writeoff_cost,
                    revenue_change=change, production_cost_change=cost_change,
                    financial_result_change=change - cost_change,
                ))

    by_venue = defaultdict(list)
    for row in records:
        by_venue[row["venue_id"]].append(row)
    summary = []
    for venue_id, venue_name in venues.items():
        applicable = by_venue[venue_id]
        scored = [row for row in applicable if row["available"]]
        summary.append({
            "venue_id": venue_id, "venue_name": venue_name, "observed_dish_days": len(applicable),
            "scored_dish_days": len(scored),
            **{key: sum(row[key] for row in scored) if scored else None for key in BACKTEST_TOTALS},
        })
    daily = pd.DataFrame(records, columns=BACKTEST_COLUMNS).astype({
        column: "Int64" for column in (
            *PLAN_INTEGER_COLUMNS, "actual_sold", "actual_prepared", "actual_waste",
        )
    })
    return ProductionBacktest(
        daily,
        pd.DataFrame(summary, columns=(
            "venue_id", "venue_name", "observed_dish_days", "scored_dish_days", *BACKTEST_TOTALS,
        )),
    )
