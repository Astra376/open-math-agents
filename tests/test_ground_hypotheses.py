"""Regression controls for independent ground-survey forecasts and sparse dimmings."""

import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "public/science"))
import ground_hypotheses as h
import ground_surveys as ground


class GroundHypothesisTests(unittest.TestCase):
    def setUp(self):
        self.t = (
            2456000 + (np.arange(154)[:, None] + np.linspace(0.08, 0.53, 40)).ravel()
        )
        self.flux = 1 + np.random.default_rng(731).normal(0, 0.001, len(self.t))

    def search(self, periodic=(), sparse=(), cutoff=None):
        flux = self.flux.copy()
        for p, epoch, d, depth in periodic:
            mask = h.phase_mask(self.t, p, 2456000 + epoch, d)
            if cutoff is not None:
                mask &= self.t < cutoff
            flux[mask] -= depth
        for epoch, duration, depth in sparse:
            flux[abs(self.t - (2456000 + epoch)) < duration / 2] -= depth
        values = np.array(
            [self.t, flux, np.full(len(flux), 0.001), np.full(len(flux), 32)]
        )
        return ground.screen("superwasp", {}, values)

    def test_stronger_terrestrial_day_and_its_aliases_leave_true_signal(self):
        search = self.search([(1, 0.248, 0.058, 0.024), (3.713, 0.411, 0.080, 0.010)])
        self.assertTrue(
            any(p["near_solar_or_sidereal_alias"] for p in search["tested_peaks"])
        )
        fits = ground.followup_hypotheses(search)
        accepted = [p["period_days"] for p in fits if p["kind"] == "periodic"]
        self.assertEqual(len(accepted), 1)
        self.assertAlmostEqual(accepted[0], 3.713, places=3)
        self.assertGreater(search["search_passes"], 1)
        self.assertIn("timing_uncertainty", fits[0])
        self.assertIn("window_alias", [p["kind"] for p in fits])

    def test_second_planet_survives_primary_and_coincident_dates(self):
        periods = [(3.119, 0.249, 0.092, 0.027), (5.807, 0.411, 0.082, 0.012)]
        r = self.search(periods)
        hits = [p for p in r["tested_peaks"] if p["passes_locked_screen"]]
        self.assertEqual(len(hits), 2)
        for target in periods:
            self.assertTrue(
                any(abs(p["period_days"] - target[0]) < 0.002 for p in hits)
            )
        self.assertTrue(any(p["search_pass"] == "primary_windows_masked" for p in hits))

    def test_single_and_double_events_preserve_original_time_and_no_period(self):
        one = (32.31, 0.08, 0.02)
        two = (107.31, 0.08, 0.019)
        for case, kind in [([one], "single_event"), ([one, two], "event_pair")]:
            with self.subTest(kind=kind):
                report = self.search(sparse=case)
                self.assertEqual(report["status"], "screened")
                alerts = ground.followup_hypotheses(report)
                self.assertEqual(len(alerts), 1)
                self.assertEqual(alerts[0]["kind"], kind)
                self.assertNotIn("period_days", alerts[0])
                np.testing.assert_allclose(
                    alerts[0]["event_epochs"],
                    [2456000 + x[0] for x in case],
                    rtol=0,
                    atol=0.03,
                )
                self.assertEqual(alerts[0]["time_system"], "HJD_UTC")

    def test_sparse_window_needs_both_controls_and_multiple_samples(self):
        t = np.arange(48) / 240 + 2456000
        flux = np.ones(len(t))
        for edges in [[0, 1, 2, 3, 4, 5], [len(t) // 2]]:
            test = flux.copy()
            test[edges] -= 0.025
            self.assertEqual(h.sparse_search(t, test, np.full(len(t), 0.0005)), [])
        test = flux.copy()
        test[18:27] -= 0.030
        report = ground.screen(
            "superwasp",
            {},
            np.asarray([t, test, np.full(len(t), 0.0005), np.zeros(len(t))]),
        )
        self.assertEqual(report["status"], "insufficient")
        self.assertEqual(ground.followup_hypotheses(report)[0]["kind"], "single_event")

    def test_nominal_nonvariable_control_and_period_grid_beyond_sixty(self):
        quiet = self.search()
        self.assertEqual(ground.followup_hypotheses(quiet), [])
        times = 2456000 + (np.arange(360)[:, None] + np.linspace(0.08, 0.53, 8)).ravel()
        base = np.random.default_rng(425).normal(1, 0.002, len(times))
        out = ground.screen(
            "superwasp",
            {},
            np.array([times, base, np.full(len(base), 0.002), np.full(len(base), 32)]),
        )
        self.assertGreater(out["period_range_days"][1], 60)
        self.assertLessEqual(out["period_range_days"][1], 180)

    def test_holdout_flux_does_not_select_the_baseline_or_training_dips(self):
        slow = 1 + 0.045 * np.sin((self.t - self.t[0]) / 23)
        train = self.t < self.t[0] + 100
        err = np.full(len(train), 0.002)
        first, _, recipe = h.remove_slow_trend(self.t, self.flux * slow, err, train)
        altered = self.flux * slow
        altered[~train] *= np.linspace(0.7, 1.3, np.sum(~train))
        second, _, same = h.remove_slow_trend(self.t, altered, err, train)
        self.assertIn("leave-date-out", recipe)
        self.assertEqual(same, recipe)
        np.testing.assert_equal(first[train], second[train])
