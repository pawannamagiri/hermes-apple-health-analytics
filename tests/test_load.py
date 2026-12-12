import json
import unittest
from datetime import date, datetime, time, timedelta, timezone
from math import exp

from health_analytics.conduit import _workout_summary
from health_analytics.load import cardio_load
from health_analytics.normalize import _normalize_sessions


DAY = date(2025, 1, 31)
MAX_HR = 180.0


def ago(days):
    return DAY - timedelta(days=days)


def resting_rows(resting_hr=60.0, count=14):
    return {ago(offset): {"resting_heart_rate": resting_hr} for offset in range(1, count + 1)}


def workout(minutes=30.0, mean=120.0, peak=None):
    return {
        "activity_type": "running",
        "duration_minutes": minutes,
        "mean_heart_rate_bpm": mean,
        "peak_heart_rate_bpm": peak,
    }


class CardioLoadTests(unittest.TestCase):
    def test_hrr_uses_one_prior_median_and_disjoint_calendar_windows(self):
        rows = {ago(offset): {"resting_heart_rate": 55.0} for offset in range(7, 14)}
        rows.update({ago(offset): {"resting_heart_rate": 65.0} for offset in (*range(14, 20), 28)})
        for offset, invalid in enumerate((0, -1, True, "60", float("nan"), float("inf")), 1):
            rows[ago(offset)] = {"resting_heart_rate": invalid}
        for offset in (-1, 0, 29):
            rows[ago(offset)] = {"resting_heart_rate": 90.0}
        sessions = {
            DAY: [workout()],
            ago(6): [workout(minutes=40.0, mean=150.0, peak=150.0)],
            ago(7): [workout(mean=180.0, peak=180.0)],
            ago(27): [workout(minutes=60.0)],
            ago(28): [workout(minutes=500.0)],
            ago(29): [workout(minutes=500.0)],
            ago(-1): [workout(minutes=500.0)],
        }

        result = cardio_load(rows, sessions, DAY, MAX_HR)
        self.assertEqual(result["method"], "hrr_minutes")
        self.assertEqual(result["unit"], "HRR-min")
        self.assertEqual(result["reference"], {
            "resting_heart_rate_bpm": 60.0,
            "max_hr_bpm": MAX_HR,
            "prior_n": 14,
            "source": "prior_28d_median",
        })
        self.assertEqual(result["confidence"], "limited")
        self.assertEqual(result["items"], [dict(workout(), hrr_fraction=0.5, load=15.0, reason=None)])
        self.assertEqual(result["total"], 15.0)
        self.assertEqual(result["comparison_7d_vs_prior_21d"], {
            "unit": "HRR-min/week",
            "recent_7d": {"total": 45.0, "per_week": 45.0, "session_n": 2, "scored_n": 2, "reason": None},
            "prior_21d": {"total": 60.0, "per_week": 20.0, "session_n": 2, "scored_n": 2, "reason": None},
            "delta": 25.0,
        })

    def test_banister_curves_use_explicit_coefficients_and_round_after_summing(self):
        rows = resting_rows()
        for curve, a, b in (("banister_male", 0.64, 1.92), ("banister_female", 0.86, 1.67)):
            with self.subTest(curve=curve):
                result = cardio_load(rows, {DAY: [workout()]}, DAY, MAX_HR, curve)
                self.assertEqual(result["method"], curve)
                self.assertEqual(result["unit"], "AU")
                self.assertEqual(result["total"], round(30.0 * 0.5 * a * exp(b * 0.5), 4))

        minute = 0.00008
        result = cardio_load(rows, {DAY: [workout(minutes=minute)] * 2}, DAY, MAX_HR)
        self.assertEqual([item["load"] for item in result["items"]], [0.0, 0.0])
        self.assertEqual(result["total"], 0.0001)
        with self.assertRaises(ValueError):
            cardio_load(rows, {}, DAY, MAX_HR, "automatic")

    def test_invalid_session_suppresses_only_totals_that_include_it(self):
        cases = (
            ({"minutes": None}, "invalid_duration"),
            ({"minutes": 0}, "invalid_duration"),
            ({"minutes": -1}, "invalid_duration"),
            ({"minutes": "30"}, "invalid_duration"),
            ({"minutes": float("inf")}, "invalid_duration"),
            ({"mean": None}, "missing_mean_hr"),
            ({"mean": float("nan")}, "invalid_mean_hr"),
            ({"mean": 60}, "mean_hr_at_or_below_resting"),
            ({"mean": 59}, "mean_hr_at_or_below_resting"),
            ({"mean": 181}, "mean_hr_above_max"),
            ({"peak": 119}, "invalid_peak_hr"),
            ({"peak": 181}, "invalid_peak_hr"),
            ({"peak": float("inf")}, "invalid_peak_hr"),
        )
        for fields, reason in cases:
            with self.subTest(fields=fields):
                bad_item = dict(workout(**fields), effort_au=300.0)
                sessions = {DAY: [workout(), bad_item], ago(7): [workout()]}
                result = cardio_load(resting_rows(), sessions, DAY, MAX_HR)
                self.assertIsNone(result["total"])
                self.assertEqual(result["reason"], "unscored_workouts")
                self.assertEqual(result["items"][0]["load"], 15.0)
                self.assertIsNone(result["items"][1]["load"])
                self.assertEqual(result["items"][1]["reason"], reason)
                self.assertNotIn("effort_au", result["items"][1])
                comparison = result["comparison_7d_vs_prior_21d"]
                self.assertEqual(comparison["recent_7d"], {
                    "total": None, "per_week": None, "session_n": 2, "scored_n": 1, "reason": "unscored_workouts",
                })
                self.assertEqual(comparison["prior_21d"]["per_week"], 5.0)
                self.assertIsNone(comparison["delta"])
                json.dumps(result, allow_nan=False)

    def test_connector_sessions_validate_elapsed_time_and_supplied_peak(self):
        def wire_session(day, hour, minutes, elapsed_seconds, peak, conduit):
            start = datetime.combine(day, time(hour), timezone.utc)
            session = {
                "start": start.isoformat(),
                "end": (start + timedelta(seconds=elapsed_seconds)).isoformat(),
            }
            if conduit:
                return dict(session, activity="running", duration_min=minutes, avg_heart_rate=120, **peak)
            return dict(session, activity_type="running", duration_minutes=minutes, statistics={
                "heart_rate_bpm": {"average": 120, **peak},
            })

        cutoff = datetime.combine(DAY + timedelta(days=1), time.min, timezone.utc)
        for conduit in (False, True):
            peak_key = "max_heart_rate" if conduit else "maximum"
            cases = [
                (30 * 60 - 31, {}, "invalid_duration", "invalid_workout_duration"),
                (30 * 60 - 30, {}, None, None),
                (40 * 60, {peak_key: None}, None, None),
            ]
            cases.extend(
                (30 * 60, {peak_key: value}, "invalid_peak_hr", "invalid_workout_heart_rate")
                for value in (0, 301, "180", float("nan"), float("inf"))
            )
            for elapsed, peak, reason, flag in cases:
                with self.subTest(conduit=conduit, elapsed=elapsed, peak=peak):
                    entries = [
                        wire_session(DAY, 9, 30, 1800, {}, conduit),
                        wire_session(DAY, 10, 30, elapsed, peak, conduit),
                        wire_session(ago(7), 9, 12, 1800, {}, conduit),
                    ]
                    flags = set()
                    sessions, complete = _normalize_sessions(
                        entries, ago(28), DAY, timezone.utc, cutoff, flags,
                        adapt=_workout_summary if conduit else None,
                    )
                    result = cardio_load(resting_rows(), sessions, DAY, MAX_HR, complete=complete)
                    self.assertEqual(flags, {flag} if flag else set())
                    self.assertEqual([item["reason"] for item in result["items"]], [None, reason])
                    self.assertEqual([item["load"] for item in result["items"]], [15.0, None if reason else 15.0])
                    self.assertEqual(result["total"], None if reason else 30.0)
                    comparison = result["comparison_7d_vs_prior_21d"]
                    self.assertEqual(comparison["recent_7d"]["total"], result["total"])
                    self.assertEqual(comparison["prior_21d"]["per_week"], 2.0)
                    json.dumps(result, allow_nan=False)

    def test_connector_sessions_distinguish_reference_days_from_out_of_request_starts(self):
        cutoff = datetime.combine(DAY + timedelta(days=1), time.min, timezone.utc)
        for offset, expected_total, expected_flags in (
            (28, 15.0, set()),
            (29, None, {"invalid_workout_bounds"}),
            (-1, None, {"invalid_workout_bounds"}),
        ):
            with self.subTest(workout_day=ago(offset)):
                entries = [
                    {
                        "start": datetime.combine(day, time(9), timezone.utc).isoformat(),
                        "duration_minutes": 30,
                        "statistics": {"heart_rate_bpm": {"average": 120}},
                    }
                    for day in (DAY, ago(offset))
                ]
                flags = set()
                sessions, complete = _normalize_sessions(
                    entries, ago(28), DAY, timezone.utc, cutoff, flags,
                    session_window=(ago(27), DAY),
                )
                self.assertEqual(set(sessions), {DAY})
                self.assertEqual(flags, expected_flags)
                self.assertEqual(complete, not expected_flags)
                result = cardio_load(resting_rows(), sessions, DAY, MAX_HR, complete=complete)
                self.assertEqual(result["total"], expected_total)

    def test_reference_requires_fourteen_positive_readings_and_room_below_max(self):
        for rows, count, reason in (
            (resting_rows(count=13), 13, "insufficient_rhr_history"),
            (resting_rows(resting_hr=MAX_HR), 14, "invalid_rhr_reference"),
        ):
            with self.subTest(reason=reason):
                result = cardio_load(rows, {DAY: [workout()]}, DAY, MAX_HR)
                self.assertEqual(result["reference"]["prior_n"], count)
                self.assertIsNone(result["reference"]["resting_heart_rate_bpm"])
                self.assertIsNone(result["reference"]["source"])
                self.assertEqual(result["confidence"], "unavailable")
                self.assertIn(reason, result["flags"])
                self.assertEqual(result["items"][0]["reason"], reason)
                self.assertIsNone(result["total"])

    def test_empty_unknown_and_incomplete_lists_never_imply_rest(self):
        rows = resting_rows()
        for sessions, complete, reason, count in (
            ({}, True, "no_recorded_workouts", 0),
            (None, True, "workouts_unknown", None),
            ({DAY: [workout()], ago(7): [workout()]}, False, "workouts_incomplete", 1),
        ):
            with self.subTest(reason=reason):
                result = cardio_load(rows, sessions, DAY, MAX_HR, complete=complete)
                self.assertEqual(result["reason"], reason)
                self.assertIsNone(result["total"])
                if complete:
                    self.assertEqual(result["items"], [])
                    self.assertEqual(result["confidence"], "unavailable")
                else:
                    self.assertEqual(result["items"][0]["load"], 15.0)
                    self.assertEqual(result["confidence"], "limited")
                comparison = result["comparison_7d_vs_prior_21d"]
                self.assertIsNone(comparison["delta"])
                for key in ("recent_7d", "prior_21d"):
                    self.assertEqual(comparison[key], {
                        "total": None, "per_week": None, "session_n": count, "scored_n": count, "reason": reason,
                    })
