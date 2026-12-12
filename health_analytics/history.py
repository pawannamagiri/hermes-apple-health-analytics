"""Descriptive history for daily health metrics."""

from datetime import date, datetime, timedelta
from itertools import groupby, pairwise
from math import isfinite
from statistics import StatisticsError, correlation, median, quantiles


UNITS = {
    "sleep": "hours",
    "exercise_minutes": "min",
    "active_energy": "kcal",
    "steps": "count",
    "heart_rate_variability": "ms",
    "resting_heart_rate": "bpm",
    "respiratory_rate": "breaths/min",
    "vo2_max": "mL/kg/min",
    "wrist_temperature": "degC",
}


def history(
    kind: str,
    rows: dict[date, dict[str, float]],
    day: date,
    days: int,
    metric: str | None = None,
    series: bool = False,
) -> dict:
    """Summarize an inclusive window ending on day. Sleep dates are wake dates."""
    if kind not in ("trend", "patterns"):
        raise ValueError("unsupported_kind")
    if not isinstance(day, date) or isinstance(day, datetime):
        raise ValueError("invalid_day")
    if type(days) is not int or not 7 <= days <= 90:
        raise ValueError("invalid_days")
    if day.toordinal() < days:
        raise ValueError("invalid_window")

    start = day - timedelta(days=days - 1)
    dates = [start + timedelta(days=offset) for offset in range(days)]
    result = {"kind": kind, "window": _window(start, day)}
    if kind == "patterns":
        result.update(_patterns(rows, dates))
    else:
        if metric not in UNITS:
            raise ValueError("unsupported_metric")
        result.update(_trend(rows, dates, metric, series))
    return _round_floats(result)


def _round_floats(value):
    """Round the response while keeping calculations at full precision."""
    if isinstance(value, float):
        return round(value, 4)
    if isinstance(value, dict):
        return {key: _round_floats(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_round_floats(item) for item in value]
    return value


def _window(start, end):
    return {"start": start.isoformat(), "end": end.isoformat()}


def _observations(rows, dates, metric):
    observations = {}
    for observed_date in dates:
        value = rows.get(observed_date, {}).get(metric)
        if value is None or not isfinite(value):
            continue
        if metric == "sleep" and not 0 < value <= 24:
            continue
        observations[observed_date] = value
    return observations


def _coverage(n, expected):
    return {"n": n, "expected": expected, "missing": expected - n}


def _summarize(observations, dates):
    """Mark samples below two observations or half coverage as sparse."""
    n = len(observations)
    expected = len(dates)
    quality = "missing"
    if n:
        quality = "sparse" if n < 2 or 2 * n < expected else "ok"
    return {
        "coverage": _coverage(n, expected),
        "quality": quality,
        "median": median(observations.values()) if n else None,
        "first_date": next(iter(observations)).isoformat() if n else None,
        "latest_date": next(reversed(observations)).isoformat() if n else None,
    }


def _group(observations, dates):
    subset = {
        observed_date: observations[observed_date]
        for observed_date in dates
        if observed_date in observations
    }
    return {"window": _window(dates[0], dates[-1]), **_summarize(subset, dates)}


def _compare(before, after, *, sparse_minimum=None):
    if before["quality"] == after["quality"] == "ok":
        comparison = {"quality": "ok"}
    elif (
        sparse_minimum is not None
        and min(before["coverage"]["n"], after["coverage"]["n"]) >= sparse_minimum
    ):
        comparison = {"quality": "sparse", "provenance": "estimated"}
    else:
        return {"quality": "insufficient_coverage"}
    return {**comparison, "delta": after["median"] - before["median"]}


def _distribution(values):
    if not values:
        return None
    low, high = min(values), max(values)
    q1, q3 = low, high
    if len(values) > 1:
        q1, _, q3 = quantiles(values, n=4, method="inclusive")
    return {"min": low, "q1": q1, "q3": q3, "max": high}


def _trend(rows, dates, metric, series):
    observations = _observations(rows, dates, metric)
    third = len(dates) // 3
    first = _group(observations, dates[:third])
    last = _group(observations, dates[-third:])
    comparison = _compare(first, last, sparse_minimum=3 if metric == "vo2_max" else None)
    result = {
        "metric": metric,
        "unit": UNITS[metric],
        **_summarize(observations, dates),
        "distribution": _distribution(observations.values()),
        "comparison": {"first": first, "last": last, **comparison},
    }
    if metric == "sleep":
        result["date_basis"] = "wake_date"
    if series:
        result["series"] = [
            {"date": observed_date.isoformat(), "value": value}
            for observed_date, value in observations.items()
        ]
    return result


def _patterns(rows, dates):
    sleep = _observations(rows, dates, "sleep")
    exercise = _observations(rows, dates, "exercise_minutes")
    in_bed = _observations(rows, dates, "in_bed")
    efficiency = {
        day: 100 * (hours / in_bed[day])
        for day, hours in sleep.items()
        if day in in_bed and 0 < hours <= in_bed[day] <= 24
    }
    weekdays = [day for day in dates if day.weekday() < 5]
    weekends = [day for day in dates if day.weekday() >= 5]
    weekday = _group(sleep, weekdays)
    weekend = _group(sleep, weekends)
    variability = _summarize(sleep, dates)
    center = variability["median"]
    variability["mad"] = (
        median(abs(value - center) for value in sleep.values()) if len(sleep) >= 2 else None
    )
    return {
        "sleep_unit": UNITS["sleep"],
        "sleep_date_basis": "wake_date",
        "sleep_variability": variability,
        "weekend_vs_weekday": {
            "weekday": weekday,
            "weekend": weekend,
            **_compare(weekday, weekend),
        },
        "exercise_next_sleep": _lag_one_spearman(exercise, sleep, dates),
        "exercise_next_sleep_efficiency": {
            "exercise_unit": UNITS["exercise_minutes"],
            "sleep_efficiency_unit": "%",
            "lag_days": 1,
            **_lag_one_spearman(exercise, efficiency, dates),
        },
    }


def _lag_one_spearman(exercise, next_values, dates):
    pairs = [
        (exercise[day], next_values[next_day])
        for day, next_day in pairwise(dates)
        if day in exercise and next_day in next_values
    ]
    n = len(pairs)
    result = {"coverage": _coverage(n, len(dates) - 1), "rho": None}
    if n == 0:
        return {**result, "quality": "missing"}
    if n < 10:
        return {**result, "quality": "insufficient_pairs"}
    exercise_values, outcome_values = zip(*pairs)
    try:
        rho = correlation(_ranks(exercise_values), _ranks(outcome_values))
    except StatisticsError:
        return {**result, "quality": "constant_values"}
    return {**result, "rho": rho, "quality": "ok"}


def _ranks(values):
    """Assign each tied group the mean of its one-based ranks."""
    by_value = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    first = 1
    for _, group in groupby(by_value, key=values.__getitem__):
        indices = list(group)
        last = first + len(indices) - 1
        rank = (first + last) / 2
        for index in indices:
            ranks[index] = rank
        first = last + 1
    return ranks
