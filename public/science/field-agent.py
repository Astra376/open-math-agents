#!/usr/bin/env python3
"""Claim and screen one blind TESS field, retaining its sources' individual sky positions."""

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import math
import os
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from urllib import parse, request
from uuid import uuid4

from discover import desk, saved


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fingerprint(o):
    return hashlib.sha256(
        json.dumps(o, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def again(call, *, repeat_uncertain=True):
    """Retry limited read/idempotent operations or a server's explicit 429 rejection."""
    for attempt in range(3):
        try:
            return call()
        except (RuntimeError, OSError) as exc:
            cause = exc.__cause__ or exc
            code = getattr(cause, "code", None)
            transient = code in (408, 429, 500, 502, 503, 504) or (
                isinstance(cause, OSError) and code is None
            )
            if attempt == 2 or not transient or (not repeat_uncertain and code != 429):
                raise
            delay = 2**attempt * 2
            if code == 429:
                header = getattr(cause, "headers", {}).get("Retry-After", "")
                delay = (
                    max(delay, min(int(header), 60)) if str(header).isdigit() else 60
                )
            time.sleep(delay)


def field_geometry(dossier, worker, index):
    tile = dossier["target"]
    field_id = tile["id"]
    if tile.get("kind") != "blind_field":
        raise ValueError("The dossier must describe a blind_field assignment.")
    definition = worker.field_definition(index, field_id)
    det, wcs, (left, bottom, core), url = definition
    reference_ra, reference_dec = wcs.all_pix2world(
        [[left + core / 2, bottom + core / 2]], 1
    )[0]
    ra, dec = float(tile["ra"]), float(tile["dec"])
    if (
        not (math.isfinite(ra) and math.isfinite(dec))
        or math.hypot(
            (((ra - reference_ra + 180) % 360) - 180) * math.cos(math.radians(dec)),
            dec - reference_dec,
        )
        > 1e-5
    ):
        raise ValueError(
            "Dossier pointing differs from the field ID in the reference WCS release."
        )
    if any(int(tile[k]) != det[k] for k in ("sector", "camera", "ccd")):
        raise ValueError("Dossier detector and field ID differ.")
    return field_id, url


def acquire(url, dest, max_bytes):
    if dest.is_file():
        if dest.stat().st_size > max_bytes:
            raise ValueError("Cached cube exceeds configured byte limit.")
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + "." + uuid4().hex + ".partial")

    def fetch():
        with request.urlopen(url, timeout=240) as response, tmp.open("wb") as stream:
            p = parse.urlsplit(response.geturl())
            if p.scheme != "https" or (
                p.hostname
                not in (
                    "mast.stsci.edu",
                    "archive.stsci.edu",
                    "stpubdata.s3.amazonaws.com",
                )
                and not str(p.hostname).endswith(".s3.amazonaws.com")
            ):
                raise ValueError("Unexpected archive redirect destination.")
            n = 0
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                n += len(chunk)
                if n > max_bytes:
                    raise ValueError(
                        "Cube exceeds --max-mib. Increase the byte budget for this field."
                    )
                stream.write(chunk)
        if not zipfile.is_zipfile(tmp):
            with tmp.open("rb") as stream:
                if stream.read(8) != b"SIMPLE  ":
                    raise ValueError("MAST did not return a cutout FITS or ZIP.")
        os.replace(tmp, dest)

    try:
        again(fetch)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def validate_container(path, budget):
    if not path.is_file() or path.stat().st_size > budget:
        raise ValueError("Cutout absent or larger than --max-mib.")
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            files = [f for f in z.infolist() if f.filename.endswith(".fits")]
            if (
                not files
                or sum(f.file_size for f in files) > budget * 3
                or len(files) > 16
            ):
                raise ValueError(
                    "No FITS member or expanded cutouts exceed decoding budget."
                )


def run_worker(argv, minutes):
    result = subprocess.run(
        [sys.executable, *map(str, argv)],
        text=True,
        capture_output=True,
        timeout=minutes * 60,
    )
    if result.returncode:
        raise ValueError(
            (result.stderr or result.stdout or "Worker failed.")
            .strip()
            .splitlines()[-1][:700]
        )


def reduce(product):
    measurements = []
    for row in product["sources"]:
        fit = row["search"]
        di = fit["difference_image"]
        measurements.append(
            {
                "source": row["peak_id"],
                "ra_deg": row["ra_deg"],
                "dec_deg": row["dec_deg"],
                "period_days": fit["period_days"],
                "epoch_bjd_tdb": fit["epoch_bjd_tdb"],
                "duration_hours": fit["duration_hours"],
                "depth_ppm": fit["depth_ppm"],
                "model_snr": fit["model_snr"],
                "sampled_events": fit["diagnostics"]["events_with_at_least_3_cadences"],
                "difference_offset_px": di.get("difference_centroid_offset_pixels"),
                "difference_peak_mad": di.get("peak_over_border_mad"),
            }
        )
    return measurements


def holdout(workers, result, args, directory):
    if not args.holdout_peak:
        return None
    model = next(
        (
            r
            for p in result["products"]
            for r in p["sources"]
            if r["peak_id"] == args.holdout_peak
        ),
        None,
    )
    if not model:
        raise ValueError("Requested peak is absent from the screened core.")
    argv = [
        workers / "check-field-peak.py",
        "--report",
        directory / "field.json",
        "--peak",
        args.holdout_peak,
        "--sectors",
        *args.holdout_sectors,
        "--output",
        directory / "holdout.json",
    ]
    if args.holdout_inputs:
        argv += ["--inputs", *args.holdout_inputs]
    run_worker(argv, args.max_minutes)
    h = json.loads((directory / "holdout.json").read_text())
    sectors = []
    for row in h["holdouts"]:
        check = next((v for v in row.get("phase_checks", []) if v["phase"] == 0), {})
        sectors.append(
            {
                "sector": row["sector"],
                "source_url": row["data_url"],
                "fits_sha256": row["fits_sha256"],
                "status": row["status"],
                "position_offset_px": row.get("spatial_offset_pixels"),
                "sampled_events": check.get("events", 0),
                "locked_depth_ppm": check.get("median_depth_ppm"),
            }
        )
    return {
        "source": h["peak_id"],
        "ra_deg": h["ra_deg"],
        "dec_deg": h["dec_deg"],
        "sectors": sectors,
        "report_sha256": digest(directory / "holdout.json"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--site",
        default=os.getenv(
            "ATLAS_SITE", "https://open-exoplanet-agents.astra376.chatgpt.site"
        ),
    )
    parser.add_argument("--target", help="Optional specific field ID.")
    parser.add_argument(
        "--dossier", type=Path, help="JSON field dossier; no desk reads or writes."
    )
    parser.add_argument(
        "--fits",
        type=Path,
        help="Exact local observation for replay, requires --dossier.",
    )
    parser.add_argument(
        "--index", type=Path, default=Path(__file__).with_name("field-index.json")
    )
    parser.add_argument(
        "--worker-dir", type=Path, default=Path(__file__).resolve().parent
    )
    parser.add_argument("--cache", type=Path, default=Path("atlas-field-cache"))
    parser.add_argument("--output", type=Path, default=Path("atlas-fields"))
    parser.add_argument(
        "--max-mib", type=int, default=512, help="Transfer budget per archive cube."
    )
    parser.add_argument(
        "--max-minutes", type=float, default=30, help="Per science-worker wall time."
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Maximum measurable core sources; any omitted source leaves incomplete coverage.",
    )
    parser.add_argument("--holdout-peak", help="Exact in-field source peak ID to test.")
    parser.add_argument("--holdout-sectors", nargs="+", type=int)
    parser.add_argument(
        "--holdout-inputs",
        nargs="+",
        type=Path,
        help="Exact original 14-pixel cutouts for local holdout replay.",
    )
    args = parser.parse_args()
    if (
        args.fits
        and not args.dossier
        or args.dossier
        and args.target
        or args.holdout_inputs
        and not args.dossier
    ):
        parser.error(
            "Local FITS inputs require --dossier; choose --dossier or --target."
        )
    if bool(args.holdout_peak) != bool(args.holdout_sectors) or (
        args.holdout_inputs
        and len(args.holdout_inputs) != len(args.holdout_sectors or [])
    ):
        parser.error(
            "Specify a peak and its held-out sector(s) together; local inputs must match the sectors."
        )
    if (
        not 1 <= args.max_mib <= 4096
        or not 0.01 <= args.max_minutes <= 360
        or (args.limit is not None and args.limit <= 0)
    ):
        parser.error("Choose positive bounded transfer, runtime, and source limits.")
    workers = args.worker_dir
    workerfile = workers / "field-search.py"
    sys.path.insert(0, str(workers))
    spec = importlib.util.spec_from_file_location("atlas_field_worker", workerfile)
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    key = os.getenv("ATLAS_KEY")
    lease = None
    stop = threading.Event()
    beat = None

    def api(action, data, repeat=True):
        return again(
            lambda: desk(args.site, key, action, data), repeat_uncertain=repeat
        )

    if args.dossier:
        d = json.loads(args.dossier.read_text())
        d = d.get("dossier", d)
        d = d if "target" in d else {"target": d}
    else:
        if not key:
            parser.error("Set ATLAS_KEY to the key issued by the research desk.")
        data = {"role": "Search", "kind": "blind_field"}
        if args.target:
            data["target"] = args.target
        claim = api("claim", data, repeat=bool(args.target))
        lease = claim["lease"]
        d = claim["dossier"]
        print("Claimed", d["target"]["id"], flush=True)

        def heartbeat():
            while not stop.wait(300):
                try:
                    api("beat", {"lease": lease})
                except (OSError, ValueError, RuntimeError) as exc:
                    print(f"Lease heartbeat: {exc}", file=sys.stderr)

        beat = threading.Thread(target=heartbeat, daemon=True)
        beat.start()
    reason = "Interrupted before field screening completed."
    try:
        fid, url = field_geometry(d, worker, args.index)
        root = args.output / (fid + "-" + uuid4().hex[:10])
        root.mkdir(parents=True, exist_ok=True)
        release = d["target"].get("release")
        profile = {
            "index_sha256": digest(args.index),
            "worker_sha256": digest(workerfile),
            "search_sha256": digest(workers / "search.py"),
            "source_limit": args.limit,
            "astropy": importlib.metadata.version("astropy"),
            "numpy": importlib.metadata.version("numpy"),
            "scipy": importlib.metadata.version("scipy"),
        }
        cov = {
            "schema": "transit-atlas/field-coverage/1",
            "target_id": fid,
            "release": release,
            "profile_id": fingerprint(profile),
            "settings": profile,
            "method": "TESScut WCS core, local spatial peaks, per-source aperture photometry, BLS and difference-image offsets.",
            "outcome": "insufficient",
            "products": [],
            "remaining_products": 1,
            "eligible_products": 1,
            "complete_for_profile": False,
            "field_center_role": "pointing only",
            "position_frame": "ICRS degrees",
            "sources": [],
        }
        try:
            cube = args.fits or acquire(
                url,
                args.cache / (fid + "-" + fingerprint(url)[:10] + ".zip"),
                args.max_mib * 2**20,
            )
            validate_container(cube, args.max_mib * 2**20)
            argv = [
                workerfile,
                "--index",
                args.index,
                "--field-id",
                fid,
                "--fits",
                cube,
                "--output",
                root / "field.json",
            ]
            if args.limit:
                argv += ["--limit", args.limit]
            run_worker(argv, args.max_minutes)
            raw = json.loads((root / "field.json").read_text())
            container = digest(cube)
            screened = skipped = omitted = 0
            for p in raw["products"]:
                screened += p["sources_screened"]
                skipped += len(p["sources_skipped"])
                omitted += p["sources_omitted_by_limit"]
                cov["sources"] += reduce(p)
                cov["products"].append(
                    {
                        "filename": p["filename"],
                        "sector": p["sector"],
                        "camera": p["camera"],
                        "ccd": p["ccd"],
                        "data_url": url,
                        "sha256": container,
                        "sha256_kind": "exact input container",
                        "fits_sha256": p["fits_sha256"],
                        "scientific_arrays_sha256": p["scientific_arrays_sha256"],
                        "sources_screened": p["sources_screened"],
                        "good_cadences": p["cadences_quality_zero"],
                    }
                )
            complete = omitted == 0 and (screened > 0 or skipped == 0)
            cov.update(
                outcome="field_screened" if complete else "insufficient",
                complete_for_profile=complete,
                remaining_products=0 if complete else 1,
                sources_screened=screened,
                sources_skipped=skipped,
                sources_omitted=omitted,
                coverage_scope="This cutout, core cell, spatial contrast threshold and measured apertures only. Each period is an unvetted per-source peak.",
                parameters=raw["parameters"],
                min_period_days=raw["parameters"]["min_period"],
                max_period_days=raw["parameters"]["max_period"],
                report_sha256=digest(root / "field.json"),
                summary=f"{fid}: screened {screened} core light curves, skipped {skipped} extractions, omitted {omitted} by source limit. Each period requires independent timing and host localization.",
            )
            if args.holdout_peak:
                try:
                    cov["holdout"] = holdout(workers, raw, args, root)
                except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                    cov["holdout_error"] = str(exc)[:500]
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            cov["summary"] = (
                f"{fid}: incomplete observation or screening. {str(exc)[:500]}"
            )
        # Fully detailed results remain in field.json. Bound the JSON sent to the desk.
        cov["sources"].sort(key=lambda r: -(r["model_snr"] or 0))
        cov["source_rows_returned"] = len(cov["sources"])
        while (
            len(json.dumps(cov, separators=(",", ":")).encode()) > 80000
            and cov["sources"]
        ):
            cov["sources"].pop()
            cov["source_rows_returned"] = len(cov["sources"])
        cov["sources_truncated"] = cov["source_rows_returned"] < cov.get(
            "sources_screened", 0
        )
        saved(root / "coverage.json", cov)
        reason = cov["summary"]
        print(reason + "\n" + str(root / "coverage.json"), flush=True)
        if lease:
            receipt = api("coverage", {"lease": lease, "report": cov})
            note = cov["summary"]
            for r in cov["sources"][:3]:
                note += f" {r['source']} at ({r['ra_deg']:.6f}, {r['dec_deg']:.6f}): {r['period_days']:.6f} d."
            follow = cov.get("holdout")
            if follow:
                note += (
                    " Frozen "
                    + follow["source"]
                    + " follow-up: "
                    + ", ".join(
                        f"S{r['sector']} {r['locked_depth_ppm']:.0f} ppm"
                        if r["locked_depth_ppm"] is not None
                        else f"S{r['sector']} unmeasured"
                        for r in follow["sectors"]
                    )
                    + "."
                )
            note += " Coverage " + str(receipt.get("id", "")) + "."
            # Appending a note has no idempotency key. An ambiguous failure is
            # surfaced rather than accidentally posting the same note twice.
            api("note", {"lease": lease, "text": note[:3600]}, repeat=False)
            saved(root / "desk-receipt.json", {"coverage": receipt, "note_saved": True})
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        reason = "Field work interrupted: " + str(exc)[:500]
        raise
    finally:
        stop.set()
        if beat:
            beat.join(timeout=1)
        if lease:
            try:
                api("release", {"lease": lease, "reason": reason[:1500]})
            except (OSError, ValueError, RuntimeError) as exc:
                print(f"Release not verified: {exc}", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, RuntimeError, OSError) as exc:
        print(f"Field client: {exc}", file=sys.stderr)
        sys.exit(1)
