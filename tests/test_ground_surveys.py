import hashlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "public" / "science"))
import ground_surveys as g


class GroundSurveyTests(unittest.TestCase):
    def test_native_resume_uses_every_kelt_key_and_bounded_lookahead(self):
        columns = g.ORDER["kelt"]
        start = "KELT_N02_lc_000001_V01_east"
        rows = [
            dict(zip(columns, (start, "west", r, "V01"), strict=True))
            for r in ("raw", "tfa")
        ]
        with patch.object(
            g, "urlopen", return_value=io.BytesIO(json.dumps(rows).encode())
        ):
            page, done, url, following = g.native_page(
                "kelt", "ra<1", start + "|east|tfa|V01", 1
            )
        self.assertEqual(page, rows[:1])
        self.assertFalse(done)
        self.assertEqual(following, rows[1])
        query = parse_qs(urlsplit(url).query)["query"][0]
        self.assertIn("SELECT TOP 2", query)
        self.assertIn("kelt_orientation>'east'", query)
        self.assertIn("proc_type='tfa' AND kelt_proc_version>'V01'", query)
        self.assertNotIn("OFFSET", query)

    def test_partial_failure_never_advances_over_unresolved_product(self):
        rows = [{"sourceid": "first"}, {"sourceid": "second"}]
        with (
            patch.object(
                g, "native_page", return_value=(rows, True, "https://example", None)
            ),
            patch.object(
                g,
                "measure",
                side_effect=[({"key": "first"}, {}), ValueError("hash mismatch")],
            ),
        ):
            out = g.run_query("superwasp", "ra<1", ".", None, 2)
        self.assertEqual(
            out["checkpoint"],
            {
                "objects": [{"key": "first"}],
                "exhausted": False,
                "previous_cursor": None,
            },
        )
        self.assertEqual(out["blocked"]["key"], "second")

    def test_paired_mount_and_tfa_identity_uses_manifest_filename_and_tap_statistics(
        self,
    ):
        native = "KELT_N02_lc_000001_V01_east"
        row = {
            "kelt_sourceid": native,
            "kelt_field": "N02",
            "kelt_orientation": "west",
            "proc_type": "tfa",
            "kelt_proc_version": "V01",
            "npts": 3,
            "bjdstart": 2454034.1,
            "bjdstop": 2454034.3,
            "mean": 11.0,
            "median": 11.0,
            "minvalue": 10.0,
            "maxvalue": 12.0,
        }
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            names = [
                f"KELT_N02_lc_{number:06d}_V01_{mount}_{red}_lc.tbl"
                for number, mount in (
                    (1, "east"),
                    (7676, "west"),
                    (2, "east"),
                    (5, "west"),
                )
                for red in ("raw", "tfa")
            ]
            body = "".join(
                f"wget -O '{n}' 'http://exoplanetarchive.ipac.caltech.edu:80/data/ETSS//KELT2/005/055/73/{n}'\n"
                for n in names
            ).encode()
            with tarfile.open(folder / "KELT_wget.tar.gz", "w:gz") as tar:
                info = tarfile.TarInfo("KELT_N02_wget.bat")
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))
            urls = g.kelt_urls(folder, row)
            self.assertEqual(urls, [g.HOST + "/data/ETSS/KELT2/005/055/73/" + names[3]])
            url = urls[0]
            path = (
                folder
                / "light-curves"
                / (hashlib.sha256(url.encode()).hexdigest() + ".tbl")
            )
            path.parent.mkdir()
            path.write_text(
                "\\INPUT_TYPE = RAW\n\\INPUT_FILE = "
                + names[3].replace("_lc.tbl", ".dat")
                + "\n"
                "|TIME|MAG|MAG_ERR|\n|d|mag|mag|\n2454034.1 12 .1\n2454034.2 11 .1\n2454034.3 10 .1\n"
            )
            self.assertEqual(g.resolve(folder, "kelt", row)[0], url)
            with self.assertRaisesRegex(ValueError, "matching TAP identity"):
                g.resolve(folder, "kelt", dict(row, median=10.5))

    def test_holdout_recovers_injected_repeat_and_rejects_training_only_dip(self):
        rng = np.random.default_rng(418)
        times = 2454000 + (np.arange(144)[:, None] + np.linspace(0.1, 0.48, 36)).ravel()
        period = 2.713
        mid = 2454000.247
        in_transit = np.abs((times - mid + period / 2) % period - period / 2) < 0.041
        base = 1 + rng.normal(0, 0.0008, len(times))

        def fit(mask):
            f = base.copy()
            f[mask] -= 0.018
            return g.screen(
                "superwasp",
                {},
                np.asarray([times, f, np.full(len(f), 0.0008), np.full(len(f), 32)]),
            )

        full = fit(in_transit)
        self.assertEqual(full["status"], "lead")
        self.assertLess(abs(full["best_peak"]["period_days"] - period), 0.005)
        self.assertEqual(full["time_system"], "HJD_UTC")
        held = fit(in_transit & (times < full["holdout_start_archive_day"]))
        self.assertEqual(held["status"], "screened")
        self.assertAlmostEqual(
            full["best_peak"]["period_days"], held["best_peak"]["period_days"], 10
        )

    def test_joined_source_preserves_independent_exposure_count_and_holdout(self):
        path = ROOT / "public/research/ground-surveys/kelt-n02-source.json"
        report = json.loads(path.read_text())
        combined = report["joint_source_check"]
        self.assertEqual(len(combined["products"]), 4)
        self.assertEqual(combined["samples"], 2394)
        self.assertEqual(
            combined["raw_selected"] + combined["tfa_selected"], combined["samples"]
        )
        self.assertEqual(
            combined["samples"] + combined["duplicate_measurements_removed"],
            combined["input_rows"],
        )
        self.assertEqual(
            combined["train_samples"] + combined["holdout_samples"], combined["samples"]
        )
        self.assertEqual(len(combined["training_calibration"]), 4)
        self.assertFalse(report["blocked"])

    def test_resumed_source_retrieves_missing_products_without_rewinding_receipt(self):
        source = "KELT_N02_lc_000001_V01_east"

        def row(mount):
            return dict(
                zip(g.ORDER["kelt"], (source, mount, "raw", "V01"), strict=True)
            )

        east, west = row("east"), row("west")
        prior = g.row_key("kelt", east)
        with (
            patch.object(
                g,
                "native_page",
                side_effect=[
                    ([west], True, "page", None),
                    ([east, west], True, "object", None),
                ],
            ),
            patch.object(
                g,
                "measure",
                side_effect=lambda survey, r, cache: (
                    {"key": g.row_key(survey, r), "status": "screened"},
                    {"archive_row": r},
                ),
            ),
            patch.object(
                g, "combined_kelt", return_value={"status": "screened"}
            ) as join,
        ):
            result = g.run_query("kelt", "ra<1", ".", prior, 1, join_kelt=True)
        self.assertEqual(result["checkpoint"]["previous_cursor"], prior)
        self.assertEqual(
            [p["key"] for p in result["checkpoint"]["objects"]],
            [g.row_key("kelt", west)],
        )
        self.assertEqual(
            {p["archive_row"]["kelt_orientation"] for p in join.call_args.args[0]},
            {"east", "west"},
        )

    def test_native_quality_and_timestamp_masks(self):
        data = np.asarray(
            [
                [2454000, 2454000, 2454001, 2454002, 2454003],
                [2, 2, 2, 0, 2],
                [0.1, 0.1, 0.2, 0.1, 0.3],
                [32, 32, 0, 32, 64],
            ]
        )
        r = g.screen("superwasp", {}, data)
        self.assertEqual(
            (r["samples"], r["discarded"], r["status"]), (2, 3, "insufficient")
        )
        self.assertEqual(r["first_archive_day"], 2454000)
        k = g.screen(
            "kelt",
            {"kelt_field": "N04", "kelt_orientation": "east", "proc_type": "raw"},
            data[:3],
        )
        self.assertIn("JD_TT", k["time_system"])

    def test_public_receipts_match_both_native_partition_releases(self):
        for survey, target, total in (
            ("kelt", "kelt-r000-d025", 2),
            ("superwasp", "superwasp-r019-d042", 8),
        ):
            report = json.loads(
                (
                    ROOT / "public/research/ground-surveys" / (target + ".json")
                ).read_text()
            )
            self.assertRegex(report["inventory_version"], r"^[a-f0-9]{64}$")
            self.assertRegex(report["software"]["worker_sha256"], r"^[a-f0-9]{64}$")
            self.assertEqual(report["survey"], survey)
            self.assertTrue(report["checkpoint"]["exhausted"])
            self.assertIsNone(report["blocked"])
            self.assertEqual(len(report["results"]), total)
            for receipt, science in zip(
                report["checkpoint"]["objects"], report["results"], strict=True
            ):
                self.assertEqual(len(receipt["sha256"]), 64)
                self.assertEqual(receipt["sha256"], science["sha256"])
                self.assertEqual(receipt["samples"], science["samples"])
                self.assertGreater(receipt["samples"], 0)


if __name__ == "__main__":
    unittest.main()
