"""Run a continuously resumable ground-survey worker, or measure a leased batch offline."""

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
from http.client import IncompleteRead, RemoteDisconnected
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ground_surveys import run_partition


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


SITE_ORIGIN = "https://open-exoplanet-agents.astra376.chatgpt.site"
# The REST route accepts 90,000 bytes. D1 independently caps normalized
# objects at 82,000 bytes, after adding host IDs. Leave room for 32 host IDs,
# numeric canonicalization, and the envelope used by connected agents.
CHECKPOINT_BYTES = 76000
TRANSIENT_HTTP = {408, 425, 429}


class InvalidReply(ValueError):
    """A write may have succeeded without returning its acknowledgement."""


class ArchiveBlocked(RuntimeError):
    """No contiguous, measurable observations are currently available."""

    target = None


def wire(value):
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


def write_json(path, value, fresh=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as f:
        temp = Path(f.name)
    try:
        with temp.open("wb") as f:
            f.write(wire(value))
            f.flush()
            os.fsync(f.fileno())
        if fresh:
            # Atomic no-replace installation, even with two local workers.
            os.link(temp, path)
        else:
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def call_site(site, token, name):
    u = urlsplit(site)
    if (
        u.scheme != "https"
        or u.hostname != urlsplit(SITE_ORIGIN).hostname
        or u.port not in (None, 443)
        or u.username is not None
        or u.password is not None
        or u.path not in ("", "/")
        or u.query
        or u.fragment
    ):
        raise ValueError("ATLAS_KEY is scoped to " + SITE_ORIGIN)
    opener = build_opener(NoRedirect())

    def call(op, **data):
        if op not in ("claim", "beat", "ground_checkpoint", "release"):
            raise ValueError("Unknown worker operation.")
        payload = wire(dict(data, agent_name=name))
        if len(payload) > 90000:
            raise ValueError("Request exceeds the site limit.")
        req = Request(
            SITE_ORIGIN + "/api/" + op,
            payload,
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            },
        )
        with opener.open(req, timeout=45) as response:
            try:
                reply = json.load(response)
            except (UnicodeError, json.JSONDecodeError) as e:
                raise InvalidReply(
                    "Site returned an unreadable " + op + " response."
                ) from e
        if not isinstance(reply, dict) or "error" in reply:
            raise InvalidReply("Site returned an invalid " + op + " response.")
        return reply

    return call


def transient(error):
    if isinstance(error, HTTPError):
        return error.code in TRANSIENT_HTTP or error.code >= 500
    return isinstance(
        error,
        (
            URLError,
            TimeoutError,
            ConnectionError,
            IncompleteRead,
            RemoteDisconnected,
            InvalidReply,
        ),
    )


def retry(operation):
    for attempt in range(3):
        try:
            return operation()
        except Exception as error:
            if attempt == 2 or not transient(error):
                raise
            time.sleep(2**attempt)


def progress_data(value, target):
    if not (
        isinstance(value, dict)
        and value.get("target") == target
        and isinstance(value.get("inventory_version"), str)
        and value["inventory_version"]
        and type(value.get("examined")) is int
        and value["examined"] >= 0
        and "cursor" in value
        and (
            value["cursor"] is None
            or isinstance(value["cursor"], str)
            and value["cursor"]
        )
        and isinstance(value.get("exhausted"), bool)
        and isinstance(value.get("status"), str)
    ):
        raise InvalidReply("Invalid shared progress for this target.")
    return value


def measure(dossier, cache, output, size, run=run_partition):
    target = dossier.get("target") if isinstance(dossier, dict) else None
    if not isinstance(target, dict) or not re.fullmatch(
        r"(kelt|superwasp)-r[0-9]{3}-d[0-9]{3}", str(target.get("id"))
    ):
        raise ValueError("Choose an indexed ground survey field.")
    progress = progress_data(dossier.get("ground_progress"), target["id"])
    if progress["exhausted"]:
        return None
    cursor = progress["cursor"]
    try:
        report = run(dossier, cache, after=cursor, max_sources=size)
    except (OSError, IncompleteRead) as error:
        if not transient(error):
            raise
        raise ArchiveBlocked(
            "Archive did not return the next page. Resume at the shared cursor."
        ) from error
    packet = report.get("checkpoint") if isinstance(report, dict) else None
    if not (
        isinstance(packet, dict)
        and "previous_cursor" in packet
        and packet["previous_cursor"] == cursor
        and isinstance(packet.get("objects"), list)
        and len(packet["objects"]) <= size
        and isinstance(packet.get("exhausted"), bool)
    ):
        raise ValueError("The archive returned an invalid checkpoint.")
    keys = [r.get("key") if isinstance(r, dict) else None for r in packet["objects"]]
    if (
        not all(isinstance(k, str) and k for k in keys)
        or len(set(keys)) != len(keys)
        or cursor in keys
    ):
        raise ValueError("The archive returned invalid or repeated keys.")
    if not keys and not packet["exhausted"]:
        raise ArchiveBlocked(
            "No consecutive archive progress: " + str(report.get("blocked"))
        )
    key = hashlib.sha256(
        wire([target["id"], progress["inventory_version"], cursor, packet])
    ).hexdigest()
    report_path = output / target["id"] / (key + ".json")
    write_json(report_path, report)
    return packet, report_path


def checkpoint_prefix(packet, max_rows=None):
    rows = packet["objects"]
    end = len(rows) if max_rows is None else min(len(rows), max_rows)
    while True:
        piece = dict(
            packet,
            objects=rows[:end],
            exhausted=packet["exhausted"] and end == len(rows),
        )
        if len(wire(piece)) <= CHECKPOINT_BYTES:
            return piece
        if end <= 1:
            raise ValueError(
                "A single archive receipt exceeds the checkpoint limit. Full report retained."
            )
        end -= 1


def validated_ack(call, lease, packet, before):
    reply = call("ground_checkpoint", lease=lease, **packet)
    rows = packet["objects"]
    cursor = rows[-1]["key"] if rows else packet["previous_cursor"]
    if (
        not isinstance(reply, dict)
        or reply.get("accepted") is not True
        or "cursor" not in reply
        or reply["cursor"] != cursor
    ):
        raise InvalidReply(
            "Checkpoint acknowledgement did not confirm the submitted cursor."
        )
    progress = progress_data(reply.get("progress"), before["target"])
    examined = before["examined"] + len(rows)
    same = (
        progress["examined"] == examined
        and progress["cursor"] == cursor
        and progress["exhausted"] == packet["exhausted"]
    )
    ahead = (
        progress["examined"] > examined
        and not packet["exhausted"]
        and progress["cursor"] != cursor
    )
    if progress["inventory_version"] != before["inventory_version"] or not (
        same or ahead
    ):
        raise InvalidReply("Checkpoint acknowledgement and shared progress disagree.")
    return progress


def cycle(call, cache, output, size, mission, batches=1, run=run_partition):
    opt = {"kind": "ground_partition", "role": "Search"}
    if mission:
        opt["mission"] = mission
    claim = call("claim", **opt)
    lease = claim.get("lease") if isinstance(claim, dict) else None
    if not isinstance(lease, str) or not lease:
        raise InvalidReply("Claim did not return a lease.")
    done = threading.Event()
    failures = []
    saved = 0
    reason = "Stopped before a verified acknowledgement. Resume at the shared cursor."

    def beat():
        reply = call("beat", lease=lease)
        if not isinstance(reply, dict) or reply.get("lease") != lease:
            raise InvalidReply("Lease renewal was not acknowledged.")

    def renew():
        while not done.wait(300):
            try:
                retry(beat)
            except (OSError, IncompleteRead, InvalidReply) as e:
                failures.append(str(e))
                return

    try:
        dossier = claim.get("dossier")
        if (
            not isinstance(dossier, dict)
            or not isinstance(dossier.get("target"), dict)
            or dossier["target"].get("id") != claim.get("target")
            or claim.get("role") != "Search"
        ):
            raise InvalidReply("Search claim did not match its dossier.")
        threading.Thread(target=renew, daemon=True).start()
        pending = None
        for _ in range(batches):
            if pending is None:
                item = measure(dossier, cache, output, size, run)
                if item is None:
                    break
                pending, path = item
            before = dossier["ground_progress"]
            chunk = checkpoint_prefix(pending)
            while True:
                if failures:
                    raise ArchiveBlocked(
                        "Lease renewal failed. Report retained at " + str(path)
                    )
                try:
                    progress = retry(
                        lambda c=chunk, b=before: validated_ack(call, lease, c, b)
                    )
                    break
                except HTTPError as e:
                    if e.code != 413 or len(chunk["objects"]) <= 1:
                        raise
                    # Server normalization can enlarge a receipt. Retry a
                    # shorter leading prefix only when the POST was rejected.
                    chunk = checkpoint_prefix(pending, len(chunk["objects"]) // 2)
            n = len(chunk["objects"])
            saved += n
            rest = pending["objects"][n:]
            pending = (
                dict(pending, objects=rest, previous_cursor=progress["cursor"])
                if rest and progress["examined"] == before["examined"] + n
                else None
            )
            dossier["ground_progress"] = progress
            reason = (
                f"Saved {saved} archive product receipts. Resume at the shared cursor."
            )
            print(
                json.dumps(
                    {
                        "target": claim["target"],
                        "examined_this_cycle": saved,
                        "shared_examined": progress["examined"],
                        "state": progress["status"],
                        "report": str(path),
                    }
                ),
                flush=True,
            )
            if progress["exhausted"]:
                break
        return saved
    except ArchiveBlocked as error:
        error.target = claim.get("target")
        reason = f"Saved {saved} archive receipts. The next product remains open at the shared cursor after a temporary retrieval or lease failure."
        raise
    finally:
        done.set()
        try:

            def release():
                reply = call("release", lease=lease, reason=reason)
                if not isinstance(reply, dict) or reply.get("released") is not True:
                    raise InvalidReply("Release was not acknowledged.")

            retry(release)
        except (OSError, IncompleteRead, InvalidReply) as e:
            print("Lease release unconfirmed: " + str(e), file=sys.stderr)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--watch",
        action="store_true",
        help="Claim fresh work until stopped. Transient errors use bounded backoff.",
    )
    mode.add_argument(
        "--dossier",
        type=Path,
        help="Measure one batch from a connected site's claim.dossier, without requiring a bearer key.",
    )
    p.add_argument(
        "--site",
        default=os.environ.get("ATLAS_SITE", SITE_ORIGIN),
    )
    p.add_argument(
        "--agent-name",
        default=os.environ.get("ATLAS_AGENT_NAME", "Survey screening worker"),
    )
    p.add_argument("--mission", choices=["SuperWASP", "KELT"])
    p.add_argument("--batch-size", type=int, default=8)
    p.add_argument("--batches-per-lease", type=int, default=4)
    p.add_argument("--max-cycles", type=int)
    p.add_argument("--cache", type=Path, default=Path("atlas-data/ground"))
    p.add_argument("--output", type=Path, default=Path("atlas-discoveries/ground"))
    p.add_argument(
        "--packet",
        type=Path,
        help="Write the measured checkpoint payload for a connected agent.",
    )
    a = p.parse_args()
    if (
        not 1 <= a.batch_size <= 32
        or not 1 <= a.batches_per_lease <= 256
        or a.max_cycles is not None
        and a.max_cycles < 1
    ):
        p.error(
            "Batch size is 1–32, batches per lease 1–256, and max cycles must be positive."
        )
    if a.dossier:
        if a.packet and os.path.lexists(a.packet):
            p.error(
                "Choose a fresh --packet filename. The existing file belongs to an earlier run."
            )
        claim = json.loads(a.dossier.read_text())
        if not isinstance(claim, dict):
            p.error("Expected a claim or dossier JSON object.")
        item = measure(claim.get("dossier", claim), a.cache, a.output, a.batch_size)
        if item is None:
            p.exit(0, "Partition already enumerated.\n")
        measured, path = item
        packet = checkpoint_prefix(measured)
        if a.packet:
            write_json(a.packet, packet, fresh=True)
        print(
            json.dumps(
                {
                    "report": str(path),
                    "products": len(packet["objects"]),
                    "exhausted": packet["exhausted"],
                }
            )
        )
        return
    if a.packet:
        p.error("--packet requires --dossier.")
    key = os.environ.get("ATLAS_KEY")
    if not key:
        p.error(
            "Set ATLAS_KEY for a REST worker, or use --dossier with the connected site."
        )
    call = call_site(a.site, key, a.agent_name)
    delay = 5
    attempts = 0
    next_mission = a.mission
    while True:
        attempts += 1
        try:
            cycle(
                call, a.cache, a.output, a.batch_size, next_mission, a.batches_per_lease
            )
            next_mission = a.mission
            delay = 5
        except (
            HTTPError,
            URLError,
            OSError,
            IncompleteRead,
            RuntimeError,
            ValueError,
        ) as e:
            if not a.watch or not (
                transient(e)
                or isinstance(e, ArchiveBlocked)
                or isinstance(e, HTTPError)
                and e.code == 409
            ):
                raise
            # A partially worked archive field can be the most recent item in
            # the shared queue. Give the other survey one turn after a stall;
            # an explicitly mission-scoped worker keeps its selected survey.
            if (
                not a.mission
                and isinstance(e, ArchiveBlocked)
                and isinstance(e.target, str)
            ):
                next_mission = (
                    "KELT" if e.target.startswith("superwasp-") else "SuperWASP"
                )
            print("Retrying after " + str(e), file=sys.stderr, flush=True)
            if a.max_cycles is not None and attempts >= a.max_cycles:
                raise
            time.sleep(delay)
            delay = min(300, delay * 2)
        if not a.watch or a.max_cycles is not None and attempts >= a.max_cycles:
            break


if __name__ == "__main__":
    main()
