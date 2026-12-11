import json
import os
import time
import unittest
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from health_analytics.dip import heart_rate_dip, windows
from health_analytics.mobile import AnalyticsError


HOUR = timedelta(hours=1)
DAY = date(2026, 1, 2)
PRIOR = {"start": "2025-12-31T22:00:00Z", "end": "2026-01-01T06:00:00Z", "asleep_hours": 8}
CURRENT = {"start": "2026-01-01T22:00:00Z", "end": "2026-01-02T06:00:00Z", "asleep_hours": 8}
A = datetime(2026, 1, 1, 6, tzinfo=UTC)
B = datetime(2026, 1, 1, 22, tzinfo=UTC)
C = datetime(2026, 1, 2, 6, tzinfo=UTC)


class DipTests(unittest.TestCase):
    def assert_window_error(self, nights, day, zone, cutoff, code="sleep_windows_unavailable"):
        with self.assertRaises(AnalyticsError) as raised:
            windows(nights, day, zone, cutoff)
        self.assertEqual((raised.exception.code, raised.exception.status), (code, "unavailable"))

    def test_windows_validate_bounds_cutoff_and_sleep(self):
        self.assertEqual(windows([
            {**PRIOR, "asleep_hours": 8.05}, {**CURRENT, "asleep_hours": 5.6},
        ], DAY, UTC, C), (A, B, C))
        short_start = C - timedelta(minutes=139)
        short_night = {**CURRENT, "start": short_start.isoformat(), "asleep_hours": 973 / 600}
        self.assertEqual(windows([PRIOR, short_night], DAY, UTC, C), (A, short_start, C))
        later_end = C + timedelta(minutes=1)
        self.assertEqual(windows([
            PRIOR, {**CURRENT, "end": later_end.isoformat(), "asleep_hours": 481 * 7 / 600},
        ], DAY, UTC, later_end), (A, B, later_end))
        for nights, cutoff in (
            ([PRIOR, CURRENT], C - timedelta(microseconds=1)),
            ([PRIOR, CURRENT], C.replace(tzinfo=None)),
            ([PRIOR, CURRENT], datetime.fromisoformat("9999-12-31T23:59:59-01:00")),
            ([CURRENT], C),
            ([PRIOR, CURRENT, None], C),
            ([PRIOR, CURRENT, {}], C),
            ([PRIOR, CURRENT, {"end": "invalid"}], C),
            ([PRIOR, CURRENT, {"end": "9999-12-31T23:59:59-01:00"}], C),
            ([PRIOR, PRIOR, CURRENT], C),
            ([PRIOR, CURRENT, CURRENT], C),
            ([{**PRIOR, "asleep_hours": 8.0501}, CURRENT], C),
            ([{**PRIOR, "start": "2025-12-31T05:59:59Z"}, CURRENT], C),
            ([{**PRIOR, "end": "2026-01-01T00:00:00Z", "asleep_hours": 2},
              {**CURRENT, "start": "2026-01-02T01:00:00Z", "asleep_hours": 5}], C),
            ([PRIOR, {**CURRENT, "start": PRIOR["end"], "asleep_hours": 24}], C),
        ):
            with self.subTest(nights=nights, cutoff=cutoff):
                self.assert_window_error(nights, DAY, UTC, cutoff)
        for asleep in (None, True, 0, float("nan"), float("inf"), 5.5999, 25):
            with self.subTest(asleep=asleep):
                self.assert_window_error([PRIOR, {**CURRENT, "asleep_hours": asleep}], DAY, UTC, C)
        self.assert_window_error([PRIOR, {**CURRENT, "start": "2026-01-01T22:00:00"}], DAY, UTC, C)
        self.assert_window_error(
            [PRIOR, CURRENT, {"end": "9999-12-31T23:59:59Z"}], DAY, ZoneInfo("Asia/Kathmandu"), C,
        )

    def test_fractional_offset_wrap_uses_only_complete_local_hours_and_unrounded_means(self):
        zone = ZoneInfo("Asia/Kathmandu")
        day = date(2026, 1, 1)
        a = datetime(2025, 12, 31, 0, 20, tzinfo=UTC)
        b = datetime(2025, 12, 31, 16, 25, tzinfo=UTC)
        c = datetime(2026, 1, 1, 0, 35, tzinfo=UTC)
        prior = {"start": "2025-12-30T22:00:00+05:45", "end": a.isoformat(), "asleep_hours": 8}
        current = {"start": b.isoformat(), "end": "2026-01-01T06:20:00+05:45", "asleep_hours": 8}
        unrelated = {"end": "2025-12-30T06:00:00+05:45"}
        bounds = windows([current, unrelated, prior, unrelated], day, zone, c)
        self.assertEqual(bounds, (a, b, c))
        self.assertTrue(all(instant.tzinfo is UTC for instant in bounds))

        waking_start = datetime(2025, 12, 31, 1, 15, tzinfo=UTC)
        night_start = datetime(2025, 12, 31, 17, 15, tzinfo=UTC)
        hourly = {waking_start + hour * HOUR: 60.12345 for hour in range(15)}
        hourly.update({night_start + hour * HOUR: 63.54321 for hour in range(7)})
        hourly[waking_start] = 61.23456
        hourly[waking_start - HOUR] = 300  # Crosses a.
        hourly[night_start - HOUR] = 300  # Crosses b.
        hourly[night_start + 7 * HOUR] = 300  # Crosses c.
        hourly[waking_start + timedelta(minutes=45)] = 300  # Off the local hour grid.

        result = heart_rate_dip(bounds, hourly, zone)
        waking_mean = (61.23456 + 14 * 60.12345) / 15
        self.assertEqual(result, {
            "kind": "heart_rate_dip", "method": "full_hour_means", "unit": "%",
            "value": round(100 * (1 - 63.54321 / waking_mean), 4), "confidence": "limited",
            "reason": None, "score_weight": 0, "heart_rate_unit": "bpm", "minimum_coverage": 0.75,
            "waking": {"mean_bpm": round(waking_mean, 4), "observed_hours": 15,
                       "eligible_hours": 15, "minimum_hours": 8},
            "night": {"mean_bpm": 63.5432, "observed_hours": 7, "eligible_hours": 7, "minimum_hours": 4},
        })

    def test_clock_change_on_either_local_date_even_outside_windows(self):
        zone = ZoneInfo("America/Chicago")
        spring = [
            {"start": "2026-03-06T22:00:00-06:00", "end": "2026-03-07T06:00:00-06:00", "asleep_hours": 8},
            {"start": "2026-03-07T21:00:00-06:00", "end": "2026-03-08T01:00:00-06:00", "asleep_hours": 4},
        ]
        fall = [
            {"start": "2026-11-01T03:00:00-06:00", "end": "2026-11-01T09:00:00-06:00", "asleep_hours": 6},
            {"start": "2026-11-01T22:00:00-06:00", "end": "2026-11-02T06:00:00-06:00", "asleep_hours": 8},
        ]
        for nights, day in ((spring, date(2026, 3, 8)), (fall, date(2026, 11, 2))):
            with self.subTest(day=day):
                cutoff = datetime.fromisoformat(nights[-1]["end"]).astimezone(UTC)
                self.assert_window_error(nights, day, zone, cutoff, "clock_change")

    @unittest.skipUnless(hasattr(time, "tzset"), "requires a process-local TZ setting")
    def test_server_local_zone_checks_offsets_on_target_dates(self):
        zone = ZoneInfo("America/Chicago")
        spring_day = date(2026, 3, 8)
        spring = [
            {"start": "2026-03-07T04:00:00Z", "end": "2026-03-07T12:00:00Z", "asleep_hours": 8},
            {"start": "2026-03-08T04:00:00Z", "end": "2026-03-08T12:00:00Z", "asleep_hours": 8},
        ]
        try:
            with patch.dict(os.environ, {"TZ": zone.key}):
                time.tzset()
                self.assertEqual(windows([PRIOR, CURRENT], DAY, None, C), (A, B, C))
                self.assert_window_error(spring, spring_day, None, datetime(2026, 3, 8, 12, tzinfo=UTC), "clock_change")
        finally:
            time.tzset()

    def test_each_window_needs_relative_coverage_and_invalid_bpm_is_missing(self):
        bounds = windows([PRIOR, CURRENT], DAY, UTC, C)
        hourly = {A + hour * HOUR: 80 for hour in range(12)}
        hourly.update({B + hour * HOUR: 60 for hour in range(5)})
        invalid = (True, float("nan"), float("inf"), 301, 0, -10, None)
        missing = [A + hour * HOUR for hour in range(12, 16)] + [B + hour * HOUR for hour in range(5, 8)]
        hourly.update(zip(missing, invalid))

        result = heart_rate_dip(bounds, hourly, UTC)
        self.assertEqual(result["waking"]["mean_bpm"], 80.0)
        self.assertEqual(result["waking"]["observed_hours"], 12)
        self.assertEqual(result["night"]["observed_hours"], 5)
        self.assertIsNone(result["night"]["mean_bpm"])
        self.assertIsNone(result["value"])
        self.assertEqual(result["confidence"], "unavailable")
        self.assertEqual(result["reason"], "insufficient_hourly_coverage")

        hourly[B + 5 * HOUR] = 60
        result = heart_rate_dip(bounds, hourly, UTC)
        self.assertEqual(result["night"]["observed_hours"], 6)
        self.assertEqual(result["value"], 25.0)

    def test_each_window_needs_absolute_coverage_even_with_all_hours_observed(self):
        end = datetime(2026, 1, 1, 9, tzinfo=UTC)
        prior = {"start": "2025-12-31T15:00:00Z", "end": "2025-12-31T23:00:00Z", "asleep_hours": 8}
        current = {"start": "2026-01-01T06:00:00Z", "end": end.isoformat(), "asleep_hours": 3}
        bounds = windows([prior, current], end.date(), UTC, end)
        hourly = {bounds[0] + hour * HOUR: 70 for hour in range(10)}
        result = heart_rate_dip(bounds, hourly, UTC)
        self.assertEqual((result["waking"]["observed_hours"], result["night"]["observed_hours"]), (7, 3))
        self.assertIsNone(result["waking"]["mean_bpm"])
        self.assertIsNone(result["night"]["mean_bpm"])
        self.assertIsNone(result["value"])

    def test_extreme_finite_inputs_keep_output_json_finite(self):
        bounds = windows([PRIOR, CURRENT], DAY, UTC, C)
        hourly = {A + hour * HOUR: 5e-324 for hour in range(16)}
        hourly.update({B + hour * HOUR: 300 for hour in range(8)})
        result = heart_rate_dip(bounds, hourly, UTC)
        self.assertIsNone(result["value"])
        json.dumps(result, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
