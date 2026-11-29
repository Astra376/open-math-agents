"""Estimate observing-window support for repeat-transit searches from a native file.

Run python science/ground_opportunity.py --survey superwasp --file original.tbl
or pass the benchmark's --manifest inputs.json and --cache /path/to/ground-cache.
"""

import argparse
import hashlib
import json
from pathlib import Path

import ground_surveys
import numpy as np

PERIODS = (1.61, 2.437, 3.21, 4.39, 6.27, 9.43, 13.71, 21.37)
PHASES = 12
DURATION = 0.12
REFERENCE_DEPTH = 0.01


def event_count(t, period, epoch):
    # Same on-event and local comparison sample requirements as ground_hypotheses.
    if not len(t):
        return 0
    cycle = np.rint((t - epoch) / period).astype(np.int64)
    distance = abs(t - (epoch + period * cycle))
    # Archive clock outliers can place nearby rows many years apart. Allocate
    # one bin per observed cycle, including for unusually long baselines.
    _, labels = np.unique(cycle, return_inverse=True)
    event = distance <= DURATION / 2
    n_in = np.bincount(labels[event], minlength=int(labels.max()) + 1)
    n_off = np.bincount(
        labels[(distance >= DURATION) & (distance <= min(4 * DURATION, 0.45 * period))],
        minlength=len(n_in),
    )
    return int(np.count_nonzero((n_in >= 2) & (n_off >= 3)))


def opportunity(data, survey, field=None):
    t, v, e = data[:3]
    good = np.isfinite(data[:3]).all(axis=0) & (e > 0)
    if survey == "superwasp":
        good &= (v > 0) & np.isin(data[3], [0, 32])
    else:
        if not isinstance(field, str) or field[:1] not in ("S", "N"):
            raise ValueError("Supply the original KELT field, e.g. N02")
        good &= t >= (2454466.5 if field.startswith("S") else 2453005.5)
    times, first = np.unique(t[good], return_index=True)
    measurements = v[good][first]
    nights = np.unique(np.floor(times))
    if not len(nights):
        return {
            "samples": 0,
            "observing_dates": 0,
            "opportunity_fraction": 0,
            "one_percent_depth_support_fraction": 0,
            "support_by_period": [],
        }
    cutoff = nights[int(0.75 * len(nights))]
    training = times < cutoff
    x = measurements[training]
    if len(x):
        flux = (
            10 ** (-0.4 * (x - np.median(x))) if survey == "kelt" else x / np.median(x)
        )
        scatter = float(1.4826 * np.median(abs(flux - np.median(flux))))
        errors = e[good][first][training]
        relative_errors = (
            errors * (np.log(10) / 2.5) * flux
            if survey == "kelt"
            else errors / np.median(x)
        )
        event_noise = max(1e-7, scatter, float(np.median(relative_errors)))
    else:
        scatter = None
        event_noise = float("inf")
    result = []
    for p in PERIODS:
        adequate = supported = 0
        for phase in range(PHASES):
            epoch = times[0] + (phase + 0.5) * p / PHASES
            n_train = event_count(times[training], p, epoch)
            n_test = event_count(times[~training], p, epoch)
            if n_train >= 3 and n_test >= 2:
                adequate += 1
                if (
                    REFERENCE_DEPTH * np.sqrt(n_train) / event_noise >= 3
                    and REFERENCE_DEPTH * np.sqrt(n_test) / event_noise >= 2
                ):
                    supported += 1
        result.append(
            {
                "period_days": p,
                "adequate_phases": adequate,
                "one_percent_depth_phases": supported,
                "tested_phases": PHASES,
            }
        )
    return {
        "samples": len(times),
        "observing_dates": len(nights),
        "training_scatter_relative": scatter,
        "opportunity_fraction": sum(x["adequate_phases"] for x in result)
        / (len(PERIODS) * PHASES),
        "one_percent_depth_support_fraction": sum(
            x["one_percent_depth_phases"] for x in result
        )
        / (len(PERIODS) * PHASES),
        "support_by_period": result,
        "duration_hours": 24 * DURATION,
    }


def manifest_rows(items, cache):
    for item in items:
        url = item["data_url"]
        path = ground_surveys.fetch(
            url,
            cache
            / "light-curves"
            / (hashlib.sha256(url.encode()).hexdigest() + ".tbl"),
            12 * 1024**2,
        )
        if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError("Original bytes changed for " + url)
        native = ground_surveys.parse_product(path, item["survey"])[1]
        result = opportunity(
            native, item["survey"], item["archive_row"].get("kelt_field")
        )
        yield {"source": item["source"], "sha256": item["sha256"], **result}


def main():
    a = argparse.ArgumentParser(description=__doc__)
    inputs = a.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--manifest", type=Path)
    inputs.add_argument("--file", type=Path)
    a.add_argument("--survey", choices=("kelt", "superwasp"))
    a.add_argument("--field", help="Native KELT field for a single KELT file")
    a.add_argument("--cache", type=Path, default=Path(".ground-cache"))
    a.add_argument("--output", type=Path)
    opt = a.parse_args()
    if opt.manifest:
        records = list(
            manifest_rows(json.loads(opt.manifest.read_text())["sources"], opt.cache)
        )
    elif opt.survey:
        records = [
            opportunity(
                ground_surveys.parse_product(opt.file, opt.survey)[1],
                opt.survey,
                opt.field,
            )
        ]
    else:
        a.error("--survey is required for a single file")
    records.sort(
        key=lambda x: (
            -x["one_percent_depth_support_fraction"],
            -x["opportunity_fraction"],
            x.get("training_scatter_relative")
            if x.get("training_scatter_relative") is not None
            else float("inf"),
        )
    )
    packet = {
        "method": "Test 96 fixed clocks across eight trial periods at 2.88 hours duration for at least three measurable training events and two chronologically held-out events. First rank by the fraction of clocks for which a one-percent dip would reach approximate event scores 3 and 2 in the two windows, assuming one independent depth per transit and noise equal to the larger of training scatter and median formal error. Use time-only coverage and scatter to break ties. This proxy omits red-noise structure, aliases and dilution. Based on native exposure timestamps and flags. No transit signal is injected or detected by this operation.",
        "use": "Choose previously downloaded products for a periodic search. Poor local coverage can make another instrument or a sparse-event search more useful. This estimate cannot give an occurrence rate or detection probability for planets.",
        "products": records,
    }
    out = json.dumps(packet, indent=2, allow_nan=False) + "\n"
    if opt.output:
        opt.output.write_text(out)
    else:
        print(out, end="")


if __name__ == "__main__":
    main()
