"""Inspect candidate transit windows in SHA-verified public light curves."""

import argparse
import json
import math
from pathlib import Path

import history_products
import numpy as np
import search


def measure(series, epoch, hours):
    time, flux, _, quality = series
    rel = 24 * (np.asarray(time) - epoch)
    flux = np.asarray(flux)
    good = np.isfinite(rel) & np.isfinite(flux)
    if quality is not None:
        good &= np.asarray(quality) == 0
    inside = good & (abs(rel) <= hours / 2)
    outside = good & (abs(rel) >= hours) & (abs(rel) <= 4 * hours)
    before = int((outside & (rel < 0)).sum())
    after = int(outside.sum()) - before
    result = {
        "inside": int(inside.sum()),
        "comparison_before": before,
        "comparison_after": after,
        "flagged_in_window": int(((abs(rel) <= hours / 2) & ~good).sum()),
        "baseline": "two-sided"
        if before and after
        else "one-sided"
        if before or after
        else "unavailable",
    }
    if inside.sum() and outside.sum() >= 3 and np.median(flux[outside]) > 0:
        delta = flux - np.polyval(np.polyfit(rel[outside], flux[outside], 1), rel)
        shift = float(np.median(delta[inside]))
        scatter = float(
            1.4826 * np.median(abs(delta[outside] - np.median(delta[outside])))
        )
        result.update(
            dimming_ppm=-1e6 * shift / float(np.median(flux[outside])),
            offset_in_outside_scatter=shift / scatter if scatter else None,
        )
    return result


def inspect_windows(report, target, cache, epochs, duration, inventories):
    by_url = {product["url"]: product for product in inventories}
    rows = []
    for product in report["products"]:
        lo, hi = product.get("start_bjd_tdb"), product.get("end_bjd_tdb")
        if not isinstance(lo, (float, int)) or not isinstance(hi, (float, int)):
            continue
        near = [t for t in epochs if lo - duration / 48 <= t <= hi + duration / 48]
        if not near:
            continue
        evidence = {
            "url": product["url"],
            "sha256": product["sha256"],
            "pipeline": product.get("pipeline"),
            "segment": product.get("segment"),
            "flux_column": product.get("flux_column"),
        }
        paths = [
            p
            for p in cache.iterdir()
            if p.is_file() and p.name.endswith("-" + product["filename"])
        ]
        try:
            path = next(
                (p for p in paths if search.file_hash(p) == product["sha256"]), None
            )
            if not path:
                raise ValueError("No matching SHA-256 in cache")
            item = {
                **product,
                "reader_hint": product.get("pipeline"),
                **by_url.get(product["url"], {}),
            }
            series, header = history_products.load_series(path, item, target)
            if header.get("header_target") != product.get("header_target"):
                raise ValueError("Target identity differs from original receipt")
            for epoch in near:
                rows.append(
                    {
                        **evidence,
                        "epoch_bjd_tdb": epoch,
                        **measure(series, epoch, duration),
                    }
                )
        except (ValueError, OSError, KeyError) as exc:
            rows.append({**evidence, "epochs_bjd_tdb": near, "error": str(exc)})
    return {
        "target": report["target_id"],
        "search_run": report["run_id"],
        "duration_hours": duration,
        "method": "Box depth relative to a linear local fit using valid samples one to four durations on either side. One-sided fits extrapolate. Overlapping reductions share photons. Scatter ratios are descriptive.",
        "windows": rows,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("report", "dossier", "cache", "output"):
        p.add_argument("--" + name, required=True, type=Path)
    p.add_argument(
        "--inventory",
        type=Path,
        help="Optional product array or live inventory with a products field",
    )
    p.add_argument("--epochs", type=float, nargs="+", required=True, help="BJD TDB")
    p.add_argument("--duration-hours", type=float, required=True)
    a = p.parse_args()
    if (
        not math.isfinite(a.duration_hours)
        or a.duration_hours <= 0
        or not all(map(math.isfinite, a.epochs))
    ):
        p.error("Supply finite epochs and a positive finite duration")
    inv = json.loads(a.inventory.read_text()) if a.inventory else []
    dossier = json.loads(a.dossier.read_text())
    data = inspect_windows(
        json.loads(a.report.read_text()),
        dossier.get("dossier", dossier)["target"],
        a.cache,
        a.epochs,
        a.duration_hours,
        inv["products"] if isinstance(inv, dict) else inv,
    )
    a.output.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
