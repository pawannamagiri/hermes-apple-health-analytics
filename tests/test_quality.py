from copy import deepcopy
from datetime import date, timedelta
from math import exp, log, tanh
from statistics import mean
from unittest import TestCase

from health_analytics.longitudinal import score_history
from health_analytics.quality import RECOVERY_SIGNALS, attach_quality
from health_analytics.scores import daily


DAY = date(2026, 3, 9)


def ago(days):
    return DAY - timedelta(days=days)


class QualityTests(TestCase):
    def test_split_baseline_counts_valid_days_and_gaps_across_the_boundary(self):
        rows = {ago(offset): {"sleep": 8.25} for offset in range(1, 8)}
        rows.update({ago(offset): {"sleep": 7} for offset in range(22, 29)})
        rows.update({DAY: {"sleep": 10}, ago(8): {"sleep": 0}, ago(29): {"sleep": 12}})

        def baseline():
            return daily("sleep", rows, DAY)["quality"]["baseline_evidence"]["sleep"]

        expected = {
            "unit": "h", "older_n": 7, "newer_n": 7, "median_delta": 1.25,
            "sparse_halves": [], "longest_missing_gap_days": 14,
        }
        self.assertEqual(baseline(), expected)
        rows[ago(22)]["sleep"] = float("nan")
        self.assertEqual(baseline(), {
            **expected, "older_n": 6, "median_delta": None,
            "sparse_halves": ["older"], "longest_missing_gap_days": 15,
        })

    def test_recovery_leave_one_out_rounds_the_difference_of_unrounded_scores(self):
        hrv, rhr = RECOVERY_SIGNALS
        rows = {ago(offset): {hrv: 40, rhr: 60} for offset in range(1, 29)}
        rows[DAY] = {hrv: 40 * exp(0.187123), rhr: 57.33, "sleep": 7}
        hrv_score = 50 + 50 * tanh((log(rows[DAY][hrv]) - log(40)) / 0.1 / 2)
        rhr_score = 50 + 50 * tanh((60 - rows[DAY][rhr]) / 2 / 2)
        score = mean((hrv_score, rhr_score))

        result = daily("recovery", rows, DAY)
        self.assertEqual(result["score"], round(score, 4))
        self.assertEqual(result["components"]["sleep"]["weight"], 0)
        self.assertEqual(result["quality"]["leave_one_out_points"], {
            hrv: round(rhr_score - score, 4), rhr: round(hrv_score - score, 4),
        })
        for offset in range(1, 15):
            rows[ago(offset)].update({hrv: 42, rhr: 61})
        baselines = daily("recovery", rows, DAY)["quality"]["baseline_evidence"]
        self.assertEqual(set(baselines), {hrv, rhr})
        self.assertEqual((baselines[hrv]["median_delta"], baselines[hrv]["unit"]), (2, "ms"))
        self.assertEqual((baselines[rhr]["median_delta"], baselines[rhr]["unit"]), (1, "bpm"))

        for signal in RECOVERY_SIGNALS:
            del rows[DAY][signal]
            quality = daily("recovery", rows, DAY)["quality"]
            self.assertEqual(quality["leave_one_out_points"], {hrv: None, rhr: None})

    def test_recovery_flags_only_strictly_opposing_eligible_heart_scores(self):
        hrv, rhr = RECOVERY_SIGNALS
        rows = {ago(offset): {hrv: 40, rhr: 60} for offset in range(1, 29)}
        cases = (
            (40 * exp(0.2), 64, 50, True),
            (40 * exp(-0.2), 56, 50, True),
            (40 * exp(1e-8), 60 + 2e-8, 50, True),
            (48, 56, None, False),
            (40, 64, None, False),
            (48, None, None, False),
        )
        for hrv_value, rhr_value, combined, opposing in cases:
            with self.subTest(hrv=hrv_value, rhr=rhr_value):
                rows[DAY] = {hrv: hrv_value, rhr: rhr_value, "sleep": 8}
                data = daily("recovery", rows, DAY)
                envelope = {"kind": "recovery", "data": data}
                attach_quality(envelope)
                evidence = envelope["evidence"]
                self.assertEqual("opposing_signals" in evidence["limitations"], opposing)
                if combined is not None:
                    self.assertEqual(data["score"], combined)
                    self.assertEqual(evidence["availability"], "partial")

    def test_recovery_sleep_context_uses_the_adjusted_scoring_target(self):
        hrv, rhr = RECOVERY_SIGNALS
        rows = {ago(offset): {hrv: 40, rhr: 60, "sleep": 7} for offset in range(1, 29)}
        for hours, below_target in ((8.5, True), (8.99999, True), (9, False), (9.5, False), (None, False)):
            with self.subTest(hours=hours):
                rows[DAY] = {hrv: 40, rhr: 60, "sleep": hours}
                data = daily("recovery", rows, DAY, target_hours=8)
                self.assertEqual(data["score"], 50)
                sleep = data["components"]["sleep"]
                self.assertEqual(sleep["scoring_target"]["value"], 9)
                self.assertEqual(sleep["weight"], 0)
                envelope = {"kind": "recovery", "data": data}
                attach_quality(envelope)
                self.assertEqual(envelope["evidence"], {
                    "availability": "partial" if below_target else "available",
                    "limitations": ["sleep_below_target"] if below_target else [],
                    "score_basis": [hrv, rhr],
                })

    def test_selected_strain_basis_ignores_unrelated_metrics_and_preserves_zero(self):
        energy = "active_energy"
        rows = {ago(offset): {energy: 0 if offset <= 14 else 20} for offset in range(29)}
        data = daily("strain", rows, DAY)
        self.assertEqual(data["score"], 0)
        self.assertEqual(data["quality"]["baseline_evidence"], {
            energy: {"unit": "kcal", "older_n": 14, "newer_n": 14, "median_delta": -20,
                     "sparse_halves": [], "longest_missing_gap_days": 0},
        })
        envelope = {
            "status": "ok", "kind": "strain", "data": data,
            "missing_categories": ["exercise_minutes", "sleep"],
            "provenance": {"metrics": [energy, "resting_heart_rate"]},
            "quality_flags": ["invalid_metric_value", "invalid_sleep_bounds"],
        }
        attach_quality(envelope)
        self.assertEqual(envelope["evidence"], {
            "availability": "available", "limitations": [], "score_basis": [energy],
        })

    def test_strain_evidence_when_only_one_requested_measure_is_usable(self):
        metric = "exercise_minutes"
        cases = (
            (None, 12, "volume_score_unavailable"),
            (None, 0, "volume_score_unavailable"),
            (0, None, "cardio_load_unavailable"),
            (50, float("inf"), "cardio_load_unavailable"),
        )
        for score, total, limitation in cases:
            with self.subTest(score=score, total=total):
                envelope = {"kind": "strain", "data": {
                    "score": score, "metric": metric, "cardio_load": {"total": total},
                    "components": {metric: {"weight": 1}},
                }}
                attach_quality(envelope)
                expected = {"availability": "partial", "limitations": [limitation]}
                if score is not None:
                    expected["score_basis"] = [metric]
                self.assertEqual(envelope["evidence"], expected)

    def test_strain_evidence_includes_workout_interval_availability(self):
        metric = "exercise_minutes"
        cases = (
            (50, 12, None, "partial", ["workout_intervals_unavailable"]),
            (None, 12, None, "partial", ["volume_score_unavailable", "workout_intervals_unavailable"]),
            (None, None, None, "unavailable", ["unavailable_data", "workout_intervals_unavailable"]),
            (None, None, 0, "partial", ["volume_score_unavailable"]),
            (50, None, 13.5, "available", []),
        )
        for score, total, interval_total, availability, limitations in cases:
            with self.subTest(score=score, total=total, interval_total=interval_total):
                envelope = {"kind": "strain", "data": {
                    "score": score, "metric": metric,
                    "cardio_load": {"total": total, "intervals": {
                        "total": interval_total,
                        "reason": "insufficient_coverage" if interval_total is None else None,
                        "items": [],
                    }},
                }}
                attach_quality(envelope)
                expected = {"availability": availability, "limitations": limitations}
                if score is not None:
                    expected["score_basis"] = [metric]
                self.assertEqual(envelope["evidence"], expected)

    def test_envelope_evidence_is_additive_and_uses_objective_codes(self):
        hrv, rhr = RECOVERY_SIGNALS
        rows = {ago(offset): {rhr: 60} for offset in range(15)}
        envelope = {
            "status": "ok", "kind": "recovery", "data": daily("recovery", rows, DAY),
            "missing_categories": [hrv, "private-marker"], "range": {"partial": True},
            "quality_flags": ["stale_sync", "invalid_metric_unit", "private-marker"],
        }
        original = deepcopy(envelope)
        attach_quality(envelope)
        self.assertEqual(envelope.pop("evidence"), {
            "availability": "partial", "score_basis": [rhr],
            "limitations": ["invalid_data", "missing_grants", "partial_day", "single_signal", "stale_sync",
                            "thin_coverage", "unavailable_data", "unstable_split_coverage"],
        })
        self.assertEqual(envelope, original)

    def test_balance_reports_positive_coverage_basis_counts(self):
        envelope = {"kind": "balance", "data": {
            "recovery": {"coverage": {"n": 28, "expected": 28}},
            "coverage": {"basis_counts": {"hrv_and_rhr": 20, "hrv_only": 0, "rhr_only": 8, "other": 1}},
            "association": {"by_basis": {"hrv_and_rhr": {"quality": "ok", "rho": 0}}},
        }}
        attach_quality(envelope)
        self.assertEqual(envelope["evidence"], {
            "availability": "partial", "limitations": ["single_signal"],
            "score_basis": ["hrv_and_rhr", "rhr_only"],
        })

    def test_balance_limits_evidence_without_a_usable_correlation(self):
        cases = (
            ({}, ["unavailable_data"]),
            ({"quality": "missing", "rho": None}, ["unavailable_data"]),
            ({"quality": "constant_values", "rho": None}, ["unavailable_data"]),
            ({"quality": "insufficient_pairs", "rho": None}, ["thin_coverage"]),
            ({"quality": "ok", "rho": None}, ["unavailable_data"]),
            ({"quality": "ok", "rho": 0}, []),
        )
        for association, limitations in cases:
            with self.subTest(association=association):
                envelope = {"kind": "balance", "data": {
                    "exposure": {"coverage": {"n": 28, "expected": 28}},
                    "recovery": {"coverage": {"n": 28, "expected": 28}},
                    "coverage": {"basis_counts": {"hrv_and_rhr": 28}},
                    "association": {"by_basis": {
                        "hrv_and_rhr": association, "rhr_only": {"quality": "missing", "rho": None},
                    }},
                }}
                attach_quality(envelope)
                self.assertEqual(envelope["evidence"], {
                    "availability": "partial" if limitations else "available",
                    "limitations": limitations,
                    "score_basis": ["hrv_and_rhr"],
                })

    def test_mixed_basis_score_history_has_partial_evidence(self):
        rows = {ago(offset): {"sleep": 8} for offset in range(7)}
        rows[DAY]["in_bed"] = 8
        data = score_history(rows, DAY, "sleep", days=7)
        envelope = {"kind": "score_history", "data": data}
        attach_quality(envelope)
        self.assertEqual(envelope["evidence"], {
            "availability": "partial",
            "limitations": ["fallback_sleep_target", "incomplete_debt_window", "mixed_score_bases"],
            "score_basis": ["duration_only", "duration_efficiency"],
        })

    def test_sleep_history_counts_limit_evidence_with_a_consistent_basis(self):
        for fallback_n, incomplete_n, limitations in (
            (0, 0, []), (7, 0, ["fallback_sleep_target"]), (0, 7, ["incomplete_debt_window"]),
        ):
            with self.subTest(fallback_n=fallback_n, incomplete_n=incomplete_n):
                envelope = {"kind": "score_history", "data": {
                    "metric": "sleep", "median": 80, "basis_counts": {"duration_only": 7},
                    "fallback_target_n": fallback_n, "incomplete_debt_n": incomplete_n,
                    "mixed_bases": False,
                }}
                attach_quality(envelope)
                self.assertEqual(envelope["evidence"], {
                    "availability": "partial" if limitations else "available",
                    "limitations": limitations, "score_basis": ["duration_only"],
                })

    def test_other_kinds_and_mocked_responses(self):
        cases = (
            ("workouts", {"count": 0}, "available", None),
            ("workouts", None, "unavailable", "unavailable_data"),
            ("vitals", {"respiratory_rate": {"value": 14, "prior_n": 3}}, "partial", "thin_coverage"),
            ("heart_rate_dip", {"value": 0}, "available", None),
            ("overnight", {"heart_rate": {"value": 60, "prior_n": 14}}, "available", None),
            ("trend", {"median": 2, "quality": "sparse"}, "partial", "thin_coverage"),
            ("patterns", {"sleep_variability": {"median": 7, "quality": "ok"}}, "available", None),
            ("score_history", {"median": 0, "metric": "recovery", "basis_counts": {"hrv_only": 9}},
             "partial", "single_signal"),
            ("changes", {"baseline": {"median": 7}, "reason": "insufficient_coverage"},
             "partial", "thin_coverage"),
            ("balance", {
                "recovery": {"coverage": {"n": 1, "expected": 28}},
                "association": {"by_basis": {"hrv_and_rhr": {"quality": "insufficient_pairs", "rho": None}}},
            }, "partial", "thin_coverage"),
        )
        for kind, data, availability, issue in cases:
            with self.subTest(kind=kind, data=data):
                envelope = {"kind": kind, "data": data, "provenance": None, "quality_flags": [None, {}]}
                attach_quality(envelope)
                evidence = envelope["evidence"]
                self.assertEqual(evidence["availability"], availability)
                self.assertEqual(evidence["limitations"], [issue] if issue else [])
        pending = {"kind": "sleep", "status": "pending"}
        attach_quality(pending)
        self.assertEqual(pending, {"kind": "sleep", "status": "pending"})
