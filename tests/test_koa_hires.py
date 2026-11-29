"""Keck public retrieval, targeting, release, paging, and truncated-query regressions."""

import csv
import io
import re
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public/science"))
import koa_hires as koa
import world_observations as world


def row(n, instrument="HIRES"):
    fields = (*koa.COMMON, *koa.INSTRUMENTS[instrument])
    key = f"HI.19950912.{n:05d}.fits"
    return {
        **dict.fromkeys(fields, ""),
        "koaid": key,
        "object": "Tau Cet",
        "targname": "HD 10700",
        "ra": "26.017",
        "dec": "-15.938",
        "utdatetime": "1995-09-12 14:36:54",
        "date_obs": "1995-09-12 00:00:00",
        "propint": "150",
        "koaimtyp": "object",
        "filehand": "/koadata4/HIRES/19950912/lev0/" + key,
        "instrume": instrument,
        "elaptime": "60",
    }


def response(rows, columns):
    file = io.StringIO()
    writer = csv.DictWriter(file, fieldnames=columns)
    writer.writeheader()
    writer.writerows(rows)
    return file.getvalue().encode()


def service(n, hard_page_size):
    def fetch(source, url, *_):
        source["queries"].append(url)
        q = parse_qs(urlsplit(url).query)["QUERY"][0]
        if "koaimtyp='object'" not in q or "CIRCLE('ICRS'" not in q:
            raise AssertionError(q)
        bounds = re.findall(r"koaid(>=|>|<)'([^']+)'", q)
        keys = [row(i) for i in range(n)]
        for op, x in bounds:
            keys = [
                r
                for r in keys
                if (
                    r["koaid"] > x
                    if op == ">"
                    else r["koaid"] >= x
                    if op == ">="
                    else r["koaid"] < x
                )
            ]
        if "COUNT(" in q:
            return response(
                [
                    {
                        "n": str(len(keys)),
                        "min_id": keys[0]["koaid"] if keys else "",
                        "max_id": keys[-1]["koaid"] if keys else "",
                    }
                ],
                ["n", "min_id", "max_id"],
            )
        return response(keys[:hard_page_size], list(row(0)))

    return fetch


class KOATest(unittest.TestCase):
    def setUp(self):
        self.target = {
            "name": "tau Ceti",
            "aliases": ["HD 10700"],
            "ra": 26.017,
            "dec": -15.938,
        }

    def test_service_limit_does_not_silently_drop_rows(self):
        with patch.object(koa, "get", service(5, 2)):
            result = koa.gather_observations(self.target, None, instruments=["HIRES"])
        self.assertEqual(result["status"], "complete")
        self.assertEqual(len(result["observations"]), 5)
        self.assertGreater(len(result["sources"][0]["queries"]), 4)
        raw = result["observations"][0]
        obs = world.observation(raw, self.target, "KOA")
        self.assertEqual(obs["classification"], "spectrum")
        self.assertEqual(obs["identity"]["basis"], "identifier")
        self.assertEqual(obs["status"], "needs_reduction")
        self.assertIn("getKOA", obs["url"])
        self.assertIn("TAP/sync", obs["provenance_url"])
        self.assertAlmostEqual(raw["separation_arcsec"], 0.0)

    def test_resume_matches_unbounded_sequence(self):
        with patch.object(koa, "get", service(7, 3)):
            opts = {"instruments": ["HIRES"]}
            part = koa.gather_observations(self.target, None, limit=4, **opts)
            self.assertEqual(part["status"], "partial")
            cursor = part["sources"][0]["resume_after"]
            rest = koa.gather_observations(
                self.target, None, after={"HIRES": cursor}, **opts
            )
            all_rows = koa.gather_observations(self.target, None, **opts)
            self.assertEqual(
                all_rows["observations"], part["observations"] + rest["observations"]
            )
        self.assertEqual(rest["status"], "complete")

    def test_count_mismatch_is_incomplete(self):
        with patch.object(koa, "get", service(5, 0)):
            data = koa.gather_observations(self.target, None, instruments=["HIRES"])
        self.assertEqual(data["status"], "partial")
        self.assertEqual(data["sources"][0]["reported_rows"], 5)
        self.assertEqual(data["sources"][0]["rows"], 0)

    def test_rights_identity_modes_and_filehandles(self):
        today = date(2026, 11, 29)
        r = {**row(0), "date_obs": "2024-01-31", "propint": "1"}
        self.assertEqual(koa.release(r, today), ("public", "2024-02-29"))
        r.update(propint="999", object="neighbour", targname="")
        k = koa.project(r, "HIRES", 26.017, -15.938, {"taucet"}, today)
        self.assertEqual(k["association"], "position_cone")
        self.assertIsNone(k["access_url"])
        self.assertEqual(k["access_status"], "restricted")
        r["propint"] = ""
        self.assertEqual(koa.release(r, today), ("unknown", None))
        self.assertIsNone(koa.product_url({**r, "filehand": "/unrelated/file.fits"}))
        for inst, metadata, expected in [
            ("NIRC2", {"slitname": "open", "filter": "Kp"}, "image"),
            ("NIRC2", {"filter": "grism"}, "spectrum"),
            ("NIRSPEC", {"camera": "scam"}, "image"),
            ("NIRSPEC", {"camera": "spec"}, "spectrum"),
            ("KPF", {"datalvl": "0"}, "spectrum"),
        ]:
            with self.subTest(inst=inst, metadata=metadata):
                self.assertEqual(
                    koa.project(
                        {**row(0, inst), **metadata},
                        inst,
                        26.017,
                        -15.938,
                        set(),
                        today,
                    )["kind"],
                    expected,
                )


if __name__ == "__main__":
    unittest.main()
