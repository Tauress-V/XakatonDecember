import argparse
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pandas as pd
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from core import analytics, economics, forecast, orders, production, recommendations, substitutes, traffic
from core.config import DATABASE_PATH
from core.database import repository as repo
from core.database.connection import make_engine

MENU = """
FoodFlow — консоль разработчика

1. Общая статистика
2. Статистика заведения
3. Анализ потоков
4. Анализ продаж блюд
5. Производство и списания
6. Анализ эффекта перелива
7. Анализ блюд-заместителей
8. Прогноз загруженности
9. Настройки заведений
10. Выбор кампуса
11. Проверка точности прогноза
12. Прогноз спроса на блюдо
13. Оптимизация производства
14. План производства на день
15. Проверка производственного алгоритма
16. Рекомендации по загруженности
17. Недельный план рекомендаций
18. Экспорт рекомендаций в CSV
19. Создать предзаказ
20. Просмотреть предзаказы
21. Подтвердить, отменить или завершить предзаказ
22. Посмотреть зарезервированные порции по блюдам
0. Выход
"""
WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
LABELS = {
    "venue_id": "ID", "venue_name": "Заведение", "receipt_count": "Чеки",
    "line_count": "Позиций чеков", "units_sold": "Продано", "revenue": "Выручка, ₽",
    "average_receipt": "Средний чек, ₽", "average_service_minutes": "Обслуживание, мин",
    "service_receipt_count": "Чеков со временем обслуживания", "dish_id": "ID блюда", "dish": "Блюдо",
    "category": "Категория", "weighted_price": "Взвешенная цена, ₽",
    "prepared_portions": "Приготовлено", "written_off_portions": "Списано",
    "waste_rate": "Списано, %", "production_cost": "Себестоимость приготовления, ₽",
    "writeoff_cost": "Себестоимость списаний, ₽", "weekday": "День недели", "date": "Дата",
    "interval_start": "Начало", "interval_end": "Конец", "interval_start_time": "Время начала",
    "mean_receipt_count": "Чеков в среднем", "observed_days": "Дней наблюдения",
    "lag_minutes": "Лаг, мин", "correlation": "Корреляция", "observations": "Пар интервалов",
    "source_venue_name": "Исходное заведение", "source_dish": "Исходное блюдо",
    "target_venue_name": "Альтернативное заведение", "substitute_dish": "Заменитель",
    "source_weighted_price": "Исходная цена, ₽", "substitute_weighted_price": "Цена заменителя, ₽",
    "price_difference": "Разница цен, ₽", "lag_correlation": "Корреляция с лагом",
    "lag_observations": "Пар со сдвигом", "low_traffic_mean_units": "Продажи при низком потоке",
    "low_traffic_observations": "Пар при низком потоке",
    "high_traffic_mean_units": "Продажи при высоком потоке",
    "high_traffic_observations": "Пар при высоком потоке",
    "expected_receipts": "Прогноз чеков", "capacity_per_hour": "Заказов в час",
    "load_percent": "Нагрузка, %", "load_status": "Статус", "free_capacity": "Свободный резерв",
    "overload": "Перегрузка, заказов", "hours_status": "Часы работы",
    "historical_days_count": "Дней в истории", "start_time": "Начало", "end_time": "Конец",
    "actual_receipts": "Фактически чеков", "absolute_error": "Абсолютная ошибка",
    "mae": "MAE, чеков", "scored_days": "Дней с прогнозом",
    "batch_size": "Порций в партии", "batch_unit": "Единица партии",
    "cooking_minutes": "Готовится, мин",
    "dish_name": "Блюдо", "expected_demand": "Ожидаемый спрос", "target_demand": "Целевой объём",
    "historical_min": "Мин. продаж", "historical_max": "Макс. продаж", "sellout_days": "Дней полной распродажи",
    "batches": "Партий", "recommended_portions": "Рекомендуется приготовить", "reason": "Обоснование",
    "reserved_portions": "Зарезервировано", "remaining_planned_portions": "Остаток планового объёма",
    "planned_expected_shortage": "Ожидаемый дефицит", "planned_expected_waste": "Ожидаемые списания",
    "planned_writeoff_cost": "Себестоимость списаний, ₽",
    "financial_result_change": "Изменение финансового результата, ₽", "scenario": "Сценарий",
    "prepared": "Приготовлено", "expected_sold": "Ожидаемые продажи",
    "expected_waste": "Ожидаемые списания", "expected_shortage": "Ожидаемый дефицит",
    "financial_result": "Финансовый результат, ₽", "actual_sold": "Продано фактически",
    "actual_prepared": "Приготовлено фактически", "actual_waste": "Исторические списания",
    "modeled_waste": "Расчётные списания", "modeled_shortage": "Возможный дефицит",
    "revenue_change": "Изменение выручки, ₽", "production_cost_change": "Изменение себестоимости, ₽",
    "observed_dish_days": "Блюдо-дней наблюдения", "scored_dish_days": "Блюдо-дней с оценкой",
    "forecast_load": "Средняя нагрузка, %", "peak_load": "Пиковая нагрузка, %",
    "interval_load": "Нагрузка интервала, %", "severity": "Статус",
    "alternative_venue_name": "Альтернатива", "alternative_load": "Нагрузка альтернативы, %",
    "alternative_dishes": "Блюда-заместители", "transfer_potential_transfer": "Верхняя оценка, чеков",
    "transfer_acceptance_rate": "Коэффициент согласия", "transfer_expected_transfer": "С учётом согласия, чеков",
    "revenue_impact_modeled_substitutions": "Условные замены, покупок",
    "revenue_impact_source_revenue_change": "Выручка источника, Δ ₽",
    "revenue_impact_target_revenue_change": "Выручка альтернативы, Δ ₽",
    "revenue_impact_combined_revenue_change": "Общая выручка, Δ ₽",
    "source_waste_impact_waste_change": "Списания источника, Δ порций",
    "source_waste_impact_writeoff_cost_change": "Себестоимость списаний источника, Δ ₽",
    "priced_pair_source_dish_name": "Исходное блюдо", "priced_pair_substitute_dish_name": "Заменитель",
}


class BackToMenu(Exception):
    pass


def ask(prompt):
    value = input(prompt + " ").strip()
    if value.lower() == ":назад":
        raise BackToMenu
    return value


def choose(prompt, options, *, default=None):
    value = ask(prompt)
    if not value and default is not None:
        return default
    if value not in options:
        raise ValueError("Выберите один из указанных вариантов")
    return options[value]


def parse_date(value):
    return date.fromisoformat(value)


def parse_time(value):
    result = time.fromisoformat(value)
    if result.tzinfo is not None:
        raise ValueError("Укажите местное время в формате ЧЧ:ММ")
    return result


def historical_period():
    lower = ask("Начальная дата ГГГГ-ММ-ДД (Enter — без ограничения):")
    upper = ask("Последняя дата включительно (Enter — без ограничения):")
    start = datetime.combine(parse_date(lower), time.min) if lower else None
    end = datetime.combine(parse_date(upper) + timedelta(days=1), time.min) if upper else None
    if start is not None and end is not None and start >= end:
        raise ValueError("Последняя дата должна быть не раньше начальной")
    return {"start": start, "end": end}


def interval_size():
    return choose("Интервал в минутах 5 / 10 / 15 / 30 / 60 (Enter — 15):",
                  {str(size): size for size in traffic.INTERVALS}, default=15)


def show_table(title, frame, columns=None):
    print(f"\n{title}")
    if frame.empty:
        print("Нет данных за выбранный период.")
        return
    frame = frame.loc[:, columns] if columns is not None else frame
    frame = frame.rename(columns=LABELS)
    for index in range(0, len(frame), 30):
        print(frame.iloc[index:index + 30].map(
            lambda value: "—" if pd.isna(value) else f"{value:.2f}" if isinstance(value, Decimal) else value
        ).to_string(index=False, float_format=lambda value: f"{value:.3f}"))
        if index + 30 < len(frame):
            answer = choose("Enter — ещё строки, 1 — следующая таблица, 0 — в меню:",
                            {"1": "skip", "0": "back"}, default="more")
            if answer == "skip":
                break
            if answer == "back":
                raise BackToMenu


def available_venues(session, campus_id):
    return repo.get_venues(session) if campus_id is None else repo.get_campus_venues(session, campus_id)


def show_venues(venues):
    if not venues:
        raise ValueError("В выбранном кампусе нет заведений")
    print("Доступные заведения")
    for venue in venues:
        print(f"  {venue.id} — {venue.name}")


def select_venue(venues, prompt="ID заведения:"):
    return choose(prompt, {str(venue.id): venue for venue in venues})


def selection(venues):
    show_venues(venues)
    raw = ask("ID заведения или Enter для всех:")
    if not raw:
        return [venue.id for venue in venues]
    if not any(str(venue.id) == raw for venue in venues):
        raise ValueError("Укажите ID из списка заведений")
    return [int(raw)]


def sales_summary(session, venues, *, separate=False):
    filters = dict(venue_ids=selection(venues), **historical_period())
    if separate:
        frame = analytics.venue_statistics(session, **filters)
    else:
        frame = pd.DataFrame([asdict(analytics.calculate_metrics(session, **filters))])
    show_table("Статистика чеков и продаж", frame)
    print("Число чеков служит приближённым показателем потока покупателей.")


def sales_by_dish(session, venues):
    filters = dict(venue_ids=selection(venues), **historical_period())
    order = choose("Сортировка: 1 — количество, 2 — выручка (Enter — количество):",
                   {"1": "units_sold", "2": "revenue"}, default="units_sold")
    show_table("Продажи блюд", analytics.dish_sales(session, **filters, sort_by=order))


def production_report(session, venues):
    filters = dict(venue_ids=selection(venues), **historical_period())
    for group_by, title, detail in (
        ("venue", "Итоги производства и себестоимость списаний", []),
        ("dish", "Списания по блюдам", ["dish"]),
        ("weekday", "Списания по дням недели", ["weekday"]),
    ):
        frame = analytics.production_statistics(
            session, venue_ids=filters["venue_ids"], group_by=group_by,
            start=filters["start"].date() if filters["start"] else None,
            end=filters["end"].date() if filters["end"] else None,
        )
        if group_by == "venue":
            for venue_name in frame.loc[~frame.has_data, "venue_name"]:
                print(f"{venue_name}: данные о производстве отсутствуют.")
        frame.loc[:, "waste_rate"] = frame.waste_rate.map(
            lambda value: value * 100 if not pd.isna(value) else value
        )
        frame["weekday"] = frame.weekday.map(dict(enumerate(WEEKDAYS)))
        show_table(title, frame.loc[frame.has_data], [
            "venue_name", *detail, "prepared_portions", "written_off_portions",
            "waste_rate", "production_cost", "writeoff_cost",
        ])


def show_peak(peak):
    if peak is None:
        return "нет данных"
    count = f"{peak.receipt_count:g}"
    mode = {
        "interval_count": "факт", "weekday_mean": "среднее по дню недели",
        "mean_common_dates": "среднее по общим датам",
    }[peak.aggregation]
    return f"{peak.interval_start} — {peak.interval_end}, {count} чеков ({mode})"


def traffic_report(session, venues):
    filters = dict(venue_ids=selection(venues), **historical_period(), interval_minutes=interval_size())
    mode = choose("Пик: 1 — за весь период, 2 — по дню недели, 3 — по дате (Enter — весь период):",
                  {"1": "period", "2": "weekday", "3": "day"}, default="period")
    peak_filters = {}
    if mode == "weekday":
        peak_filters["weekday"] = choose(
            "День недели (1 — понедельник, 7 — воскресенье):", {str(i + 1): i for i in range(7)},
        )
    elif mode == "day":
        peak_filters["day"] = parse_date(ask("Дата пика ГГГГ-ММ-ДД:"))
    peaks = traffic.find_peak_intervals(session, **filters, **peak_filters)
    for peak in peaks:
        print(f"{peak.venue_name}. Пик — {show_peak(peak)}")
    if not peaks:
        print("Пик не найден за выбранный период.")
    show_table("Чеки по интервалам", traffic.traffic_series(session, **filters))
    heatmap = traffic.traffic_heatmap(session, **filters)
    heatmap["weekday"] = heatmap.weekday.map(dict(enumerate(WEEKDAYS)))
    show_table("Средние по дням недели и времени", heatmap)


def traffic_lag_report(session, venues):
    show_venues(venues)
    source = select_venue(venues, "ID исходного заведения:")
    target = select_venue(venues, "ID целевого заведения:")
    filters = dict(**historical_period(), interval_minutes=interval_size())
    result = traffic.analyze_traffic_lag(session, source.id, target.id, **filters)
    show_table(f"{source.name} → {target.name}", result.correlations)
    lag = result.best_positive_lag_minutes
    print(f"Лучший положительный лаг — {lag} мин." if lag else "Положительный лаг не выделился.")
    if result.max_positive_correlation is not None:
        print(f"Максимальная положительная корреляция — {result.max_positive_correlation:.3f}.")
    print(f"Пик исходного заведения — {show_peak(result.source_peak)}.")
    print(f"Пик целевого заведения — {show_peak(result.target_peak)}.")
    if result.peak_difference_minutes is not None:
        print(f"Разница времени пиков (целевое минус исходное) — {result.peak_difference_minutes:g} мин.")
    print(traffic.CAUSALITY_NOTE)


def substitute_report(session, venues):
    show_venues(venues)
    source = ask("ID исходного заведения или Enter для всех связей кампуса:")
    filters = dict(venue_ids=[venue.id for venue in venues], **historical_period(), interval_minutes=interval_size())
    if source and source not in {str(venue.id) for venue in venues}:
        raise ValueError("Укажите ID из списка заведений")
    shift = ask("Смещение в минутах (Enter — один интервал, «авто» — по потоку):")
    lag = None if shift.lower() == "авто" else (int(shift) if shift else filters["interval_minutes"])
    order = choose("Сортировка: 1 — корреляция, 2 — с лагом, 3 — продажи (Enter — корреляция):",
                   {"1": "correlation", "2": "lag_correlation", "3": "units_sold"}, default="correlation")
    frame = substitutes.analyze_substitutes(session, **filters, lag_minutes=lag, sort_by=order)
    if source:
        frame = frame.loc[frame.source_venue_id == int(source)]
    show_table("Блюда-заместители", frame, [
        col for col in substitutes.COLUMNS if not col.endswith("_id")
    ])
    print(substitutes.CAUSALITY_NOTE)


def forecast_frame(results):
    frame = pd.DataFrame([asdict(row) for row in results])
    if not frame.empty:
        frame["load_percent"] = frame.load_ratio * 100
        frame["hours_status"] = frame.hours_status.map({"confirmed": "подтверждены", "unknown": "не подтверждены"})
    return frame


def forecast_report(session, venues):
    day = parse_date(ask("Дата прогноза ГГГГ-ММ-ДД:"))
    start = parse_time(ask("Начало интервала ЧЧ:ММ:"))
    end = parse_time(ask("Конец интервала ЧЧ:ММ:"))
    ids = selection(venues)
    result = forecast.compare_load(session, day, start, end, venue_ids=ids)
    for issue in result.errors.values():
        print(issue)
    columns = [
        "venue_name", "expected_receipts", "capacity_per_hour", "load_percent",
        "load_status", "free_capacity", "overload", "hours_status", "historical_days_count",
    ]
    show_table("Прогноз загруженности", forecast_frame(result.forecasts), columns)
    if result.forecasts and choose("Показать динамику? 1 — да, Enter — в меню:", {"1": True}, default=False):
        dynamics = forecast.forecast_series(
            session, day, start, end, venue_ids=[row.venue_id for row in result.forecasts],
            interval_minutes=interval_size(),
        )
        show_table("Прогноз по интервалам", forecast_frame(dynamics.forecasts),
                   ["start_time", "end_time", *columns])


def backtest_report(session, venues):
    ids = selection(venues)
    start = ask("Начало интервала ЧЧ:ММ (Enter — прогноз по целым суткам):")
    end = ask("Конец интервала ЧЧ:ММ:") if start else None
    result = forecast.backtest_forecast(
        session, venue_ids=ids,
        start_time=parse_time(start) if start else None,
        end_time=parse_time(end) if end is not None else None,
    )
    print("История — 9–20 ноября 2026. Проверка — 23–27 ноября 2026.")
    show_table("Средняя абсолютная ошибка", result.mae)
    show_table("Факт и прогноз по дням", result.daily)


def optional_value(prompt, parser, *, minimum=None):
    value = ask(prompt)
    if not value:
        return {}
    if value == "-":
        return {"value": None}
    parsed = parser(value)
    if minimum is not None and parsed < minimum:
        raise ValueError(f"Минимальное значение — {minimum}")
    return {"value": parsed}


def collect_settings(fields):
    changes = {}
    for field, prompt, parser, minimum in fields:
        parsed = optional_value(prompt, parser, minimum=minimum)
        if parsed:
            changes[field] = parsed["value"]
    return changes


def confirmed():
    return choose("Сохранить изменения? Введите «да» для подтверждения (Enter — отмена):",
                  {"да": True, "нет": False}, default=False)


def settings(session, venues):
    show_venues(venues)
    venue = select_venue(venues)
    opening, closing = venue.opening_time, venue.closing_time
    print(f"{venue.name}. Пропускная способность, заказов в час — {venue.capacity_per_hour or 'не задана'}.")
    print(f"Начало работы — {opening if opening is not None else 'не задано'}.")
    print(f"Конец работы — {closing if closing is not None else 'не задан'}.")

    print(f"Предзаказы — {'включены' if venue.supports_preorders else 'выключены'}.")
    action = choose("1 — пропускная способность и часы, 2 — меню и партии, 3 — цены и себестоимость, "
                    "4 — предзаказы, 0 — назад:",
                    {"1": "venue", "2": "menu", "3": "prices", "4": "preorders", "0": "back"})
    if action == "back":
        return
    if action == "preorders":
        enabled = choose("1 — включить предзаказы, 2 — выключить:", {"1": True, "2": False})
        if confirmed():
            repo.update_venue_settings(session, venue.id, supports_preorders=enabled)
            print("Настройка предзаказов сохранена.")
        return
    print("Enter сохраняет текущее поле, «-» очищает настройку.")
    if action == "venue":
        changes = collect_settings((
            ("capacity_per_hour", "Заказов в час:", int, 1),
            ("opening_time", "Начало работы ЧЧ:ММ:", parse_time, None),
            ("closing_time", "Конец работы ЧЧ:ММ:", parse_time, None),
        ))
        new_opening, new_closing = changes.get("opening_time", opening), changes.get("closing_time", closing)
        if new_opening is not None and new_opening == new_closing:
            raise ValueError("Начало и конец работы должны различаться")
        if changes and confirmed():
            repo.update_venue_settings(session, venue.id, **changes)
            print("Настройки заведения сохранены.")
        return

    menu = repo.get_menu(session, venue.id)
    if action == "prices":
        show_table("Цены меню", pd.DataFrame([
            {"ID": dish.id, "Блюдо": dish.name,
             "Цена, ₽": dish.current_price_rub, "Себестоимость порции, ₽": dish.unit_cost_rub}
            for dish in menu
        ]))
    else:
        show_table("Меню заведения", pd.DataFrame([
            dict(dish_id=dish.id, dish=dish.name, batch_size=dish.batch_size,
                 batch_unit=dish.batch_unit, cooking_minutes=dish.cooking_minutes)
            for dish in menu
        ]))
    if not menu:
        return
    dish = choose("ID блюда для изменения (Enter — в меню):",
                  {str(item.id): item for item in menu}, default=False)
    if dish:
        fields = (
            ("batch_size", "Порций в партии:", int, 1),
            ("batch_unit", "Единица партии:", str, None),
            ("cooking_minutes", "Время приготовления в минутах:", int, 0),
        ) if action == "menu" else (
            ("current_price_rub", "Цена порции в рублях:", menu_money, None),
            ("unit_cost_rub", "Себестоимость порции в рублях:", menu_money, None),
        )
        changes = collect_settings(fields)
        if changes and confirmed():
            repo.update_menu_item_settings(session, dish.id, **changes)
            print("Производственные параметры блюда сохранены.")


def menu_money(value):
    amount = economics.nonnegative(value, "Сумма в рублях")
    if amount >= 10**10 or amount.as_tuple().exponent < -2:
        raise ValueError("Укажите сумму до 10 миллиардов с точностью до копеек")
    return amount


def select_dish(session, venues):
    show_venues(venues)
    venue = select_venue(venues)
    menu = [item for item in repo.get_menu(session, venue.id) if item.is_active]
    if not menu:
        raise ValueError("В заведении нет активных блюд")
    for item in menu:
        print(f"  {item.id} — {item.name}")
    return choose("ID блюда:", {str(item.id): item for item in menu})


def production_options(*, optimize=True):
    method = choose("Метод: 1 — максимум, 2 — среднее (Enter — максимум):",
                    {"1": "max", "2": "mean"}, default="max")
    stock = ask("Страховой запас в порциях (Enter — 0):")
    options = dict(method=method, safety_stock=economics.nonnegative(stock or "0", "Страховой запас"))
    if optimize:
        shortage = ask("Допустимый дефицит от целевого объёма (Enter — 0):")
        options["allowed_shortage"] = economics.nonnegative(shortage or "0", "Допустимый дефицит")
    return options


def demand_report(session, venues):
    dish = select_dish(session, venues)
    day = parse_date(ask("Дата прогноза ГГГГ-ММ-ДД:"))
    result = production.forecast_dish_demand(session, dish.id, day, **production_options(optimize=False))
    show_table("Прогноз спроса на блюдо", pd.DataFrame([asdict(result)]), [
        "dish_name", "historical_days_count", "historical_min", "historical_max",
        "expected_demand", "target_demand", "sellout_days",
    ])
    for warning in result.warnings:
        print(warning)


def optimize_report(session, venues):
    dish = select_dish(session, venues)
    day = parse_date(ask("Дата прогноза ГГГГ-ММ-ДД:"))
    options = production_options()
    baseline = ask("Базовый объём производства (Enter — по истории):")
    try:
        plan = production.optimize_production(
            session, dish.id, day,
            baseline_production=economics.nonnegative(baseline, "Базовый объём") if baseline else None,
            **options,
        )
    except production.ProductionError as exc:
        print(f"Оптимизация недоступна. {exc}. Проверьте настройки блюда в пункте 9.")
        return
    show_table("Оптимизация производства", pd.DataFrame([production.production_plan_record(plan)]), [
        "expected_demand", "target_demand", "batch_size", "batches", "recommended_portions",
        "reserved_portions", "remaining_planned_portions",
        "planned_expected_shortage", "planned_expected_waste", "planned_writeoff_cost",
        "financial_result_change",
    ])
    show_table("Базовый и рекомендуемый сценарии", pd.DataFrame([
        {"scenario": "Базовый", **asdict(plan.baseline)},
        {"scenario": "Рекомендуемый", **asdict(plan.batch_plan.economics)},
    ]))
    print(plan.reason)


def production_day_report(session, venues):
    ids = selection(venues)
    day = parse_date(ask("Дата плана ГГГГ-ММ-ДД:"))
    plan = production.generate_production_plan(session, day, venue_ids=ids, **production_options())
    print_production_table("План производства на день", plan)


def print_production_table(title, plan):
    columns = [
        "date", "venue_name", "dish_name", "expected_demand", "target_demand", "batches",
        "recommended_portions", "reserved_portions", "remaining_planned_portions",
        "planned_expected_waste", "planned_writeoff_cost",
        "planned_expected_shortage", "financial_result_change", "reason",
    ]
    show_table(title, plan.reindex(columns=columns))


def production_backtest_report(session, venues):
    ids = selection(venues)
    override = ask("Размер партии для всех блюд в проверке (Enter — размеры из настроек):")
    batch_sizes = (
        {dish.id: int(override) for venue_id in ids for dish in repo.get_menu(session, venue_id)}
        if override else None
    )
    result = production.backtest_production(
        session, venue_ids=ids, batch_sizes=batch_sizes, **production_options(),
    )
    print("Обучение — 9–20 ноября 2026. Проверка — 23–27 ноября 2026.")
    show_table("Итоги проверки производства", result.summary)
    show_table("Производство по дням", result.daily.reindex(columns=[
        "date", "venue_name", "dish_name", "actual_sold", "actual_prepared", "actual_waste",
        "recommended_portions", "modeled_waste", "modeled_shortage", "revenue_change",
        "production_cost_change", "financial_result_change", "reason",
    ]))


def recommendation_window():
    return dict(
        start_time=parse_time(ask("Начало интервала ЧЧ:ММ:")),
        end_time=parse_time(ask("Конец интервала ЧЧ:ММ:")),
        interval_minutes=interval_size(),
        acceptance_rate=economics.acceptance_fraction(
            ask("Коэффициент согласия от 0 до 1 (Enter — демонстрационные 0.5):") or "0.5"
        ),
    )


def print_load_table(title, frame):
    frame = frame.copy()
    for field in ("forecast_load", "interval_load", "peak_load", "alternative_load"):
        frame[field] = frame[field].mul(100) if field in frame else None
    if "alternative_dishes" in frame:
        frame["alternative_dishes"] = frame.alternative_dishes.map(
            lambda pairs: ", ".join(
                f"{pair['source_dish_name']} → {pair['substitute_dish_name']}"
                f" ({pair['source_price'] if pair['source_price'] is not None else '—'} → "
                f"{pair['substitute_price'] if pair['substitute_price'] is not None else '—'} ₽)"
                for pair in pairs
            ) if isinstance(pairs, tuple) else ""
        )
    show_table(title, frame.reindex(columns=[
        "date", "interval_start", "interval_end", "venue_name", "forecast_load", "peak_load",
        "interval_load", "severity", "alternative_venue_name", "alternative_load",
        "alternative_dishes", "reason",
    ]))
    if "transfer_potential_transfer" in frame:
        scenario = frame.loc[frame.transfer_potential_transfer.notna()]
        print("Условные оценки отдельных рекомендаций по текущим ценам меню и выбранному коэффициенту согласия.")
        show_table("Условная экономическая оценка", scenario.reindex(columns=[
            "date", "interval_start", "venue_name", "alternative_venue_name",
            "priced_pair_source_dish_name", "priced_pair_substitute_dish_name",
            "transfer_potential_transfer", "transfer_acceptance_rate", "transfer_expected_transfer",
            "revenue_impact_modeled_substitutions", "revenue_impact_source_revenue_change",
            "revenue_impact_target_revenue_change", "revenue_impact_combined_revenue_change",
            "source_waste_impact_waste_change", "source_waste_impact_writeoff_cost_change",
        ]))


def load_recommendation_report(session, venues, campus_id):
    ids = selection(venues)
    day = parse_date(ask("Дата прогноза ГГГГ-ММ-ДД:"))
    options = recommendation_window()
    rows = recommendations.generate_load_recommendations(session, day, campus_id=campus_id, **options)
    report = pd.DataFrame([recommendations.recommendation_record(row) for row in rows if row.venue_id in ids])
    print_load_table("Рекомендации по загруженности", report)


def weekly_report(session, campus_id, *, export=False):
    campus_id = select_campus(campuses(session), campus_id)
    first = parse_date(ask("Дата начала плана ГГГГ-ММ-ДД:"))
    last = parse_date(ask("Дата конца плана включительно ГГГГ-ММ-ДД:"))
    plan = recommendations.generate_weekly_recommendations(
        session, first, last, campus_id=campus_id, **recommendation_window(), **production_options(),
    )
    if export:
        raw_path = ask("Путь к новому CSV (Enter — foodflow-week.csv):")
        path = recommendations.export_weekly_recommendations(plan, Path(raw_path or "foodflow-week.csv"))
        print(f"План экспортирован в {path.resolve()}.")
    else:
        print_load_table("Недельные рекомендации по нагрузке", plan.loc[plan.kind == "load"])
        print_production_table("Недельные рекомендации по производству", plan.loc[plan.kind == "production"])



def order_status(value):
    return {
        orders.OrderStatus.PENDING: "Ожидает подтверждения",
        orders.OrderStatus.CONFIRMED: "Подтверждён",
        orders.OrderStatus.COMPLETED: "Выдан",
        orders.OrderStatus.CANCELLED: "Отменён",
    }[value]


def show_orders(session, venues, entries):
    names = {venue.id: venue.name for venue in venues}
    dishes = {dish.id: dish.name for venue in venues for dish in repo.get_menu(session, venue.id)}
    show_table("Предзаказы", pd.DataFrame([
        {
            "ID заказа": entry.id, "venue_name": names[entry.venue_id],
            "dish_name": dishes[entry.menu_item_id], "Заказчик": entry.customer_name,
            "Порций": entry.quantity, "Цена порции, ₽": entry.unit_price_rub,
            "Сумма, ₽": entry.total_price_rub, "Дата получения": entry.pickup_date,
            "Время получения": entry.pickup_time, "Статус": order_status(entry.status),
        }
        for entry in entries
    ]))


def order_create_report(session, venues):
    supported = [venue for venue in venues if venue.is_active and venue.supports_preorders]
    if not supported:
        raise ValueError("Включите предзаказы для нужного заведения в пункте 9, действие 4")
    dish = select_dish(session, supported)
    name = ask("Имя или демонстрационный ID заказчика:")
    quantity = int(ask("Количество порций:"))
    day = parse_date(ask("Дата получения ГГГГ-ММ-ДД:"))
    picked = ask("Время получения ЧЧ:ММ (Enter — без времени):")
    pickup = parse_time(picked) if picked else None
    print(f"{dish.name}, {quantity} порц. на {day}. Цена порции в меню — {dish.current_price_rub} ₽.")
    if not confirmed():
        return
    entry = orders.create_order(
        session, venue_id=dish.venue_id, dish_id=dish.id, customer_name=name,
        quantity=quantity, pickup_date=day, pickup_time=pickup,
    )
    print(f"Заказ №{entry.id} создан на {entry.total_price_rub:.2f} ₽. Ожидает подтверждения управляющего.")


def order_list_report(session, venues):
    ids = selection(venues)
    day = ask("Дата получения ГГГГ-ММ-ДД (Enter — все даты):")
    status = ask("Статус pending / confirmed / completed / cancelled (Enter — все):")
    customer = ask("Имя или ID заказчика (Enter — все):")
    show_orders(session, venues, orders.get_orders(
        session, venue_ids=ids, pickup_date=parse_date(day) if day else None,
        status=status or None, customer_name=customer or None,
    ))


def order_transition_report(session, venues):
    entry = orders.get_order(session, int(ask("ID заказа из списка в пункте 20:")))
    if entry is None or entry.venue_id not in {venue.id for venue in venues}:
        raise ValueError("Заказ не найден в выбранном кампусе")
    show_orders(session, venues, [entry])
    action = choose(
        "1 — подтвердить, 2 — отменить, 3 — оформить выдачу, 0 — назад:",
        {"1": orders.confirm_order, "2": orders.cancel_order, "3": orders.complete_order, "0": False},
    )
    if action and confirmed():
        updated = action(session, entry.id)
        print(f"Заказ №{updated.id}. Статус — {order_status(updated.status)}.")


def order_reserve_report(session, venues):
    ids = selection(venues)
    day = parse_date(ask("Дата получения ГГГГ-ММ-ДД:"))
    selected = {venue.id: venue.name for venue in venues}
    records = []
    for venue_id in ids:
        reserved = orders.get_reserved_portions_by_venue(session, venue_id, day)
        for dish in repo.get_menu(session, venue_id):
            if dish.id in reserved:
                records.append({
                    "venue_name": selected[venue_id], "dish_id": dish.id, "dish_name": dish.name,
                    "reserved_portions": reserved[dish.id],
                })
    show_table("Подтверждённые резервы по блюдам", pd.DataFrame(records))



def campuses(session):
    return {
        campus.id: f"{university.name} / {campus.name}"
        for university in repo.get_universities(session)
        for campus in repo.get_campuses(session, university.id)
    }


def select_campus(all_campuses, current):
    if not all_campuses:
        print("В базе нет кампусов.")
        return current
    for campus_id, name in all_campuses.items():
        print(f"  {campus_id} — {name}")
    return choose("ID кампуса (Enter — оставить текущий):",
                  {str(campus_id): campus_id for campus_id in all_campuses}, default=current)


def run(engine):
    with Session(engine) as session:
        all_campuses = campuses(session)
    current = next(iter(all_campuses), None)
    actions = {
        "1": sales_summary, "2": lambda session, venues: sales_summary(session, venues, separate=True),
        "3": traffic_report, "4": sales_by_dish, "5": production_report, "6": traffic_lag_report,
        "7": substitute_report, "8": forecast_report, "9": settings, "11": backtest_report,
        "12": demand_report, "13": optimize_report, "14": production_day_report,
        "15": production_backtest_report,
        "16": lambda session, venues: load_recommendation_report(session, venues, current),
        "17": lambda session, venues: weekly_report(session, current),
        "18": lambda session, venues: weekly_report(session, current, export=True),
        "19": order_create_report, "20": order_list_report,
        "21": order_transition_report, "22": order_reserve_report,
    }
    while True:
        print(MENU)
        print(f"Кампус — {all_campuses.get(current, 'все зарегистрированные заведения')}.")
        print("Введите :назад в любой форме для возврата в главное меню.")
        try:
            choice = ask("Действие:")
            if choice == "0":
                return
            if choice == "10":
                current = select_campus(all_campuses, current)
                continue
            if choice not in actions:
                raise ValueError("Выберите номер из главного меню")
            with Session(engine) as session, session.begin():
                actions[choice](session, available_venues(session, current))
        except BackToMenu:
            continue
        except (EOFError, KeyboardInterrupt):
            print()
            return
        except (ValueError, LookupError, SQLAlchemyError, OverflowError, OSError) as exc:
            print(f"Не удалось выполнить действие. {exc}")


def main():
    parser = argparse.ArgumentParser(description="Консоль разработчика FoodFlow")
    parser.add_argument("--db", type=Path, default=DATABASE_PATH, help="путь к готовой базе SQLite")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.exit(1, f"База не найдена: {args.db}. Подготовьте её командами init_db и import_dataset.\n")
    engine = make_engine(args.db)
    try:
        run(engine)
    except SQLAlchemyError as exc:
        parser.exit(1, f"Не удалось открыть базу FoodFlow: {exc}\n")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
