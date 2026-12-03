from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime

import pandas as pd
from sqlalchemy.orm import Session

from core._observations import ObservationDates
from core.analytics import _summarize_dishes
from core.database import repository as repo
from core.traffic import _full_bins, _lag_result, bucket_start, interval_pairs, pearson, traffic_series

CAUSALITY_NOTE = "Корреляция отражает совместную динамику рядов и сама по себе не доказывает замещение спроса."
COLUMNS = (
    "source_venue_id", "source_venue_name", "source_dish_id", "source_dish",
    "target_venue_id", "target_venue_name", "substitute_dish_id", "substitute_dish",
    "units_sold", "source_weighted_price", "substitute_weighted_price", "price_difference",
    "correlation", "observations", "lag_minutes", "lag_correlation", "lag_observations",
    "low_traffic_mean_units", "low_traffic_observations",
    "high_traffic_mean_units", "high_traffic_observations",
)


def _quartiles(pairs: pd.DataFrame) -> tuple[float | None, int, float | None, int]:
    if pairs.empty:
        return None, 0, None, 0
    lower, upper = pairs.source.quantile([0.25, 0.75])
    low = pairs.loc[pairs.source <= lower, "target"]
    high_mask = pairs.source >= upper if lower < upper else pairs.source > upper
    high = pairs.loc[high_mask, "target"]
    return (
        float(low.mean()) if len(low) else None, len(low),
        float(high.mean()) if len(high) else None, len(high),
    )


def analyze_substitutes(
    session: Session, *, venue_ids: Iterable[int] | None = None,
    start: datetime | None = None, end: datetime | None = None, interval_minutes: int = 15,
    lag_minutes: int | None = None, sort_by: str = "correlation",
    observed_dates: ObservationDates | None = None,
) -> pd.DataFrame:
    venues = {venue.id: venue.name for venue in repo.get_venues(session, venue_ids)}
    filters = dict(venue_ids=venues, start=start, end=end)
    series = traffic_series(
        session, **filters, interval_minutes=interval_minutes, observed_dates=observed_dates,
    )
    if lag_minutes is not None and (
        not isinstance(lag_minutes, int) or lag_minutes < 0 or lag_minutes % interval_minutes
    ):
        raise ValueError("Смещение должно быть неотрицательным и кратным интервалу")
    if sort_by not in {"correlation", "lag_correlation", "units_sold"}:
        raise ValueError("Сортируйте по correlation, lag_correlation или units_sold")

    links = [
        (item, substitute)
        for venue_id in venues for item in repo.get_menu(session, venue_id)
        for substitute in repo.get_dish_substitutes(session, item.id)
        if substitute.venue_id in venues
    ]
    if not links:
        return pd.DataFrame(columns=COLUMNS)

    sales = repo.get_sales_dataframe(session, **filters)
    products = {row.dish_id: row for row in _summarize_dishes(sales).itertuples(index=False)}
    sold_by_interval: dict[tuple[int, datetime], int] = defaultdict(int)
    for row in sales.itertuples(index=False):
        sold_by_interval[row.dish_id, bucket_start(row.datetime, interval_minutes)] += int(row.quantity)
    full = _full_bins(series, interval_minutes)
    by_venue = {
        venue_id: full.loc[full.venue_id == venue_id].set_index("interval_start").receipt_count
        for venue_id in venues
    }
    automatic_lags = {}
    covered_venues = set(series.venue_id)
    records = []
    for original, substitute in links:
        source_id, target_id = original.venue_id, substitute.venue_id
        source, target = by_venue[source_id], by_venue[target_id]
        substitute_units = pd.Series(
            [sold_by_interval[substitute.id, stamp] for stamp in target.index],
            index=target.index, dtype="int64",
        )
        same_interval = interval_pairs(source, substitute_units, 0)

        chosen_lag = lag_minutes
        pair_key = (source_id, target_id)
        if chosen_lag is None:
            if pair_key not in automatic_lags:
                automatic_lags[pair_key] = _lag_result(
                    series, source_id, target_id, interval_minutes, 60,
                ).best_positive_lag_minutes
            chosen_lag = automatic_lags[pair_key]
        shifted = None if chosen_lag is None else interval_pairs(source, substitute_units, chosen_lag)
        old, new = products.get(original.id), products.get(substitute.id)
        old_price = old.weighted_price if old is not None else None
        new_price = new.weighted_price if new is not None else None
        records.append((
            source_id, venues[source_id], original.id, original.name,
            target_id, venues[target_id], substitute.id, substitute.name,
            new.units_sold if new is not None else (0 if target_id in covered_venues else None),
            old_price, new_price,
            new_price - old_price if old_price is not None and new_price is not None else None,
            pearson(same_interval), len(same_interval), chosen_lag,
            pearson(shifted) if shifted is not None else None, len(shifted) if shifted is not None else None,
            *_quartiles(same_interval),
        ))
    return pd.DataFrame(records, columns=COLUMNS).sort_values(
        [sort_by, "source_dish_id", "substitute_dish_id"], ascending=[False, True, True], ignore_index=True,
    )
