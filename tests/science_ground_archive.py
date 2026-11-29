"""Regression tests for the ZTF DR24 archive and measurement conversion."""

import csv
import io
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from astropy.time import Time
from astropy.utils import iers

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public/science"))
import ground_archive as ground

STAR = {"name": "KIC 123", "ra": 298.0, "dec": 29.0}
COLUMNS = "oid,ra,dec,field,ccdid,qid,fid,nobsrel\n"
ROW = "686103400034440,298.00002,29.00001,686,3,4,1,4\n"


def inventory(payload, latest=24):
    with (
        patch.object(
            ground, "_latest_public_release", return_value=(latest, ground.TAP)
        ),
        patch.object(ground, "urlopen", return_value=io.BytesIO(payload.encode())),
    ):
        return ground.discover_products(STAR)


class GroundArchive(unittest.TestCase):
    def test_match_and_released_epochs(self):
        result = inventory(COLUMNS + ROW)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["products"][0]["nobs"], 4)
        self.assertIn("ztf_dr24", result["products"][0]["url"])
        self.assertIn(
            "ztf_000686_zg_c03_q4_dr24.parquet", result["products"][0]["bulk_url"]
        )
        empty = inventory(COLUMNS)
        self.assertEqual(empty["sources"][0]["status"], "no_match")
        with patch.object(ground, "urlopen", side_effect=TimeoutError("timeout")):
            self.assertEqual(ground.discover_products(STAR)["status"], "unavailable")

    def test_unverified_release_is_partial(self):
        result = inventory(COLUMNS + ROW, latest=25)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["sources"][0]["latest_public_release"], 25)
        self.assertTrue(result["products"])
        self.assertIn("ztf_dr24", result["products"][0]["url"])

    def test_crowding_and_motion(self):
        rows = ROW + "686103400034450,298.00022,29.00001,686,3,4,1,8\n"
        result = inventory(COLUMNS + rows)
        self.assertFalse(result["products"])
        self.assertEqual(result["sources"][0]["status"], "ambiguous")
        self.assertEqual(
            ground.discover_products(dict(STAR, pmra=540))["sources"][0]["status"],
            "unsupported",
        )

    def test_midpoint_conversion_quality_duplicates_and_normalization(self):
        product = inventory(COLUMNS + ROW)["products"][0]
        pos = ground._coord(product["ra"], product["dec"])
        utc = Time(
            [58691.25, 58691.50, 58692.25, 58692.25],
            format="mjd",
            scale="utc",
            location=ground.PALOMAR,
        )
        with iers.conf.set_temp("auto_download", False):
            hjd = utc.jd + utc.light_travel_time(pos, "heliocentric").value
            expected = (utc.tdb + utc.light_travel_time(pos, "barycentric")).jd
        with TemporaryDirectory() as directory:
            path = Path(directory) / "curve.csv"
            fields = [
                "oid",
                "expid",
                "hjd",
                "mag",
                "magerr",
                "catflags",
                "filtercode",
                "ra",
                "dec",
                "exptime",
            ]
            with path.open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=fields)
                writer.writeheader()
                for i in range(4):
                    writer.writerow(
                        {
                            "oid": product["oid"],
                            "expid": [8, 9, 10, 10][i],
                            "hjd": hjd[i],
                            "mag": [10.0, 35.0, 9.0, 11.0][i],
                            "magerr": [0.01, 0.02, 0.20, 0.02][i],
                            "catflags": [0, 32768, 0, 0][i],
                            "filtercode": "zg",
                            "ra": product["ra"],
                            "dec": product["dec"],
                            "exptime": 30,
                        }
                    )
            (t, f, s, _), header = ground.read_product(path, product, STAR)
            self.assertTrue(np.all(np.abs(t - expected[[0, 3]]) * 86400 < 0.005))
            self.assertAlmostEqual(f[0] / f[1], 10**0.4)
            self.assertTrue(np.all(s > 0))
            self.assertEqual(header["rows_rejected"], 2)
            self.assertEqual(header["normalization_magnitude"], 10.5)
            with self.assertRaisesRegex(ValueError, "Wrong stellar dossier"):
                ground.read_product(path, product, dict(STAR, name="KIC 432"))


if __name__ == "__main__":
    unittest.main()
