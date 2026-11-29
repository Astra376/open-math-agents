"""Offline checks for generic archive intake; files use independent publisher metadata."""

import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from astropy import units as u
from astropy.coordinates import EarthLocation, SkyCoord
from astropy.io import fits
from astropy.table import Table
from astropy.time import Time
from astropy.utils import iers

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public/science"))
from vo_timeseries import inspect_product

TARGET = {"catalog_id": "TIC 123", "ra": 120.0, "dec": 15.0}


class GenericArchiveTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "archive.data"

    def read(self, obs=None):
        return inspect_product(self.path, obs or {}, TARGET)

    def test_ecsv_separate_filters_source_flags_errors_and_dedup(self):
        table = Table(
            {
                "TIC": [123, 123, 123, 123, 123, 123, 765, 123],
                "BJD_TDB": 2459000.0 + np.array([1, 2, 2, 3, 1, 2, 4, 5]),
                "mag": [15, 16, 15.5, 14, 17, 18, 5, 4] * u.mag,
                "e_mag": [0.1, 0.09, 0.01, 0.3, 0.1, 0.2, 0.1, 0.1] * u.mag,
                "filter": ["g", "g", "g", "g", "r", "r", "g", "g"],
                "flags": [0, 0, 0, 1, 0, 0, 0, 1],
            },
            meta={"quality_good": 0, "instrument": "survey camera"},
        )
        table.write(self.path, format="ascii.ecsv")
        out = self.read()
        self.assertEqual(
            (out["status"], out["type"]), ("accepted", "photometry"), out["reasons"]
        )
        self.assertEqual([x["header"]["rows_used"] for x in out["series"]], [2, 2])
        row = out["series"][0]
        self.assertEqual(row["header"]["duplicate_rows"], 1)
        t, v, e, _ = row["series"]
        np.testing.assert_allclose(t, [2459001, 2459002])
        self.assertAlmostEqual(v[1] / v[0], 10 ** (-0.4 * 0.5))
        self.assertAlmostEqual(e[1] / v[1], 0.4 * np.log(10) * 0.01)

    def test_votable_timesys_and_ucd_columns(self):
        self.path.write_text("""<?xml version="1.0"?><VOTABLE version="1.4" xmlns="http://www.ivoa.net/xml/VOTable/v1.3"><RESOURCE>
        <TIMESYS ID="tcs" timeorigin="MJD-origin" timescale="TDB" refposition="BARYCENTER"/>
        <TABLE><FIELD name="Star" datatype="char" arraysize="*"/>
        <FIELD name="Epoch" datatype="double" unit="d" ucd="time.epoch" ref="tcs"/>
        <FIELD name="Brightness" datatype="double" unit="Jy" ucd="phot.flux.density;em.opt.V"/>
        <FIELD name="Precision" datatype="double" unit="mJy" ucd="stat.error;phot.flux.density;em.opt.V"/>
        <DATA><TABLEDATA><TR><TD>TIC 123</TD><TD>59000</TD><TD>10</TD><TD>100</TD></TR>
        <TR><TD>TIC 123</TD><TD>59001</TD><TD>8</TD><TD>90</TD></TR></TABLEDATA></DATA></TABLE></RESOURCE></VOTABLE>""")
        out = self.read()
        self.assertEqual(out["status"], "accepted", out["reasons"])
        row = out["series"][0]
        self.assertEqual(row["header"]["band"], "em.opt.v")
        np.testing.assert_allclose(row["series"][0], [2459000.5, 2459001.5])
        np.testing.assert_allclose(row["series"][2], [0.1 / 9, 0.09 / 9])

    def test_csv_rv_units_frames_and_instrument_groups(self):
        self.path.write_text(
            "BJD_TDB,object,RV,e_RV,inst\n2459001,TIC 123,2,.03,A\n2459002,TIC 123,3,.05,A\n2459001,TIC 123,20,.10,B\n2459002,TIC 123,23,.11,B\n"
        )
        schema = {"columns": {"RV": {"unit": "km/s"}, "e_RV": {"unit": "m/s"}}}
        self.assertEqual(self.read(schema)["status"], "specialist_followup")
        out = self.read({**schema, "specsys": "BARYCENT"})
        self.assertEqual(
            (out["status"], out["type"]),
            ("accepted", "radial_velocity"),
            out["reasons"],
        )
        self.assertEqual([x["header"]["instrument"] for x in out["series"]], ["A", "B"])
        t, v, e, _ = out["series"][0]["series"]
        np.testing.assert_allclose(v, [2000.0, 3000.0])
        np.testing.assert_allclose(e, [0.03, 0.05])
        self.assertTrue(np.all(np.diff(t) > 0))

    def test_missing_time_or_identity_is_never_rescued_by_pointing(self):
        self.path.write_text(
            "BJD,object,mag,e_mag,band\n2459001,TIC 123,2,.1,V\n2459002,TIC 123,3,.1,V\n"
        )
        self.assertIn("scale", str(self.read()["reasons"]))
        self.path.write_text("BJD_TDB,mag,e_mag,band\n2459001,2,.1,V\n2459002,3,.1,V\n")
        out = self.read(
            {
                "target_name": "TIC 123",
                "expected_target": "TIC 123",
                "s_ra": 120.0,
                "s_dec": 15.0,
            }
        )
        self.assertEqual(out["status"], "specialist_followup")
        self.assertIn("footprint", str(out["reasons"]))

    def test_position_match_requires_uniqueness_within_resolution(self):
        self.path.write_text(
            "BJD_TDB,source_id,RA_ICRS,DE_ICRS,mag,e_mag,band\n2459001,40,120,15,2,.1,V\n2459002,40,120,15,3,.1,V\n"
        )
        schema = {
            "columns": {"RA_ICRS": {"unit": "deg"}, "DE_ICRS": {"unit": "deg"}},
            "s_resolution": 3,
        }
        self.assertEqual(self.read(schema)["status"], "accepted")
        with self.path.open("a") as f:
            f.write("2459002,41,120.0006,15,4,.1,V\n")
        out = self.read(schema)
        self.assertEqual(out["status"], "specialist_followup")
        self.assertIn("resolution", str(out["reasons"]))

    def test_fits_geocenter_and_relative_seconds(self):
        cols = [
            fits.Column(
                name="TIME", format="D", unit="s", array=[0.0, 86400.0, 2 * 86400]
            ),
            fits.Column(name="FLUX", format="D", unit="Jy", array=[5.0, 4.0, 5.0]),
            fits.Column(name="FLUX_ERR", format="D", unit="mJy", array=[5.0, 5.0, 5.0]),
        ]
        hdu = fits.BinTableHDU.from_columns(cols)
        hdu.header.update(
            {
                "OBJECT": "TIC 123",
                "TIMESYS": "UTC",
                "TREFPOS": "GEOCENTER",
                "MJDREF": 59000.0,
                "FILTER": "V",
                "TIMEUNIT": "s",
                "TIMEPIXR": 0.0,
                "TIMEDEL": 40.0,
            }
        )
        hdu.writeto(self.path)
        out = self.read()
        self.assertEqual(out["status"], "accepted", out["reasons"])
        t, _, dy, _ = out["series"][0]["series"]
        with iers.conf.set_temp("auto_download", False):
            raw = Time(
                59000.0 + np.arange(3) + 20 / 86400.0,
                format="mjd",
                scale="utc",
                location=EarthLocation.from_geocentric(0 * u.m, 0 * u.m, 0 * u.m),
            )
            expected = (
                raw.tdb + raw.light_travel_time(SkyCoord(120 * u.deg, 15 * u.deg))
            ).jd
        np.testing.assert_allclose(t, expected, rtol=0, atol=1e-8)
        np.testing.assert_allclose(dy, [0.001] * 3)

    def test_stream_late_csv_and_fits_target_after_file_wide_budget(self):
        labels = ["TIC", "BJD_TDB", "normalized_flux", "e_normalized_flux", "band"]
        vals = [[456, 2459000 + i, 1.0, 0.01, "I"] for i in range(9)]
        vals.extend(
            [
                [123, 2459100, 1.0, 0.02, "I"],
                [123, 2459101, 0.99, 0.01, "I"],
                [123, 2459102, 1.02, 0.01, "I"],
            ]
        )
        rows = Table(rows=vals, names=labels)
        for fmt in ("ascii.csv", "fits"):
            rows.write(self.path, format=fmt, overwrite=True)
            result = inspect_product(
                self.path, {}, TARGET, buffer_bytes=1, chunk_rows=2, selected_rows=3
            )
            self.assertEqual(result["status"], "accepted", result["reasons"])
            np.testing.assert_allclose(
                result["series"][0]["series"][0], [2459100, 2459101, 2459102]
            )
            limited = inspect_product(
                self.path, {}, TARGET, buffer_bytes=1, chunk_rows=2, selected_rows=2
            )
            self.assertEqual(limited["status"], "specialist_followup", limited)
            self.assertIn("no truncated series", str(limited["reasons"]))
        rows.write(self.path, format="ascii.ecsv", overwrite=True)
        limited = inspect_product(self.path, {}, TARGET, buffer_bytes=1)
        self.assertEqual(limited["status"], "specialist_followup")
        self.assertIn("EXOPLANET_VO_BUFFER_BYTES", str(limited["reasons"]))
        self.assertEqual(
            inspect_product(self.path, {}, TARGET, buffer_bytes=10_000)["status"],
            "accepted",
        )

    def test_single_target_title_and_explicit_description(self):
        self.path.write_text("""<VOTABLE version="1.4" xmlns="http://www.ivoa.net/xml/VOTable/v1.3"><RESOURCE><TABLE>
        <DESCRIPTION>ABC I-band photometric data of TIC 123</DESCRIPTION>
        <FIELD name="BJD" datatype="double" unit="d" ucd="time.epoch"><DESCRIPTION>Barycentric Julian Date of midpoint; TDB</DESCRIPTION></FIELD>
        <FIELD name="Flux" datatype="double" ucd="phot.flux;arith.ratio"/>
        <FIELD name="e_Flux" datatype="double" ucd="stat.error;phot.flux"/>
        <DATA><TABLEDATA><TR><TD>2459100.</TD><TD>1.</TD><TD>.1</TD></TR>
        <TR><TD>2459101.</TD><TD>.8</TD><TD>.1</TD></TR></TABLEDATA></DATA></TABLE></RESOURCE></VOTABLE>""")
        out = self.read()
        self.assertEqual(out["status"], "accepted", out["reasons"])
        self.assertEqual(out["series"][0]["header"]["instrument"], "ABC")
        self.path.write_text(
            self.path.read_text().replace(
                "TIC 123</DESCRIPTION>", "TIC 123 and TIC 321</DESCRIPTION>"
            )
        )
        self.assertEqual(self.read()["status"], "specialist_followup")

    def test_malformed_xml_and_unsupported_product_stay_findable(self):
        self.path.write_text('<!DOCTYPE VOTABLE SYSTEM "invalid"><VOTABLE/>')
        self.assertIn("External XML", str(self.read()["reasons"]))
        self.path.write_bytes(b"not a readable time series")
        out = self.read()
        self.assertEqual(out["status"], "specialist_followup")
        self.assertEqual(len(out["source_sha256"]), 64)


if __name__ == "__main__":
    unittest.main()
