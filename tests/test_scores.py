import json
import unittest
from datetime import date, timedelta
from math import exp, tanh

from health_analytics.scores import daily, vitals


DAY = date(2025, 1, 31)


def ago(days):
    return DAY - timedelta(days=days)


class VitalsTests(unittest.TestCase):
    def test_uses_inclusive_quartiles_and_unrounded_delta_in_prior_window(self):
        rows = {
            ago(offset): {"respiratory_rate": rate, "wrist_temperature": 36.12346}
            for offset, rate in zip((*range(1, 14), 28), range(10, 24))
        }
        rows[ago(29)] = rows[ago(-1)] = {"respiratory_rate": 90, "wrist_temperature": 45}
        rows[DAY] = {"respiratory_rate": 16, "wrist_temperature": 36.12354}

        self.assertEqual(vitals(rows, DAY, ("respiratory_rate", "wrist_temperature")), {
            "kind": "vitals",
            "score_weight": 0,
            "method": "daily_mean_vs_prior_median",
            "prior_window_days": 28,
            "minimum_n": 14,
            "respiratory_rate": {
                "unit": "breaths/min", "value": 16, "prior_n": 14, "median": 16.5,
                "q1": 13.25, "q3": 19.75, "delta": -0.5, "reason": None,
            },
            "wrist_temperature": {
                "unit": "degC", "value": 36.1235, "prior_n": 14, "median": 36.1235,
                "q1": 36.1235, "q3": 36.1235, "delta": 0.0001, "reason": None,
            },
        })

    def test_reports_missing_value_and_insufficient_history_per_metric(self):
        rows = {
            ago(offset): {"respiratory_rate": 15, "wrist_temperature": 36}
            for offset in range(1, 14)
        }
        rows[ago(14)] = {"respiratory_rate": 15}
        rows[DAY] = {"wrist_temperature": 50}

        result = vitals(rows, DAY, ("respiratory_rate", "wrist_temperature"))
        self.assertEqual(result["respiratory_rate"], {
            "unit": "breaths/min", "value": None, "prior_n": 14, "median": 15,
            "q1": 15, "q3": 15, "delta": None, "reason": "missing_value",
        })
        self.assertEqual(result["wrist_temperature"], {
            "unit": "degC", "value": 50, "prior_n": 13, "median": None,
            "q1": None, "q3": None, "delta": None, "reason": "insufficient_history",
        })

    def test_excludes_invalid_current_and_prior_values(self):
        for metric, unit, maximum in (
            ("respiratory_rate", "breaths/min", 100), ("wrist_temperature", "degC", 50),
        ):
            for invalid in (None, True, "15", 0, -1, maximum + 0.00001, float("nan"), float("inf")):
                with self.subTest(metric=metric, invalid=invalid):
                    rows = {DAY: {metric: invalid}, ago(1): {metric: invalid}, ago(2): {metric: maximum}}
                    result = vitals(rows, DAY, (metric,))
                    self.assertEqual(result[metric], {
                        "unit": unit, "value": None, "prior_n": 1, "median": None,
                        "q1": None, "q3": None, "delta": None, "reason": "missing_value",
                    })
                    self.assertEqual(set(result) - {metric}, {
                        "kind", "score_weight", "method", "prior_window_days", "minimum_n",
                    })


class DailyScoresTests(unittest.TestCase):
    def test_sleep_uses_only_duration_and_valid_efficiency(self):
        rows = {DAY: {"sleep": 6.0, "in_bed": 7.5, "awake": 1.5, "deep": 2.0, "core": 5.0}}
        result = daily("sleep", rows, DAY, target_hours=8.0)
        self.assertAlmostEqual(result["score"], 0.85 * 75 + 0.15 * 80)
        self.assertEqual(result["score_range"], [0, 100])
        self.assertEqual(result["higher_means"], "greater sleep adequacy")
        self.assertEqual(result["components"]["sleep"]["weight"], 0.85)
        self.assertEqual(result["components"]["efficiency"]["value"], 80.0)
        self.assertEqual(result["components"]["efficiency"]["weight"], 0.15)
        self.assertEqual(result["details"]["deep"], 2.0)
        self.assertFalse(result["target"]["estimated"])

        rows[DAY]["in_bed"] = 5.0
        result = daily("sleep", rows, DAY, target_hours=8.0)
        self.assertEqual(result["score"], 75.0)
        self.assertEqual(result["components"]["sleep"]["weight"], 1)
        self.assertEqual(result["components"]["efficiency"]["weight"], 0)
        self.assertIn("efficiency", result["quality"]["missing"])
        rows[DAY]["sleep"] = 10.0
        self.assertEqual(daily("sleep", rows, DAY, 8.0)["score"], 100.0)
        with self.assertRaises(ValueError):
            daily("sleep", rows, DAY, target_hours=3.0)

    def test_sleep_continuity_compares_each_metric_with_its_own_prior_nights(self):
        rows = {
            ago(offset): {"sleep": 6, "awake": 0.5, "awake_segments": 2, "in_bed": 8}
            for offset in range(1, 14)
        }
        del rows[ago(1)]["in_bed"]
        rows[ago(27)] = {"sleep": 6, "in_bed": 8}
        rows[ago(28)] = {"sleep": 6, "awake": 1, "in_bed": 8}
        rows[ago(29)] = rows[ago(-1)] = {"sleep": 6, "awake": 0, "awake_segments": 0, "in_bed": 6}
        rows[DAY] = {"sleep": 6, "awake": 0, "awake_segments": 0, "in_bed": 7.5}

        result = daily("sleep", rows, DAY)
        self.assertEqual(result["continuity"], {
            "method": "nightly_summary",
            "extra_score_weight": 0,
            "prior_window_days": 28,
            "minimum_n": 14,
            "segment_durations_available": False,
            "awake_minutes": {"value": 0, "prior_n": 14, "median": 30, "delta": -30},
            "awake_segments": {"value": 0, "prior_n": 13, "median": None, "delta": None},
            "efficiency_pct": {"value": 80, "prior_n": 14, "median": 75, "delta": 5},
        })
        self.assertEqual(result["continuity"]["efficiency_pct"]["value"], result["components"]["efficiency"]["value"])

        rows[ago(27)]["awake_segments"] = 1
        rows[DAY] = {"sleep": 6, "awake_segments": 2}
        continuity = daily("sleep", rows, DAY)["continuity"]
        self.assertEqual(continuity["awake_minutes"], {"value": None, "prior_n": 14, "median": 30, "delta": None})
        self.assertEqual(continuity["awake_segments"], {"value": 2, "prior_n": 14, "median": 2, "delta": 0})
        self.assertEqual(continuity["efficiency_pct"], {"value": None, "prior_n": 14, "median": 75, "delta": None})

    def test_sleep_continuity_validates_current_and_prior_night_boundaries(self):
        for sleep, awake, in_bed, minutes, segments, efficiency in (
            (24, 0.05, 24, 3, 2, 100),
            (24, 0.05001, 24, None, 2, 100),
            (0.01, 24.01, 24, None, 2, 0.0417),
            (6, -1, 8, None, 2, 75),
            (6, float("inf"), 8, None, 2, 75),
            (6, float("nan"), 8, None, 2, 75),
            (6, 0.25, 5, 15, 2, None),
            (0, 0.25, 8, None, None, None),
            (24.00001, 0.25, 24, None, None, None),
            (None, 0.25, 8, None, None, None),
        ):
            with self.subTest(sleep=sleep, awake=awake, in_bed=in_bed):
                night = {"sleep": sleep, "awake": awake, "awake_segments": 2, "in_bed": in_bed}
                result = daily("sleep", {DAY: night, ago(1): night}, DAY)["continuity"]
                for metric, value in (
                    ("awake_minutes", minutes), ("awake_segments", segments), ("efficiency_pct", efficiency),
                ):
                    self.assertEqual(result[metric], {
                        "value": value, "prior_n": int(value is not None), "median": None, "delta": None,
                    })

    def test_sleep_continuity_preserves_zero_baselines_and_has_no_scoring_effect(self):
        rows = {
            ago(offset): {"sleep": 6, "awake": 0, "in_bed": 8, "resting_heart_rate": 60}
            for offset in range(15)
        }
        original_sleep = daily("sleep", rows, DAY)
        original_sleep.pop("continuity")
        original_recovery = daily("recovery", rows, DAY)
        for row in rows.values():
            row["awake_segments"] = 0

        sleep = daily("sleep", rows, DAY)
        continuity = sleep.pop("continuity")
        for metric in ("awake_minutes", "awake_segments"):
            self.assertEqual(continuity[metric], {"value": 0, "prior_n": 14, "median": 0, "delta": 0})
        self.assertEqual(sleep, original_sleep)
        self.assertEqual(daily("recovery", rows, DAY), original_recovery)
        self.assertNotIn("continuity", original_recovery)
        self.assertNotIn("continuity", daily("strain", rows, DAY))

    def test_sleep_target_uses_bounded_inclusive_prior_quantile(self):
        for prior, expected in (
            ([7.0] * 10 + [8.0] + [9.0] * 3, 7.75),
            ([6.0] * 14, 7.0),
            ([10.0] * 14, 9.0),
        ):
            with self.subTest(expected=expected):
                rows = {ago(offset): {"sleep": value} for offset, value in enumerate(prior, 1)}
                rows[DAY] = {"sleep": 12.0}
                result = daily("sleep", rows, DAY)
                self.assertEqual(result["target"]["value"], expected)
                self.assertEqual(result["components"]["sleep"]["prior_n"], 14)
                self.assertEqual(result["components"]["sleep"]["direction"], "above")

    def test_sleep_shortfall_uses_each_nights_prior_and_keeps_missing_days(self):
        rows = {ago(offset): {"sleep": 9.0} for offset in range(21, 35)}
        rows[ago(6)] = {"sleep": 7.0}
        rows[DAY] = {"sleep": 12.0}
        result = daily("sleep", rows, DAY)
        self.assertEqual(result["target"]["source"], "adult_default")
        self.assertEqual(result["shortfall_7d"], {
            "value": 2.0,
            "unit": "h",
            "observed_n": 2,
            "missing_n": 5,
        })
        rows[ago(-1)] = {"sleep": 1.0}
        self.assertEqual(daily("sleep", rows, DAY), result)

    def test_sleep_debt_offsets_deficits_and_reports_gross_surplus(self):
        rows = {ago(offset): {"sleep": 8.0} for offset in range(8)}
        rows[ago(6)]["sleep"] = 6.0
        for hours, debt, surplus in ((9.0, 1.0, 1.0), (24.0, 0.0, 16.0)):
            with self.subTest(hours=hours):
                rows[ago(2)]["sleep"] = hours
                result = daily("sleep", rows, DAY, target_hours=8.0)
                self.assertEqual(result["scoring_target"]["prior_debt"], debt)
                self.assertEqual(result["score"], round(100 * (8 / (8 + debt / 7)), 4))
                self.assertEqual(result["shortfall_7d"]["value"], 2.0)
                self.assertEqual(result["sleep_debt_7d"], {
                    "unit": "h",
                    "method": "net_target_deficit",
                    "observed_n": 7,
                    "missing_n": 0,
                    "value": debt,
                    "surplus": surplus,
                    "confidence": "limited",
                    "reason": None,
                })
                self.assertEqual(result["next_night"], {
                    "wake_date": ago(-1).isoformat(),
                    "unit": "h",
                    "method": "equal_spread_scenario",
                    "spread_nights": 7,
                    "base_target": result["target"],
                    "extra": round(debt / 7, 4),
                    "value": round(8.0 + debt / 7, 4),
                    "reason": None,
                })

    def test_sleep_debt_requires_seven_valid_nights(self):
        for hours in (None, -1.0, 0.0, 24.00001, float("nan"), float("inf")):
            with self.subTest(hours=hours):
                rows = {ago(offset): {"sleep": 8.0} for offset in (0, 1, 2, 4, 5, 6, 7)}
                rows[ago(7)]["sleep"] = 6.0
                if hours is not None:
                    rows[ago(3)] = {"sleep": hours}
                result = daily("sleep", rows, DAY, target_hours=8.0)
                self.assertEqual(result["scoring_target"], {
                    "value": 8.0, "unit": "h", "method": "base_only", "prior_n": 6,
                    "prior_debt": None, "extra": 0.0, "reason": "incomplete_window",
                })
                self.assertEqual(result["score"], 100.0)
                self.assertEqual(result["shortfall_7d"]["observed_n"], 6)
                self.assertEqual(result["sleep_debt_7d"], {
                    "unit": "h",
                    "method": "net_target_deficit",
                    "observed_n": 6,
                    "missing_n": 1,
                    "value": None,
                    "surplus": None,
                    "confidence": "unavailable",
                    "reason": "incomplete_window",
                })
                scenario = result["next_night"]
                self.assertEqual(scenario["base_target"], result["target"])
                self.assertIsNone(scenario["extra"])
                self.assertIsNone(scenario["value"])
                self.assertEqual(scenario["reason"], "incomplete_window")

    def test_sleep_debt_uses_each_nights_prior_and_next_base_includes_requested_night(self):
        rows = {ago(offset): {"sleep": 7.0} for offset in range(1, 11)}
        rows.update({ago(offset): {"sleep": 9.0} for offset in range(11, 14)})
        rows[ago(28)] = {"sleep": 7.0}
        rows[DAY] = {"sleep": 9.0}

        result = daily("sleep", rows, DAY)
        self.assertEqual(result["target"]["value"], 7.0)
        self.assertEqual(result["shortfall_7d"]["value"], 6.0)
        self.assertEqual(result["sleep_debt_7d"]["value"], 4.0)
        self.assertEqual(result["sleep_debt_7d"]["surplus"], 2.0)
        self.assertEqual(result["next_night"]["base_target"], {
            "value": 8.5, "unit": "h", "source": "prior_q75", "estimated": True,
        })
        self.assertEqual(result["next_night"]["extra"], 0.5714)
        self.assertEqual(result["next_night"]["value"], 9.0714)
        rows.update({ago(offset): {"sleep": 0.0} for offset in (14, 15)})
        self.assertEqual(daily("sleep", rows, DAY), result)
        rows[ago(-1)] = {"sleep": 24.0}
        self.assertEqual(daily("sleep", rows, DAY), result)

    def test_sleep_scoring_target_matches_preceding_next_night(self):
        rows = {ago(offset): {"sleep": 7.0} for offset in range(8)}
        rows[ago(7)]["sleep"] = 4.0
        rows[DAY]["sleep"] = 7.5

        result = daily("sleep", rows, DAY, target_hours=8.0)
        preceding = daily("sleep", rows, ago(1), target_hours=8.0)["next_night"]
        self.assertEqual(preceding["wake_date"], DAY.isoformat())
        self.assertEqual(preceding["base_target"], result["target"])
        self.assertEqual(result["scoring_target"], {
            "value": preceding["value"], "unit": "h", "method": "prior_net_debt_7d",
            "prior_n": 7, "prior_debt": 10.0, "extra": preceding["extra"], "reason": None,
        })
        self.assertEqual(result["score"], round(100 * (7.5 / (8 + 10 / 7)), 4))
        self.assertEqual(result["sleep_debt_7d"]["value"], 6.5)
        self.assertEqual(result["next_night"]["value"], round(8 + 6.5 / 7, 4))

        rows[ago(-1)] = {"sleep": 24.0}
        self.assertEqual(daily("sleep", rows, DAY, target_hours=8.0), result)
        rows[DAY]["sleep"] = 24.0
        updated = daily("sleep", rows, DAY, target_hours=8.0)
        self.assertEqual(updated["scoring_target"], result["scoring_target"])

    def test_automatic_scoring_target_uses_history_through_day_minus_35(self):
        rows = {ago(offset): {"sleep": 9.0} for offset in range(22, 36)}
        rows.update({ago(offset): {"sleep": 7.0} for offset in range(1, 8)})
        rows[DAY] = {"sleep": 8.0}

        result = daily("sleep", rows, DAY)
        self.assertEqual(result["target"]["value"], 9.0)
        self.assertEqual(result["scoring_target"]["prior_debt"], 14.0)
        self.assertEqual(result["scoring_target"]["value"], 11.0)
        preceding = daily("sleep", rows, ago(1))["next_night"]
        self.assertEqual(result["scoring_target"]["value"], preceding["value"])
        rows[ago(36)] = {"sleep": 24.0}
        self.assertEqual(daily("sleep", rows, DAY), result)

        del rows[ago(35)]
        updated = daily("sleep", rows, DAY)
        self.assertEqual(updated["target"], result["target"])
        self.assertEqual(updated["sleep_debt_7d"], result["sleep_debt_7d"])
        self.assertEqual(updated["scoring_target"]["prior_debt"], 13.0)
        self.assertEqual(updated["scoring_target"]["value"], round(9 + 13 / 7, 4))

    def test_sleep_scoring_target_caps_without_raising_score(self):
        rows = {ago(offset): {"sleep": 8.0} for offset in range(8)}
        at_limit = daily("sleep", rows, DAY, target_hours=10.0)
        self.assertEqual(at_limit["scoring_target"]["value"], 12.0)
        self.assertIsNone(at_limit["scoring_target"]["reason"])

        rows[ago(7)]["sleep"] = 1.0
        capped = daily("sleep", rows, DAY, target_hours=10.0)
        self.assertEqual(capped["scoring_target"], {
            "value": 12.0, "unit": "h", "method": "prior_net_debt_7d", "prior_n": 7,
            "prior_debt": 21.0, "extra": 2.0, "reason": "capped_at_12h",
        })
        self.assertEqual(capped["score"], at_limit["score"])
        preceding = daily("sleep", rows, ago(1), target_hours=10.0)["next_night"]
        self.assertIsNone(preceding["value"])

    def test_next_night_applies_upper_limit_before_rounding(self):
        rows = {ago(offset): {"sleep": 8.0} for offset in range(7)}
        result = daily("sleep", rows, DAY, target_hours=10.0)
        self.assertEqual(result["next_night"]["value"], 12.0)
        self.assertEqual(result["next_night"]["extra"], 2.0)
        self.assertIsNone(result["next_night"]["reason"])

        rows[DAY]["sleep"] = 7.99999
        result = daily("sleep", rows, DAY, target_hours=10.0)
        self.assertEqual(result["sleep_debt_7d"]["value"], 14.0)
        self.assertIsNone(result["next_night"]["value"])
        self.assertIsNone(result["next_night"]["extra"])
        self.assertEqual(result["next_night"]["reason"], "outside_target_range")

        rows = {ago(offset): {"sleep": 5.6} for offset in range(7)}
        self.assertEqual(daily("sleep", rows, DAY, target_hours=8.8)["next_night"]["value"], 12.0)

    def test_sleep_debt_and_next_night_handle_date_bounds(self):
        earliest = daily("sleep", {date.min: {"sleep": 8.0}}, date.min)
        self.assertEqual(earliest["sleep_debt_7d"]["missing_n"], 6)
        self.assertIsNone(earliest["sleep_debt_7d"]["value"])
        self.assertEqual(earliest["stage_comparison"]["prior_n"], 0)

        rows = {date.max - timedelta(days=offset): {"sleep": 7.0} for offset in range(7)}
        latest = daily("sleep", rows, date.max)
        self.assertEqual(latest["sleep_debt_7d"]["value"], 7.0)
        self.assertIsNone(latest["next_night"]["wake_date"])
        self.assertIsNone(latest["next_night"]["value"])
        self.assertIsNone(latest["next_night"]["extra"])
        self.assertEqual(latest["next_night"]["reason"], "outside_date_range")

    def test_sleep_timing_consistency_wraps_midnight_and_requires_adjacent_pairs(self):
        rows = {
            ago(offset): {"night_start_min": start}
            for offset, start in enumerate((5, 1435, 15, 1425, 25, 1415))
        }
        for offset in range(5):
            rows[ago(offset)]["night_end_min"] = 360 + offset
        rows[DAY]["sleep"] = 6.0
        rows[ago(6)] = {"night_start_min": 1440, "night_end_min": 0}
        for offset in (-1, 7, 13, 14):
            rows[ago(offset)] = {"night_start_min": 0}

        result = daily("sleep", rows, DAY, target_hours=8.0)
        self.assertEqual(result["score"], 75.0)
        self.assertEqual(result["timing_consistency_14d"], {
            "unit": "min",
            "night_start": {"median_change": 30, "pair_n": 5},
            "night_end": {"median_change": None, "pair_n": 4},
        })

    def test_timing_baseline_uses_prior_calendar_window_and_wraps_midnight(self):
        offsets = [offset for offset in range(1, 28) if ago(offset).weekday() < 5][:13] + [28]
        rows = {
            ago(offset): {
                "sleep": 8, "night_start_min": 1430 if index % 2 else 10,
                "night_end_min": 1439.99998,
            }
            for index, offset in enumerate(offsets)
        }
        rows[ago(29)] = rows[ago(-1)] = {"sleep": 8, "night_start_min": 720, "night_end_min": 720}
        rows[DAY] = {"sleep": 8, "night_start_min": 5, "night_end_min": 1439.99996}

        baseline = daily("sleep", rows, DAY)["timing_baseline_28d"]
        self.assertEqual(baseline, {
            "method": "circular_mean", "unit": "local_min_since_midnight", "delta_unit": "min",
            "score_weight": 0, "prior_window_days": 28, "minimum_n": 14, "minimum_resultant": 0.5,
            "night_start": {
                "value": 5, "prior_n": 14, "mean": 0, "delta": 5, "resultant": 0.999,
                "weekday_n": 14, "weekend_n": 0, "weekend_shift": None,
            },
            "night_end": {
                "value": 0, "prior_n": 14, "mean": 0, "delta": 0, "resultant": 1,
                "weekday_n": 14, "weekend_n": 0, "weekend_shift": None,
            },
        })

        rows[DAY]["night_end_min"] = 1435
        self.assertEqual(daily("sleep", rows, DAY)["timing_baseline_28d"]["night_end"]["delta"], -5)

    def test_timing_baseline_requires_count_and_concentration_and_handles_opposite_clock(self):
        rows = {
            ago(offset): {
                "sleep": 8, "night_start_min": 120 if offset % 2 else 600,
                "night_end_min": 119 if offset % 2 else 601,
            }
            for offset in range(1, 14)
        }
        rows[DAY] = {"sleep": 8, "night_start_min": 1080, "night_end_min": 360}
        sparse = daily("sleep", rows, DAY)["timing_baseline_28d"]["night_start"]
        self.assertEqual(sparse["prior_n"], 13)
        self.assertGreater(sparse["resultant"], 0.5)
        self.assertIsNone(sparse["mean"])

        rows[ago(14)] = {"sleep": 8, "night_start_min": 600, "night_end_min": 601}
        baseline = daily("sleep", rows, DAY)["timing_baseline_28d"]
        self.assertEqual(baseline["night_start"]["resultant"], 0.5)
        self.assertEqual(baseline["night_start"]["mean"], 360)
        self.assertIsNone(baseline["night_start"]["delta"])
        self.assertEqual(baseline["night_end"]["prior_n"], 14)
        self.assertLess(baseline["night_end"]["resultant"], 0.5)
        self.assertIsNone(baseline["night_end"]["mean"])

    def test_timing_baseline_compares_weekends_by_wake_date_when_each_group_is_eligible(self):
        weekdays = [ago(offset) for offset in range(1, 29) if ago(offset).weekday() < 5]
        weekends = [ago(offset) for offset in range(1, 29) if ago(offset).weekday() >= 5]
        rows = {
            **{day: {"sleep": 8, "night_start_min": 1430, "night_end_min": 10} for day in weekdays},
            **{day: {"sleep": 8, "night_start_min": 10, "night_end_min": 1430} for day in weekends},
        }
        baseline = daily("sleep", rows, DAY)["timing_baseline_28d"]
        self.assertEqual(baseline["night_start"]["weekend_shift"], 20)
        self.assertEqual(baseline["night_end"]["weekend_shift"], -20)

        for day in weekends[4:]:
            del rows[day]["night_start_min"]
        for day in weekdays[10:]:
            del rows[day]["night_end_min"]
        minimum = daily("sleep", rows, DAY)["timing_baseline_28d"]
        self.assertEqual(minimum["night_start"]["weekend_shift"], 20)
        self.assertEqual(minimum["night_end"]["weekend_shift"], -20)
        del rows[weekends[3]]["night_start_min"]
        del rows[weekdays[9]]["night_end_min"]

        sparse = daily("sleep", rows, DAY)["timing_baseline_28d"]
        self.assertEqual(sparse["night_start"]["weekend_n"], 3)
        self.assertEqual(sparse["night_end"]["weekday_n"], 9)
        for clock in sparse["night_start"], sparse["night_end"]:
            self.assertIsNotNone(clock["mean"])
            self.assertIsNone(clock["weekend_shift"])

        for day in weekdays + weekends:
            rows[day].update(night_start_min=0, night_end_min=0)
        for day in weekends[:4]:
            rows[day]["night_start_min"] = 720
        for day in weekdays[:6]:
            rows[day]["night_end_min"] = 720
        dispersed = daily("sleep", rows, DAY)["timing_baseline_28d"]
        for clock in dispersed["night_start"], dispersed["night_end"]:
            self.assertIsNotNone(clock["mean"])
            self.assertIsNone(clock["weekend_shift"])

        for day in weekends:
            rows[day]["night_start_min"] = 700
        overall_dispersed = daily("sleep", rows, DAY)["timing_baseline_28d"]["night_start"]
        self.assertIsNone(overall_dispersed["mean"])
        self.assertIsNone(overall_dispersed["weekend_shift"])

        for day in weekends[:4]:
            rows[day]["night_start_min"] = 720
        for day in weekends[4:]:
            del rows[day]["night_start_min"]
        opposite = daily("sleep", rows, DAY)["timing_baseline_28d"]["night_start"]
        self.assertEqual(opposite["mean"], 0)
        self.assertIsNone(opposite["weekend_shift"])

    def test_timing_baseline_rejects_invalid_clocks_and_sleep_independently(self):
        rows = {
            ago(offset): {"sleep": 8, "night_start_min": 1200, "night_end_min": 400}
            for offset in range(1, 15)
        }
        for offset, invalid in enumerate((True, -1, 1440, float("nan"), float("inf"), None, "1200"), 15):
            rows[ago(offset)] = {"sleep": 8, "night_start_min": invalid, "night_end_min": 400}
        for offset, invalid in enumerate((True, 0, 24.01, float("nan"), float("inf"), None, -1), 22):
            rows[ago(offset)] = {"sleep": invalid, "night_start_min": 0, "night_end_min": 0}
        rows[DAY] = {"sleep": 24, "night_start_min": True, "night_end_min": 0}

        baseline = daily("sleep", rows, DAY)["timing_baseline_28d"]
        self.assertEqual(baseline["night_start"]["prior_n"], 14)
        self.assertEqual(baseline["night_start"]["mean"], 1200)
        self.assertIsNone(baseline["night_start"]["value"])
        self.assertIsNone(baseline["night_start"]["delta"])
        self.assertEqual(baseline["night_end"]["prior_n"], 21)
        self.assertEqual(baseline["night_end"]["value"], 0)
        self.assertEqual(baseline["night_end"]["delta"], -400)

        rows[DAY]["sleep"] = 0
        invalid_current = daily("sleep", rows, DAY)["timing_baseline_28d"]["night_end"]
        self.assertEqual(invalid_current["mean"], 400)
        self.assertIsNone(invalid_current["value"])
        self.assertIsNone(invalid_current["delta"])

        earliest = daily("sleep", {}, date.min)["timing_baseline_28d"]
        for clock in earliest["night_start"], earliest["night_end"]:
            self.assertEqual(clock, {
                "value": None, "prior_n": 0, "mean": None, "delta": None, "resultant": None,
                "weekday_n": 0, "weekend_n": 0, "weekend_shift": None,
            })

    def test_timing_baseline_is_sleep_only_and_has_no_scoring_effect(self):
        rows = {
            ago(offset): {"sleep": 6, "in_bed": 8, "resting_heart_rate": 60}
            for offset in range(15)
        }
        original_sleep = daily("sleep", rows, DAY)
        original_recovery = daily("recovery", rows, DAY)
        for row in rows.values():
            row.update(night_start_min=1320, night_end_min=360)

        sleep = daily("sleep", rows, DAY)
        self.assertEqual(sleep.pop("timing_baseline_28d")["night_start"]["mean"], 1320)
        self.assertEqual(sleep.pop("timing_consistency_14d"), {
            "unit": "min",
            "night_start": {"median_change": 0, "pair_n": 13},
            "night_end": {"median_change": 0, "pair_n": 13},
        })
        original_sleep.pop("timing_baseline_28d")
        original_sleep.pop("timing_consistency_14d")
        self.assertEqual(sleep, original_sleep)
        self.assertEqual(daily("recovery", rows, DAY), original_recovery)
        self.assertNotIn("timing_baseline_28d", original_recovery)
        self.assertNotIn("timing_baseline_28d", daily("strain", rows, DAY))

    def test_sleep_stage_comparison_requires_complete_staged_totals(self):
        complete = {"sleep": 8, "deep": 2, "core": 4, "rem": 2}
        for row, status, share in (
            ({**complete, "sleep": 8.05}, "insufficient_history", 25.0),
            ({**complete, "sleep": 7.95}, "insufficient_history", 25.0),
            ({**complete, "deep": 0, "core": 6, "unspecified": 0}, "insufficient_history", 0.0),
            ({**complete, "sleep": 24, "core": 20}, "insufficient_history", 8.3333),
            ({**complete, "sleep": 8.05001}, "incomplete_stages", None),
            ({**complete, "sleep": 7.94999}, "incomplete_stages", None),
            ({**complete, "sleep": 24, "core": 20.01}, "incomplete_stages", None),
            ({"sleep": 0.05, "deep": 0, "core": 0, "rem": 0}, "incomplete_stages", None),
            ({"sleep": 8, "deep": 2, "core": 6}, "incomplete_stages", None),
            ({**complete, "rem": -1}, "incomplete_stages", None),
            ({**complete, "rem": float("inf")}, "incomplete_stages", None),
            ({**complete, "rem": "2"}, "incomplete_stages", None),
            ({**complete, "unspecified": 0.001}, "incomplete_stages", None),
            ({**complete, "unspecified": -1}, "incomplete_stages", None),
            ({**complete, "unspecified": float("nan")}, "incomplete_stages", None),
            ({**complete, "unspecified": None}, "incomplete_stages", None),
            ({**complete, "sleep": 24.01}, "unavailable", None),
            ({**complete, "sleep": 0}, "unavailable", None),
            ({"deep": 2, "core": 4, "rem": 2}, "unavailable", None),
            ({"sleep": 8}, "unavailable", None),
        ):
            with self.subTest(row=row):
                comparison = daily("sleep", {DAY: row, ago(1): row}, DAY)["stage_comparison"]
                self.assertEqual(comparison["status"], status)
                self.assertEqual(comparison["confidence"], "unavailable")
                self.assertEqual(comparison["prior_n"], int(share is not None))
                self.assertEqual(comparison["deep"]["share_pct"], share)
                self.assertEqual(comparison["rem"]["share_pct"] is None, share is None)
                for stage in ("deep", "rem"):
                    for key in ("median_pct", "q1_pct", "q3_pct", "median_hours", "delta_pp"):
                        self.assertIsNone(comparison[stage][key])

    def test_sleep_stage_comparison_uses_inclusive_quartiles_of_prior_nightly_shares(self):
        current = {"sleep": 8, "deep": 2, "rem": 4, "core": 2}
        prior = (
            [{"sleep": 4, "deep": 0, "rem": 1, "core": 3}] * 4
            + [{"sleep": 8, "deep": 1, "rem": 2, "core": 5}] * 3
            + [{"sleep": 16, "deep": 4, "rem": 6, "core": 6}] * 3
            + [{"sleep": 20, "deep": 10, "rem": 0, "core": 10}] * 4
        )
        rows = {ago(offset): night for offset, night in enumerate(prior[:-1], 1)}
        rows.update({DAY: current, ago(-1): current, ago(29): current})
        sparse = daily("sleep", rows, DAY)["stage_comparison"]
        self.assertEqual(sparse["prior_n"], 13)
        self.assertEqual(sparse["status"], "insufficient_history")
        self.assertEqual(sparse["deep"]["share_pct"], 25.0)
        self.assertIsNone(sparse["deep"]["median_pct"])

        rows[ago(28)] = prior[-1]
        result = daily("sleep", rows, DAY)
        self.assertEqual(result["details"]["deep"], 2)
        self.assertEqual(result["stage_comparison"], {
            "score_weight": 0, "method": "share_of_staged_sleep",
            "prior_window_days": 28, "prior_n": 14, "minimum_n": 14,
            "status": "ok", "confidence": "limited",
            "deep": {
                "share_pct": 25.0, "median_pct": 18.75, "q1_pct": 3.125,
                "q3_pct": 43.75, "delta_pp": 6.25, "median_hours": 2.5,
            },
            "rem": {
                "share_pct": 50.0, "median_pct": 25.0, "q1_pct": 6.25,
                "q3_pct": 25.0, "delta_pp": 25.0, "median_hours": 1.0,
            },
        })

        del rows[DAY]
        unavailable = daily("sleep", rows, DAY)["stage_comparison"]
        self.assertEqual(unavailable["status"], "unavailable")
        self.assertEqual(unavailable["confidence"], "unavailable")
        self.assertEqual(unavailable["prior_n"], 14)
        self.assertEqual(unavailable["deep"], {
            "share_pct": None, "delta_pp": None,
            "median_pct": 18.75, "q1_pct": 3.125, "q3_pct": 43.75, "median_hours": 2.5,
        })

    def test_sleep_stage_comparison_does_not_affect_sleep_or_recovery_scores(self):
        rows = {
            ago(offset): {"sleep": 6, "in_bed": 8, "resting_heart_rate": 60}
            for offset in range(15)
        }
        original_sleep = daily("sleep", rows, DAY)
        original_recovery = daily("recovery", rows, DAY)
        for row in rows.values():
            row.update(deep=1, core=3, rem=2)

        sleep = daily("sleep", rows, DAY)
        self.assertEqual(sleep["stage_comparison"]["status"], "ok")
        for key in ("score", "components", "target", "scoring_target", "sleep_debt_7d", "next_night"):
            self.assertEqual(sleep[key], original_sleep[key])
        self.assertEqual(daily("recovery", rows, DAY), original_recovery)

    def test_recovery_equal_signal_weights_inverse_rhr_and_log_hrv_floors(self):
        rows = {
            ago(offset): {"heart_rate_variability": 40.0, "resting_heart_rate": 60.0, "sleep": 7.0}
            for offset in range(1, 15)
        }
        rows[DAY] = {
            "heart_rate_variability": 40.0, "resting_heart_rate": 60.0, "sleep": 3.0, "in_bed": 4.0,
        }
        self.assertEqual(daily("recovery", rows, DAY)["score"], 50.0)
        rows[DAY].update(heart_rate_variability=40.0 * exp(0.1), resting_heart_rate=56.0)
        result = daily("recovery", rows, DAY)
        self.assertEqual(result["score"], round(50 + 25 * (tanh(0.5) + tanh(1.0)), 4))
        self.assertEqual(result["higher_means"], "more favorable recovery signals relative to personal history")
        self.assertEqual(result["components"]["heart_rate_variability"]["weight"], 0.5)
        self.assertEqual(result["components"]["resting_heart_rate"]["direction"], "below")
        self.assertEqual(result["components"]["resting_heart_rate"]["weight"], 0.5)
        self.assertEqual(result["components"]["sleep"]["role"], "context")
        self.assertEqual(result["components"]["sleep"]["weight"], 0)
        sleep = daily("sleep", rows, DAY)
        self.assertEqual(sleep["score"], 43.125)
        self.assertEqual(result["components"]["sleep"]["score"], sleep["score"])
        self.assertEqual(result["components"]["sleep"]["scoring_target"], sleep["scoring_target"])
        self.assertEqual(result["quality"]["eligible_signals"], 2)
        self.assertNotIn("sleep_debt_7d", result)
        self.assertNotIn("next_night", result)

    def test_explicit_sleep_target_keeps_supplied_precision(self):
        target_hours = 8.123456
        rows = {ago(offset): {"sleep": target_hours} for offset in range(1, 15)}
        rows[DAY] = {"sleep": 6.0}

        sleep = daily("sleep", rows, DAY, target_hours=target_hours)
        recovery = daily("recovery", rows, DAY, target_hours=target_hours)
        sleep_context = recovery["components"]["sleep"]
        for kind, result in (("sleep", sleep), ("recovery", sleep_context)):
            with self.subTest(kind=kind):
                self.assertEqual(result["target"]["value"], target_hours)
                self.assertEqual(result["scoring_target"]["value"], target_hours)
                self.assertEqual(result["scoring_target"]["prior_debt"], 0.0)
                self.assertEqual(result["scoring_target"]["extra"], 0.0)
                self.assertEqual(result["score"], 73.8602)

        self.assertEqual(sleep["shortfall_7d"]["value"], 2.1235)
        self.assertEqual(sleep["next_night"]["base_target"]["value"], target_hours)
        self.assertEqual(daily("sleep", rows, DAY)["target"]["value"], 8.1235)

    def test_scoring_target_and_next_night_use_unrounded_debt_and_base(self):
        target_hours = 8.123456
        rows = {ago(offset): {"sleep": target_hours} for offset in range(8)}
        rows[DAY]["sleep"] = 8.122801
        rows[ago(7)]["sleep"] = 8.122801

        result = daily("sleep", rows, DAY, target_hours=target_hours)
        self.assertEqual(result["score"], 99.9908)
        self.assertEqual(result["scoring_target"]["prior_debt"], 0.0007)
        self.assertEqual(result["scoring_target"]["extra"], 0.0001)
        self.assertEqual(result["scoring_target"]["value"], 8.1235)
        self.assertEqual(result["sleep_debt_7d"]["value"], 0.0007)
        self.assertEqual(result["next_night"]["extra"], 0.0001)
        self.assertEqual(result["next_night"]["value"], 8.1235)

    def test_recovery_requires_history_per_signal_and_never_uses_sleep_alone(self):
        rows = {
            ago(offset): {"heart_rate_variability": 40.0, "resting_heart_rate": 60.0}
            for offset in range(1, 15)
        }
        rows[ago(14)]["heart_rate_variability"] = 0.0
        rows[DAY] = {"heart_rate_variability": 80.0, "resting_heart_rate": 60.0, "sleep": 8.0}
        result = daily("recovery", rows, DAY)
        self.assertEqual(result["score"], 50.0)
        self.assertEqual(result["confidence"], "limited")
        self.assertEqual(result["quality"]["insufficient_history"], ["heart_rate_variability"])
        self.assertEqual(result["quality"]["eligible_signals"], 1)
        self.assertEqual(result["components"]["heart_rate_variability"]["weight"], 0)
        self.assertEqual(result["components"]["resting_heart_rate"]["weight"], 1)
        rows[DAY]["resting_heart_rate"] = float("nan")
        result = daily("recovery", rows, DAY)
        self.assertIsNone(result["score"])
        self.assertIn("resting_heart_rate", result["quality"]["missing"])
        json.dumps(result, allow_nan=False)

    def test_strain_prefers_minutes_and_handles_flat_history_and_zero(self):
        rows = {
            ago(offset): {"exercise_minutes": 30.0, "active_energy": 500.0}
            for offset in range(1, 15)
        }
        for minutes, score in ((30.0, 50.0), (40.0, 100.0), (0.0, 0.0)):
            with self.subTest(minutes=minutes):
                rows[DAY] = {"exercise_minutes": minutes, "active_energy": 1000.0}
                result = daily("strain", rows, DAY)
                self.assertEqual(result["metric"], "exercise_minutes")
                self.assertEqual(result["score"], score)
                self.assertEqual(result["components"]["exercise_minutes"]["weight"], 1)
        sparse_zero = daily("strain", {DAY: {"exercise_minutes": 0.0}}, DAY)
        self.assertIsNone(sparse_zero["score"])
        self.assertEqual(sparse_zero["components"]["exercise_minutes"]["value"], 0.0)
        self.assertFalse(sparse_zero["components"]["exercise_minutes"]["missing"])
        self.assertIsNone(daily("strain", {DAY: {"exercise_minutes": 1.0}}, DAY)["score"])

    def test_strain_fallback_reports_disjoint_calendar_windows_and_coverage(self):
        rows = {ago(offset): {"active_energy": 200.0} for offset in range(7, 20)}
        rows[ago(28)] = {"active_energy": 900.0}
        rows[ago(6)] = {"active_energy": 400.0}
        rows[DAY] = {"exercise_minutes": 20.0, "active_energy": 600.0}
        rows[ago(-1)] = {"active_energy": 1000.0}
        result = daily("strain", rows, DAY)
        self.assertEqual(result["metric"], "active_energy")
        self.assertEqual(result["higher_means"], "higher activity volume relative to personal history")
        self.assertEqual(result["components"]["active_energy"]["prior_n"], 15)
        self.assertEqual(result["score"], round(100 * 14 / 15, 4))
        comparison = result["comparison_7d_vs_prior_21d"]
        self.assertEqual(comparison["unit"], "kcal/day")
        self.assertEqual(comparison["recent_7d"], {"mean": 500.0, "observed_n": 2, "missing_n": 5})
        self.assertEqual(comparison["prior_21d"], {"mean": 200.0, "observed_n": 13, "missing_n": 8})
        self.assertEqual(comparison["delta"], 300.0)

    def test_output_rounding_preserves_full_precision_for_rank_and_comparisons(self):
        rows = {ago(offset): {"exercise_minutes": 7.12341} for offset in range(1, 15)}
        rows[ago(6)]["exercise_minutes"] = 8.0
        rows[DAY] = {"exercise_minutes": 7.12344}

        result = daily("strain", rows, DAY)
        component = result["components"]["exercise_minutes"]
        self.assertEqual(result["score"], 92.8571)
        self.assertEqual(component["value"], 7.1234)
        self.assertEqual(component["baseline"], 7.1234)
        self.assertEqual(component["delta"], 0.0)
        self.assertEqual(component["direction"], "above")
        comparison = result["comparison_7d_vs_prior_21d"]
        self.assertEqual(comparison["recent_7d"]["mean"], 7.2486)
        self.assertEqual(comparison["prior_21d"]["mean"], 7.1234)
        self.assertEqual(comparison["delta"], 0.1252)
