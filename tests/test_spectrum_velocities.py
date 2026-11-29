"""Velocity sign, spectral identity, wavelength-frame and public FEROS data checks."""

import hashlib
import json
import sys
import unittest
from pathlib import Path

import numpy as np
from astropy.coordinates import SkyCoord

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "public/science"))
import rv
import spectrum_velocities as sv

PRODUCT = "https://dc.g-vo.org/getproduct/feros/data/f11881.fits"


class SpectrumVelocitiesTest(unittest.TestCase):
    def test_recovers_signed_subpixel_doppler_shifts(self):
        x = np.arange(800)

        def spectrum(shift):
            f = np.zeros_like(x, dtype=float)
            for center, width, depth in [
                (116.13, 2.3, 0.2),
                (201.76, 5.3, 0.08),
                (430.9, 3.9, 0.19),
                (506.07, 2.4, 0.13),
                (637.78, 2.1, 0.34),
                (710.11, 3.3, 0.12),
            ]:
                f -= depth * np.exp(-0.5 * ((x - shift - center) / width) ** 2)
            return f

        for pixels in [-30.28, -2.7, -0.019, 0.034, 0.83, 19.15]:
            with self.subTest(pixels=pixels):
                shift = sv.shift_one(spectrum(0), spectrum(pixels))
                self.assertAlmostEqual(shift, pixels * sv.STEP_MS, delta=2.0)
        self.assertIsNone(sv.shift_one(spectrum(0), x * 0.0))
        self.assertIsNone(sv.shift_one(None, spectrum(0)))

    def test_deduplicates_versions_and_excludes_other_fibres(self):
        table = PRODUCT + ".vot"
        rows = [
            {"url": PRODUCT},
            {"url": table},
            {"access_url": table},
            {"url": PRODUCT.replace("881.fits", "882.fits")},
            {"url": PRODUCT.replace("dc.g-vo.org", "wrong.example")},
        ]
        self.assertEqual(sv.originals(rows), {PRODUCT: [PRODUCT, table]})

    def test_fits_identity_and_time_are_independently_checked(self):
        h = {
            "INSTRUME": "FEROS",
            "OBSERVAT": "ESO-LASILLA",
            "TELESCOP": "ESO-1.52",
            "EXPTYPE": "SCIENCE",
            "OBJECT": "tau Ceti",
            "CIDENT": "HR 509",
            "RA": 26.01,
            "DEC": -15.93,
            "CTYPE1": "WAVELENGTH",
            "NAXIS": 1,
            "CRVAL1": 3530,
            "CDELT1": 0.03,
            "HISTORY": ["'BARY_CORR'", " -21.12"],
            "MJD-OBS": 51234.125,
            "EXPTIME": 60,
            "TM-START": 10800,
        }
        c = SkyCoord(26.01, -15.93, unit="deg")
        aliases = {"tauceti", "hr509"}
        self.assertEqual(
            sv.inspect_header(h, c, aliases)["archived_barycentric_ms"], -21120
        )
        for bad in [
            {"CIDENT": "R76"},
            {"DEC": 44.32},
            {"TM-START": 10500},
            {"HISTORY": []},
        ]:
            with self.subTest(**bad), self.assertRaises(ValueError):
                sv.inspect_header({**h, **bad}, c, aliases)

    def test_wavelength_frame_needs_velocity_leverage_and_atmospheric_agreement(self):
        def sample(scale, factor):
            rows = []
            for i in range(8):
                correction = i * scale
                rows.append(
                    {
                        "reference": i == 0,
                        "archived_barycentric_ms": correction,
                        "recomputed_barycentric_ms": correction,
                        "telluric_residual_ms": (factor - 1) * correction,
                        "archived_correction_change_ms": correction,
                        "telluric_shift_ms": factor * correction,
                        "telluric_region_scatter_ms": 40,
                    }
                )
            return rows

        good = sample(2050, 0.999)
        good[-1]["recomputed_barycentric_ms"] -= 1500
        rows, frame = sv.validate_series(good)
        self.assertTrue(frame["pass"])
        self.assertEqual(len(rows), 6)
        self.assertFalse(good[0]["eligible_for_screen"])
        self.assertTrue(good[-1]["quality_flags"])
        for rows in [sample(12, 1), sample(2050, 0.02)]:
            self.assertFalse(sv.validate_series(rows)[1]["pass"])
            self.assertFalse(any(row["eligible_for_screen"] for row in rows))

    def test_same_night_correlated_visits_do_not_shrink_error(self):
        rows = [
            {
                "mjd_utc_start": t,
                "time_bjd_tdb": 2400000.5 + t,
                "telluric_anchored_ms": v,
                "internal_stellar_error_ms": 3,
                "internal_telluric_error_ms": 4,
            }
            for t, v in [(51000.9, 10), (51001.1, 11), (51001.2, 12), (51001.95, 9)]
        ]
        nights, repeat = sv.nightly_series(rows)
        self.assertEqual([r["exposures"] for r in nights], [3, 1])
        self.assertEqual([r["rv_ms"] for r in nights], [11, 9])
        self.assertGreater(repeat, 0)
        self.assertEqual(nights[0]["rv_err_ms"], 5)
        self.assertEqual(
            sv.time_screen(nights)["status"], "insufficient_independent_nights"
        )

    def test_published_feros_series_matches_provenance_and_search_input(self):
        out = ROOT / "public/research/feros"
        data = json.loads((out / "tau-ceti-velocities.json").read_text())
        summary = json.loads((out / "tau-ceti-summary.json").read_text())
        self.assertEqual(data["summary"], summary)
        groups = sv.originals(sv.read_records(out / summary["input_manifest"]))
        self.assertEqual(summary["representation_count"], 246)
        self.assertEqual(len(groups), 123)
        all_rows = data["measurements"] + data["excluded"]
        self.assertEqual({r["url"] for r in all_rows}, set(groups))
        self.assertEqual(len({r["sha256"] for r in all_rows}), 123)
        (ref,) = [r for r in data["measurements"] if r["reference"]]
        self.assertEqual(ref["telluric_anchored_ms"], 0)
        self.assertEqual(ref["sha256"], summary["reference_sha256"])
        self.assertTrue(summary["wavelength_frame_check"]["pass"])
        self.assertEqual(
            summary["code_sha256"],
            hashlib.sha256(Path(sv.__file__).read_bytes()).hexdigest(),
        )
        for label, count in [
            ("velocities", "screened_exposures"),
            ("nightly", "independent_nights"),
        ]:
            t, _, errors, groups = rv.load(
                (out / f"tau-ceti-{label}.csv").read_bytes(), False
            )
            self.assertEqual(len(set(t)), summary[count])
            self.assertTrue(all(errors > 0))
            self.assertEqual(len(set(groups)), 1)
        self.assertEqual(
            sum(n["exposures"] for n in data["independent_nights"]),
            summary["screened_exposures"],
        )
        self.assertEqual(
            summary["diagnostic_periodogram"]["fit"]["observations"],
            len(data["independent_nights"]),
        )


if __name__ == "__main__":
    unittest.main()
