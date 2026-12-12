import unittest
from datetime import UTC, datetime, timedelta
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, call, patch
from zoneinfo import ZoneInfo

from health_analytics.mobile import AnalyticsError
from health_analytics.samples import _read_grouped_windows, read_windows, supports_windows


HR = "heart_rate"
HRV = "heart_rate_variability"
ZONE = ZoneInfo("America/Chicago")
START = datetime(2026, 3, 7, 22, tzinfo=UTC)
END = START + timedelta(hours=2)
WINDOW = (START, END)


def reading(start=START, end=None, *, metric=HR, **fields):
    return {
        "metric": metric, "unit": "count/min" if metric == HR else "ms", "value": 70,
        "start": start.astimezone(ZONE).isoformat(), "end": (end or start).astimezone(ZONE).isoformat(),
        **fields,
    }


def page(entries, *, metric=HR, **fields):
    return {"samples": entries, "metric": metric, **fields}


def full_page(entries=None, *, offset=0):
    if entries is None:
        entries = [reading(START + timedelta(seconds=index)) for index in range(500)]
    return page(entries, truncated=True, next_sample_offset=offset + 500)


class WindowCapabilityTests(unittest.TestCase):
    def test_requires_a_registration_in_the_context_dispatch_scope(self):
        properties = {
            "sample_start": {"type": "string"}, "sample_end": {"type": "string"},
            "sample_offset": {"type": "integer"},
        }
        entry = SimpleNamespace(schema={"parameters": {"properties": properties}})
        ctx = SimpleNamespace(_manager=SimpleNamespace(scope_key="synthetic-profile"), dispatch_tool=Mock())
        module = ModuleType("tools.registry")
        module.registry = Mock()
        module.registry.get_entry.return_value = entry
        module.registry.snapshot_registration.return_value = entry

        with patch.dict("sys.modules", {"tools": ModuleType("tools"), "tools.registry": module}):
            self.assertTrue(supports_windows(ctx))
            module.registry.get_entry.assert_called_once_with("conduit_health", scope="synthetic-profile")
            module.registry.snapshot_registration.assert_called_once_with("conduit_health", scope="synthetic-profile")
            module.registry.snapshot_registration.return_value = None
            self.assertFalse(supports_windows(ctx))
            module.registry.snapshot_registration.return_value = entry
            missing_offset = properties.pop("sample_offset")
            self.assertFalse(supports_windows(ctx))
            properties["sample_offset"] = {"type": "string"}
            self.assertFalse(supports_windows(ctx))
            properties["sample_offset"] = missing_offset
            module.registry.get_entry.side_effect = TypeError
            self.assertFalse(supports_windows(ctx))
            ctx._manager.scope_key = ""
            module.registry.reset_mock()
            self.assertFalse(supports_windows(ctx))
            module.registry.get_entry.assert_not_called()

        self.assertFalse(supports_windows(SimpleNamespace()))
        ctx.dispatch_tool.assert_not_called()


class WindowSampleTests(unittest.TestCase):
    def assert_error(self, code, callback, *, windows=None, zone=ZONE, metric=HR):
        with self.assertRaises(AnalyticsError) as error:
            read_windows(callback, [WINDOW] if windows is None else windows, zone, metric)
        self.assertEqual(error.exception.code, code)
        self.assertEqual(str(error.exception), code)

    def test_minimal_local_dates_and_half_open_sample_bounds(self):
        midnight = datetime(2026, 3, 8, 6, tzinfo=UTC)
        first, last = midnight - timedelta(minutes=2), midnight + timedelta(minutes=2)
        next_midnight = datetime(2026, 3, 9, 5, tzinfo=UTC)
        exact_end_start = last - timedelta(seconds=1, microseconds=1)
        read = Mock(side_effect=[
            page([
                reading(first, metric=HRV, value=37, source="synthetic watch", id="synthetic row"),
                reading(exact_end_start, last, metric=HRV, value=42.5),
                reading(exact_end_start, last + timedelta(microseconds=1), metric=HRV, value=99),
            ], metric=HRV, device="synthetic device"),
            page([reading(next_midnight - timedelta(seconds=1), next_midnight, metric=HRV)], metric=HRV),
            page([], metric=HRV),
        ])
        windows = [(first, last), (last, next_midnight), (next_midnight, next_midnight + timedelta(seconds=1))]

        result = read_windows(read, windows, ZONE, HRV)

        self.assertEqual(result, [
            [(first, first, 37), (exact_end_start, last, 42.5)],
            [(next_midnight - timedelta(seconds=1), next_midnight, 70)],
            [],
        ])
        self.assertIs(result[0][0][0].tzinfo, UTC)
        expected_dates = [
            {"from": "2026-03-07", "to": "2026-03-08"},
            {"from": "2026-03-08", "to": "2026-03-08"},
            {"from": "2026-03-09", "to": "2026-03-09"},
        ]
        self.assertEqual(read.call_args_list, [
            call(dates, sample_start=start.isoformat(timespec="seconds"), sample_end=end.isoformat(timespec="seconds"))
            for dates, (start, end) in zip(expected_dates, windows)
        ])

    def test_rejects_invalid_requests_before_reading(self):
        fractional = START.replace(microsecond=1)
        windows = [
            [(START, START)], [(END, START)], [(fractional, fractional)], [(fractional, START)],
            [(START.replace(tzinfo=None), END)],
            [(START.astimezone(ZONE), END)], [WINDOW, (START,)],
        ]
        read = Mock()
        for invalid in windows:
            with self.subTest(windows=invalid):
                self.assert_error("invalid_arguments", read, windows=invalid)
        self.assert_error("invalid_arguments", read, windows="synthetic window")
        self.assert_error("invalid_arguments", read, metric="resting_heart_rate")
        self.assert_error("invalid_arguments", read, zone=None)
        self.assertEqual(read_windows(read, [], ZONE, HR), [])
        read.assert_not_called()

    def test_rounds_query_inward_and_skips_collapsed_windows(self):
        midnight = datetime(2026, 3, 8, 6, tzinfo=UTC)
        start = midnight - timedelta(microseconds=1)
        upper = midnight + timedelta(seconds=2)
        end = upper + timedelta(microseconds=250_000)
        reading_start = upper - timedelta(microseconds=250_000)
        read = Mock(return_value=page([
            reading(reading_start, end),
            reading(reading_start, end + timedelta(microseconds=1)),
        ]))
        windows = [(start, midnight), (start, end), (upper.replace(microsecond=1), end)]

        self.assertEqual(read_windows(read, windows, ZONE, HR), [[], [(reading_start, end, 70)], []])
        read.assert_called_once_with(
            {"from": "2026-03-08", "to": "2026-03-08"},
            sample_start=midnight.isoformat(), sample_end=upper.isoformat(),
        )

    def test_rejects_out_of_scope_starts_and_wire_dates(self):
        read = Mock(return_value=page([reading(END)]))
        self.assert_error("request_mismatch", read)
        read.return_value = page([reading(START - timedelta(microseconds=1))])
        self.assert_error("request_mismatch", read)

        fractional_window = (START.replace(microsecond=1), END.replace(microsecond=1))
        for start in (fractional_window[0], END):
            with self.subTest(start=start):
                read.return_value = page([reading(start)])
                self.assert_error("request_mismatch", read, windows=[fractional_window])

        # The instant is within the UTC window, but its wire date misses the requested local day.
        late = datetime(2026, 3, 8, 4, tzinfo=UTC)
        read.return_value = page([{**reading(late), "start": late.isoformat()}])
        self.assert_error("request_mismatch", read, windows=[(late, late + timedelta(hours=1))])

    def test_follows_offsets_and_sorts_repeated_seconds_across_pages(self):
        first = full_page()
        tied_start = START + timedelta(seconds=499)
        later_start = tied_start + timedelta(microseconds=750_000)
        # Conduit can return earlier fractional starts after later ones within the same second.
        first["samples"][-1] = reading(later_start)
        second = full_page([reading(tied_start, value=72), reading(later_start, value=71), *[
            reading(START + timedelta(seconds=index)) for index in range(500, 998)
        ]], offset=500)
        last_start = START + timedelta(seconds=998)
        read = Mock(side_effect=[first, second, page([reading(last_start)], truncated=False)])

        samples, = read_windows(read, [WINDOW], ZONE, HR)

        self.assertEqual(len(samples), 1001)
        self.assertEqual(samples[499:502], [
            (tied_start, tied_start, 72), (later_start, later_start, 70), (later_start, later_start, 71),
        ])
        self.assertEqual(samples[-1], (last_start, last_start, 70))
        first_query, second_query, third_query = read.call_args_list
        self.assertNotIn("sample_offset", first_query.kwargs)
        self.assertEqual(first_query.args, second_query.args)
        self.assertEqual(first_query.args, third_query.args)
        self.assertEqual(second_query.kwargs, {**first_query.kwargs, "sample_offset": 500})
        self.assertEqual(third_query.kwargs, {**first_query.kwargs, "sample_offset": 1000})

    def test_groups_paged_readings_by_exact_source_and_window(self):
        earlier = START + timedelta(microseconds=250_000)
        later = START + timedelta(microseconds=750_000)
        watch, other_case, padded = "Synthetic Watch", "synthetic watch", " Synthetic Watch "
        first = [reading(later, source=watch)] * 500
        second = [reading(later, source=other_case)] * 500
        read = Mock(side_effect=[
            full_page(first), full_page(second, offset=500), page([
                reading(earlier, source=watch), reading(earlier, source=padded),
                reading(earlier), reading(later, source=" \t"),
                reading(later, END + timedelta(seconds=1), source="outside"),
            ]),
            page([reading(END, source=other_case)]),
        ])
        windows = [WINDOW, (END, END + timedelta(minutes=1)), (END, END + timedelta(microseconds=1))]

        self.assertEqual(_read_grouped_windows(read, windows, ZONE, HR), [
            {
                watch: [(earlier, earlier, 70), *[(later, later, 70)] * 500],
                other_case: [(later, later, 70)] * 500,
                padded: [(earlier, earlier, 70)],
                "": [(earlier, earlier, 70), (later, later, 70)],
            },
            {other_case: [(END, END, 70)]},
            {},
        ])
        self.assertEqual([query.kwargs.get("sample_offset") for query in read.call_args_list], [None, 500, 1000, None])

    def test_grouped_reader_still_rejects_repeated_pages(self):
        first = [reading(source="synthetic watch")] * 500
        repeated = [{**row, "id": "ignored synthetic identifier"} for row in first]
        read = Mock(side_effect=[full_page(first), page(repeated)])
        with self.assertRaisesRegex(AnalyticsError, "^invalid_response$"):
            _read_grouped_windows(read, [WINDOW], ZONE, HR)

    def test_rejects_malformed_pagination(self):
        first = full_page()
        invalid_pages = [
            None, page(None), page([], truncated=0), page([], truncated=None),
            page([], truncated=False, next_sample_offset=None), page([], truncated=True, next_sample_offset=500),
            {**first, "next_sample_offset": True}, {**first, "next_sample_offset": 500.0},
            {**first, "next_sample_offset": 501}, page(first["samples"], truncated=True),
            page([reading()] * 501),
        ]
        for index, response in enumerate(invalid_pages):
            with self.subTest(case=index):
                self.assert_error("invalid_response", Mock(return_value=response))

        last_start = START + timedelta(seconds=499)
        for next_page in (page([]), page([reading(last_start)] * 500, truncated=True, next_sample_offset=500)):
            self.assert_error("invalid_response", Mock(side_effect=[first, next_page]))

    def test_rejects_disordered_and_repeated_pages(self):
        later = START + timedelta(seconds=500)
        self.assert_error("invalid_response", Mock(return_value=page([reading(later), reading()])))
        self.assert_error("invalid_response", Mock(side_effect=[full_page(), page([reading()])]))

        tied = [reading(value=index) for index in range(500)]
        repeated = [{**row, "id": "ignored synthetic identifier"} for row in tied]
        self.assert_error("invalid_response", Mock(side_effect=[full_page(tied), page(repeated)]))

    def test_rejects_invalid_rows(self):
        bad_rows = [
            None, reading(value=True), reading(value=float("nan")), reading(value=float("inf")),
            reading(value="70"), reading(source=None), reading(START, START - timedelta(seconds=1)),
            {**reading(), "start": "2026-03-07T22:00:00"}, {**reading(), "end": None},
            {**reading(), "start": "2026-W10-6T16:00:00-06:00"},
        ]
        for index, row in enumerate(bad_rows):
            with self.subTest(case=index):
                self.assert_error("invalid_response", Mock(return_value=page([row])))
        self.assert_error("invalid_metric_unit", Mock(return_value=page([reading(unit="bpm")])))
        self.assert_error("request_mismatch", Mock(return_value=page([reading(metric=HRV)])))
        self.assert_error("request_mismatch", Mock(return_value=page([], metric=HRV)))

    def test_rejects_mixed_sources_across_windows_and_pages(self):
        read = Mock(side_effect=[
            page([reading(source="synthetic watch")]),
            page([reading(END, END + timedelta(hours=1), source="synthetic strap")]),
        ])
        windows = [WINDOW, (END, END + timedelta(minutes=1))]
        self.assert_error("samples_unavailable", read, windows=windows)

        rows = [reading(START + timedelta(seconds=index)) for index in range(500)]
        rows[0]["source"] = "synthetic watch"
        read = Mock(side_effect=[full_page(rows), page([reading(START + timedelta(seconds=500), source="synthetic strap")])])
        self.assert_error("samples_unavailable", read)

    def test_enforces_a_single_page_budget_for_all_windows(self):
        last = page([reading(START + timedelta(seconds=500))])
        previous = [
            (START - timedelta(days=days), END - timedelta(days=days))
            for days in range(63, 0, -1)
        ]
        read = Mock(side_effect=[*[page([])] * 62, full_page(), last])
        result = read_windows(read, previous[1:] + [WINDOW], ZONE, HR)
        self.assertEqual(len(result[-1]), 501)
        self.assertEqual(read.call_count, 64)

        read = Mock(side_effect=[*[page([])] * 63, full_page()])
        self.assert_error("samples_unavailable", read, windows=previous + [WINDOW])
        self.assertEqual(read.call_count, 64)

    def test_preserves_the_readers_error_after_a_successful_page(self):
        failure = AnalyticsError("access_changed", "unavailable")
        read = Mock(side_effect=[full_page(), failure])
        with self.assertRaises(AnalyticsError) as caught:
            read_windows(read, [WINDOW], ZONE, HR)
        self.assertIs(caught.exception, failure)
