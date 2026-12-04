from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

ZERO = Decimal("0")
DEFAULT_ACCEPTANCE_RATE = Decimal("0.5")
Number = int | float | Decimal


def nonnegative(value: Number | str, label: str) -> Decimal:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{label}: требуется число") from exc
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"{label}: требуется конечное неотрицательное число")
    return amount


@dataclass(frozen=True, slots=True)
class ProductionEconomics:
    prepared: Decimal
    expected_sold: Decimal
    expected_waste: Decimal
    expected_shortage: Decimal
    revenue: Decimal
    production_cost: Decimal
    writeoff_cost: Decimal
    financial_result: Decimal


def production_economics(
    prepared: Number, expected_demand: Number, price: Number, unit_cost: Number,
) -> ProductionEconomics:
    prepared = nonnegative(prepared, "Приготовлено")
    demand = nonnegative(expected_demand, "Спрос")
    price = nonnegative(price, "Цена")
    cost = nonnegative(unit_cost, "Себестоимость")
    sold = min(prepared, demand)
    waste = max(ZERO, prepared - demand)
    revenue, production_cost = sold * price, prepared * cost
    return ProductionEconomics(
        prepared, sold, waste, max(ZERO, demand - prepared),
        revenue, production_cost, waste * cost, revenue - production_cost,
    )


@dataclass(frozen=True, slots=True)
class TransferEstimate:
    source_excess: Decimal
    target_free_capacity: Decimal
    potential_transfer: Decimal
    acceptance_rate: Decimal
    expected_transfer: Decimal


def acceptance_fraction(acceptance_rate: Number | str) -> Decimal:
    rate = nonnegative(acceptance_rate, "Коэффициент согласия")
    if rate > 1:
        raise ValueError("Коэффициент согласия должен быть от 0 до 1")
    return rate


def estimate_transfer(
    source_expected: Number, source_capacity: Number, target_expected: Number,
    target_capacity: Number, *, acceptance_rate: Number = DEFAULT_ACCEPTANCE_RATE,
    transfer_limit: Number | None = None,
) -> TransferEstimate:
    rate = acceptance_fraction(acceptance_rate)
    excess = max(ZERO, nonnegative(source_expected, "Прогноз источника")
                 - nonnegative(source_capacity, "Вместимость источника"))
    reserve = max(ZERO, nonnegative(target_capacity, "Вместимость альтернативы")
                  - nonnegative(target_expected, "Прогноз альтернативы"))
    potential = min(excess, reserve)
    if transfer_limit is not None:
        potential = min(potential, nonnegative(transfer_limit, "Предел перенаправления"))
    return TransferEstimate(excess, reserve, potential, rate, potential * rate)


@dataclass(frozen=True, slots=True)
class RevenueImpact:
    eligible_share: Decimal
    eligible_purchases: Decimal
    modeled_substitutions: Decimal
    source_revenue_change: Decimal
    target_revenue_change: Decimal
    combined_revenue_change: Decimal


def estimate_revenue_impact(
    transfer: TransferEstimate, source_expected: Number, *,
    eligible_receipts: int, total_receipts: int,
    source_price: Number | None, target_price: Number | None,
) -> RevenueImpact | None:
    if not 0 <= eligible_receipts <= total_receipts:
        raise ValueError("Число подходящих чеков должно быть от нуля до общего числа чеков")
    if not eligible_receipts or source_price is None or target_price is None:
        return None
    share = Decimal(eligible_receipts) / total_receipts
    eligible = nonnegative(source_expected, "Прогноз источника") * eligible_receipts / total_receipts
    count = min(eligible, transfer.expected_transfer)
    if not count:
        return None
    source_change = -count * nonnegative(source_price, "Исходная цена")
    target_change = count * nonnegative(target_price, "Цена заменителя")
    return RevenueImpact(share, eligible, count, source_change, target_change, source_change + target_change)


@dataclass(frozen=True, slots=True)
class WasteImpact:
    baseline_waste: Decimal
    adjusted_waste: Decimal
    waste_change: Decimal
    writeoff_cost_change: Decimal | None


def estimate_waste_impact(
    prepared: Number, baseline_demand: Number, substitutions: Number, *, unit_cost: Number | None = None,
) -> WasteImpact:
    prepared = nonnegative(prepared, "Приготовлено")
    demand = nonnegative(baseline_demand, "Спрос")
    shifted = nonnegative(substitutions, "Условные замены")
    baseline = max(ZERO, prepared - demand)
    adjusted = max(ZERO, prepared - max(ZERO, demand - shifted))
    change = adjusted - baseline
    return WasteImpact(
        baseline, adjusted, change,
        change * nonnegative(unit_cost, "Себестоимость") if unit_cost is not None else None,
    )
