import hashlib
import importlib.util
import io
import json
import math
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

MODULE = Path(__file__).resolve().parents[1] / "public/science/sky-observations.py"
spec = importlib.util.spec_from_file_location("sky_observations", MODULE)
sky = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sky)


def observation(n, **extra):
    return {
        "service_url": "https://archive.example/tap",
        "obs_id": f"id{n}",
        "obs_collection": "example",
        "dataproduct_type": "image",
        "access_kind": "direct",
        "access_url": f"https://archive.example/{n}.fits",
        "access_format": "application/fits",
        "data_rights": "unknown",
        "s_ra": 359.99,
        "s_dec": 20.1,
        "t_min": 59000,
        "t_max": 59001,
        "facility": f"facility-{n}",
        **extra,
    }


def reply(rows, status="complete"):
    return {
        "status": status,
        "registry": {"status": "complete"},
        "services": [
            {
                "service_url": "https://archive.example/tap",
                "status": status,
                "truncated": status != "complete",
            }
        ],
        "observations": rows,
    }


def filled(args, rows):
    return sky.scan(args, lambda *a, **kw: reply(rows))


class FakeData(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.headers = {
            "Content-Type": "application/fits",
            "Content-Length": str(len(data)),
        }

    def geturl(self):
        return "https://archive.example/original"


class SkyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.base = [
            "--out",
            str(self.root),
            "--ra",
            "359.99",
            "--dec",
            "20",
            "--radius",
            "1",
        ]

    def test_upgrade_revisits_a_completed_tap_only_cell(self):
        args = sky.parse(self.base)
        filled(args, [observation(1)])

        def combined(*unused, **kw):
            self.assertEqual(kw["archive_pass"], 1)
            result = reply([observation(2)])
            result.update(
                archive_pass=1,
                registry={
                    "status": "complete",
                    "families": {name: {} for name in sky.REGIONAL_FAMILIES},
                },
            )
            return result

        with patch.object(sky, "regional_archives", side_effect=combined) as adapter:
            sky.scan(args)
            sky.scan(args)
        self.assertEqual(adapter.call_count, 1)

    def test_completed_two_family_cell_reopens_and_keeps_previous_partial_evidence(
        self,
    ):
        args = sky.parse(self.base)
        old = reply([observation(1)])
        old["archive_pass"] = 4
        old["registry"]["families"] = {"tap": {}, "image_spectrum": {}}
        sky.scan(args, lambda *a, **kw: old)
        incomplete = reply([], "partial")
        incomplete["archive_pass"] = 5
        incomplete["registry"]["families"] = {
            "tap": {"status": "complete"},
            "image_spectrum": {"status": "complete"},
            "catalog": {"status": "pending"},
        }
        with patch.object(sky, "regional_archives", return_value=incomplete) as adapter:
            self.assertEqual(sky.scan(args)["partial_cells"], 1)
            self.assertEqual(sky.scan(args)["unique_observation_packets"], 1)
        self.assertEqual(adapter.call_count, 1)
        self.assertEqual(adapter.call_args.kwargs["archive_pass"], 5)

    def test_regional_service_rotation_and_product_selection(self):
        import vo_conesearch
        import vo_dal
        import vo_registry

        with ExitStack() as stack:
            calls = {}
            for name, mod in zip(
                sky.REGIONAL_FAMILIES, (vo_registry, vo_dal, vo_conesearch)
            ):
                calls[name] = stack.enter_context(
                    patch.object(mod, "gather_observations", return_value=reply([]))
                )
                stack.enter_context(
                    patch.object(mod, "iter_observations", return_value=iter(()))
                )
            options = {
                "max_services": 1,
                "concurrency": 1,
                "max_seconds": 5,
                "product_types": None,
                "start_mjd": 50000,
                "end_mjd": None,
                "service_urls": None,
                "expand_datalinks": True,
                "all_cone_catalogues": True,
            }
            for i, expected in enumerate(sky.REGIONAL_FAMILIES):
                result = sky.regional_archives(
                    {}, self.root, archive_pass=i + 1, **options
                )
                self.assertEqual(
                    set(result["registry"]["families"]), set(sky.REGIONAL_FAMILIES)
                )
                self.assertEqual(calls["catalog"].call_args.kwargs["terms"], ["*"])
                self.assertNotIn("terms", calls["tap"].call_args.kwargs)
                self.assertEqual(
                    [
                        n
                        for n, op in calls.items()
                        if op.call_args.kwargs["max_services"]
                    ],
                    [expected],
                )
                self.assertTrue(
                    all(
                        op.call_args.kwargs["concurrency"] == 1 for op in calls.values()
                    )
                )
                self.assertTrue(
                    all(
                        0 < op.call_args.kwargs["max_seconds"] <= 5
                        for op in calls.values()
                    )
                )
                self.assertFalse(
                    set(calls["catalog"].call_args.kwargs)
                    & {
                        "product_types",
                        "start_mjd",
                        "end_mjd",
                        "expand_datalinks",
                        "service_urls",
                    }
                )
            calls["catalog"].reset_mock()
            result = sky.regional_archives(
                {}, self.root, **{**options, "product_types": ["image"]}
            )
            calls["catalog"].assert_not_called()
            self.assertEqual(
                result["registry"]["families"]["catalog"]["status"], "excluded_type"
            )

    def test_catalogue_time_window_and_evidence(self):
        args = sky.parse([*self.base, "--start", "58999", "--end", "59005"])
        url = "https://archive.example/cone?RA=359.99&DEC=20&SR=1"
        row = observation(
            8,
            catalog_ivoid="ivo://example/catalog",
            origin_id="ivo://example/catalog#row",
            protocol="scs",
            classification="catalog",
            s_ra=359.99,
            s_dec=20.0,
            t_min=None,
            t_max=None,
            dataproduct_type="measurements",
            query_url=url,
            access_url=url,
            access_kind="service",
        )
        raw = reply(
            [
                row,
                {**row, "access_url": url + "&VERB=2"},
                {**row, "s_ra": 20.0, "origin_id": "outside"},
            ]
        )
        raw["registry"]["families"] = {
            "catalog": {"status": "complete", "coverage_status": "complete"}
        }
        summary = sky.scan(args, lambda *a, **kw: raw)
        self.assertEqual(summary["unique_observation_packets"], 1)
        self.assertEqual(summary["partial_cells"], 1)
        info = json.loads((self.root / "source-status.jsonl").read_text())
        self.assertEqual(
            info["registry"]["families"]["catalog"]["coverage_status"], "partial"
        )
        packet = json.loads((self.root / "observations.jsonl").read_text())
        self.assertEqual(packet["assignment"]["kind"], "inspect_catalog_entry")
        self.assertEqual(packet["time_mjd"]["coverage"], "unknown_or_one_sided")
        self.assertFalse(packet["original_products"])
        ledger = next(
            record
            for kind, record in sky.ledger_items(self.root, summary["scope"], {})
            if kind == "records"
        )
        self.assertEqual(ledger["classification"], "catalog")
        self.assertEqual(ledger["origin_id"], row["origin_id"])
        self.assertEqual(ledger["provenance_url"], url)

    def test_dal_asset_products_and_provenance(self):
        row = observation(
            1,
            protocol="ssa",
            asset_id="dal:one",
            query_url="https://archive.example/ssa?POS=0",
        )
        second = {**row, "asset_id": "dal:two"}
        self.assertNotEqual(sky.identity(row), sky.identity(second))
        self.assertEqual(sky.archive_record_url(row), row["query_url"])
        self.assertIsNone(
            sky.packet({**row, "is_simulation": True}, {}, (0, 0, 0, 0, 0))
        )

    def test_geometry(self):
        for a, d, r, t in [
            (359.9, 89.9, 10, 2),
            (8, -90, 180, 10),
            (139, -60, 17, 0.8),
            (42, 4, 0.05, 0.05),
        ]:
            grid = list(sky.cells(a, d, sky.rings(r, t)))
            for i in range(25):
                for j in range(31):
                    ra, dec = sky.offset(
                        a, d, math.radians(r * i / 24), math.tau * j / 31
                    )
                    self.assertTrue(
                        any(
                            sky.separation(ra, dec, x, y) <= w + 1e-8
                            for _, x, y, w, _ in grid
                        )
                    )
        scope = {"ra": 23.0, "dec": 42.0, "radius": 2.0}
        cell = (0, 23, 43.9, 1.0, 1.9)
        self.assertEqual(
            sky.within_region({"s_region": "CIRCLE ICRS 23 44.5 0.1"}, scope, cell),
            "outside",
        )
        self.assertEqual(
            sky.within_region({"s_region": "CIRCLE ICRS 23 44.5 1"}, scope, cell),
            "footprint_overlap",
        )
        self.assertEqual(
            sky.within_region({"s_region": "POLYGON ..."}, scope, cell),
            "boundary_overlap_unverified",
        )

    def test_observation_granularity_and_access(self):
        native = observation(1, obs_publisher_did="ivo://example/master")
        alias = dict(native, service_url="https://mirror.example/tap")
        variants = [
            observation(2, access_url=f"https://archive.example/{ext}")
            for ext in ("a.fits", "b.fits")
        ]
        restricted = observation(3, data_rights="proprietary")
        links = observation(
            4,
            access_kind="datalink",
            data_links=[
                {
                    "url": "https://files.example/original",
                    "semantics": "#this",
                    "content_type": "application/fits",
                },
                {"url": "https://files.example/preview", "semantics": "#preview"},
                {
                    "url": "https://files.example/error",
                    "semantics": "#this",
                    "error_message": "unavailable",
                },
            ],
        )
        result = filled(
            sky.parse(self.base + ["--start", "58999", "--types", "image,cube"]),
            [
                native,
                alias,
                *variants,
                restricted,
                links,
                observation(5, t_max=58000),
                observation(6, dataproduct_type="spectrum"),
            ],
        )
        self.assertEqual(result["status"], "complete_within_queried_registry_scope")
        self.assertEqual(result["unique_observation_packets"], 5)
        records = [
            json.loads(s)
            for s in (self.root / "observations.jsonl").read_text().splitlines()
        ]
        self.assertEqual(
            len(
                next(p for p in records if len(p["archive_services"]) == 2)[
                    "original_products"
                ]
            ),
            1,
        )
        self.assertFalse(
            sky.get_packet(self.root, sky.identity(restricted))["original_products"]
        )
        self.assertEqual(
            [
                l["url"]
                for l in sky.get_packet(self.root, sky.identity(links))[
                    "original_products"
                ]
            ],
            ["https://files.example/original"],
        )
        self.assertNotIn("planet_candidate", records[0])

    def test_budget_resume_and_errors(self):
        args = sky.parse(self.base + ["--tile-radius", ".6", "--max-cells", "1"])
        calls = []

        def gather(target, cache, **kw):
            calls.append((target, kw))
            return reply([observation(len(calls))], "partial")

        r = sky.scan(args, gather)
        self.assertEqual(r["visited_cells"], 1)
        self.assertEqual(r["partial_cells"], 1)
        self.assertGreater(r["unvisited_cells"], 0)
        self.assertIsNone(calls[0][1]["product_types"])
        self.assertNotIn("catalog_id", calls[0][0])
        r = sky.scan(args, gather)
        self.assertEqual(r["visited_cells"], 2)
        self.assertNotEqual(calls[0][0]["id"], calls[1][0]["id"])
        args.retry_partial = True

        def fail(*a, **kw):
            raise OSError("Service lost")

        r = sky.scan(args, fail)
        self.assertEqual(r["unique_observation_packets"], 2)
        self.assertEqual(r["status"], "partial")
        with self.assertRaisesRegex(ValueError, "different sky"):
            sky.scan(sky.parse(self.base + ["--types", "image"]), gather)

    def test_sync_replay_region_and_refuse_unrelated_target(self):
        args = sky.parse(self.base)
        filled(args, [observation(i) for i in range(93)])
        records = []
        ledger = {}
        target = {
            "id": "sky-123",
            "kind": "sky_region",
            "ra": 359.99,
            "dec": 20.0,
            "radius_deg": 1.0,
        }

        def call(site, key, action, data):
            records.append((action, data))
            if action == "import_target":
                self.assertEqual(data["kind"], "sky_region")
                self.assertNotIn("catalog_id", data)
                return {"target": target}
            if action == "target":
                return {"target": target}
            if action == "claim":
                return {"lease": "lease-123", "dossier": {"target": target}}
            if action == "observations_batch":
                self.assertLessEqual(len(data["records"]) + len(data["providers"]), 80)
                self.assertLess(len(sky.jsonstr(data).encode()), 80000)
                packet = (data["run_id"], data["batch_index"])
                if packet in ledger:
                    self.assertEqual(data, ledger[packet])
                ledger[packet] = data
                self.assertEqual(data["search_family"], "world_inventory")
            return {}

        opts = sky.parse(["sync", "--out", str(self.root), "--import-region"])
        opts.dry_run = True
        result = sky.sync(opts, call)
        self.assertEqual(result["counts"]["records"], 93)
        self.assertFalse(records)
        self.assertEqual(result["counts"]["providers"], 1)
        opts.dry_run = False
        with patch.dict(os.environ, ATLAS_KEY="local-test"):
            first = sky.sync(opts, call)
            second = sky.sync(opts, call)
            self.assertEqual(first["target_id"], target["id"])
            self.assertEqual(first["run_id"], second["run_id"])
            self.assertEqual(len(ledger), 2)
            self.assertEqual([p["final_batch"] for p in ledger.values()], [False, True])
            self.assertEqual(records[-1][0], "release")
            first_product = next(iter(ledger.values()))["records"][0]
            self.assertEqual(first_product["identity"]["basis"], "field")
            self.assertEqual(first_product["status"], "needs_reduction")
            self.assertIn("SELECT", first_product["provenance_url"])
            records.clear()
            managed = sky.parse(
                [
                    "sync",
                    "--out",
                    str(self.root),
                    "--target",
                    target["id"],
                    "--lease",
                    "lease-123",
                ]
            )
            self.assertEqual(sky.sync(managed, call)["status"], "synced")
            self.assertEqual(
                [a for a, _ in records],
                ["target", "observations_batch", "observations_batch"],
            )
            target["kind"] = "blind"
            with self.assertRaisesRegex(ValueError, "sky_region"):
                sky.sync(
                    sky.parse(["sync", "--out", str(self.root), "--target", "sky-123"]),
                    call,
                )
            self.assertEqual(records[-1][0], "release")
        with self.assertRaisesRegex(ValueError, "outside"):
            sky.field_check(
                {"kind": "sky_region", "ra": 359.99, "dec": 20, "radius_deg": 0.1},
                {"ra": 359.99, "dec": 20, "radius": 1},
            )

    def test_region_workflow_uses_actual_sky_radius_and_lease(self):
        t = {
            "id": "region-offline",
            "kind": "sky_region",
            "ra": 359.99,
            "dec": 20.0,
            "radius_deg": 1.874,
        }
        observed = []

        def gather(target, cache, **kw):
            observed.append(kw["radius_arcsec"])
            return reply([observation(1)])

        sent = []

        def desk(site, key, action, data):
            sent.append(action)
            self.assertEqual(data["lease"], "existing-lease")
            return {}

        with patch.dict(os.environ, ATLAS_KEY="local-test"):
            r = sky.run_dossier_region(
                {"target": t},
                self.root,
                "https://example.org",
                "existing-lease",
                4,
                _gather=gather,
                _desk=desk,
            )
        self.assertEqual(observed, [1.874 * 3600])
        self.assertEqual(sent, ["observations_batch"])
        self.assertEqual(r["ledger"]["target_id"], t["id"])
        self.assertEqual(r["complete_cells"], 1)
        self.assertEqual(r["observations"], 1)

    def test_published_detector_footprint(self):
        try:
            import astropy
        except ImportError:
            self.skipTest("Published detector WCS requires the science dependencies")
        self.assertTrue(astropy.__version__)
        field = "tess-ffi-s0001-1-1-3-4"
        g = sky.tile_geometry(field)
        self.assertEqual(g["sampled_grid_locations"], 33 * 33)
        self.assertGreater(g["angular_radius_deg"], g["max_sample_radius_deg"])
        a, b = g["center_icrs_deg"]
        t = {"id": field, "kind": "blind_field", "ra": a, "dec": b}

        def gather(target, cache, **kw):
            self.assertEqual(kw["radius_arcsec"], 3600 * g["angular_radius_deg"])
            return reply(
                [
                    observation(1, s_ra=a, s_dec=b),
                    observation(2, s_ra=a + 2, s_dec=b),
                    observation(
                        3, s_ra=a + 1, s_dec=b, s_region=f"CIRCLE ICRS {a} {b} 2"
                    ),
                ],
                "partial",
            )

        r = sky.run_dossier_region(t, self.root, None, _gather=gather)
        self.assertEqual(r["target_kind"], "blind_field")
        self.assertEqual(r["partial_cells"], 1)
        self.assertEqual(
            r["scope"]["field_geometry"]["model"], "reference_FFI_TAN_SIP_WCS"
        )
        rels = {
            p["region_relation"]
            for p in map(
                json.loads, (self.root / "observations.jsonl").read_text().splitlines()
            )
        }
        self.assertEqual(
            rels,
            {
                "observation_center_inside_tile",
                "published_footprint_intersects_tile",
                "tile_overlap_unverified",
            },
        )
        sky.field_check(t, r["scope"])
        sky.run_dossier_region(t, self.root, None, _gather=gather)
        with self.assertRaisesRegex(ValueError, "differs"):
            sky.run_dossier_region(dict(t, ra=a + 10), self.root, None, _gather=gather)

    def test_stage_validation_and_associate(self):
        rows = [observation(1), observation(2)]
        filled(sky.parse(self.base), rows)
        ms = []
        for i, row in enumerate(rows):
            packet = sky.identity(row)
            opts = sky.parse(["stage", "--out", str(self.root), "--packet", packet])
            body = b"SIMPLE  = T" + bytes([i]) * 2870
            result = sky.stage(opts, lambda *a, data=body, **kw: FakeData(data))
            self.assertEqual(result["sha256"], hashlib.sha256(body).hexdigest())
            path = Path(result["evidence_file"]).parent / "product.bin"
            self.assertEqual(path.read_bytes(), body)
            with self.assertRaisesRegex(ValueError, "webpage"):
                sky.stage(opts, lambda *a, **kw: FakeData(b"<html>blocked</html>"))
            self.assertEqual(path.read_bytes(), body)
            opts.max_bytes = 20
            with self.assertRaisesRegex(ValueError, "exceeds"):
                sky.stage(opts, lambda *a, data=body, **kw: FakeData(data))
            ms.append(
                {
                    "measurement_id": str(i),
                    "packet_id": packet,
                    "product_sha256": result["sha256"],
                    "position_kind": "measured_source",
                    "frame": "ICRS",
                    "localization_method": "test injection PSF",
                    "ra": 1 + i * 0.00003,
                    "dec": 10,
                    "sigma_pos_arcsec": 0.1,
                    "position_epoch_mjd": 59000,
                    "time_standard": "BJD_TDB",
                    "period_days": 18.45,
                    "period_sigma_days": 0.0001,
                    "epoch_bjd_tdb": 2459000.2 + i * 18.45,
                    "epoch_sigma_days": 0.001,
                }
            )
        path = self.root / "measurements.jsonl"
        args = sky.parse(
            ["associate", "--out", str(self.root), "--measurements", str(path)]
        )

        def run(records):
            path.write_text("\n".join(json.dumps(m) for m in records))
            sky.associate(args)
            return json.loads((self.root / "associations.json").read_text())

        pole = run(ms)
        self.assertEqual(pole["planet_confirmations"], 0)
        link = pole["pairs"][0]
        self.assertEqual(link["signal_status"], "independent_measurement_review")
        self.assertEqual(link["ephemeris_agreement"], "period_and_phase_consistent")
        amb = run([*ms, dict(ms[0], measurement_id="neighbor", ra=1.00002)])
        self.assertTrue(
            all(p["localization_status"].startswith("ambiguous") for p in amb["pairs"])
        )
        moving = run([ms[0], dict(ms[1], position_epoch_mjd=60000)])
        self.assertEqual(
            moving["pairs"][0]["localization_status"], "astrometric_motion_unresolved"
        )
        motion = run(
            [
                dict(ms[0], pm_ra_cosdec_mas_yr=20, pm_dec_mas_yr=0, pm_sigma_mas_yr=1),
                dict(ms[1], position_epoch_mjd=60000),
            ]
        )
        self.assertTrue(motion["pairs"][0]["epoch_motion_checked"])
        with self.assertRaisesRegex(ValueError, "measured_source"):
            run([dict(ms[0], position_kind="field_center")])


if __name__ == "__main__":
    unittest.main()
