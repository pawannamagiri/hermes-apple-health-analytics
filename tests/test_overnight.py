import json
import unittest
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from health_analytics.mobile import AnalyticsError
from health_analytics.overnight import overnight, overnight_windows


HOUR = timedelta(hours=1)
DAY = date(2026, 2, 1)
WAKE = datetime(2026, 2, 1, 7, tzinfo=UTC)


def _bounds(offset=0):
    end = WAKE - timedelta(days=offset)
    return end - 8 * HOUR, end


def _night(start, end, asleep=8):
    return {"start": start.isoformat(), "end": end.isoformat(), "asleep_hours": asleep}


def _sample(start, seconds, value):
    return start, start + timedelta(seconds=seconds), value


class OvernightTests(unittest.TestCase):
    def assert_unavailable(self, nights, cutoff=WAKE, *, day=DAY, zone=UTC):
        with self.assertRaises(AnalyticsError) as raised:
            overnight_windows(nights, day, zone, cutoff)
        self.assertEqual((raised.exception.code, raised.exception.status),
                         ("sleep_windows_unavailable", "unavailable"))

    def test_windows_keep_only_unambiguous_eligible_dates(self):
        start, end = _bounds()
        current = _night(start, end, 5.6)
        floor = _night(*_bounds(28), 8.05)
        _, overlap_end = _bounds(4)
        overlap = _night(overlap_end - HOUR, overlap_end + 19 * HOUR, 15)
        duplicate = _night(*_bounds(2))
        nights = [
            None, {"end": "invalid"}, current, floor, duplicate,
            {**duplicate, "start": "invalid"}, _night(*_bounds(4)), overlap,
            _night(*_bounds(7), 5.5999), _night(*_bounds(8), 8.0501),
            _night(*_bounds(29)), _night(*_bounds(-1)),
        ]
        expected = {DAY: (start, end), DAY - timedelta(days=28): _bounds(28)}
        self.assertEqual(overnight_windows(nights, DAY, UTC, end), expected)
        self.assertEqual(overnight_windows(nights[::-1], DAY, UTC, end), expected)

        prior_start = start - 24 * HOUR
        touching = _night(prior_start, start, 24)
        self.assertEqual(overnight_windows([current, touching], DAY, UTC, end), {
            DAY: (start, end), start.date(): (prior_start, start),
        })
        for bad in (0, True, float("nan"), float("inf"), 25, 8.0501, 5.5999):
            with self.subTest(asleep=bad):
                self.assert_unavailable([{**current, "asleep_hours": bad}])
        for bad_night in (
            _night(start - 17 * HOUR, end), _night(end, end),
            {**current, "start": start.replace(tzinfo=None).isoformat()},
        ):
            self.assert_unavailable([bad_night])
        self.assert_unavailable([current, {**current, "start": None}])
        self.assert_unavailable([current, _night(prior_start + HOUR, start + HOUR, 24)])
        self.assert_unavailable([current], cutoff=end - timedelta(microseconds=1))

    def test_offset_changes_and_datetime_limits(self):
        zone = ZoneInfo("America/Chicago")
        nights = [
            {"start": "2026-03-06T22:00:00-06:00", "end": "2026-03-07T06:00:00-06:00", "asleep_hours": 8},
            {"start": "2026-03-07T22:00:00-06:00", "end": "2026-03-08T07:00:00-05:00", "asleep_hours": 8},
            {"start": "2026-03-09T22:00:00-05:00", "end": "2026-03-10T06:00:00-05:00", "asleep_hours": 8},
        ]
        cutoff = datetime(2026, 3, 10, 11, tzinfo=UTC)
        windows = overnight_windows(nights, cutoff.date(), zone, cutoff)
        self.assertEqual(windows.keys(), {date(2026, 3, 7), date(2026, 3, 10)})
        self.assert_unavailable(nights, cutoff, day=date(2026, 3, 8), zone=zone)
        self.assert_unavailable([_night(*_bounds())], datetime.fromisoformat("9999-12-31T23:59:59-01:00"))

        earliest = datetime.min.replace(tzinfo=UTC)
        self.assert_unavailable([_night(earliest, earliest + HOUR, 1)], earliest + HOUR, day=date.min)
        latest = datetime.max.replace(tzinfo=UTC)
        windows = overnight_windows([_night(latest - timedelta(minutes=5), latest, 0.08)], date.max, UTC, latest)
        result = overnight(windows, date.max, UTC, {}, {})
        self.assertEqual(result["confidence"], "unavailable")
        self.assertEqual(result["heart_rate"]["eligible_hours"], 0)

    def test_full_local_hours_and_current_coverage_gates(self):
        zone = ZoneInfo("Asia/Kathmandu")
        start = datetime(2026, 1, 31, 23, 20, tzinfo=zone).astimezone(UTC)
        end = datetime(2026, 2, 1, 6, 40, tzinfo=zone).astimezone(UTC)
        windows = overnight_windows([_night(start, end, 7)], DAY, zone, end)
        first = start + timedelta(minutes=40)
        hours = [first + i * HOUR for i in range(6)]
        partial = {first - HOUR: 100, first + 6 * HOUR: 200, first + HOUR / 2: 250}
        hr = {**partial, **dict.fromkeys(hours[:4], 60)}
        hrv = {**partial, **dict(zip(hours, (20, 30, 40, 0, True, float("inf"))))}
        result = overnight(windows, DAY, zone, hr, hrv)
        self.assertEqual(result["confidence"], "unavailable")
        self.assertEqual(result["heart_rate"], {
            "unit": "bpm", "method": "full_hour_means", "value": None,
            "observed_hours": 4, "eligible_hours": 6, "prior_n": 0, "median": None, "delta": None,
        })
        self.assertEqual(result["hrv_sdnn"], {
            "unit": "ms", "method": "hourly_median", "value": None,
            "observed_n": 3, "both_halves": False, "prior_n": 0, "median": None, "delta": None,
        })

        two_halves = overnight(windows, DAY, zone, {}, {hours[0]: 20, hours[-1]: 40})["hrv_sdnn"]
        self.assertEqual((two_halves["observed_n"], two_halves["both_halves"], two_halves["value"]), (2, True, None))
        hr[hours[4]], hrv[hours[-1]] = 60, 1000
        result = overnight(windows, DAY, zone, hr, hrv)
        self.assertEqual(result["confidence"], "limited")
        self.assertEqual(result["heart_rate"]["value"], 60)
        self.assertEqual((result["hrv_sdnn"]["value"], result["hrv_sdnn"]["both_halves"]), (35, True))

    def test_prior_medians_are_independent_and_deltas_use_full_precision(self):
        offsets = [0, *range(2, 29, 2), 29, -1]
        windows = {end.date(): (start, end) for start, end in map(_bounds, offsets)}
        hr = {}
        hrv = {}
        for offset in offsets:
            start, _ = _bounds(offset)
            hr.update({start + i * HOUR: 64.12346 if offset == 0 else 60.12344 for i in range(8)})
            if offset != 28:
                hrv.update({start + i * HOUR: 30.12346 if offset == 0 else 33.12344 for i in (0, 1, 7)})
        result = overnight(windows, DAY, UTC, hr, hrv)
        self.assertEqual(result, {
            "kind": "overnight", "score_weight": 0, "confidence": "limited",
            "prior_window_days": 28, "minimum_n": 14,
            "heart_rate": {
                "unit": "bpm", "method": "full_hour_means", "value": 64.1235,
                "observed_hours": 8, "eligible_hours": 8, "prior_n": 14, "median": 60.1234, "delta": 4.0,
            },
            "hrv_sdnn": {
                "unit": "ms", "method": "hourly_median", "value": 30.1235,
                "observed_n": 3, "both_halves": True, "prior_n": 13, "median": None, "delta": None,
            },
        })
        start, _ = _bounds(28)
        hrv.update({start + i * HOUR: 400 for i in (0, 1, 7)})
        for i in range(3):
            del hr[start + i * HOUR]
        result = overnight(windows, DAY, UTC, hr, hrv)
        self.assertEqual((result["heart_rate"]["prior_n"], result["heart_rate"]["median"]), (13, None))
        self.assertEqual((result["hrv_sdnn"]["prior_n"], result["hrv_sdnn"]["delta"]), (14, -3.0))
        json.dumps(result, allow_nan=False)

    def test_samples_use_contained_intervals_and_reject_overlap_per_night(self):
        start, end = _bounds()
        prior_start, prior_end = _bounds(2)
        windows = {DAY: (start, end), prior_end.date(): (prior_start, prior_end)}
        hourly = {start + i * HOUR: 500 for i in (0, 1, 7)}
        first = _sample(start, 45, 10)
        samples = [
            _sample(end - timedelta(seconds=75), 75, 50), first, _sample(first[1], 60, 20),
            _sample(start - timedelta(seconds=1), 60, 200), _sample(end - timedelta(seconds=59), 60, 200),
            _sample(start + HOUR, 44, 200), _sample(start + HOUR, 76, 200),
            *(_sample(start + HOUR, 60, bad) for bad in (0, True, float("inf"), float("nan"), 1001)),
            *(_sample(prior_start + i * HOUR, 60, 30) for i in (0, 1, 7)),
        ]
        hrv = overnight(windows, DAY, UTC, {}, hourly, samples=samples)["hrv_sdnn"]
        self.assertEqual(hrv, {
            "unit": "ms", "method": "sample_median", "value": 20,
            "observed_n": 3, "both_halves": True, "prior_n": 1, "median": None, "delta": None,
        })
        for extra in (first, _sample(start + timedelta(seconds=1), 45, 20)):
            hrv = overnight(windows, DAY, UTC, {}, hourly, samples=[*samples, extra])["hrv_sdnn"]
            self.assertEqual((hrv["value"], hrv["observed_n"], hrv["prior_n"]), (None, 0, 1))
        hrv = overnight(windows, DAY, UTC, {}, hourly, samples=[])["hrv_sdnn"]
        self.assertEqual((hrv["method"], hrv["value"]), ("sample_median", None))
        self.assertEqual(overnight(windows, DAY, UTC, {})["hrv_sdnn"]["method"], "unavailable")

    def test_hrv_requires_at_least_a_quarter_window_between_midpoints(self):
        start, end = _bounds()
        prior_start, prior_end = _bounds(1)
        extra = timedelta(microseconds=1)
        hourly = {
            night_start + hour * HOUR: 40
            for night_start in (start, prior_start) for hour in (2, 3, 4)
        }
        samples = [
            _sample(hour + timedelta(minutes=29, seconds=30), 60, value)
            for hour, value in hourly.items()
        ]

        for inputs in ({"hrv_hourly": hourly}, {"samples": samples}):
            for clustered in (False, True):
                with self.subTest(mode=next(iter(inputs)), clustered=clustered):
                    windows = {DAY: (start, end), prior_end.date(): (prior_start, prior_end)}
                    extended_day = DAY if clustered else prior_end.date()
                    lower, upper = windows[extended_day]
                    windows[extended_day] = (lower, upper + extra)
                    hrv = overnight(windows, DAY, UTC, {}, **inputs)["hrv_sdnn"]
                    self.assertEqual((hrv["observed_n"], hrv["both_halves"]), (3, True))
                    if clustered:
                        self.assertEqual((hrv["value"], hrv["prior_n"], hrv.get("reason")),
                                         (None, 1, "clustered_readings"))
                    else:
                        self.assertEqual((hrv["value"], hrv["prior_n"]), (40, 0))
                        self.assertNotIn("reason", hrv)


if __name__ == "__main__":
    unittest.main()
