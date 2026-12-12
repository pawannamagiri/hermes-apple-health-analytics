"""Estimate workout zones and cardiovascular load on the elapsed clock."""

from bisect import bisect_right
from datetime import datetime, timedelta
from fractions import Fraction
from itertools import pairwise
from math import exp, fsum
from statistics import median

from .load import _CURVES, _finite_number
from .normalize import _MAX_WORKOUT_MINUTES
from .scores import _round_output


_MAX_GAP = timedelta(seconds=30)
_MIN_COVERAGE = 0.8
_MIN_OBSERVED_N = 3
_DURATION_TOLERANCE_SECONDS = 30
_MAX_HEART_RATE_BPM = 300
_ZONE_BOUNDARIES = tuple(Fraction(tenths, 10) for tenths in (0, 3, 4, 6, 9))
_HIGH_INTENSITY_MIN_ZONE_INDEX = 3


def workout_intervals(
    sessions: list[dict],
    readings: list[list[tuple[datetime, datetime, float]]],
    resting_hr: float | None,
    max_hr: float | None,
    trimp_curve: str | None = None,
) -> dict:
    """Summarize start observations already ordered and matched to UTC sessions.

    Each covered gap gives half its time to either endpoint, using the median
    BPM at a shared start. Zone minutes follow the ordered HRR fraction cuts,
    with equality assigned to the higher zone. The load integrates endpoint
    values by the trapezoidal rule. Estimates can include time spent paused.
    """
    if trimp_curve is not None and (not isinstance(trimp_curve, str) or trimp_curve not in _CURVES):
        raise ValueError(f"Unknown TRIMP curve: {trimp_curve!r}")
    curve = _CURVES.get(trimp_curve)
    resting_hr = _finite_number(resting_hr)
    max_hr = _finite_number(max_hr)
    if resting_hr is None or max_hr is None or not 0 < resting_hr < max_hr <= _MAX_HEART_RATE_BPM:
        resting_hr = max_hr = None
    items = [
        _workout_item(session, samples, resting_hr, max_hr, curve)
        for session, samples in zip(sessions, readings, strict=True)
    ]
    loads = [item["load"] for item in items if item["load"] is not None]
    total = None
    if not items:
        reason = "no_recorded_workouts"
    elif len(loads) != len(items):
        reason = "unscored_workouts"
    else:
        total = fsum(loads)
        reason = None
    return _round_output({
        "items": items,
        "total": total,
        "reason": reason,
        "method": trimp_curve or "hrr_minutes",
        "unit": "AU" if curve else "HRR-min",
        "confidence": "limited" if loads else "unavailable",
        "zone_boundaries": {"lower_inclusive_hrr_fractions": [float(cut) for cut in _ZONE_BOUNDARIES]},
        "thresholds": {
            "max_gap_seconds": _MAX_GAP.total_seconds(),
            "min_coverage": _MIN_COVERAGE,
            "min_observed_n": _MIN_OBSERVED_N,
            "high_intensity_min_zone_index": _HIGH_INTENSITY_MIN_ZONE_INDEX,
            "active_duration_tolerance_seconds": _DURATION_TOLERANCE_SECONDS,
        },
    })


def _workout_item(session, samples, resting_hr, max_hr, curve):
    elapsed = session["end"] - session["start"]
    elapsed_seconds = elapsed.total_seconds()
    active_minutes = _finite_number(session.get("duration_minutes"))
    active_lower = (elapsed_seconds - _DURATION_TOLERANCE_SECONDS) / 60
    active_upper = (elapsed_seconds + _DURATION_TOLERANCE_SECONDS) / 60

    by_start = {}
    for start, _, bpm in samples:
        by_start.setdefault(start, []).append(bpm)
    observed_n = len(by_start)
    weights = [0.0] * observed_n
    covered = timedelta()
    for index, (start, end) in enumerate(pairwise(by_start)):
        gap = end - start
        if gap <= _MAX_GAP:
            covered += gap
            half_seconds = gap.total_seconds() / 2
            weights[index] += half_seconds
            weights[index + 1] += half_seconds
    coverage = covered / elapsed if elapsed_seconds > 0 else None

    zone_minutes = high_intensity_minutes = load = None
    if (
        coverage is None or active_minutes is None or not 0 < active_minutes <= _MAX_WORKOUT_MINUTES
        or active_minutes > active_upper
    ):
        reason = "invalid_duration"
    elif resting_hr is None:
        reason = "invalid_hr_reference"
    else:
        reason = _heart_rate_reason(session, samples, max_hr)
        if reason is None and observed_n < _MIN_OBSERVED_N:
            reason = "insufficient_observations"
        if reason is None and coverage < _MIN_COVERAGE:
            reason = "insufficient_coverage"
    if reason is None:
        resting = Fraction(str(resting_hr))
        reserve = Fraction(str(max_hr)) - resting
        zone_seconds = [0.0] * len(_ZONE_BOUNDARIES)
        weighted_load = []
        for bpms, seconds in zip(by_start.values(), weights):
            # Preserve decimal BPM values through the median and zone comparison.
            median_bpm = median(Fraction(str(bpm)) for bpm in bpms)
            hrr_fraction = max(0, (median_bpm - resting) / reserve)
            zone_index = bisect_right(_ZONE_BOUNDARIES, hrr_fraction) - 1
            zone_seconds[zone_index] += seconds
            fraction = float(hrr_fraction)
            rate = fraction
            if curve is not None:
                a, b = curve
                rate *= a * exp(b * fraction)
            weighted_load.append(seconds * rate)
        zone_minutes = [seconds / 60 for seconds in zone_seconds]
        high_intensity_minutes = fsum(zone_seconds[_HIGH_INTENSITY_MIN_ZONE_INDEX:]) / 60
        load = fsum(weighted_load) / 60

    return {
        "activity_type": session.get("activity_type"),
        "observed_n": observed_n,
        "elapsed_minutes": elapsed_seconds / 60 if coverage is not None else None,
        "covered_minutes": covered.total_seconds() / 60,
        "coverage": coverage,
        "zone_minutes": zone_minutes,
        "high_intensity_minutes": high_intensity_minutes,
        "load": load,
        "reason": reason,
        "elapsed_differs_from_active": (
            active_minutes is not None and not active_lower <= active_minutes <= active_upper
        ),
    }


def _heart_rate_reason(session, samples, max_hr):
    observed_peak = 0.0
    for _, _, raw_bpm in samples:
        bpm = _finite_number(raw_bpm)
        if bpm is None or not 0 < bpm <= _MAX_HEART_RATE_BPM:
            return "invalid_sample_hr"
        observed_peak = max(observed_peak, bpm)
    if observed_peak > max_hr:
        return "sample_hr_above_max"

    raw_mean = session.get("mean_heart_rate_bpm")
    mean = _finite_number(raw_mean)
    if raw_mean is not None:
        if mean is None or not 0 < mean <= _MAX_HEART_RATE_BPM:
            return "invalid_mean_hr"
        if mean > max_hr:
            return "mean_hr_above_max"

    raw_peak = session.get("peak_heart_rate_bpm")
    if raw_peak is not None:
        peak = _finite_number(raw_peak)
        if peak is None or not 0 < peak <= max_hr or peak < max(observed_peak, mean or 0.0):
            return "invalid_peak_hr"
    return None
