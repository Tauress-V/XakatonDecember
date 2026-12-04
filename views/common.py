from datetime import date, datetime, time, timedelta

import pandas as pd
import streamlit as st

VENUE_TYPES = {"cafeteria": "Столовая", "cafe": "Кафе", "buffet": "Буфет", "other": "Другое"}
STATUSES = {"pending": "Ожидает подтверждения", "confirmed": "Подтверждён",
            "completed": "Выдан", "cancelled": "Отменён"}


HISTORY = (date(2026, 11, 9), date(2026, 11, 27))
WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


def number(value, digits=2, suffix=""):
    if pd.isna(value):
        return "Нет данных"
    if isinstance(digits, str):
        suffix, digits = digits, 2
    text = f"{value:,.{digits}f}"
    if digits:
        text = text.rstrip("0").rstrip(".")
    return text.replace(",", " ").replace(".", ",") + suffix


def percent(value):
    return number(None if pd.isna(value) else value * 100, suffix=" %")


def rub(value):
    return number(value, suffix=" ₽")


def day_window(dates):
    return historical_bounds(*dates)


def table(frame, labels):
    if frame.empty:
        st.info("За выбранный период данных нет.")
        return
    st.dataframe(frame[[
        column for column in labels if column in frame
    ]].rename(columns=labels), hide_index=True, width="stretch")


def day_range(first, last, key):
    left, right = st.columns(2)
    start = left.date_input("Начальная дата", first, key=f"{key}_from", format="DD.MM.YYYY")
    end = right.date_input("Конечная дата", last, key=f"{key}_to", format="DD.MM.YYYY")
    if start is None or end is None:
        raise ValueError("Выберите начало и конец периода.")
    if start > end:
        raise ValueError("Конечная дата должна быть не раньше начальной.")
    return start, end


def time_range(first, last, key):
    left, right = st.columns(2)
    start = left.time_input("С", first, step=60, key=f"{key}_start")
    end = right.time_input("До", last, step=60, key=f"{key}_end")
    if start is None or end is None or start >= end:
        raise ValueError("Укажите время окончания позже времени начала.")
    return start, end


def historical_bounds(first, last):
    return datetime.combine(first, time.min), datetime.combine(last + timedelta(days=1), time.min)


def venue_hours(venue):
    if venue.opening_time is None or venue.closing_time is None:
        return "Часы работы не указаны"
    return f"{venue.opening_time:%H:%M}–{venue.closing_time:%H:%M}"

