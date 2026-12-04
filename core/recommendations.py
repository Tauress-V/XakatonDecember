import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from math import ceil
from pathlib import Path

import pandas as pd
from sqlalchemy.orm import Session

from core import balancing, economics, forecast, production
from core._observations import ObservationDates, observation_dates
from core.database import repository as repo
from core.database.models import MenuItem, Receipt

FREE_STATUSES = frozenset(label for _, label in forecast.LOAD_THRESHOLDS[:2])


@dataclass(frozen=True, slots=True)
class AlternativeDish:
    source_dish_id: int
    source_dish_name: str
    source_price: Decimal | None
    substitute_dish_id: int
    substitute_dish_name: str
    substitute_price: Decimal | None


@dataclass(frozen=True, slots=True)
class LoadRecommendation:
    date: date
    interval_start: time
    interval_end: time
    venue_id: int
    venue_name: str
    forecast_load: float | None
    peak_load: float | None
    interval_load: float | None
    severity: str
    recommendation_type: str
    alternative_venue_id: int | None
    alternative_venue_name: str | None
    alternative_load: float | None
    alternative_hours_status: str | None
    alternative_dishes: tuple[AlternativeDish, ...]
    reason: str
    transfer: economics.TransferEstimate | None = None
    revenue_impact: economics.RevenueImpact | None = None
    priced_pair: AlternativeDish | None = None
    source_waste_impact: economics.WasteImpact | None = None


@dataclass(slots=True)
class _PurchaseHistory:
    receipts: dict[int, list[Receipt]]
    single_dish: dict[int, int]

    def counts(self, row: forecast.LoadForecast) -> tuple[int, Counter]:
        receipt_ids = [
            receipt.id for receipt in self.receipts.get(row.venue_id, [])
            if row.start_time <= receipt.datetime.time() < row.end_time
        ]
        return len(receipt_ids), Counter(
            self.single_dish[receipt_id] for receipt_id in receipt_ids if receipt_id in self.single_dish
        )


def _purchase_history(
    session: Session, ids: Iterable[int], day: date, observed_dates: ObservationDates | None,
) -> _PurchaseHistory:
    filters = dict(venue_ids=list(ids), end=datetime.combine(day, time.min))
    receipts = repo.get_receipts(session, **filters)
    days = observation_dates(session, filters["venue_ids"], receipts, observed_dates)
    filtered = defaultdict(list)
    for row in receipts:
        observed_day = row.datetime.date()
        if observed_day.weekday() == day.weekday() and observed_day in days[row.venue_id]:
            filtered[row.venue_id].append(row)
    sales = repo.get_sales_dataframe(session, **filters)
    singles = sales.loc[~sales.receipt_id.duplicated(keep=False) & sales.quantity.eq(1)]
    return _PurchaseHistory(filtered, dict(zip(singles.receipt_id, singles.dish_id)))


def _campus_venues(session: Session, campus_id: int | None, venue_ids: Iterable[int] | None):
    campuses = {
        campus.id for university in repo.get_universities(session)
        for campus in repo.get_campuses(session, university.id)
    }
    if campus_id is None and len(campuses) == 1:
        campus_id = next(iter(campuses))
    if campus_id not in campuses:
        raise ValueError("Выберите существующий кампус для рекомендаций")
    selected = None if venue_ids is None else {int(venue_id) for venue_id in venue_ids}
    return {
        venue.id: venue.name for venue in repo.get_campus_venues(session, campus_id)
        if selected is None or venue.id in selected
    }


def _alternative_dishes(session: Session, source: int, target: int) -> tuple[AlternativeDish, ...]:
    def pair(item: MenuItem, substitute: MenuItem) -> AlternativeDish:
        return AlternativeDish(
            item.id, item.name, item.current_price_rub,
            substitute.id, substitute.name, substitute.current_price_rub,
        )

    return tuple(
        pair(item, substitute) for item in repo.get_menu(session, source) if item.is_active
        for substitute in repo.get_dish_substitutes(session, item.id)
        if substitute.venue_id == target and substitute.is_active
    )


def _economic_scenario(
    source: forecast.LoadForecast, target: forecast.LoadForecast, pairs: tuple[AlternativeDish, ...],
    history: _PurchaseHistory | None, acceptance_rate: Decimal,
    plans: Mapping[int, production.ProductionPlan], transfer_limit: int | None = None,
) -> tuple:
    transfer = economics.estimate_transfer(
        source.expected_receipts, source.interval_capacity, target.expected_receipts,
        target.interval_capacity, acceptance_rate=acceptance_rate, transfer_limit=transfer_limit,
    )
    if not transfer.expected_transfer or not pairs or history is None:
        return transfer, None, None, None
    total, eligible = history.counts(source)
    candidates = [pair for pair in pairs if (
        pair.source_price is not None and pair.substitute_price is not None and eligible[pair.source_dish_id]
    )]
    if not candidates:
        return transfer, None, None, None
    pair = min(candidates, key=lambda item: (
        -eligible[item.source_dish_id], item.source_dish_id, item.substitute_dish_id,
    ))
    revenue = economics.estimate_revenue_impact(
        transfer, source.expected_receipts, eligible_receipts=eligible[pair.source_dish_id],
        total_receipts=total, source_price=pair.source_price, target_price=pair.substitute_price,
    )
    waste = None
    plan = plans.get(pair.source_dish_id)
    if plan is not None and revenue is not None and (
        plan.demand.forecast_date == source.forecast_date and plan.demand.venue_id == source.venue_id
        and plan.demand.dish_id == pair.source_dish_id
    ):
        # Evaluate re-routing alone with fixed daily production.
        waste = economics.estimate_waste_impact(
            plan.batch_plan.recommended_portions, plan.batch_plan.expected_demand,
            revenue.modeled_substitutions, unit_cost=plan.unit_cost,
        )
    return transfer, revenue, pair if revenue is not None else None, waste


def generate_load_recommendations(
    session: Session, day: date, start_time: time, end_time: time, *,
    campus_id: int | None = None, venue_ids: Iterable[int] | None = None,
    interval_minutes: int = 15, acceptance_rate: economics.Number = economics.DEFAULT_ACCEPTANCE_RATE,
    observed_dates: ObservationDates | None = None,
    production_plans: Mapping[int, production.ProductionPlan] | None = None, shared_reserve: Decimal | None = None,
) -> list[LoadRecommendation]:
    venues = _campus_venues(session, campus_id, venue_ids)
    rate = economics.acceptance_fraction(acceptance_rate)
    comparison = forecast.compare_load(
        session, day, start_time, end_time, venue_ids=venues, observed_dates=observed_dates,
    )
    dynamics = forecast.forecast_series(
        session, day, start_time, end_time, venue_ids=venues, interval_minutes=interval_minutes,
        observed_dates=observed_dates, allow_partial_hours=True, align_to_clock=shared_reserve is not None,
    )
    means = {row.venue_id: row.load_ratio for row in comparison.forecasts}
    by_venue = defaultdict(list)
    by_time = defaultdict(list)
    available = {}
    paused = {venue.id for venue in repo.get_venues(session, venues) if venue.recommendations_paused}
    for row in dynamics.forecasts:
        by_venue[row.venue_id].append(row)
        by_time[row.start_time, row.end_time].append(row)
        if shared_reserve is not None and row.hours_status == "confirmed" and row.venue_id not in paused:
            available[row.venue_id, row.start_time, row.end_time] = balancing.initial_quota(
                row.interval_capacity, row.expected_receipts, shared_reserve,
            )

    results = []
    dish_pairs = {}
    purchase_history = None
    for venue_id, venue_name in venues.items():
        rows = by_venue[venue_id]
        mean_load = means.get(venue_id)
        if not rows:
            results.append(LoadRecommendation(
                day, start_time, end_time, venue_id, venue_name, None, None, None, "недоступно",
                "unavailable", None, None, None, None, (), dynamics.errors[venue_id],
            ))
            continue

        peak = max(rows, key=lambda row: row.load_ratio)
        problems = [row for row in rows if row.load_status not in FREE_STATUSES]
        hours = " Часы работы исходного заведения не подтверждены." if peak.hours_status == "unknown" else ""
        partial = " Прогноз доступен только для открытых интервалов." if mean_load is None else ""
        if not problems:
            results.append(LoadRecommendation(
                day, start_time, end_time, venue_id, venue_name, mean_load, peak.load_ratio, None,
                peak.load_status, "available", None, None, None, None, (),
                f"В рассчитанных коротких интервалах пик нагрузки составляет {peak.load_ratio:.0%}."
                + hours + partial,
            ))
            continue

        for row in problems:
            def reserve(candidate):
                return available.get((candidate.venue_id, candidate.start_time, candidate.end_time), 0)

            candidates = [
                candidate for candidate in by_time[row.start_time, row.end_time]
                if candidate.venue_id != row.venue_id and (
                    candidate.load_status in FREE_STATUSES if shared_reserve is None else reserve(candidate) > 0
                )
            ]
            target = min(candidates, key=lambda candidate: (
                candidate.hours_status != "confirmed", candidate.load_ratio, candidate.venue_id,
            ), default=None)
            severity = row.load_status
            action = "Рекомендуется разгрузка." if severity == "перегрузка" else "Предупреждение о высокой нагрузке."
            message = f"{action} Прогноз на интервал {row.load_ratio:.0%}."
            if mean_load is not None:
                message += f" Средняя нагрузка за выбранный период {mean_load:.0%}, пик {peak.load_ratio:.0%}."
            pairs = ()
            scenario = (None, None, None, None)
            if target is None:
                message += " Подходящих альтернатив в кампусе на этот интервал нет."
            else:
                key = (row.venue_id, target.venue_id)
                if key not in dish_pairs:
                    dish_pairs[key] = _alternative_dishes(session, *key)
                pairs = dish_pairs[key]
                message += f" Возможная альтернатива — {target.venue_name} ({target.load_ratio:.0%})."
                if target.hours_status == "unknown":
                    message += " Часы работы альтернативы не подтверждены."
                if severity == "перегрузка":
                    if pairs and purchase_history is None:
                        purchase_history = _purchase_history(session, venues, day, observed_dates)
                    limit = reserve(target) if shared_reserve is not None else None
                    scenario = _economic_scenario(
                        row, target, pairs, purchase_history, rate, production_plans or {}, limit,
                    )
                    if limit is not None:
                        key = target.venue_id, target.start_time, target.end_time
                        available[key] -= ceil(scenario[0].potential_transfer)
            results.append(LoadRecommendation(
                day, row.start_time, row.end_time, venue_id, venue_name, mean_load, peak.load_ratio,
                row.load_ratio, severity, "relieve" if severity == "перегрузка" else "warn",
                target.venue_id if target else None, target.venue_name if target else None,
                target.load_ratio if target else None, target.hours_status if target else None,
                pairs, message + hours + partial, *scenario,
            ))
    return results


def recommendation_record(rec: LoadRecommendation) -> dict:
    record = asdict(rec)
    for name in ("transfer", "revenue_impact", "source_waste_impact", "priced_pair"):
        fields = record.pop(name)
        if fields is not None:
            record.update({f"{name}_{field}": value for field, value in fields.items()})
    return record


def generate_weekly_recommendations(
    session: Session, start_date: date, end_date: date, *,
    campus_id: int | None = None, venue_ids: Iterable[int] | None = None,
    start_time: time, end_time: time, interval_minutes: int = 15,
    method: str = "max", safety_stock: economics.Number = 0, allowed_shortage: economics.Number = 0,
    acceptance_rate: economics.Number = economics.DEFAULT_ACCEPTANCE_RATE,
    observed_dates: ObservationDates | None = None, shared_reserve: Decimal | None = None,
) -> pd.DataFrame:
    if end_date < start_date:
        raise ValueError("Дата окончания плана должна быть не раньше даты начала")
    venues = _campus_venues(session, campus_id, venue_ids)
    records = []
    for offset in range((end_date - start_date).days + 1):
        day = start_date + timedelta(days=offset)
        daily = production._daily_plans(
            session, day, venue_ids=venues, method=method, safety_stock=safety_stock,
            allowed_shortage=allowed_shortage, observed_dates=observed_dates,
        )
        plans = {dish.id: plan for dish, plan, _, _ in daily if plan is not None}
        load = generate_load_recommendations(
            session, day, start_time, end_time, campus_id=campus_id, venue_ids=venues,
            interval_minutes=interval_minutes, acceptance_rate=acceptance_rate,
            observed_dates=observed_dates, production_plans=plans, shared_reserve=shared_reserve,
        )
        records.extend({"kind": "load", **recommendation_record(row)} for row in load)
        records.extend(
            {"kind": "production", "date": day, "venue_id": dish.venue_id, "venue_name": venues[dish.venue_id],
             "dish_id": dish.id, "dish_name": dish.name,
             "recommendation_type": "produce" if plan else "unavailable",
             **(production.production_plan_record(plan) if plan else {"reason": error, "reserved_portions": portions})}
            for dish, plan, error, portions in daily
        )
    if not records:
        return pd.DataFrame(columns=["kind", "date", "venue_id", "venue_name", "recommendation_type", "reason"])
    frame = pd.DataFrame(records)
    return frame.astype({
        column: "Int64" for column in (
            *production.PLAN_INTEGER_COLUMNS, *production.PLAN_RESERVATION_COLUMNS, "alternative_venue_id",
        )
        if column in frame
    })


def export_weekly_recommendations(plan: pd.DataFrame, path: Path) -> Path:
    target = Path(path)
    export = plan.copy()
    if "alternative_dishes" in export:
        export["alternative_dishes"] = export["alternative_dishes"].map(
            lambda pairs: json.dumps(pairs, ensure_ascii=False, default=str) if isinstance(pairs, tuple) else ""
        )
    export.to_csv(target, index=False, encoding="utf-8-sig", mode="x", compression=None)
    return target
