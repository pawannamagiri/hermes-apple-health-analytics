"""Read bounded Conduit samples through the caller's authorized connector."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta, tzinfo
from math import isfinite

from .mobile import AnalyticsError
from .normalize import _timestamp


_UNITS = {"heart_rate": "count/min", "heart_rate_variability": "ms"}
_WINDOW_PARAMETERS = {"sample_start": "string", "sample_end": "string", "sample_offset": "integer"}
_PAGE_SIZE = 500
_PAGE_LIMIT = 64
_Sample = tuple[datetime, datetime, int | float]


def supports_windows(ctx) -> bool:
    """Check the schema of the Conduit tool registered in this context's scope."""
    try:
        scope = ctx._manager.scope_key
        if not isinstance(scope, str) or not scope.strip():
            return False

        from tools.registry import registry

        entry = registry.get_entry("conduit_health", scope=scope)
        # get_entry falls back to the process-global slot when there is no scoped registration.
        if entry is None or entry is not registry.snapshot_registration("conduit_health", scope=scope):
            return False
        properties = entry.schema["parameters"]["properties"]
        return isinstance(properties, dict) and all(
            isinstance(properties.get(name), dict) and properties[name].get("type") == kind
            for name, kind in _WINDOW_PARAMETERS.items()
        )
    except Exception:
        # Older Hermes versions may lack scoped registry metadata or APIs.
        return False


def _window_query(window, zone):
    try:
        start, end = window
        if any(
            not isinstance(bound, datetime) or bound.utcoffset() != timedelta(0)
            for bound in (start, end)
        ):
            raise ValueError
        start, end = start.astimezone(UTC), end.astimezone(UTC)
        if start >= end:
            raise ValueError
        # Conduit filters by the stored start second, so query only whole seconds inside the window.
        upper = end.replace(microsecond=0)
        if upper - start < timedelta(seconds=1):
            return None
        lower = start.replace(microsecond=0)
        if start.microsecond:
            lower += timedelta(seconds=1)
        first = lower.astimezone(zone).date()
        last = (upper - timedelta(microseconds=1)).astimezone(zone).date()
    except (TypeError, ValueError, OverflowError):
        raise AnalyticsError("invalid_arguments") from None
    return lower, upper, end, {"from": min(first, last).isoformat(), "to": max(first, last).isoformat()}


def _page(response, metric, offset):
    if not isinstance(response, dict):
        raise AnalyticsError("invalid_response")
    if response.get("metric") != metric:
        raise AnalyticsError("request_mismatch", "unavailable")
    entries, more = response.get("samples"), response.get("truncated", False)
    if (
        not isinstance(entries, list) or type(more) is not bool or len(entries) > _PAGE_SIZE
        or (offset and not entries)
    ):
        raise AnalyticsError("invalid_response")
    if more:
        following = response.get("next_sample_offset")
        if len(entries) != _PAGE_SIZE or type(following) is not int or following != offset + _PAGE_SIZE:
            raise AnalyticsError("invalid_response")
    elif "next_sample_offset" in response:
        raise AnalyticsError("invalid_response")
    return entries, more


def _sample(entry, metric, zone, dates) -> tuple[_Sample, str]:
    if not isinstance(entry, dict):
        raise AnalyticsError("invalid_response")
    if entry.get("metric") != metric:
        raise AnalyticsError("request_mismatch", "unavailable")
    if entry.get("unit") != _UNITS[metric]:
        raise AnalyticsError("invalid_metric_unit")
    start, end = _timestamp(entry.get("start")), _timestamp(entry.get("end"))
    value, source = entry.get("value"), entry.get("source", "")
    if (
        start is None or end is None or end < start or not isinstance(source, str)
        or type(value) not in (int, float) or (type(value) is float and not isfinite(value))
    ):
        raise AnalyticsError("invalid_response")
    try:
        local_date = start.astimezone(zone).date().isoformat()
        wire_date = entry["start"][:10]
        if date.fromisoformat(wire_date).isoformat() != wire_date:
            raise ValueError
    except (ValueError, OverflowError):
        raise AnalyticsError("invalid_response") from None
    # Conduit scopes both its date range and its UTC sample window by the reading's start.
    if not (dates["from"] <= local_date <= dates["to"] and dates["from"] <= wire_date <= dates["to"]):
        raise AnalyticsError("request_mismatch", "unavailable")
    return (start, end, value), source


def read_windows(
    read: Callable[..., dict], windows: list[tuple[datetime, datetime]], zone: tzinfo, metric: str,
) -> list[list[_Sample]]:
    """Return private (UTC start, UTC end, value) samples in input-window order.

    ``read(dates, **options)`` checks access, device, sync and echoed dates. The
    caller binds it to the samples action and the requested metric. Query bounds
    round inward to whole UTC seconds. Samples that end beyond the original
    window are omitted.
    """
    batches = _read_windows(read, windows, zone, metric, group_by_source=False)
    return [[sample for sample, _ in batch] for batch in batches]


def _read_grouped_windows(
    read: Callable[..., dict], windows: list[tuple[datetime, datetime]], zone: tzinfo, metric: str,
) -> list[dict[str, list[_Sample]]]:
    """Keep private source groups separate within each workout window."""
    results = []
    for batch in _read_windows(read, windows, zone, metric, group_by_source=True):
        groups = {}
        for sample, source in batch:
            groups.setdefault(source, []).append(sample)
        results.append(groups)
    return results


def _read_windows(
    read: Callable[..., dict], windows: list[tuple[datetime, datetime]], zone: tzinfo, metric: str,
    *, group_by_source: bool,
) -> list[list[tuple[_Sample, str]]]:
    if not isinstance(windows, list) or not isinstance(zone, tzinfo) or not isinstance(metric, str) or metric not in _UNITS:
        raise AnalyticsError("invalid_arguments")
    if len(windows) > _PAGE_LIMIT:
        raise AnalyticsError("samples_unavailable", "unavailable")
    queries = [_window_query(window, zone) for window in windows]

    results = []
    query_source = ""
    pages_remaining = _PAGE_LIMIT
    for query in queries:
        if query is None:
            results.append([])
            continue
        lower, upper, window_end, dates = query
        options = {
            "sample_start": lower.isoformat(timespec="seconds"),
            "sample_end": upper.isoformat(timespec="seconds"),
        }
        samples = []
        seen_pages = set()
        previous_second = lower
        offset = 0
        while True:
            if not pages_remaining:
                raise AnalyticsError("samples_unavailable", "unavailable")
            pages_remaining -= 1

            entries, more = _page(read(dates, **options), metric, offset)
            page = []
            for entry in entries:
                sample, source = _sample(entry, metric, zone, dates)
                start = sample[0]
                if not lower <= start < upper:
                    raise AnalyticsError("request_mismatch", "unavailable")
                start_second = start.replace(microsecond=0)
                if start_second < previous_second:
                    raise AnalyticsError("invalid_response")
                previous_second = start_second
                if group_by_source:
                    source = source if source.strip() else ""
                elif source:
                    if query_source and source != query_source:
                        raise AnalyticsError("samples_unavailable", "unavailable")
                    query_source = source
                page.append((sample, source))

            page_key = tuple(page) if group_by_source else tuple(sample for sample, _ in page)
            if page_key in seen_pages:
                raise AnalyticsError("invalid_response")
            seen_pages.add(page_key)
            samples.extend(reading for reading in page if reading[0][1] <= window_end)
            if not more:
                break
            offset += _PAGE_SIZE
            options["sample_offset"] = offset
        # Conduit orders ties by internal ID. Restore precise start order across pages.
        samples.sort(key=lambda reading: reading[0][0])
        results.append(samples)
    return results
