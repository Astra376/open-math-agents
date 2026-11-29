import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public/science"))
import world_observations as w
from history_products import fresh_exposures, occupied_intervals


class DiscoveryTests(unittest.TestCase):
    def test_default_cone_catalogue_provider_preserves_row_identity_and_explicit_budget(
        self,
    ):
        import vo_conesearch

        provider = w.PROVIDERS["vo_conesearch"]
        url = "https://example.org/survey/cone?RA=1&DEC=2&SR=0.01"
        row = {
            "obs_id": "ivo://example/catalog#row",
            "classification": "catalog",
            "dataproduct_type": "measurements",
            "catalog_ivoid": "ivo://example/catalog",
            "source_identifier": "star-12",
            "result_votable_sha256": "f" * 64,
            "query_url": url,
            "access_url": url,
            "access_kind": "service",
            "match_status": "Catalog cone match",
        }
        registry = {"status": "complete", "registry_url": "https://example.org/tap"}
        data = {
            "status": "complete",
            "registry": registry,
            "sources": [registry, {"status": "complete", "query_url": url}],
            "observations": [row],
        }
        with (
            tempfile.TemporaryDirectory() as cache,
            mock.patch.object(
                vo_conesearch, "gather_observations", return_value=data
            ) as adapter,
            mock.patch.object(w, "search_web", return_value={}),
        ):
            _, providers, rows = w.collect(
                {"ra": 1, "dec": 2},
                cache,
                max_services=2,
                adapters={"vo_conesearch": provider},
                all_cone_catalogues=True,
            )
        self.assertEqual(adapter.call_args.kwargs["max_services"], 2)
        self.assertEqual(adapter.call_args.kwargs["terms"], ["*"])
        self.assertEqual(
            sum(p["query_url"] == registry["registry_url"] for p in providers), 1
        )
        normalized, original = rows[0]
        self.assertEqual(normalized["classification"], "catalog")
        self.assertEqual(normalized["origin_id"], row["obs_id"])
        self.assertEqual(normalized["identity"]["basis"], "position")
        self.assertIn(row["result_votable_sha256"], normalized["note"])
        self.assertFalse(w.supported_candidate(original))

    def test_registry_status_and_asset_identity(self):
        base = {
            "service_url": "http://archive.example.org:8080/sia",
            "checked_at": 1750000000,
        }
        reports = [
            next(w.provider_records([{**base, "status": status}], "VO", None))
            for status in ("unsupported", "outside_footprint", "overflow")
        ]
        self.assertEqual(
            [r["status"] for r in reports], ["partial", "not_queried", "partial"]
        )
        self.assertEqual(reports[0]["checked_at"], "2025-06-15T15:06:40+00:00")
        self.assertEqual(reports[0]["query_url"], base["service_url"])
        for url in (
            "http://127.0.0.1:8080/tap",
            "http://u:p@archive.example.org:8080/",
        ):
            self.assertIsNone(w.link(url))
        self.assertEqual(w.classification({"dataproduct_type": "timeseries"}), "other")
        self.assertEqual(
            w.classification({"dataproduct_type": "timeseries", "o_ucd": "phot.flux"}),
            "photometry",
        )
        records = [
            w.observation(
                {**base, "asset_id": x, "publisher_did": "ivo://archive.org/exposure"},
                {},
                "SIA",
            )
            for x in ("asset:fits", "asset:table")
        ]
        self.assertEqual(len(w.deduplicate(records)), 2)

    def test_original_urls_and_publisher_ids(self):
        raw = {
            "kind": "spectroscopy",
            "source": "ESO specialist",
            "access_url": "https://archive.eso.org/a",
            "publisher_did": "ivo://eso.org/ID?abc",
            "association": "sky footprint",
        }
        a = w.observation(raw, {}, "specialist")
        b = w.observation(
            {
                **raw,
                "source": "Virtual Observatory",
                "access_url": "https://archive.eso.org/other",
            },
            {},
            "registry",
        )
        self.assertEqual(len(w.deduplicate([a, b])), 1)
        self.assertEqual(b["identity"]["basis"], "field")
        self.assertEqual(b["status"], "needs_reduction")

    def test_original_http_metadata_is_discoverable(self):
        raw = {"access_url": "http://example.org/a", "kind": "photometry"}
        r = w.observation(raw, {}, "historical archive")
        self.assertEqual(r["status"], "inaccessible")
        self.assertFalse(w.supported_candidate(raw))
        for url in [
            "http://example.org/a",
            "https://127.0.0.1/a",
            "https://name:pass@example.org/a",
        ]:
            with self.assertRaises(ValueError):
                w.public_url(url)

    def test_structured_landing_links(self):
        page = w.DatasetLinks()
        page.feed(
            '<script type="application/ld+json">{"@graph":[{"@type":"Dataset","distribution":{"@type":"DataDownload","contentUrl":"/lc.csv"}}]}</script>'
        )
        self.assertEqual([v for v in page.urls if v], ["/lc.csv"])

    def test_failed_and_unsearched_sources_are_reported(self):
        with (
            tempfile.TemporaryDirectory() as cache,
            mock.patch.dict(os.environ, {"BRAVE_SEARCH_API_KEY": ""}),
        ):
            _, q, r = w.collect(
                {"id": "HD test"},
                Path(cache),
                adapters={
                    "missing_archive_test": (
                        "Missing test archive",
                        "https://example.org/",
                    )
                },
            )
            self.assertEqual(r, [])
            self.assertEqual({row["status"] for row in q}, {"failed", "not_queried"})

    def test_same_band_photons_and_independent_filters(self):
        t = 2458400.0 + np.arange(100) / 24
        values = np.linspace(0.999, 1.001, len(t))
        row = {
            "provider": "Example Observatory",
            "url": "https://example.org/file",
            "sha256": "a" * 64,
            "identity": {"basis": "unresolved", "value": "supplied"},
        }

        def measurement(band, row):
            return (
                "photometry",
                {
                    "series": (t, values, np.ones(len(t)) * 0.001, None),
                    "header": {
                        "header_target": "HD 10",
                        "band": band,
                        "instrument": "Example",
                        "exposure_days": 1 / 48,
                    },
                },
                row,
            )

        parts = []
        receipts, contrib, rv = w.incorporate(
            parts,
            [
                measurement("g", row),
                measurement("g", row.copy()),
                measurement("r", row.copy()),
            ],
            [],
        )
        self.assertEqual(len(parts), 2)
        self.assertEqual([r["rows_used"] for r in receipts], [100, 0, 100])
        self.assertEqual(len(contrib), 2)
        self.assertFalse(rv)
        self.assertEqual(
            fresh_exposures(t, 1 / 48, occupied_intervals(t, 1 / 48)).sum(), 0
        )

    def test_mixed_product_routes_measurement_types(self):
        with tempfile.TemporaryDirectory() as root:
            file = Path(root) / "source.csv"
            file.write_text("genuine parser tested separately")
            raw = {
                "kind": "repository_file",
                "access_url": "https://example.org/data.csv",
                "file": str(file),
            }
            row = w.observation(raw, {}, "archive")
            result = {
                "type": "mixed",
                "series": [
                    {"header": {"type": "photometry"}},
                    {"header": {"type": "radial_velocity"}},
                ],
            }
            with mock.patch("vo_timeseries.inspect_product", return_value=result):
                out = w.inspect([(row, raw)], {"id": "HD 1"}, root)
            self.assertEqual(
                [kind for kind, _, _ in out], ["photometry", "radial_velocity"]
            )

    def test_mutable_archive_refresh_preserves_original_bytes(self):
        class Response(io.BytesIO):
            def __init__(self, body, tag):
                super().__init__(body)
                self.headers = {"ETag": tag}

        url = "https://archive.example.org/light.csv"
        client = mock.Mock()
        client.open.side_effect = [
            Response(b"first", "tag1"),
            HTTPError(url, 304, "unchanged", {}, None),
            Response(b"second", "tag2"),
        ]
        with (
            tempfile.TemporaryDirectory() as root,
            mock.patch.object(w, "public_url", side_effect=lambda x, *args: x),
            mock.patch.object(w.request, "build_opener", return_value=client),
        ):
            first = w.fetch(url, root)
            self.assertEqual(w.fetch(url, root), first)
            meta = next((Path(root) / "linked-products").glob("*.cache.json"))

            def expire():
                data = json.loads(meta.read_text())
                data["checked"] = 0
                meta.write_text(json.dumps(data))

            expire()
            self.assertEqual(w.fetch(url, root), first)
            self.assertEqual(
                client.open.call_args.args[0].get_header("If-none-match"), "tag1"
            )
            expire()
            second = w.fetch(url, root)
            self.assertNotEqual(first, second)
            self.assertEqual(first.read_bytes(), b"first")
            self.assertEqual(second.read_bytes(), b"second")
            self.assertEqual(client.open.call_count, 3)

    def test_retryable_batches(self):
        rows = [
            {
                "provider": "observatory",
                "origin_id": str(n),
                "status": "needs_reduction",
                "url": f"https://example.org/{n}",
            }
            for n in range(90)
        ]
        q = [
            {
                "provider": "observatory",
                "status": "complete",
                "query_url": "https://example.org/query",
            }
        ]
        packets = []
        w.send_ledger(
            lambda site, key, act, body: packets.append(body),
            "site",
            "key",
            "lease",
            "star",
            "example",
            rows,
            q,
        )
        self.assertEqual([r["batch_index"] for r in packets], [0, 1])
        self.assertFalse(packets[0]["final_batch"])
        self.assertTrue(packets[1]["final_batch"])
        self.assertEqual(sum(len(r["records"]) for r in packets), 90)


if __name__ == "__main__":
    unittest.main()
