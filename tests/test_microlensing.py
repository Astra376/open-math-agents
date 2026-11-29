import hashlib
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "public/science"))
import microlensing as m


class KMTTests(unittest.TestCase):
    def test_native_flux_dates_quality_and_duplicates(self):
        b = b"# HJD  Delta_flux flux_err  mag  mag_err  fwhm sky secz\n2460100 4 1 20 .1 1 1 1\n2460100 5 1 20 .2 1 1 1\n2460101 4 1 70 0 1 1 1\n"
        (t, f, _err), r = m.measurements("KMTC01", "archive", "pysis", b, 2023)
        np.testing.assert_allclose(t, [10100])
        np.testing.assert_allclose(f, [1])
        self.assertEqual(r["sha256"], hashlib.sha256(b).hexdigest())
        (t, y, _err), r = m.measurements(
            "KMTC01", "archive", "diapl", b"60100 4 1 1 1 1 1\n60101 -5 1 1 1 1 1", 2023
        )
        np.testing.assert_allclose(t, [10100, 10101])
        np.testing.assert_allclose(y, [4, -5])
        (t, y, _e), _ = m.measurements(
            "KMTA01", "archive", "pysis", b"7050 18.9 .02\n7051 19.2 .01", 2015
        )
        np.testing.assert_allclose(t, [7050, 7051])
        with self.assertRaises(ValueError):
            m.measurements("KMTC01", "archive", "pysis", b"# foo bar baz\n1 2 3", 2018)

    def test_only_native_event_identity_and_reduction(self):
        text = "<b>KMT-2018-BLG-0748</b><a href=data/KB180748/diapl/KMTC01_I.diapl> <a href=data/KB180748/pysis/KMTC01_I.pysis> <a href=data/KB180749/pysis/KMTC41_I.pysis> <a href=data/KB180748/pysis/KMTC99_V.pysis>"
        with patch.object(m, "cache_read", return_value=text.encode()):
            _, _, _, links = m.target_page(m.CONTROL, Path("/unused"), False)
            self.assertEqual(list(links), ["KMTC01"])
            self.assertTrue(links["KMTC01"][0].endswith("KMTC01_I.pysis"))
            with self.assertRaises(ValueError):
                m.target_page("KMT-2018-BLG-0749", Path("/unused"), False)

    def test_holdout_uses_wings_for_blending_and_all_sites_have_separate_flux(self):
        model = lambda t: m.paczynski(t, 8100.0, 0.12, 10.0)
        t = np.linspace(8060, 8140, 321)
        a = model(t)
        channels = {
            k: (t, scale * a + offset, np.ones(len(t)) * 0.01)
            for k, scale, offset in [("KMTC01", 2, 4), ("KMTS01", 0.7, 1)]
        }
        v = m.compare_heldout(channels, "S", model, 8100.0, 10.0)
        self.assertEqual(v["n"], 49)
        self.assertLess(v["chi2"], 1e-16)
        t2, y2, _e2 = channels["KMTS01"]
        y2[abs(t2 - 8100.0) < 1] += 0.1
        self.assertGreater(
            m.compare_heldout(channels, "S", model, 8100.0, 10.0)["chi2"], 100.0
        )
        self.assertIsNone(m.compare_heldout(channels, "A", model, 8100.0, 10.0)["chi2"])

    def test_published_science_and_blind_control_are_distinguished(self):
        path = ROOT / "public/research/microlensing"
        control = json.loads((path / "known-control.json").read_text())
        blind = json.loads((path / "kmt-2019-blg-0001.json").read_text())
        self.assertEqual(control["assessment"], "published_control")
        self.assertTrue(control["comparison"]["heldout_delta_chi2"] > 0)
        self.assertTrue(control["comparison"]["heldout_measurements"] > 0)
        self.assertTrue(any(x["prior_from_publication"] for x in control["models"]))
        self.assertFalse(any(x["prior_from_publication"] for x in blind["models"]))
        for doc in (control, blind):
            self.assertEqual(
                doc["software_sha256"],
                hashlib.sha256(
                    (ROOT / "public/science/microlensing.py").read_bytes()
                ).hexdigest(),
            )
            report = m.compact_evidence(doc)
            self.assertEqual(
                report["measurements"],
                sum(x["usable"] for x in doc["products"] if x["used"]),
            )
            self.assertEqual(
                len(report["products"]),
                len({x["sha256"] for x in report["products"]}),
            )
            self.assertNotIn("period_days", report)


if __name__ == "__main__":
    unittest.main()
