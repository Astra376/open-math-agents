"""Target attribution, registry pagination, failure accounting and a real 51 Peg archive check."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public/science"))
import publications_inventory as pub


class Registry:
    def __init__(self):
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        page = 2 if "example-next" in url else 1
        result = {
            "data": [{"attributes": {"doi": "10.1234/test" + str(page)}}],
            "meta": {"total": 2},
            "links": {"next": "https://api.datacite.org/dois?page=example-next"}
            if page == 1
            else {},
        }
        return json.dumps(result).encode(), {"url": url, "sha256": "example"}


class PublishedInventory(unittest.TestCase):
    def test_datacite_consumes_reported_cursor(self):
        cache = Registry()
        src = pub.Source("DC", cache)
        self.assertEqual(len(pub.datacite('titles.title:"51 Peg"', src)), 2)
        self.assertEqual(len(cache.urls), 2)
        self.assertEqual(src.info["status"], "complete")
        self.assertEqual(parse_qs(urlsplit(cache.urls[0]).query)["page[cursor]"], ["1"])

    def test_registry_retains_earlier_pages_when_next_page_fails(self):
        first = Registry()

        def failing_page(url):
            if "example-next" in url:
                raise TimeoutError("second page unavailable")
            return first.get(url)

        src = pub.Source("DC", first)
        with patch.object(src, "get", side_effect=lambda url: failing_page(url)):
            rows = pub.datacite('titles.title:"51 Peg"', src)
        self.assertEqual([r["doi"] for r in rows], ["10.1234/test1"])
        self.assertTrue(src.info["errors"])

    def test_name_attribution_does_not_capture_companions_or_prefixes(self):
        self.assertTrue(
            pub.named_series(
                "List of velocities of star 51 Peg collected in March", ["51 Peg"]
            )
        )
        self.assertFalse(
            pub.named_series("Velocities of 51 Peg and tau Boo", ["51 Peg"])
        )
        self.assertFalse(pub.named_series("Velocities of 51 Peg b", ["51 Peg"]))
        self.assertFalse(pub.named("HD 123", "HD 12"))
        self.assertIsNone(pub.safe_url("http://example.com/data"))

    def test_unavailable_is_not_empty_success(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(pub.Cache, "get", side_effect=TimeoutError("unavailable")),
        ):
            result = pub.gather_observations({"catalog_id": "51 Peg"}, d)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["observations"], [])
        self.assertTrue(
            all(s["status"] == "unavailable" and s["errors"] for s in result["sources"])
        )

    @unittest.skipUnless(
        os.environ.get("PUBLICATIONS_LIVE") == "1",
        "set PUBLICATIONS_LIVE=1 to query CDS",
    )
    def test_real_51_peg_time_series(self):
        ds = {
            "doi": "10.26093/cds/vizier.35760134",
            "titles": [{"title": "Radial velocities of 51 Peg"}],
            "identifiers": [
                {"identifier": "J/A+A/576/A134", "identifierType": "internal ID"}
            ],
            "url": "https://cdsarc.cds.unistra.fr/viz-bin/cat/J/A+A/576/A134",
        }
        with tempfile.TemporaryDirectory() as d:
            state, records = pub.vizier_series(
                ds, ["51 Peg"], (344.366585, 20.768833), "51 Peg", pub.Cache(d)
            )
            self.assertEqual(state["status"], "complete")
            self.assertEqual(len(records), 1)
            row = records[0]
            self.assertEqual(row["finite_measurement_rows"], 90)
            self.assertEqual(row["association"], "single_target_publication")
            self.assertEqual(row["value_columns"], ["RV"])
            self.assertEqual(
                next(f["unit"] for f in row["fields"] if f["name"] == "RV"), "km/s"
            )
            self.assertTrue(Path(row["file"]).is_file())
            self.assertTrue(row["access_url"].startswith("https://"))
            self.assertEqual(
                row["sha256"],
                pub.hashlib.sha256(Path(row["file"]).read_bytes()).hexdigest(),
            )


if __name__ == "__main__":
    unittest.main()
