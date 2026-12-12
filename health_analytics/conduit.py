"""Analyze summaries from the explicitly selected Conduit source."""

import json
import re
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from fractions import Fraction
from math import isfinite
from statistics import median
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import samples
from .history import history
from .mobile import (
    BALANCE_DAYS, COMPLETE_DAY_KINDS, DAY, HOUR, HISTORY_KINDS, OBSERVATION_CLOCK_SKEW, AnalyticsError,
    _daily_analytics, _has_balance_access, _lookback, _midnight, _wanted_metrics, _with_sleep_goal,
)
from .normalize import (
    _SERIES, _SLEEP_FLOAT_TOLERANCE, _SLEEP_ROUNDING_HOURS, _activity_code, _clock_minutes,
    _normalize_sessions, _normalize_workouts, _number, _sleep_stages, _timestamp,
)
from .scores import MIN_PRIOR, PRIOR_DAYS


# Analytics metric: (Conduit category, action, field, wire unit)
_METRICS = {
    "sleep": ("sleep", "sleep", "sleep", "min"),
    "workouts": ("workouts", "workouts", "workout", None),
    "exercise_minutes": ("activity", "daily", "exercise_time", "min"),
    "active_energy": ("activity", "daily", "active_energy", "kcal"),
    "steps": ("activity", "daily", "steps", "count"),
    "heart_rate": ("heart", "hourly", "heart_rate", "count/min"),
    "heart_rate_variability": ("heart", "daily", "heart_rate_variability", "ms"),
    "resting_heart_rate": ("heart", "daily", "resting_heart_rate", "count/min"),
    "respiratory_rate": ("vitals", "daily", "respiratory_rate", "count/min"),
    "vo2_max": ("fitness", "daily", "vo2_max", "mL/(kg*min)"),
    "wrist_temperature": ("vitals", "daily", "wrist_temperature", "degC"),
}
_TOTALS = {"exercise_minutes", "active_energy", "steps"}
_WORKOUT_LIMIT = 200
_HRV = "heart_rate_variability"
_SAMPLE_LIMIT = 500
_ACTIVITY_ALIASES = {
    "strength_training": "traditional_strength_training",
    "hiit": "high_intensity_interval_training",
    "other_4": "badminton",  # Conduit falls back to the HealthKit enum value for badminton.
}


def _authorize(ctx, session_id):
    try:
        allowed = (
            isinstance(session_id, str) and bool(session_id.strip())
            and ctx.in_delegated_child(include_subprocesses=True) is False
            and ctx.fork_origin() == ""
        )
        enabled = allowed and ctx.has_plugin("conduit_push") is True
    except Exception:
        raise AnalyticsError("conduit_unavailable", "unavailable") from None
    if not allowed:
        raise AnalyticsError("conduit_session_required", "unavailable")
    if not enabled:
        raise AnalyticsError("conduit_unavailable", "unavailable")


def _check_profile(response):
    note = response.get("note")
    shared = isinstance(note, str) and re.search(r"\bthrough the\s+.+?\s+profile\b", note, re.I | re.S)
    if "owner" in response or shared:
        raise AnalyticsError("conduit_cross_profile", "unavailable")


def _dispatch(ctx, session_id, query):
    try:
        response = ctx.dispatch_tool("conduit_health", query, session_id=session_id)
        if isinstance(response, str):
            response = json.loads(response)
    except Exception:
        raise AnalyticsError("conduit_error", "unavailable") from None
    if not isinstance(response, dict):
        raise AnalyticsError("invalid_response")
    _check_profile(response)
    if response.get("ok") is not True:
        code = "no_health_access" if response.get("error") == "nothing_shared" else "conduit_error"
        raise AnalyticsError(code, "unavailable")
    return response


def _sync(value):
    return _timestamp(value.partition(" ")[0]) if isinstance(value, str) else None


def _select(overview, selected, wanted, *, required=(), require_balance=False, missing_categories=None):
    devices = overview.get("devices")
    if not isinstance(devices, list):
        raise AnalyticsError("invalid_response")
    candidates, seen = [], set()
    for device in devices:
        device_id = device.get("id") if isinstance(device, dict) else None
        if not isinstance(device_id, str) or not device_id.strip() or device_id in seen:
            raise AnalyticsError("invalid_response")
        seen.add(device_id)
        if selected is not None and selected != device_id:
            continue
        categories = device.get("categories_shared")
        if not isinstance(categories, list) or not all(isinstance(category, str) for category in categories):
            raise AnalyticsError("invalid_response")
        metrics = [metric for metric in wanted if _METRICS[metric][0] in categories]
        candidates.append((device, metrics))
    choices = [
        (device, metrics) for device, metrics in candidates
        if metrics and all(metric in metrics for metric in required)
        and (not require_balance or _has_balance_access(metrics, wanted))
    ]
    if not choices:
        if missing_categories is not None and len(candidates) == 1:
            device, metrics = candidates[0]
            if metrics:
                _check_profile(device)
                missing_categories[:] = [metric for metric in wanted if metric not in metrics]
        raise AnalyticsError("no_health_access", "unavailable")
    if len(choices) > 1:
        raise AnalyticsError("ambiguous_device", "unavailable")
    device, metrics = choices[0]
    _check_profile(device)
    return device, metrics


def _read(ctx, session_id, action, device, synced, dates, **options):
    query = {"action": action, "device": device["id"], **dates, **options}
    response = _dispatch(ctx, session_id, query)
    if (
        response.get("device") != device["name"] or response.get("device_id", device["id"]) != device["id"]
        or _sync(response.get("last_sync")) != synced
        or any(response.get(key) != value for key, value in dates.items())
    ):
        raise AnalyticsError("request_mismatch", "unavailable")
    return response


def _scoped_dates(response, field, key, dates):
    entries = response.get(field)
    if not isinstance(entries, list):
        raise AnalyticsError("invalid_response")
    dated = []
    for entry in entries:
        value = entry.get(key) if isinstance(entry, dict) else None
        try:
            day = date.fromisoformat(value)
            if day.isoformat() != value:
                raise ValueError
        except (ValueError, TypeError):
            raise AnalyticsError("invalid_response") from None
        if not dates["from"] <= value <= dates["to"]:
            raise AnalyticsError("request_mismatch", "unavailable")
        dated.append((day, entry))
    return dated


def _dated_rows(response, field, key, dates, flags):
    dated = _scoped_dates(response, field, key, dates)
    counts = Counter(day for day, _ in dated)
    if any(count > 1 for count in counts.values()):
        flags.add("duplicate_sleep_date" if field == "nights" else "duplicate_bucket_date")
    return ((day, entry) for day, entry in dated if counts[day] == 1)


def _daily_rows(response, dates, metrics, rows, flags):
    units = response.get("units")
    if not isinstance(units, dict):
        raise AnalyticsError("invalid_response")
    valid = {}
    for metric in metrics:
        _, _, field, unit = _METRICS[metric]
        if units.get(field) == unit:
            valid[metric] = field
        else:
            flags.add("invalid_metric_unit")
    for day, entry in _dated_rows(response, "days", "date", dates, flags):
        for metric, field in valid.items():
            value = entry.get(field)
            if value is not None and metric not in _TOTALS:
                if not isinstance(value, dict) or value.get("avg") is None:
                    flags.add("invalid_metric_value")
                    continue
                value = value["avg"]
            _, maximum, allow_zero = _SERIES[metric]
            number = _number(value, flags, "invalid_metric_value", maximum=maximum, allow_zero=allow_zero)
            if number is not None:
                rows.setdefault(day, {})[metric] = number


def _sleep_clocks(entry, day, zone, cutoff, asleep):
    start = _timestamp(entry.get("bedtime"))
    end = _timestamp(entry.get("wake_time"))
    if start is None or end is None or end > cutoff or asleep is None or asleep <= 0:
        return None
    elapsed = end - start
    if (
        not timedelta(0) < elapsed <= timedelta(hours=24)
        or asleep > elapsed.total_seconds() / 3600 + _SLEEP_ROUNDING_HOURS + _SLEEP_FLOAT_TOLERANCE
    ):
        return None
    try:
        local_start, local_end = start.astimezone(zone), end.astimezone(zone)
    except (ValueError, OverflowError):
        return None
    if local_end.date() != day:
        return None
    return {"night_start_min": _clock_minutes(local_start), "night_end_min": _clock_minutes(local_end)}


def _sleep_rows(response, dates, rows, flags, *, zone, cutoff, include_timing):
    nights = _dated_rows(response, "nights", "night_ending", dates, flags)
    if response.get("unit") != "min":
        flags.add("invalid_sleep_unit")
        return
    stages = ("core", "deep", "rem", "unspecified")
    for day, entry in nights:
        minutes = {
            field: _number(entry.get(field), flags, "invalid_sleep_value", maximum=1440)
            for field in ("asleep", "in_bed", "awake", *stages)
        }
        hours = {field: value / 60 if value is not None else None for field, value in minutes.items()}
        values = {"sleep": hours["asleep"], "in_bed": hours["in_bed"], "awake": hours["awake"]}
        wake_count = _number(
            entry.get("wake_count"), flags, "invalid_sleep_value", maximum=2**53 - 1,
            allow_zero=not minutes["awake"],
        )
        if wake_count is not None:
            if wake_count.is_integer():
                values["awake_segments"] = int(wake_count)
            else:
                flags.add("invalid_sleep_value")
        if any(entry.get(stage) is not None and hours[stage] is None for stage in stages):
            flags.add("sleep_stages_inconsistent")
        else:
            values.update(_sleep_stages(
                {f"{stage}_hours": hours[stage] for stage in stages}, hours["asleep"], None, flags,
            ))
        if include_timing and ("bedtime" in entry or "wake_time" in entry):
            clocks = _sleep_clocks(entry, day, zone, cutoff, hours["asleep"])
            if clocks is None:
                flags.add("invalid_sleep_bounds")
            else:
                values.update(clocks)
        measured = {key: value for key, value in values.items() if value is not None}
        if measured:
            rows.setdefault(day, {}).update(measured)


def _dip_nights(response, dates, zone):
    if response.get("unit") != "min":
        raise AnalyticsError("invalid_sleep_unit")
    nights = []
    for wake_day, entry in _scoped_dates(response, "nights", "night_ending", dates):
        start, end = entry.get("bedtime"), entry.get("wake_time")
        minutes = entry.get("asleep")
        wake = _timestamp(end)
        if wake is None or _timestamp(start) is None or type(minutes) not in (int, float):
            raise AnalyticsError("sleep_windows_unavailable", "unavailable")
        try:
            end_day = wake.astimezone(zone).date()
            asleep_hours = minutes / 60
        except (ValueError, OverflowError):
            raise AnalyticsError("sleep_windows_unavailable", "unavailable") from None
        if end_day != wake_day:
            raise AnalyticsError("request_mismatch", "unavailable")
        nights.append({"start": start, "end": end, "asleep_hours": asleep_hours})
    return nights


def _overnight_nights(response, dates, zone, cutoff, flags):
    if response.get("unit") != "min":
        raise AnalyticsError("invalid_sleep_unit")
    dated = _scoped_dates(response, "nights", "night_ending", dates)
    counts = Counter(day for day, _ in dated)
    duplicate_days = {day for day, count in counts.items() if count > 1}
    if duplicate_days:
        flags.add("duplicate_sleep_date")
    nights = []
    for wake_day, entry in dated:
        wake = _timestamp(entry.get("wake_time"))
        try:
            local_day = wake.astimezone(zone).date() if wake is not None else None
        except OverflowError:
            local_day = None
        if local_day is not None and local_day != wake_day:
            raise AnalyticsError("request_mismatch", "unavailable")
        minutes = _number(entry.get("asleep"), flags, "invalid_sleep_value", maximum=1440, allow_zero=False)
        asleep = minutes / 60 if minutes is not None else None
        if local_day is not None and _sleep_clocks(entry, wake_day, zone, cutoff, asleep) is not None:
            nights.append({"start": entry["bedtime"], "end": entry["wake_time"], "asleep_hours": asleep})
    return nights, duplicate_days


def _hourly_rows(response, day, zone, metrics):
    units, hours = response.get("units"), response.get("hours")
    if not isinstance(units, dict) or any(units.get(metric) != _METRICS[metric][3] for metric in metrics):
        raise AnalyticsError("invalid_metric_unit")
    if not isinstance(hours, list):
        raise AnalyticsError("invalid_response")
    hourly = {}
    for entry in hours:
        clock = entry.get("hour") if isinstance(entry, dict) else None
        if not isinstance(clock, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):00", clock):
            raise AnalyticsError("invalid_response")
        local = datetime.combine(day, time(int(clock[:2])), zone)
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            raise AnalyticsError("invalid_response")
        try:
            start = local.astimezone(UTC)
        except (ValueError, OverflowError):
            raise AnalyticsError("invalid_response") from None
        if start in hourly:
            raise AnalyticsError("invalid_response")
        hourly[start] = entry
    return hourly


def _read_hourly(ctx, session_id, device, synced, days, zone, metrics):
    hourly = {metric: {} for metric in metrics}
    for day in days:
        dates = {"date": day.isoformat()}
        response = _read(ctx, session_id, "hourly", device, synced, dates, metrics=metrics)
        for start, row in _hourly_rows(response, day, zone, metrics).items():
            for metric in metrics:
                aggregate = row.get(metric)
                avg = aggregate.get("avg") if isinstance(aggregate, dict) else None
                hourly[metric][start] = avg if type(avg) in (int, float) else None
    return hourly


def _has_detailed_heart(device):
    detailed = device.get("detailed_readings")
    return isinstance(detailed, list) and all(isinstance(category, str) for category in detailed) and "heart" in detailed


def _hrv_samples(response, dates, zone, cutoff, windows):
    entries = response.get("samples")
    truncated = response.get("truncated", False)
    if not isinstance(entries, list) or type(truncated) is not bool:
        raise AnalyticsError("invalid_response")
    if truncated or "next_sample_offset" in response or len(entries) > _SAMPLE_LIMIT:
        raise AnalyticsError("hrv_samples_unavailable", "unavailable")
    if response.get("metric") != _HRV:
        raise AnalyticsError("request_mismatch", "unavailable")
    samples, sources = [], set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise AnalyticsError("invalid_response")
        if entry.get("metric") != _HRV:
            raise AnalyticsError("request_mismatch", "unavailable")
        if entry.get("unit") != _METRICS[_HRV][3]:
            raise AnalyticsError("invalid_metric_unit")
        start, end = _timestamp(entry.get("start")), _timestamp(entry.get("end"))
        value, source = entry.get("value"), entry.get("source", "")
        if (
            start is None or end is None or end < start or not isinstance(source, str)
            or type(value) not in (int, float) or (type(value) is float and not isfinite(value))
        ):
            raise AnalyticsError("invalid_response")
        try:
            local_day = start.astimezone(zone).date().isoformat()
        except OverflowError:
            raise AnalyticsError("invalid_response") from None
        wire_day = entry["start"][:10]
        if not (dates["from"] <= wire_day <= dates["to"] and dates["from"] <= local_day <= dates["to"]):
            raise AnalyticsError("request_mismatch", "unavailable")
        if end <= cutoff and any(a <= start < b and end <= b for a, b in windows.values()):
            samples.append((start, end, value))
            if source:
                sources.add(source)
    return samples, sources


def _overnight_hours(windows, zone):
    hours = set()
    for start, end in windows.values():
        # overnight_windows has already excluded nights with clock changes.
        local_hour = start.astimezone(zone).replace(minute=0, second=0, microsecond=0)
        first = local_hour.astimezone(UTC)
        if first < start:
            first += HOUR
        hours.update(first + offset * HOUR for offset in range((end - first) // HOUR))
    return hours


def _overnight_sample_dates(windows, zone):
    days = set()
    for start, end in windows.values():
        # Each usable window spans at most two dates and excludes its end instant.
        days.add(start.astimezone(zone).date())
        days.add((end - timedelta(microseconds=1)).astimezone(zone).date())
    ordered_days = iter(sorted(days))
    first = last = next(ordered_days)
    for day in ordered_days:
        if day - last > DAY:
            yield {"from": first.isoformat(), "to": last.isoformat()}
            first = day
        last = day
    yield {"from": first.isoformat(), "to": last.isoformat()}


def _read_window_samples(ctx, session_id, device, synced, windows, zone, metric, *, group_by_source=False):
    def read(dates, **options):
        return _read(ctx, session_id, "samples", device, synced, dates, metrics=[metric], **options)

    if group_by_source:
        return samples._read_grouped_windows(read, windows, zone, metric)
    return samples.read_windows(read, windows, zone, metric)


def _read_overnight(ctx, session_id, device, synced, response, dates, day, zone, cutoff, flags, use_samples):
    from .overnight import overnight, overnight_windows

    nights, duplicate_days = _overnight_nights(response, dates, zone, cutoff, flags)
    windows = overnight_windows(nights, day, zone, cutoff)
    # A malformed duplicate may not have supplied an interval for overlap detection.
    for wake_day in duplicate_days:
        windows.pop(wake_day, None)
    if day not in windows:
        raise AnalyticsError("sleep_windows_unavailable", "unavailable")
    hours = _overnight_hours(windows, zone)
    days = sorted({instant.astimezone(zone).date() for instant in hours})
    metrics = ["heart_rate"] if use_samples else ["heart_rate", _HRV]
    hourly = _read_hourly(ctx, session_id, device, synced, days, zone, metrics)
    for metric, values in hourly.items():
        hourly[metric] = {instant: value for instant, value in values.items() if instant in hours and value is not None}
    if not use_samples:
        return overnight(windows, day, zone, hourly["heart_rate"], hrv_hourly=hourly[_HRV])
    if samples.supports_windows(ctx):
        batches = _read_window_samples(ctx, session_id, device, synced, sorted(windows.values()), zone, _HRV)
        readings = [reading for batch in batches for reading in batch]
    else:
        readings, sources = [], set()
        for sample_dates in _overnight_sample_dates(windows, zone):
            response = _read(ctx, session_id, "samples", device, synced, sample_dates, metrics=[_HRV])
            batch, batch_sources = _hrv_samples(response, sample_dates, zone, cutoff, windows)
            readings.extend(batch)
            sources.update(batch_sources)
            if len(sources) > 1:
                raise AnalyticsError("hrv_samples_unavailable", "unavailable")
    return overnight(windows, day, zone, hourly["heart_rate"], samples=readings)


def _workout_sample_inputs(rows, sessions, complete, day, max_hr):
    if sessions is None:
        return None, None, "workouts_unknown"
    if not complete:
        return None, None, "workouts_incomplete"
    target = sessions.get(day)
    if not target:
        return None, None, "no_recorded_workouts"
    if any(not item["duration_minutes"] for item in target):
        return None, None, "invalid_workout_duration"
    if any("start" not in item or "end" not in item for item in target):
        return None, None, "invalid_workout_bounds"
    for item in target:
        mean, peak = item["mean_heart_rate_bpm"], item["peak_heart_rate_bpm"]
        if (
            item.get("_invalid_workout_heart_rate")
            or (mean is not None and mean > max_hr)
            or (peak is not None and peak > max_hr)
        ):
            return None, None, "invalid_workout_heart_rate"

    # Preserve decimal BPM values in the median for the zone comparison.
    first = day - timedelta(days=PRIOR_DAYS)
    prior = [
        row["resting_heart_rate"] for observed_day, row in rows.items()
        if first <= observed_day < day and "resting_heart_rate" in row
    ]
    if len(prior) < MIN_PRIOR:
        return None, None, "insufficient_rhr_history"
    resting = float(median(Fraction(str(value)) for value in prior))
    if resting >= max_hr:
        return None, None, "invalid_rhr_reference"
    return target, resting, None


def _workout_summary(entry):
    activity = entry.get("activity")
    if isinstance(activity, str):
        code = _activity_code(activity)
        activity = _ACTIVITY_ALIASES.get(code, code)
    heart_rate = {"average": entry.get("avg_heart_rate"), "maximum": entry.get("max_heart_rate")}
    return {
        "start": entry["start"], "activity_type": activity,
        "duration_minutes": entry.get("duration_min"),
        "effort_score": entry.get("effort_score"), "estimated_effort_score": entry.get("estimated_effort_score"),
        "statistics": {"heart_rate_bpm": heart_rate},
    }


def _workouts(response, day, zone, cutoff, observed):
    entries = response.get("workouts")
    if not isinstance(entries, list) or type(response.get("truncated", False)) is not bool:
        raise AnalyticsError("invalid_response")
    adapted = []
    for entry in entries:
        start = _timestamp(entry.get("start")) if isinstance(entry, dict) else None
        end = _timestamp(entry.get("end")) if isinstance(entry, dict) else None
        if start is None or ("end" in entry and (end is None or not start <= end <= observed)):
            raise AnalyticsError("invalid_response")
        if entry["start"][:10] != day.isoformat() or start.astimezone(zone).date() != day:
            raise AnalyticsError("request_mismatch", "unavailable")
        adapted.append(_workout_summary(entry))
    result = _normalize_workouts(adapted, None, cutoff, day, zone)
    flags = set(result["flags"]) - {"workouts_maybe_truncated"}
    if response.get("truncated"):
        flags.add("workouts_truncated")
    result.update(truncated="workouts_truncated" in flags, flags=sorted(flags))
    return result


def apply_conduit(ctx, args, envelope, zone, requested_day, now, session_id):
    """Apply the Conduit-only route after the caller checks source opt-in and arguments."""
    envelope["provenance"].update(source="conduit_health", metrics=[], observed_at=None)
    if "request_id" in args:
        raise AnalyticsError("invalid_arguments")
    _authorize(ctx, session_id)
    args = _with_sleep_goal(ctx, args)
    kind = args["kind"]
    require_balance = kind == "balance"
    use_hrv_samples = kind == "overnight" and args.get("use_hrv_samples") is True
    use_workout_samples = kind == "strain" and args.get("use_workout_samples") is True
    if use_workout_samples and not samples.supports_windows(ctx):
        raise AnalyticsError("sample_windows_unavailable", "unavailable")
    wanted = _wanted_metrics(args)
    required = ("sleep",) if kind == "patterns" else ()
    if kind in ("heart_rate_dip", "overnight"):
        required = wanted
    elif use_workout_samples:
        required = ("resting_heart_rate", "workouts")
    envelope["missing_categories"] = list(wanted)
    overview = _dispatch(ctx, session_id, {"action": "overview"})
    device, metrics = _select(
        overview, args.get("device_id"), wanted, required=required, require_balance=require_balance,
        missing_categories=envelope["missing_categories"] if required or require_balance else None,
    )
    name, synced = device.get("name"), _sync(device.get("last_sync"))
    if not isinstance(name, str) or not name.strip() or synced is None:
        raise AnalyticsError("invalid_response")
    if synced - now > OBSERVATION_CLOCK_SKEW:
        raise AnalyticsError("observation_time_out_of_range", "unavailable")
    try:
        device_zone = ZoneInfo(device.get("time_zone"))
    except (TypeError, ValueError, ZoneInfoNotFoundError, OSError):
        raise AnalyticsError("invalid_time_zone", "unavailable") from None
    if zone is not None and zone.key != device_zone.key:
        raise AnalyticsError("time_zone_mismatch", "unavailable")

    today = now.astimezone(device_zone).date()
    day = requested_day or (today - DAY if kind in HISTORY_KINDS or kind in COMPLETE_DAY_KINDS else today)
    if day > today:
        raise AnalyticsError("future_date")
    try:
        first = day - timedelta(days=_lookback(args, metrics))
        start = _midnight(first, device_zone)
        day_start, next_midnight = _midnight(day, device_zone), _midnight(day + DAY, device_zone)
    except (ValueError, OverflowError, OSError):
        raise AnalyticsError("invalid_date") from None
    if day_start >= next_midnight:
        raise AnalyticsError("invalid_date")
    observed = min(now, synced)
    sync_day = observed.astimezone(device_zone).date()
    cutoff = min(observed, next_midnight)
    as_of = cutoff.astimezone(device_zone).isoformat()
    flags = set()
    if now - synced > DAY:
        flags.add("stale_sync")
    if cutoff < next_midnight:
        flags.add("incomplete_day")
    envelope.update(date=day.isoformat(), quality_flags=sorted(flags), range={
        "start_date": first.isoformat(), "end_date": day.isoformat(), "timezone": device_zone.key,
        "start": start.astimezone(device_zone).isoformat(), "end": as_of, "as_of": as_of,
        "partial": cutoff < next_midnight,
    })
    envelope["provenance"]["observed_at"] = synced.isoformat()
    envelope["missing_categories"] = [metric for metric in wanted if metric not in metrics]
    if kind in COMPLETE_DAY_KINDS and cutoff < next_midnight:
        raise AnalyticsError("incomplete_day", "unavailable")
    if (use_hrv_samples or use_workout_samples) and not _has_detailed_heart(device):
        code = "hrv_samples_unavailable" if use_hrv_samples else "workout_samples_unavailable"
        raise AnalyticsError(code, "unavailable")
    if cutoff <= (start if kind in HISTORY_KINDS else day_start):
        raise AnalyticsError("date_not_synced", "unavailable")

    rows, data = {}, None
    sessions, complete = None, False
    last = day if kind == "overnight" else min(day, sync_day)
    actions = ("sleep",) if kind == "overnight" else ("daily", "sleep", "workouts")
    for action in actions:
        requested = [metric for metric in metrics if _METRICS[metric][1] == action]
        if not requested:
            continue
        if require_balance and action == "workouts":
            action_first, action_last = day - timedelta(days=BALANCE_DAYS), day - DAY
        elif kind == "strain" and action == "workouts":
            action_first, action_last = day - timedelta(days=27), last
        else:
            action_first, action_last = day - timedelta(days=_lookback(args, requested)), last
        dates = {"from": action_first.isoformat(), "to": action_last.isoformat()}
        options = {"metrics": [_METRICS[metric][2] for metric in requested]} if action == "daily" else {}
        response = _read(ctx, session_id, action, device, synced, dates, **options)
        if action == "daily":
            _daily_rows(response, dates, requested, rows, flags)
        elif kind == "heart_rate_dip":
            from .dip import heart_rate_dip, windows

            bounds = windows(_dip_nights(response, dates, device_zone), day, device_zone, cutoff)
            hourly = _read_hourly(ctx, session_id, device, synced, (first, day), device_zone, ["heart_rate"])
            data = heart_rate_dip(bounds, hourly["heart_rate"], device_zone)
        elif kind == "overnight":
            data = _read_overnight(
                ctx, session_id, device, synced, response, dates, day, device_zone, cutoff, flags, use_hrv_samples,
            )
        elif action == "sleep":
            _sleep_rows(
                response, dates, rows, flags, zone=device_zone, cutoff=cutoff, include_timing=kind == "sleep",
            )
        elif kind == "workouts":
            data = _workouts(response, day, device_zone, cutoff, observed)
            flags.update(data["flags"])
        else:
            sessions, complete = _normalize_sessions(
                response.get("workouts"), action_first, action_last, device_zone, cutoff, flags,
                limit=_WORKOUT_LIMIT, truncated=response.get("truncated", False),
                maybe_truncated=False, adapt=_workout_summary, preserve_bounds_for=day if use_workout_samples else None,
            )

    intervals, read_heart_rate = None, False
    if use_workout_samples:
        from .intervals import workout_intervals

        max_hr, curve = args["max_hr_bpm"], args.get("trimp_curve")
        target, resting, reason = _workout_sample_inputs(rows, sessions, complete, day, max_hr)
        if reason is not None:
            intervals = workout_intervals([], [], None, max_hr, curve)
            intervals["reason"] = reason
        else:
            windows = [(item["start"], item["end"]) for item in target]
            readings = _read_window_samples(
                ctx, session_id, device, synced, windows, device_zone, "heart_rate", group_by_source=True,
            )
            read_heart_rate = True
            intervals = workout_intervals(target, readings, resting, max_hr, curve)

    # Conduit resolves which profile it reads on every call.
    current, current_metrics = _select(
        _dispatch(ctx, session_id, {"action": "overview"}), args.get("device_id"), wanted,
        required=required, require_balance=require_balance,
    )
    if (
        any(current.get(key) != device[key] for key in ("id", "name", "time_zone"))
        or current_metrics != metrics or _sync(current.get("last_sync")) != synced
        or ((use_hrv_samples or use_workout_samples) and not _has_detailed_heart(current))
    ):
        raise AnalyticsError("access_changed", "unavailable")

    if kind in HISTORY_KINDS:
        data = history(kind, rows, day, args.get("days", 28), args.get("metric"), args.get("series", False))
    elif kind not in ("workouts", "heart_rate_dip", "overnight"):
        data = _daily_analytics(args, rows, day, sessions=sessions, complete=complete)
    if intervals is not None:
        data["cardio_load"]["intervals"] = intervals
    envelope["provenance"]["metrics"] = [*metrics, "heart_rate"] if read_heart_rate else metrics
    envelope.update(status="ok", data=data, quality_flags=sorted(flags))
