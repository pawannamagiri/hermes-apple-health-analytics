"""Cardiovascular load estimates for recorded workouts."""

from datetime import date, timedelta
from math import exp, isfinite
from statistics import median

from .scores import MIN_PRIOR, PRIOR_DAYS, Rows, _round_output


# Coefficients for the Banister curves reported in doi:10.1152/japplphysiol.00482.2003.
_CURVES = {"banister_male": (0.64, 1.92), "banister_female": (0.86, 1.67)}


def cardio_load(
    rows: Rows,
    sessions: dict[date, list[dict]] | None,
    day: date,
    max_hr_bpm: float,
    trimp_curve: str | None = None,
    *,
    complete: bool = True,
) -> dict:
    """Estimate recorded workout load using an explicit, caller-validated max HR.

    All sessions use one resting HR median from the 28 dates before ``day``.
    A missing date in a known list has no recorded sessions. A list that is
    unknown or marked incomplete cannot support totals. The comparison covers
    offsets 0–6 and 7–27, dividing the earlier total by three for a weekly rate.
    """
    if trimp_curve is not None and (not isinstance(trimp_curve, str) or trimp_curve not in _CURVES):
        raise ValueError(f"Unknown TRIMP curve: {trimp_curve!r}")
    method = trimp_curve or "hrr_minutes"
    curve = _CURVES.get(trimp_curve)
    unit = "AU" if curve else "HRR-min"
    dates = [
        day - timedelta(days=offset)
        for offset in range(min(PRIOR_DAYS + 1, day.toordinal()))
    ]
    prior = [
        value for prior_day in dates[1:]
        if (value := _finite_number(rows.get(prior_day, {}).get("resting_heart_rate"))) is not None
        and value > 0
    ]
    resting_hr = median(prior) if len(prior) >= MIN_PRIOR else None
    reference_reason = None
    if resting_hr is None:
        reference_reason = "insufficient_rhr_history"
    elif not isfinite(resting_hr) or resting_hr >= max_hr_bpm:
        resting_hr = None
        reference_reason = "invalid_rhr_reference"

    target_items = recent_items = earlier_items = None
    if sessions is not None:
        by_day = [
            [
                _session_item(session, resting_hr, max_hr_bpm, curve, reference_reason)
                for session in sessions.get(workout_day, ())
            ]
            for workout_day in dates[:28]
        ]
        target_items = by_day[0]
        recent_items = [item for items in by_day[:7] for item in items]
        earlier_items = [item for items in by_day[7:] for item in items]

    target = _summary(target_items, complete, 1)
    recent = _summary(recent_items, complete, 1)
    earlier = _summary(earlier_items, complete, 3)
    delta = None
    if recent["per_week"] is not None and earlier["per_week"] is not None:
        delta = recent["per_week"] - earlier["per_week"]
    available = bool(target["scored_n"]) or recent["total"] is not None or earlier["total"] is not None
    flags = [flag for flag in (
        reference_reason,
        "workouts_unknown" if sessions is None else None,
        "workouts_incomplete" if not complete else None,
    ) if flag is not None]
    return _round_output({
        "day": day.isoformat(),
        "method": method,
        "unit": unit,
        "reference": {
            "resting_heart_rate_bpm": resting_hr,
            "max_hr_bpm": max_hr_bpm,
            "prior_n": len(prior),
            "source": "prior_28d_median" if resting_hr is not None else None,
        },
        "confidence": "limited" if available else "unavailable",
        "flags": flags,
        "items": target_items or [],
        "total": target["total"],
        "reason": target["reason"],
        "comparison_7d_vs_prior_21d": {
            "unit": f"{unit}/week",
            "recent_7d": recent,
            "prior_21d": earlier,
            "delta": delta,
        },
    })


def _finite_number(value: object) -> float | None:
    if type(value) in (int, float):
        try:
            number = float(value)
        except OverflowError:
            return None
        if isfinite(number):
            return number
    return None


def _session_item(session, resting_hr, max_hr, curve, reference_reason):
    minutes = _finite_number(session.get("duration_minutes"))
    raw_mean = session.get("mean_heart_rate_bpm")
    raw_peak = session.get("peak_heart_rate_bpm")
    mean_hr = _finite_number(raw_mean)
    peak_hr = _finite_number(raw_peak)
    fraction = load = None
    if minutes is None or minutes <= 0:
        reason = "invalid_duration"
    elif raw_mean is None:
        reason = "missing_mean_hr"
    elif mean_hr is None or mean_hr <= 0:
        reason = "invalid_mean_hr"
    elif mean_hr > max_hr:
        reason = "mean_hr_above_max"
    elif raw_peak is not None and (peak_hr is None or peak_hr < mean_hr or peak_hr > max_hr):
        reason = "invalid_peak_hr"
    elif reference_reason is not None:
        reason = reference_reason
    elif mean_hr <= resting_hr:
        reason = "mean_hr_at_or_below_resting"
    else:
        reason = None
        fraction = (mean_hr - resting_hr) / (max_hr - resting_hr)
        load = minutes * fraction
        if curve is not None:
            a, b = curve
            load *= a * exp(b * fraction)
        if not isfinite(load):
            load = None
            reason = "nonfinite_load"
    return {
        "activity_type": session.get("activity_type"),
        "duration_minutes": minutes,
        "mean_heart_rate_bpm": mean_hr,
        "peak_heart_rate_bpm": peak_hr,
        "hrr_fraction": fraction,
        "load": load,
        "reason": reason,
    }


def _summary(items, complete, weeks):
    loads = [item["load"] for item in (items or ()) if item["load"] is not None]
    total = None
    if items is None:
        reason = "workouts_unknown"
    elif not complete:
        reason = "workouts_incomplete"
    elif not items:
        reason = "no_recorded_workouts"
    elif len(loads) != len(items):
        reason = "unscored_workouts"
    else:
        total = sum(loads)
        reason = None
        if not isfinite(total):
            total = None
            reason = "nonfinite_load"
    return {
        "total": total,
        "per_week": total / weeks if total is not None else None,
        "session_n": len(items) if items is not None else None,
        "scored_n": len(loads) if items is not None else None,
        "reason": reason,
    }
