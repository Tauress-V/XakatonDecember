from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import streamlit as st
from sqlalchemy.orm import Session

from core import balancing, production, recommendations, traffic
from core.database import repository as repo
from scripts.setup_demo import DEMO_DAY
from views import analysis
from views.common import day_range, number, percent, rub, table, time_range
from views.order_pages import show_orders

PAGES = ["Сводка", "Аналитика точки", "Потоки кампуса", "Блюда-заместители", "План на неделю",
         "Производство", "Экономика", "Предзаказы", "Меню и настройки"]

PRODUCTION_COLUMNS = {
    "dish_name": "Блюдо", "historical_expected_demand": "Исторический прогноз спроса",
    "expected_demand": "Спрос с учётом резерва", "target_demand": "Целевой объём",
    "batch_size": "Размер партии", "batch_unit": "Единица", "batches": "Партий",
    "recommended_portions": "Приготовить порций", "reserved_portions": "Подтверждённый резерв",
    "remaining_planned_portions": "После резерва", "planned_expected_waste": "Ожидаемые списания",
    "planned_expected_shortage": "Возможный дефицит", "revenue_change": "Изменение выручки, ₽",
    "cost_change": "Изменение затрат, ₽", "financial_result_change": "Изменение финрезультата, ₽",
    "reason": "Пояснение",
}
BACKTEST_COLUMNS = {
    "dish_name": "Блюдо", "actual_prepared": "Приготовлено", "recommended_portions": "По модели",
    "actual_waste": "Исторические списания", "modeled_waste": "Расчётные списания",
    "modeled_shortage": "Возможный дефицит", "revenue_change": "Изменение выручки, ₽",
    "production_cost_change": "Изменение затрат, ₽", "financial_result_change": "Изменение финрезультата, ₽",
    "reason": "Пояснение",
}


def render(engine, session, campus_id, venues):
    st.title("Кабинет точки питания")
    names = {venue.id: venue.name for venue in venues}
    if not names:
        st.info("В кампусе пока нет заведений.")
        return
    venue_column, page_column = st.columns(2)
    default_venue = next((index for index, venue in enumerate(venues) if venue.type == "cafeteria"), 0)
    venue_id = venue_column.selectbox("Моё заведение", names, index=default_venue, format_func=names.__getitem__)
    venue = repo.get_venue(session, venue_id)
    page = page_column.selectbox("Раздел кабинета", PAGES)
    if page == "Сводка":
        analysis.overview(session, venue_id)
        quota_panel(engine, session, campus_id, venue)
    elif page == "Аналитика точки":
        analysis.traffic_views(session, {venue_id: venue.name}, campus_comparison=False)
    elif page == "Потоки кампуса":
        active = sorted((venue for venue in venues if venue.is_active), key=lambda venue: venue.type != "cafeteria")
        active_names = {venue.id: venue.name for venue in active}
        analysis.traffic_views(session, active_names, campus_comparison=True)
    elif page == "Блюда-заместители":
        analysis.substitute_view(session, venue_id, list(names))
    elif page == "План на неделю":
        weekly(session, campus_id, venue_id)
    elif page == "Производство":
        production_view(session, venue_id)
    elif page == "Экономика":
        backtest_view(session, venue_id)
    elif page == "Предзаказы":
        show_orders(engine, session, venue_id=venue_id)
    else:
        settings(engine, session, venue)


def quota_panel(engine, session, campus_id, venue):
    st.header("Активные рекомендации")
    st.write("Выдача приостановлена." if venue.recommendations_paused else "Выдача разрешена настройками точки.")
    if st.button("Возобновить выдачу" if venue.recommendations_paused else "Приостановить выдачу"):
        with Session(engine) as write, write.begin():
            write.connection().exec_driver_sql("BEGIN IMMEDIATE")
            repo.update_venue_settings(write, venue.id, recommendations_paused=not venue.recommendations_paused)
        st.rerun()
    left, right = st.columns(2)
    day = left.date_input("Дата посещения", DEMO_DAY, format="DD.MM.YYYY")
    at = right.time_input("Начало 15-минутного интервала", time(12, 45), step=900)
    if day is None or at is None:
        st.info("Выберите дату и начало интервала.")
        return
    slot = traffic.bucket_start(datetime.combine(day, at), balancing.INTERVAL_MINUTES)
    end = slot + timedelta(minutes=balancing.INTERVAL_MINUTES)
    st.caption(f"Интервал {slot:%H:%M}–{end:%H:%M}")
    quota = balancing.campus_quota(session, campus_id, slot)
    row = quota.venues[venue.id]
    st.subheader("Исторический прогноз")
    if row.forecast:
        st.write(f"Ожидается {number(row.forecast.expected_receipts)} чеков · "
                 f"вместимость {number(row.forecast.interval_capacity)} заказов за 15 минут · "
                 f"нагрузка {percent(row.forecast.load_ratio)}.")
    if row.error:
        st.caption(row.error)
    st.subheader("Квоты и консервативный сценарий")
    st.write(f"Страховой резерв {percent(quota.safety_reserve)} · начальная квота {number(row.initial, 0)} · "
             f"выдано {row.issued} · осталось {number(row.remaining, 0)}.")
    if row.potential_load is not None:
        potential = row.forecast.expected_receipts + row.issued
        st.write(f"Если по каждому выданному предложению придёт посетитель, суммарный поток составит "
                 f"{number(potential)} чеков, нагрузка — {percent(row.potential_load)}.")
    if row.paused:
        st.caption("Новые предложения приостановлены. Ранее выданные продолжают учитываться.")
    st.write(f"Кампус · выдано за интервал {quota.interval_issued}, текущий предел {quota.interval_limit} · "
             f"за календарный час {quota.hourly_issued} из {quota.hourly_limit} · "
             f"дополнительно доступно сейчас {quota.available}.")


def weekly(session, campus_id, venue_id):
    st.header("Недельный аналитический план")
    first, last = day_range(date(2026, 11, 30), date(2026, 12, 4), "week")
    start, end = time_range(time(11), time(15), "week_hours")
    with st.spinner("Рассчитываем план по заведениям кампуса…"):
        plan = recommendations.generate_weekly_recommendations(
            session, first, last, campus_id=campus_id, start_time=start, end_time=end,
            shared_reserve=balancing.get_settings(session, campus_id)[0],
        )
    frame = plan.loc[plan.kind == "load"]
    if "alternative_venue_id" not in frame:
        st.info("Для выбранного периода отсутствует план потоков.")
        return
    incoming = frame.alternative_venue_id.eq(venue_id).fillna(False)
    frame = frame.loc[(frame.venue_id == venue_id) | incoming].copy()
    frame["direction"] = "Собственное заведение"
    frame.loc[frame.recommendation_type.eq("relieve"), "direction"] = "Разгрузить свою точку"
    frame.loc[incoming, "direction"] = "Принять поток"
    frame["pairs"] = frame.alternative_dishes.map(
        lambda pairs: ", ".join(f"{pair['source_dish_name']} → {pair['substitute_dish_name']}" for pair in pairs)
        if isinstance(pairs, tuple) else ""
    )
    for column in ("interval_load", "forecast_load", "peak_load"):
        if column in frame:
            frame[column] = frame[column].map(percent)

    frame = frame.sort_values(["date", "interval_start", "venue_name"])
    labels = {
        "date": "Дата", "direction": "Направление", "interval_start": "Начало", "interval_end": "Конец",
        "venue_name": "Источник", "interval_load": "Прогноз интервала", "forecast_load": "Средняя нагрузка",
        "peak_load": "Пиковая нагрузка",
        "alternative_venue_name": "Альтернатива", "pairs": "Блюда-заместители",
        "transfer_potential_transfer": "Допустимый перенос",
        "revenue_impact_combined_revenue_change": "Изменение выручки по сценарию, ₽",
        "source_waste_impact_waste_change": "Изменение списаний, порций", "reason": "Объяснение",
    }
    st.caption("Выручка и списания рассчитаны для отдельных условных сценариев. Общий эффект не суммируется.")
    table(frame, labels)
    if not frame.empty:
        export = frame[[column for column in labels if column in frame]].rename(columns=labels)
        with TemporaryDirectory() as directory:
            path = recommendations.export_weekly_recommendations(export, Path(directory) / "foodflow-week.csv")
            st.download_button("Скачать план CSV", path.read_bytes(), file_name=path.name, mime="text/csv")
    active_opportunities(session, campus_id, frame)


def active_opportunities(session, campus_id, frame):
    st.subheader("Квоты активной выдачи")
    st.caption("Состояние на момент расчёта. Общий лимит действует для всех альтернатив в одном интервале.")
    slots = {}
    for row in frame.loc[frame.recommendation_type.eq("relieve")].dropna(subset=["alternative_venue_id"]).itertuples():
        arrival = datetime.combine(row.date, row.interval_start)
        slot = traffic.bucket_start(arrival, balancing.INTERVAL_MINUTES)
        slots.setdefault(slot, set()).add(row.alternative_venue_id)
    entries = []
    for slot, venue_ids in sorted(slots.items()):
        quota = balancing.campus_quota(session, campus_id, slot)
        end = slot + timedelta(minutes=balancing.INTERVAL_MINUTES)
        for venue_id in sorted(venue_ids):
            target = quota.venues[venue_id]
            entries.append({
                "date": slot.date(), "slot": f"{slot:%H:%M}–{end:%H:%M}", "venue": target.name,
                "issued": target.issued, "remaining": target.remaining, "campus": quota.available,
                "available": 0 if target.paused else min(quota.available, target.remaining or 0),
            })
    table(pd.DataFrame(entries), {
        "date": "Дата", "slot": "Интервал выдачи", "venue": "Альтернатива", "issued": "Выдано точке",
        "remaining": "Расчётная квота точки", "campus": "Осталось по кампусу", "available": "Доступно для точки",
    })


def production_view(session, venue_id):
    st.header("Производственный план")
    day = st.date_input("Дата производства", DEMO_DAY, format="DD.MM.YYYY")
    if day is None:
        st.info("Выберите дату производства.")
        return
    left, right = st.columns(2)
    stock = left.number_input("Страховой запас, порций", min_value=0, value=0)
    shortage = right.number_input("Допустимое снижение целевого объёма, порций", min_value=0, value=0)
    plan = production.generate_production_plan(session, day, venue_ids=[venue_id], safety_stock=stock,
                                               allowed_shortage=shortage)
    if not plan.empty and "planned_production_cost" in plan:
        plan["cost_change"] = plan.planned_production_cost - plan.baseline_production_cost
    if plan.empty or not plan.available.any():
        st.info("Для выбранной точки нет полного набора исторических данных и настроек партий.")
    table(plan, PRODUCTION_COLUMNS)


def backtest_view(session, venue_id):
    st.header("Проверка производственного плана на истории")
    st.caption("Обучение 9–20 ноября 2026 года. Проверка 23–27 ноября 2026 года. Результаты моделирования.")
    check = production.backtest_production(session, venue_ids=[venue_id])
    table(check.summary, BACKTEST_COLUMNS)
    valid = check.daily.loc[check.daily.available]
    if valid.empty:
        st.info("Недостаточно сопоставимых наблюдений для сравнения.")
        return
    summary = pd.DataFrame({
        "Показатель": ["Приготовленные порции", "Списанные порции"],
        "По истории": [valid.actual_prepared.sum(), valid.actual_waste.sum()],
        "По модели": [valid.recommended_portions.sum(), valid.modeled_waste.sum()],
    })
    st.bar_chart(summary, x="Показатель", y=["По истории", "По модели"], stack=False)
    with st.expander("По дням и блюдам"):
        table(check.daily, {"date": "Дата", **BACKTEST_COLUMNS})


def settings(engine, session, venue):
    st.header("Меню и настройки")
    if notice := st.session_state.pop("foodflow_settings_notice", None):
        st.success(notice)
    st.caption("Исходные часы, мощности и размеры партий демонстрационных заведений заданы условно.")
    with st.form(f"venue_settings_{venue.id}"):
        capacity = st.number_input("Пропускная способность, заказов в час", min_value=1,
                                   value=venue.capacity_per_hour)
        left, right = st.columns(2)
        opens = left.time_input("Открытие", venue.opening_time, step=60)
        closes = right.time_input("Закрытие", venue.closing_time, step=60)
        preorders = st.checkbox("Принимать предзаказы", value=venue.supports_preorders)
        if st.form_submit_button("Сохранить параметры заведения"):
            if (opens is None) != (closes is None) or (opens is not None and opens == closes):
                raise ValueError("Укажите разные часы открытия и закрытия либо оставьте оба поля пустыми.")
            with Session(engine) as write, write.begin():
                repo.update_venue_settings(write, venue.id, capacity_per_hour=capacity, opening_time=opens,
                                           closing_time=closes, supports_preorders=preorders)
            st.session_state["foodflow_settings_notice"] = "Настройки заведения сохранены."
            st.rerun()
    dishes = {dish.id: dish for dish in repo.get_menu(session, venue.id)}
    if not dishes:
        st.info("Меню пока пусто.")
        return
    table(pd.DataFrame([{"dish": dish.name, "price": rub(dish.current_price_rub), "batch": dish.batch_size}
                        for dish in dishes.values()]), {"dish": "Блюдо", "price": "Цена", "batch": "Размер партии"})
    selected = st.selectbox("Блюдо для редактирования", dishes, format_func=lambda key: dishes[key].name)
    dish = dishes[selected]
    with st.form(f"dish_settings_{dish.id}"):
        price = st.number_input("Текущая цена, ₽", min_value=0.0,
                                value=None if dish.current_price_rub is None else float(dish.current_price_rub))
        cost = st.number_input("Себестоимость порции, ₽", min_value=0.0,
                               value=None if dish.unit_cost_rub is None else float(dish.unit_cost_rub))
        batch = st.number_input("Размер партии, порций", min_value=1, value=dish.batch_size)
        unit = st.text_input("Единица производства", dish.batch_unit or "")
        minutes = st.number_input("Время приготовления, мин", min_value=0, value=dish.cooking_minutes)
        if st.form_submit_button("Сохранить параметры блюда"):
            with Session(engine) as write, write.begin():
                repo.update_menu_item_settings(write, dish.id, current_price_rub=None if price is None else Decimal(str(price)),
                                               unit_cost_rub=None if cost is None else Decimal(str(cost)),
                                               batch_size=batch, batch_unit=unit.strip() or None, cooking_minutes=minutes)
            st.session_state["foodflow_settings_notice"] = "Параметры блюда сохранены."
            st.rerun()

