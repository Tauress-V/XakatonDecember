from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time
from decimal import Decimal
from random import Random
from uuid import UUID

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import analytics, balancing
from core.database import repository as repo
from core.database.connection import initialize_database, make_engine
from core.database.models import Campus, IssuedRecommendation, Receipt, University

PEAK = datetime(2026, 11, 30, 12, 45)
EARLY = PEAK.replace(minute=30)


@pytest.fixture
def scenario(engine):
    with Session(engine) as session, session.begin():
        university = University(name="Университет")
        session.add(university)
        session.flush()
        campuses = [Campus(name=name, university_id=university.id) for name in ("А", "Б")]
        session.add_all(campuses)
        session.flush()
        campus, other = (row.id for row in campuses)
        venue_ids = []
        for name, capacity, early, peak in (
            ("Столовая", 120, 50, 50), ("Кафе А", 120, 15, 22), ("Кафе Б", 80, 16, 16),
        ):
            venue = repo.add_venue(
                session, name=name, venue_type="cafeteria" if name == "Столовая" else "cafe",
                campus_ids=[campus, other],
            )
            repo.update_venue_settings(
                session, venue.id, capacity_per_hour=capacity, opening_time=time(11), closing_time=time(15),
            )
            venue_ids.append(venue.id)
            for day in (2, 9, 16, 23):
                for minute, count in ((30, early), (45, peak)):
                    # The oldest Monday is outside the 21-day forecast.
                    if day == 2:
                        count += 30
                    session.add_all(Receipt(
                        venue_id=venue.id, datetime=datetime(2026, 11, day, 12, minute),
                        external_receipt_id=f"{day}-{minute}-{index}",
                    ) for index in range(count))
    return campus, other, *venue_ids


def request(engine, campus, member, slot=PEAK, *, targets=None, rng=None):
    return balancing.issue_recommendation(
        engine, campus_id=campus, slot=slot, visitor_id=UUID(int=member).hex,
        eligible_venue_ids=targets, rng=rng,
    )


@pytest.mark.parametrize(("expected", "reserve", "quota"), [
    (22, "0.10", 5), (15, "0.10", 12), (22.25, "0.10", 4),
    (22.25, "0.20", 1), (28, "0.10", 0), (22, "0.00", 8),
])
def test_initial_quota(expected, reserve, quota):
    assert balancing.initial_quota(30, expected, Decimal(reserve)) == quota


def test_control_example_and_repeated_request(engine, scenario):
    campus, _, _, cafe, _ = scenario
    for member in (1, 2):
        assert request(engine, campus, member, targets=[cafe]) == cafe
    assert request(engine, campus, 1, targets=[]) == cafe
    with Session(engine) as session:
        row = balancing.campus_quota(session, campus, PEAK).venues[cafe]
        assert (row.forecast.expected_receipts, row.initial, row.issued, row.remaining, row.potential_load) == (
            22, 5, 2, 3, .8,
        )
        assert balancing.campus_quota(session, campus, EARLY).venues[cafe].initial == 12
    for member in (3, 4, 5):
        assert request(engine, campus, member, targets=[cafe]) == cafe
    assert request(engine, campus, 6, targets=[cafe]) is None
    with Session(engine) as session:
        row = balancing.campus_quota(session, campus, PEAK).venues[cafe]
        assert (row.remaining, row.potential_load) == (0, .9)


def test_campus_interval_and_hour_limits(engine, scenario):
    campus, _, source, cafe, _ = scenario
    with Session(engine) as session, session.begin():
        repo.update_venue_settings(session, source, capacity_per_hour=196)
        balancing.save_settings(session, campus, Decimal(".10"), 2)
    assert request(engine, campus, 1, targets=[cafe]) == cafe
    assert request(engine, campus, 2, targets=[cafe]) is None
    assert request(engine, campus, 2, EARLY, targets=[cafe]) == cafe
    with Session(engine) as session, session.begin():
        repo.update_venue_settings(session, source, capacity_per_hour=120)
    assert request(engine, campus, 3, EARLY, targets=[cafe]) is None
    assert request(engine, campus, 2, PEAK.replace(day=7, month=12), targets=[cafe]) == cafe


@pytest.mark.parametrize("change", [
    {"opening_time": time(13)}, {"is_active": False}, {"capacity_per_hour": None},
    {"opening_time": None}, {"recommendations_paused": True},
])
def test_ineligible_destination(engine, scenario, change):
    campus, _, _, cafe, _ = scenario
    with Session(engine) as session, session.begin():
        repo.update_venue_settings(session, cafe, **change)
    assert request(engine, campus, 1, targets=[cafe]) is None


def test_pause_and_settings_do_not_erase_issued_rows(engine, scenario):
    campus, _, _, cafe, _ = scenario
    assert request(engine, campus, 1, targets=[cafe]) == cafe
    with Session(engine) as session, session.begin():
        repo.update_venue_settings(session, cafe, recommendations_paused=True)
        balancing.save_settings(session, campus, Decimal("0.20"), 20)
    assert request(engine, campus, 1) == cafe
    assert request(engine, campus, 2, targets=[cafe]) is None
    with Session(engine) as session, session.begin():
        row = balancing.campus_quota(session, campus, PEAK).venues[cafe]
        assert (row.initial, row.issued, row.remaining, row.potential_load) == (2, 1, 1, 23 / 30)
        repo.update_venue_settings(session, cafe, recommendations_paused=False)
    assert request(engine, campus, 2, targets=[cafe]) == cafe


def test_weighted_selection_uses_remaining_quota(engine, scenario):
    campus, _, _, cafe, second = scenario

    class RecordedDraw(Random):
        def choices(self, population, *, weights):
            assert {row.venue_id: weight for row, weight in zip(population, weights)} == {cafe: 4, second: 2}
            return [next(row for row in population if row.venue_id == second)]

    assert request(engine, campus, 1, targets=[cafe]) == cafe
    assert request(engine, campus, 2, rng=RecordedDraw(1)) == second


def test_shared_physical_capacity_with_parallel_requests_and_restart(engine, scenario):
    campus, other, _, cafe, _ = scenario
    with Session(engine) as session:
        before = analytics.calculate_metrics(session)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda member: request(
            engine, other if member % 2 else campus, member, targets=[cafe],
        ), range(20)))
    assert Counter(results) == {cafe: 5, None: 15}
    first = results.index(cafe)
    restarted = make_engine(engine.url.database)
    try:
        initialize_database(restarted)
        assert request(restarted, other if first % 2 else campus, first, targets=[]) == cafe
        with Session(restarted) as session:
            assert analytics.calculate_metrics(session) == before
            assert session.scalar(select(func.count()).select_from(IssuedRecommendation)) == 5
    finally:
        restarted.dispose()


def test_catalog_still_has_reserve_without_overload(engine, scenario):
    campus, _, source, cafe, _ = scenario
    with Session(engine) as session, session.begin():
        repo.update_venue_settings(session, source, capacity_per_hour=220)
        snapshot = balancing.campus_quota(session, campus, PEAK)
        assert snapshot.venues[cafe].initial == 5
        assert snapshot.interval_limit == 0
    assert request(engine, campus, 1) is None


def test_pausing_one_target_does_not_block_the_reserve_of_another(engine, scenario):
    campus, _, _, cafe, alternative = scenario
    for member in range(1, 5):
        assert request(engine, campus, member, targets=[cafe]) == cafe
    with Session(engine) as session, session.begin():
        repo.update_venue_settings(session, cafe, recommendations_paused=True)
        quota = balancing.campus_quota(session, campus, PEAK)
        assert quota.venues[cafe].remaining == 1
        assert quota.interval_issued == 4
        assert quota.available == 2
    assert request(engine, campus, 4, targets=[alternative]) == cafe
    assert request(engine, campus, 5, targets=[cafe]) is None
    assert request(engine, campus, 5, targets=[alternative]) == alternative
    assert request(engine, campus, 6, targets=[alternative]) == alternative
    assert request(engine, campus, 7) is None
