"""Offline checks on specialist archive associations, units and distinct observations."""

import io
import json
import sys
import tarfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public" / "science"))
import specialist_archives as s


def dace_payload():
    def parameter(key, values, unit=""):
        kind = (
            "boolValues"
            if isinstance(values[0], bool)
            else "doubleValues"
            if isinstance(values[0], float)
            else "stringValues"
        )
        return {"variableName": key, "unit": unit, kind: values}

    columns = {
        "rv_id": ["a", "b", "c", "d"],
        "rjd": [50000.0, 50000.0, 50001.0, 50002.0],
        "rv": [3.0, 3.0, 4.0, 5.0],
        "rv_err": [1.0, 1.0, 1.0, 1.0],
        "instrument_name": ["CORALIE98"] * 4,
        "status_public": [True] * 4,
        "target_catname": ["HD 123"] * 4,
        "source_product_file_ext": [
            "POSTDRS_A",
            "POSTDRS_TELL_CORR_A",
            "POSTDRS_A",
            "POSTDRS_A",
        ],
        "drs_qc": [True, True, True, False],
        "rv_extraction_method": ["CCF"] * 4,
        "file_rootname": ["one", "one", "two", "three"],
        "ra_deg": [30.0] * 4,
        "dec_deg": [10.0] * 4,
    }
    return json.dumps(
        {
            "parameters": [
                parameter(k, v, {"rv": "MPS", "rv_err": "MPS", "rjd": "RJD"}.get(k, ""))
                for k, v in columns.items()
            ]
        }
    ).encode()


class Specialist(unittest.TestCase):
    def test_dace_quality_identity_and_archival_time(self):
        raw = {
            "source": "DACE spectroscopy",
            "kind": "radial_velocity",
            "access_url": s.dace_url("HD123"),
        }
        with patch.object(
            s, "read_bytes", return_value=(dace_payload(), "2026-01-01T00:00:00Z")
        ):
            (good,) = s.screen_available_velocities(
                raw, {"name": "HD123", "ra": 30, "dec": 10}, None, []
            )
            self.assertTrue(good["identity_verified"])
            self.assertEqual((good["rows_used"], good["status"]), (2, "insufficient"))
            self.assertIn("RJD", good["time_scale"])
            (bad,) = s.screen_available_velocities(
                raw, {"name": "HD124", "ra": 30, "dec": 10}, None, []
            )
            self.assertFalse(bad["identity_verified"])
            self.assertEqual(bad["rows_used"], 0)
            (mismatch,) = s.screen_available_velocities(
                raw, {"name": "HD123", "ra": 50, "dec": 10}, None, []
            )
            self.assertFalse(mismatch["identity_verified"])

    def test_carmenes_primary_avc_and_flags(self):
        product = b"BJD,AVC,E_AVC,FLAG,TIMEID\n2459000,3.5,0.7,0,a\n2459000,3.5,0.7,0,a\n2459001,4,1,1,b\n"
        raw = {
            "source": "CARMENES DR1",
            "kind": "radial_velocity",
            "obs_id": "J07274+052",
            "archive_target": "Luyten's Star",
            "access_url": s.carmenes_url("J07274+052"),
            "ra_deg": 30,
            "dec_deg": 10,
            "nearby_catalog_sources": 1,
        }
        with patch.object(s, "read_bytes", return_value=(product, "now")):
            (entry,) = s.screen_available_velocities(
                raw, {"ra": 30, "dec": 10, "name": "Local star"}, None, []
            )
            self.assertTrue(entry["identity_verified"])
            self.assertEqual(entry["rows_used"], 1)
            self.assertEqual(entry["velocity_unit"], "m/s")
            raw["nearby_catalog_sources"] = 2
            (other,) = s.screen_available_velocities(
                raw, {"ra": 30, "dec": 10, "name": "Local star"}, None, []
            )
            self.assertFalse(other["identity_verified"])

    def test_ukirt_distinct_source_and_shared_container(self):
        header = "sourceid,phot_method,obs_year,bulge,field,ccdid,hjdstart,hjdstop,hjd_ref,ra,dec,npts,ogle_id,moa_id\n"
        sid = "ukirt_c_2017_n_13_1_0000001"
        row = f"{sid},CASU,2017,n,13,1,7000,7010,2450000,30,10,14,,\n"
        payload = (
            header
            + row
            + row.replace("7000,7010", "7100,7110")
            + row.replace("0000001", "0000002")
        ).encode()
        with patch.object(s, "read_bytes", return_value=(payload, "now")):
            result = s.gather_observations(
                {"ra": 30, "dec": 10}, None, providers=["NASA UKIRT"]
            )
        self.assertEqual(result["status"], "complete")
        first, second = result["observations"]
        self.assertEqual(first["catalogue_rows"], 2)
        self.assertEqual(first["reported_observations"], 28)
        self.assertEqual(first["access_url"], second["access_url"])
        self.assertNotEqual(s.identity(first), s.identity(second))
        self.assertEqual(first["hjd_end"], 2457110)

    def test_bounded_ukirt_member_preserves_identity_and_hjd(self):
        sid = "ukirt_c_2015_n_13_1_0000001"
        folder = "CASU_15_13_1"
        payload = (
            f"\\lcid = '{sid}'\n\\filter = 'H'\n\\ hjd = HJD-2450000\n7000.5 15.23 0.02\n7001 null null\n"
        ).encode()
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w") as tar:
            info = tarfile.TarInfo(f"{folder}/{sid}_h_lc.tbl")
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))

        response = io.BytesIO(archive.getvalue())
        response.headers = {}
        record = {"obs_id": sid, "access_url": s.UKIRT + f"tar/2015/{folder}.tar"}
        with patch.object(s, "urlopen", return_value=response):
            out = s.read_ukirt_source(record, 4096)
        self.assertEqual(out["curves"][0]["measurements"], [[2457000.5, 15.23, 0.02]])
        self.assertLessEqual(out["bytes_read"], 4096)
        self.assertFalse(out["complete_archive_scan"])

    def test_failed_provider_and_coordinate_wrap(self):
        with patch.object(s, "read_bytes", side_effect=OSError("unavailable")):
            r = s.gather_observations(
                {"ra": 359.9999, "dec": 0}, None, providers=["ESO public raw"]
            )
        self.assertEqual(r["status"], "partial")
        self.assertIn(" OR ", s.rectangle(359.9999, 0, 30, "ra", "dec"))
        self.assertEqual(
            s.eso_kind("NAOS+CONICA", "CORONOGRAPHY,JITTER", "raw"),
            "high_contrast_imaging",
        )


if __name__ == "__main__":
    unittest.main()
