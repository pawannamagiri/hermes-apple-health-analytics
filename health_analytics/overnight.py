"""Compare overnight heart rate and SDNN with prior eligible nights."""

from collections import Counter
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta, tzinfo
from statistics import median

from .dip import _DAY, _HOUR, _clock_change, _positive_number, _window_mean
from .normalize import _SLEEP_FLOAT_TOLERANCE, _SLEEP_ROUNDING_HOURS, _timestamp
from .scores import MIN_PRIOR, PRIOR_DAYS, _round_output


_MIN_SAMPLE = timedelta(seconds=45)
_MAX_SAMPLE = timedelta(seconds=75)
_MAX_SDNN = 1000

_Windows = dict[date, tuple[datetime, datetime]]
_Hourly = Mapping[datetime, int | float | None]
_Sample = tuple[datetime, datetime, int | float]


def overnight_windows(
    nights: list[dict], day: date, zone: tzinfo | None, cutoff: datetime,
) -> _Windows:
    """Return usable UTC sleep windows by local wake date from D−28 through D."""
    from .mobile import AnalyticsError

    try:
        if not isinstance(cutoff, datetime) or cutoff.utcoffset() is None:
            raise ValueError
        cutoff = cutoff.astimezone(UTC)
    except (OverflowError, ValueError):
        raise AnalyticsError("sleep_windows_unavailable", "unavailable") from None

    counts = Counter()
    intervals = []
    for night in nights:
        end = _timestamp(night.get("end")) if isinstance(night, dict) else None
        if end is None:
            continue
        try:
            wake_day = end.astimezone(zone).date()
        except (OverflowError, ValueError):
            continue
        if not 0 <= (day - wake_day).days <= PRIOR_DAYS:
            continue
        counts[wake_day] += 1
        start = _timestamp(night.get("start"))
        if start is None or not start < end <= cutoff:
            continue
        elapsed = (end - start) / _HOUR
        asleep = night.get("asleep_hours")
        if (
            elapsed > 24 or not _positive_number(asleep, 24)
            or asleep > elapsed + _SLEEP_ROUNDING_HOURS + _SLEEP_FLOAT_TOLERANCE
            or asleep < elapsed * 0.7 - _SLEEP_FLOAT_TOLERANCE
        ):
            continue
        try:
            start_day = start.astimezone(zone).date()
            if not 0 <= (wake_day - start_day).days <= 1 or _clock_change(wake_day - _DAY, wake_day, zone):
                continue
        except (OverflowError, ValueError):
            continue
        intervals.append((start, end, wake_day))

    intervals.sort()
    overlapping = set()
    latest_end = latest_wake_day = None
    for start, end, wake_day in intervals:
        if latest_end is not None and start < latest_end:
            overlapping.update((wake_day, latest_wake_day))
        if latest_end is None or end > latest_end:
            latest_end, latest_wake_day = end, wake_day

    usable = {
        wake_day: (start, end) for start, end, wake_day in intervals
        if counts[wake_day] == 1 and wake_day not in overlapping
    }
    if day not in usable:
        raise AnalyticsError("sleep_windows_unavailable", "unavailable")
    return usable


def _hrv_measurement(readings, elapsed):
    # Readings store twice each midpoint offset so half and quarter checks stay exact.
    observed = len(readings)
    both_halves = bool(readings) and readings[0][0] < elapsed <= readings[-1][0]
    if observed < 3 or not both_halves:
        return None, observed, both_halves, False

    # Doubling the stored span gives four times the actual midpoint span.
    clustered = 2 * (readings[-1][0] - readings[0][0]) < elapsed
    value = None if clustered else median(value for _, value in readings)
    return value, observed, both_halves, clustered


def _hourly_hrv(start, end, zone, hourly):
    local = start.astimezone(zone)
    into_hour = timedelta(minutes=local.minute, seconds=local.second, microseconds=local.microsecond)
    to_first = (-into_hour) % _HOUR
    readings = []
    elapsed = end - start
    for index in range((elapsed - to_first) // _HOUR):
        offset = to_first + index * _HOUR
        value = hourly.get(start + offset)
        if _positive_number(value, _MAX_SDNN):
            readings.append((2 * offset + _HOUR, value))
    return _hrv_measurement(readings, elapsed)


def _sample_hrv(start, end, samples):
    readings = []
    previous_end = start
    for sample_start, sample_end, value in samples:
        if sample_start >= end:
            break
        if sample_start < start or sample_end > end:
            continue
        if sample_start < previous_end:
            return None, 0, False, False
        readings.append(((sample_start - start) + (sample_end - start), value))
        previous_end = sample_end
    return _hrv_measurement(readings, end - start)


def _comparison(value, prior):
    center = median(prior) if len(prior) >= MIN_PRIOR else None
    return {
        "value": value,
        "prior_n": len(prior),
        "median": center,
        "delta": value - center if value is not None and center is not None else None,
    }


def overnight(
    windows: _Windows, day: date, zone: tzinfo | None, heart_rates: _Hourly,
    hrv_hourly: _Hourly | None = None, *, samples: list[_Sample] | None = None,
) -> dict:
    """Summarize each metric and compare it with its own prior-night median.

    Supplied samples select sample mode for every night, including an empty list.
    """
    if samples is not None:
        hrv_method = "sample_median"
        samples = sorted(
            sample for sample in samples
            if _MIN_SAMPLE <= sample[1] - sample[0] <= _MAX_SAMPLE
            and _positive_number(sample[2], _MAX_SDNN)
        )
    else:
        hrv_method = "hourly_median" if hrv_hourly is not None else "unavailable"

    current_hr = current_hrv = None
    observed_hours = eligible_hours = observed_n = 0
    both_halves = clustered_readings = False
    prior_hr = []
    prior_hrv = []
    for wake_day, (start, end) in windows.items():
        if not 0 <= (day - wake_day).days <= PRIOR_DAYS:
            continue
        try:
            hr, coverage = _window_mean(start, end, heart_rates, zone, 4)
        except (OverflowError, ValueError):
            hr, coverage = None, {"observed_hours": 0, "eligible_hours": 0}

        hrv, count, covered, clustered = None, 0, False, False
        if samples is not None:
            hrv, count, covered, clustered = _sample_hrv(start, end, samples)
        elif hrv_hourly is not None:
            try:
                hrv, count, covered, clustered = _hourly_hrv(start, end, zone, hrv_hourly)
            except (OverflowError, ValueError):
                pass

        if wake_day == day:
            current_hr, current_hrv = hr, hrv
            observed_hours = coverage["observed_hours"]
            eligible_hours = coverage["eligible_hours"]
            observed_n, both_halves, clustered_readings = count, covered, clustered
        else:
            if hr is not None:
                prior_hr.append(hr)
            if hrv is not None:
                prior_hrv.append(hrv)

    return _round_output({
        "kind": "overnight",
        "score_weight": 0,
        "confidence": "limited" if current_hr is not None or current_hrv is not None else "unavailable",
        "prior_window_days": PRIOR_DAYS,
        "minimum_n": MIN_PRIOR,
        "heart_rate": {
            "unit": "bpm",
            "method": "full_hour_means",
            "observed_hours": observed_hours,
            "eligible_hours": eligible_hours,
            **_comparison(current_hr, prior_hr),
        },
        "hrv_sdnn": {
            "unit": "ms",
            "method": hrv_method,
            "observed_n": observed_n,
            "both_halves": both_halves,
            **_comparison(current_hrv, prior_hrv),
            **({"reason": "clustered_readings"} if clustered_readings else {}),
        },
    })
