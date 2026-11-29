"""Regressions for the mission-specific time origin, statuses, and index identity."""

import gzip
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy.io import fits

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "public/science"))
import corot_archive as c
import history_products as history


class CoRoT(unittest.TestCase):
    def test_complete_index(self):
        directory = ROOT / "public/research/corot"
        m = json.loads((directory / "inventory.json").read_text())
        rows = []
        for shard in m["shards"]:
            data = (directory / shard["path"]).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), shard["sha256"])
            rows.extend(json.loads(gzip.decompress(data)))
        self.assertEqual(len(rows), len(set(x[0] for x in rows)))
        self.assertEqual(len(rows), m["hosts"])
        self.assertEqual(sum(len(x) - 3 for x in rows), 177382)
        self.assertTrue(all(len(set(x[3:])) == len(x) - 3 for x in rows))
        self.assertTrue(
            all(85 < a / 100000 < 115 or 265 < a / 100000 < 300 for _, a, *_ in rows)
        )
        self.assertTrue(all(-20 < r[2] / 100000 < 20 for r in rows))

    def test_native_time_flags_identity_and_alternate(self):
        star = 105608408
        target = {
            "id": f"corot-{star}",
            "catalog_id": f"CoRoT {star}",
            "mission": "CoRoT",
            "ra": 280.34,
            "dec": 6.63,
        }
        directory = "N2-4.4/2011/07/01/"
        name = "EN2_STAR_IMAG_0105608408_20110701T183050_20110705T053940.fits"
        product = {
            "url": c.BASE + directory + name,
            "corot_id": star,
            "native_run": "SRc03",
            "ra": 280.34,
            "dec": 6.63,
            "format": "corot",
        }
        primary = fits.PrimaryHDU()
        for key, value in {
            "TELESCOP": "COROT",
            "N2_VER": "4.4",
            "COROTID": star,
            "RUN_CODE": "SRc03",
            "ALPHA": 280.34,
            "DELTA": 6.63,
        }.items():
            primary.header[key] = value

        def col(name, fmt, a, unit=None):
            return fits.Column(name=name, format=fmt, array=np.asarray(a), unit=unit)

        t = np.array([55744.0, 55744.01, 55744.02])
        table = fits.BinTableHDU.from_columns(
            [
                col("DATETT", "D", t),
                col("DATEBARTT", "D", t + 0.005, "JULIAN_DAY"),
                col("WHITEFLUX", "D", [90.0, np.nan, 80.0]),
                col("STATUS", "J", [0, 0, 4]),
                col("CENX", "D", [2.0, 3.0, 5.0]),
            ],
            name="BAR",
        )
        alt = fits.BinTableHDU.from_columns(
            [
                col("DATEBARTT", "D", t),
                col("WHITEFLUXFIL", "D", [1.0, 1.0, 1.0]),
                col("STATUSFIL", "J", [1, 1, 1]),
            ],
            name="BARFILL",
        )
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            path = td / name
            fits.HDUList([primary, table, alt]).writeto(path)
            data, meta = c.read_product(path, product, target, td)
            np.testing.assert_allclose(data[0], t + 2400000.005, rtol=0, atol=1e-8)
            np.testing.assert_array_equal(data[3], [0, 1, 4])
            self.assertEqual(meta["alternative_extensions"], ["BARFILL"])
            with np.load(td / meta["diagnostic_file"]) as diag:
                np.testing.assert_array_equal(diag["BARFILL_STATUSFIL"], [1, 1, 1])
                np.testing.assert_array_equal(diag["BAR_CENX"], [2.0, 3.0, 5.0])
            for bad in [
                {"id": "corot-100000000"},
                {"id": "other", "ra": 280.34, "dec": 6.63},
                dict(target, ra=180),
            ]:
                with self.assertRaises(ValueError):
                    c.read_product(path, product, bad)
        valid, summary = history.gather(
            dict(target, products=[product]), None, indexed_only=True
        )
        self.assertEqual(len(valid), 1)
        self.assertFalse(summary["invalid"])

    def test_footprints_and_missing_target(self):
        with patch.object(c, "lookup") as lookup:
            self.assertFalse(
                c.gather_observations({"ra": 20, "dec": 0})["observations"]
            )
            lookup.assert_not_called()
            lookup.return_value = ([], "query", "digest")
            self.assertFalse(
                c.gather_observations({"ra": 89.99, "dec": 2})["observations"]
            )
            lookup.assert_called_once()


if __name__ == "__main__":
    unittest.main()
