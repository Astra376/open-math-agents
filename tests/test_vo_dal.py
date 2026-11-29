"""Regression tests for the discovery-only SIA and SSA protocols."""

import re
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public/science"))
import vo_dal as dal

POSITION = {"ra": 359.99, "dec": 70}
SIA1 = {"protocol": "sia1", "url": "https://data.example.org/im?release=one"}
SIA2 = {"protocol": "sia2", "url": "https://data.example.org/sia2"}
SSA = {"protocol": "ssa", "url": "https://spectra.example.org/ssa"}


def xml(cols, rows, overflow=False):
    doc = ET.Element("VOTABLE")
    r = ET.SubElement(doc, "RESOURCE", type="results")
    t = ET.SubElement(r, "TABLE")
    for c in cols:
        ET.SubElement(t, "FIELD", datatype="char", arraysize="*", **c)
    data = ET.SubElement(ET.SubElement(t, "DATA"), "TABLEDATA")
    for values in rows:
        tr = ET.SubElement(data, "TR")
        for value in values:
            ET.SubElement(tr, "TD").text = str(value) if value is not None else None
    ET.SubElement(
        r, "INFO", name="QUERY_STATUS", value="OVERFLOW" if overflow else "OK"
    )
    return ET.tostring(doc)


def plain(keys, rows, overflow=False):
    return xml([{"name": k} for k in keys], rows, overflow)


class DalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def scan(self, service, fetch, **kw):
        return dal.gather_observations(
            POSITION, self.tmp.name, service_urls=[service], _fetch=fetch, **kw
        )

    def test_query_units_and_input_filters(self):
        scope = {**POSITION, "radius_arcsec": 18, "start_mjd": 55000, "end_mjd": None}

        def q(s):
            return parse_qs(urlsplit(dal.query_url(s, scope, 8)).query)

        self.assertEqual(float(q(SIA1)["SIZE"][0]), 0.01)
        self.assertEqual(q(SIA1)["release"], ["one"])
        self.assertNotIn("MAXREC", q(SIA1))
        self.assertEqual(float(q(SSA)["SIZE"][0]), 0.01)
        self.assertEqual(q(SSA)["REQUEST"], ["queryData"])
        self.assertEqual(float(q(SIA2)["POS"][0].split()[-1]), 0.005)
        self.assertEqual(q(SIA2)["TIME"], ["55000 +Inf"])
        self.assertEqual(q(SIA2)["MAXREC"], ["8"])

    def test_legacy_utypes_units_and_rights(self):
        fields = [
            ("u", "ssa:Access.Reference", ""),
            ("m", "ssa:Access.Format", ""),
            ("p", "ssa:Curation.PublisherDID", ""),
            ("pos", "ssa:Char.SpatialAxis.Coverage.Location.Value", "deg"),
            ("center", "ssa:Char.TimeAxis.Coverage.Location.Value", "d"),
            ("exp", "ssa:Char.TimeAxis.Coverage.Bounds.Extent", "s"),
            ("l", "ssa:Char.SpectralAxis.Coverage.Bounds.Start", "nm"),
            ("r", "ssa:Curation.Rights", ""),
        ]
        raw = xml(
            [{"name": n, "utype": t, "unit": u} for n, t, u in fields],
            [
                [
                    "/prod.fits",
                    "application/fits",
                    "ivo://spec/1",
                    "359.99 70",
                    55100,
                    86400,
                    250,
                    "proprietary",
                ]
            ],
        )
        r = self.scan(SSA, lambda u, t: raw)
        self.assertEqual(r["status"], "complete")
        row = r["observations"][0]
        self.assertEqual(row["access_url"], "https://spectra.example.org/prod.fits")
        self.assertEqual(row["data_rights"], "proprietary")
        self.assertEqual(row["dataproduct_type"], "spectrum")
        self.assertEqual(row["separation_arcsec"], 0)
        self.assertEqual(row["time_min_mjd"], 55099.5)
        self.assertAlmostEqual(row["wavelength_min_m"], 2.5e-7)
        self.assertFalse(row["analyzed"])

    def test_resumable_cached_sia1_and_multiplexed_url(self):
        fields = [
            {"name": "ac", "ucd": "VOX:Image_AccessReference"},
            {"name": "id", "ucd": "VOX:Image_DatasetID"},
            {"name": "f", "ucd": "VOX:Image_Format"},
            {"name": "band", "ucd": "VOX:BandPass_LoLimit", "unit": "nm"},
        ]
        body = xml(
            fields,
            [
                ["https://data.example.org/shared.tar", k, "application/x-tar", 400]
                for k in ("a", "b", "c")
            ],
        )
        calls = []

        def fetch(u, t):
            calls.append(u)
            return body

        a = self.scan(SIA1, fetch, max_rows_per_service=1, include_observations=False)
        self.assertEqual(a["status"], "partial")
        self.assertEqual(a["observations"], [])
        self.assertEqual(len(list(dal.iter_observations(a))), 1)
        b = self.scan(SIA1, fetch, max_rows_per_service=4)
        self.assertEqual(b["status"], "complete")
        self.assertEqual(len(calls), 1)
        self.assertEqual({r["obs_id"] for r in b["observations"]}, {"a", "b", "c"})
        self.assertTrue(
            all(abs(r["wavelength_min_m"] - 4e-7) < 1e-15 for r in b["observations"])
        )

    def test_separate_product_assets_of_one_did(self):
        items = [
            ["ivo://collection/shared", "dataset", "/primary.fits"],
            ["ivo://collection/shared", "dataset", "/uncertainty.fits"],
        ]
        body = plain(["obs_publisher_did", "obs_id", "access_url"], items)
        result = self.scan(SIA2, lambda u, t: body)
        self.assertEqual(len({r["asset_id"] for r in result["observations"]}), 2)
        self.assertEqual(len(list(dal.iter_observations(result, SIA2["url"]))), 2)
        self.assertEqual(len(list(dal.iter_observations(result, SSA["url"]))), 0)

    def test_overflow_and_archive_hard_limit(self):
        fields = ["obs_id", "access_url", "access_format"]

        def fetch(url, t):
            wanted = int(parse_qs(urlsplit(url).query)["MAXREC"][0])
            return plain(
                fields,
                [
                    [str(i), "/items/" + str(i), "application/fits"]
                    for i in range(min(3, wanted))
                ],
                True,
            )

        a = self.scan(SIA2, fetch, page_size=2)
        self.assertEqual(a["services"][0]["status"], "overflow")
        self.assertEqual(a["observation_count"], 3)
        self.assertEqual(a["services"][0]["requests"], 3)
        self.assertEqual(a["status"], "partial")
        legacy = self.scan(
            SIA1,
            lambda u, t: plain(fields, [["one", "/one", "application/fits"]], True),
        )
        self.assertEqual(legacy["services"][0]["status"], "overflow")

    def test_zero_service_budget_reads_existing_cache(self):
        body = plain(["obs_id", "access_url"], [["one", "/file"]])

        def unused(url, timeout):
            self.fail("Zero service budget contacted the archive")

        missing = self.scan(SIA1, unused, max_services=0)
        self.assertEqual(missing["service_counts"], {"pending": 1})
        self.scan(SIA1, lambda u, t: body)
        saved = self.scan(SIA1, unused, max_services=0)
        self.assertEqual(saved["observation_count"], 1)
        self.assertEqual(saved["status"], "complete")

    def test_empty_unavailable_and_retried(self):
        def broken(u, t):
            raise dal.ArchiveError("Network outage")

        a = self.scan(SIA2, broken)
        self.assertEqual(a["status"], "unavailable")
        b = self.scan(SIA2, lambda u, t: plain(["obs_id", "access_url"], []))
        self.assertEqual(b["status"], "complete")
        self.assertEqual(b["observation_count"], 0)

    def test_undocumented_completion_and_wrong_table(self):
        data = ET.fromstring(plain(["obs_id", "access_url"], [["one", "/s.fits"]]))
        resource = data.find("RESOURCE")
        resource.remove(resource.find("INFO"))
        out = self.scan(SSA, lambda u, t: ET.tostring(data))
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["observation_count"], 1)
        wrong = self.scan(SIA2, lambda u, t: plain(["advertisement"], [["unrelated"]]))
        self.assertEqual(wrong["status"], "unavailable")

    def test_declared_footprint_rights_fair_service_budget(self):
        records = [
            dict(SIA1, ivoid="ivo://demo/1", title="Images"),
            dict(SIA2, ivoid="ivo://demo/2", title="Cubes"),
            dict(SSA, ivoid="ivo://demo/3", auth_only=True, title="Login"),
        ]
        reg = {
            "status": "complete",
            "registry_url": "https://registry.example.org/tap",
            "endpoints": records,
        }
        coverage = {
            "status": "complete",
            "known": ["ivo://demo/1", "ivo://demo/2"],
            "matched": ["ivo://demo/2"],
            "queries": [],
        }
        with (
            patch.object(dal, "registry", return_value=reg),
            patch.object(dal, "footprints", return_value=coverage),
        ):
            a = dal.gather_observations(
                POSITION,
                self.tmp.name,
                max_services=1,
                _fetch=lambda u, t: plain(["obs_id", "access_url"], [["one", "/prod"]]),
            )
        self.assertEqual(
            a["service_counts"],
            {"outside_footprint": 1, "complete": 1, "restricted": 1},
        )
        self.assertEqual(a["observation_count"], 1)

    def test_registry_cursor_and_auxiliary_interfaces(self):
        keys = [
            "ivoid",
            "cap_index",
            "intf_index",
            "standard_id",
            "std_version",
            "access_url",
            "authenticated_only",
        ]
        data = [
            [
                "ivo://demo/s",
                1,
                i,
                "ivo://ivoa.net/std/sia#query-2.0",
                None,
                "https://data.example.org/sia?x=" + str(i),
                "0",
            ]
            for i in range(1, 5)
        ]
        calls = []

        def fetch(u, t):
            sql = parse_qs(urlsplit(u).query)["QUERY"][0]
            calls.append(sql)
            m = re.search(r"i.intf_index>(\d+)", sql)
            items = [row for row in data if not m or row[2] > int(m[1])]
            return plain(keys, items[:2], len(items) > 2)

        records, pages = dal.registry_rows(
            "https://registry.example.org/tap", fetch, 1, 1
        )
        self.assertEqual(len(records), 4)
        self.assertEqual(len(pages), 3)
        self.assertTrue(all(s["protocol"] == "sia2" for s in records))
        self.assertFalse(any(s["auth_only"] for s in records))


if __name__ == "__main__":
    unittest.main()
