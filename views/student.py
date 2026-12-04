from datetime import datetime, time
from decimal import Decimal
from html import escape
from uuid import UUID

import streamlit as st
from sqlalchemy import select
from sqlalchemy.orm import Session

from core import balancing, forecast, lunch, orders
from core.config import campus_now
from core.database import repository as repo
from core.database.models import Category, MenuItem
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


def slot_label(slot):
    return f"{slot:%H:%M}–{slot + lunch.VISIT_INTERVAL:%H:%M}"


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

    catalog = sorted((venue for venue in venues if venue.is_active), key=lambda venue: venue.name.casefold())
    if not catalog:
        st.info("В кампусе пока нет действующих заведений.")
        return
    active = {venue.id: venue.name for venue in catalog}
    now = campus_now()
    today = now.date()
    date_column, time_column, category_column, budget_column = st.columns(4)
    selected_date = date_column.date_input(
        "Дата посещения", value=today, format="DD.MM.YYYY", required=True, key="student_visit_date",
    ) or today
    is_today = selected_date == today
    start = now if is_today else datetime.combine(selected_date, time.min)
    slots = lunch.visit_slots(start, catalog)
    slot_options = {slot_label(slot): slot for slot in slots}
    selected_label = time_column.selectbox(
        "Интервал посещения", list(slot_options), key="student_visit_interval",
        placeholder="Выберите интервал" if slots else "Нет доступных интервалов",
    )
    slot = slot_options.get(selected_label)
    if not slots:
        st.info("На выбранную дату нет доступных интервалов. Меню заведений можно посмотреть ниже.")
    if not is_today:
        st.caption("Предзаказы доступны на сегодня.")
    categories = dict(session.execute(
        select(Category.id, Category.name).join(MenuItem, MenuItem.category_id == Category.id)
        .where(MenuItem.venue_id.in_(active), MenuItem.is_active).distinct().order_by(Category.name)
    ).all())
    options = {"any": "Любая категория", "lunch": lunch.PREFERENCES["lunch"], **categories}
    category = category_column.selectbox("Категория еды", options, format_func=options.__getitem__)
    budget = budget_column.number_input("Бюджет, ₽", min_value=0.0, value=None, placeholder="Любой")
    menu = lunch.menu_offers(
        session, active, category if isinstance(category, str) else "any",
        Decimal(str(budget)) if budget is not None else None,
        category_id=category if isinstance(category, int) else None,
    )
    filtered = category != "any" or budget is not None
    open_venues = slots.get(slot, set())
    comparison = balancing.forecast_slot(session, slot, venue_ids=active) if slot else forecast.ForecastComparison([], {})
    predictions = {row.venue_id: row for row in comparison.forecasts}
    assigned = balancing.get_assignment(session, campus_id, slot, visitor) if slot and visitor else None
    if st.button("Получить предложение FoodFlow", type="primary", disabled=slot is None or visitor is None,
                 key=f"get_offer_{slot:%Y%m%d_%H%M}" if slot else "get_offer_no_slot"):
        assigned = balancing.issue_recommendation(
            engine, campus_id=campus_id, slot=slot, visitor_id=visitor,
            eligible_venue_ids=menu.keys() if filtered else None,
        )
        if assigned not in active:
            visit_options = [
                venue for venue in catalog if venue.id in open_venues and not venue.recommendations_paused
                and (not filtered or venue.id in menu)
            ]
            visit_options.sort(key=lambda venue: (
                venue.id not in predictions,
                predictions[venue.id].load_ratio if venue.id in predictions else 0,
                venue.opening_time is None or venue.closing_time is None,
            ))
            if visit_options:
                names = ", ".join(venue.name for venue in visit_options[:3])
                st.info("Дополнительное предложение на этот интервал недоступно. "
                        f"Варианты для самостоятельного выбора — {names}.")
            else:
                st.info("На этот интервал нет подходящих вариантов. Попробуйте другое время или измените фильтры.")
    if state.visitor == "unavailable":
        st.info("Для получения предложения разрешите хранение анонимного идентификатора в браузере.")
    if assigned in active:
        with st.container(key="recommendation", border=True):
            st.markdown(f'<div class="offer"><div class="offer-label">Предложение FoodFlow</div>'
                        f'<h2>{escape(active[assigned])}</h2></div>', unsafe_allow_html=True)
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
    for index in range(0, len(catalog), 3):
        with st.container(key=f"venue_cards_{index}"):
            columns = st.columns(min(3, len(catalog) - index))
            for column, venue in zip(columns, catalog[index:index + 3]):
                with column.container(border=True):
                    venue_card(
                        engine, session, venue, predictions.get(venue.id), comparison.errors.get(venue.id),
                        menu.get(venue.id, []), filtered, visitor, slot if is_today and venue.id in open_venues else None,
                    )


def venue_card(engine, session, venue, prediction, error, offers, filtered, visitor, order_slot):
    st.html(f'<h3 class="venue-name">{escape(venue.name)}</h3>')
    st.caption(f"{VENUE_TYPES[venue.type]} · {venue_hours(venue)} · "
               f"{'Принимает предзаказы' if venue.supports_preorders else 'Без предзаказа'}")
    if prediction and prediction.load_ratio > 1:
        st.badge(f"Прогноз перегрузки · {percent(prediction.load_ratio)}", icon=":material/warning:", color="red")
    elif prediction and prediction.load_ratio > 0.75:
        st.badge(f"Высокая нагрузка · {percent(prediction.load_ratio)}", color="orange")
    elif prediction:
        st.badge(f"{prediction.load_status.capitalize()} нагрузка · {percent(prediction.load_ratio)}",
                 color="green" if prediction.load_ratio <= 0.5 else "blue")
    elif error:
        st.caption("Прогноз недоступен для выбранного интервала.")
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
                if order_slot is None:
                    st.info("Для предзаказа выберите сегодняшний интервал в часы работы заведения.")
                elif visitor is None:
                    st.info("Для предзаказа браузеру нужен доступ к локальному хранилищу.")
                elif not orderable:
                    st.info("Пока нет блюд с указанной ценой для предзаказа.")
                else:
                    order_form(engine, venue.id, visitor, orderable, order_slot)
    with st.expander("Прогноз и меню", key=f"venue_details_{venue.id}"):
        if prediction:
            st.write(f"Ожидается {number(prediction.expected_receipts)} чеков · "
                     f"нагрузка за интервал {percent(prediction.load_ratio)}.")
            st.caption(f"Дней с историческими данными для этого прогноза — {prediction.historical_days_count}.")
            if prediction.hours_status != "confirmed":
                st.caption("Доступность на выбранное время не подтверждена.")
        else:
            st.caption(error or "Выберите интервал для прогноза.")
        if not dishes:
            st.info("Меню пока недоступно.")
        for dish in dishes:
            st.html(f'<div class="dish-row"><strong>{escape(dish.name)}</strong>'
                    f'<b>{rub(dish.current_price_rub)}</b></div>')


def order_form(engine, venue_id, visitor, dishes, slot):
    with st.form(f"preorder_{venue_id}_{slot:%Y%m%d_%H%M}"):
        st.caption(f"Получение {slot_label(slot)}")
        dish = st.selectbox("Блюдо", dishes, format_func=dishes.__getitem__, key=f"preorder_dish_{venue_id}")
        quantity = st.number_input("Количество порций", min_value=1, value=1, key=f"preorder_quantity_{venue_id}")
        if st.form_submit_button("Оформить предзаказ", type="primary"):
            try:
                with Session(engine) as write, write.begin():
                    order = orders.create_order(
                        write, venue_id=venue_id, dish_id=dish, customer_name=visitor, quantity=quantity,
                        pickup_date=slot.date(), pickup_time=slot.time(),
                    )
                    message = f"Предзаказ №{order.id} на {rub(order.total_price_rub)} ожидает подтверждения."
            except orders.OrderError as error:
                st.error(str(error))
            else:
                st.success(message)
                st.caption("Статус заказа доступен в разделе «Мои предзаказы».")

