"""Daily estimates from date-keyed, normalized measurements.

Sleep uses 85% capped duration adequacy and 15% valid asleep/in-bed
efficiency, or duration alone. Its automatic target is the inclusive 75th
percentile of at least 14 prior observations in 28 nights, bounded to 7–9 h,
with an 8 h default. Duration scoring adds one seventh of the preceding seven
nights' net target deficit when all seven are valid, up to a 12 h target.
Seven-night shortfall sums each observed night's deficit against that night's
own base target. Net target deficit lets surplus offset deficits and requires
seven valid nights. The next-night scenario adds one seventh of the net
deficit to the next wake date's base target.
Sleep timing consistency uses the median shortest clock change, in minutes,
for night starts and ends across adjacent calendar nights in the last 14
nights, including the requested night. Each estimate needs five valid pairs
and has no effect on the sleep score.
Deep and REM shares compare complete nights to the preceding 28 nights.
Each valid night contributes one share per stage, with no scoring weight.

Recovery averages eligible log-HRV and inverse RHR scores equally. Each score
is 50 + 50*tanh(z/2), where z is the oriented deviation from the prior median
divided by max(1.4826*MAD, floor). The floors are 0.10 log-ms and 2 bpm.
Sleep sufficiency is context. HRV is Apple Health daily SDNN in milliseconds.

Strain selects exercise minutes, falling back to active energy when exercise
minutes cannot be scored. Its midrank percentile counts half of the ties.
All relative scores need 14 valid observations in the preceding 28 days.
Observed zero volume remains a measurement and scores zero when eligible.
The 7-day and preceding 21-day means use observed days only, with the queried
day in the 7-day window.
"""

from datetime import date, timedelta
from math import atan2, cos, fsum, hypot, inf, isclose, isfinite, log, remainder, sin, tanh, tau
from statistics import mean, median, quantiles

from .history import UNITS
from .normalize import (
    _SERIES,
    _SLEEP_FLOAT_TOLERANCE,
    _SLEEP_ROUNDING_HOURS,
    _SLEEP_STAGE_TOTAL_TOLERANCE,
)
from .quality import MIN_PRIOR, PRIOR_DAYS, RECOVERY_SIGNALS, baseline_evidence, recovery_limitations


Rows = dict[date, dict[str, float]]
DEBT_NIGHTS = 7
SLEEP_TARGET_LIMIT_TOLERANCE = 1e-12
SLEEP_STAGES = ("deep", "rem", "core")
MINUTES_PER_DAY = 1440
TIMING_MIN_RESULTANT = 0.5
TIMING_FLOAT_TOLERANCE = 1e-12
HIGHER_MEANS = {
    "sleep": "greater sleep adequacy",
    "recovery": "more favorable recovery signals relative to personal history",
    "strain": "higher activity volume relative to personal history",
}


def daily(kind: str, rows: Rows, day: date, target_hours: float | None = None) -> dict:
    """Score the requested day with strictly earlier reference observations.

    An explicit sleep target must be finite and between 4 and 12 hours.
    Returned targets preserve its supplied precision when used directly.
    Descriptive baselines are prior medians, even when too sparse for scoring.
    Deltas and directions are measured minus baseline, in the original unit.
    Missing or invalid observations are omitted from reference statistics.
    Scores range from 0 to 100. Components report their scoring weights, and
    other floats are rounded to four decimal places when returned.
    Recovery leave-one-out changes are calculated before rounding.
    """
    if not isinstance(kind, str) or kind not in HIGHER_MEANS:
        raise ValueError(f"Unknown daily analytics kind: {kind!r}")
    if target_hours is not None and not 4 <= target_hours <= 12:
        raise ValueError("target_hours must be between 4 and 12")

    if kind == "sleep":
        result = _sleep(rows, day, target_hours)
        metrics = ("sleep",)
    elif kind == "recovery":
        result = _recovery(rows, day, target_hours)
        metrics = RECOVERY_SIGNALS
    else:
        result = _strain(rows, day)
        metrics = (result["metric"],)

    result["quality"]["baseline_evidence"] = {
        metric: _prior_baseline(rows, day, metric, result["components"][metric]["unit"])
        for metric in metrics
    }
    if kind == "recovery":
        hrv, rhr = RECOVERY_SIGNALS
        changes = dict.fromkeys(RECOVERY_SIGNALS)
        if result["quality"]["eligible_signals"] == 2:
            changes[hrv] = result["components"][rhr]["score"] - result["score"]
            changes[rhr] = result["components"][hrv]["score"] - result["score"]
        result["quality"]["leave_one_out_points"] = changes
        result["quality"]["limitations"] = recovery_limitations(result["components"])

    available = result["score"] is not None
    rounded = _round_output({
        "kind": kind,
        "day": day.isoformat(),
        "estimated": available,
        "confidence": "limited" if available else "unavailable",
        "score_range": [0, 100],
        "higher_means": HIGHER_MEANS[kind],
        **result,
    })
    if target_hours is not None and kind in ("sleep", "recovery"):
        if kind == "sleep":
            sleep, rounded_sleep = result, rounded
            rounded["next_night"]["base_target"]["value"] = target_hours
            if result["next_night"]["value"] == target_hours:
                rounded["next_night"]["value"] = target_hours
        else:
            sleep = result["components"]["sleep"]
            rounded_sleep = rounded["components"]["sleep"]
        rounded_sleep["target"]["value"] = target_hours
        if sleep["scoring_target"]["value"] == target_hours:
            rounded_sleep["scoring_target"]["value"] = target_hours
    return rounded


def vitals(rows: Rows, day: date, metrics: tuple[str, ...]) -> dict:
    """Compare requested daily means with their own prior daily observations."""
    def valid_value(row, metric, maximum):
        value = row.get(metric)
        if type(value) in (int, float) and 0 < value <= maximum:
            return value
        return None

    result = {
        "kind": "vitals",
        "score_weight": 0,
        "method": "daily_mean_vs_prior_median",
        "prior_window_days": PRIOR_DAYS,
        "minimum_n": MIN_PRIOR,
    }
    current = rows.get(day, {})
    history = [
        rows.get(day - timedelta(days=offset), {})
        for offset in range(1, min(PRIOR_DAYS + 1, day.toordinal()))
    ]
    for metric in metrics:
        _, maximum, _ = _SERIES[metric]
        value = valid_value(current, metric, maximum)
        prior = [
            sample for row in history
            if (sample := valid_value(row, metric, maximum)) is not None
        ]
        prior_n = len(prior)
        q1 = center = q3 = reason = None
        if prior_n >= MIN_PRIOR:
            q1, center, q3 = quantiles(prior, n=4, method="inclusive")
        else:
            reason = "insufficient_history"
        if value is None:
            reason = "missing_value"
        result[metric] = {
            "unit": UNITS[metric],
            "value": value,
            "prior_n": prior_n,
            "median": center,
            "q1": q1,
            "q3": q3,
            "delta": value - center if value is not None and center is not None else None,
            "reason": reason,
        }
    return _round_output(result)


def _round_output(value):
    if isinstance(value, dict):
        return {key: _round_output(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_round_output(item) for item in value]
    if isinstance(value, float):
        return round(value, 4) or 0.0
    return value


def _value(row, key):
    value = row.get(key)
    if value is None or not isfinite(value) or value < 0:
        return None
    if key == "sleep" and not 0 < value <= 24:
        return None
    if key in ("heart_rate_variability", "resting_heart_rate") and value == 0:
        return None
    return value


def _history(rows, day, key, start=1, stop=PRIOR_DAYS + 1):
    offsets = range(start, min(stop, day.toordinal()))
    return [
        value
        for offset in offsets
        if (value := _value(rows.get(day - timedelta(days=offset), {}), key))
        is not None
    ]


def _prior_baseline(rows, day, metric, unit):
    prior = [
        _value(rows.get(day - timedelta(days=offset), {}), metric)
        if offset < day.toordinal() else None
        for offset in range(PRIOR_DAYS, 0, -1)
    ]
    return baseline_evidence(prior, unit)


def _difference(value, baseline):
    if value is None or baseline is None:
        return {"delta": None, "direction": None}
    delta = value - baseline
    direction = "above" if delta > 0 else "below" if delta < 0 else "unchanged"
    return {"delta": delta, "direction": direction}


def _comparison(value, unit, prior):
    baseline = median(prior) if prior else None
    return {
        "value": value,
        "unit": unit,
        "missing": value is None,
        "prior_n": len(prior),
        "baseline": baseline,
        **_difference(value, baseline),
    }


def _sleep_target(prior, explicit):
    if explicit is not None:
        return {"value": explicit, "unit": "h", "source": "explicit", "estimated": False}
    if len(prior) >= MIN_PRIOR:
        target = min(9.0, max(7.0, quantiles(prior, n=4, method="inclusive")[2]))
        source = "prior_q75"
    else:
        target, source = 8.0, "adult_default"
    return {"value": target, "unit": "h", "source": source, "estimated": True}


def _sleep_gaps(rows, day, explicit, start):
    gaps = []
    fallback_n = 0
    for offset in range(start, min(start + DEBT_NIGHTS, day.toordinal())):
        night = day - timedelta(days=offset)
        hours = _value(rows.get(night, {}), "sleep")
        if hours is None:
            continue
        prior = _history(rows, night, "sleep")
        target = _sleep_target(prior, explicit)
        gaps.append(target["value"] - hours)
        fallback_n += target["source"] == "adult_default"
    return gaps, fallback_n


def _net_sleep_debt(gaps):
    return max(0.0, fsum(gaps)) if len(gaps) == DEBT_NIGHTS else None


def _sleep_scoring_target(gaps, base):
    debt = _net_sleep_debt(gaps)
    extra = 0.0 if debt is None else debt / DEBT_NIGHTS
    value = base + extra
    reason = None
    if debt is None:
        reason = "incomplete_window"
    elif value > 12:
        if value - 12 > SLEEP_TARGET_LIMIT_TOLERANCE:
            reason = "capped_at_12h"
        value = 12.0
        extra = value - base
    return {
        "value": value,
        "unit": "h",
        "method": "base_only" if debt is None else "prior_net_debt_7d",
        "prior_n": len(gaps),
        "prior_debt": debt,
        "extra": extra,
        "reason": reason,
    }


def _sleep_efficiency(row, hours):
    in_bed = _value(row, "in_bed")
    if hours is not None and in_bed and hours <= in_bed:
        return 100 * (hours / in_bed)
    return None


def _sleep_snapshot(rows, day, explicit):
    """Return the sleep score data and fallback count for a complete debt window."""
    row = rows.get(day, {})
    hours = _value(row, "sleep")
    efficiency = _sleep_efficiency(row, hours)
    prior = _history(rows, day, "sleep")
    target = _sleep_target(prior, explicit)
    gaps, fallback_n = _sleep_gaps(rows, day, explicit, start=1)
    scoring_target = _sleep_scoring_target(gaps, target["value"])
    debt_fallback_n = fallback_n if scoring_target["prior_debt"] is not None else None
    duration = score = None
    duration_weight = efficiency_weight = 0
    if hours is not None:
        duration = 100 * min(hours / scoring_target["value"], 1)
        score = duration
        duration_weight = 1
        if efficiency is not None:
            duration_weight, efficiency_weight = 0.85, 0.15
            score = duration_weight * duration + efficiency_weight * efficiency

    return {
        "score": score,
        "target": target,
        "scoring_target": scoring_target,
        "components": {
            "sleep": {
                **_comparison(hours, "h", prior),
                "score": duration,
                "weight": duration_weight,
            },
            "efficiency": {
                "value": efficiency,
                "unit": "%",
                "missing": efficiency is None,
                "weight": efficiency_weight,
            },
        },
    }, debt_fallback_n


def _nightly_continuity(row, hours):
    awake_minutes = awake_segments = efficiency = None
    if hours is not None:
        awake = _value(row, "awake")
        if (
            awake is not None and awake <= 24
            and hours + awake <= 24 + _SLEEP_ROUNDING_HOURS + _SLEEP_FLOAT_TOLERANCE
        ):
            awake_minutes = awake * 60
        awake_segments = row.get("awake_segments")
        efficiency = _sleep_efficiency(row, hours)
    return {
        "awake_minutes": awake_minutes,
        "awake_segments": awake_segments,
        "efficiency_pct": efficiency,
    }


def _sleep_continuity(rows, day, row, hours):
    current = _nightly_continuity(row, hours)
    prior = {metric: [] for metric in current}
    for offset in range(1, min(PRIOR_DAYS + 1, day.toordinal())):
        night = rows.get(day - timedelta(days=offset), {})
        for metric, value in _nightly_continuity(night, _value(night, "sleep")).items():
            if value is not None:
                prior[metric].append(value)

    result = {
        "method": "nightly_summary",
        "extra_score_weight": 0,
        "prior_window_days": PRIOR_DAYS,
        "minimum_n": MIN_PRIOR,
        "segment_durations_available": False,
    }
    for metric, value in current.items():
        samples = prior[metric]
        center = median(samples) if len(samples) >= MIN_PRIOR else None
        result[metric] = {
            "value": value,
            "prior_n": len(samples),
            "median": center,
            "delta": value - center if value is not None and center is not None else None,
        }
    return result


def _timing_consistency(rows, day):
    nights = [
        rows.get(day - timedelta(days=offset), {})
        for offset in range(min(14, day.toordinal()))
    ]
    result = {"unit": "min"}
    for label in ("night_start", "night_end"):
        values = [_value(night, f"{label}_min") for night in nights]
        changes = []
        for current, previous in zip(values, values[1:]):
            if current is None or previous is None or max(current, previous) >= 1440:
                continue
            change = abs(current - previous)
            changes.append(min(change, 1440 - change))
        result[label] = {
            "median_change": median(changes) if len(changes) >= 5 else None,
            "pair_n": len(changes),
        }
    return result


def _timing_sleep_row(row):
    hours = row.get("sleep")
    return row if type(hours) in (int, float) and 0 < hours <= 24 else {}


def _clock_minutes(row, key):
    value = row.get(key)
    return value if type(value) in (int, float) and 0 <= value < MINUTES_PER_DAY else None


def _circular_timing(values, minimum_n):
    n = len(values)
    if not n:
        return None, None

    angles = [value * tau / MINUTES_PER_DAY for value in values]
    x = fsum(cos(angle) for angle in angles) / n
    y = fsum(sin(angle) for angle in angles) / n
    resultant = min(1.0, hypot(x, y))
    concentrated = resultant > TIMING_MIN_RESULTANT or isclose(
        resultant, TIMING_MIN_RESULTANT, rel_tol=0, abs_tol=TIMING_FLOAT_TOLERANCE,
    )
    center = atan2(y, x) * MINUTES_PER_DAY / tau if n >= minimum_n and concentrated else None
    return center, resultant


def _clock_output(value):
    if value is None:
        return None
    # Rounding a time just before midnight can carry it into the next day.
    return _round_output(value % MINUTES_PER_DAY) % MINUTES_PER_DAY


def _clock_delta(value, center):
    if value is None or center is None:
        return None
    delta = remainder(value - center, MINUTES_PER_DAY)
    if isclose(abs(delta), MINUTES_PER_DAY / 2, rel_tol=0, abs_tol=TIMING_FLOAT_TOLERANCE):
        return None
    return delta


def _timing_baseline(rows, day):
    current = _timing_sleep_row(rows.get(day, {}))
    nights = []
    for offset in range(1, min(PRIOR_DAYS + 1, day.toordinal())):
        wake_date = day - timedelta(days=offset)
        night = _timing_sleep_row(rows.get(wake_date, {}))
        if night:
            nights.append((wake_date.weekday() >= 5, night))

    result = {
        "method": "circular_mean",
        "unit": "local_min_since_midnight",
        "delta_unit": "min",
        "score_weight": 0,
        "prior_window_days": PRIOR_DAYS,
        "minimum_n": MIN_PRIOR,
        "minimum_resultant": TIMING_MIN_RESULTANT,
    }
    for label in ("night_start", "night_end"):
        key = f"{label}_min"
        value = _clock_minutes(current, key)
        weekday, weekend = [], []
        for is_weekend, night in nights:
            if (minutes := _clock_minutes(night, key)) is not None:
                (weekend if is_weekend else weekday).append(minutes)

        center, resultant = _circular_timing(weekday + weekend, MIN_PRIOR)
        weekend_shift = None
        if center is not None:
            weekday_center, _ = _circular_timing(weekday, 10)
            weekend_center, _ = _circular_timing(weekend, 4)
            weekend_shift = _clock_delta(weekend_center, weekday_center)
        result[label] = {
            "value": _clock_output(value),
            "prior_n": len(weekday) + len(weekend),
            "mean": _clock_output(center),
            "delta": _clock_delta(value, center),
            "resultant": resultant,
            "weekday_n": len(weekday),
            "weekend_n": len(weekend),
            "weekend_shift": weekend_shift,
        }
    return result


def _stage_hours(row, stage):
    value = row.get(stage)
    return value if type(value) in (int, float) and 0 <= value < inf else None


def _staged_sleep(row, hours):
    if hours is None or ("unspecified" in row and _stage_hours(row, "unspecified") != 0):
        return None
    stages = {stage: _stage_hours(row, stage) for stage in SLEEP_STAGES}
    if any(value is None or value > 24 for value in stages.values()):
        return None
    total = fsum(stages.values())
    if not 0 < total <= 24 or abs(total - hours) > _SLEEP_STAGE_TOTAL_TOLERANCE:
        return None
    return stages, total


def _stage_comparison(rows, day, row, hours):
    current = _staged_sleep(row, hours)
    prior = []
    for offset in range(1, min(PRIOR_DAYS + 1, day.toordinal())):
        night = rows.get(day - timedelta(days=offset), {})
        staged = _staged_sleep(night, _value(night, "sleep"))
        if staged is not None:
            prior.append(staged)

    enough_history = len(prior) >= MIN_PRIOR
    if current is not None:
        status = "ok" if enough_history else "insufficient_history"
    elif hours is not None and any(stage in row for stage in SLEEP_STAGES):
        status = "incomplete_stages"
    else:
        status = "unavailable"

    result = {
        "score_weight": 0,
        "method": "share_of_staged_sleep",
        "prior_window_days": PRIOR_DAYS,
        "prior_n": len(prior),
        "minimum_n": MIN_PRIOR,
        "status": status,
        "confidence": "limited" if status == "ok" else "unavailable",
    }
    for stage in ("deep", "rem"):
        comparison = result[stage] = dict.fromkeys(
            ("share_pct", "median_pct", "q1_pct", "q3_pct", "median_hours", "delta_pp")
        )
        if current is not None:
            stages, total = current
            comparison["share_pct"] = 100 * (stages[stage] / total)
        if enough_history:
            shares = [100 * (stages[stage] / total) for stages, total in prior]
            q1, center, q3 = quantiles(shares, n=4, method="inclusive")
            comparison.update(
                median_pct=center, q1_pct=q1, q3_pct=q3,
                median_hours=median(stages[stage] for stages, _ in prior),
            )
            if current is not None:
                comparison["delta_pp"] = comparison["share_pct"] - center
    return result


def _sleep(rows, day, explicit):
    result, _ = _sleep_snapshot(rows, day, explicit)
    gaps, _ = _sleep_gaps(rows, day, explicit, start=0)
    debt = _net_sleep_debt(gaps)
    complete = debt is not None

    row = rows.get(day, {})
    hours = result["components"]["sleep"]["value"]
    details = {key: _value(row, key) for key in ("in_bed", "awake")}
    details.update({stage: _stage_hours(row, stage) for stage in SLEEP_STAGES})
    missing = [key for key, data in result["components"].items() if data["missing"]]
    missing.extend(key for key, value in details.items() if value is None)
    return {
        **result,
        "details": {"unit": "h", **details},
        "continuity": _sleep_continuity(rows, day, row, hours),
        "stage_comparison": _stage_comparison(rows, day, row, hours),
        "timing_consistency_14d": _timing_consistency(rows, day),
        "timing_baseline_28d": _timing_baseline(rows, day),
        "shortfall_7d": {
            "value": sum(max(gap, 0.0) for gap in gaps) if gaps else None,
            "unit": "h",
            "observed_n": len(gaps),
            "missing_n": DEBT_NIGHTS - len(gaps),
        },
        "sleep_debt_7d": {
            "unit": "h",
            "method": "net_target_deficit",
            "observed_n": len(gaps),
            "missing_n": DEBT_NIGHTS - len(gaps),
            "value": debt,
            "surplus": fsum(-gap for gap in gaps if gap < 0) if complete else None,
            "confidence": "limited" if complete else "unavailable",
            "reason": None if complete else "incomplete_window",
        },
        "next_night": _next_night(rows, day, explicit, debt),
        "quality": {"missing": missing, "prior_window_days": PRIOR_DAYS},
    }


def _next_night(rows, day, explicit, debt):
    wake_date = (day + timedelta(days=1)).isoformat() if day < date.max else None
    # The next wake date's prior window includes the requested night.
    prior = _history(rows, day, "sleep", start=0, stop=PRIOR_DAYS)
    base_target = _sleep_target(prior, explicit)
    extra = value = None
    if debt is None:
        reason = "incomplete_window"
    elif wake_date is None:
        reason = "outside_date_range"
    else:
        reason = None
        extra = debt / DEBT_NIGHTS
        value = base_target["value"] + extra
        # Allow floating-point noise at the 12-hour limit.
        if value - 12 > SLEEP_TARGET_LIMIT_TOLERANCE:
            extra = value = None
            reason = "outside_target_range"

    return {
        "wake_date": wake_date,
        "unit": "h",
        "method": "equal_spread_scenario",
        "spread_nights": DEBT_NIGHTS,
        "base_target": base_target,
        "extra": extra,
        "value": value,
        "reason": reason,
    }


def _recovery(rows, day, explicit):
    row = rows.get(day, {})
    components = {}
    signal_scores = []
    insufficient = []
    for metric, unit, floor in (
        ("heart_rate_variability", "ms", 0.10),
        ("resting_heart_rate", "bpm", 2.0),
    ):
        value = _value(row, metric)
        prior = _history(rows, day, metric)
        component = _comparison(value, unit, prior)
        score = None
        if len(prior) < MIN_PRIOR:
            insufficient.append(metric)
        elif value is not None:
            if metric == "heart_rate_variability":
                transformed = [log(item) for item in prior]
                current = log(value)
            else:
                transformed = [-item for item in prior]
                current = -value
            center = median(transformed)
            mad = median(abs(item - center) for item in transformed)
            z = (current - center) / max(1.4826 * mad, floor)
            score = 50 + 50 * tanh(z / 2)
            signal_scores.append(score)
        components[metric] = {**component, "score": score}
    components["heart_rate_variability"]["measurement"] = "apple_health_daily_sdnn"
    weight = 1 / len(signal_scores) if signal_scores else 0
    for component in components.values():
        component["weight"] = weight if component["score"] is not None else 0

    sleep, _ = _sleep_snapshot(rows, day, explicit)
    components["sleep"] = {
        **sleep["components"]["sleep"],
        "score": sleep["score"],
        "weight": 0,
        "target": sleep["target"],
        "scoring_target": sleep["scoring_target"],
        "role": "context",
    }
    return {
        "score": mean(signal_scores) if signal_scores else None,
        "components": components,
        "quality": {
            "missing": [key for key, data in components.items() if data["missing"]],
            "insufficient_history": insufficient,
            "eligible_signals": len(signal_scores),
            "prior_window_days": PRIOR_DAYS,
        },
    }


def _strain(rows, day):
    row = rows.get(day, {})
    candidates = {}
    for metric, unit in (("exercise_minutes", "min"), ("active_energy", "kcal")):
        value = _value(row, metric)
        prior = _history(rows, day, metric)
        score = None
        if value is not None and len(prior) >= MIN_PRIOR:
            if value == 0:
                score = 0.0
            else:
                below = sum(item < value for item in prior)
                tied = sum(item == value for item in prior)
                score = 100 * (below + 0.5 * tied) / len(prior)
        candidates[metric] = {**_comparison(value, unit, prior), "score": score}

    metric = max(
        candidates,
        key=lambda key: (candidates[key]["score"] is not None, not candidates[key]["missing"]),
    )
    selected = candidates[metric]
    recent = _history(rows, day, metric, 0, 7)
    earlier = _history(rows, day, metric, 7, 28)
    recent_mean = mean(recent) if recent else None
    earlier_mean = mean(earlier) if earlier else None
    return {
        "score": selected["score"],
        "metric": metric,
        "components": {metric: {**selected, "weight": 1}},
        "comparison_7d_vs_prior_21d": {
            "unit": f"{selected['unit']}/day",
            "recent_7d": {
                "mean": recent_mean,
                "observed_n": len(recent),
                "missing_n": 7 - len(recent),
            },
            "prior_21d": {
                "mean": earlier_mean,
                "observed_n": len(earlier),
                "missing_n": 21 - len(earlier),
            },
            **_difference(recent_mean, earlier_mean),
        },
        "quality": {
            "missing": [key for key, data in candidates.items() if data["missing"]],
            "insufficient_history": [metric] if selected["prior_n"] < MIN_PRIOR else [],
            "prior_window_days": PRIOR_DAYS,
        },
    }
