import json
import unittest
from datetime import date, timedelta

from health_analytics.history import UNITS, history
from health_analytics.longitudinal import changes, score_history
from health_analytics.scores import daily


DAY = date(2025, 6, 30)


def ago(days):
    return DAY - timedelta(days=days)


class ScoreHistoryTests(unittest.TestCase):
    def test_sleep_matches_each_daily_score_with_its_own_warmup(self):
        rows = {
            ago(offset): {"sleep": 6.5 + offset % 11 / 4, "in_bed": 9.5}
            for offset in range(89)
        }
        rows[ago(-1)] = {"sleep": 24}
        for target, source in ((None, "automatic"), (8.12345, "explicit")):
            with self.subTest(target=target):
                result = score_history(rows, DAY, "sleep", 54, True, target)
                self.assertEqual(result["target_source"], source)
                if target is None:
                    self.assertNotIn("target_hours", result)
                else:
                    self.assertEqual(result["target_hours"], target)
                self.assertEqual(result["fallback_target_n"], 0)
                self.assertEqual(result["incomplete_debt_n"], 0)
                self.assertFalse(result["mixed_bases"])
                self.assertEqual(result["date_basis"], "wake_date")
                self.assertEqual(result["basis_counts"], {"duration_efficiency": 54})
                self.assertEqual(result["coverage"], {"n": 54, "expected": 54, "missing": 0})
                for point, offset in zip(result["series"], range(53, -1, -1), strict=True):
                    day = ago(offset)
                    past = {recorded: row for recorded, row in rows.items() if recorded <= day}
                    self.assertEqual(point, {
                        "date": day.isoformat(),
                        "value": daily("sleep", past, day, target)["score"],
                        "basis": "duration_efficiency",
                    })

    def test_sleep_comparison_requires_consistent_target_source_and_debt_method(self):
        for nights, target, fallback_n, incomplete_n in (
            (28, None, 14, 7), (35, None, 7, 0), (27, 8, 0, 7),
        ):
            with self.subTest(nights=nights, target=target):
                rows = {ago(offset): {"sleep": 7} for offset in range(nights)}
                result = score_history(rows, DAY, "sleep", target_hours=target)

                self.assertEqual(result["basis_counts"], {"duration_only": min(nights, 28)})
                self.assertEqual(result["fallback_target_n"], fallback_n)
                self.assertEqual(result["incomplete_debt_n"], incomplete_n)
                self.assertTrue(result["mixed_bases"])
                self.assertEqual(result["comparison"]["quality"], "mixed_bases")
                self.assertIsNone(result["comparison"]["delta"])

    def test_sleep_comparison_detects_changes_in_debt_window_fallback_counts(self):
        for nights, days in ((42, 28), (21, 7)):
            with self.subTest(nights=nights, days=days):
                rows = {ago(offset): {"sleep": 7} for offset in range(nights)}
                result = score_history(rows, DAY, "sleep", days)

                self.assertEqual(result["basis_counts"], {"duration_only": days})
                self.assertEqual(result["fallback_target_n"], 0)
                self.assertEqual(result["incomplete_debt_n"], 0)
                self.assertTrue(result["mixed_bases"])
                self.assertEqual(result["comparison"]["quality"], "mixed_bases")
                self.assertIsNone(result["comparison"]["delta"])

    def test_sleep_comparison_accepts_stable_debt_windows_and_ignores_unused_debt(self):
        for nights, days, target, fallback_n, incomplete_n in (
            (49, 28, None, 0, 0),
            (42, 28, 8, 0, 0),
            (14, 7, None, 7, 0),
            (7, 7, None, 7, 7),
        ):
            with self.subTest(nights=nights, days=days, target=target):
                rows = {ago(offset): {"sleep": 7} for offset in range(nights)}
                result = score_history(rows, DAY, "sleep", days, target_hours=target)

                self.assertEqual(result["fallback_target_n"], fallback_n)
                self.assertEqual(result["incomplete_debt_n"], incomplete_n)
                self.assertFalse(result["mixed_bases"])
                self.assertEqual(result["comparison"]["quality"], "ok")
                self.assertEqual(result["comparison"]["delta"], 0)

    def test_recovery_reports_eligible_heart_signals_and_missing_days(self):
        both = {"heart_rate_variability": 30, "resting_heart_rate": 55}
        hrv = {"heart_rate_variability": 36}
        rhr = {"resting_heart_rate": 50}
        rows = {ago(offset): both for offset in range(6, 20)}
        rows.update({ago(5): rhr, ago(4): hrv, ago(3): both, ago(1): both, DAY: hrv})

        result = score_history(rows, DAY, "recovery", 7, series=True)
        self.assertEqual(result["coverage"], {"n": 5, "expected": 7, "missing": 2})
        self.assertEqual(result["basis_counts"], {"both": 2, "hrv_only": 2, "rhr_only": 1})
        self.assertTrue(result["mixed_bases"])
        self.assertIsNone(result["comparison"]["delta"])
        self.assertEqual(result["comparison"]["quality"], "mixed_bases")
        self.assertEqual(result["series"], [
            {
                "date": ago(offset).isoformat(),
                "value": daily("recovery", rows, ago(offset))["score"],
                "basis": basis,
            }
            for offset, basis in ((5, "rhr_only"), (4, "hrv_only"), (3, "both"), (1, "both"), (0, "hrv_only"))
        ])

    def test_strain_counts_the_metric_actually_used_and_preserves_zero(self):
        rows = {ago(offset): {"active_energy": 200 + offset} for offset in range(35)}
        for offset in range(5, 19):
            rows[ago(offset)]["exercise_minutes"] = 15
        rows[ago(4)]["exercise_minutes"] = 0

        result = score_history(rows, DAY, "strain", 7, series=True)
        self.assertEqual(result["basis_counts"], {"active_energy": 6, "exercise_minutes": 1})
        self.assertIsNone(result["comparison"]["delta"])
        self.assertEqual(result["series"][2], {
            "date": ago(4).isoformat(), "value": 0, "basis": "exercise_minutes",
        })
        for point, offset in zip(result["series"], range(6, -1, -1), strict=True):
            expected = daily("strain", rows, ago(offset))
            self.assertEqual((point["value"], point["basis"]), (expected["score"], expected["metric"]))
        del result["series"]
        self.assertEqual(result, score_history(rows, DAY, "strain", 7))

    def test_comparison_uses_unrounded_scores_and_detects_a_mixed_middle(self):
        earlier = 70.000049 * 8 / 100
        later = 70.000051 * 8 / 100
        rows = {ago(offset): {"sleep": earlier} for offset in (6, 5)}
        rows.update({ago(offset): {"sleep": later} for offset in (1, 0)})
        result = score_history(rows, DAY, "sleep", 7, target_hours=8)
        self.assertEqual(result["coverage"], {"n": 4, "expected": 7, "missing": 3})
        self.assertEqual(result["first_date"], ago(6).isoformat())
        self.assertEqual(result["latest_date"], DAY.isoformat())
        self.assertEqual(result["distribution"], {"min": 70, "q1": 70, "q3": 70.0001, "max": 70.0001})
        comparison = result["comparison"]
        self.assertEqual(comparison["first"]["median"], 70)
        self.assertEqual(comparison["last"]["median"], 70.0001)
        self.assertEqual(comparison["delta"], 0)
        self.assertFalse(result["mixed_bases"])

        rows[ago(3)] = {"sleep": 7, "in_bed": 8}
        result = score_history(rows, DAY, "sleep", 7, target_hours=8)
        self.assertEqual(result["basis_counts"], {"duration_efficiency": 1, "duration_only": 4})
        self.assertEqual(result["comparison"]["quality"], "mixed_bases")
        self.assertIsNone(result["comparison"]["delta"])
        json.dumps(result, allow_nan=False)


class ChangesTests(unittest.TestCase):
    def test_invalid_sleep_cannot_create_a_sustained_decline(self):
        rows = {
            ago(offset): {"sleep": 7 + offset % 2 if offset >= 14 else 0, "exercise_minutes": 0}
            for offset in range(42)
        }
        rows[DAY]["sleep"] = 25
        rows[ago(1)]["sleep"] = -1
        rows[ago(2)]["sleep"] = 24

        result = changes(rows, DAY, "sleep")
        self.assertEqual(result["previous_week"]["coverage"]["n"], 0)
        self.assertEqual(result["recent_week"]["coverage"]["n"], 1)
        self.assertEqual(result["reason"], "insufficient_coverage")
        self.assertIsNone(result["shift"])
        self.assertIsNone(result["delta"])

        trend = history("trend", rows, DAY, 7, "sleep", series=True)
        self.assertEqual(trend["series"], [{"date": ago(2).isoformat(), "value": 24}])
        self.assertEqual(changes(rows, DAY, "exercise_minutes")["recent_week"]["median"], 0)

    def test_disjoint_calendar_windows_and_strict_unrounded_iqr_edges(self):
        metric = "exercise_minutes"
        baseline_offsets = (41, *range(40, 28, -1), 14)
        baseline = {ago(offset): {metric: value} for value, offset in enumerate(baseline_offsets, 1)}
        baseline[ago(-1)] = baseline[ago(42)] = {metric: 1000}
        for previous, recent, shift in (
            (11, 13, "above"), (4, 1, "below"), (10.75, 13, "no_shift"),
            (4, 4.25, "no_shift"), (4, 13, "no_shift"), (10.75001, 10.75001, "above"),
        ):
            with self.subTest(previous=previous, recent=recent):
                rows = {**baseline, **{ago(offset): {metric: previous} for offset in (13, 12, 11, 8, 7)}}
                rows.update({ago(offset): {metric: recent} for offset in (6, 5, 3, 1, 0)})
                result = changes(rows, DAY, metric)
                self.assertEqual(result["unit"], UNITS[metric])
                self.assertEqual(result["baseline"], {
                    "window": {"start": ago(41).isoformat(), "end": ago(14).isoformat()},
                    "coverage": {"n": 14, "expected": 28, "missing": 14},
                    "median": 7.5, "q1": 4.25, "q3": 10.75,
                })
                for week, start, end, value in (
                    ("previous_week", 13, 7, previous), ("recent_week", 6, 0, recent),
                ):
                    self.assertEqual(result[week], {
                        "window": {"start": ago(start).isoformat(), "end": ago(end).isoformat()},
                        "coverage": {"n": 5, "expected": 7, "missing": 2}, "median": round(value, 4),
                    })
                self.assertEqual(result["shift"], shift)
                self.assertEqual(result["delta"], round(recent - 7.5, 4))
                self.assertEqual(result["reason"], "no_sustained_shift" if shift == "no_shift" else None)

    def test_each_window_has_its_own_minimum_and_a_zero_iqr_has_no_shift(self):
        rows = {ago(offset): {"steps": 1} for offset in range(14, 28)}
        rows[ago(14)] = {"steps": 0}
        rows.update({ago(offset): {"steps": 9} for offset in (*range(5), *range(7, 12))})
        result = changes(rows, DAY, "steps")
        self.assertIsNone(result["shift"])
        self.assertEqual(result["reason"], "zero_iqr")
        self.assertEqual(result["baseline"]["coverage"]["n"], 14)
        self.assertEqual(result["delta"], 8)

        for offset, window in ((14, "baseline"), (7, "previous_week"), (0, "recent_week")):
            with self.subTest(window=window):
                result = changes({day: row for day, row in rows.items() if day != ago(offset)}, DAY, "steps")
                self.assertIsNone(result["shift"])
                self.assertIsNone(result[window]["median"])
                self.assertEqual(result["reason"], "insufficient_coverage")
                self.assertEqual(result["delta"], 8 if window == "previous_week" else None)
