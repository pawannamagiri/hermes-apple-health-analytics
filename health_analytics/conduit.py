"""Analyze summaries from the explicitly selected Conduit source."""

import json
import re
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .history import history
from .mobile import (
    DAY, HISTORY_KINDS, OBSERVATION_CLOCK_SKEW, AnalyticsError,
    _daily_analytics, _lookback, _midnight, _wanted_metrics, _with_sleep_goal,
)
from .normalize import (
    _SERIES, _SLEEP_FLOAT_TOLERANCE, _SLEEP_ROUNDING_HOURS, _activity_code, _clock_minutes,
    _normalize_sessions, _normalize_workouts, _number, _sleep_stages, _timestamp,
)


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


def _select(overview, selected, wanted, *, require_all=False, missing_categories=None):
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
        if metrics and (not require_all or len(metrics) == len(wanted))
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


def _hourly_heart_rate(response, day, zone):
    _, _, field, unit = _METRICS["heart_rate"]
    units, hours = response.get("units"), response.get("hours")
    if not isinstance(units, dict) or units.get(field) != unit:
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
        aggregate = entry.get(field)
        avg = aggregate.get("avg") if isinstance(aggregate, dict) else None
        hourly[start] = avg if type(avg) in (int, float) else None
    return hourly


def _read_hourly_heart_rate(ctx, session_id, device, synced, days, zone):
    hourly = {}
    for day in days:
        dates = {"date": day.isoformat()}
        response = _read(ctx, session_id, "hourly", device, synced, dates, metrics=["heart_rate"])
        hourly.update(_hourly_heart_rate(response, day, zone))
    return hourly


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
    is_dip = kind == "heart_rate_dip"
    wanted = _wanted_metrics(args)
    envelope["missing_categories"] = list(wanted)
    overview = _dispatch(ctx, session_id, {"action": "overview"})
    device, metrics = _select(
        overview, args.get("device_id"), wanted, require_all=is_dip,
        missing_categories=envelope["missing_categories"] if is_dip else None,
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
    day = requested_day or (today - DAY if kind in HISTORY_KINDS else today)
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
    if cutoff <= (start if kind in HISTORY_KINDS else day_start):
        raise AnalyticsError("date_not_synced", "unavailable")

    rows, data = {}, None
    sessions, complete = None, False
    last = min(day, sync_day).isoformat()
    for action in ("daily", "sleep", "workouts"):
        requested = [metric for metric in metrics if _METRICS[metric][1] == action]
        if not requested:
            continue
        action_first = day - timedelta(days=_lookback(args, requested))
        dates = {"from": action_first.isoformat(), "to": last}
        options = {"metrics": [_METRICS[metric][2] for metric in requested]} if action == "daily" else {}
        response = _read(ctx, session_id, action, device, synced, dates, **options)
        if action == "daily":
            _daily_rows(response, dates, requested, rows, flags)
        elif action == "sleep" and is_dip:
            from .dip import heart_rate_dip, windows

            bounds = windows(_dip_nights(response, dates, device_zone), day, device_zone, cutoff)
            hourly = _read_hourly_heart_rate(ctx, session_id, device, synced, (first, day), device_zone)
            data = heart_rate_dip(bounds, hourly, device_zone)
        elif action == "sleep":
            _sleep_rows(
                response, dates, rows, flags, zone=device_zone, cutoff=cutoff, include_timing=kind == "sleep",
            )
        elif kind == "workouts":
            data = _workouts(response, day, device_zone, cutoff, observed)
            flags.update(data["flags"])
        else:
            sessions, complete = _normalize_sessions(
                response.get("workouts"), action_first, day, device_zone, cutoff, flags,
                limit=_WORKOUT_LIMIT, truncated=response.get("truncated", False),
                maybe_truncated=False, adapt=_workout_summary,
            )

    # Conduit resolves which profile it reads on every call.
    current, current_metrics = _select(
        _dispatch(ctx, session_id, {"action": "overview"}), args.get("device_id"), wanted, require_all=is_dip,
    )
    if (
        any(current.get(key) != device[key] for key in ("id", "name", "time_zone"))
        or current_metrics != metrics or _sync(current.get("last_sync")) != synced
    ):
        raise AnalyticsError("access_changed", "unavailable")

    if kind in HISTORY_KINDS:
        data = history(kind, rows, day, args.get("days", 28), args.get("metric"), args.get("series", False))
    elif kind not in ("workouts", "heart_rate_dip"):
        data = _daily_analytics(args, rows, day, sessions=sessions, complete=complete)
    envelope["provenance"]["metrics"] = metrics
    envelope.update(status="ok", data=data, quality_flags=sorted(flags))
