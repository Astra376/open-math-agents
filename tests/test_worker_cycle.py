"""Ground worker transport, pagination, acknowledgement and cloud handoff tests."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "public/science"))
import worker_cycle as worker

TARGET = "kelt-r000-d025"


def progress(cursor=None, examined=0, exhausted=False):
    return {
        "target": TARGET,
        "inventory_version": "example-v1",
        "cursor": cursor,
        "examined": examined,
        "exhausted": exhausted,
        "status": "complete" if exhausted else "in_progress",
    }


def page(keys, previous=None, *, detail="", exhausted=True):
    return {
        "previous_cursor": previous,
        "objects": [{"key": k, "detail": detail} for k in keys],
        "exhausted": exhausted,
    }


def failure(code):
    return HTTPError(worker.SITE_ORIGIN, code, "mock response", None, None)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dossier = {"target": {"id": TARGET}, "ground_progress": progress()}
        self.claim = {
            "lease": "lease-id",
            "role": "Search",
            "dossier": self.dossier,
            "target": TARGET,
        }
        self.writes = []
        self.release = []
        self.runs = []
        self.special = None
        self.data = page(["a", "b", "c", "d"])

    def measure(self, dossier, cache, after, max_sources):
        self.runs.append(after)
        return {"checkpoint": self.data}

    def site(self, op, **args):
        if op == "claim":
            return self.claim
        if op == "release":
            self.release.append(args)
            return {"released": True}
        self.assertEqual(op, "ground_checkpoint")
        self.writes.append(args)
        if self.special:
            reply = self.special(args)
            if reply is not None:
                return reply
        cursor = (
            args["objects"][-1]["key"] if args["objects"] else args["previous_cursor"]
        )
        return {
            "accepted": True,
            "cursor": cursor,
            "progress": progress(
                cursor,
                self.dossier["ground_progress"]["examined"] + len(args["objects"]),
                args["exhausted"],
            ),
        }

    def cycle(self):
        with patch.object(worker.time, "sleep"), redirect_stdout(io.StringIO()):
            return worker.cycle(
                self.site, self.root, self.root, 32, "KELT", batches=8, run=self.measure
            )

    def test_two_size_limits_split_utf8_report_without_rescreening_or_skipping(self):
        self.data = page(["a", "b", "c", "d"], detail="★" * 10000)
        self.assertEqual(self.cycle(), 4)
        self.assertEqual(self.runs, [None])
        self.assertEqual([r["previous_cursor"] for r in self.writes], [None, "b"])
        self.assertEqual([r["exhausted"] for r in self.writes], [False, True])
        self.assertTrue(all(len(worker.wire(r)) < 82000 for r in self.writes))
        self.assertEqual(self.writes[1]["objects"], self.data["objects"][2:])
        self.assertEqual(self.release[0]["lease"], "lease-id")
        saved = json.loads(next((self.root / TARGET).glob("*.json")).read_text())
        self.assertEqual(saved["checkpoint"], self.data)

    def test_server_413_before_commit_splits_original_batch_at_acknowledged_cursor(
        self,
    ):
        def reject_large(args):
            if len(args["objects"]) > 2:
                raise failure(413)

        self.special = reject_large
        self.assertEqual(self.cycle(), 4)
        self.assertEqual([len(r["objects"]) for r in self.writes], [4, 2, 2])
        self.assertEqual([r["previous_cursor"] for r in self.writes], [None, None, "b"])
        self.assertEqual(self.runs, [None])

    def test_ambiguous_write_retries_identical_bytes_then_accepts_duplicate_ack(self):
        def lost(args):
            if len(self.writes) == 1:
                raise TimeoutError()
            if len(self.writes) == 2:
                return {"accepted": False}
            return {
                "accepted": True,
                "duplicate": True,
                "cursor": "d",
                "progress": progress("d", 4, True),
            }

        self.special = lost
        self.assertEqual(self.cycle(), 4)
        self.assertEqual(len({worker.wire(r) for r in self.writes}), 1)
        self.assertEqual(len(self.writes), 3)
        self.assertEqual(len(self.release), 1)

    def test_invalid_ack_never_advances_local_state_and_releases_known_lease(self):
        self.special = lambda args: {
            "accepted": True,
            "cursor": "d",
            "progress": progress("wrong", 4, True),
        }
        with self.assertRaises(worker.InvalidReply):
            self.cycle()
        self.assertEqual(self.dossier["ground_progress"]["examined"], 0)
        self.assertEqual(len(self.writes), 3)
        self.assertEqual(len(self.release), 1)
        self.assertTrue(list((self.root / TARGET).glob("*.json")))

    def test_malformed_dossier_releases_without_a_write(self):
        self.claim.pop("dossier")
        with self.assertRaises(worker.InvalidReply):
            self.cycle()
        self.assertEqual(self.writes, [])
        self.assertEqual(len(self.release), 1)

    def test_permanent_error_is_not_retried_and_still_releases(self):
        def invalid(args):
            raise failure(422)

        self.special = invalid
        with self.assertRaises(HTTPError):
            self.cycle()
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(len(self.release), 1)

    def test_empty_end_page_and_single_oversized_receipt(self):
        self.data = page([])
        self.assertEqual(self.cycle(), 0)
        self.assertTrue(self.writes[0]["exhausted"])
        with self.assertRaisesRegex(ValueError, "single"):
            worker.checkpoint_prefix(page(["z"], detail="x" * 83000))

    def test_resume_from_other_workers_newer_cursor_after_idempotent_ack(self):
        self.data = page(["a", "b", "c", "d"], detail="x" * 35000)

        def other(args):
            if len(self.writes) == 1:
                self.data = page(["z"], previous="y")
                return {
                    "accepted": True,
                    "duplicate": True,
                    "cursor": "b",
                    "progress": progress("y", 10),
                }

        self.special = other
        self.assertEqual(self.cycle(), 3)
        self.assertEqual(self.runs, [None, "y"])
        self.assertEqual([r["previous_cursor"] for r in self.writes], [None, "y"])

    def test_fresh_cloud_output_cannot_replace_prior_or_concurrent_packet(self):
        dossier = self.root / "dossier.json"
        dossier.write_text(json.dumps(self.dossier))
        packet = self.root / "packet.json"
        worker.write_json(packet, {"old": True}, fresh=True)
        with self.assertRaises(FileExistsError):
            worker.write_json(packet, {"different": True}, fresh=True)
        with (
            patch.object(
                sys,
                "argv",
                ["worker", "--dossier", str(dossier), "--packet", str(packet)],
            ),
            patch.object(worker, "measure") as measure,
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as quit,
        ):
            worker.main()
        self.assertEqual(quit.exception.code, 2)
        measure.assert_not_called()
        self.assertEqual(json.loads(packet.read_text()), {"old": True})

    def test_site_key_has_one_origin_no_redirect_and_bounded_write(self):
        for site in (
            "https://elsewhere.org",
            "http://" + worker.SITE_ORIGIN[8:],
            worker.SITE_ORIGIN + ":8443",
            worker.SITE_ORIGIN + ".evil.test",
            worker.SITE_ORIGIN + "/api",
        ):
            with self.subTest(site=site), self.assertRaises(ValueError):
                worker.call_site(site, "secret", "agent")
        opener = Mock()
        opener.open.return_value = io.BytesIO(b'{"released":true}')
        with patch.object(worker, "build_opener", return_value=opener) as builder:
            client = worker.call_site(worker.SITE_ORIGIN + ":443/", "secret", "agent")
            self.assertEqual(
                client("release", lease="l", reason="done"), {"released": True}
            )
            self.assertIsNone(
                builder.call_args.args[0].redirect_request(
                    None, None, None, None, None, None
                )
            )
            self.assertEqual(
                opener.open.call_args.args[0].full_url,
                worker.SITE_ORIGIN + "/api/release",
            )
            with self.assertRaises(ValueError):
                client("release", reason="x" * 90000)
            opener.open.assert_called_once()

    def test_invalid_response_does_not_masquerade_as_accepted_command(self):
        for content in (b"[]", b"not json", b'{"error":"temporary"}'):
            opener = Mock()
            opener.open.return_value = io.BytesIO(content)
            with (
                self.subTest(content=content),
                patch.object(worker, "build_opener", return_value=opener),
                self.assertRaises(worker.InvalidReply),
            ):
                worker.call_site(worker.SITE_ORIGIN, "secret", "agent")("claim")

    def test_cloud_cli_returns_sendable_contiguous_packet_and_fresh_end_page(self):
        dossier = self.root / "dossier.json"
        dossier.write_text(json.dumps(self.dossier))
        packet = self.root / "first.json"
        argv = ["worker", "--dossier", str(dossier), "--packet", str(packet)]
        self.data = page(["a", "b", "c", "d"], detail="x" * 26000)
        with (
            patch.object(sys, "argv", argv),
            patch.object(
                worker, "measure", return_value=(self.data, self.root / "full.json")
            ),
            redirect_stdout(io.StringIO()) as output,
        ):
            worker.main()
        self.assertEqual(json.loads(output.getvalue())["products"], 2)
        submitted = json.loads(packet.read_text())
        self.assertEqual(submitted["objects"], self.data["objects"][:2])
        self.assertIsNone(submitted["previous_cursor"])
        self.assertFalse(submitted["exhausted"])
        unused = self.root / "end.json"
        with (
            patch.object(sys, "argv", argv[:-1] + [str(unused)]),
            patch.object(worker, "measure", return_value=None),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as stopped,
        ):
            worker.main()
        self.assertEqual(stopped.exception.code, 0)
        self.assertFalse(unused.exists())

    def test_release_error_does_not_replace_original_checkpoint_failure(self):
        def failing(op, **fields):
            if op == "claim":
                return self.claim
            if op == "release":
                return None
            raise failure(422)

        with (
            patch.object(worker.time, "sleep"),
            redirect_stderr(io.StringIO()) as warning,
            self.assertRaises(HTTPError) as original,
        ):
            worker.cycle(failing, self.root, self.root, 4, None, run=self.measure)
        self.assertEqual(original.exception.code, 422)
        self.assertIn("release unconfirmed", warning.getvalue())

    def test_watch_continues_with_other_fields_and_honors_a_requested_mission(self):
        stalled = worker.ArchiveBlocked("temporary")
        stalled.target = "superwasp-r248-d055"
        for mission, expected in [
            ([], [None, "KELT"]),
            (["--mission", "SuperWASP"], ["SuperWASP", "SuperWASP"]),
        ]:
            with (
                self.subTest(mission=mission),
                patch.object(
                    sys, "argv", ["worker", "--watch", "--max-cycles", "2", *mission]
                ),
                patch.dict(worker.os.environ, {"ATLAS_KEY": "local-test"}),
                patch.object(worker, "call_site"),
                patch.object(worker.time, "sleep"),
                patch.object(worker, "cycle", side_effect=[stalled, 1]) as cycle,
                redirect_stderr(io.StringIO()),
            ):
                worker.main()
                self.assertEqual(
                    [call.args[4] for call in cycle.call_args_list], expected
                )
