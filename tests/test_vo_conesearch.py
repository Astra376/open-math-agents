"""RegTAP subject discovery, SCS catalog evidence and continued scope checks."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public/science"))
import vo_conesearch as cs


def votable(fields, rows, overflow=False):
    cols = "".join(
        '<FIELD name="{}" datatype="char" arraysize="*" ucd="{}"/>'.format(*f)
        for f in fields
    )
    records = "".join(
        "<TR>" + "".join("<TD>" + escape(str(v)) + "</TD>" for v in row) + "</TR>"
        for row in rows
    )
    return (
        '<VOTABLE><RESOURCE type="results"><TABLE>'
        + cols
        + "<DATA><TABLEDATA>"
        + records
        + '</TABLEDATA></DATA></TABLE><INFO name="QUERY_STATUS" value="'
        + ("OVERFLOW" if overflow else "OK")
        + '"/></RESOURCE></VOTABLE>'
    ).encode()


class Factory:
    def __init__(self, overflow=False):
        self.requests = []
        self.overflow = overflow

    def __call__(self, url, timeout):
        self.requests.append(url)
        query = parse_qs(urlsplit(url).query)
        if "QUERY" in query:
            sql = query["QUERY"][0]
            if "rr.capability" not in sql:
                raise AssertionError(sql)
            assert "std/conesearch" in sql and "rr.res_subject" in sql
            header = [
                (s, "")
                for s in [
                    "ivoid",
                    "cap_index",
                    "intf_index",
                    "access_url",
                    "authenticated_only",
                    "res_title",
                    "reference_url",
                ]
            ]
            rows = [
                [
                    "ivo://example/rv",
                    1,
                    i,
                    "https://vizier.cds.unistra.fr/viz-bin/conesearch/test/" + str(i),
                    "1" if i == 3 else "0",
                    "Example RV catalog",
                    "https://example.org/cat",
                ]
                for i in range(1, 4)
            ]
            if "i.intf_index>2" in sql:
                rows = rows[2:]
            return votable(header, rows[: int(query["MAXREC"][0])])
        if urlsplit(url).hostname == "vizier.cds.unistra.fr":
            raise cs.ArchiveError("HTTP 404")
        assert (
            query["RA"] == ["10"] and query["DEC"] == ["-8"] and query["SR"] == ["0.01"]
        )
        fields = [
            ("id", "ID_MAIN"),
            ("alpha", "POS_EQ_RA_MAIN"),
            ("delta", "POS_EQ_DEC_MAIN"),
            ("epoch", "time.epoch"),
            ("ref", "meta.ref.url"),
        ]
        return votable(
            fields,
            [
                ("X", 10, -8, 51000, "https://example.org/spectrum"),
                ("X", 10, -8, 52000, "http://127.0.0.1/invalid"),
            ],
            self.overflow,
        )


class ConeTest(unittest.TestCase):
    def run_query(self, root, f, **kwargs):
        return cs.gather_observations(
            {"ra": 10, "dec": -8},
            root,
            radius_arcsec=36,
            terms=["radial velocit"],
            registries=["https://registry.example/tap"],
            _fetch=f,
            concurrency=1,
            **kwargs,
        )

    def test_registry_paging_source_association_and_row_resume(self):
        with tempfile.TemporaryDirectory() as p:
            root = Path(p)
            f = Factory()
            a = self.run_query(
                root,
                f,
                max_registry_resources=2,
                page_size=2,
                max_services=1,
                max_rows_per_service=1,
            )
            self.assertEqual(a["registry"]["status"], "partial")
            self.assertEqual(len(a["services"]), 2)
            self.assertEqual(a["observation_count"], 1)
            row = a["observations"][0]
            self.assertFalse(row["analyzed"])
            self.assertEqual(row["classification"], "catalog")
            self.assertEqual(row["protocol"], "scs")
            self.assertEqual(row["reported_position_status"], "inside_returned_cone")
            before = len(f.requests)
            cached = self.run_query(root, f, max_services=0, max_seconds=0.05)
            self.assertEqual(len(f.requests), before)
            self.assertEqual(cached["observation_count"], 1)
            self.assertEqual(row["separation_arcsec"], 0)
            self.assertEqual(len(row["linked_resources"]), 1)
            self.assertEqual(row["data_links"], [])
            self.assertIn("vizier.cfa", row["access_url"])
            self.assertIn("vizier.cds", row["service_url"])
            self.assertTrue(
                (Path(a["cache"]) / (row["result_votable_sha256"] + ".vot")).exists()
            )
            for _ in range(3):
                b = self.run_query(
                    root,
                    f,
                    max_registry_resources=2,
                    page_size=2,
                    max_services=3,
                    max_rows_per_service=1,
                    include_observations=False,
                )
            self.assertEqual(b["observations"], [])
            self.assertEqual(b["registry"]["status"], "complete")
            self.assertEqual(b["status"], "partial")
            self.assertEqual(
                sorted(s["status"] for s in b["services"]),
                ["complete", "complete", "restricted"],
            )
            records = list(cs.iter_observations(b))
            self.assertEqual(len(records), 4)
            self.assertEqual(len({r["origin_id"] for r in records}), 4)
            self.assertFalse(
                next(
                    r["linked_resources"]
                    for r in records
                    if r["catalog_row"]["epoch"] == "52000"
                )
            )

    def test_catalogue_rows_remain_stable_across_overlapping_cones(self):
        native = {"id": "host-a", "_r": "1.1", "epoch": 59000}
        service = {
            "ivoid": "ivo://example/phot",
            "cap_index": 1,
            "intf_index": 1,
            "res_title": "Time series",
            "url": "https://catalog.example/region",
        }
        scope = {"ra": 23, "dec": 12, "radius_arcsec": 60}

        def row(value):
            return cs.normalize(
                value,
                [{"name": "id", "ucd": "ID_MAIN"}],
                service,
                service["url"],
                "0" * 64,
                scope,
            )

        self.assertEqual(
            row(native)["origin_id"], row(dict(native, _r="2.3"))["origin_id"]
        )
        self.assertNotEqual(
            row(native)["origin_id"], row(dict(native, epoch=59001))["origin_id"]
        )

    def test_source_catalog_evidence_and_taxonomy(self):
        catalog = json.loads(
            (
                Path(__file__).resolve().parents[1]
                / "public/research/exoplanet-data-sources.json"
            ).read_text()
        )
        sources = catalog["sources"]
        ids = {s["id"] for s in sources}
        self.assertEqual(len(ids), len(sources))
        self.assertTrue(
            {
                "radial_velocity",
                "microlensing",
                "disk_kinematics",
                "orbital_brightness_modulation",
            }
            <= set(catalog["method_vocabulary"])
        )
        checks = {c["id"]: c for c in catalog["live_checks"]}
        self.assertEqual(len(checks), len(catalog["live_checks"]))
        for source in sources:
            self.assertIn(source["site_support"]["mode"], catalog["support_modes"])
            self.assertFalse(set(source["methods"]) - set(catalog["method_vocabulary"]))
            self.assertFalse(set(source["roles"]) - set(catalog["role_vocabulary"]))
            self.assertTrue(
                source["access"]
                and source["references"]
                and source["limitations"]
                and source["check_ids"]
            )
            self.assertTrue(
                all(
                    source["id"] in checks[k]["source_ids"] for k in source["check_ids"]
                )
            )
        self.assertTrue(
            any(
                c["verified"] and c["check_type"] == "catalog_cone_query"
                for c in checks.values()
            )
        )

    def test_unfiltered_registry_query(self):
        self.assertNotIn(
            "rr.res_subject", cs.registry_sql(cs.requirements(["*"]), 4, None)
        )
        with self.assertRaises(ValueError):
            cs.requirements(["*", "planet"])

    def test_overflow_is_partial_and_scope_validation(self):
        with tempfile.TemporaryDirectory() as p:
            f = Factory(overflow=True)
            r = self.run_query(
                Path(p),
                f,
                max_registry_resources=3,
                page_size=4,
                max_services=3,
                max_rows_per_service=None,
            )
            self.assertEqual(r["status"], "partial")
            self.assertTrue(
                all(s["truncated"] for s in r["services"] if s["status"] == "partial")
            )
            calls = len(f.requests)
            self.run_query(
                Path(p),
                f,
                max_registry_resources=3,
                page_size=4,
                max_services=3,
                max_rows_per_service=None,
            )
            self.assertEqual(len(f.requests), calls)
        with self.assertRaises(ValueError):
            cs.requirements(["bad' OR 1=1"])
        with self.assertRaises(ValueError):
            cs.gather_observations({"ra": float("nan"), "dec": 2}, "cache")


if __name__ == "__main__":
    unittest.main()
