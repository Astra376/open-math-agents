"""Source-identity, duplicate-reduction, service-state and FITS-reader regressions."""

import csv
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public/science"))
import archive_inventory as inventory


def records(rows, columns):
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=columns)
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue()


class Revision:
    columns = (
        "obsid",
        "obs_collection",
        "obs_id",
        "target_name",
        "project",
        "provenance_name",
        "sequence_number",
        "s_ra",
        "s_dec",
        "t_min",
        "t_max",
        "t_exptime",
        "dataurl",
    )

    def __init__(self, count=2, fail_observations=False, fail_products=False):
        self.count = count
        self.fail_observations = fail_observations
        self.fail_products = fail_products

    def __call__(self, url, timeout):
        query = parse_qs(urlsplit(url).query)
        if "QUERY" in query:
            if self.fail_observations:
                raise OSError("TAP unavailable")
            rows = []
            for i in range(self.count):
                uri = "mast:HLSP/qlp/hlsp_example_" + str(i) + "_llc.fits"
                rows.append(
                    dict(
                        zip(
                            self.columns,
                            [
                                str(i + 1),
                                "HLSP",
                                "example-" + str(i),
                                "45",
                                "TESS",
                                ("QLP", "TESS-SPOC")[i % 2],
                                17,
                                13.0,
                                2.0,
                                58000,
                                58027,
                                120,
                                uri,
                            ],
                        )
                    )
                )
            return records(rows, self.columns)
        q = json.loads(query["request"][0])
        if q["service"] == "Mast.Catalogs.Filtered.Tic":
            rows = [{"ID": 45, "KIC": 23, "ra": 13.0, "dec": 2.0}]
        elif q["service"] == "Mast.Caom.Products":
            if self.fail_products:
                raise OSError("products unavailable")
            rows = []
            for n in q["params"]["obsid"].split(","):
                fn = "hlsp_example_" + str(int(n) - 1) + "_llc.fits"
                rows.append(
                    {
                        "parent_obsid": int(n),
                        "dataURI": "mast:HLSP/qlp/" + fn,
                        "productFilename": fn,
                        "size": 2000,
                    }
                )
        else:
            raise AssertionError(q)
        return json.dumps(
            {
                "status": "COMPLETE",
                "data": rows,
                "paging": {"page": 1, "pagesFiltered": 1},
            }
        )


class InventoryTests(unittest.TestCase):
    def run_inventory(self, service, **kw):
        return inventory.discover_products(
            {"catalog_id": "KIC 23"}, _fetch=service, **kw
        )

    def test_exact_cross_id_and_exposure_group(self):
        release = self.run_inventory(Revision())
        self.assertEqual(release["status"], "complete")
        self.assertIn("TIC 45", release["catalog_ids"])
        self.assertEqual(len(release["products"]), 2)
        self.assertEqual(
            {v["exposure_group"] for v in release["products"]}, {"TESS:sector:17"}
        )
        self.assertEqual(
            {v["expected_target"] for v in release["products"]}, {"TIC 45"}
        )
        self.assertTrue(all(v["size_bytes"] == 2000 for v in release["products"]))

    def test_empty_outage_and_partial_are_distinct(self):
        self.assertEqual(self.run_inventory(Revision(count=0))["status"], "complete")
        self.assertEqual(
            self.run_inventory(Revision(fail_observations=True))["status"],
            "unavailable",
        )
        fallback = self.run_inventory(Revision(fail_products=True))
        self.assertEqual(fallback["status"], "partial")
        self.assertEqual(len(fallback["products"]), 2)
        capped = self.run_inventory(Revision(), max_rows=1)
        self.assertEqual(capped["status"], "partial")
        self.assertEqual(len(capped["products"]), 1)

    def test_neighbours_and_unqualified_gaia_numbers(self):
        ids = {"TIC 45": "assignment", "Gaia DR2 50002": "catalog cross-ID"}
        names = inventory.mast_names(ids)
        row = {
            "project": "TESS",
            "target_name": "45",
            "obs_collection": "TESS",
            "s_ra": "13.1",
            "s_dec": "2",
            "obs_id": "far",
            "provenance_name": "SPOC",
        }
        a, b = inventory.observation_host(row, names, ids, {"ra": 13, "dec": 2})
        self.assertIsNone(a)
        self.assertGreater(b["separation_arcsec"], 300)
        row.update(target_name="50002", s_ra="13", provenance_name="TGLC")
        self.assertEqual(
            inventory.observation_host(row, names, ids, {"ra": 13, "dec": 2}),
            (None, None),
        )
        row.update(target_name="other")
        self.assertEqual(
            inventory.observation_host(row, names, ids, {"ra": 13, "dec": 2}),
            (None, None),
        )

    def test_k2_crosswalk_deduplicates_campaigns_and_preserves_declination_sign(self):
        response = "K2 ID,2MASS ID,RA (J2000),Dec (J2000)\ninteger,string,ra,dec\n" + (
            "211734326,08452501+1623143,08 45 24.991,-00 23 14.49\n" * 3
        )
        source = inventory.InventorySource("K2", 2, lambda *_: response)
        rows = inventory.observed_k2_ids(source, "ktc_k2_id", "211734326")
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["RAJ2000"], 131.354129, places=5)
        self.assertLess(rows[0]["DEJ2000"], 0)
        with self.assertRaisesRegex(ValueError, "outside"):
            inventory.observed_k2_ids(source, "ktc_k2_id", "123")

    def test_quarantines_unrelated_filename(self):
        r = {
            "dataURI": "mast:TESS/product/tess12345-s0017-0000000000000024-0001-s_lc.fits",
            "productFilename": "tess12345-s0017-0000000000000024-0001-s_lc.fits",
        }
        self.assertIsNone(inventory.lightcurve(r, {}, ("TESS", "TIC 45", 0)))


class ReaderTests(unittest.TestCase):
    def setUp(self):
        try:
            import numpy as np
            from astropy.io import fits
        except ImportError:
            self.skipTest("Science client dependencies are not installed")
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "q.fits"
        primary = fits.PrimaryHDU()
        primary.header["TICID"] = 45
        h = fits.BinTableHDU.from_columns(
            [
                fits.Column(name="TIME", format="D", array=np.array([10.0, 11.0])),
                fits.Column(name="cal_psf_flux", format="D", array=[1.0, 0.99]),
                fits.Column(name="TESS_flags", format="J", array=[0, 0]),
                fits.Column(name="TGLC_flags", format="J", array=[0, 4]),
            ]
        )
        for k, v in {
            "TIMEUNIT": "d",
            "TIMESYS": "TDB",
            "BJDREFI": 2457000,
            "SECTOR": 17,
        }.items():
            h.header[k] = v
        fits.HDUList([primary, h]).writeto(self.path)
        self.product = {
            "pipeline": "TGLC",
            "mission": "TESS",
            "expected_target": "TIC 45",
            "segment": 17,
            "match_method": "TIC catalog KIC cross-ID",
        }

    def test_clock_and_quality(self):
        (t, flux, err, quality), meta = inventory.read_product(
            self.path, self.product, {"catalog_id": "KIC 23"}
        )
        self.assertEqual(list(t), [2457010, 2457011])
        self.assertEqual(list(quality), [0, 1])
        self.assertEqual(meta["header_target"], "TIC 45")
        self.assertIsNone(err)
        self.assertEqual(len(flux), 2)

    def test_qlp_v02_corrected_aperture(self):
        from astropy.io import fits

        with fits.open(self.path) as hdus:
            h = fits.BinTableHDU.from_columns(
                [
                    hdus[1].columns["TIME"],
                    fits.Column(name="DET_FLUX", format="D", array=[1.0, 0.99]),
                    fits.Column(name="DET_FLUX_ERR", format="D", array=[0.01, 0.02]),
                    fits.Column(name="QUALITY", format="J", array=[0, 8]),
                ]
            )
            for key in ("TIMEUNIT", "TIMESYS", "BJDREFI", "SECTOR"):
                h.header[key] = hdus[1].header[key]
            qlp = self.path.with_name("qlp.fits")
            fits.HDUList([hdus[0].copy(), h]).writeto(qlp)
        (time, flux, error, flags), meta = inventory.read_product(
            qlp, {**self.product, "pipeline": "QLP"}, {"catalog_id": "KIC 23"}
        )
        self.assertEqual(meta["flux_column"], "DET_FLUX")
        self.assertEqual(list(time), [2457010, 2457011])
        self.assertEqual(list(flux), [1.0, 0.99])
        self.assertEqual(list(error), [0.01, 0.02])
        self.assertEqual(list(flags), [0, 1])

    def test_wrong_id_and_unvalidated_format(self):
        with self.assertRaisesRegex(ValueError, "identity"):
            inventory.read_product(
                self.path,
                {**self.product, "expected_target": "TIC 46"},
                {"catalog_id": "KIC 23"},
            )
        with self.assertRaisesRegex(ValueError, "assignment catalog"):
            inventory.read_product(self.path, self.product, {"catalog_id": "TIC 46"})
        with self.assertRaisesRegex(ValueError, "No verified automatic"):
            inventory.read_product(
                self.path,
                {**self.product, "pipeline": "KEPSEISMIC"},
                {"catalog_id": "KIC 23"},
            )


if __name__ == "__main__":
    unittest.main()
