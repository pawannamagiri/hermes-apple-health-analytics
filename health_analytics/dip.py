"""Compute overnight heart rate dip from complete local-hour means."""

from datetime import UTC, date, datetime, time, timedelta, tzinfo
from math import ceil, fsum, isfinite

from .normalize import _SLEEP_FLOAT_TOLERANCE, _SLEEP_ROUNDING_HOURS, _timestamp


_HOUR = timedelta(hours=1)
_DAY = timedelta(days=1)
_MINIMUM_COVERAGE = 0.75
_UNAVAILABLE = "sleep_windows_unavailable"


def _positive_number(value: object, maximum: int) -> bool:
    return type(value) in (int, float) and 0 < value <= maximum


def _clock_change(prior_day: date, day: date, zone: tzinfo | None) -> bool:
    first = datetime.combine(prior_day, time.min, zone)
    last = datetime.combine(day, time.max, zone)
    hours = (first + hour * _HOUR for hour in range(48))
    offsets = set()
    for wall_time in (*hours, last):
        # Both folds expose gaps and repeats, including changes at midnight.
        for fold in (0, 1):
            sample = wall_time.replace(fold=fold)
            local = sample.astimezone(None) if zone is None else sample
            offsets.add(local.utcoffset())
            if len(offsets) > 1:
                return True
    return False


def windows(
    nights: list[dict], day: date, zone: tzinfo | None, cutoff: datetime,
) -> tuple[datetime, datetime, datetime]:
    """Return the prior wake, current sleep start, and current wake in UTC."""
    from .mobile import AnalyticsError

    if day == date.min or not isinstance(cutoff, datetime) or cutoff.utcoffset() is None:
        raise AnalyticsError(_UNAVAILABLE, "unavailable")
    prior_day = day - _DAY
    try:
        cutoff = cutoff.astimezone(UTC)
        clock_changed = _clock_change(prior_day, day, zone)
    except OverflowError as exc:
        raise AnalyticsError(_UNAVAILABLE, "unavailable") from exc
    if clock_changed:
        raise AnalyticsError("clock_change", "unavailable")

    selected = {}
    for night in nights:
        end = _timestamp(night.get("end")) if isinstance(night, dict) else None
        if end is None:
            raise AnalyticsError(_UNAVAILABLE, "unavailable")
        try:
            wake_day = end.astimezone(zone).date()
        except OverflowError as exc:
            raise AnalyticsError(_UNAVAILABLE, "unavailable") from exc
        if wake_day not in (prior_day, day):
            continue
        start = _timestamp(night.get("start"))
        if wake_day in selected or start is None or not start < end <= cutoff:
            raise AnalyticsError(_UNAVAILABLE, "unavailable")

        asleep = night.get("asleep_hours")
        elapsed = end - start
        if (
            elapsed > _DAY or not _positive_number(asleep, 24)
            or asleep > elapsed / _HOUR + _SLEEP_ROUNDING_HOURS + _SLEEP_FLOAT_TOLERANCE
            or (wake_day == day and asleep < elapsed * 7 / (10 * _HOUR) - _SLEEP_FLOAT_TOLERANCE)
        ):
            raise AnalyticsError(_UNAVAILABLE, "unavailable")
        selected[wake_day] = (start, end)

    if len(selected) != 2:
        raise AnalyticsError(_UNAVAILABLE, "unavailable")
    _, a = selected[prior_day]
    b, c = selected[day]
    if not timedelta(0) < b - a <= _DAY:
        raise AnalyticsError(_UNAVAILABLE, "unavailable")
    return a, b, c


def _window_mean(
    start: datetime, end: datetime, hourly: dict[datetime, int | float | None],
    zone: tzinfo | None, minimum_hours: int,
) -> tuple[float | None, dict]:
    local_hour = start.astimezone(zone).replace(minute=0, second=0, microsecond=0)
    first = local_hour.astimezone(UTC)
    if first < start:
        first += _HOUR
    eligible = max(0, (end - first) // _HOUR)

    values = []
    for hour in range(eligible):
        average = hourly.get(first + hour * _HOUR)
        if _positive_number(average, 300):
            values.append(average)
    observed = len(values)
    required = max(minimum_hours, ceil(_MINIMUM_COVERAGE * eligible))
    mean = fsum(values) / observed if observed >= required else None
    return mean, {
        "mean_bpm": round(mean, 4) if mean is not None else None,
        "observed_hours": observed,
        "eligible_hours": eligible,
        "minimum_hours": minimum_hours,
    }


def heart_rate_dip(
    bounds: tuple[datetime, datetime, datetime], hourly: dict[datetime, int | float | None],
    zone: tzinfo | None,
) -> dict:
    """Summarize coverage and calculate dip from equally weighted hour means."""
    a, b, c = bounds
    waking_mean, waking = _window_mean(a, b, hourly, zone, 8)
    night_mean, night = _window_mean(b, c, hourly, zone, 4)
    value = None
    if waking_mean is not None and night_mean is not None:
        dip = 100 * (1 - night_mean / waking_mean)
        if isfinite(dip):
            value = round(dip, 4)

    return {
        "kind": "heart_rate_dip",
        "method": "full_hour_means",
        "unit": "%",
        "value": value,
        "confidence": "limited" if value is not None else "unavailable",
        "reason": None if value is not None else "insufficient_hourly_coverage",
        "score_weight": 0,
        "heart_rate_unit": "bpm",
        "waking": waking,
        "night": night,
        "minimum_coverage": _MINIMUM_COVERAGE,
    }
