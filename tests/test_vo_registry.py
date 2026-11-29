"""Offline VO protocol regressions; a real TAP catalog and direct spectral products are also checked on release."""

import re
import sqlite3
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public/science"))
import vo_registry as vo

DID = "ivo://test/dataset"
ENDPOINT = "https://observations.example.org/tap"
POS = {"ra": 3.0, "dec": 2.0}


def votable(fields, rows, overflow=False, descriptors=False):
    v = ET.Element("VOTABLE", version="1.3")
    r = ET.SubElement(v, "RESOURCE", type="results")
    ET.SubElement(r, "INFO", name="QUERY_STATUS", value="OK")
    t = ET.SubElement(r, "TABLE")
    for k in fields:
        ET.SubElement(t, "FIELD", name=k, datatype="char", arraysize="*")
    d = ET.SubElement(ET.SubElement(t, "DATA"), "TABLEDATA")
    for row in rows:
        tr = ET.SubElement(d, "TR")
        for k in fields:
            cell = ET.SubElement(tr, "TD")
            if row.get(k) is not None:
                cell.text = str(row[k])
    if overflow:
        ET.SubElement(r, "INFO", name="QUERY_STATUS", value="OVERFLOW")
    if descriptors:
        meta = ET.SubElement(
            v, "RESOURCE", type="meta", utype="adhoc:service", ID="cut"
        )
        ET.SubElement(
            meta, "PARAM", name="accessURL", value="https://products.example.org/cutout"
        )
    return ET.tostring(v)


class FakeVO:
    def __init__(self, rows=(), fail=False):
        self.rows = list(rows)
        self.fail = fail
        self.calls = []
        self.urls = [
            "https://a.example.org/tap",
            "https://b.example.org/tap",
            "https://c.example.org/tap",
            ENDPOINT,
        ]

    def __call__(self, url, timeout):
        self.calls.append(url)
        u = urlsplit(url)
        params = parse_qs(u.query)
        sql = params.get("QUERY", [""])[0]
        if self.fail:
            raise OSError("provider offline")
        if u.path.endswith("/links"):
            return votable(
                ["ID", "semantics", "access_url", "content_type", "service_def"],
                [
                    {
                        "ID": DID,
                        "semantics": "#this",
                        "access_url": "https://products.example.org/real.fits",
                        "content_type": "application/fits",
                    },
                    {"ID": DID, "semantics": "#cutout", "service_def": "cut"},
                ],
                descriptors=True,
            )
        top = int(re.search(r"\bTOP (\d+)", sql).group(1))
        if "rr.capability" in sql:
            if "'ivo://ivoa.net/std/obscore%'" in sql:
                items = [ENDPOINT]
            else:
                items = sorted(self.urls)
            cursor = re.search(r"access_url>'([^']+)'", sql)
            if cursor:
                items = [x for x in items if x > cursor[1]]
            return votable(
                ["access_url"],
                [{"access_url": x} for x in items[:top]],
                len(items) > top,
            )
        if u.hostname != "observations.example.org":
            raise vo.ArchiveError("QUERY_STATUS ERROR: Unknown table ivoa.obscore")
        fields = [
            "obs_id",
            "obs_publisher_did",
            "dataproduct_type",
            "access_url",
            "access_format",
            "s_region",
            "s_ra",
            "s_dec",
            "obs_collection",
            "t_min",
            "t_max",
            "em_min",
            "em_max",
            "data_rights",
        ]
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE obs(" + ",".join(fields) + ")")
        for row in self.rows:
            conn.execute(
                "INSERT INTO obs VALUES(" + ",".join("?" for _ in fields) + ")",
                [row.get(k) for k in fields],
            )
        # Translate the protocol's geometric selection to this fixture's two cases.
        restricted = sql.split(" AND obs_publisher_did", 1)
        where = (
            "s_region IS NULL" if "s_region IS NULL" in sql else "s_region IS NOT NULL"
        )
        if len(restricted) > 1:
            where += " AND obs_publisher_did" + restricted[1]
        rows = [dict(r) for r in conn.execute("SELECT * FROM obs WHERE " + where)]
        conn.close()
        return votable(fields, rows[:top], len(rows) > top)


def observation(i, *, did=None, empty_footprint=False, linked=False, rights="public"):
    return {
        "obs_id": "shared" if did else "obs" + str(i),
        "obs_publisher_did": did or DID + "/" + str(i),
        "dataproduct_type": "spectrum",
        "access_url": "https://products.example.org/links"
        if linked
        else "https://products.example.org/" + str(i) + ".fits",
        "access_format": "application/x-votable+xml;content=datalink"
        if linked
        else "application/fits",
        "s_region": None if empty_footprint else "CIRCLE ICRS 3 2 .1",
        "s_ra": 3,
        "s_dec": 2,
        "obs_collection": "spectra",
        "data_rights": rights,
    }


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def scan(self, fake, **opts):
        return vo.gather_observations(
            POS,
            self.tmp.name,
            service_urls=[ENDPOINT],
            _fetch=fake,
            page_size=2,
            **opts,
        )

    def test_registry_pagination_and_deferred_service_budget(self):
        f = FakeVO([observation(1)])
        with patch.object(vo, "REGISTRIES", ("https://registry.example.org",)):
            r = vo.gather_observations(
                POS, self.tmp.name, page_size=1, max_services=1, _fetch=f
            )
            self.assertEqual(set(r["registry"]["endpoints"]), set(f.urls))
            self.assertGreater(len(r["registry"]["pages"]), 2)
            self.assertEqual(r["service_counts"]["pending"], 3)
            self.assertEqual(r["status"], "partial")
            final = vo.gather_observations(POS, self.tmp.name, page_size=1, _fetch=f)
            self.assertEqual(final["service_counts"]["unsupported"], 3)
            self.assertEqual(final["status"], "complete")

    def test_resume_secondary_pagination_and_null_footprints(self):
        f = FakeVO(
            [observation(i, did=DID) for i in range(7)]
            + [observation(9, empty_footprint=True)]
        )
        r = self.scan(f, max_rows_per_service=2)
        self.assertEqual(r["status"], "partial")
        self.assertLessEqual(r["observation_count"], 2)
        for _ in range(30):
            r = self.scan(f, max_rows_per_service=2, include_observations=False)
            if r["status"] == "complete":
                break
        self.assertEqual(r["status"], "complete")
        out = list(vo.iter_observations(r))
        self.assertEqual(len(out), 8)
        self.assertEqual(len({m["access_url"] for m in out}), 8)
        self.assertTrue(all(m["analyzed"] is False for m in out))
        self.assertEqual(list(vo.iter_observations(r, ["https://no.example.org"])), [])

    def test_numeric_fallback_clips_to_sky_circle(self):
        corner = {**observation(2), "s_ra": 3.001, "s_dec": 2.001}
        provider = FakeVO([observation(1), corner])

        def only_numeric(url, timeout):
            sql = parse_qs(urlsplit(url).query)["QUERY"][0]
            if "INTERSECTS" in sql or "CONTAINS" in sql:
                raise vo.ArchiveError("Unsupported geometry")
            return provider(url, timeout)

        report = self.scan(only_numeric)
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["services"][0]["spatial_coverage"], "centers_only")
        self.assertEqual([r["obs_id"] for r in report["observations"]], ["obs1"])

    def test_concurrent_scans_share_checkpoints(self):
        entered, resume = Event(), Event()
        provider = FakeVO([observation(1)])

        def delayed(url, timeout):
            entered.set()
            if not resume.wait(5):
                raise RuntimeError("test worker failed to release the mock service")
            return provider(url, timeout)

        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.scan, delayed)
            self.assertTrue(entered.wait(5))
            try:
                waiting = self.scan(provider)
                self.assertIn("concurrent worker", waiting["services"][0]["error"])
                with self.assertRaisesRegex(vo.ArchiveError, "worker"):
                    self.scan(provider, refresh=True)
            finally:
                resume.set()
            finished = pending.result(timeout=5)
        self.assertEqual(finished["observation_count"], 1)
        self.assertEqual(self.scan(provider)["services"][0]["attempts"], 1)

    def test_datalink_and_restricted_records(self):
        f = FakeVO(
            [
                observation(1, linked=True),
                observation(2, linked=True, rights="proprietary"),
            ]
        )
        r = self.scan(f)
        records = {x["obs_id"]: x for x in r["observations"]}
        row = records["obs1"]
        self.assertEqual(row["datalink_status"], "complete")
        self.assertEqual(row["data_links"][0]["semantics"], "#this")
        self.assertEqual(row["service_descriptors"][0]["id"], "cut")
        self.assertEqual(records["obs2"]["datalink_status"], "restricted")
        self.assertEqual(len([u for u in f.calls if "/links?" in u]), 1)

    def test_empty_outage_fallback_and_cache(self):
        r = self.scan(FakeVO([]))
        self.assertEqual(r["status"], "complete")
        self.assertEqual(r["observation_count"], 0)
        failure = self.scan(FakeVO(fail=True), refresh=True)
        self.assertEqual(failure["status"], "unavailable")
        with (
            patch.object(vo, "REGISTRIES", ("https://registry.example.org",)),
            patch.object(vo, "FALLBACK", (ENDPOINT,)),
        ):
            out = vo.gather_observations(POS, self.tmp.name, _fetch=FakeVO(fail=True))
        self.assertEqual(out["registry"]["status"], "partial")
        self.assertEqual(out["registry"]["fallback"], "known endpoints only")

    def test_private_links_and_ra_wrap(self):
        for url in [
            "file:///etc/passwd",
            "http://127.0.0.1/",
            "http://internal.local/x",
            "http://u:p@example.org",
        ]:
            with self.assertRaises(vo.ArchiveError):
                vo.checked_url(url)
        scope = {
            "ra": 359.999,
            "dec": 5,
            "radius_arcsec": 50,
            "start_mjd": 55000,
            "end_mjd": 56000,
            "product_types": ["image"],
        }
        expr = " ".join(vo.filters(scope, "centers_only"))
        self.assertIn(" OR s_ra<=", expr)
        self.assertIn("t_max>=55000", expr)
        self.assertEqual(vo.asset_kind(None, "application/fits"), "metadata_only")


if __name__ == "__main__":
    unittest.main()
