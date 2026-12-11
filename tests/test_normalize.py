from datetime import date, timezone
import unittest
from zoneinfo import ZoneInfo

from health_analytics.normalize import normalize


FIRST = date(2026, 3, 7)
DAY = date(2026, 3, 8)
DEVICE_ZONE = ZoneInfo("America/Chicago")
FIRST_BUCKET = {"start": "2026-03-07T06:00:00Z", "end": "2026-03-08T06:00:00Z"}
DAY_BUCKET = {"start": "2026-03-08T06:00:00Z", "end": "2026-03-09T05:00:00Z"}


def summary(**fields):
    return {"time_zone": DEVICE_ZONE.key, "interval": "day", **fields}


class NormalizeTests(unittest.TestCase):
    def test_daily_series_uses_device_calendar_and_requested_fields(self):
        payload = summary(
            buckets=[FIRST_BUCKET, DAY_BUCKET],
            metrics={
                "steps": {"unit": "steps", "total": 2_500, "series": [2_500, 0]},
                "active_energy": {"unit": "kcal", "total": 250, "series": [250, None]},
                "exercise_minutes": {"unit": "min", "series": [0, 30]},
                "heart_rate_variability": {"unit": "ms", "average": 150, "series": [None, 32]},
                "resting_heart_rate": {"unit": "bpm", "series": [65, 64]},
                "respiratory_rate": {"unit": "breaths/min", "series": [None, 15.2]},
                "vo2_max": {"unit": "ml/kg/min", "series": [None, 42.5]},
                "wrist_temperature": {"unit": "°C", "series": [None, 34.7]},
                "weight": {"unit": "kg", "series": [65, 65]},
            },
            workouts=[{"start": DAY_BUCKET["start"], "duration_minutes": 10}],
        )
        rows, workouts, flags = normalize(payload, list(payload["metrics"]), DAY, DAY, timezone.utc)
        self.assertEqual(rows, {DAY: {
            "steps": 0.0, "exercise_minutes": 30.0, "heart_rate_variability": 32.0,
            "resting_heart_rate": 64.0, "respiratory_rate": 15.2, "vo2_max": 42.5,
            "wrist_temperature": 34.7,
        }})
        self.assertEqual(workouts, {"count": None, "truncated": None, "items": [], "flags": []})
        self.assertEqual(flags, ["time_zone_mismatch"])

    def test_rejects_duplicate_dates_and_misaligned_series(self):
        payload = summary(
            buckets=[FIRST_BUCKET, FIRST_BUCKET, {"start": "bad", "end": None}, DAY_BUCKET],
            metrics={
                "steps": {"unit": "steps", "series": [10, 20, 30, 40]},
                "active_energy": {"unit": "kcal", "series": [1, 2, 3]},
                "exercise_minutes": {"unit": "seconds", "series": [0, 0, 0, 12]},
            },
        )
        rows, _, flags = normalize(payload, list(payload["metrics"]), FIRST, DAY, DEVICE_ZONE)
        self.assertEqual(rows, {DAY: {"steps": 40.0}})
        self.assertEqual(flags, [
            "duplicate_bucket_date", "invalid_bucket_bounds", "invalid_metric_unit", "invalid_series_length",
        ])

    def test_numeric_validation_preserves_only_legitimate_zero(self):
        payload = summary(
            buckets=[FIRST_BUCKET, DAY_BUCKET],
            metrics={
                "steps": {"unit": "steps", "series": [True, 0]},
                "active_energy": {"unit": "kcal", "series": [float("inf"), 10**500]},
                "exercise_minutes": {"unit": "min", "series": ["2", -1]},
                "heart_rate_variability": {"unit": "ms", "series": [float("nan"), 0]},
                "resting_heart_rate": {"unit": "bpm", "series": [301, 57]},
                "vo2_max": {"unit": "ml/kg/min", "series": [None, {"average": 55}]},
            },
        )
        rows, _, flags = normalize(payload, list(payload["metrics"]), FIRST, DAY, DEVICE_ZONE)
        self.assertEqual(rows, {DAY: {"steps": 0.0, "resting_heart_rate": 57.0}})
        self.assertEqual(flags, ["invalid_metric_value"])

    def test_non_daily_or_empty_buckets_do_not_supply_values(self):
        metrics = {"steps": {"unit": "steps", "series": [20]}}
        for payload, code in (
            (summary(interval="week", buckets=[DAY_BUCKET], metrics=metrics), "unsupported_interval"),
            (summary(buckets=[], metrics=metrics), "invalid_series_length"),
            (summary(buckets=[{**DAY_BUCKET, "end": "2026-03-10T05:00:00Z"}], metrics=metrics),
             "unsupported_interval"),
        ):
            with self.subTest(code=code):
                rows, _, flags = normalize(payload, ["steps"], FIRST, DAY, DEVICE_ZONE)
                self.assertEqual(rows, {})
                self.assertIn(code, flags)

    def test_partial_bucket_requires_matching_end_and_final_target_day(self):
        end = "2026-03-08T15:20:00Z"
        partial = {**DAY_BUCKET, "end": end}
        metrics = {"steps": {"unit": "steps", "series": [20, 15]}}
        payload = summary(end=end, buckets=[FIRST_BUCKET, partial], metrics=metrics)
        rows, _, flags = normalize(payload, ["steps"], FIRST, DAY, DEVICE_ZONE)
        self.assertEqual(rows, {FIRST: {"steps": 20.0}, DAY: {"steps": 15.0}})
        self.assertEqual(flags, ["partial_day_bucket"])

        rows, _, flags = normalize({**payload, "end": DAY_BUCKET["end"]}, ["steps"], FIRST, DAY, DEVICE_ZONE)
        self.assertEqual(rows, {FIRST: {"steps": 20.0}})
        self.assertNotIn("partial_day_bucket", flags)

        rows, _, flags = normalize(payload, ["steps"], FIRST, date(2026, 3, 9), DEVICE_ZONE)
        self.assertEqual(rows, {FIRST: {"steps": 20.0}})
        self.assertNotIn("partial_day_bucket", flags)

        rows, _, flags = normalize({**payload, "buckets": [partial, FIRST_BUCKET]}, ["steps"], FIRST, DAY, DEVICE_ZONE)
        self.assertEqual(rows, {FIRST: {"steps": 15.0}})
        self.assertNotIn("partial_day_bucket", flags)

    def test_sleep_uses_wake_day_and_keeps_stages_separate(self):
        night = {
            "start": "2026-03-08T04:30:30Z", "end": "2026-03-08T13:00:45Z",
            "asleep_hours": 6.5, "in_bed_hours": 7.5, "awake_hours": 0,
            "deep_hours": 1, "core_hours": 4, "rem_hours": 1.25, "unspecified_hours": 0.25,
            "source": "synthetic source",
        }
        for payload in (summary(sleep={"nights": [night]}), summary(metrics={"sleep": {"nights": [night]}})):
            with self.subTest(payload_location=list(payload)):
                rows, _, flags = normalize(payload, ["sleep"], FIRST, DAY, DEVICE_ZONE)
                self.assertEqual(rows, {DAY: {
                    "sleep": 6.5, "in_bed": 7.5, "awake": 0.0, "deep": 1.0,
                    "core": 4.0, "rem": 1.25, "night_start_min": 1_350.5, "night_end_min": 480.75,
                }})
                self.assertEqual(flags, ["sleep_stages_partial"])

    def test_sleep_rejects_whole_night_with_invalid_interval(self):
        night = {
            "start": "2026-03-08T11:00:00Z", "end": "2026-03-08T12:00:00Z",
            "asleep_hours": 1.05, "awake_hours": 0,
        }
        for changes in (
            {"start": "bad"},
            {"start": None},
            {"start": night["end"]},
            {"start": "2026-03-08T13:00:00Z"},
            {"start": "2026-03-07T11:59:59Z"},
            {"asleep_hours": 1.051},
            {"asleep_hours": 25},
        ):
            with self.subTest(changes=changes):
                payload = summary(sleep={"nights": [{**night, **changes}]})
                rows, _, flags = normalize(payload, ["sleep"], FIRST, DAY, DEVICE_ZONE)
                self.assertEqual(rows, {})
                self.assertEqual(flags, ["invalid_sleep_bounds"])

        prior = {"end": "2026-03-07T12:00:00Z", "deep_hours": 2}
        payload = summary(sleep={"asleep_hours": 12, "nights": [prior, {**night, "start": "bad"}, night]})
        rows, _, flags = normalize(payload, ["sleep"], FIRST, DAY, DEVICE_ZONE)
        self.assertEqual(rows, {
            FIRST: {"deep": 2.0},
            DAY: {"sleep": 1.05, "awake": 0.0, "night_start_min": 360.0, "night_end_min": 420.0},
        })
        self.assertEqual(flags, ["invalid_sleep_bounds", "sleep_stages_partial", "sleep_stages_unavailable"])

        payload["sleep"]["nights"] = [night, night]
        rows, _, flags = normalize(payload, ["sleep"], FIRST, DAY, DEVICE_ZONE)
        self.assertEqual(rows, {})
        self.assertEqual(flags, ["duplicate_sleep_date"])

    def test_sleep_stage_quality_preserves_total_without_false_zeroes(self):
        base = {"end": "2026-03-08T12:00:00Z", "asleep_hours": 6, "deep_hours": 0, "core_hours": 5, "rem_hours": 1}
        for has_stages, changes, expected, expected_flags in (
            (False, {}, {}, ["sleep_stages_unavailable"]),
            (True, {"core_hours": 0, "rem_hours": 0, "unspecified_hours": 6}, {}, ["sleep_stages_unavailable"]),
            (True, {"unspecified_hours": 0.051}, {}, ["sleep_stages_inconsistent"]),
            (True, {"rem_hours": 25}, {}, ["invalid_sleep_value", "sleep_stages_inconsistent"]),
            (True, {"rem_hours": None}, {"core": 5.0}, ["sleep_stages_partial"]),
            (True, {"rem_hours": 0.5, "unspecified_hours": 0.5}, {"core": 5.0, "rem": 0.5}, ["sleep_stages_partial"]),
            (True, {"rem_hours": 0.5}, {"core": 5.0, "rem": 0.5}, ["sleep_stages_partial"]),
            (True, {"rem_hours": 1.05}, {"deep": 0.0, "core": 5.0, "rem": 1.05}, []),
        ):
            with self.subTest(has_stages=has_stages, changes=changes):
                payload = summary(sleep={"has_stages": has_stages, "nights": [{**base, **changes}]})
                rows, _, flags = normalize(payload, ["sleep"], FIRST, DAY, DEVICE_ZONE)
                self.assertEqual(rows, {DAY: {"sleep": 6.0, **expected}})
                self.assertEqual(flags, expected_flags)

    def test_summary_cutoff_bounds_buckets_nights_and_workouts_by_instant(self):
        day = date(2026, 11, 1)
        cutoff = "2026-11-01T01:20:00-06:00"
        earlier = "2026-11-01T01:50:00-05:00"
        equal = "2026-11-01T07:20:00Z"
        later = "2026-11-01T01:30:00-06:00"
        metrics = ["steps", "sleep", "workouts"]
        payload = summary(
            end=cutoff,
            metrics={"steps": {"unit": "steps", "series": [20]}},
            sleep={"has_stages": False, "nights": [
                {"start": earlier, "end": later, "asleep_hours": 0.6},
                {"start": earlier, "end": equal, "asleep_hours": 0.5},
            ]},
            workouts=[
                {"start": earlier, "end": later, "duration_minutes": 40},
                {"start": equal, "duration_minutes": 10},
                {"start": later, "duration_minutes": 20},
            ],
        )
        sleep_row = {"sleep": 0.5, "night_start_min": 110.0, "night_end_min": 80.0}
        flags = ["invalid_sleep_bounds", "invalid_workout_bounds", "sleep_stages_unavailable"]
        for bucket_end, expected_row, bucket_flag in (
            (equal, {**sleep_row, "steps": 20.0}, "partial_day_bucket"),
            (later, sleep_row, "invalid_bucket_bounds"),
            ("2026-11-02T00:00:00-06:00", sleep_row, "invalid_bucket_bounds"),
        ):
            with self.subTest(bucket_end=bucket_end):
                payload["buckets"] = [{"start": "2026-11-01T00:00:00-05:00", "end": bucket_end}]
                rows, workouts, actual_flags = normalize(payload, metrics, day, day, DEVICE_ZONE)
                self.assertEqual(rows, {day: expected_row})
                self.assertEqual(workouts["count"], 1)
                self.assertEqual(workouts["items"][0]["duration_minutes"], 40.0)
                self.assertEqual(workouts["flags"], ["invalid_workout_bounds"])
                self.assertEqual(actual_flags, sorted([*flags, bucket_flag]))

        rows, workouts, flags = normalize({**payload, "end": "bad"}, metrics, day, day, DEVICE_ZONE)
        self.assertEqual(rows, {})
        self.assertIsNone(workouts["count"])
        self.assertEqual(workouts["items"], [])
        self.assertEqual(flags, ["invalid_summary_end"])

    def test_workouts_uses_exact_fields_and_omits_private_fields(self):
        prior = {"start": "2026-03-08T04:00:00Z", "duration_minutes": 15}
        run = {
            "start": "2026-03-08T14:00:00Z", "end": "2026-03-08T14:30:00Z",
            "activity_type": "running", "duration_minutes": 30, "effort_score": 6, "estimated_effort_score": 8,
            "statistics": {"heart_rate_bpm": {"average": 140, "maximum": 180, "minimum": 100}, "active_energy_kcal": 250},
            "workout_id": "synthetic identifier", "source": "synthetic source", "name": "synthetic description",
        }
        other = {
            "start": "2026-03-09T02:00:00Z", "end": "2026-03-09T02:20:00Z", "duration_minutes": 20,
            "activity_type": "arbitrary free text", "estimated_effort_score": 4,
            "statistics": {"heart_rate_bpm": {"average": 150, "maximum": 130}},
        }
        rows, workouts, flags = normalize(
            summary(workouts=[other, run, prior], workouts_count=4), ["workouts"], FIRST, DAY, DEVICE_ZONE,
        )
        self.assertEqual(rows, {})
        self.assertEqual(workouts, {
            "count": 2,
            "truncated": True,
            "items": [
                {"activity_type": None, "duration_minutes": 20.0, "mean_heart_rate_bpm": None,
                 "peak_heart_rate_bpm": None, "effort_score": 4.0, "effort_au": 80.0, "effort_source": "estimated"},
                {"activity_type": "running", "duration_minutes": 30.0, "mean_heart_rate_bpm": 140.0,
                 "peak_heart_rate_bpm": 180.0, "effort_score": 6.0, "effort_au": 180.0, "effort_source": "reported"},
            ],
            "flags": ["invalid_workout_heart_rate", "unknown_workout_activity", "workouts_truncated"],
        })
        self.assertEqual(flags, workouts["flags"])

    def test_workouts_zero_count_and_unknown_count_are_distinct(self):
        _, unknown, _ = normalize(summary(workouts=None), ["workouts"], DAY, DAY, DEVICE_ZONE)
        _, empty, _ = normalize(summary(workouts=[], workouts_count=0), ["workouts"], DAY, DAY, DEVICE_ZONE)
        _, malformed, flags = normalize(summary(workouts=[{}]), ["workouts"], DAY, DAY, DEVICE_ZONE)
        self.assertIsNone(unknown["count"])
        self.assertEqual(empty["count"], 0)
        self.assertFalse(empty["truncated"])
        self.assertIsNone(malformed["count"])
        self.assertEqual(flags, ["invalid_workout_date"])

    def test_workout_cap_and_invalid_effort(self):
        workout = {
            "start": "2026-03-08T14:00:00Z", "duration_minutes": 30, "effort_score": 11,
            "estimated_effort_score": True, "statistics": {"heart_rate_bpm": {"average": 0, "maximum": 190}},
        }
        _, workouts, flags = normalize(
            summary(workouts=[workout] * 60, workouts_count=60), ["workouts"], DAY, DAY, DEVICE_ZONE,
        )
        self.assertEqual(workouts["count"], 60)
        self.assertIsNone(workouts["truncated"])
        self.assertIsNone(workouts["items"][0]["effort_au"])
        self.assertEqual(workouts["items"][0]["peak_heart_rate_bpm"], 190.0)
        self.assertEqual(flags, ["invalid_workout_effort", "invalid_workout_heart_rate", "workouts_maybe_truncated"])
