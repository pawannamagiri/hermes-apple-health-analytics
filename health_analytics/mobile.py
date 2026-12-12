"""Request and verify shared mobile health summaries through the connector."""

import json
import re
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


CONNECTOR = "hermes-mobile-app-connector"
SCHEMA_VERSION = 1
ALGORITHM_VERSION = "1.1.0"
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
PAYLOAD_TIME_TOLERANCE = timedelta(seconds=1)
OBSERVATION_CLOCK_SKEW = timedelta(minutes=5)
TREND_METRICS = (
    "sleep", "exercise_minutes", "active_energy", "steps", "heart_rate_variability",
    "resting_heart_rate", "respiratory_rate", "vo2_max", "wrist_temperature",
)
VITALS_METRICS = ("respiratory_rate", "wrist_temperature")
RECOVERY_METRICS = ("heart_rate_variability", "resting_heart_rate")
KIND_METRICS = {
    "sleep": ("sleep",),
    "recovery": ("sleep", *RECOVERY_METRICS),
    "vitals": VITALS_METRICS,
    "heart_rate_dip": ("sleep", "heart_rate"),
    "overnight": ("sleep", "heart_rate", "heart_rate_variability"),
    "strain": ("exercise_minutes", "active_energy"),
    "workouts": ("workouts",),
    "trend": (),
    "patterns": ("sleep", "exercise_minutes"),
    "score_history": (),
    "changes": (),
    "balance": (*RECOVERY_METRICS, "exercise_minutes"),
}
SCORE_HISTORY_METRICS = {
    "sleep": KIND_METRICS["sleep"],
    "recovery": RECOVERY_METRICS,
    "strain": KIND_METRICS["strain"],
}
HISTORY_KINDS = {"trend", "patterns"}
COMPLETE_DAY_KINDS = {"score_history", "changes", "balance"}
SLEEP_TARGET_KINDS = {"sleep", "recovery"}
CARDIO_LOAD_KINDS = {"strain", "balance"}
BALANCE_DAYS = 28
TRIMP_CURVES = ("banister_male", "banister_female")
TERMINAL_CODES = {
    "failed": "request_failed",
    "unavailable": "request_unavailable",
    "expired": "request_expired",
    "cancelled": "request_cancelled",
}

TOOL_SCHEMA = {
    "name": "health_analytics",
    "description": (
        "Summarize shared health data from this profile's configured source using Apple Health assumptions. "
        "Use heart_rate_dip for the estimated percentage drop in heart rate overnight relative to the preceding waking period. "
        "It requires shared sleep and heart rate. "
        "Use overnight for sleep-window heart rate and SDNN heart rate variability. "
        "Mobile covers the requested wake date only. "
        "Use vitals for daily respiratory rate and wrist temperature relative to the prior 28 days. "
        "For completed dates, use score_history for past scores, changes for sustained shifts in a metric, "
        "and balance for activity load and next-day recovery. "
        "For a pending Mobile result, retry with its request_id "
        "and the same resolved date, timezone and options. "
        "If the result reports time_zone_mismatch, start a new request with the phone's time zone."
    ),
    "parameters": {
        "type": "object",
        "required": ["kind"],
        "additionalProperties": False,
        "properties": {
            "kind": {"type": "string", "enum": list(KIND_METRICS)},
            "date": {"type": "string", "format": "date", "description": "Inclusive date. Defaults to yesterday for trend, patterns, score_history, changes and balance, and today otherwise."},
            "timezone": {"type": "string", "description": "IANA time zone. Mobile defaults to server local time."},
            "days": {"type": "integer", "minimum": 7, "maximum": 90, "description": "For trend, patterns and score_history. Defaults to 28. Score history allows up to 54."},
            "metric": {
                "type": "string", "enum": [*TREND_METRICS, "recovery", "strain"],
                "description": "Required for trend, changes and score_history. Score history uses sleep, recovery or strain. Vitals accepts respiratory_rate or wrist_temperature and defaults to both.",
            },
            "series": {"type": "boolean", "description": "Include daily points for trend or score_history."},
            "include_vitals": {
                "type": "boolean",
                "description": (
                    "Recovery only. Off unless requested. Set to true to include respiratory rate "
                    "and wrist temperature as context with zero weight in the recovery score."
                ),
            },
            "use_hrv_samples": {
                "type": "boolean",
                "description": "Overnight with Conduit only. Set to true to read detailed SDNN samples only if the user explicitly requests it.",
            },
            "target_hours": {
                "type": "number", "minimum": 4, "maximum": 12,
                "description": (
                    "For sleep, recovery or sleep score history. Set only if the user explicitly overrides the base sleep goal. "
                    "The scoring target also accounts for sleep debt from the prior seven nights when available."
                ),
            },
            "max_hr_bpm": {
                "type": "integer", "minimum": 60, "maximum": 250,
                "description": "For strain or balance. Opt in to cardio load using the user's explicitly supplied personal maximum heart rate in bpm. Never guess.",
            },
            "use_profile_peak": {
                "type": "boolean",
                "description": "For strain or balance. Set to true to use this profile's configured observed peak heart rate as a provisional maximum for cardio load. Omit max_hr_bpm.",
            },
            "use_workout_samples": {
                "type": "boolean",
                "description": (
                    "For strain only, with Conduit 0.260.1 or a Conduit build that supports workout sample windows. "
                    "Set to true only after the user explicitly opts in to reading detailed workout heart rate. "
                    "Requires max_hr_bpm or use_profile_peak set to true."
                ),
            },
            "trimp_curve": {
                "type": "string", "enum": list(TRIMP_CURVES),
                "description": "Optional Banister TRIMP curve with max_hr_bpm or use_profile_peak set to true. Use only when explicitly selected.",
            },
            "device_id": {"type": "string", "minLength": 1, "maxLength": 128},
            "request_id": {"type": "string", "description": "Pending Mobile request UUID from health_analytics."},
        },
    },
}


class AnalyticsError(ValueError):
    def __init__(self, code, status="error"):
        super().__init__(code)
        self.code = code
        self.status = status


def _now():
    return datetime.now(UTC)


def _request_id(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value, re.ASCII | re.IGNORECASE
    ):
        return None
    return UUID(value).hex


def _instant(value):
    if isinstance(value, str):
        try:
            instant = datetime.fromisoformat(value)
            if instant.tzinfo is not None:
                return instant.astimezone(UTC)
        except (ValueError, OverflowError):
            pass
    return None


def _midnight(day, zone):
    midnight = datetime.combine(day, time.min, zone)
    if zone is None:
        # timestamp() resolves the server's offset at this date, including midnight gaps.
        return datetime.fromtimestamp(midnight.timestamp(), UTC)
    return midnight.astimezone(UTC)


def _valid_max_hr(value):
    return type(value) is int and 60 <= value <= 250


def _valid_sleep_target(value):
    return type(value) in (int, float) and 4 <= value <= 12


def _uses_sleep_goal(args):
    kind = args["kind"]
    return kind in SLEEP_TARGET_KINDS or (kind == "score_history" and args["metric"] == "sleep")


def _validate(args):
    properties = TOOL_SCHEMA["parameters"]["properties"]
    if not isinstance(args, dict) or args.keys() - properties.keys():
        raise AnalyticsError("invalid_arguments")
    kind = args.get("kind")
    if not isinstance(kind, str) or kind not in KIND_METRICS:
        raise AnalyticsError("invalid_arguments")
    if kind in ("trend", "changes", "score_history"):
        allowed = tuple(SCORE_HISTORY_METRICS) if kind == "score_history" else TREND_METRICS
        if args.get("metric") not in allowed:
            raise AnalyticsError("invalid_arguments")
    elif "metric" in args and (kind != "vitals" or args["metric"] not in VITALS_METRICS):
        raise AnalyticsError("invalid_arguments")
    if "series" in args and (kind not in ("trend", "score_history") or type(args["series"]) is not bool):
        raise AnalyticsError("invalid_arguments")
    if "include_vitals" in args and (kind != "recovery" or type(args["include_vitals"]) is not bool):
        raise AnalyticsError("invalid_arguments")
    if "use_hrv_samples" in args and (kind != "overnight" or type(args["use_hrv_samples"]) is not bool):
        raise AnalyticsError("invalid_arguments")
    if "days" in args:
        days = args["days"]
        maximum = 54 if kind == "score_history" else 90
        if (kind not in HISTORY_KINDS and kind != "score_history") or type(days) is not int or not 7 <= days <= maximum:
            raise AnalyticsError("invalid_arguments")
    if "target_hours" in args and (not _uses_sleep_goal(args) or not _valid_sleep_target(args["target_hours"])):
        raise AnalyticsError("invalid_arguments")
    use_profile_peak = args.get("use_profile_peak", False)
    if "use_profile_peak" in args and (kind not in CARDIO_LOAD_KINDS or type(use_profile_peak) is not bool):
        raise AnalyticsError("invalid_arguments")
    has_max_hr = "max_hr_bpm" in args
    if has_max_hr and (kind not in CARDIO_LOAD_KINDS or use_profile_peak or not _valid_max_hr(args["max_hr_bpm"])):
        raise AnalyticsError("invalid_arguments")
    if "use_workout_samples" in args:
        use_workout_samples = args["use_workout_samples"]
        if kind != "strain" or type(use_workout_samples) is not bool or (
            use_workout_samples and not (has_max_hr or use_profile_peak)
        ):
            raise AnalyticsError("invalid_arguments")
    if "trimp_curve" in args and (
        not (has_max_hr or use_profile_peak) or args["trimp_curve"] not in TRIMP_CURVES
    ):
        raise AnalyticsError("invalid_arguments")
    if "device_id" in args:
        device = args["device_id"]
        if not isinstance(device, str) or not 1 <= len(device) <= 128 or not device.strip() or not device.isprintable():
            raise AnalyticsError("invalid_arguments")
    request_id = None
    if "request_id" in args:
        request_id = _request_id(args["request_id"])
        if request_id is None:
            raise AnalyticsError("invalid_arguments")

    zone = day = None
    try:
        if "timezone" in args:
            key = args["timezone"]
            if not isinstance(key, str) or not 1 <= len(key) <= 255:
                raise ValueError
            zone = ZoneInfo(key)
        if "date" in args:
            day = date.fromisoformat(args["date"])
            if day.isoformat() != args["date"]:
                raise ValueError
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise AnalyticsError("invalid_arguments") from None
    return zone, day, request_id


def _with_sleep_goal(ctx, args):
    if not _uses_sleep_goal(args) or "target_hours" in args:
        return args
    missing = object()
    goal = ctx.get_config("sleep_goal_hours", missing)
    if goal is missing:
        return args
    if not _valid_sleep_target(goal):
        raise AnalyticsError("invalid_sleep_goal")
    return {**args, "sleep_goal_hours": float(goal)}


def _with_profile_peak(ctx, args):
    missing = object()
    maximum = ctx.get_config("observed_peak_hr_bpm", missing)
    if maximum is missing:
        raise AnalyticsError("profile_peak_unavailable", "unavailable")
    if not _valid_max_hr(maximum):
        raise AnalyticsError("invalid_profile_peak")
    return {**args, "max_hr_bpm": maximum}


def _dispatch(ctx, name, args):
    try:
        response = ctx.dispatch_tool(name, args)
        if isinstance(response, str):
            response = json.loads(response)
    except Exception:
        raise AnalyticsError("connector_error") from None
    if not isinstance(response, dict):
        raise AnalyticsError("invalid_response")
    return response


def _access(snapshot):
    if not isinstance(snapshot, dict):
        raise AnalyticsError("invalid_response")
    profile, devices = snapshot.get("profile"), snapshot.get("devices")
    if not isinstance(profile, str) or not profile or not isinstance(devices, list):
        raise AnalyticsError("invalid_response")
    scopes = {}
    for device in devices:
        if not isinstance(device, dict):
            raise AnalyticsError("invalid_response")
        device_id, grants, scope = device.get("id"), device.get("grants"), device.get("scope")
        if not isinstance(device_id, str) or not device_id or device_id in scopes or not isinstance(grants, list):
            raise AnalyticsError("invalid_response")
        metrics = scope.get("health_metrics") if isinstance(scope, dict) else None
        if "health.read" not in grants:
            scopes[device_id] = set()
        elif not isinstance(metrics, list) or not all(isinstance(metric, str) for metric in metrics):
            raise AnalyticsError("invalid_response")
        else:
            scopes[device_id] = set(metrics)
    return profile, scopes


def _result_end(receipt, request_id, profile, device_id, query, wanted, day_start, next_midnight, received_at):
    status = receipt.get("status")
    result_id = _request_id(receipt.get("id"))
    if result_id is None:
        code = TERMINAL_CODES.get(status) if isinstance(status, str) else None
        if code or "error" in receipt:
            raise AnalyticsError(code or "connector_error", "unavailable")
        raise AnalyticsError("invalid_response")
    if (
        (request_id is not None and result_id != request_id)
        or receipt.get("operation") != "health.summary"
        or receipt.get("profile") != profile
        or receipt.get("device_id") != device_id
    ):
        raise AnalyticsError("request_mismatch")

    live_profile, scopes = _access(receipt.get("current_access"))
    live_metrics = scopes.get(device_id, set())
    if live_profile != profile or [metric for metric in wanted if metric in live_metrics] != query["metrics"]:
        raise AnalyticsError("access_changed", "unavailable")

    reported = receipt.get("arguments")
    if (
        not isinstance(reported, dict) or reported.keys() != query.keys()
        or reported["metrics"] != query["metrics"] or reported["interval"] != query["interval"]
        or _instant(reported["start"]) != _instant(query["start"])
    ):
        raise AnalyticsError("request_mismatch")
    end = _instant(reported["end"])
    expected_end = _instant(query["end"])
    if end is None or not day_start <= end <= expected_end or end <= _instant(query["start"]):
        raise AnalyticsError("request_mismatch")
    if end != expected_end:
        if request_id is None:
            raise AnalyticsError("request_mismatch")
        created_at = receipt.get("created_at")
        if type(created_at) not in (int, float) or not end.timestamp() <= created_at <= received_at.timestamp():
            raise AnalyticsError("request_mismatch")
        # Once the day closes, only a request created that day can have a partial cutoff.
        if expected_end == next_midnight and created_at >= next_midnight.timestamp():
            raise AnalyticsError("request_mismatch")
    return end, result_id


def _result_payload(receipt, start, end, received_at, zone, interval):
    result = receipt.get("result")
    if receipt.get("status") != "succeeded" or not isinstance(result, dict) or result.get("status") != "succeeded":
        raise AnalyticsError("invalid_response")
    payload = result.get("data")
    if not isinstance(payload, dict):
        raise AnalyticsError("invalid_response")
    if payload.get("interval", "day") != interval:
        raise AnalyticsError("request_mismatch")
    for field, expected in (("start", start), ("end", end)):
        if field in payload:
            actual = _instant(payload[field])
            if actual is None:
                raise AnalyticsError("invalid_response")
            if abs(actual - expected) > PAYLOAD_TIME_TOLERANCE:
                raise AnalyticsError("request_mismatch")

    timestamp = result.get("observed_at")
    observed = _instant(timestamp)
    if timestamp is not None and observed is None:
        raise AnalyticsError("invalid_response")
    if observed is not None and (
        end - observed > OBSERVATION_CLOCK_SKEW or observed - received_at > OBSERVATION_CLOCK_SKEW
    ):
        raise AnalyticsError("observation_time_out_of_range", "unavailable")

    zone_name = payload.get("time_zone")
    if isinstance(zone_name, str):
        try:
            device_zone = ZoneInfo(zone_name)
        except (ValueError, ZoneInfoNotFoundError, OSError):
            pass  # Normalization flags an invalid zone and uses the requested zone.
        else:
            if any(
                bound.astimezone(device_zone).utcoffset() != bound.astimezone(zone).utcoffset()
                for bound in (start, end)
            ):
                raise AnalyticsError("time_zone_mismatch", "unavailable")
    if "end" not in payload:
        payload = {**payload, "end": end.isoformat()}
    return payload, observed


def _wanted_metrics(args):
    kind = args["kind"]
    if kind in ("trend", "changes") or (kind == "vitals" and "metric" in args):
        return (args["metric"],)
    if kind == "score_history":
        return SCORE_HISTORY_METRICS[args["metric"]]
    if args.get("include_vitals"):
        return (*KIND_METRICS[kind], *VITALS_METRICS)
    if "max_hr_bpm" in args or args.get("use_profile_peak"):
        if kind == "balance":
            return (*RECOVERY_METRICS, "workouts")
        return (*KIND_METRICS[kind], "resting_heart_rate", "workouts")
    return KIND_METRICS[kind]


def _has_balance_access(metrics, wanted):
    if "workouts" in wanted:
        return "workouts" in metrics and "resting_heart_rate" in metrics
    return "exercise_minutes" in metrics and any(signal in metrics for signal in RECOVERY_METRICS)


def _lookback(args, metrics, *, mobile=False):
    kind = args["kind"]
    if kind in HISTORY_KINDS:
        return args.get("days", 28) - 1
    if kind == "workouts":
        return 0
    if kind == "heart_rate_dip":
        return 1
    if kind == "changes":
        return 41

    from .scores import DEBT_NIGHTS, PRIOR_DAYS

    if kind == "overnight":
        return 0 if mobile else PRIOR_DAYS
    if kind == "balance":
        # The earliest workout is a day before the earliest recovery score.
        first_scored_offset = BALANCE_DAYS if "max_hr_bpm" in args else BALANCE_DAYS - 1
        return first_scored_offset + PRIOR_DAYS
    warmup = PRIOR_DAYS
    if _uses_sleep_goal(args):
        fixed_goal = "target_hours" in args or "sleep_goal_hours" in args
        if fixed_goal and kind == "score_history":
            warmup = DEBT_NIGHTS
        elif not fixed_goal and "sleep" in metrics:
            # Estimating the base goal for D-7 needs the preceding 28 nights.
            warmup += DEBT_NIGHTS
    return warmup + args.get("days", 28) - 1 if kind == "score_history" else warmup


def _hourly_heart_rates(buckets, series, start, cutoff, zone):
    if not isinstance(buckets, list) or not isinstance(series, list) or len(buckets) != len(series):
        raise AnalyticsError("invalid_response")

    intervals, hourly = [], {}
    for index, (bucket, value) in enumerate(zip(buckets, series)):
        if not isinstance(bucket, dict):
            raise AnalyticsError("invalid_response")
        lower, upper = _instant(bucket.get("start")), _instant(bucket.get("end"))
        if lower is None or upper is None or not start <= lower < upper <= cutoff:
            raise AnalyticsError("invalid_response")
        local_lower = lower.astimezone(zone)
        if local_lower.minute or local_lower.second or local_lower.microsecond:
            raise AnalyticsError("invalid_response")

        intervals.append((lower, upper))
        duration = upper - lower
        if index == len(buckets) - 1 and upper == cutoff and duration < HOUR:
            continue
        local_upper = upper.astimezone(zone)
        if duration != HOUR or local_upper.minute or local_upper.second or local_upper.microsecond:
            raise AnalyticsError("invalid_response")
        hourly[lower] = value

    intervals.sort()
    if any(lower < previous_end for (_, previous_end), (lower, _) in zip(intervals, intervals[1:])):
        raise AnalyticsError("invalid_response")
    return hourly


def _hourly_sleep_data(payload, start, zone, cutoff):
    metrics = payload.get("metrics")
    heart_rate = metrics.get("heart_rate") if isinstance(metrics, dict) else None
    if not isinstance(heart_rate, dict) or heart_rate.get("unit") not in ("bpm", "count/min"):
        raise AnalyticsError("invalid_response")
    sleep = metrics.get("sleep", payload.get("sleep"))
    if sleep is not None and not isinstance(sleep, dict):
        raise AnalyticsError("invalid_response")
    nights = sleep.get("nights", []) if isinstance(sleep, dict) else []
    if not isinstance(nights, list) or not all(isinstance(night, dict) for night in nights):
        raise AnalyticsError("invalid_response")
    hourly = _hourly_heart_rates(payload.get("buckets"), heart_rate.get("series"), start, cutoff, zone)
    return nights, hourly


def _mobile_heart_rate_dip(payload, start, day, zone, cutoff):
    from .dip import heart_rate_dip, windows

    nights, hourly = _hourly_sleep_data(payload, start, zone, cutoff)
    bounds = windows(nights, day, zone, cutoff)
    return heart_rate_dip(bounds, hourly, zone)


def _mobile_overnight(payload, metrics, start, day, zone, cutoff):
    from .overnight import overnight, overnight_windows

    nights, heart_rates = _hourly_sleep_data(payload, start, zone, cutoff)
    hrv = payload["metrics"].get("heart_rate_variability") if "heart_rate_variability" in metrics else None
    hrv_hourly = None
    if isinstance(hrv, dict) and hrv.get("unit") == "ms" and hrv.get("series") is not None:
        hrv_hourly = _hourly_heart_rates(payload.get("buckets"), hrv["series"], start, cutoff, zone)

    windows = overnight_windows(nights, day, zone, cutoff)
    return overnight({day: windows[day]}, day, zone, heart_rates, hrv_hourly)


def _daily_analytics(args, rows, day, *, sessions=None, complete=False):
    from . import scores

    kind = args["kind"]
    if kind == "vitals":
        return scores.vitals(rows, day, _wanted_metrics(args))
    goal = args.get("sleep_goal_hours")
    if kind == "score_history":
        from .longitudinal import score_history

        data = score_history(
            rows, day, args["metric"], days=args.get("days", 28), series=args.get("series", False),
            target_hours=args.get("target_hours", goal),
        )
        if goal is not None:
            data["target_source"] = "profile"
        return data
    if kind == "changes":
        from .longitudinal import changes

        return changes(rows, day, args["metric"])
    if kind == "balance":
        from .balance import balance

        maximum = args.get("max_hr_bpm")
        data = balance(
            rows, day, sessions=sessions, complete=complete, max_hr_bpm=maximum,
            trimp_curve=args.get("trimp_curve"),
        )
        if maximum is not None:
            data["exposure"]["reference"]["max_hr_source"] = (
                "profile_observed_peak" if args.get("use_profile_peak") else "explicit_max_hr"
            )
        return data
    data = scores.daily(kind, rows, day, target_hours=args.get("target_hours", goal))
    if goal is not None:
        target = data["target"] if kind == "sleep" else data["components"]["sleep"]["target"]
        target["source"] = "profile"
        if kind == "sleep" and data.get("next_night") is not None:
            data["next_night"]["base_target"]["source"] = "profile"
    if "max_hr_bpm" in args:
        from .load import cardio_load

        load = cardio_load(
            rows, sessions, day, args["max_hr_bpm"], args.get("trimp_curve"), complete=complete,
        )
        if args.get("use_profile_peak"):
            load["reference"]["max_hr_source"] = "profile_observed_peak"
            load["flags"].append("observed_peak_proxy")
        else:
            load["reference"]["max_hr_source"] = "explicit_max_hr"
        data["cardio_load"] = load
    if args.get("include_vitals"):
        data["vitals"] = scores.vitals(rows, day, VITALS_METRICS)
    return data


def _analytics(args, payload, metrics, first, day, zone, cutoff):
    from .normalize import normalize

    opted_in = "max_hr_bpm" in args
    daily_metrics = [metric for metric in metrics if metric != "workouts"] if opted_in else metrics
    if opted_in and not daily_metrics:
        rows, workouts, flags = {}, {}, []
    else:
        rows, workouts, flags = normalize(payload, daily_metrics, first, day, zone)
    kind = args["kind"]
    if kind == "workouts":
        return workouts, flags
    if kind in HISTORY_KINDS:
        from .history import history

        return history(kind, rows, day, args.get("days", 28), args.get("metric"), args.get("series", False)), flags
    sessions, complete = None, False
    if opted_in and "workouts" in metrics:
        from .normalize import _normalize_sessions, _summary_zone, _timestamp

        quality = set(flags)
        payload_end = _timestamp(payload["end"])
        if payload_end is None:
            quality.add("invalid_summary_end")
        else:
            session_zone = _summary_zone(payload.get("time_zone"), zone, first, day, quality)
            if kind == "balance":
                session_window = (day - timedelta(days=BALANCE_DAYS), day - DAY)
            else:
                session_window = (day - timedelta(days=27), day)
            sessions, complete = _normalize_sessions(
                payload.get("workouts"), first, day, session_zone, min(cutoff, payload_end),
                quality, total=payload.get("workouts_count"), session_window=session_window,
            )
        flags = sorted(quality)

    return _daily_analytics(args, rows, day, sessions=sessions, complete=complete), flags


def _apply(ctx, args, envelope, source, session_id):
    zone, day, request_id = _validate(args)
    now = _now()
    if source == "conduit":
        if request_id is not None:
            raise AnalyticsError("invalid_arguments")
        from .conduit import apply_conduit

        if args.get("use_profile_peak"):
            from .conduit import _authorize

            # Profile config requires the same live session as the Conduit query.
            _authorize(ctx, session_id)
            args = _with_profile_peak(ctx, args)
        apply_conduit(ctx, args, envelope, zone, day, now, session_id)
        return
    if args.get("use_hrv_samples") or args.get("use_workout_samples"):
        raise AnalyticsError("invalid_arguments")

    today = now.astimezone(zone).date()
    kind = args["kind"]
    hourly = kind in ("heart_rate_dip", "overnight")
    interval = "hour" if hourly else "day"
    day = day or (today - DAY if kind in HISTORY_KINDS or kind in COMPLETE_DAY_KINDS else today)
    if day > today:
        raise AnalyticsError("future_date")
    wanted = _wanted_metrics(args)
    # A profile goal narrows the initial range for sleep score history.
    if kind == "score_history":
        args = _with_sleep_goal(ctx, args)
    lookback = _lookback(args, (), mobile=True)
    try:
        first = day - timedelta(days=lookback)
        day_start = _midnight(day, zone)
        next_midnight = _midnight(day + DAY, zone)
        first_midnight = _midnight(first, zone)
    except (ValueError, OverflowError, OSError):
        raise AnalyticsError("invalid_date") from None
    cutoff = min(now.replace(microsecond=0), next_midnight)
    if day_start >= next_midnight:
        raise AnalyticsError("invalid_date")
    if kind in SLEEP_TARGET_KINDS:
        args = _with_sleep_goal(ctx, args)
    if args.get("use_profile_peak"):
        args = _with_profile_peak(ctx, args)

    date_range = {
        "start_date": first.isoformat(),
        "end_date": day.isoformat(),
        "timezone": args.get("timezone", "server_local"),
        "start": first_midnight.astimezone(zone).isoformat(),
    }
    envelope.update(date=day.isoformat(), range=date_range, missing_categories=list(wanted))

    def set_end(end):
        as_of = end.astimezone(zone).isoformat()
        partial = end < next_midnight
        date_range.update(end=as_of, as_of=as_of, partial=partial)
        if partial and kind in COMPLETE_DAY_KINDS:
            envelope["quality_flags"] = ["incomplete_day"]
            raise AnalyticsError("incomplete_day", "unavailable")

    set_end(cutoff)
    if not ctx.has_plugin(CONNECTOR):
        raise AnalyticsError("connector_unavailable", "unavailable")

    devices = _dispatch(ctx, "mobile_devices", {})
    if "error" in devices:
        raise AnalyticsError("connector_error", "unavailable")
    profile, scopes = _access(devices)
    selected = args.get("device_id")
    candidates = {key: scope for key, scope in scopes.items() if selected is None or key == selected}
    required = {"sleep", "heart_rate"} if hourly else set()
    if kind == "patterns":
        required.add("sleep")
    choices = [
        key for key, scope in candidates.items()
        if required <= scope and scope.intersection(wanted)
        and (kind != "balance" or _has_balance_access(scope, wanted))
    ]
    if not choices:
        if (required or kind == "balance") and len(candidates) == 1:
            scope = next(iter(candidates.values()))
            envelope["missing_categories"] = [metric for metric in wanted if metric not in scope]
        raise AnalyticsError("no_health_access", "unavailable")
    if len(choices) > 1:
        raise AnalyticsError("ambiguous_device", "unavailable")
    device_id = choices[0]
    metrics = [metric for metric in wanted if metric in scopes[device_id]]
    envelope["missing_categories"] = [metric for metric in wanted if metric not in metrics]

    granted_lookback = _lookback(args, metrics, mobile=True)
    try:
        if granted_lookback != lookback:
            first = day - timedelta(days=granted_lookback)
            first_midnight = _midnight(first, zone)
            date_range.update(start_date=first.isoformat(), start=first_midnight.astimezone(zone).isoformat())
        start = _midnight(first - DAY, zone) if "sleep" in metrics else first_midnight
    except (ValueError, OverflowError, OSError):
        raise AnalyticsError("invalid_date") from None
    if cutoff <= start:
        raise AnalyticsError("empty_range", "unavailable")
    query = {
        "start": start.astimezone(zone).isoformat(),
        "end": date_range["end"],
        "metrics": metrics,
        "interval": interval,
    }
    if request_id is not None:
        receipt = _dispatch(ctx, "mobile_request_result", {"request_id": request_id, "wait_seconds": 15})
    else:
        receipt = _dispatch(ctx, "mobile_health_summary", {
            **query, "device_id": device_id, "wait_seconds": 15, "notify_when_ready": False,
        })

    received_at = _now()
    end, result_id = _result_end(
        receipt, request_id, profile, device_id, query, wanted, day_start, next_midnight, received_at,
    )
    set_end(end)
    envelope["provenance"]["metrics"] = metrics
    status = receipt.get("status")
    if status in ("running", "pending"):
        envelope.update(status="pending", request_id=result_id)
        return
    if isinstance(status, str) and status in TERMINAL_CODES:
        raise AnalyticsError(TERMINAL_CODES[status], "unavailable")
    payload, observed = _result_payload(receipt, start, end, received_at, zone, interval)
    if kind in COMPLETE_DAY_KINDS:
        set_end(min(end, _instant(payload["end"])))
    if observed is not None:
        envelope["provenance"]["observed_at"] = observed.isoformat()
    if hourly:
        from .normalize import _summary_zone

        summary_zone = zone
        if "time_zone" in payload:
            if payload["time_zone"] is None:
                raise AnalyticsError("invalid_time_zone", "unavailable")
            zone_flags = set()
            summary_zone = _summary_zone(payload["time_zone"], zone, first, day, zone_flags)
            if zone_flags:
                raise AnalyticsError(next(iter(zone_flags)), "unavailable")
        if kind == "overnight":
            data = _mobile_overnight(payload, metrics, start, day, summary_zone, end)
            flags = ["overnight_history_unavailable"]
        else:
            data, flags = _mobile_heart_rate_dip(payload, start, day, summary_zone, end), []
    else:
        data, flags = _analytics(args, payload, metrics, first, day, zone, end)
    if observed is None:
        flags = [*flags, "observation_time_unknown"]
    envelope.update(status="ok", data=data, quality_flags=flags)


def health_analytics(ctx, args, *, registered_source=None, session_id=None):
    """Run a read-only analytics request and emit a compact JSON envelope."""
    kind = args.get("kind") if isinstance(args, dict) else None
    envelope = {
        "schema_version": SCHEMA_VERSION,
        "algorithm_version": ALGORITHM_VERSION,
        "status": "error",
        "kind": kind if isinstance(kind, str) and kind in KIND_METRICS else None,
        "date": None,
        "range": None,
        "provenance": {
            "source": None, "assumed_platform": "apple_health",
            "metrics": [], "observed_at": None,
        },
        "missing_categories": [],
        "quality_flags": [],
        "data": None,
    }
    try:
        source = ctx.get_config("source", "mobile")
        if source not in ("mobile", "conduit"):
            raise AnalyticsError("invalid_source")
        if registered_source is not None and source != registered_source:
            raise AnalyticsError("source_changed", "unavailable")
        if source == "mobile":
            envelope["provenance"]["source"] = "hermes_mobile_health_summary"
        _apply(ctx, args, envelope, source, session_id)
        if envelope["status"] == "ok":
            from .quality import attach_quality

            attach_quality(envelope)
        return json.dumps(envelope, separators=(",", ":"), allow_nan=False)
    except AnalyticsError as error:
        envelope.update(status=error.status, code=error.code)
    except Exception:
        envelope.update(status="error", code="analytics_failed", data=None, quality_flags=[])
    return json.dumps(envelope, separators=(",", ":"), allow_nan=False)
