from datetime import datetime, time, timedelta
from decimal import Decimal
from html import escape
from uuid import UUID

import streamlit as st
from sqlalchemy import select
from sqlalchemy.orm import Session

from core import balancing, forecast, lunch, orders, traffic
from core.database import repository as repo
from core.database.models import Category, MenuItem
from scripts.setup_demo import DEMO_DAY
from views.common import VENUE_TYPES, number, percent, rub, venue_hours
from views.order_pages import show_orders

browser_id = st.components.v2.component(
    "foodflow_visitor",
    js="""
    export default function({setStateValue}) {
        try {
            const key = "foodflow.visitor";
            let id = localStorage.getItem(key);
            if (!/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(id || "")) {
                if (crypto.randomUUID) {
                    id = crypto.randomUUID();
                } else {
                    const bytes = crypto.getRandomValues(new Uint8Array(16));
                    bytes[6] = (bytes[6] & 15) | 64;
                    bytes[8] = (bytes[8] & 63) | 128;
                    const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
                    id = [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16),
                        hex.slice(16, 20), hex.slice(20)].join("-");
                }
                localStorage.setItem(key, id);
            }
            setStateValue("visitor", id);
        } catch {
            setStateValue("visitor", "unavailable");
        }
    }
    """,
)


def render(engine, session, campus_id, venues):
    st.title("Что сегодня на обед?")
    state = browser_id(key="browser_id", default={"visitor": None}, on_visitor_change=lambda: None)
    try:
        visitor = UUID(state.visitor).hex if state.visitor else None
    except ValueError:
        visitor = None
    page = st.segmented_control("Страница студента", ["Обед и заведения", "Мои предзаказы"],
                                default="Обед и заведения", required=True, wrap=True)
    if page == "Мои предзаказы":
        if visitor:
            show_orders(engine, session, customer=visitor)
        else:
            st.info("Нужно разрешить хранение анонимного идентификатора в браузере.")
        return

    with st.container(key="student_timing"):
        day_col, arrival_col, start_col, end_col = st.columns(4)
        day = day_col.date_input("Дата посещения", DEMO_DAY, format="DD.MM.YYYY")
        start = start_col.time_input("Начало периода", time(12, 45), step=60)
        end = end_col.time_input("Конец периода", time(13, 25), step=60)
        arrival = arrival_col.time_input("Время прихода", start, step=60, key=f"arrival_{start}")
    valid_range = day is not None and start is not None and end is not None and start < end
    slot = None
    if not valid_range:
        st.warning("Укажите дату и диапазон времени, в котором конец позже начала.")
    elif arrival is None or not start <= arrival < end:
        st.warning("Выберите примерное время прихода внутри диапазона, чтобы получить предложение.")
    else:
        slot = traffic.bucket_start(datetime.combine(day, arrival), balancing.INTERVAL_MINUTES)
        slot_end = slot + timedelta(minutes=balancing.INTERVAL_MINUTES)
        st.caption(f"Интервал действия предложения {slot:%H:%M}–{slot_end:%H:%M}. "
                   "Вы можете выбрать любую точку и удобное время.")
    active = {venue.id: venue.name for venue in venues if venue.is_active}
    if not active:
        st.info("В кампусе пока нет действующих заведений.")
        return
    categories = dict(session.execute(
        select(Category.id, Category.name).join(MenuItem, MenuItem.category_id == Category.id)
        .where(MenuItem.venue_id.in_(active), MenuItem.is_active).distinct().order_by(Category.name)
    ).all())
    options = {"any": "Любая категория", "lunch": lunch.PREFERENCES["lunch"], **categories}
    left, right = st.columns(2)
    category = left.selectbox("Категория еды", options, format_func=options.__getitem__)
    budget = right.number_input("Бюджет, ₽", min_value=0.0, value=None, placeholder="Любой")
    menu = lunch.menu_offers(
        session, active, category if isinstance(category, str) else "any",
        Decimal(str(budget)) if budget is not None else None,
        category_id=category if isinstance(category, int) else None,
    )
    filtered = category != "any" or budget is not None
    assigned = balancing.get_assignment(session, campus_id, slot, visitor) if slot and visitor else None
    if st.button("Получить предложение FoodFlow", type="primary", disabled=not slot or not visitor):
        assigned = balancing.issue_recommendation(
            engine, campus_id=campus_id, slot=slot, visitor_id=visitor,
            eligible_venue_ids=menu.keys() if filtered else None,
        )
        if assigned is None:
            st.info("На выбранное время дополнительные рекомендации недоступны. "
                    "Вы можете самостоятельно выбрать любое подходящее заведение.")
    if state.visitor == "unavailable":
        st.info("Для получения предложения разрешите хранение анонимного идентификатора в браузере.")
    if assigned is not None:
        recommended_venue = repo.get_venue(session, assigned)
        with st.container(key="recommendation", border=True):
            st.markdown(f'<div class="offer"><div class="offer-label">Предложение FoodFlow</div>'
                        f'<h2>{escape(recommended_venue.name)}</h2></div>', unsafe_allow_html=True)
            dishes = menu.get(assigned, [])
            if dishes:
                st.markdown("**Подходящие блюда**")
                for option in dishes[:5]:
                    st.text(f"{option.name} · {rub(option.price)}")
            elif filtered:
                st.caption("Сохранённое предложение остаётся в силе. Текущим фильтрам не соответствуют блюда этой точки.")
            else:
                st.caption("Цены действующего меню пока недоступны.")
            st.caption("Предложение учитывает прогноз нагрузки, пропускную способность и выданные рекомендации.")

    st.header("Заведения кампуса")
    st.caption("Исходные часы работы и мощности демонстрационных точек заданы условно.")
    comparison = forecast.ForecastComparison([], {})
    short = comparison
    if valid_range:
        comparison = forecast.compare_load(
            session, day, start, end, venue_ids=active, history_days=balancing.HISTORY_DAYS,
        )
        short = forecast.forecast_series(
            session, day, start, end, venue_ids=active, allow_partial_hours=True,
            history_days=balancing.HISTORY_DAYS, align_to_clock=True,
        )
    predictions = {row.venue_id: row for row in comparison.forecasts}
    catalog = sorted((venue for venue in venues if venue.is_active), key=lambda venue: venue.name.casefold())
    for index in range(0, len(catalog), 3):
        with st.container(key=f"venue_cards_{index}"):
            columns = st.columns(min(3, len(catalog) - index))
            for column, venue in zip(columns, catalog[index:index + 3]):
                peak = max(
                    (row for row in short.forecasts if row.venue_id == venue.id),
                    key=lambda row: row.load_ratio, default=None,
                )
                with column.container(border=True):
                    venue_card(
                        engine, session, venue, predictions.get(venue.id), peak, comparison.errors.get(venue.id),
                        menu.get(venue.id, []), filtered, visitor, day, arrival,
                    )


def venue_card(engine, session, venue, prediction, peak, error, offers, filtered, visitor, day, arrival):
    st.html(f'<h3 class="venue-name">{escape(venue.name)}</h3>')
    st.caption(f"{VENUE_TYPES[venue.type]} · {venue_hours(venue)} · "
               f"{'Принимает предзаказы' if venue.supports_preorders else 'Без предзаказа'}")
    if peak and peak.load_ratio > 1:
        st.badge("Прогноз перегрузки", icon=":material/warning:", color="red")
    elif peak and peak.load_ratio > 0.75:
        st.badge("Высокая прогнозируемая нагрузка", color="orange")
    elif prediction:
        st.badge(f"Прогноз · {prediction.load_status} нагрузка", color="green" if prediction.load_ratio <= 0.5 else "blue")
    if filtered:
        if offers:
            st.caption(f"По фильтрам от {rub(offers[0].price)}")
        else:
            st.caption("По фильтрам блюд нет")
    dishes = [dish for dish in repo.get_menu(session, venue.id) if dish.is_active]
    if venue.supports_preorders:
        preorder = st.expander("Сделать предзаказ", key=f"venue_preorder_{venue.id}", on_change="rerun")
        if preorder.open:
            with preorder:
                orderable = {dish.id: f"{dish.name} · {rub(dish.current_price_rub)}"
                             for dish in dishes if dish.current_price_rub is not None}
                if visitor is None:
                    st.info("Для предзаказа браузеру нужен доступ к локальному хранилищу.")
                elif not orderable:
                    st.info("Пока нет блюд с указанной ценой для предзаказа.")
                else:
                    order_form(engine, venue.id, visitor, orderable, day, arrival)
    with st.expander("Прогноз и меню", key=f"venue_details_{venue.id}"):
        if prediction:
            st.write(f"Ожидается {number(prediction.expected_receipts)} чеков · "
                     f"средняя нагрузка {percent(prediction.load_ratio)}.")
            if prediction.hours_status != "confirmed":
                st.caption("Доступность на выбранное время не подтверждена.")
        else:
            st.caption(error or "Выберите дату и время для прогноза.")
        if peak:
            st.write(f"Пик {peak.start_time:%H:%M}–{peak.end_time:%H:%M} · {percent(peak.load_ratio)}")
        if not dishes:
            st.info("Меню пока недоступно.")
        for dish in dishes:
            st.html(f'<div class="dish-row"><strong>{escape(dish.name)}</strong>'
                    f'<b>{rub(dish.current_price_rub)}</b></div>')


def order_form(engine, venue_id, visitor, dishes, day, arrival):
    with st.form(f"preorder_{venue_id}"):
        dish = st.selectbox("Блюдо", dishes, format_func=dishes.__getitem__, key=f"preorder_dish_{venue_id}")
        quantity = st.number_input("Количество порций", min_value=1, value=1, key=f"preorder_quantity_{venue_id}")
        now = datetime.now()
        today = now.date()
        suggested_time = arrival or time(13)
        suggested_day = today + timedelta(days=suggested_time <= now.time())
        pickup = st.date_input("Дата получения", max(day or today, suggested_day), min_value=today,
                               format="DD.MM.YYYY", key=f"preorder_date_{venue_id}")
        at = st.time_input("Время получения", suggested_time, step=60, key=f"preorder_time_{venue_id}")
        if st.form_submit_button("Оформить предзаказ", type="primary"):
            if pickup is None or at is None:
                st.error("Укажите дату и время получения.")
                return
            try:
                with Session(engine) as write, write.begin():
                    order = orders.create_order(
                        write, venue_id=venue_id, dish_id=dish, customer_name=visitor, quantity=quantity,
                        pickup_date=pickup, pickup_time=at,
                    )
                    message = f"Предзаказ №{order.id} на {rub(order.total_price_rub)} ожидает подтверждения."
            except orders.OrderError as error:
                st.error(str(error))
            else:
                st.success(message)
                st.caption("Статус заказа доступен в разделе «Мои предзаказы».")

