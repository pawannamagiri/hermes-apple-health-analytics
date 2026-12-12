"""Describe local-day activity and next-day recovery from normalized summaries."""

from collections import Counter
from datetime import date, datetime, timedelta
from statistics import mean, median

from .history import UNITS, _coverage, _lag_one_spearman, _window
from .load import _CURVES, _finite_number, _session_item, _summary
from .scores import MIN_PRIOR, PRIOR_DAYS, Rows, _history, _recovery, _round_output, _value


_DAY = timedelta(days=1)
_PAIR_DAYS = 28
_WEEK_DAYS = 7
_EXERCISE = "exercise_minutes"
_HRV = "heart_rate_variability"
_RHR = "resting_heart_rate"
_BASES = ("hrv_and_rhr", "hrv_only", "rhr_only")
_BASELINE = {"prior_window_days": PRIOR_DAYS, "minimum_n": MIN_PRIOR}


def balance(
    rows: Rows,
    day: date,
    *,
    sessions: dict[date, list[dict]] | None = None,
    complete: bool = False,
    max_hr_bpm: float | None = None,
    trimp_curve: str | None = None,
) -> dict:
    """Pair D−28 through D−1 with recovery on D−27 through closed day D.

    The caller supplies local calendar dates. Exercise comparisons use the
    mean across measured days. Workout comparisons use recorded-session totals
    per week, with each workout referenced to its own preceding 28 days.
    Rolling exercise sums require seven measured days ending on the exposure
    date. Recovery comparisons use the median of paired scores in each group
    of scored signals. Deltas require four recent and eleven prior exercise
    days, or two recent and three prior workout days with scorable period
    totals. Recovery deltas apply those day counts to each basis's pairs.
    Spearman needs ten pairs and variation in each input.
    """
    if not isinstance(day, date) or isinstance(day, datetime):
        raise ValueError("invalid_day")
    if day.toordinal() <= _PAIR_DAYS:
        raise ValueError("invalid_window")
    use_workouts = max_hr_bpm is not None
    if use_workouts:
        max_hr_bpm = _finite_number(max_hr_bpm)
        if max_hr_bpm is None or max_hr_bpm <= 0:
            raise ValueError("invalid_max_hr_bpm")
    if trimp_curve is not None and (
        not use_workouts or not isinstance(trimp_curve, str) or trimp_curve not in _CURVES
    ):
        raise ValueError("invalid_trimp_curve")

    dates = [day - offset * _DAY for offset in range(_PAIR_DAYS, -1, -1)]
    exposure_dates = dates[:-1]
    rolling = workout_items = None
    if use_workouts:
        curve = _CURVES.get(trimp_curve)
        if sessions is not None:
            workout_items = {
                d: _workout_items(rows, d, sessions.get(d, ()), max_hr_bpm, curve)
                for d in exposure_dates
            }
        values, exposure_reasons = _workout_days(exposure_dates, workout_items, complete)
        exposure = {
            "metric": "recorded_workout_load",
            "method": trimp_curve or "hrr_minutes",
            "unit": "AU" if curve else "HRR-min",
            "reference": {
                "max_hr_source": "explicit_max_hr",
                "max_hr_bpm": max_hr_bpm,
                "resting_hr_source": "workout_date_prior_28d_median",
                **_BASELINE,
            },
        }
    else:
        values, rolling = _exercise_days(rows, exposure_dates)
        missing = _PAIR_DAYS - len(values)
        exposure_reasons = {"missing_exercise_minutes": missing} if missing else {}
        exposure = {"metric": _EXERCISE, "unit": UNITS[_EXERCISE], "reference": "daily_measurement"}

    recovery, recovery_reasons = _recovery_days(rows, dates[1:])
    basis_counts = {basis: len(scores) for basis, scores in recovery.items() if scores}
    coverage = {
        "basis_counts": basis_counts,
        "exposure_reasons": exposure_reasons,
        "recovery_reasons": recovery_reasons,
    }
    report = {
        "kind": "balance",
        "day": day.isoformat(),
        "lag_days": 1,
        "exposure": {**exposure, "coverage": _coverage(len(values), _PAIR_DAYS)},
        "recovery": {
            "unit": "points",
            "score_range": [0, 100],
            "reference": _BASELINE,
            "coverage": _coverage(sum(basis_counts.values()), _PAIR_DAYS),
        },
        "coverage": coverage,
        "association": _association(values, recovery, dates),
        "activity_accumulation": {"reason": "requires_exercise_minutes_exposure"},
    }
    if rolling is not None:
        rolling_coverage = _coverage(len(rolling), _PAIR_DAYS)
        coverage["rolling_gap_count"] = rolling_coverage["missing"]
        report["activity_accumulation"] = {
            "metric": _EXERCISE,
            "unit": UNITS[_EXERCISE],
            "window_days": _WEEK_DAYS,
            "aggregation": "sum",
            "coverage": rolling_coverage,
            "association": _association(rolling, recovery, dates),
        }

    earlier, recent = (
        _period(period, values, recovery, use_workouts, workout_items, complete)
        for period in (exposure_dates[:-_WEEK_DAYS], exposure_dates[-_WEEK_DAYS:])
    )
    earlier_min, recent_min = (3, 2) if use_workouts else (11, 4)
    earlier_load, recent_load = earlier["load"], recent["load"]
    enough_load_days = (
        earlier_load["coverage"]["n"] >= earlier_min and recent_load["coverage"]["n"] >= recent_min
    )
    load_available = earlier_load["value"] is not None and recent_load["value"] is not None
    paired_deltas = {}
    for basis in _BASES:
        earlier_pair = earlier["paired_recovery"][basis]
        recent_pair = recent["paired_recovery"][basis]
        enough_pairs = earlier_pair["n"] >= earlier_min and recent_pair["n"] >= recent_min
        paired_deltas[basis] = _delta(
            earlier_pair["median"], recent_pair["median"],
            None if enough_pairs else "insufficient_pairs", available=load_available,
        )
    report["comparison_7d_vs_prior_21d"] = {
        "load_unit": f"{exposure['unit']}/{'week' if use_workouts else 'day'}",
        "recent_7d": recent,
        "prior_21d": earlier,
        "load_delta": _delta(
            earlier_load["value"], recent_load["value"], None if enough_load_days else "insufficient_coverage",
        ),
        "paired_recovery_delta": paired_deltas,
    }
    return _round_output(report)


def _exercise_days(rows, dates):
    earlier = [dates[0] - offset * _DAY for offset in range(1, min(_WEEK_DAYS, dates[0].toordinal()))]
    exercise = {
        d: value
        for d in (*earlier, *dates)
        if (value := _value(rows.get(d, {}), _EXERCISE)) is not None
    }
    rolling = {}
    for d in dates:
        offsets = range(min(_WEEK_DAYS, d.toordinal()))
        window = [exercise.get(d - offset * _DAY) for offset in offsets]
        if len(window) == _WEEK_DAYS and None not in window:
            rolling[d] = sum(window)
    return {d: exercise[d] for d in dates if d in exercise}, rolling


def _workout_items(rows, day, sessions, maximum, curve):
    if not sessions:
        return []
    prior = _history(rows, day, _RHR)
    resting = median(prior) if len(prior) >= MIN_PRIOR else None
    reason = None
    if resting is None:
        reason = "insufficient_rhr_history"
    elif resting >= maximum:
        reason = "invalid_rhr_reference"
    return [_session_item(item, resting, maximum, curve, reason) for item in sessions]


def _workout_days(dates, items_by_date, complete):
    values, reasons = {}, Counter()
    for d in dates:
        items = items_by_date[d] if items_by_date is not None else None
        summary = _summary(items, complete, 1)
        reason = summary["reason"]
        if reason is None:
            values[d] = summary["total"]
        else:
            if reason == "unscored_workouts":
                item_reasons = {item["reason"] for item in items if item["load"] is None}
                if len(item_reasons) == 1:
                    reason = item_reasons.pop()
            reasons[reason] += 1
    return values, reasons


def _recovery_days(rows, dates):
    groups = {basis: {} for basis in _BASES}
    reasons = Counter()
    for d in dates:
        result = _recovery(rows, d, None)
        hrv, rhr = (result["components"][metric] for metric in (_HRV, _RHR))
        if result["score"] is None:
            missing_signals = hrv["missing"] and rhr["missing"]
            reason = "missing_recovery_signals" if missing_signals else "insufficient_recovery_history"
            reasons[reason] += 1
            continue
        if hrv["score"] is None:
            basis = "rhr_only"
        elif rhr["score"] is None:
            basis = "hrv_only"
        else:
            basis = "hrv_and_rhr"
        groups[basis][d] = result["score"]
    return groups, reasons


def _association(exposure, recovery, dates):
    return {
        "method": "spearman",
        "by_basis": {
            basis: _lag_one_spearman(exposure, scores, dates)
            for basis, scores in recovery.items()
        },
    }


def _period(dates, exposure, recovery, use_workouts, workout_items, complete):
    observed = [d for d in dates if d in exposure]
    if use_workouts:
        items = None if workout_items is None else [item for d in dates for item in workout_items[d]]
        summary = _summary(items, complete, len(dates) // _WEEK_DAYS)
        value, reason = summary["per_week"], summary["reason"]
    else:
        value = mean(exposure[d] for d in observed) if observed else None
        reason = None if observed else "missing_exercise_minutes"

    paired_recovery = {}
    for basis, scores in recovery.items():
        paired = [scores[d + _DAY] for d in observed if d + _DAY in scores]
        paired_recovery[basis] = {
            "n": len(paired),
            "median": median(paired) if paired else None,
            "reason": None if paired else "no_pairs",
        }
    return {
        "exposure_window": _window(dates[0], dates[-1]),
        "recovery_window": _window(dates[0] + _DAY, dates[-1] + _DAY),
        "load": {"value": value, "reason": reason, "coverage": _coverage(len(observed), len(dates))},
        "paired_recovery": paired_recovery,
    }


def _delta(earlier, recent, sparse_reason, *, available=True):
    if not available or earlier is None or recent is None:
        return {"value": None, "reason": "missing_period_value"}
    if sparse_reason:
        return {"value": None, "reason": sparse_reason}
    return {"value": recent - earlier, "reason": None}
