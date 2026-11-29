"""Frozen ephemerides, aperture attribution, exposure independence and archival timing."""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy import units as u
from astropy.coordinates import EarthLocation, SkyCoord
from astropy.time import Time
from astropy.utils import iers

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "public/science"))
import verify_signals as verify

TARGET = {"id": "tic-123", "catalog_id": "TIC 123", "ra": 10.0, "dec": 35.0}
CLOCK = verify.candidate(3, 2458000, 1)
TRAIN = {
    "mission": "Kepler",
    "header_target": "KIC 42",
    "url": "https://archive.example/train",
    "sha256": "a" * 64,
    "start_bjd_tdb": 2457900,
    "end_bjd_tdb": 2457950,
}
ITEM = {"mission": "TESS", "url": "https://archive.example/test", "sha256": "b" * 64}


class VerificationTests(unittest.TestCase):
    def test_no_identifier_or_bjd_assumed_from_a_coordinate(self):
        row = {
            "pl_name": "Planet b",
            "ra": "10",
            "dec": "35",
            "tic_id": "TIC 124",
            "pl_orbper": "3.0",
            "pl_tranmid": "2458000",
            "pl_tsystemref": "BJD",
            "pl_trandur": "1.0",
        }
        entity = verify.clock_input(
            "NASA confirmed planets", row, verify.target_ids(TARGET), TARGET
        )
        self.assertEqual(entity["association"], "aperture_position_only")
        self.assertIsNone(entity["epoch_bjd_tdb"])
        result = verify.summarize(
            TARGET,
            CLOCK,
            [
                {
                    "role": "known_signals",
                    "entries": [entity],
                    "status": "complete",
                    "name": "NASA",
                }
            ],
            {"windows": []},
            {"target": TARGET},
        )
        self.assertFalse(result["catalogue_matches"][0]["consistent_clock"])
        row.update(tic_id="TIC 123", pl_tsystemref="BJD_TDB", pl_tranmid="2458001")
        entity = verify.clock_input(
            "NASA confirmed planets", row, verify.target_ids(TARGET), TARGET
        )
        self.assertEqual(entity["association"], "catalog_identifier")
        self.assertEqual(entity["epoch_bjd_tdb"], 2458001)
        self.assertFalse(
            verify.discover.match_peak(CLOCK, [entity])[0]["consistent_clock"]
        )

    def test_published_kepler_time_scale_and_flags(self):
        n = "Kepler objects of interest and false-positive flags"
        row = {
            "kepoi_name": "KOI test",
            "kepid": "2",
            "ra": "10",
            "dec": "35",
            "koi_period": "3",
            "koi_time0bk": "100",
            "koi_duration": "1.0",
            "koi_disposition": "FALSE POSITIVE",
            "koi_fpflag_ec": "1",
        }
        entry = verify.clock_input(n, row, {"KIC 2"}, TARGET)
        self.assertEqual(entry["epoch_bjd_tdb"], 2454933)
        self.assertEqual(entry["false_positive_flags"], {"koi_fpflag_ec": "1"})
        self.assertEqual(entry["disposition"], "FALSE POSITIVE")

    def test_angular_selection_wraps_and_handles_poles(self):
        self.assertIn(" OR ", verify.bounding_box({"ra": 0.0, "dec": 33}, 63))
        self.assertNotIn("ra ", verify.bounding_box({"ra": 0.0, "dec": 89.999}, 63))
        with self.assertRaises(ValueError):
            verify.cone(TARGET, -1)
        with self.assertRaises(ValueError):
            verify.candidate(3, 1500, 1)
        with self.assertRaises(ValueError):
            verify.candidate(-3, 2458000, 1)

    def test_unavailable_service_cannot_be_reported_as_empty_complete(self):
        def failure(s):
            s.body("https://archive.example/failing")

        def down(url, timeout):
            raise ValueError("archive timeout")

        with patch.object(
            verify,
            "catalogue_jobs",
            return_value=[("failed", "known_signals", failure)],
        ):
            result = verify.check_catalogues(TARGET, 63, 2, down)[0]
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["entries"], [])
        self.assertEqual(len(result["queries"]), 1)

    def test_training_products_and_exposures(self):
        def outcome(item, training, epoch=2457925):
            return verify.independent(item, training, epoch, 1 / 48)

        self.assertEqual(outcome(ITEM, None), "discovery_inputs_unspecified")
        self.assertEqual(outcome(ITEM, []), "discovery_inputs_incomplete")
        self.assertEqual(outcome(ITEM, [TRAIN]), "independent_observatory")
        self.assertEqual(
            outcome({**ITEM, "sha256": TRAIN["sha256"]}, [TRAIN]),
            "reused_discovery_product",
        )
        self.assertEqual(
            outcome({**ITEM, "url": TRAIN["url"]}, [TRAIN]), "reused_discovery_product"
        )
        self.assertEqual(
            outcome({**ITEM, "mission": "K2"}, [TRAIN]), "possible_shared_exposures"
        )
        self.assertEqual(
            outcome({**ITEM, "mission": "K2"}, [TRAIN], 2458000),
            "time_disjoint_same_observatory",
        )
        self.assertEqual(
            outcome(ITEM, [{**TRAIN, "mission": "TESS"}]), "observatory_unverified"
        )

    def test_phase_controls_gaps_and_repeated_reductions(self):
        epoch = CLOCK["epoch_bjd_tdb"]
        t = epoch + np.arange(-1, 1, 0.001)
        flux = np.ones(t.size)
        flux[abs(t - epoch) <= 0.5 / 24] = 0.995
        series = (t, flux, None, None)
        w = verify.test_epoch(series, epoch, CLOCK)
        self.assertEqual(len(w["phase_controls"]), 2)
        self.assertAlmostEqual(w["dimming_minus_control_median_ppm"], 5000, places=5)
        missing = verify.test_epoch(
            (t, flux, None, abs(t - epoch) < 1 / 24), epoch, CLOCK
        )
        self.assertEqual(missing["sampling"], "insufficient_sampling")

        def window(origin):
            return {**w, "cycle": 2, "independence": origin}

        output = verify.summarize(
            TARGET,
            CLOCK,
            [],
            {
                "windows": [
                    window("reused_discovery_product"),
                    window("position_only_source"),
                    window("independent_observatory"),
                    window("independent_observatory"),
                ]
            },
            {"target": TARGET},
        )
        self.assertEqual(output["sampled_independent_product_windows"], 2)
        self.assertEqual(output["distinct_sampled_independent_cycles"], 1)
        self.assertEqual(output["independent_cycles_dimmer_than_control_median"], 1)
        self.assertEqual(output["confirmation"], "not_established")

    def test_archive_heliocentric_time_conversion(self):
        # Forward-calculate both clocks from the same topocentric UTC times. This
        # independently checks the sign and UTC/TDB separation across two seasons.
        direction = SkyCoord(286.8 * u.deg, 49.3 * u.deg)
        site = EarthLocation.from_geodetic(-17.88 * u.deg, 28.76 * u.deg, 2300 * u.m)
        t = Time([2453200.2, 2453450.7], format="jd", scale="utc", location=site)
        with iers.conf.set_temp("auto_download", False):
            hjd = t.utc.jd + t.light_travel_time(
                direction, kind="heliocentric"
            ).to_value(u.day)
            expected = t.tdb.jd + t.light_travel_time(
                direction, kind="barycentric"
            ).to_value(u.day)
            from_archive = verify.superwasp_bjd(hjd, 286.8, 49.3)
        self.assertLess(float(np.max(abs(from_archive - expected)) * 86400), 0.025)

    def test_published_real_independent_control_and_inconclusive_signal(self):
        path = ROOT / "public/research/verification"
        evidence = [
            json.loads((path / name).read_text())
            for name in ("alpha-mensae.json", "kepler-1b-control.json")
        ]
        for report in evidence:
            self.assertEqual(report["schema"], "exo/frozen-transit-vetting/1")
            self.assertEqual(report["summary"]["confirmation"], "not_established")
            self.assertTrue(any(s["responses"] for s in report["checks"]))
        alpha, control = evidence
        self.assertEqual(alpha["summary"]["distinct_sampled_independent_cycles"], 0)
        self.assertGreater(
            control["summary"]["independent_cycles_dimmer_than_control_median"], 0
        )
        self.assertTrue(
            any(
                m["association"] == "catalog_identifier" and m["consistent_clock"]
                for m in control["summary"]["catalogue_matches"]
            )
        )


if __name__ == "__main__":
    unittest.main()
