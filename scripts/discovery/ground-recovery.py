"""Paired transit-recovery and null tests on fixed, original ground-survey observations.

Run inside the source checkout, with the scientific client dependencies installed:
python scripts/discovery/ground-recovery.py --cache .ground-cache --out public/research/calibration
"""

import argparse
import hashlib
import json
import math
import os
import platform
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import astropy
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SCIENCE = ROOT / "public/science"
sys.path.insert(0, str(SCIENCE))
import ground_hypotheses as detector
import ground_surveys as current

BASELINE = "3c0e490de650de548355c28406c078bca6f8c2de"
CASES = (
    "native",
    "night_randomized",
    "shallow",
    "deep",
    "daily_artifact",
    "cadence_positive",
)
MODULE = None


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def seed_for(text):
    return int(sha(text.encode())[:16], 16)


def baseline():
    global MODULE
    if MODULE is None:
        import importlib.util
        import tempfile

        # Isolate the previous implementation from the current import name.
        source = subprocess.check_output(
            ["git", "show", BASELINE + ":public/science/ground_surveys.py"], cwd=ROOT
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "baseline_ground_survey.py"
            path.write_bytes(source)
            spec = importlib.util.spec_from_file_location(
                "baseline_ground_survey", path
            )
            MODULE = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(MODULE)
    return MODULE


def add_box(series, survey, period, epoch, duration, depth):
    phase = (series[0] - epoch + period / 2) % period - period / 2
    in_event = abs(phase) < duration / 2
    if survey == "kelt":
        series[1, in_event] -= 2.5 * np.log10(1 - depth)
    else:
        series[1, in_event] *= 1 - depth
    return int(in_event.sum())


def scenario(raw, item, case):
    series = raw.copy()
    t, v = series[:2]
    rng = np.random.default_rng(seed_for(item["source"] + ":" + case))
    finite_t = t[np.isfinite(t)]
    start, end = float(min(finite_t)), float(max(finite_t))
    if case == "native":
        return series, None
    if case == "night_randomized":
        # Independently reflect each night's residuals about the global median.
        # Preserves actual timestamps, errors, intranight correlation structure,
        # and residual amplitudes. It is an imperfect empirical null.
        center = np.nanmedian(v)
        for day in np.unique(np.floor(finite_t)):
            ix = np.floor(t) == day
            if rng.random() < 0.5:
                v[ix] = 2 * center - v[ix]
        return series, None
    period = float(rng.uniform(2.1, 6.9))
    epoch = start + float(rng.random()) * period
    duration = 0.12
    depth = 0.004 if case == "shallow" else 0.018
    good = np.isfinite(series[:3]).all(axis=0) & (series[2] > 0)
    if item["survey"] == "superwasp":
        good &= (v > 0) & np.isin(series[3], [0, 32])
    else:
        good &= t >= (
            2454466.5
            if item["archive_row"]["kelt_field"].startswith("S")
            else 2453005.5
        )
    usable = np.unique(t[good])
    split = np.unique(np.floor(usable))[int(0.75 * len(np.unique(np.floor(usable))))]

    def counts(epoch):
        groups = []
        for ts in (usable[usable < split], usable[usable >= split]):
            groups.append(
                detector.event_tests(
                    ts, np.ones(len(ts)), np.ones(len(ts)), period, epoch, duration
                )["sampled_events"]
            )
        return groups

    if case == "cadence_positive":
        # Deliberately easy, separately reported control. Select the phase with
        # the strongest *sampling*, without examining flux or detector output.
        period, duration, depth = 2.437, 0.15, 0.06

        def coverage(e):
            a, b = counts(e)
            return (min(a / 3, b / 2), a + b)

        epoch = max(start + period * np.arange(24) / 24, key=coverage)
    expected_train, expected_test = counts(epoch)
    pp = add_box(series, item["survey"], period, epoch, duration, depth)
    if case == "daily_artifact":
        add_box(series, item["survey"], 1.0, start + rng.random(), 0.11, 0.045)
    return series, {
        "period_days": period,
        "epoch_archive_day": epoch,
        "duration_days": duration,
        "depth_fraction": depth,
        "covered_injected_points_before_quality_cuts": pp,
        "sampled_training_events_at_true_clock": expected_train,
        "sampled_holdout_events_at_true_clock": expected_test,
        "span_days": end - start,
    }


def timing_match(peak, truth):
    # Require agreement at beginning and end, and rule out a wraparound or harmonic
    # by bounding the cumulative drift over the entire time baseline as well.
    p, ref = peak["period_days"], truth["period_days"]
    duration, span = truth["duration_days"], truth["span_days"]
    drift = abs(p - ref) * max(1, span / ref)
    if drift > duration:
        return False
    middle = truth["epoch_archive_day"] + math.floor(span / (2 * ref)) * ref
    offset = (peak["epoch_archive_day"] - middle + p / 2) % p - p / 2
    return abs(offset) <= duration / 2


def run_case(job):
    item, case, cache, cache_key = job
    resumed = (
        cache
        / "recovery-runs"
        / sha((cache_key + item["sha256"] + item["fold"] + case).encode())
    )
    if resumed.is_file():
        return json.loads(resumed.read_text())
    url = item["data_url"]
    path = current.fetch(
        url, cache / "light-curves" / (sha(url.encode()) + ".tbl"), 12 * 1024**2
    )
    if sha(path.read_bytes()) != item["sha256"]:
        raise ValueError("Original bytes changed for " + url)
    raw = current.parse_product(path, item["survey"])[1]
    series, truth = scenario(raw, item, case)
    out = {
        "source": item["source"],
        "survey": item["survey"],
        "fold": item["fold"],
        "profile": item["profile"],
        "cohort": item["cohort"],
        "case": case,
        "injection": truth,
        "versions": {},
    }
    # Alternate execution order so CPU cache warming does not favor one algorithm.
    versions = [("released_v6", baseline()), ("current", current)]
    if seed_for(item["source"] + case) % 2:
        versions.reverse()
    for key, mod in versions:
        native = series.copy()
        start, cpu = time.monotonic(), time.process_time()
        r = mod.screen(item["survey"], item["archive_row"], native)
        runtime, cpu_time = time.monotonic() - start, time.process_time() - cpu
        if key == "released_v6":
            peaks = [r["best_peak"]] if r["status"] == "lead" else []
        else:
            peaks = [p for p in r.get("tested_peaks", []) if p["passes_locked_screen"]]
        fields = ("period_days", "epoch_archive_day", "duration_hours", "depth_ppm")
        nominations = (
            mod.merge_hypotheses(mod.followup_hypotheses(r)) if key == "current" else []
        )
        out["versions"][key] = {
            "status": r["status"],
            "usable_samples": r["samples"],
            "wall_seconds": round(runtime, 6),
            "cpu_seconds": round(cpu_time, 6),
            "passed_periodic": [{f: p[f] for f in fields} for p in peaks],
            "recovered": any(timing_match(p, truth) for p in peaks) if truth else None,
            "sparse_event_count": len(r.get("sparse_events", [])),
            "specialist_queue_classes": [
                h["kind"] for h in nominations if h["kind"] != "periodic"
            ],
        }
    resumed.parent.mkdir(parents=True, exist_ok=True)
    temp = resumed.with_suffix(".tmp." + str(os.getpid()))
    temp.write_text(json.dumps(out, allow_nan=False))
    temp.replace(resumed)
    return out


def interval(k, n):
    if not n:
        return None
    z = 1.959963984540054
    mid = (k / n + z * z / (2 * n)) / (1 + z * z / n)
    delta = (
        z * math.sqrt(k / n * (1 - k / n) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    )
    return [round(max(0, mid - delta), 4), round(min(1, mid + delta), 4)]


def summarize(rows):
    reports = {}
    for version in ("released_v6", "current"):

        def v(r, version=version):
            return r["versions"][version]

        trials = [r for r in rows if r["case"] in ("shallow", "deep", "daily_artifact")]
        null = [r for r in rows if r["case"] == "night_randomized"]
        native = [r for r in rows if r["case"] == "native"]
        cpu = sum(v(r)["cpu_seconds"] for r in rows if r["case"] != "cadence_positive")
        detections = sum(v(r)["recovered"] for r in trials)
        null_alarms = sum(bool(v(r)["passed_periodic"]) for r in null)
        per_case = {}
        for kind in CASES[2:]:
            subset = [r for r in rows if r["case"] == kind]
            k = sum(v(r)["recovered"] for r in subset)
            per_case[kind] = {
                "recovered": k,
                "trials": len(subset),
                "adequately_sampled_at_true_clock": sum(
                    r["injection"]["sampled_training_events_at_true_clock"] >= 3
                    and r["injection"]["sampled_holdout_events_at_true_clock"] >= 2
                    for r in subset
                ),
                "host_wilson_95": interval(k, len(subset)),
            }
        reports[version] = {
            "distinct_stars": len(native),
            "blind_injections": len(trials),
            "recovered": detections,
            "per_case": per_case,
            "randomized_controls": len(null),
            "randomized_periodic_alerts": null_alarms,
            "randomized_alert_fraction_wilson_95": interval(null_alarms, len(null)),
            "randomized_queued_sparse_alerts_by_class": {
                kind: sum(
                    r["versions"][version]["specialist_queue_classes"].count(kind)
                    for r in null
                )
                for kind in ("single_event", "event_pair")
            },
            "randomized_stars_with_window_alias_alerts": sum(
                "window_alias" in v(r)["specialist_queue_classes"] for r in null
            ),
            "unmodified_stars_with_window_alias_alerts": sum(
                "window_alias" in v(r)["specialist_queue_classes"] for r in native
            ),
            "randomized_stars_with_sparse_alerts": sum(
                any(
                    c in ("single_event", "event_pair")
                    for c in v(r)["specialist_queue_classes"]
                )
                for r in null
            ),
            "unmodified_queued_sparse_alerts_by_class": {
                kind: sum(
                    r["versions"][version]["specialist_queue_classes"].count(kind)
                    for r in native
                )
                for kind in ("single_event", "event_pair")
            },
            "unmodified_periodic_alerts": sum(
                bool(v(r)["passed_periodic"]) for r in native
            ),
            "unmodified_sparse_event_alerts": sum(
                bool(v(r)["sparse_event_count"]) for r in native
            ),
            "cpu_seconds": round(cpu, 3),
            "aggregate_job_wall_seconds": round(
                sum(
                    v(r)["wall_seconds"]
                    for r in rows
                    if r["case"] != "cadence_positive"
                ),
                3,
            ),
            "injections_recovered_per_cpu_hour_on_this_workload": round(
                3600 * detections / cpu, 2
            )
            if cpu
            else None,
        }
    return reports


def compare_priorities(rows):
    arms = []
    for profile in sorted({r["profile"] for r in rows}):
        cohort = [r for r in rows if r["profile"] == profile]
        arm = {"profile": profile}
        for fold in ("calibration", "evaluation"):
            snapshot = summarize([r for r in cohort if r["fold"] == fold])["current"]
            arm[fold] = {
                k: snapshot[k]
                for k in (
                    "distinct_stars",
                    "recovered",
                    "blind_injections",
                    "cpu_seconds",
                    "randomized_periodic_alerts",
                    "randomized_stars_with_sparse_alerts",
                    "injections_recovered_per_cpu_hour_on_this_workload",
                )
            }
        arms.append(arm)
    # Rank using *only* calibration-star outcomes; inspect the frozen ranking
    # against measurements of different sources in the evaluation fold.
    arms.sort(
        key=lambda r: (
            -(
                r["calibration"]["injections_recovered_per_cpu_hour_on_this_workload"]
                or 0
            ),
            r["profile"],
        )
    )
    return {
        "criterion": "Blind injected periods recovered on calibration stars per measured screening CPU hour (including controls except the special positive control). Ties are alphabetical. Evaluation uses disjoint stars.",
        "population_limit": "Pointing, magnitude, reduction and sampling differ between these arms. A superior arm can justify further sampling there, but a population discovery rate additionally requires representative assignments, new candidates and independent verification.",
        "profiles": arms,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    base = ROOT / "public/research/calibration"
    p.add_argument("--manifest", type=Path, default=base / "inputs.json")
    p.add_argument("--cache", required=True, type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--workers", type=int, choices=range(1, 9), default=1)
    a = p.parse_args()
    manifest = json.loads(a.manifest.read_text())
    a.out.mkdir(parents=True, exist_ok=True)
    replicas = manifest["sources"]
    if len({r["source"] for r in replicas}) != len(replicas):
        raise ValueError("Multiple products for a single source in this benchmark")
    hashes = {
        f: sha((SCIENCE / f).read_bytes())
        for f in ["ground_surveys.py", "ground_hypotheses.py"]
    }
    hashes["ground-recovery.py"] = sha(Path(__file__).read_bytes())
    runtime = {
        "python": platform.python_version(),
        "astropy": astropy.__version__,
        "numpy": np.__version__,
    }
    key = sha(json.dumps([hashes, runtime], sort_keys=True).encode())
    jobs = [(item, c, a.cache, key) for item in replicas for c in CASES]
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        rows = list(pool.map(run_case, jobs))
    report = {
        "schema": "ground-transit-recovery/v1",
        "baseline_git_commit": BASELINE,
        "client_hashes": hashes,
        "manifest": "inputs.json",
        "manifest_sha256": sha(a.manifest.read_bytes()),
        "runtime": runtime,
        "sample": manifest["selection"],
        "scope": "Conditional recovery on the supplied stars and deterministic injected boxes. CPU figures cover screening only, excluding input retrieval and follow-up. Synthetic signals and controls never enter the live discovery ledger.",
        "validation": "Split by archive source before measuring either detector. One independent injection per star within each scenario. Wilson intervals apply separately to each scenario and survey sample; shared fields and nonrandom survey selection limit interpretation.",
        "prospective_scope": "Only the reserved_bright cohort was untouched by detector development. Other stars are source-disjoint by fold, but aggregate performance was inspected and one calibration miss informed the final detector.",
        "success": "A passing periodic ephemeris within half the injected duration at the baseline midpoint and at most one duration of accumulated drift across the baseline. Integer harmonics do not count.",
        "controls": "Unmodified originals may contain real variability. Randomized-night residual-sign controls preserve cadences, noise amplitudes and some systematics and are one empirical null, not a population false-discovery rate.",
        "positive_control": "cadence_positive matches a 6%-deep, 0.15-day box at 2.437 days, with phase chosen by coverage alone for each native star. It is excluded from blind totals and CPU yield.",
        "cases": list(CASES),
        "cohorts": {
            c: summarize([r for r in rows if r["cohort"] == c])
            for c in sorted({r["cohort"] for r in rows})
        },
        "all": summarize(rows),
        "folds": {
            f: summarize([r for r in rows if r["fold"] == f])
            for f in ("calibration", "evaluation")
        },
        "evaluation_by_profile": {
            p: summarize(
                [r for r in rows if r["fold"] == "evaluation" and r["profile"] == p]
            )
            for p in sorted({r["profile"] for r in rows})
        },
        "measured_priority_comparison": compare_priorities(rows),
        "ranking_decision": "The KELT sample covers two native fields and the SuperWASP sample uses selected sky cells and point-count bands. Neither sample estimates independent unreported planets per compute hour. Preserve the metadata ranking with periodic exploration of other ranks; attach these measurements for explicit queue-policy comparisons.",
        "trials": "paired-trials.json",
        "observing_window_ranking": "opportunities.json",
    }
    for name, obj in (("summary.json", report), ("paired-trials.json", rows)):
        (a.out / name).write_text(
            json.dumps(obj, allow_nan=False, indent=2, sort_keys=True) + "\n"
        )
    print(json.dumps(report["all"], indent=2))


if __name__ == "__main__":
    main()
