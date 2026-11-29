"""Check the priority estimator against the scientific event counter."""

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public/science"))
from ground_hypotheses import event_tests
from ground_opportunity import DURATION, PERIODS, event_count, opportunity


class GroundOpportunityTests(unittest.TestCase):
    def test_matches_measured_event_coverage_and_handles_sparse_clocks(self):
        rng = np.random.default_rng(71)
        for index, period in enumerate(PERIODS):
            t = np.r_[np.sort(rng.uniform(0, 37, 1000)), 10000000.125]
            epoch = index / 7
            counts = event_tests(
                t, np.ones(len(t)), np.ones(len(t)), period, epoch, DURATION
            )
            self.assertEqual(event_count(t, period, epoch), counts["sampled_events"])

    def test_flags_duplicate_epochs_and_high_noise(self):
        rng = np.random.default_rng(44)
        t = np.arange(2454000.0, 2454160.0, 0.02)
        t = t[t % 1 < 0.32]
        value = rng.normal(1, 0.001, size=len(t))
        series = np.array([t, value, np.full(len(t), 0.001), np.zeros(len(t))])
        coverage = opportunity(series, "superwasp")
        with_dup = np.column_stack(
            [series, series[:, :20], np.array([2459000, 4, 0.001, 8])]
        )
        self.assertEqual(coverage, opportunity(with_dup, "superwasp"))
        noisy = series.copy()
        noisy[1] = rng.uniform(0.6, 1.4, size=len(t))
        poorer = opportunity(noisy, "superwasp")
        self.assertEqual(
            coverage["opportunity_fraction"], poorer["opportunity_fraction"]
        )
        self.assertGreater(
            coverage["one_percent_depth_support_fraction"],
            poorer["one_percent_depth_support_fraction"],
        )


if __name__ == "__main__":
    unittest.main()
