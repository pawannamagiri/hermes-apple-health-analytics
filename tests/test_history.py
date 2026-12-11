import json
import unittest
from datetime import date, datetime, timedelta

from health_analytics.history import UNITS, history


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.start = date(2024, 1, 1)

    def day(self, offset):
        return self.start + timedelta(days=offset)

    def test_trend_uses_inclusive_window_and_disjoint_thirds(self):
        observations = [(8, 1000), (7, 9), (6, 7), (5, 5), (2, 99), (1, 3), (0, 1), (-1, 1000)]
        rows = {
            self.day(offset): {"steps": value}
            for offset, value in observations
        }
        result = history("trend", rows, self.day(7), 8, "steps", series=True)

        self.assertEqual(result["window"], {"start": "2024-01-01", "end": "2024-01-08"})
        self.assertEqual(result["unit"], UNITS["steps"])
        self.assertEqual(result["coverage"], {"n": 6, "expected": 8, "missing": 2})
        self.assertEqual(result["median"], 6)
        self.assertEqual(result["distribution"], {"min": 1, "q1": 3.5, "q3": 8.5, "max": 99})
        comparison = result["comparison"]
        self.assertEqual(comparison["first"]["window"]["end"], "2024-01-02")
        self.assertEqual(comparison["last"]["window"]["start"], "2024-01-07")
        self.assertEqual(comparison["first"]["coverage"]["n"], 2)
        self.assertEqual(comparison["last"]["coverage"]["n"], 2)
        self.assertEqual(comparison["delta"], 6)
        self.assertEqual(result["series"], [
            {"date": self.day(offset).isoformat(), "value": value}
            for offset, value in [(0, 1), (1, 3), (2, 99), (5, 5), (6, 7), (7, 9)]
        ])

    def test_sparse_trend_preserves_latest_and_withholds_delta(self):
        rows = {self.day(11): {"vo2_max": 37.0}, self.day(12): {"vo2_max": float("nan")}}
        result = history("trend", rows, self.day(13), 14, "vo2_max")

        self.assertEqual(result["quality"], "sparse")
        self.assertEqual(result["latest_date"], "2024-01-12")
        self.assertEqual(result["median"], 37)
        self.assertEqual(set(result["distribution"].values()), {37})
        self.assertEqual(result["comparison"]["quality"], "insufficient_coverage")
        self.assertNotIn("delta", result["comparison"])
        self.assertNotIn("series", result)
        json.dumps(result, allow_nan=False)

    def test_sparse_vo2_max_comparison_requires_three_days_in_each_third(self):
        values = {
            0: 35.00004, 10: 35.12344, 29: 36.00006,
            60: 36.50006, 70: 37.12346, 89: 38.00006,
        }
        rows = {self.day(offset): {"vo2_max": value, "steps": 7000} for offset, value in values.items()}
        result = history("trend", rows, self.day(89), 90, "vo2_max", series=True)

        comparison = result["comparison"]
        self.assertEqual(comparison["quality"], "sparse")
        self.assertEqual(comparison["provenance"], "estimated")
        self.assertEqual(comparison["first"]["median"], 35.1234)
        self.assertEqual(comparison["last"]["median"], 37.1235)
        self.assertEqual(comparison["delta"], 2.0)
        self.assertEqual(result["median"], 36.2501)
        self.assertEqual(result["distribution"]["q1"], 35.3426)
        self.assertEqual(result["series"][-1]["value"], 38.0001)
        json.dumps(result, allow_nan=False)

        rows[self.day(89)]["vo2_max"] = float("nan")
        for metric in ("steps", "vo2_max"):
            with self.subTest(metric=metric):
                comparison = history("trend", rows, self.day(89), 90, metric)["comparison"]
                self.assertEqual(comparison["quality"], "insufficient_coverage")
                self.assertNotIn("delta", comparison)

    def test_missing_metric_does_not_count_other_metrics(self):
        rows = {self.day(6): {"steps": 100, "wrist_temperature": float("inf")}}
        result = history("trend", rows, self.day(6), 7, "wrist_temperature", series=True)

        self.assertEqual(result["quality"], "missing")
        self.assertEqual(result["coverage"], {"n": 0, "expected": 7, "missing": 7})
        self.assertIsNone(result["latest_date"])
        self.assertIsNone(result["median"])
        self.assertIsNone(result["distribution"])
        self.assertEqual(result["series"], [])

    def test_sleep_variability_and_weekend_comparison_use_wake_date(self):
        rows = {
            self.day(offset): {"sleep": 6 + offset // 7 + (2 if offset % 7 >= 5 else 0)}
            for offset in range(14)
        }
        result = history("patterns", rows, self.day(13), 14, series=True)

        self.assertEqual(result["sleep_date_basis"], "wake_date")
        self.assertEqual(result["sleep_variability"]["median"], 7)
        self.assertEqual(result["sleep_variability"]["mad"], 1)
        comparison = result["weekend_vs_weekday"]
        self.assertEqual(comparison["weekday"]["coverage"]["n"], 10)
        self.assertEqual(comparison["weekday"]["median"], 6.5)
        self.assertEqual(comparison["weekend"]["coverage"]["n"], 4)
        self.assertEqual(comparison["weekend"]["median"], 8.5)
        self.assertEqual(comparison["delta"], 2)
        self.assertEqual(result["exercise_next_sleep"]["quality"], "missing")
        self.assertNotIn("series", result)

    def test_spearman_uses_midranked_complete_next_day_pairs(self):
        exercise = [1, 1, 2, 2, 3, 3, 4, 4, 5, 5]
        sleep = [3, 1, 1, 2, 3, 2, 4, 5, 4, 5]
        rows = {self.day(2 * i): {"exercise_minutes": value} for i, value in enumerate(exercise)}
        rows.update({self.day(2 * i + 1): {"sleep": value} for i, value in enumerate(sleep)})
        rows[self.day(-1)] = {"exercise_minutes": 100}
        rows[self.day(0)]["sleep"] = 12
        rows[self.day(20)] = {"exercise_minutes": 100}
        rows[self.day(21)] = {"sleep": 12}

        result = history("patterns", rows, self.day(20), 21)["exercise_next_sleep"]

        self.assertEqual(result["quality"], "ok")
        self.assertEqual(result["coverage"], {"n": 10, "expected": 20, "missing": 10})
        self.assertAlmostEqual(result["rho"], 0.8)

    def test_spearman_requires_ten_pairs_and_nonconstant_inputs(self):
        rows = {self.day(i): {"exercise_minutes": 30, "sleep": i} for i in range(11)}
        for offset, quality in [(9, "insufficient_pairs"), (10, "constant_values")]:
            with self.subTest(quality=quality):
                result = history("patterns", rows, self.day(offset), offset + 1)["exercise_next_sleep"]
                self.assertEqual(result["coverage"]["n"], offset)
                self.assertEqual(result["quality"], quality)
                self.assertIsNone(result["rho"])

    def test_next_sleep_efficiency_spearman_uses_only_valid_nights(self):
        nights = [{"sleep": 6, "in_bed": hours} for hours in (6, 9, 10, 11, 13, 12, 14, 15, 16, 24)]
        nights.extend([
            {"sleep": 6, "awake": 2},
            {"sleep": 0, "in_bed": 8},
            {"sleep": 9, "in_bed": 8},
            {"sleep": 6, "in_bed": 25},
            {"sleep": 6, "in_bed": float("inf")},
            {"in_bed": 8},
        ])
        rows = {self.day(2 * i): {"exercise_minutes": 10 + i} for i in range(len(nights))}
        rows.update({self.day(2 * i + 1): night for i, night in enumerate(nights)})
        association = "exercise_next_sleep_efficiency"
        result = history("patterns", rows, self.day(31), 32)[association]

        self.assertEqual(result["quality"], "ok")
        self.assertEqual(result["coverage"], {"n": 10, "expected": 31, "missing": 21})
        self.assertEqual(result["exercise_unit"], "min")
        self.assertEqual(result["sleep_efficiency_unit"], "%")
        self.assertEqual(result["lag_days"], 1)
        self.assertEqual(result["rho"], -0.9879)

        result = history("patterns", rows, self.day(17), 18)[association]
        self.assertEqual(result["quality"], "insufficient_pairs")
        self.assertEqual(result["coverage"]["n"], 9)
        self.assertIsNone(result["rho"])

    def test_validates_request_bounds_and_trend_metric(self):
        for days in (6, 91):
            with self.subTest(days=days), self.assertRaisesRegex(ValueError, "invalid_days"):
                history("patterns", {}, self.start, days)
        with self.assertRaisesRegex(ValueError, "invalid_day"):
            history("patterns", {}, datetime(2024, 1, 1), 7)
        with self.assertRaisesRegex(ValueError, "unsupported_metric"):
            history("trend", {}, self.start, 7, "unknown")
        result = history("trend", {}, date.max, 90, "sleep")
        self.assertEqual(result["coverage"]["expected"], 90)
        self.assertEqual(result["date_basis"], "wake_date")


if __name__ == "__main__":
    unittest.main()
