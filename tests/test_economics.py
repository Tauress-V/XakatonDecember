from decimal import Decimal

import pytest

from core.economics import (
    estimate_revenue_impact, estimate_transfer, estimate_waste_impact, production_economics,
)


def test_conditional_purchase_example_and_limit():
    transfer = estimate_transfer(20, 10, 2, 12)
    assert (transfer.potential_transfer, transfer.expected_transfer) == (10, 5)
    result = estimate_revenue_impact(
        transfer, 20, eligible_receipts=6, total_receipts=20, source_price=179, target_price=199,
    )
    assert result.modeled_substitutions == 5
    assert (result.source_revenue_change, result.target_revenue_change, result.combined_revenue_change) == (
        -895, 995, 100,
    )
    limited = estimate_revenue_impact(
        transfer, 20, eligible_receipts=1, total_receipts=20, source_price=179, target_price=199,
    )
    assert limited.modeled_substitutions == limited.eligible_purchases == 1
    assert limited.combined_revenue_change == 20


def test_waste_at_fixed_production_and_no_double_count():
    amounts = production_economics(30, 21, 179, 93)
    assert amounts.writeoff_cost == Decimal("837")
    assert amounts.financial_result == amounts.revenue - amounts.production_cost
    waste = estimate_waste_impact(30, 21, 5, unit_cost=93)
    assert (waste.baseline_waste, waste.adjusted_waste, waste.waste_change, waste.writeoff_cost_change) == (
        9, 14, 5, 465,
    )
    assert estimate_waste_impact(10, 12, 1).writeoff_cost_change is None


def test_unknown_revenue_and_invalid_assumptions():
    transfer = estimate_transfer(10, 5, 1, 6)
    assert estimate_revenue_impact(
        transfer, 10, eligible_receipts=0, total_receipts=5, source_price=179, target_price=199,
    ) is None
    assert estimate_revenue_impact(
        transfer, 10, eligible_receipts=2, total_receipts=5, source_price=None, target_price=199,
    ) is None
    with pytest.raises(ValueError, match="от 0 до 1"):
        estimate_transfer(10, 5, 1, 6, acceptance_rate=1.1)
    with pytest.raises(ValueError, match="конечное"):
        production_economics(30, Decimal("NaN"), 179, 93)
