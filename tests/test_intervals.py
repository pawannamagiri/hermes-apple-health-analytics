import json
import unittest
from datetime import UTC, datetime, timedelta
from math import exp, nextafter

from health_analytics.intervals import workout_intervals


START = datetime(2025, 1, 31, 12, tzinfo=UTC)


def workout(elapsed=60, *, start=START, **fields):
    return {
        "start": start,
        "end": start + timedelta(seconds=elapsed),
        "duration_minutes": elapsed / 60,
        "activity_type": "running",
        **fields,
    }


def samples(points, *, start=START, duration=0):
    return [
        (start + timedelta(seconds=offset), start + timedelta(seconds=offset + duration), bpm)
        for offset, bpm in points
    ]


class WorkoutIntervalsTests(unittest.TestCase):
    def test_elapsed_coverage_and_endpoint_weighting(self):
        # The observed span is 48 seconds inside a 60-second workout.
        readings = samples([(6, 48), (16, 96), (46, 156), (54, 180)], duration=6)
        result = workout_intervals([workout()], [readings], 60, 180)

        self.assertEqual(result["items"], [{
            "activity_type": "running",
            "observed_n": 4,
            "elapsed_minutes": 1.0,
            "covered_minutes": 0.8,
            "coverage": 0.8,
            "zone_minutes": [0.0833, 0.3333, 0.0, 0.3167, 0.0667],
            "high_intensity_minutes": 0.3833,
            "load": 0.42,
            "reason": None,
            "elapsed_differs_from_active": False,
            "source_count": 1,
            "excluded_sources": 0,
            "selection_method": "single_source",
        }])
        self.assertEqual(result["total"], 0.42)
        self.assertIsNone(result["reason"])
        self.assertEqual(result["method"], "hrr_minutes")
        self.assertEqual(result["unit"], "HRR-min")
        self.assertEqual(result["confidence"], "limited")
        self.assertEqual(result["zone_boundaries"], {
            "lower_inclusive_hrr_fractions": [0.0, 0.3, 0.4, 0.6, 0.9],
        })
        self.assertEqual(result["thresholds"], {
            "max_gap_seconds": 30,
            "min_coverage": 0.8,
            "min_observed_n": 3,
            "high_intensity_min_zone_index": 3,
            "active_duration_tolerance_seconds": 30,
        })
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)

    def test_explicit_curve_weights_each_endpoint_rate_before_summing(self):
        readings = samples([(6, 48), (16, 96), (46, 156), (54, 180)])
        for curve, a, b in (("banister_male", 0.64, 1.92), ("banister_female", 0.86, 1.67)):
            with self.subTest(curve=curve):
                result = workout_intervals([workout()], [readings], 60, 180, curve)
                expected = sum(
                    seconds / 60 * fraction * a * exp(b * fraction)
                    for seconds, fraction in [(20, 0.3), (19, 0.8), (4, 1.0)]
                )
                self.assertEqual(result["total"], round(expected, 4))
                self.assertEqual(result["items"][0]["load"], result["total"])
                self.assertEqual(result["method"], curve)
                self.assertEqual(result["unit"], "AU")
        with self.assertRaises(ValueError):
            workout_intervals([], [], 60, 180, "automatic")

    def test_exact_zone_boundaries_and_maximum(self):
        for bpm, zone in (
            (50, 0), (95.99, 0), (96, 1), (107.99, 1), (108, 2), (131.99, 2),
            (132, 3), (167.99, 3), (168, 4), (180, 4),
        ):
            with self.subTest(bpm=bpm):
                readings = samples([(0, bpm), (30, bpm), (60, bpm)])
                result = workout_intervals([workout()], [readings], 60, 180)
                item = result["items"][0]
                self.assertEqual(item["zone_minutes"], [float(index == zone) for index in range(5)])
                self.assertEqual(item["high_intensity_minutes"], float(zone >= 3))
                self.assertEqual(result["total"], round(max(0, (bpm - 60) / 120), 4))
                self.assertEqual(result["confidence"], "limited")

    def test_fractional_reference_preserves_inclusive_zone_boundaries(self):
        # At 60.1–180 bpm the 30% cut is exactly 96.07 bpm.
        readings = samples([(0, nextafter(96.07, 0)), (30, 96.06), (30, 96.08), (60, 96.07)])
        item = workout_intervals([workout()], [readings], 60.1, 180)["items"][0]
        self.assertEqual(item["zone_minutes"], [0.25, 0.75, 0.0, 0.0, 0.0])

    def test_large_internal_gap_is_uncovered_and_threshold_uses_unrounded_coverage(self):
        # Sample duration does not bridge the 31-second gap between starts.
        readings = samples([(0, 120), (30, 120), (60, 120), (91, 120), (121, 120), (151, 120), (181, 120)])
        readings[2] = (readings[2][0], readings[3][0], 120)
        for elapsed, expected in [(187.5, None), (187.500001, "insufficient_coverage")]:
            with self.subTest(elapsed=elapsed):
                result = workout_intervals([workout(elapsed)], [readings], 60, 180)
                item = result["items"][0]
                self.assertEqual(item["reason"], expected)
                self.assertEqual(item["covered_minutes"], 2.5)
                self.assertEqual(item["coverage"], 0.8)
                self.assertEqual(item["load"], 1.25 if expected is None else None)
                self.assertEqual(item["zone_minutes"], [0.0, 0.0, 2.5, 0.0, 0.0] if expected is None else None)

    def test_duplicate_starts_use_median_and_do_not_raise_observed_count(self):
        readings = samples([(0, 168), (0, 72), (0, 144), (20, 120), (40, 72)])
        result = workout_intervals([workout(40)], [readings], 60, 180)
        item = result["items"][0]
        self.assertEqual(item["observed_n"], 3)
        self.assertEqual(item["zone_minutes"], [0.1667, 0.0, 0.3333, 0.1667, 0.0])
        self.assertEqual(item["high_intensity_minutes"], 0.1667)
        self.assertEqual(item["load"], 0.3)

        readings = samples([(0, 120), (0, 120), (30, 120)])
        item = workout_intervals([workout(30)], [readings], 60, 180)["items"][0]
        self.assertEqual(item["observed_n"], 2)
        self.assertEqual(item["coverage"], 1.0)
        self.assertEqual(item["reason"], "insufficient_observations")
        self.assertIsNone(item["zone_minutes"])
        self.assertIsNone(item["high_intensity_minutes"])
        self.assertIsNone(item["load"])

    def test_elapsed_clock_remains_the_basis_when_active_minutes_differ(self):
        readings = samples([(0, 132), (30, 132), (60, 132), (90, 132)])
        for active, flag in ((0.5, True), (1.0, False), (1.5, False), (2.0, False)):
            with self.subTest(active=active):
                session = workout(90, duration_minutes=active)
                item = workout_intervals([session], [readings], 60, 180)["items"][0]
                self.assertEqual(item["elapsed_differs_from_active"], flag)
                self.assertEqual(item["elapsed_minutes"], 1.5)
                self.assertEqual(item["high_intensity_minutes"], 1.5)
                self.assertEqual(item["load"], 0.9)

    def test_invalid_reference_withholds_estimates(self):
        readings = samples([(0, 120), (30, 120), (60, 120)])
        for rest, maximum in ((None, 180), (False, 180), (0, 180), (180, 180), (181, 180),
                              (60, None), (60, float("nan")), (60, 301)):
            with self.subTest(rest=rest, maximum=maximum):
                result = workout_intervals([workout()], [readings], rest, maximum)
                item = result["items"][0]
                self.assertEqual(item["reason"], "invalid_hr_reference")
                self.assertEqual(item["coverage"], 1.0)
                self.assertIsNone(item["zone_minutes"])
                self.assertIsNone(item["high_intensity_minutes"])
                self.assertIsNone(item["load"])
                self.assertIsNone(result["total"])
                self.assertEqual(result["confidence"], "unavailable")

    def test_invalid_samples_and_contradictory_metadata_withhold_estimates(self):
        cases = (
            ({}, 181, "sample_hr_above_max"),
            ({}, 301, "invalid_sample_hr"),
            ({}, 0, "invalid_sample_hr"),
            ({}, float("nan"), "invalid_sample_hr"),
            ({"peak_heart_rate_bpm": 119}, 120, "invalid_peak_hr"),
            ({"peak_heart_rate_bpm": 181}, 120, "invalid_peak_hr"),
            ({"peak_heart_rate_bpm": 120, "mean_heart_rate_bpm": 121}, 120, "invalid_peak_hr"),
            ({"mean_heart_rate_bpm": 181}, 120, "mean_hr_above_max"),
            ({"duration_minutes": 1.51}, 120, "invalid_duration"),
            ({"duration_minutes": 0}, 120, "invalid_duration"),
        )
        for fields, bpm, reason in cases:
            with self.subTest(fields=fields, bpm=bpm):
                readings = samples([(0, 110), (0, 110), (0, bpm), (30, 110), (60, 110)])
                item = workout_intervals([workout(**fields)], [readings], 60, 180)["items"][0]
                self.assertEqual(item["reason"], reason)
                self.assertIsNone(item["zone_minutes"])
                self.assertIsNone(item["high_intensity_minutes"])
                self.assertIsNone(item["load"])
                json.dumps(item, allow_nan=False)

    def test_one_group_preserves_legacy_scores_and_failures(self):
        for points in ([(0, 120), (30, 120), (60, 120)], [(0, 120), (30, 181), (60, 120)], []):
            with self.subTest(points=points):
                readings = samples(points)
                legacy = workout_intervals([workout()], [readings], 60, 180)
                for source in ("", "Synthetic Watch"):
                    self.assertEqual(workout_intervals([workout()], [{source: readings}], 60, 180), legacy)

    def test_exact_workout_source_wins_at_shared_starts_in_either_order(self):
        sources = [
            ("Synthetic Watch", samples([(0, 132), (30, 132), (60, 132)])),
            ("Synthetic Strap", samples([(0, 96), (30, 96), (60, 96)])),
        ]
        session = workout(_workout_source="Synthetic Watch")
        result = workout_intervals([session], [dict(sources)], 60, 180)
        self.assertEqual(result, workout_intervals([session], [dict(reversed(sources))], 60, 180))
        item = result["items"][0]
        self.assertEqual(item["observed_n"], 3)
        self.assertEqual(item["zone_minutes"], [0.0, 0.0, 0.0, 1.0, 0.0])
        self.assertEqual(item["load"], 0.6)
        self.assertEqual(item["selection_method"], "workout_source_match")
        self.assertEqual(item["source_count"], 2)
        self.assertEqual(item["excluded_sources"], 1)
        self.assertNotIn("Synthetic", json.dumps(result))

        for label in (None, "synthetic watch", " Synthetic Watch "):
            with self.subTest(label=label):
                item = workout_intervals([workout(_workout_source=label)], [dict(sources)], 60, 180)["items"][0]
                self.assertEqual(item["reason"], "ambiguous_sources")

    def test_only_eligible_source_uses_full_precision_and_all_hr_checks(self):
        valid = samples([(0, 120), (30, 120), (60, 120)])
        for invalid in (
            samples([(0, 120), (24, 120), (48, 120)]),  # Just below 80%.
            samples([(0, 120), (0, 120), (30, 120)]),
            samples([(0, 120), (30, 301), (60, 120)]),
            samples([(0, 120), (30, 181), (60, 120)]),
            samples([(0, 120), (30, 141), (60, 120)]),  # Above the reported peak.
        ):
            with self.subTest(invalid=invalid):
                session = workout(60.000001, _workout_source="Watch", peak_heart_rate_bpm=140)
                result = workout_intervals([session], [{"Watch": invalid, "Strap": valid}], 60, 180)
                item = result["items"][0]
                self.assertIsNone(item["reason"])
                self.assertEqual(item["load"], 0.5)
                self.assertEqual(item["selection_method"], "only_eligible_source")
                self.assertEqual(item["source_count"], 2)
                self.assertEqual(item["excluded_sources"], 1)

    def test_unresolved_sources_withhold_reading_statistics(self):
        valid = samples([(0, 120), (30, 120), (60, 120)])
        first_half = samples([(0, 120), (15, 120), (30, 120)])
        second_half = samples([(30, 120), (45, 120), (60, 120)])
        for batch, reason in (
            ({"Watch": first_half, "Strap": second_half}, "no_eligible_source"),
            ({"Watch": first_half, "": valid}, "ambiguous_sources"),
            ({"Watch": valid, "": valid}, "ambiguous_sources"),
        ):
            with self.subTest(batch=batch):
                result = workout_intervals([workout(_workout_source="")], [batch], 60, 180)
                item = result["items"][0]
                self.assertEqual(item["reason"], reason)
                self.assertEqual(item["elapsed_minutes"], 1.0)
                self.assertEqual(item["source_count"], 2)
                self.assertEqual(item["excluded_sources"], 2)
                for field in ("observed_n", "covered_minutes", "coverage", "zone_minutes",
                              "high_intensity_minutes", "load", "selection_method"):
                    self.assertIsNone(item[field], field)
                self.assertIsNone(result["total"])

    def test_partial_and_empty_totals_and_item_order(self):
        later = START + timedelta(hours=2)
        sessions = [workout(), workout(start=later, activity_type="cycling")]
        full = [(0, 120), (30, 120), (60, 120)]
        good = samples(full)

        partial = workout_intervals(sessions, [good, []], 60, 180)
        self.assertEqual([item["activity_type"] for item in partial["items"]], ["running", "cycling"])
        self.assertEqual([item["load"] for item in partial["items"]], [0.5, None])
        self.assertIsNone(partial["total"])
        self.assertEqual(partial["reason"], "unscored_workouts")
        self.assertEqual(partial["confidence"], "limited")

        complete = workout_intervals(sessions, [good, samples(full, start=later)], 60, 180)
        self.assertEqual(complete["total"], 1.0)
        self.assertIsNone(complete["reason"])

        later_readings = samples(full, start=later)
        ambiguous = {"Watch": later_readings, "Strap": later_readings}
        partial = workout_intervals(sessions, [{"Watch": good}, ambiguous], 60, 180)
        self.assertEqual(partial["items"][0], complete["items"][0])
        self.assertEqual(partial["items"][1]["reason"], "ambiguous_sources")
        self.assertIsNone(partial["total"])
        self.assertEqual(partial["reason"], "unscored_workouts")
        self.assertEqual(partial["confidence"], "limited")

        empty = workout_intervals([], [], 60, 180)
        self.assertEqual(empty["items"], [])
        self.assertIsNone(empty["total"])
        self.assertEqual(empty["reason"], "no_recorded_workouts")
        self.assertEqual(empty["confidence"], "unavailable")

    def test_total_is_summed_before_rounding(self):
        later = START + timedelta(hours=1)
        sessions = [workout(0.005), workout(0.005, start=later)]
        points = [(0, 120), (0.0025, 120), (0.005, 120)]
        result = workout_intervals(sessions, [samples(points), samples(points, start=later)], 60, 180)
        self.assertEqual([item["load"] for item in result["items"]], [0.0, 0.0])
        self.assertEqual(result["total"], 0.0001)
