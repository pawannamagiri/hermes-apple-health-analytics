import unittest
from datetime import date, timedelta
from math import exp

from health_analytics.scores import daily


DAY = date(2026, 2, 1)
HRV = "heart_rate_variability"
RHR = "resting_heart_rate"


class RecoveryEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.rows = {
            DAY - timedelta(days=offset): {HRV: 40, RHR: 60, "sleep": 8}
            for offset in range(1, 29)
        }
        self.rows[DAY] = {HRV: 40 * exp(0.3), RHR: 66, "sleep": 10}

    def test_opposing_signals_balance_and_remaining_signal_takes_full_weight(self):
        result = daily("recovery", self.rows, DAY)
        self.assertEqual(result["score"], 50)
        for metric, expected in ((HRV, 95.2574), (RHR, 4.7426)):
            component = result["components"][metric]
            self.assertEqual((component["score"], component["weight"]), (expected, 0.5))

        del self.rows[DAY][RHR]
        result = daily("recovery", self.rows, DAY)
        self.assertEqual(result["score"], 95.2574)
        for metric, expected, weight in ((HRV, 95.2574, 1), (RHR, None, 0)):
            component = result["components"][metric]
            self.assertEqual((component["score"], component["weight"]), (expected, weight))

    def test_sleep_and_other_measurements_do_not_change_autonomic_score(self):
        abundant = daily("recovery", self.rows, DAY)
        for day, row in self.rows.items():
            if day != DAY:
                row.update(wrist_temperature=36, exercise_minutes=30, active_energy=450,
                           respiratory_rate=15, heart_rate=55, hrv_sdnn=40)
        self.rows[DAY].update(sleep=2, wrist_temperature=39, exercise_minutes=180,
                              active_energy=1400, respiratory_rate=27, heart_rate=100, hrv_sdnn=8)
        short = daily("recovery", self.rows, DAY)

        self.assertEqual(abundant["score"], short["score"])
        for metric in (HRV, RHR):
            self.assertEqual(abundant["components"][metric], short["components"][metric])
        for result, expected in ((abundant, 100), (short, 25)):
            sleep = result["components"]["sleep"]
            self.assertEqual((sleep["score"], sleep["weight"]), (expected, 0))


if __name__ == "__main__":
    unittest.main()
