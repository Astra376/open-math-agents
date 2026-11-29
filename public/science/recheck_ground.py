"""Remeasure an immutable SuperWASP or KELT checkpoint under the v2 profile.

ATLAS_KEY=… python science/recheck_ground.py --cache survey-cache --output rechecks
Use --target PARTITION [--sequence N] to choose a particular pending page.
"""

import argparse
import json
import os
import threading
from pathlib import Path

from discover import desk
from ground_surveys import run_partition


def recheck(call, cache, output, target=None, sequence=None):
    query = {"status": "pending", "available": True, "limit": 16}
    if target:
        query["target"] = target
    if sequence is not None:
        if not target:
            raise ValueError("Choose a partition with --sequence.")
        query["sequence"] = sequence
    pages = call("ground_rechecks", query)["items"]
    if not pages:
        return {"status": "no_available_pending_rechecks"}
    for page in pages:
        try:
            claim = call("claim", {"target": page["target"], "role": "Search"})
        except RuntimeError as exc:
            if "No matching role is available" in str(exc):
                continue
            raise
        if claim["role"] != "Search":
            continue
        lease = claim["lease"]
        stop = threading.Event()

        def renew(stop=stop, lease=lease):
            while not stop.wait(300):
                try:
                    call("beat", {"lease": lease})
                except (OSError, RuntimeError):
                    return

        heartbeat = threading.Thread(target=renew, daemon=True)
        heartbeat.start()
        handoff = "Earlier immutable checkpoint remains available for reanalysis."
        try:
            # A fresh wrapper ignores the normal forward cursor from the dossier.
            result = run_partition(
                {"target": claim["dossier"]["target"]},
                cache,
                after=page["previous_cursor"],
                max_sources=page["expected_products"],
            )
            output.mkdir(parents=True, exist_ok=True)
            path = output / (
                page["target"] + "-" + str(page["sequence"]) + "-ground-v2.json"
            )
            path.write_text(json.dumps(result, allow_nan=False, indent=2) + "\n")
            if result.get("blocked"):
                raise RuntimeError(
                    "Archive remeasurement incomplete. The saved report records the blocked product."
                )
            receipt = call(
                "ground_recheck",
                {
                    "lease": lease,
                    "sequence": page["sequence"],
                    "objects": result["checkpoint"]["objects"],
                },
            )
            handoff = "Ground v2 reanalysis complete. Inspect the source-associated anomaly queue."
            return {**receipt, "report": str(path)}
        finally:
            stop.set()
            heartbeat.join(timeout=1)
            call("release", {"lease": lease, "reason": handoff})
    return {"status": "eligible_pages_claimed"}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--target")
    p.add_argument("--sequence", type=int)
    p.add_argument("--cache", type=Path, default=Path("atlas-data"))
    p.add_argument("--output", type=Path, default=Path("atlas-discoveries"))
    p.add_argument(
        "--site",
        default=os.environ.get(
            "ATLAS_SITE", "https://open-exoplanet-agents.astra376.chatgpt.site"
        ),
    )
    a = p.parse_args()
    key = os.environ.get("ATLAS_KEY")
    if not key:
        p.error("Set ATLAS_KEY to write a checked scientific receipt.")
    print(
        json.dumps(
            recheck(
                lambda action, body: desk(a.site, key, action, body),
                a.cache,
                a.output,
                a.target,
                a.sequence,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
