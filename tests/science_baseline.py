"""Run as: python tests/science_baseline.py, with the science requirements installed."""

import json
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public" / "science"))
from baseline import Config, Samples, binned, search_history

ORIGIN = 2458000.0


def make(
    period,
    windows,
    depth=0.0075,
    sigma=0.0006,
    duration=0.25,
    epoch=8.13,
    points_per_day=48,
):
    rng = np.random.default_rng(574031)
    parts = []
    for i, (lo, hi) in enumerate(windows):
        relative = np.arange(lo, hi, 1 / points_per_day)
        t = ORIGIN + relative
        y = (
            1
            + rng.normal(0, sigma, len(t))
            - depth
            * (
                np.abs((relative - epoch + period / 2) % period - period / 2)
                < duration / 2
            )
        )
        parts.append(
            {
                "t": t,
                "y": y,
                "dy": np.full(len(t), sigma),
                "ok": np.ones(len(t), bool),
                "source": {"segment": i, "sha256": f"{i + 1:064x}"},
            }
        )
    return parts


class HistoryTests(unittest.TestCase):
    def test_sparse_and_holdout(self):
        p = 67.3
        parts = make(
            p,
            [
                (0, 46),
                (4 * p - 12, 4 * p + 33),
                (9 * p - 25, 9 * p + 20),
                (13 * p - 38, 13 * p + 29),
            ],
        )
        args = {
            "history_min_period": 20,
            "history_max_period": 400,
            "history_durations_hours": [3, 6, 10],
            "history_max_trials": 8000,
        }
        r = search_history(parts, [], args)
        json.dumps(r, allow_nan=False)
        fits = [r["best"], *r["aliases"]]
        self.assertTrue(
            any(abs(f["period_days"] - p) < 0.05 for f in fits if f), str(fits[:4])
        )
        self.assertTrue(r["passes_training_screen"])
        self.assertGreater(r["best"]["period_days"], 15)
        self.assertEqual(r["diagnostics"]["holdout_source_indices"], [3])
        self.assertTrue(r["independent_validation"]["independent"])
        self.assertGreater(r["independent_validation"]["sampled_events"], 0)
        self.assertIn(
            r["independent_validation"]["status"],
            ("one_event_aligned", "timing_supported"),
        )
        # Change only held-out data; the training ranking and estimates must remain identical.
        hold = parts[-1]
        hold["y"] = 2 - hold["y"]
        alt = search_history(parts, [], {**args, "history_all_dates": False})
        self.assertEqual(r["best"], alt["best"])
        self.assertNotEqual(
            r["independent_validation"]["depth_ppm"],
            alt["independent_validation"]["depth_ppm"],
        )
        self.assertEqual(
            alt["independent_validation"]["status"], "timing_not_recovered"
        )
        print(
            "Sparse injected period / recovered / held-out classification:",
            p,
            r["best"]["period_days"],
            r["independent_validation"]["status"],
        )

    def test_short_period_pooled_lane(self):
        p = 3.172
        parts = make(
            p,
            [(0, 24), (95, 120), (212, 241), (408, 436)],
            depth=0.0017,
            sigma=0.0010,
            duration=0.16,
        )
        r = search_history(
            parts,
            [],
            {
                "history_max_period": 14.0,
                "history_durations_hours": [2, 4, 6],
                "history_all_dates": False,
                "history_max_trials": 9000,
            },
        )
        json.dumps(r, allow_nan=False)
        self.assertEqual(r["best"]["lane"], "short_bls_pool")
        self.assertLess(abs(r["best"]["period_days"] - p), 0.004)
        self.assertEqual(r["independent_validation"]["status"], "timing_supported")
        self.assertGreaterEqual(r["independent_validation"]["dimming_events"], 2)
        print(
            "Short injected period / recovered / held-out classification:",
            p,
            r["best"]["period_days"],
            r["independent_validation"]["status"],
        )

    def test_overlap_known_masks_and_resources(self):
        p = 42.0
        parts = make(p, [(0, 20), (15, 40), (74, 101), (194, 228)])
        # Exact duplicate product is removed; overlapping instruments stay on one side.
        parts.append(parts[0])
        known = [
            {
                "period_days": p,
                "duration_hours": 6,
                "epoch": ORIGIN + 8.13 - 2457000,
                "time_format": "btjd",
            }
        ]
        r = search_history(
            parts,
            known,
            {
                "history_short_windows": 0,
                "history_max_trials": 200,
                "history_max_boxes": 10000,
                "history_all_dates": False,
            },
        )
        s = r["diagnostics"]
        self.assertEqual(s["duplicate_products_skipped"], 1)
        self.assertGreater(s["masked_known_additional"], 0)
        self.assertTrue({0, 1}.issubset(s["training_source_indices"]))
        self.assertLess(s["training_time_bjd_tdb"][1], s["holdout_time_bjd_tdb"][0])
        self.assertLessEqual(
            sum(s["training_search"]["joint_trials_evaluated"].values()), 200
        )
        self.assertLessEqual(
            sum(s["training_search"]["predicted_boxes_evaluated"].values()), 10000
        )
        self.assertTrue(all("period_days" not in k for k in r["single_event_leads"]))
        self.assertIsNone(search_history([], [], {})["best"])
        with self.assertRaisesRegex(ValueError, "raw-row limit"):
            search_history(parts, [], {"history_max_raw": 100})

    def test_single_ground_exposures_change_the_actual_joint_fit(self):
        # Three isolated ZTF-like measurements do not have a local annulus in
        # time. The first two land in the proposed transit, the third outside.
        p = 40.0
        base = make(p, [(0, 17), (80, 97)], depth=0.003, sigma=0.0006)
        ground = {
            "t": ORIGIN + np.array([48.13, 128.13, 202.0]),
            "y": np.array([0.987, 0.987, 1.0]),
            "dy": np.array([0.00015, 0.00015, 0.00015]),
            "ok": np.ones(3, bool),
            "source": {"mission": "ground"},
        }
        c = Config.read({"history_durations_hours": [6], "history_short_windows": 0})

        def fixed(parts):
            groups, stats = binned(parts, [], c)
            ds = Samples(groups, c.durations)
            result = ds.scores(
                np.array([p]), np.array([ORIGIN + 8.13 - ds.origin]), np.array([0.25])
            )
            return result, stats, ds

        dense, _, _ = fixed(base)
        mixed, stats, _ds = fixed([*base, ground])
        ground_only, stat_ground, sparse_ds = fixed([ground])
        self.assertEqual(stats["raw_rows_modelled"], sum(len(a["t"]) for a in base) + 3)
        self.assertEqual(stats["raw_rows_dropped_for_sparsity"], 0)
        self.assertEqual(stats["raw_rows_in_runs_under_three"], 3)
        self.assertEqual(stat_ground["usable_bins"], 3)
        self.assertEqual(sparse_ds.dense_span, 0)
        self.assertEqual(int(mixed[-1][0]), int(dense[-1][0]) + 2)
        self.assertEqual(int(ground_only[-1][0]), 2)
        self.assertAlmostEqual(float(ground_only[0][0]), 13000.0, places=5)
        self.assertGreater(mixed[0][0], dense[0][0] + 2000)
        r = search_history(
            [*base, ground],
            [],
            {"history_min_period": 15, "history_durations_hours": [6]},
        )
        json.dumps(r, allow_nan=False)
        full = r["exploratory_all_dates"]
        n = stats["raw_rows_modelled"]
        self.assertEqual(full["diagnostics"]["raw_rows_in_coherent_model"], n)
        self.assertEqual(
            full["best"]["in_transit_raw_rows"]
            + full["best"]["out_of_transit_raw_rows"],
            n,
        )
        self.assertFalse(r["diagnostics"]["unmodelled_eligible_dates"])

    def test_two_event_all_dates_aliases(self):
        p = 83.0
        parts = make(p, [(0, 17), (4 * p, 4 * p + 18)], duration=0.33)
        r = search_history(
            parts,
            [],
            {
                "history_min_period": 15,
                "history_max_period": 400,
                "history_short_windows": 0,
                "history_durations_hours": [4, 8],
            },
        )
        group = r["exploratory_all_dates"]
        fits = [group["best"], *group["aliases"]]
        self.assertTrue(any(abs(x["period_days"] - p) < 0.2 for x in fits if x))
        self.assertGreaterEqual(len(group["aliases"]), 2)
        self.assertTrue(r["single_event_leads"])
        self.assertNotIn(
            r["independent_validation"]["status"],
            ("timing_supported", "one_event_aligned"),
        )
        self.assertEqual(
            group["assessment"], "exploratory_all_dates_including_any_holdout"
        )


if __name__ == "__main__":
    unittest.main()
