"""Summarize past daily scores and sustained differences in raw measurements."""

from collections import Counter
from datetime import date, datetime, timedelta
from statistics import median, quantiles

from .history import UNITS, _compare, _coverage, _distribution, _group, _observations, _summarize, _window
from .scores import HIGHER_MEANS, Rows, _recovery, _round_output, _sleep_snapshot, _strain


def _dates(day: date, days: int) -> list[date]:
    if not isinstance(day, date) or isinstance(day, datetime):
        raise ValueError("invalid_day")
    if day.toordinal() < days:
        raise ValueError("invalid_window")
    return [day - timedelta(days=offset) for offset in reversed(range(days))]


def _score(rows: Rows, day: date, metric: str, target_hours: float | None):
    debt_fallback_n = None
    if metric == "sleep":
        result, debt_fallback_n = _sleep_snapshot(rows, day, target_hours)
        efficiency = result["components"]["efficiency"]["weight"]
        basis = "duration_efficiency" if efficiency else "duration_only"
    elif metric == "recovery":
        # Sleep is context in the daily result and contributes no recovery score.
        result = _recovery(rows, day, None)
        if result["quality"]["eligible_signals"] == 2:
            basis = "both"
        elif result["components"]["heart_rate_variability"]["score"] is not None:
            basis = "hrv_only"
        else:
            basis = "rhr_only"
    else:
        result = _strain(rows, day)
        basis = result["metric"]
    return result, basis, debt_fallback_n


def score_history(
    rows: Rows, day: date, metric: str, days: int = 28, series: bool = False,
    target_hours: float | None = None,
) -> dict:
    """Summarize daily scores over an inclusive local-date window.

    Supply normalized rows with the prior warmup. Each score uses the same
    earlier reference dates as the daily score. Coverage counts scored dates.
    The first-to-last-third delta requires adequate coverage and one basis.
    Sleep also requires a consistent target source and debt method, and the
    same number of default targets in complete debt windows.
    """
    if metric not in HIGHER_MEANS:
        raise ValueError("unsupported_metric")
    if type(days) is not int or not 7 <= days <= 54:
        raise ValueError("invalid_days")
    if metric == "sleep" and target_hours is not None and not 4 <= target_hours <= 12:
        raise ValueError("invalid_target_hours")

    dates = _dates(day, days)
    observations = {}
    bases = {}
    fallback_target_n = incomplete_debt_n = 0
    debt_fallback_counts = set()
    for scored_date in dates:
        snapshot, basis, debt_fallback_n = _score(rows, scored_date, metric, target_hours)
        value = snapshot["score"]
        if value is None:
            continue
        observations[scored_date] = value
        bases[scored_date] = basis
        if metric == "sleep":
            fallback_target_n += snapshot["target"]["source"] == "adult_default"
            if debt_fallback_n is None:
                incomplete_debt_n += 1
            else:
                debt_fallback_counts.add(debt_fallback_n)

    basis_counts = dict(sorted(Counter(bases.values()).items()))
    scored_n = len(observations)
    mixed_bases = (
        len(basis_counts) > 1
        or 0 < fallback_target_n < scored_n
        or 0 < incomplete_debt_n < scored_n
        or len(debt_fallback_counts) > 1
    )
    third = days // 3
    first = _group(observations, dates[:third])
    last = _group(observations, dates[-third:])
    comparison = {"quality": "mixed_bases"} if mixed_bases else _compare(first, last)
    result = {
        "kind": "score_history",
        "metric": metric,
        "unit": "points",
        "score_range": [0, 100],
        "higher_means": HIGHER_MEANS[metric],
        "window": _window(dates[0], day),
        **_summarize(observations, dates),
        "distribution": _distribution(observations.values()),
        "basis_counts": basis_counts,
        "mixed_bases": mixed_bases,
        "comparison": {"first": first, "last": last, "delta": None, **comparison},
    }
    if metric == "sleep":
        result["date_basis"] = "wake_date"
        result["target_source"] = "automatic" if target_hours is None else "explicit"
        result["fallback_target_n"] = fallback_target_n
        result["incomplete_debt_n"] = incomplete_debt_n
    if series:
        result["series"] = [
            {"date": scored_date.isoformat(), "value": value, "basis": bases[scored_date]}
            for scored_date, value in observations.items()
        ]
    rounded = _round_output(result)
    if metric == "sleep" and target_hours is not None:
        rounded["target_hours"] = target_hours
    return rounded


def _measurement_window(rows: Rows, dates: list[date], metric: str, minimum: int):
    values = _observations(rows, dates, metric).values()
    n = len(values)
    return {
        "window": _window(dates[0], dates[-1]),
        "coverage": _coverage(n, len(dates)),
        "median": median(values) if n >= minimum else None,
    }, values


def changes(rows: Rows, day: date, metric: str) -> dict:
    """Compare two weekly medians with the preceding 28 calendar days.

    A shift requires both eligible weeks to lie strictly beyond the same
    edge of a nonzero baseline IQR. Delta is the recent week minus baseline.
    """
    if metric not in UNITS:
        raise ValueError("unsupported_metric")

    dates = _dates(day, 42)
    baseline, prior = _measurement_window(rows, dates[:28], metric, 14)
    previous_week, _ = _measurement_window(rows, dates[28:35], metric, 5)
    recent_week, _ = _measurement_window(rows, dates[35:], metric, 5)

    center = baseline["median"]
    weekly_medians = (previous_week["median"], recent_week["median"])
    q1 = q3 = delta = None
    if center is not None:
        q1, _, q3 = quantiles(prior, n=4, method="inclusive")
        if recent_week["median"] is not None:
            delta = recent_week["median"] - center

    shift = reason = None
    if center is None or None in weekly_medians:
        reason = "insufficient_coverage"
    elif q1 == q3:
        reason = "zero_iqr"
    elif min(weekly_medians) > q3:
        shift = "above"
    elif max(weekly_medians) < q1:
        shift = "below"
    else:
        shift = "no_shift"
        reason = "no_sustained_shift"

    result = {
        "kind": "changes",
        "metric": metric,
        "unit": UNITS[metric],
        "baseline": {**baseline, "q1": q1, "q3": q3},
        "previous_week": previous_week,
        "recent_week": recent_week,
        "delta": delta,
        "shift": shift,
        "reason": reason,
    }
    if metric == "sleep":
        result["date_basis"] = "wake_date"
    return _round_output(result)
