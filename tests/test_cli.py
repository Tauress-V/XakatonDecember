import os
import subprocess
import sys
from datetime import time

from sqlalchemy.orm import Session

from core.database import repository as repo


def run_cli(engine, commands):
    process = subprocess.run(
        [sys.executable, "-m", "scripts.cli", "--db", engine.url.database],
        input="\n".join(commands) + "\n", capture_output=True,
        encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=30,
    )
    assert process.returncode == 0, process.stderr
    return process.stdout


def test_cli_reports_and_recovers_from_invalid_input(demo_engine):
    with Session(demo_engine) as session:
        venues = repo.get_venues(session)
        cafeteria = str(next(venue.id for venue in venues if venue.type == "cafeteria"))
        cafe = str(next(venue.id for venue in venues if venue.type == "cafe"))
    output = run_cli(demo_engine, [
        "ошибка", "1", "", "", "",
        "2", cafeteria, "", "",
        "3", cafeteria, "2026-11-09", "2026-11-09", "60", "",  # Both tables fit on one page.
        "4", cafeteria, "", "", "",
        "5", "", "", "",
        "6", cafeteria, cafe, "", "", "",
        "7", "", "", "", "", "", "",
        "8", "2026-12-04", "12:40", "13:20", "",
        "10", "",
        "11", "", "",
        "0",
    ])
    for value in (
        "Не удалось выполнить действие", "395853.00", "Статистика чеков и продаж",
        "Чеки по интервалам", "Средние по дням недели и времени", "Продажи блюд",
        "34812.00", "Блюда-заместители", "Лучший положительный лаг — 15 мин",
        "не доказывают переход", "укажите положительную пропускную способность",
        "MAE, чеков", "Факт и прогноз по дням",
    ):
        assert value in output


def test_cli_confirmed_settings_persist_across_processes(demo_engine):
    with Session(demo_engine) as session:
        venue = next(item for item in repo.get_venues(session) if item.type == "cafeteria")
        venue_id = str(venue.id)
        dish_id = str(repo.get_menu(session, venue.id)[0].id)
    cancelled = run_cli(demo_engine, ["9", venue_id, "1", "70", "10:00", "15:00", "", "0"])
    assert "Настройки заведения сохранены" not in cancelled
    with Session(demo_engine) as session:
        assert repo.get_venue(session, int(venue_id)).capacity_per_hour is None

    saved = run_cli(demo_engine, [
        "9", venue_id, "1", "60", "10:00", "15:00", "да",
        "9", venue_id, "2", dish_id, "30", "котёл", "45", "да",
        "0",
    ])
    assert "Настройки заведения сохранены" in saved
    assert "Производственные параметры блюда сохранены" in saved
    with Session(demo_engine) as session:
        venue = repo.get_venue(session, int(venue_id))
        assert (venue.capacity_per_hour, venue.opening_time, venue.closing_time) == (60, time(10), time(15))
        item = next(item for item in repo.get_menu(session, venue.id) if item.id == int(dish_id))
        assert (item.batch_size, item.batch_unit, item.cooking_minutes) == (30, "котёл", 45)

    restarted = run_cli(demo_engine, ["8", "2026-12-04", "12:40", "13:20", "", "1", "", "0"])
    assert "подтверждены" in restarted
    assert "Прогноз по интервалам" in restarted
    assert "13:20:00" in restarted


def test_cli_stage_three_reports_and_exports(demo_engine, tmp_path):
    with Session(demo_engine) as session, session.begin():
        venues = repo.get_venues(session)
        cafeteria = next(venue for venue in venues if venue.type == "cafeteria")
        venue = str(cafeteria.id)
        menu = repo.get_menu(session, cafeteria.id)
        dish = str(menu[0].id)
        for item in menu:
            repo.update_menu_item_settings(session, item.id, batch_size=10)
        for item in venues:
            repo.update_venue_settings(
                session, item.id, capacity_per_hour=36 if item.type == "cafeteria" else 80,
                opening_time=time(10), closing_time=time(16),
            )
    path = tmp_path / "план.csv"
    friday = "2026-12-04"
    weekly = ["", friday, friday, "12:45", "13:00", "", "", "", "", ""]
    output = run_cli(demo_engine, [
        "12", venue, dish, friday, "", "",
        "13", venue, dish, friday, "", "", "", "",
        "14", venue, friday, "", "", "",
        "15", venue, "10", "", "", "",
        "16", venue, friday, "12:45", "13:00", "", "",
        "17", *weekly,
        "18", *weekly, str(path),
        "0",
    ])
    assert "Не удалось выполнить действие" not in output
    for value in (
        "Дней полной распродажи", "Базовый и рекомендуемый сценарии", "Ожидаемый дефицит",
        "Итоги проверки производства", "Условная экономическая оценка",
        "Недельные рекомендации по нагрузке", "Недельные рекомендации по производству",
        "План экспортирован",
    ):
        assert value in output
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
