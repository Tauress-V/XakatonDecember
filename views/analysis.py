from datetime import datetime, time

import altair as alt
import pandas as pd
import streamlit as st
from sqlalchemy.orm import Session

from core import analytics, substitutes, traffic
from core.database import repository as repo
from views.common import HISTORY, WEEKDAYS, day_window, number, percent, rub, table


def history_window(*, include_hours: bool = False):
    dates = st.date_input("Исторический период", HISTORY, format="DD.MM.YYYY")
    if not dates or len(dates) != 2 or dates[1] < dates[0]:
        st.info("Выберите начало и конец периода.")
        return None
    start, end = day_window(dates)
    filters = {"start": start, "end": end}
    if include_hours:
        left, right, width = st.columns(3)
        start_time = left.time_input("С", time(11))
        end_time = right.time_input("До", time(15))
        minutes = width.segmented_control("Интервал, мин", traffic.INTERVALS, default=15, required=True, wrap=True)
        if start_time is None or end_time is None or end_time <= start_time:
            st.info("Укажите часы в пределах одного дня, где конец позже начала.")
            return None
        filters.update(time_range=(start_time, end_time), interval_minutes=minutes)
    return filters


def overview(session: Session, venue_id: int) -> None:
    filters = history_window()
    if filters is None:
        return
    metrics = analytics.calculate_metrics(session, venue_ids=[venue_id], **filters)
    made = analytics.production_statistics(
        session, venue_ids=[venue_id], start=filters["start"].date(), end=filters["end"].date(),
    ).iloc[0]
    # Retain the team's dashboard structure: metric cards, a chart, and a table.
    cards = (
        ("Выручка", rub(metrics.revenue)), ("Чеки", number(metrics.receipt_count, 0)),
        ("Продано порций", number(metrics.units_sold, 0)), ("Средний чек", rub(metrics.average_receipt)),
        ("Списано порций", number(made.written_off_portions, 0)), ("Доля списаний", percent(made.waste_rate)),
        ("Себестоимость списаний", rub(made.writeoff_cost)),
        ("Обслуживание, мин", number(metrics.average_service_minutes, 2)),
    )
    for index in range(0, len(cards), 3):
        for column, (label, value) in zip(st.columns(3), cards[index:index + 3]):
            column.metric(label, value, border=True)
    series = traffic.traffic_series(session, venue_ids=[venue_id], **filters)
    if not series.empty:
        daily = series.assign(Дата=series.interval_start.dt.normalize()).groupby("Дата", as_index=False).receipt_count.sum()
        st.subheader("Чеки по дням")
        st.bar_chart(daily.rename(columns={"receipt_count": "Чеки"}), x="Дата", y="Чеки")
    st.subheader("Продажи по блюдам")
    dish_table(analytics.dish_sales(session, venue_ids=[venue_id], **filters))


def dish_table(dishes: pd.DataFrame) -> None:
    table(dishes, {
        "dish": "Блюдо", "category": "Категория", "units_sold": "Продано порций",
        "receipt_count": "Чеки с блюдом", "revenue": "Выручка, ₽", "weighted_price": "Средняя цена, ₽",
    })


def heatmaps(frame: pd.DataFrame, names: dict[int, str]) -> None:
    if frame.empty:
        st.info("За выбранный период нет интервалов для тепловой карты.")
        return
    common_max = max(1.0, float(frame.mean_receipt_count.max()))
    all_times = sorted({stamp.strftime("%H:%M") for stamp in frame.interval_start_time})
    venues = list(names.items())
    with st.container(key="heatmaps"):
        for index in range(0, len(venues), 3):
            columns = st.columns(min(3, len(venues) - index))
            for column, (venue_id, name) in zip(columns, venues[index:index + 3]):
                with column:
                    heatmap(frame, venue_id, name, common_max, all_times)


def heatmap(frame, venue_id, name, common_max, all_times):
    with st.container(border=True, key=f"heatmap_{venue_id}"):
        view = frame.loc[frame.venue_id == venue_id].copy()
        st.markdown(f"**{name}**")
        if view.empty:
            st.caption("Нет наблюдений за этот период.")
            return
        view["День"] = view.weekday.map(dict(enumerate(WEEKDAYS)))
        view["Время"] = view.interval_start_time.map(lambda stamp: stamp.strftime("%H:%M"))
        labels = all_times[::max(1, (len(all_times) + 11) // 12)]
        chart = alt.Chart(view[["День", "Время", "mean_receipt_count", "observed_days"]]).mark_rect().encode(
            x=alt.X("Время:O", scale=alt.Scale(domain=all_times),
                    axis=alt.Axis(values=labels, labelAngle=-50, labelOverlap="greedy")),
            y=alt.Y("День:O", scale=alt.Scale(domain=WEEKDAYS), axis=alt.Axis(labelOverlap=False)),
            color=alt.Color("mean_receipt_count:Q", title="Среднее число чеков", scale=alt.Scale(
                domain=[0, common_max], scheme="greens",
            ), legend=alt.Legend(orient="bottom", gradientLength=140)),
            tooltip=[
                alt.Tooltip("День:O"), alt.Tooltip("Время:O"),
                alt.Tooltip("mean_receipt_count:Q", title="Чеки", format=".2f"),
                alt.Tooltip("observed_days:Q", title="Дней наблюдения"),
            ],
        ).properties(height=225)
        if len(all_times) > 24:
            key = f"dense_heatmap_{venue_id}"
            minimum = max(440, len(all_times) * 10)
            st.html(f'<style>.st-key-{key} [data-testid="stVegaLiteChart"] {{ min-width: {minimum}px; }}</style>')
            with st.container(key=key):
                st.altair_chart(chart, width="stretch", height=290)
        else:
            st.altair_chart(chart, width="stretch", height=290, key=f"chart_heatmap_{venue_id}")


def traffic_views(session: Session, venues: dict[int, str], *, campus_comparison: bool) -> None:
    filters = history_window(include_hours=True)
    if filters is None:
        return
    ids = list(venues)
    st.subheader("Тепловые карты")
    st.caption("Среднее число уникальных чеков за интервал. Шкала общая для всех заведений.")
    heatmaps(traffic.traffic_heatmap(session, venue_ids=ids, **filters), venues)
    series = traffic.traffic_series(session, venue_ids=ids, **filters)
    if not series.empty:
        full = series.loc[series.interval_end - series.interval_start == traffic.interval_delta(filters["interval_minutes"])]
        if not full.empty:
            series = full.assign(Время=full.interval_start.dt.strftime("%H:%M"))
            mean = series.groupby(["Время", "venue_name"], as_index=False).receipt_count.mean()
            st.subheader("Потоки по времени суток")
            chart = alt.Chart(mean).mark_line(point=True).encode(
                x=alt.X("Время:O", axis=alt.Axis(labelAngle=-45, labelOverlap="greedy")),
                y=alt.Y("receipt_count:Q", title="Среднее число чеков"),
                color=alt.Color("venue_name:N", title=None, legend=alt.Legend(
                    orient="bottom", columns=1, labelLimit=230,
                )),
                tooltip=[alt.Tooltip("venue_name:N", title="Заведение"), "Время:O",
                         alt.Tooltip("receipt_count:Q", title="Чеки", format=".2f")],
            )
            st.altair_chart(chart, width="stretch", height=340)
    peaks = traffic.find_peak_intervals(session, venue_ids=ids, **filters)
    st.subheader("Пиковые интервалы")
    table(pd.DataFrame([{
        "name": peak.venue_name, "day": peak.interval_start.date(),
        "range": f"{peak.interval_start:%H:%M}–{peak.interval_end:%H:%M}", "receipts": peak.receipt_count,
    } for peak in peaks]), {"name": "Заведение", "day": "Дата", "range": "Интервал", "receipts": "Уникальных чеков"})
    if not campus_comparison:
        st.subheader("Продажи и списания")
        dates = {k: filters[k] for k in ("start", "end")}
        order = st.selectbox("Сортировка продаж", ("units_sold", "revenue"),
                             format_func={"units_sold": "По порциям", "revenue": "По выручке"}.__getitem__)
        dishes = analytics.dish_sales(session, venue_ids=ids, sort_by=order, **dates)
        if not dishes.empty:
            top = dishes.head(8).rename(columns={"dish": "Блюдо", "units_sold": "Порции", "revenue": "Выручка, ₽"})
            value = "Порции" if order == "units_sold" else "Выручка, ₽"
            st.bar_chart(top, x=value, y="Блюдо", horizontal=True, sort=f"-{value}")
        dish_table(dishes)
        waste = analytics.production_statistics(
            session, venue_ids=ids, start=dates["start"].date(), end=dates["end"].date(), group_by="dish",
        )
        table(waste.loc[waste.has_data], {
            "dish": "Блюдо", "prepared_portions": "Приготовлено", "written_off_portions": "Списано",
            "writeoff_cost": "Себестоимость списаний, ₽",
        })
        return
    if len(ids) < 2:
        st.info("Для оценки временного лага нужны два заведения.")
        return
    st.subheader("Анализ временного лага")
    cafeteria = next((venue.id for venue in repo.get_venues(session, ids) if venue.type == "cafeteria"), None)
    x, y = st.columns(2)
    source = x.selectbox("Исходное заведение", ids, index=ids.index(cafeteria) if cafeteria else 0,
                         format_func=venues.__getitem__)
    target = y.selectbox("Сравнить с", [venue_id for venue_id in ids if venue_id != source], format_func=venues.__getitem__)
    lag = traffic.analyze_traffic_lag(session, source, target, **filters)
    st.write(f"Сдвиг средних пиков — {number(lag.peak_difference_minutes)} мин. "
             f"Максимальная положительная корреляция — {number(lag.max_positive_correlation, 2)}.")
    if lag.source_peak and lag.target_peak:
        st.caption(f"{venues[source]} {lag.source_peak.interval_start:%H:%M} · {venues[target]} {lag.target_peak.interval_start:%H:%M}")
    if lag.best_positive_lag_minutes is not None:
        st.caption(f"Сдвиг с максимальной положительной корреляцией — {lag.best_positive_lag_minutes} мин.")
    if lag.correlations.correlation.notna().any():
        chart = alt.Chart(lag.correlations).mark_line(point=True).encode(
            x=alt.X("lag_minutes:Q", title="Сдвиг, мин", axis=alt.Axis(tickCount=5)),
            y=alt.Y("correlation:Q", title="Корреляция", scale=alt.Scale(domain=[-1, 1])),
            tooltip=[alt.Tooltip("lag_minutes:Q", title="Сдвиг, мин"),
                     alt.Tooltip("correlation:Q", title="Корреляция", format=".3f"),
                     alt.Tooltip("observations:Q", title="Пар интервалов")],
        ).properties(height=230)
        st.altair_chart(chart, width="stretch")
    else:
        st.info("Недостаточно сопоставимых интервалов с изменяющимся потоком.")
    st.caption(traffic.CAUSALITY_NOTE)


def substitute_view(session: Session, venue_id: int, venue_ids: list[int]) -> None:
    dates = history_window()
    if dates is None:
        return
    label = {"correlation": "Корреляция", "lag_correlation": "Корреляция со сдвигом", "units_sold": "Проданные порции"}
    sort = st.selectbox("Сортировка", list(label), format_func=label.__getitem__)
    frame = substitutes.analyze_substitutes(session, venue_ids=venue_ids, sort_by=sort, **dates)
    matching = frame.loc[(frame.source_venue_id == venue_id) | (frame.target_venue_id == venue_id)].copy()
    st.subheader("Топ блюд-заместителей")
    if not matching.empty:
        top = matching.dropna(subset=[sort]).head(10).copy()
        if not top.empty:
            top["Пара"] = top.source_dish + " → " + top.substitute_dish + " · " + top.target_venue_name
            chart = alt.Chart(top[["Пара", sort]]).mark_bar(color="#087348").encode(
                x=alt.X(f"{sort}:Q", title=label[sort]),
                y=alt.Y("Пара:N", title=None, sort="-x", axis=alt.Axis(labelLimit=135)),
                tooltip=["Пара:N", alt.Tooltip(f"{sort}:Q", title=label[sort], format=".3~f")],
            ).properties(height=alt.Step(30))
            st.altair_chart(chart, width="stretch")
        else:
            st.info("Недостаточно данных для выбранного показателя.")
    table(matching, {
        "source_venue_name": "Исходное заведение", "source_dish": "Исходное блюдо",
        "target_venue_name": "Заведение с заменой", "substitute_dish": "Замена", "units_sold": "Порций замены",
        "correlation": "Корреляция", "lag_minutes": "Сдвиг, мин", "lag_correlation": "Со сдвигом",
        "source_weighted_price": "Цена исходного, ₽", "substitute_weighted_price": "Цена замены, ₽",
        "price_difference": "Разница, ₽", "observations": "Пар интервалов",
        "low_traffic_mean_units": "Порций замены при низком потоке",
        "high_traffic_mean_units": "Порций замены при высоком потоке",
    })
    st.caption(substitutes.CAUSALITY_NOTE)
