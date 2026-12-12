"""Normalize shared health summaries."""

from collections import Counter
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from math import isfinite
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


# Each entry specifies the wire unit, an upper bound, and whether zero is valid.
_SERIES = {
    "heart_rate_variability": ("ms", 1_000, False),
    "resting_heart_rate": ("bpm", 300, False),
    "exercise_minutes": ("min", 1_500, True),
    "active_energy": ("kcal", 30_000, True),
    "steps": ("steps", 250_000, True),
    "respiratory_rate": ("breaths/min", 100, False),
    "vo2_max": ("ml/kg/min", 150, False),
    "wrist_temperature": ("°C", 50, False),
}
_SLEEP_FIELDS = {
    "sleep": "asleep_hours",
    "in_bed": "in_bed_hours",
    "awake": "awake_hours",
}
_SLEEP_STAGE_FIELDS = {
    "deep": "deep_hours",
    "rem": "rem_hours",
    "core": "core_hours",
    "unspecified": "unspecified_hours",
}
_SLEEP_ROUNDING_HOURS = 0.05
_SLEEP_FLOAT_TOLERANCE = 1e-12
_SLEEP_STAGE_TOTAL_TOLERANCE = _SLEEP_ROUNDING_HOURS + _SLEEP_FLOAT_TOLERANCE
_ACTIVITIES = frozenset({
    "badminton", "basketball", "boxing", "climbing", "cooldown", "core_training",
    "cross_training", "cycling", "dance", "elliptical", "flexibility",
    "functional_strength_training", "golf", "high_intensity_interval_training", "hiking",
    "jump_rope", "martial_arts", "mind_and_body", "mixed_cardio", "other", "paddling",
    "pilates", "rowing", "running", "skiing", "snowboarding", "soccer", "stair_climbing",
    "strength_training", "surfing", "swimming", "tennis", "traditional_strength_training",
    "walking", "wheelchair", "yoga",
})
_WORKOUT_LIMIT = 60
_MAX_WORKOUT_MINUTES = 10_080

Rows = dict[date, dict[str, float]]


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or value[10:11] != "T":
        return None
    try:
        timestamp = datetime.fromisoformat(value)
        return timestamp.astimezone(timezone.utc) if timestamp.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _clock_minutes(local: datetime) -> float:
    return local.hour * 60 + local.minute + (local.second + local.microsecond / 1e6) / 60


def _summary_zone(
    name: object, zone: tzinfo | None, first: date, day: date, flags: set[str],
) -> tzinfo | None:
    if name is None:
        return zone
    if not isinstance(name, str):
        flags.add("invalid_time_zone")
        return zone
    try:
        device_zone = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        flags.add("invalid_time_zone")
        return zone
    configured_name = getattr(zone, "key", None)
    if configured_name is not None:
        mismatch = configured_name != name
    else:
        mismatch = False
        for sample_day in (first, day):
            local_noon = datetime.combine(sample_day, time(12))
            reference = local_noon.replace(tzinfo=zone) if zone is not None else local_noon.astimezone()
            if reference.utcoffset() != local_noon.replace(tzinfo=device_zone).utcoffset():
                mismatch = True
    if mismatch:
        flags.add("time_zone_mismatch")
    return device_zone


def _number(
    value: object,
    flags: set[str],
    flag: str,
    *,
    minimum: float = 0.0,
    maximum: float,
    allow_zero: bool = True,
) -> float | None:
    if value is None:
        return None
    if type(value) in (int, float):
        try:
            number = float(value)
        except OverflowError:
            flags.add(flag)
            return None
        if isfinite(number) and minimum <= number <= maximum and (allow_zero or number > 0):
            return number
    flags.add(flag)
    return None


def _bucket_dates(
    payload: dict, cutoff: datetime | None, day: date, zone: tzinfo | None, flags: set[str],
) -> list[date | None] | None:
    if payload.get("interval", "day") != "day":
        flags.add("unsupported_interval")
        return None
    buckets = payload.get("buckets")
    if not isinstance(buckets, list):
        flags.add("invalid_buckets")
        return None

    dates = []
    partial_index = None
    for index, bucket in enumerate(buckets):
        start = _timestamp(bucket.get("start")) if isinstance(bucket, dict) else None
        end = _timestamp(bucket.get("end")) if isinstance(bucket, dict) else None
        if start is None or end is None or end <= start or (cutoff is not None and end > cutoff):
            flags.add("invalid_bucket_bounds")
            dates.append(None)
            continue
        local_start = start.astimezone(zone)
        local_end = end.astimezone(zone)
        start_date = local_start.date()
        if local_start.time() != time.min:
            flags.add("invalid_bucket_bounds")
            dates.append(None)
        elif local_end.time() == time.min and (local_end.date() - start_date).days == 1:
            dates.append(start_date)
        elif index == len(buckets) - 1 and start_date == local_end.date() == day and end == cutoff:
            dates.append(start_date)
            partial_index = index
        else:
            flags.add("unsupported_interval")
            dates.append(None)

    counts = Counter(bucket_date for bucket_date in dates if bucket_date is not None)
    if any(count > 1 for count in counts.values()):
        flags.add("duplicate_bucket_date")
        dates = [bucket_date if counts[bucket_date] == 1 else None for bucket_date in dates]
    if partial_index is not None and dates[partial_index] is not None:
        flags.add("partial_day_bucket")
    return dates


def _normalize_series(
    payload: dict, cutoff: datetime | None, categories: dict, metrics: list[str], first: date, day: date,
    zone: tzinfo | None, rows: Rows, flags: set[str],
) -> None:
    requested = [name for name in _SERIES if name in metrics and categories.get(name) is not None]
    if not requested:
        return
    dates = _bucket_dates(payload, cutoff, day, zone, flags)
    if dates is None:
        return
    for name in requested:
        unit, maximum, allow_zero = _SERIES[name]
        category = categories[name]
        if not isinstance(category, dict) or category.get("unit") != unit:
            flags.add("invalid_metric_unit")
            continue
        series = category.get("series")
        if not isinstance(series, list) or len(series) != len(dates):
            flags.add("invalid_series_length")
            continue
        for bucket_date, value in zip(dates, series):
            if bucket_date is None or not first <= bucket_date <= day:
                continue
            number = _number(value, flags, "invalid_metric_value", maximum=maximum, allow_zero=allow_zero)
            if number is not None:
                rows.setdefault(bucket_date, {})[name] = number


def _sleep_stages(night: dict, asleep: float | None, has_stages: object, flags: set[str]) -> dict[str, float]:
    if has_stages is False:
        flags.add("sleep_stages_unavailable")
        return {}

    durations = {}
    for name, field in _SLEEP_STAGE_FIELDS.items():
        value = night.get(field)
        hours = _number(value, flags, "invalid_sleep_value", maximum=24)
        if hours is not None:
            durations[name] = hours
        elif value is not None:
            flags.add("sleep_stages_inconsistent")
            return {}

    unspecified = durations.pop("unspecified", 0.0)
    staged = sum(durations.values())
    combined = staged + unspecified
    if combined > 24 + _SLEEP_FLOAT_TOLERANCE or (
        asleep is not None and combined - asleep > _SLEEP_STAGE_TOTAL_TOLERANCE
    ):
        flags.add("sleep_stages_inconsistent")
        return {}
    if not staged or (asleep is not None and unspecified >= asleep):
        flags.add("sleep_stages_unavailable")
        return {}
    if (
        len(durations) < 3 or unspecified > 0 or asleep is None
        or asleep - staged > _SLEEP_STAGE_TOTAL_TOLERANCE
    ):
        flags.add("sleep_stages_partial")
        durations["unspecified"] = unspecified
        return {name: hours for name, hours in durations.items() if hours > 0}
    return durations


def _normalize_sleep(
    sleep: object, cutoff: datetime | None, first: date, day: date,
    zone: tzinfo | None, rows: Rows, flags: set[str],
) -> None:
    if sleep is None:
        return
    if not isinstance(sleep, dict):
        flags.add("invalid_sleep_nights")
        return
    nights = sleep.get("nights")
    if nights is None:
        return
    if not isinstance(nights, list):
        flags.add("invalid_sleep_nights")
        return

    dated_nights = []
    for night in nights:
        end = _timestamp(night.get("end")) if isinstance(night, dict) else None
        if end is None:
            flags.add("invalid_sleep_date")
            continue
        if cutoff is not None and end > cutoff:
            flags.add("invalid_sleep_bounds")
            continue
        wake_date = end.astimezone(zone).date()
        if not first <= wake_date <= day:
            continue

        start = None
        if "start" in night:
            start = _timestamp(night["start"])
            if start is None or not timedelta(0) < end - start <= timedelta(hours=24):
                flags.add("invalid_sleep_bounds")
                continue
            elapsed_hours = (end - start).total_seconds() / 3600
            asleep = night.get("asleep_hours")
            maximum_hours = elapsed_hours + _SLEEP_ROUNDING_HOURS + _SLEEP_FLOAT_TOLERANCE
            if type(asleep) in (int, float) and asleep > maximum_hours:
                flags.add("invalid_sleep_bounds")
                continue
        dated_nights.append((wake_date, start, end, night))

    counts = Counter(night_date for night_date, _, _, _ in dated_nights)
    for night_date, start, end, night in dated_nights:
        if counts[night_date] != 1:
            flags.add("duplicate_sleep_date")
            continue
        values = {}
        for name, field in _SLEEP_FIELDS.items():
            hours = _number(night.get(field), flags, "invalid_sleep_value", maximum=24)
            if hours is not None:
                values[name] = hours
        values.update(_sleep_stages(night, values.get("sleep"), sleep.get("has_stages"), flags))
        if start is not None:
            awake = values.get("awake")
            elapsed_hours = (end - start).total_seconds() / 3600
            maximum_hours = elapsed_hours + _SLEEP_ROUNDING_HOURS + _SLEEP_FLOAT_TOLERANCE
            if awake is not None and values.get("sleep", 0.0) + awake > maximum_hours:
                del values["awake"]
                flags.add("invalid_sleep_value")
            for key, timestamp in (("night_start_min", start), ("night_end_min", end)):
                values[key] = _clock_minutes(timestamp.astimezone(zone))
        if values:
            rows.setdefault(night_date, {}).update(values)


def _workout_heart_rate(workout: dict, flags: set[str]) -> tuple[float | None, float | None]:
    statistics = workout.get("statistics")
    if not isinstance(statistics, dict) or statistics.get("heart_rate_bpm") is None:
        return None, None
    heart_rate = statistics["heart_rate_bpm"]
    if not isinstance(heart_rate, dict):
        flags.add("invalid_workout_heart_rate")
        return None, None
    mean = _number(heart_rate.get("average"), flags, "invalid_workout_heart_rate", maximum=300, allow_zero=False)
    peak = _number(heart_rate.get("maximum"), flags, "invalid_workout_heart_rate", maximum=300, allow_zero=False)
    if mean is not None and peak is not None and mean > peak:
        flags.add("invalid_workout_heart_rate")
        return None, None
    return mean, peak


def _activity_code(activity: str) -> str:
    return activity.strip().lower().replace(" ", "_")


def _workout_item(workout: dict, flags: set[str]) -> dict[str, float | str | None]:
    activity = workout.get("activity_type")
    if isinstance(activity, str):
        activity = _activity_code(activity)
    if not isinstance(activity, str) or activity not in _ACTIVITIES:
        if activity is not None:
            flags.add("unknown_workout_activity")
        activity = None

    minutes = _number(
        workout.get("duration_minutes"), flags, "invalid_workout_duration", maximum=_MAX_WORKOUT_MINUTES,
    )
    mean, peak = _workout_heart_rate(workout, flags)
    score = _number(workout.get("effort_score"), flags, "invalid_workout_effort", minimum=1, maximum=10)
    source = "reported" if score is not None else None
    if score is None:
        score = _number(
            workout.get("estimated_effort_score"), flags, "invalid_workout_effort", minimum=1, maximum=10,
        )
        if score is not None:
            source = "estimated"
    return {
        "activity_type": activity,
        "duration_minutes": minutes,
        "mean_heart_rate_bpm": mean,
        "peak_heart_rate_bpm": peak,
        "effort_score": score,
        "effort_au": score * minutes if score is not None and minutes is not None else None,
        "effort_source": source,
    }


def _normalize_workouts(
    raw: object, total: object, cutoff: datetime | None, day: date, zone: tzinfo | None,
) -> dict:
    flags: set[str] = set()
    count = truncated = None
    items = []
    if isinstance(raw, list):
        if total is not None and (type(total) is not int or total < len(raw)):
            flags.add("invalid_workouts_count")
            total = None
        if len(raw) > _WORKOUT_LIMIT or (total is not None and total > len(raw)):
            truncated = True
            flags.add("workouts_truncated")
        elif len(raw) == _WORKOUT_LIMIT:
            flags.add("workouts_maybe_truncated")
        else:
            truncated = False

        for workout in raw[:_WORKOUT_LIMIT]:
            timestamp = _timestamp(workout.get("start")) if isinstance(workout, dict) else None
            if timestamp is None:
                flags.add("invalid_workout_date")
            elif cutoff is not None and timestamp >= cutoff:
                flags.add("invalid_workout_bounds")
            elif timestamp.astimezone(zone).date() == day:
                items.append(_workout_item(workout, flags))
        if "invalid_workout_date" not in flags:
            count = len(items)
    elif raw is not None:
        flags.add("invalid_workouts")

    return {"count": count, "truncated": truncated, "items": items, "flags": sorted(flags)}


def _workout_end(entry, workout, start, flags):
    if "end" in entry:
        return _timestamp(entry["end"])
    minutes = _number(
        workout.get("duration_minutes"), flags, "invalid_workout_duration",
        maximum=_MAX_WORKOUT_MINUTES, allow_zero=False,
    )
    if minutes is None:
        return None
    try:
        return start + timedelta(minutes=minutes)
    except OverflowError:
        return None


def _cardio_workout_item(workout: dict, elapsed: timedelta, flags: set[str]) -> dict[str, float | str | None]:
    item = _workout_item(workout, flags)
    minutes = item["duration_minutes"]
    # Allow nearest-minute rounding and shorter active time when the workout was paused.
    if minutes is not None and minutes > (elapsed.total_seconds() + 30) / 60:
        flags.add("invalid_workout_duration")
        item["duration_minutes"] = None
        item["effort_au"] = None

    if item["mean_heart_rate_bpm"] is not None and item["peak_heart_rate_bpm"] is None:
        supplied_peak = workout["statistics"]["heart_rate_bpm"].get("maximum")
        if supplied_peak is not None:
            # The scorer treats a nonnumeric peak as invalid and None as optional.
            item["peak_heart_rate_bpm"] = "invalid"
    return item


def _normalize_sessions(
    raw, first, day, zone, cutoff, flags, *, total=None, limit=_WORKOUT_LIMIT,
    truncated=False, maybe_truncated=True, adapt=None, session_window=None, preserve_bounds_for=None,
):
    """Collect summary inputs and optionally keep UTC bounds and sources for one date."""
    complete = truncated is False
    if truncated is True:
        flags.add("workouts_truncated")
    elif not complete:
        flags.add("invalid_workouts_truncation")
    if not isinstance(raw, list):
        flags.add("workouts_unavailable" if raw is None else "invalid_workouts")
        return None, False

    if total is not None and (type(total) is not int or total < len(raw)):
        flags.add("invalid_workouts_count")
        total = None
        complete = False
    if len(raw) > limit or (total is not None and total > len(raw)):
        flags.add("workouts_truncated")
        complete = False
    elif len(raw) == limit and maybe_truncated and truncated is not True:
        flags.add("workouts_maybe_truncated")
        complete = False

    session_first, session_last = session_window or (first, day)
    intervals = []
    for entry in raw[:limit]:
        start = _timestamp(entry.get("start")) if isinstance(entry, dict) else None
        try:
            local_day = start.astimezone(zone).date() if start is not None else None
        except (OverflowError, OSError):
            local_day = None
        if local_day is None:
            flags.add("invalid_workout_date")
            complete = False
            continue
        if not first <= local_day <= day:
            flags.add("invalid_workout_bounds")
            complete = False
            continue
        if not session_first <= local_day <= session_last:
            continue
        workout = adapt(entry) if adapt is not None else entry
        end = _workout_end(entry, workout, start, flags)
        if end is None or end <= start or end > cutoff:
            flags.add("invalid_workout_bounds")
            complete = False
            continue
        explicit_bounds = local_day == preserve_bounds_for and "end" in entry
        source = entry.get("source") if explicit_bounds else None
        intervals.append((start, end, local_day, workout, explicit_bounds, source))

    sessions, latest_end = {}, None
    bounded = []
    intervals.sort(key=lambda interval: interval[:2])
    for index, (start, end, local_day, workout, explicit_bounds, source) in enumerate(intervals):
        following = intervals[index + 1] if index + 1 < len(intervals) else None
        if following is not None and (start, end) == following[:2]:
            flags.add("duplicate_workout_interval")
        # Compare both directions so every item in an overlapping group is excluded.
        overlaps_before = latest_end is not None and start < latest_end
        overlaps_after = following is not None and following[0] < end
        latest_end = end if latest_end is None else max(latest_end, end)
        if overlaps_before or overlaps_after:
            flags.add("overlapping_workouts")
            complete = False
        else:
            elapsed = end - start
            item_flags = set()
            item = _cardio_workout_item(workout, elapsed, item_flags)
            flags.update(item_flags)
            sessions.setdefault(local_day, []).append(item)
            if explicit_bounds and elapsed <= timedelta(days=1) and item["duration_minutes"]:
                bounded.append((item, start, end, "invalid_workout_heart_rate" in item_flags, source))
    if complete:
        for item, start, end, invalid_heart_rate, source in bounded:
            item.update(start=start, end=end)
            if invalid_heart_rate:
                item["_invalid_workout_heart_rate"] = True
            if isinstance(source, str) and source.strip():
                item["_workout_source"] = source
    return sessions, complete


def normalize(
    payload: dict, metrics: list[str], first: date, day: date, zone: tzinfo | None,
) -> tuple[Rows, dict, list[str]]:
    """Return requested daily rows, same-day workouts, and static quality flags.

    The device calendar takes precedence over the configured local calendar.
    Bucket and night ends may equal the summary cutoff. Workout starts must
    precede it. A sleep night's date comes from its end.
    Workout dates come from starts. Duration is supplied in minutes, and the
    device's effort_score and estimated_effort_score are separate inputs.
    Workout count is the number of dated, returned items for day, when known.
    """
    if first > day:
        raise ValueError("first must be on or before day")

    flags: set[str] = set()
    rows: Rows = {}
    workouts = {"count": None, "truncated": None, "items": [], "flags": []}
    cutoff = _timestamp(payload.get("end"))
    if cutoff is None and "end" in payload:
        return rows, workouts, ["invalid_summary_end"]

    zone = _summary_zone(payload.get("time_zone"), zone, first, day, flags)
    categories = payload.get("metrics")
    if not isinstance(categories, dict):
        if categories is not None:
            flags.add("invalid_metrics")
        categories = {}
    _normalize_series(payload, cutoff, categories, metrics, first, day, zone, rows, flags)
    if "sleep" in metrics:
        _normalize_sleep(categories.get("sleep", payload.get("sleep")), cutoff, first, day, zone, rows, flags)
    if "workouts" in metrics:
        workouts = _normalize_workouts(payload.get("workouts"), payload.get("workouts_count"), cutoff, day, zone)
        flags.update(workouts["flags"])
    return rows, workouts, sorted(flags)
