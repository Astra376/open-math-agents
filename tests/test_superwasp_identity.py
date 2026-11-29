"""Regression coverage for independently matched DR1 header and body time ranges."""

import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public/science"))
import ground_surveys as g


class SuperWaspIdentityTests(unittest.TestCase):
    def setUp(self):
        self.row = {
            "sourceid": "1SWASP J163240.36-343047.8",
            "ra": 248.168167,
            "dec": -34.513286,
            "tile": "tile246054",
            "npts": 3,
            "hjdstart": 2453860.390556,
            "hjdstop": 2454615.419977,
        }
        self.header = {
            "OBJNAME": self.row["sourceid"],
            "RA_OBJ": "248.168167",
            "DEC_OBJ": "-34.513286",
            "HJD_START": "2453860.390556",
            "HJD_STOP": "2454615.419977",
            "NUMRECORDS": "3",
        }
        self.time = np.array([2453860.390556, 2453890.5, 2454614.605417])
        self.url = g.wasp_url(self.row)

    def match(self, **updates):
        header = {**self.header, **updates}
        return g.matches(
            self.row,
            "superwasp",
            self.url,
            header,
            [self.time, np.ones(len(self.time))],
        )

    def test_exact_header_identity_counts_and_one_matching_time_boundary(self):
        self.assertTrue(self.match())
        for field, wrong in [
            ("RA_OBJ", "248.75"),
            ("DEC_OBJ", "-35.0"),
            ("HJD_STOP", "2454615.9"),
            ("NUMRECORDS", "2"),
            ("OBJNAME", "wrong source"),
        ]:
            with self.subTest(field=field):
                self.assertFalse(self.match(**{field: wrong}))
        for ends in [
            [self.time[0] + 1, self.time[-1]],
            [self.time[0], self.row["hjdstop"] + 0.001],
        ]:
            self.time[[0, 2]] = ends
            self.assertFalse(self.match())
        self.time = self.time[:-1]
        self.assertFalse(self.match())

    def test_wrong_tile_cannot_supply_source_even_with_matching_metadata(self):
        self.assertFalse(
            g.matches(
                self.row,
                "superwasp",
                self.url.replace("tile246054", "tile246055"),
                self.header,
                [self.time, np.ones(3)],
            )
        )

    def test_verified_404_410_is_a_gap_and_does_not_halt_the_page(self):
        first = HTTPError(self.url, 404, "missing", {}, None)
        second = HTTPError(self.url, 410, "gone", {}, None)
        with (
            patch.object(
                g, "native_page", return_value=([self.row], True, "TAP", None)
            ),
            patch.object(g, "resolve", side_effect=first),
            patch.object(g, "urlopen", side_effect=second),
        ):
            report = g.run_query("superwasp", "ra<1", ".", None, 1)
        self.assertIsNone(report["blocked"])
        self.assertTrue(report["checkpoint"]["exhausted"])
        (receipt,) = report["checkpoint"]["objects"]
        self.assertEqual((receipt["status"], receipt["samples"]), ("unavailable", 0))
        self.assertEqual(report["results"][0]["http_statuses"], [404, 410])
        self.assertNotIn("sha256", receipt)
        self.assertEqual(receipt["data_url"], self.url)

    def test_unmatched_or_temporarily_unavailable_data_never_advance_the_cursor(self):
        for second in [
            HTTPError(self.url, 503, "busy", {}, None),
            HTTPError("https://example.org/redirect", 404, "elsewhere", {}, None),
            io.BytesIO(b"restored"),
        ]:
            with (
                self.subTest(second=second),
                patch.object(
                    g, "native_page", return_value=([self.row], True, "TAP", None)
                ),
                patch.object(
                    g,
                    "resolve",
                    side_effect=HTTPError(self.url, 404, "missing", {}, None),
                ),
                patch.object(
                    g,
                    "urlopen",
                    side_effect=second if isinstance(second, Exception) else None,
                    return_value=second,
                ),
            ):
                report = g.run_query("superwasp", "ra<1", ".", None, 1)
            self.assertEqual(report["checkpoint"]["objects"], [])
            self.assertFalse(report["checkpoint"]["exhausted"])
            self.assertEqual(report["blocked"]["key"], self.row["sourceid"])
