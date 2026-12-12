"""Descriptive baseline coverage and response evidence."""

from math import isfinite
from statistics import median

from .normalize import _SERIES


PRIOR_DAYS = 28
MIN_PRIOR = 14
RECOVERY_SIGNALS = ("heart_rate_variability", "resting_heart_rate")
_STRAIN_METRICS = ("exercise_minutes", "active_energy")
_VITALS = ("respiratory_rate", "wrist_temperature")
_KIND_METRICS = {
    "sleep": ("sleep",),
    "recovery": RECOVERY_SIGNALS,
    "strain": _STRAIN_METRICS,
    "workouts": ("workouts",),
    "vitals": _VITALS,
    "heart_rate_dip": ("sleep", "heart_rate"),
    "overnight": ("sleep", "heart_rate", "heart_rate_variability"),
    "patterns": ("sleep", "exercise_minutes"),
    "balance": (*RECOVERY_SIGNALS, "exercise_minutes"),
}
_SCORE_HISTORY_BASES = {
    "sleep": ("duration_only", "duration_efficiency"),
    "recovery": ("hrv_only", "rhr_only", "both"),
    "strain": _STRAIN_METRICS,
}
_BALANCE_BASES = ("hrv_and_rhr", "hrv_only", "rhr_only")


def baseline_evidence(prior, unit):
    """Summarize an oldest-first 28-day window with None for missing days."""
    split = PRIOR_DAYS // 2
    older = [value for value in prior[:split] if value is not None]
    newer = [value for value in prior[split:] if value is not None]
    sparse = [
        name for name, half in (("older", older), ("newer", newer))
        if len(half) < MIN_PRIOR // 2
    ]
    gap = longest_gap = 0
    for value in prior:
        gap = gap + 1 if value is None else 0
        longest_gap = max(longest_gap, gap)
    return {
        "unit": unit,
        "older_n": len(older),
        "newer_n": len(newer),
        "median_delta": median(newer) - median(older) if not sparse else None,
        "sparse_halves": sparse,
        "longest_missing_gap_days": longest_gap,
    }


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _strings(value):
    if isinstance(value, (list, tuple, set, frozenset)):
        return {item for item in value if isinstance(item, str)}
    return set()


def _numeric(value):
    return type(value) is int or (type(value) is float and isfinite(value))


def recovery_limitations(components):
    """Describe eligible heart scores and sleep context before output rounding."""
    limitations = []
    hrv, rhr = (_mapping(components.get(metric)).get("score") for metric in RECOVERY_SIGNALS)
    if _numeric(hrv) and _numeric(rhr) and (hrv < 50 < rhr or rhr < 50 < hrv):
        limitations.append("opposing_signals")
    sleep = _mapping(components.get("sleep"))
    hours = sleep.get("value")
    target = _mapping(sleep.get("scoring_target")).get("value")
    if _numeric(hours) and _numeric(target) and hours < target:
        limitations.append("sleep_below_target")
    return limitations


def _daily_evidence(kind, data, metrics, limitations):
    available = _numeric(data.get("score"))
    components = _mapping(data.get("components"))
    quality = _mapping(data.get("quality"))
    baselines = _mapping(quality.get("baseline_evidence"))
    if metrics.intersection(_strings(quality.get("missing"))):
        limitations.add("unavailable_data")
    if metrics.intersection(_strings(quality.get("insufficient_history"))):
        limitations.add("thin_coverage")
    for metric in metrics:
        n = _mapping(components.get(metric)).get("prior_n")
        if type(n) is int and 0 <= n < MIN_PRIOR:
            limitations.add("thin_coverage")
        if _strings(_mapping(baselines.get(metric)).get("sparse_halves")) & {"older", "newer"}:
            limitations.add("unstable_split_coverage")
    if kind == "recovery":
        signals = quality.get("eligible_signals")
        if type(signals) is int and signals == 1:
            limitations.add("single_signal")
        recovery_context = quality.get("limitations")
        if recovery_context is None:
            recovery_context = recovery_limitations(components)
        limitations.update(_strings(recovery_context) & {"opposing_signals", "sleep_below_target"})

    basis = []
    if available:
        candidates = ("sleep", "efficiency") if kind == "sleep" else _KIND_METRICS[kind]
        for metric in candidates:
            weight = _mapping(components.get(metric)).get("weight")
            if _numeric(weight) and weight > 0:
                basis.append(metric)
        if kind == "strain" and data.get("metric") in _STRAIN_METRICS:
            basis = [data["metric"]]
    if kind == "strain" and "cardio_load" in data:
        load = _mapping(data["cardio_load"])
        load_available = _numeric(load.get("total"))
        if "intervals" in load:
            if _numeric(_mapping(load["intervals"]).get("total")):
                load_available = True
            else:
                limitations.add("workout_intervals_unavailable")
        if available and not load_available:
            limitations.add("cardio_load_unavailable")
        elif load_available and not available:
            limitations.add("volume_score_unavailable")
            available = True
    return available, basis


def _summary_evidence(kind, data, limitations):
    if kind == "workouts":
        if data.get("truncated") is True:
            limitations.add("truncated_data")
        count, items = data.get("count"), data.get("items")
        return (type(count) is int and count >= 0) or (
            isinstance(items, list) and any(_mapping(item) for item in items)
        )
    if kind == "heart_rate_dip":
        if data.get("reason") == "insufficient_hourly_coverage":
            limitations.add("thin_coverage")
        return _numeric(data.get("value"))
    if kind in ("vitals", "overnight"):
        keys = _VITALS if kind == "vitals" else ("heart_rate", "hrv_sdnn")
        observations = [_mapping(data.get(key)) for key in keys]
        minimum = data.get("minimum_n", MIN_PRIOR)
        for item in observations:
            n = item.get("prior_n")
            if type(n) is int and type(minimum) is int and 0 <= n < minimum:
                limitations.add("thin_coverage")
            if "value" in item and not _numeric(item["value"]):
                limitations.add("unavailable_data")
                if "observed_hours" in item or item.get("method") in ("hourly_median", "sample_median"):
                    limitations.add("thin_coverage")
        if kind == "overnight" and observations[1].get("reason") == "clustered_readings":
            limitations.add("clustered_readings")
        return any(_numeric(item.get("value")) for item in observations)
    if kind == "changes":
        reason = data.get("reason")
        if reason == "insufficient_coverage":
            limitations.add("thin_coverage")
        elif reason == "zero_iqr":
            limitations.add("zero_iqr")
        return _numeric(data.get("delta")) or any(
            _numeric(_mapping(data.get(key)).get("median"))
            for key in ("baseline", "previous_week", "recent_week")
        )
    if kind in ("trend", "score_history"):
        summaries = ((data, "median"), (_mapping(data.get("comparison")), "delta"))
    elif kind == "patterns":
        summaries = tuple(
            (_mapping(data.get(key)), value)
            for key, value in (("sleep_variability", "median"), ("weekend_vs_weekday", "delta"),
                               ("exercise_next_sleep", "rho"))
        )
    else:
        return False
    for summary, _ in summaries:
        quality = summary.get("quality")
        if quality in ("sparse", "insufficient_coverage", "insufficient_pairs"):
            limitations.add("thin_coverage")
        elif quality in ("missing", "constant_values"):
            limitations.add("unavailable_data")
    return any(_numeric(summary.get(key)) for summary, key in summaries)


def _balance_evidence(data, limitations):
    available = False
    for key in ("exposure", "recovery"):
        coverage = _mapping(_mapping(data.get(key)).get("coverage"))
        n, expected = coverage.get("n"), coverage.get("expected")
        if type(n) is int:
            available |= n > 0
            if type(expected) is int and 0 <= 2 * n < expected:
                limitations.add("thin_coverage")
    association = _mapping(_mapping(data.get("association")).get("by_basis"))
    pairs = [_mapping(association.get(basis)) for basis in _BALANCE_BASES]
    if not any(pair.get("quality") == "ok" and _numeric(pair.get("rho")) for pair in pairs):
        if any(pair.get("quality") == "insufficient_pairs" for pair in pairs):
            limitations.add("thin_coverage")
        else:
            limitations.add("unavailable_data")

    counts = _mapping(_mapping(data.get("coverage")).get("basis_counts"))
    basis = [name for name in _BALANCE_BASES if type(counts.get(name)) is int and counts[name] > 0]
    return available, basis


def _flag_limitations(envelope, metrics, granted):
    flags = _strings(envelope.get("quality_flags"))
    limitations = flags & {"stale_sync", "observation_time_unknown"}
    partial_day = _mapping(envelope.get("range")).get("partial") is True
    if partial_day or flags & {"incomplete_day", "partial_day_bucket"}:
        limitations.add("partial_day")
    if "overnight_history_unavailable" in flags and envelope.get("kind") == "overnight":
        limitations.add("thin_coverage")
    if "workouts" in metrics and flags & {"workouts_truncated", "workouts_maybe_truncated"}:
        limitations.add("truncated_data")
    if "workouts" in metrics and "workouts_unavailable" in flags:
        limitations.add("unavailable_data")

    invalid = flags & {"invalid_time_zone", "time_zone_mismatch", "invalid_summary_end"}
    if "sleep" in metrics:
        invalid |= {flag for flag in flags if flag.startswith(("invalid_sleep_", "duplicate_sleep_"))}
    if "workouts" in metrics:
        invalid |= {flag for flag in flags if flag.startswith(("invalid_workout", "duplicate_workout"))}
    if "sleep" in metrics or metrics.intersection(_SERIES):
        invalid |= flags & {"invalid_metrics"}
    if metrics.intersection(_SERIES):
        invalid |= flags & {
            "invalid_buckets", "invalid_bucket_bounds", "duplicate_bucket_date", "unsupported_interval",
        }
        # Metric flags are shared across the query and may belong to an unused input.
        if not (granted - metrics).intersection(_SERIES):
            invalid |= flags & {"invalid_metric_unit", "invalid_metric_value", "invalid_series_length"}
    if invalid:
        limitations.add("invalid_data")
    return limitations


def attach_quality(envelope):
    """Set evidence availability, objective limitations and any known score basis.

    A usable result with known limitations has partial evidence. The labels
    describe the inputs and coverage, without estimating score accuracy.
    """
    if envelope.get("status", "ok") != "ok":
        return
    data = _mapping(envelope.get("data"))
    kind = envelope.get("kind")
    kind = kind if isinstance(kind, str) else None
    metric = data.get("metric")
    metric = metric if isinstance(metric, str) else None
    granted = _strings(_mapping(envelope.get("provenance")).get("metrics"))
    missing = _strings(envelope.get("missing_categories"))
    metrics = set(_KIND_METRICS.get(kind, ()))
    basis = []
    if kind in ("trend", "changes"):
        metrics = {metric} if metric else (granted | missing)
    elif kind == "score_history":
        counts = _mapping(data.get("basis_counts"))
        basis = [
            item for item in _SCORE_HISTORY_BASES.get(metric, ())
            if type(counts.get(item)) is int and counts[item] > 0
        ]
        metrics = set(basis if metric == "strain" and basis else _KIND_METRICS.get(metric, ()))
    elif kind == "strain" and metric in _STRAIN_METRICS and _numeric(data.get("score")):
        metrics = {metric}
    elif kind == "balance" and _mapping(data.get("exposure")).get("metric") == "recorded_workout_load":
        metrics = {*RECOVERY_SIGNALS, "workouts"}

    limitations = _flag_limitations(envelope, metrics, granted)
    if metrics & missing:
        limitations.add("missing_grants")
    if kind in ("sleep", "recovery", "strain"):
        available, basis = _daily_evidence(kind, data, metrics, limitations)
    elif kind == "balance":
        available, basis = _balance_evidence(data, limitations)
    else:
        available = _summary_evidence(kind, data, limitations)
    if kind == "score_history":
        if data.get("mixed_bases") is True:
            limitations.add("mixed_score_bases")
        if metric == "sleep":
            fallback_n = data.get("fallback_target_n")
            incomplete_n = data.get("incomplete_debt_n")
            if type(fallback_n) is int and fallback_n > 0:
                limitations.add("fallback_sleep_target")
            if type(incomplete_n) is int and incomplete_n > 0:
                limitations.add("incomplete_debt_window")
    if kind in ("balance", "score_history") and {"hrv_only", "rhr_only"}.intersection(basis):
        limitations.add("single_signal")
    if not available:
        limitations.add("unavailable_data")
        availability = "unavailable"
    else:
        availability = "partial" if limitations else "available"

    evidence = {"availability": availability, "limitations": sorted(limitations)}
    if available and basis:
        evidence["score_basis"] = basis
    envelope["evidence"] = evidence
