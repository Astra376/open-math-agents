"""Offline validation of source attribution and survey product coverage."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public/science"))
import catalog_observations as co
from publications_inventory import Source

SID = "2125982599343482624"
ANCHOR = {
    "source_id": SID,
    "ra": "291.36564",
    "dec": "42.783489",
    "ref_epoch": "2016",
    "pmra": "-109.59",
    "pmdec": "-195.85",
    "non_single_star": "0",
    "has_epoch_photometry": "false",
}
TARGET = {"catalog_id": "Gaia DR3 " + SID}
AUDIT = {
    "url": "https://gaia.aip.de/tap/sync?record",
    "sha256": "a" * 64,
    "path": "/tmp/unused",
}


class CatalogArchiveTests(unittest.TestCase):
    def test_ordinary_gaia_star_only_provides_context(self):
        with patch.object(co, "table", return_value=([ANCHOR], AUDIT)) as get:
            obs, sources, anchor = co.gaia_observations(TARGET, None)
        self.assertEqual(obs, [])
        self.assertEqual(anchor["source_id"], SID)
        self.assertEqual(get.call_count, 1)
        self.assertTrue(all(s["rows"] == 0 for s in sources))
        self.assertIn("astrometric_context", sources[0])

    def test_ambiguous_or_unpropagated_coordinate_is_not_an_identifier(self):
        target = {"ra": float(ANCHOR["ra"]), "dec": float(ANCHOR["dec"])}
        for extra in (
            [{**ANCHOR, "source_id": "17", "dec": str(target["dec"] + 0.0003)}],
            [],
        ):
            with (
                patch.object(co, "table", return_value=([ANCHOR, *extra], AUDIT)),
                self.assertRaises(ValueError),
            ):
                co.identify_gaia(target, Source("gaia", None))
        with patch.object(co, "table", return_value=([ANCHOR], AUDIT)):
            row, mode, _ = co.identify_gaia(
                {**target, "ref_epoch": 2016.0}, Source("gaia", None)
            )
            self.assertEqual((row["source_id"], mode), (SID, "unique_position"))

    def test_band_flags_and_datalink_are_verified_and_failures_visible(self):
        def reply(_source, url, _cols):
            q = parse_qs(urlsplit(url).query)
            if url.startswith(co.GAIA):
                return [{**ANCHOR, "has_epoch_photometry": "true"}], AUDIT
            if url.startswith(co.DATALINK):
                return [
                    {
                        "ID": SID,
                        "access_url": "https://gaia.aip.de/datalink/links?ID=gaiadr3.epoch_photometry",
                    }
                ], AUDIT
            b = next(v for v in ("RP", "BP", "G") if v + "rVFlag" in q)
            flags = {b + "rVFlag": "0"}
            flags.update(
                {"NG": "6"} if b == "G" else {b + "rFlag": "0", b + "uFlag": "0"}
            )
            if b == "BP":
                flags[b + "rFlag"] = "1"
            return [{"Source": SID, **flags}], AUDIT

        with patch.object(co, "table", side_effect=reply):
            obs, sources, _ = co.gaia_observations(TARGET, None)
        self.assertEqual({r["band"] for r in obs}, {"Gaia G", "Gaia RP"})
        self.assertTrue(
            any(s["status"] != "complete" and "BP" in s["name"] for s in sources)
        )
        self.assertTrue(
            all(r["verified_catalog_alias"] == "Gaia DR3 " + SID for r in obs)
        )

    def test_wise_cases_deduplicate_and_keep_saturation_out_of_counts(self):
        base = {
            "source_id": "frame1-1",
            "ra": "291.36564",
            "dec": "42.783489",
            "mjd": "57000",
            "w1mpro": "6.1",
            "w1sigmpro": ".02",
            "w2mpro": "6",
            "w2sigmpro": ".02",
            "cc_flags": "0000",
            "qual_frame": "10",
            "qi_fact": "1",
            "saa_sep": "80",
            "ph_qual": "AA",
            "w1sat": "0.2",
            "w2sat": "0",
        }
        later = {**base, "mjd": "60000", "source_id": "frame2-1"}
        target = {**ANCHOR, "pmra": "0", "pmdec": "0"}
        with patch.object(co, "table", return_value=([base, base, later], AUDIT)):
            obs, source = co.wise_observations({}, None, target)
        self.assertEqual(source["rows"], 3)
        self.assertEqual(obs[0]["reported_observations"], 2)
        self.assertEqual(obs[0]["screened_band_counts"], {"w1": 0, "w2": 2})
        self.assertEqual(obs[0]["t_max"], 60000.0)
        self.assertNotIn("verified_catalog_alias", obs[0])

    def test_failed_or_truncated_query_is_not_empty(self):
        src = Source("test", None)
        xml = b'<VOTABLE><RESOURCE><INFO name="QUERY_STATUS" value="OVERFLOW"/></RESOURCE></VOTABLE>'
        with (
            patch.object(src, "get", return_value=(xml, {})),
            self.assertRaisesRegex(ValueError, "OVERFLOW"),
        ):
            co.table(src, "https://gaia.aip.de", "source_id")
        self.assertEqual(co.solution_kind("nss_two_body_orbit", "SB1"), "spectroscopy")
        self.assertEqual(
            co.solution_kind("nss_two_body_orbit", "Orbital"), "astrometry"
        )


if __name__ == "__main__":
    unittest.main()
