"""Prepare native desk-tool inputs from a measured full-history report."""

import argparse
import json
from pathlib import Path

import discover
import world_observations as world


def prepare(report):
    target, run = report["target_id"], report["run_id"]
    observation_batches = []

    def append(_site, _key, _action, packet):
        packet.pop("lease")
        observation_batches.append(packet)

    inventory = report.get("worldwide_inventory") or {}
    if inventory.get("enabled"):
        world.send_ledger(
            append,
            None,
            None,
            None,
            target,
            run,
            inventory.get("observations", []),
            inventory.get("query_reports", []),
        )
    return {
        "observations_batch": observation_batches,
        "coverage_batch": [
            {
                "target": target,
                "run_id": run,
                "batch_index": i,
                "search_family": "full_history_v2",
                "products": products,
            }
            for i, products in enumerate(discover.history_batches(report))
        ],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["prepare", "finalize"])
    p.add_argument("report", type=Path)
    p.add_argument(
        "--acknowledgments",
        type=Path,
        help="Ordered JSON array of coverage_batch replies",
    )
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    r = json.loads(a.report.read_text())
    if a.action == "finalize":
        if not a.acknowledgments:
            p.error("finalize requires --acknowledgments")
        result = {
            "report": discover.finalize_history(
                r, json.loads(a.acknowledgments.read_text())
            )
        }
    else:
        result = prepare(r)
    a.output.write_text(json.dumps(result, ensure_ascii=True, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
