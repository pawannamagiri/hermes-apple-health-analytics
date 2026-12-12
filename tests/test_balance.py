import json
import unittest
from datetime import date, timedelta

from health_analytics.balance import balance
from health_analytics.load import cardio_load
from health_analytics.scores import daily


DAY = date(2025, 3, 18)


def ago(days):
    return DAY - timedelta(days=days)


def heart_rows():
    return {ago(i): {"heart_rate_variability": 50, "resting_heart_rate": 60} for i in range(57)}


def workout(minutes=30, heart_rate=120):
    return {"duration_minutes": minutes, "mean_heart_rate_bpm": heart_rate, "activity_type": "running"}


class BalanceTests(unittest.TestCase):
    def test_closed_day_alignment_measured_zero_and_paired_period_comparison(self):
        rows = heart_rows()
        for offset, minutes in ((-1, 999), (0, 999), (1, 60), (7, 40), (8, 14), (28, 0), (29, 999)):
            rows.setdefault(ago(offset), {})["exercise_minutes"] = minutes
        rows[ago(27)]["heart_rate_variability"] = 60
        rows[ago(7)] = {"exercise_minutes": 40}
        rows[ago(6)] = {"active_energy": 600}
        rows[DAY]["resting_heart_rate"] = 58

        result = balance(rows, DAY, sessions={ago(1): [workout()]}, complete=True)
        coverage = result["coverage"]
        self.assertEqual(result["exposure"]["metric"], "exercise_minutes")
        self.assertEqual(result["exposure"]["coverage"], {"n": 4, "expected": 28, "missing": 24})
        self.assertEqual(coverage, {
            "basis_counts": {"hrv_and_rhr": 26},
            "exposure_reasons": {"missing_exercise_minutes": 24},
            "recovery_reasons": {"missing_recovery_signals": 2},
            "rolling_gap_count": 28,
        })

        periods = result["comparison_7d_vs_prior_21d"]
        self.assertEqual(periods["load_unit"], "min/day")
        early, recent = periods["prior_21d"], periods["recent_7d"]
        self.assertEqual(early["exposure_window"], {"start": ago(28).isoformat(), "end": ago(8).isoformat()})
        self.assertEqual(recent["recovery_window"], {"start": ago(6).isoformat(), "end": DAY.isoformat()})
        self.assertEqual((early["load"]["value"], recent["load"]["value"]), (7, 50))
        self.assertEqual(periods["load_delta"], {"value": None, "reason": "insufficient_coverage"})
        self.assertEqual(periods["paired_recovery_delta"]["hrv_and_rhr"], {
            "value": None, "reason": "insufficient_pairs",
        })
        for period, outcome_day in ((early, ago(27)), (recent, DAY)):
            self.assertEqual(period["paired_recovery"]["hrv_and_rhr"], {
                "n": 1, "median": daily("recovery", rows, outcome_day)["score"], "reason": None,
            })

        for offset in (*range(2, 4), *range(9, 18)):
            rows[ago(offset)]["exercise_minutes"] = 0
        periods = balance(rows, DAY)["comparison_7d_vs_prior_21d"]
        self.assertAlmostEqual(periods["load_delta"]["value"], 100 / 4 - 14 / 11, delta=0.0001)
        self.assertEqual(periods["paired_recovery_delta"]["hrv_and_rhr"]["reason"], "insufficient_pairs")

        for offset in (4, 18):
            rows[ago(offset)]["exercise_minutes"] = 0
        periods = balance(rows, DAY)["comparison_7d_vs_prior_21d"]
        self.assertEqual(periods["paired_recovery_delta"]["hrv_and_rhr"], {"value": 0, "reason": None})

    def test_rolling_exercise_requires_six_extra_dates_and_every_day_of_each_window(self):
        rows = heart_rows()
        for offset in range(1, 35):
            rows[ago(offset)]["exercise_minutes"] = 34 - offset
        del rows[ago(13)]["exercise_minutes"]
        for i in range(28):
            rows[ago(27 - i)]["resting_heart_rate"] = 60 - i * i / 200

        result = balance(rows, DAY)
        accumulation = result["activity_accumulation"]
        self.assertEqual(accumulation["window_days"], 7)
        self.assertEqual(accumulation["coverage"], {"n": 21, "expected": 28, "missing": 7})
        self.assertEqual(result["coverage"]["rolling_gap_count"], 7)
        paired = accumulation["association"]["by_basis"]["hrv_and_rhr"]
        self.assertEqual((paired["coverage"]["n"], paired["quality"], paired["rho"]), (21, "ok", 1.0))

        del rows[ago(34)]["exercise_minutes"]
        result = balance(rows, DAY)
        self.assertEqual(result["coverage"]["exposure_reasons"], {"missing_exercise_minutes": 1})
        self.assertEqual(result["coverage"]["rolling_gap_count"], 8)

        for offset in range(1, 35):
            rows[ago(offset)]["exercise_minutes"] = 60 if offset == 34 else 0
        result = balance(rows, DAY)
        self.assertEqual(result["coverage"]["rolling_gap_count"], 0)
        daily_association = result["association"]["by_basis"]["hrv_and_rhr"]
        rolling_association = result["activity_accumulation"]["association"]["by_basis"]["hrv_and_rhr"]
        self.assertEqual(daily_association["quality"], "constant_values")
        self.assertLess(rolling_association["rho"], 0)

    def test_spearman_uses_ties_minimum_pairs_and_variance_within_each_basis(self):
        rows = heart_rows()
        activity = [1, 1, 2, 2, 3, 3, 4, 4, 5, 5]
        recovery = [3, 1, 1, 2, 3, 2, 4, 5, 4, 5]
        for i in range(28):
            exposure, outcome = rows[ago(28 - i)], rows[ago(27 - i)]
            exposure["exercise_minutes"] = activity[i] if i < 10 else 5
            if i < 10:
                del outcome["heart_rate_variability"]
                outcome["resting_heart_rate"] = 65 - recovery[i]
            elif i < 18:
                del outcome["resting_heart_rate"]

        result = balance(rows, DAY)
        associations = result["association"]["by_basis"]
        self.assertEqual(result["coverage"]["basis_counts"], {"hrv_and_rhr": 10, "hrv_only": 8, "rhr_only": 10})
        for basis, n, quality, rho in (
            ("rhr_only", 10, "ok", 0.8),
            ("hrv_only", 8, "insufficient_pairs", None),
            ("hrv_and_rhr", 10, "constant_values", None),
        ):
            with self.subTest(basis=basis):
                item = associations[basis]
                self.assertEqual((item["coverage"]["n"], item["quality"], item["rho"]), (n, quality, rho))
        deltas = result["comparison_7d_vs_prior_21d"]["paired_recovery_delta"]
        self.assertIsNone(deltas["rhr_only"]["value"])
        self.assertIsNone(deltas["hrv_only"]["value"])
        self.assertEqual(deltas["hrv_and_rhr"], {"value": None, "reason": "insufficient_pairs"})

    def test_workout_totals_use_each_date_reference_and_match_hrr_and_trimp(self):
        rows = heart_rows()
        for offset in range(57):
            rows[ago(offset)]["resting_heart_rate"] = 50 if offset > 28 else 70
        sessions = {
            DAY: [workout(900)], ago(29): [workout(900)],
            ago(28): [workout(), workout(60)], ago(7): [workout()],
        }
        for curve, unit in ((None, "HRR-min"), ("banister_female", "AU")):
            with self.subTest(curve=curve):
                result = balance(rows, DAY, sessions=sessions, complete=True, max_hr_bpm=180, trimp_curve=curve)
                earlier = cardio_load(rows, {ago(28): sessions[ago(28)]}, ago(28), 180, curve)
                recent = cardio_load(rows, {ago(7): sessions[ago(7)]}, ago(7), 180, curve)
                self.assertEqual(earlier["reference"]["resting_heart_rate_bpm"], 50)
                self.assertEqual(recent["reference"]["resting_heart_rate_bpm"], 70)
                self.assertEqual(result["exposure"]["unit"], unit)
                self.assertEqual(result["exposure"]["method"], curve or "hrr_minutes")
                self.assertEqual(result["exposure"]["reference"]["max_hr_source"], "explicit_max_hr")
                self.assertEqual(result["exposure"]["coverage"]["n"], 2)
                self.assertEqual(result["coverage"]["exposure_reasons"], {"no_recorded_workouts": 26})
                self.assertNotIn("rolling_gap_count", result["coverage"])
                self.assertEqual(result["activity_accumulation"]["reason"], "requires_exercise_minutes_exposure")
                periods = result["comparison_7d_vs_prior_21d"]
                self.assertEqual(periods["load_unit"], f"{unit}/week")
                self.assertAlmostEqual(
                    periods["prior_21d"]["load"]["value"], earlier["total"] / 3, delta=0.0001,
                )
                self.assertEqual(periods["recent_7d"]["load"]["value"], recent["total"])
                before = periods["prior_21d"]["paired_recovery"]["hrv_and_rhr"]
                self.assertEqual(before["median"], daily("recovery", rows, ago(27))["score"])
                self.assertEqual(periods["load_delta"], {"value": None, "reason": "insufficient_coverage"})
                self.assertEqual(periods["paired_recovery_delta"]["hrv_and_rhr"], {
                    "value": None, "reason": "insufficient_pairs",
                })
                output = json.dumps(result, allow_nan=False)
                self.assertNotIn("mean_heart_rate_bpm", output)
                self.assertNotIn("running", output)

    def test_workout_unknown_empty_incomplete_and_unscored_dates_never_become_zero(self):
        rows = heart_rows()
        rows[ago(1)]["exercise_minutes"] = 120
        for sessions, complete, reason in (
            (None, True, "workouts_unknown"),
            ({}, True, "no_recorded_workouts"),
            ({ago(1): [workout()]}, False, "workouts_incomplete"),
            ({ago(1): [workout(), workout(heart_rate=None)]}, True, "missing_mean_hr"),
        ):
            with self.subTest(reason=reason):
                result = balance(rows, DAY, sessions=sessions, complete=complete, max_hr_bpm=180)
                reasons = {"no_recorded_workouts": 27, reason: 1} if reason == "missing_mean_hr" else {reason: 28}
                self.assertEqual(result["coverage"]["exposure_reasons"], reasons)
                self.assertEqual(result["exposure"]["coverage"]["n"], 0)
                self.assertEqual(result["association"]["by_basis"]["hrv_and_rhr"]["quality"], "missing")
                comparison = result["comparison_7d_vs_prior_21d"]
                self.assertIsNone(comparison["recent_7d"]["load"]["value"])
                self.assertIsNone(comparison["prior_21d"]["load"]["value"])
                self.assertIsNone(comparison["load_delta"]["value"])

        sessions = {ago(offset): [workout()] for offset in (2, 3, 8, 9, 10)}
        comparison = balance(rows, DAY, sessions=sessions, complete=True, max_hr_bpm=180)["comparison_7d_vs_prior_21d"]
        self.assertEqual(comparison["load_delta"], {"value": 15, "reason": None})
        self.assertEqual(comparison["paired_recovery_delta"]["hrv_and_rhr"], {"value": 0, "reason": None})

        mixed_rows = {**rows, ago(2): {"resting_heart_rate": 60}}
        mixed = balance(mixed_rows, DAY, sessions=sessions, complete=True, max_hr_bpm=180)
        self.assertEqual(mixed["comparison_7d_vs_prior_21d"]["paired_recovery_delta"]["hrv_and_rhr"], {
            "value": None, "reason": "insufficient_pairs",
        })

        sessions[ago(1)] = [workout(heart_rate=None)]
        comparison = balance(rows, DAY, sessions=sessions, complete=True, max_hr_bpm=180)["comparison_7d_vs_prior_21d"]
        recent = comparison["recent_7d"]
        self.assertEqual(recent["load"]["coverage"]["n"], 2)
        self.assertEqual(recent["load"]["reason"], "unscored_workouts")
        self.assertIsNone(recent["load"]["value"])
        self.assertEqual(recent["paired_recovery"]["hrv_and_rhr"]["n"], 2)
        for delta in (comparison["load_delta"], comparison["paired_recovery_delta"]["hrv_and_rhr"]):
            self.assertEqual(delta, {"value": None, "reason": "missing_period_value"})

        rows = {ago(i): {"resting_heart_rate": 60} for i in (*range(1, 15), 30)}
        result = balance(rows, DAY, sessions={ago(1): [workout()]}, complete=True, max_hr_bpm=180)
        self.assertEqual(result["coverage"]["exposure_reasons"], {
            "no_recorded_workouts": 27, "insufficient_rhr_history": 1,
        })
        self.assertEqual(result["coverage"]["recovery_reasons"], {
            "missing_recovery_signals": 14, "insufficient_recovery_history": 14,
        })
        self.assertEqual(result["coverage"]["basis_counts"], {})

        rows[DAY] = {"heart_rate_variability": 50}
        rows[ago(29)] = {"resting_heart_rate": 60}
        result = balance(rows, DAY, sessions={ago(1): [workout()]}, complete=True, max_hr_bpm=180)
        self.assertEqual(result["coverage"]["exposure_reasons"], {"no_recorded_workouts": 27})
        self.assertEqual(result["comparison_7d_vs_prior_21d"]["recent_7d"]["paired_recovery"]["hrv_and_rhr"], {
            "n": 0, "median": None, "reason": "no_pairs",
        })
