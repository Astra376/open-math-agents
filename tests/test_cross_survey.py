"""Scientific and provenance contracts of the frozen-clock follow-up workflow."""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "public/science"))
import cross_survey as follow


def case(kind="periodic"):
    return {
        "id": "a",
        "target": "host",
        "host_name": "native-id",
        "mission": "SuperWASP",
        "ra": 45.0,
        "dec": 20.0,
        "data_url": "https://source.example/a",
        "sha256": "a" * 64,
        "evidence": {
            "kind": kind,
            "time_system": "BJD_TDB",
            "period_days": 4.0,
            "duration_hours": 2.0,
            "epoch_archive_day": 2459000.0,
            "event_epochs": [2459000.0, 2459012.0],
            "epoch_uncertainty_hours": 0.01,
            "period_uncertainty_days": 0.001,
        },
    }


class Followup(unittest.TestCase):
    def test_sparse_and_assumed_cycles(self):
        _, c, _ = follow.read_case(case("single_event"), [1, 2])
        self.assertEqual(follow.centers(c[0], 2459001, 2459100, 10), ([], 0))
        _, c, _ = follow.read_case(case("event_pair"), [2, 3])
        self.assertEqual([k["period"] for k in c], [None, None, 6.0, 4.0])
        self.assertIsNone(follow.uncertainty(c[-1], 2))
        self.assertAlmostEqual(follow.uncertainty(c[0], 0), 0.01)

    def test_native_timing_is_applied_at_each_future_epoch(self):
        obj = case("window_alias")
        obj["evidence"].update(time_system="archive JD_TT", period_days=30.0)
        target, c, _ = follow.read_case(obj, [])
        clock = c[0]
        at = follow.cycles_to_epoch(clock, 6)
        correct, allow = follow.convert_epoch(
            obj["evidence"]["epoch_archive_day"] + 180, "archive JD_TT", target
        )
        self.assertLess(abs(at - correct) * 86400, allow)
        self.assertGreater(abs(at - (clock["epoch"] + 180)) * 86400, 10)
        self.assertEqual(follow.closest(clock, at)[0], 6)
        self.assertEqual(follow.centers(clock, at - 0.1, at + 0.1, 4)[0][0][0], 6)
        obj["evidence"]["time_system"] = "approximate field-center archive BJD"
        _, c, _ = follow.read_case(obj, [])
        self.assertIsNone(follow.uncertainty(c[0], 2))
        self.assertRaises(ValueError, follow.convert_epoch, 2459000, "JD_TBD", target)

    def test_incomplete_or_unrelated_inputs(self):
        bad = case()
        bad["sha256"] = "missing"
        self.assertRaises(ValueError, follow.read_case, bad, [])
        c = case()
        bad = case()
        bad["target"] = "wrong"
        self.assertRaises(ValueError, follow.read_case, {"items": [c, bad]}, [])
        self.assertRaises(ValueError, follow.read_case, {"items": []}, [])

    def test_controlled_windows_and_duplicate_reductions(self):
        target, clocks, training = follow.read_case(case(), [])
        t = np.arange(2458997, 2459010, 0.003)
        rel = ((t - clocks[0]["epoch"] + 2) % 4) - 2
        f = np.where(abs(rel) < 1 / 24, 0.99, 1.0)
        points = [
            {"mission": "TESS", "url": str(i), "association": "catalog_identifier"}
            for i in range(3)
        ]
        inventory = {
            "target": "host",
            "ra": 45.0,
            "dec": 20.0,
            "catalog_ids": {"TIC 22": "fixture"},
            "products": points,
        }

        def read(p, *_):
            return (
                (t, f, None, None),
                {"header_target": "TIC 22", "association": "catalog_identifier"},
                ("c" if p["url"] != "2" else "d") * 64,
            )

        with patch.object(follow, "read_curve", side_effect=read):
            result = follow.evaluate(target, clocks, training, inventory, ROOT, 8, 20)
        count = result["summary"][0]["paired_controls_independent"]
        self.assertEqual(count["distinct_cycles"], 3)
        self.assertEqual(count["dimmer_than_controls"], 3)
        self.assertAlmostEqual(
            count["median_control_subtracted_depth_ppm"], 10000.0, delta=1
        )
        self.assertIn("duplicate_bytes", [r["status"] for r in result["products"]])
        for p in points:
            p["association"] = "aperture_position_only"

        def positional(p, *args):
            series, meta, sha = read(p, *args)
            meta["association"] = "aperture_position_only"
            return series, meta, sha

        with patch.object(follow, "read_curve", side_effect=positional):
            result = follow.evaluate(target, clocks, training, inventory, ROOT, 8, 20)
        self.assertEqual(
            result["summary"][0]["paired_controls_independent"]["distinct_cycles"], 0
        )
        self.assertTrue(any(w["inside"] > 0 for w in result["windows"]))

    def test_original_tess_and_ground_control(self):
        report = json.loads(
            (ROOT / "public/research/cross-survey/kepler-1b.json").read_bytes()
        )
        a, b = report["summary"]
        self.assertEqual(a["paired_controls_independent"]["dimmer_than_controls"], 8)
        self.assertGreater(
            a["paired_controls_independent"]["median_control_subtracted_depth_ppm"],
            9000,
        )
        self.assertEqual(b["nominal_exclusive_predictions"]["distinct_cycles"], 9)
        self.assertLess(
            abs(
                b["nominal_exclusive_predictions"][
                    "median_control_subtracted_depth_ppm"
                ]
            ),
            1000,
        )
        self.assertEqual(b["exclusive_with_timing_bounds"]["distinct_cycles"], 0)
        self.assertEqual(
            {p["mission"] for p in report["products"]}, {"SuperWASP", "TESS"}
        )
        self.assertEqual(report["skipped"]["discovery_product"], 2)
