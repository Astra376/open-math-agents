import hashlib
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "public/science"))
import speckle_imaging as speckle


def row(**overrides):
    return {
        "tic": 1,
        "toi": 1,
        "ra_j2000_deg": 359.99999,
        "dec_j2000_deg": 0.0,
        "epoch_decimal_year": 2020.018,
        "filter": "I",
        "min_separation_arcsec": 0.041,
        "contrasts": {0.15: 2.65, 1.0: 4.56},
        "components": "AB",
        "separation_arcsec": 0.422,
        "radial_error_mas": 2.5,
        "tangential_error_mas": 1.0,
        "position_angle_deg": 347.5,
        "delta_mag": 2.7,
        "flag": "q",
        **overrides,
    }


class SpeckleTests(unittest.TestCase):
    def test_same_passband_bounds_and_sparse_radial_sampling(self):
        r = speckle.evaluate([row()], 1, "I", [0.15, 0.422, 1.0], 25000, "I")
        near, mid, far = r["observations"][0]["limits"]
        self.assertEqual(near["depth_comparison"], "fainter_unresolved_blend_possible")
        self.assertNotIn("limiting_delta_mag", mid)
        self.assertEqual(
            far["depth_comparison"], "sensitivity_reaches_required_contrast"
        )
        self.assertAlmostEqual(
            near["secondary_full_eclipse_at_limit_ppm"], 80118.34, places=2
        )
        self.assertAlmostEqual(speckle.eclipse_bound(0), 500000)

    def test_filters_positions_components_and_empty_limits(self):
        data = [row(), row(components="AC", flag=":"), row(filter="y")]
        obs = speckle.evaluate(
            data, 1, "I", [1.0], 10000, "TESS", position=[0.00001, 0]
        )
        self.assertEqual(len(obs["observations"]), 1)
        obs = obs["observations"][0]
        self.assertEqual(
            obs["limits"][0]["depth_comparison"], "filter_conversion_required"
        )
        self.assertEqual(len(obs["companions"]), 2)
        self.assertEqual(obs["flags"], ["q", ":"])
        self.assertEqual(
            speckle.evaluate(data, 1, "I", [1], position=[1, 0])["status"],
            "position_mismatch",
        )
        self.assertEqual(
            speckle.evaluate(data[:1], 1, "y", [1])["status"], "filter_not_observed"
        )
        self.assertEqual(
            speckle.evaluate(data, 2, "y", [1])["status"], "tic_absent_from_table"
        )
        self.assertEqual(
            speckle.evaluate(data, 1, "I", [0.422])["status"],
            "requested_limits_unavailable",
        )
        for r in [row(contrasts={0.15: 0}), row(min_separation_arcsec=0.2)]:
            res = speckle.evaluate([r], 1, "I", [0.15])["observations"][0]["limits"][0]
            self.assertEqual(res["status"], "no_usable_positive_contrast_limit")

    def test_cross_survey_requires_one_exact_tic_and_position(self):
        index = {
            "tics_by_filter": {"I": [1]},
            "provenance": {"sha256": speckle.PUBLISHED_SHA},
        }
        target = {"name": "ground star", "ra": 359.99999, "dec": 0}

        def forbidden_fetch(cache):
            self.fail("Fetching an unrelated target")

        def gather(names):
            return speckle.host_followup(
                target, names, None, index=index, fetch=forbidden_fetch
            )

        self.assertEqual(gather({})["status"], "no_exact_tic")
        self.assertEqual(
            gather({"TIC 1": "SIMBAD", "TIC 2": "other"})["status"], "ambiguous_tic"
        )
        self.assertEqual(gather({"TIC 2": "SIMBAD"})["status"], "tic_absent_from_table")
        with patch.object(speckle, "records", return_value=[row()]):
            record = speckle.host_followup(
                target, {"TIC 1": "SIMBAD"}, None, index=index, fetch=lambda cache: b""
            )
        self.assertEqual(record["status"], "measured")
        self.assertEqual(
            record["bands"][0]["observations"][0]["companions"][0]["delta_mag"], 2.7
        )

    def test_published_example_and_original_byte_integrity(self):
        r = json.loads((ROOT / "public/research/imaging/soar-example.json").read_text())
        self.assertEqual(r["tic"], 158623531)
        self.assertEqual(r["provenance"]["row_count"], 647)
        self.assertEqual(r["provenance"]["sha256"], speckle.PUBLISHED_SHA)
        self.assertEqual(
            r["provenance"]["software_sha256"],
            hashlib.sha256(Path(speckle.__file__).read_bytes()).hexdigest(),
        )
        c = r["observations"][0]["companions"][0]
        self.assertEqual(
            (c["components"], c["separation_arcsec"], c["delta_mag"]),
            ("AB", 0.422, 2.7),
        )
        with self.assertRaises(ValueError):
            speckle.records(b"partial archive response")
        with self.assertRaises(ValueError):
            speckle.evaluate([row()], 1, "I", [1], 25000, None)


if __name__ == "__main__":
    unittest.main()
