"""Guard calibrated KPF velocities against wrong-target, timing and quality errors."""

import io
import json
import sys
import unittest
from pathlib import Path

from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.time import Time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "public/science"))
import kpf_velocities as kpf

KEY = "KP.20251106.40762.79.fits"
TARGET = {
    "ra": 26.017,
    "dec": -15.938,
    "fits_gaia_id": "DR3_test",
    "aliases": ["HD 10700"],
}


def product(**edits):
    c = SkyCoord(TARGET["ra"], TARGET["dec"], unit="deg")
    t = Time("2025-11-06T11:20:00", scale="utc", location=kpf.SITE)
    jd = (t.tdb + t.light_travel_time(c)).jd
    primary = fits.PrimaryHDU()
    h = primary.header
    h.update(
        {
            "KOAID": KEY,
            "DATALVL": 2,
            "INSTRUME": "KPF",
            "IMTYPE": "Object",
            "SCI-OBJ": "Target",
            "GAIAID": "DR3_test",
            "TARGNAME": "HD 10700",
            "TARGRA": "01:44:04.08",
            "TARGDEC": "-15:56:16.8",
            "TIMCHKL2": 1,
            "DATAPRL2": 1,
            "CCFBJD": jd,
            "CCFBCV": c.radial_velocity_correction(obstime=t).to_value(u.km / u.s),
            "DATE-MID": t.utc.isot,
            "DATE-BEG": "2025-11-06T11:19:30",
            "DATE-END": "2025-11-06T11:20:30",
            "DRPTAG": "test",
        }
    )
    h["CCFRV"] = (-17.0, "RV combined across sci fibers and chips (km/s)")
    h["CCFERV"] = (0.003, "Uncertainty on CCFRV (km/s)")
    h["CCFRVC"] = (20.3, "Cal fiber RV combined across both chips (km/s)")
    h.update(edits)
    rv = fits.BinTableHDU.from_columns(
        [
            fits.Column(name=k, format="D", array=[jd if k == "CCFBJD" else 1.0] * 10)
            for k in ["RV", "RV error", "CCFBJD", "Bary_RVC", "CCF Weights"]
        ],
        name="RV",
    )
    rv.header["CCD1RV"] = (-17.1, "Bary-corrected RV (km/s)")
    rv.header["CCD2RV"] = (-16.9, "Bary-corrected RV (km/s)")
    stream = io.BytesIO()
    fits.HDUList([primary, rv]).writeto(stream)
    return stream.getvalue()


class KPFTest(unittest.TestCase):
    def test_reads_stellar_velocity_only_and_preserves_calibration_exclusion(self):
        r = kpf.extract(product(WLSL1=0), KEY, TARGET)
        self.assertEqual(r["rv_ms"], -17000)
        self.assertEqual(r["formal_rv_error_ms"], 3)
        self.assertFalse(r["eligible_exposure"])
        self.assertIn("WLSL1", r["screen_exclusion_reasons"])
        self.assertIn("no_verified_drift_correction", r["screen_exclusion_reasons"])

    def test_fails_closed_for_disagreements(self):
        for patch in [
            {"GAIAID": "wrong"},
            {"CCFBJD": 2460982.5},
            {"CCFBCV": 30},
            {"CCFERV": -1.0},
            {"DATALVL": 0},
        ]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                kpf.extract(product(**patch), KEY, TARGET)
        with self.assertRaises(ValueError):
            kpf.extract(b'{"status":"error"}', KEY, TARGET)

    def test_issued_fits_and_evidence(self):
        d = ROOT / "public/research/kpf"
        p = json.loads((d / "velocity-report.json").read_text())
        self.assertEqual(
            (
                p["input_exposures"],
                p["indexed_level2_velocity_products"],
                p["measured_exposures"],
            ),
            (865, 2, 2),
        )
        self.assertEqual((p["quality_eligible_exposures"], p["utc_dates"]), (0, 1))
        for r in p["measurements"]:
            self.assertIn("nph-dnloadL1data", r["download"])
            self.assertEqual(len(r["sha256"]), 64)
            self.assertFalse(r["qc"]["WLSL1"])


if __name__ == "__main__":
    unittest.main()
