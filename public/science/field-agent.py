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
import tempfile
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
        timeout=minutes * 60 if minutes is not None else None,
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
        fit = row["search"] or {}
        di = fit.get("difference_image",{})
        measurements.append(
            {
                "source": row["peak_id"],
                "ra_deg": row["ra_deg"],
                "dec_deg": row["dec_deg"],
                "period_days": fit.get("period_days"),
                "epoch_bjd_tdb": fit.get("epoch_bjd_tdb"),
                "duration_hours": fit.get("duration_hours"),
                "depth_ppm": fit.get("depth_ppm"),
                "model_snr": fit.get("model_snr"),
                "strongest_isolated_event": next(iter(row.get("isolated_dips",[])),None),
                "sampled_events": fit.get("diagnostics",{}).get("events_with_at_least_3_cadences",0),
                "difference_offset_px": di.get("difference_centroid_offset_pixels"),
                "difference_peak_mad": di.get("peak_over_border_mad"),
            }
        )
    return measurements


def followup_sources(result, requested):
    rows=[r for p in result['products'] for r in p['sources']]
    if requested:
        selected=[r for r in rows if r['peak_id']==requested]
        if not selected:raise ValueError('Requested peak is absent from the screened field')
        return selected
    def promising(row):
        fit=row['search'] or {}
        periodic=(fit.get('model_snr') or 0)>=7 and fit.get('diagnostics',{}).get('events_with_at_least_3_cadences',0)>=2
        isolated=any(e['white_noise_snr']>=8 for e in row.get('isolated_dips',[]))
        return periodic or isolated
    return [r for r in rows if promising(r)]


def histories(workers, result, args, directory):
    eligible=followup_sources(result,None)
    selected=followup_sources(result,args.holdout_peak) if args.holdout_peak else eligible
    reports=[]
    attempted=selected if args.max_history_sources is None else selected[:args.max_history_sources]
    for src in attempted:
        peak=src['peak_id']; output=directory/('holdout.json' if args.holdout_peak else 'history-'+peak+'.json')
        argv=[workers/'check-field-peak.py','--report',directory/'field.json','--peak',peak,
              '--output',output,'--cache',args.cache/'history','--max-mib',args.max_mib]
        if args.no_cache:argv+=['--no-cache']
        if args.holdout_sectors:argv+=['--sectors',*args.holdout_sectors]
        if args.holdout_inputs:argv+=['--inputs',*args.holdout_inputs]
        if args.history_inventory:argv+=['--inventory',args.history_inventory]
        issue=None
        try:run_worker(argv,args.history_max_minutes)
        except (ValueError,OSError,subprocess.TimeoutExpired) as exc:issue=str(exc)[:350]
        detail=json.loads(output.read_text()) if output.is_file() else {}
        rows=detail.get('holdouts',[]);long=detail.get('long_period_search',{})
        summary=dict(source=peak,ra_deg=src['ra_deg'],dec_deg=src['dec_deg'],file=output.name,
            report_sha256=digest(output) if output.is_file() else None,
            listed_sectors=detail.get('expected_sectors'),processed_sectors=detail.get('processed_sectors',0),
            measured_products=sum(r['status']=='measured' for r in rows),
            inventory_complete=detail.get('inventory_complete',False),completed=detail.get('completed',False),
            all_inventory_products_measured=detail.get('all_inventory_products_measured',False),
            min_bjd_tdb=min((t for t in [detail.get('training_first_bjd_tdb'),*[r.get('first_bjd_tdb') for r in rows]] if t is not None),default=None),
            max_bjd_tdb=max((t for t in [detail.get('training_last_bjd_tdb'),*[r.get('last_bjd_tdb') for r in rows]] if t is not None),default=None),
            long_period_status=long.get('status'),longest_testable_training_baseline_days=long.get('training_span_days'),
            long_period_hypotheses=long.get('period_hypotheses_examined',0),
            unmeasured_sectors=sorted({r['sector'] for r in rows if r['status']!='measured'}),
            frozen_phase_events=sum(q['events'] for r in rows for q in r.get('phase_checks',[]) if q['phase']==0),
            long_period_models=[])
        for model in long.get('models',[]):
            locked=next((q for q in model.get('heldout_phases',[]) if q['phase']==0),{})
            summary['long_period_models'].append(dict(period_days=model['period_days'],epoch_bjd_tdb=model['epoch_bjd_tdb'],
                duration_hours=model['duration_hours'],measured_training_events=model['measured_training_events'],
                training_median_depth_ppm=model['training_median_depth_ppm'],heldout_sector=long.get('heldout_sector'),
                heldout_sampled_events=locked.get('events',0),heldout_median_depth_ppm=locked.get('median_depth_ppm')))
        if issue or detail.get('inventory_error'):summary['error']=issue or detail['inventory_error']
        reports.append(summary)
    return dict(mode='explicit subset' if args.holdout_sectors else 'all archive-listed overlapping sectors',
        threshold='BLS S/N >= 7 with at least two sampled events, or a single trough of white-noise S/N >= 8',
        selection='manually selected source' if args.holdout_peak else 'threshold-selected sources',
        eligible_count=len(eligible),selected_count=len(selected),attempted_sources=len(attempted),
        omitted_sources=[r['peak_id'] for r in eligible if r['peak_id'] not in {p['peak_id'] for p in attempted}],
        complete_for_selected_positions=not args.holdout_peak and len(selected)==len(attempted) and all(r['completed'] and r['all_inventory_products_measured'] for r in reports),
        sources=reports)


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
    parser.add_argument("--no-cache",action="store_true",help="Discard raw seed and follow-up cubes after extraction, preserving reports, hashes and user-supplied inputs")
    parser.add_argument("--history-max-minutes",type=float,help="Optional wall-time limit per source history. The default attempts all listed sectors.")
    parser.add_argument("--history-mode",choices=["all","seed-only"],default="all",help="Follow all overlapping TESS sectors for promising source coordinates")
    parser.add_argument("--max-history-sources",type=int,help="Bound follow-ups explicitly; omitted sources are reported")
    parser.add_argument("--history-inventory",type=Path,help="Saved MAST inventory for a single --holdout-peak")
    parser.add_argument("--min-period",type=float,default=.7)
    parser.add_argument("--max-period",type=float,help="Optional single-sector periodic seed upper bound, days")
    args = parser.parse_args()
    if args.history_max_minutes is not None and args.history_max_minutes<=0:parser.error("Positive history time limit required")
    if args.history_inventory and not args.holdout_peak:parser.error("--history-inventory requires --holdout-peak")
    if args.max_history_sources is not None and args.max_history_sources<1:parser.error("Positive maximum follow-up sources required")
    if args.history_mode=="seed-only" and args.holdout_peak:parser.error("A requested holdout requires history mode all")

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
    if (args.holdout_sectors and not args.holdout_peak) or (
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
    transient_seed=None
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
            "history_mode": args.history_mode, "max_history_sources":args.max_history_sources,
            "history_max_minutes":args.history_max_minutes,"explicit_peak":args.holdout_peak,"explicit_sectors":args.holdout_sectors,
            "requested_seed_period_days":[args.min_period,args.max_period],
            "followup_worker_sha256":digest(workers/"check-field-peak.py"),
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
            if args.no_cache and not args.fits:
                args.cache.mkdir(parents=True,exist_ok=True)
                transient_seed=tempfile.TemporaryDirectory(dir=args.cache)
            seed_cache=Path(transient_seed.name) if transient_seed else args.cache
            cube = args.fits or acquire(
                url,
                seed_cache / (fid + "-" + fingerprint(url)[:10] + ".zip"),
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
                root / "field.json", "--curves",root/"curves","--min-period",args.min_period,
            ]
            if args.max_period is not None:argv+=["--max-period",args.max_period]
            if args.limit:
                argv += ["--limit", args.limit]
            run_worker(argv, args.max_minutes)
            raw = json.loads((root / "field.json").read_text())
            container = digest(cube)
            if transient_seed:
                transient_seed.cleanup()
                transient_seed=None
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
            complete = omitted == 0 and skipped == 0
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
                max_period_days=max((r["search"]["grid"]["maximum_period_days"] for p in raw["products"] for r in p["sources"] if r["search"]),default=None),
                report_sha256=digest(root / "field.json"),
                summary=f"{fid}: screened {screened} core light curves, skipped {skipped} extractions, omitted {omitted} by source limit. Each period requires independent timing and host localization.",
            )
            cov["seed_complete_for_profile"]=complete
            if args.history_mode=="all":
                history=histories(workers,raw,args,root)
                saved(root/"history-index.json",history)
                cov["source_history"]={**history,"sources":history["sources"][:32],"sources_truncated":len(history["sources"])>32,
                    "index_sha256":digest(root/"history-index.json")}
                ready=complete and history["complete_for_selected_positions"]
                cov["complete_for_profile"]=ready
                if not ready:
                    cov["outcome"]="insufficient";cov["remaining_products"]=1
                tested=sum(h["processed_sectors"] for h in history["sources"])
                measured=sum(h["measured_products"] for h in history["sources"])
                longest=max((h["longest_testable_training_baseline_days"] for h in history["sources"] if h["longest_testable_training_baseline_days"] is not None),default=None)
                cov["summary"]+=f" Followed {history['attempted_sources']} selected sources ({history['eligible_count']} met threshold); attempted {tested} source-sector observations and measured {measured} additional products."
                if longest is not None:cov["summary"]+=f" Longest multi-sector training span was {longest:.1f} days."
                if not ready:cov["summary"]+=" Archive history remains partial."
                if args.holdout_peak and (root/"holdout.json").is_file():
                    h=json.loads((root/"holdout.json").read_text())
                    sectors=[]
                    for row in h.get("holdouts",[]):
                        timing=next((v for v in row.get("phase_checks",[]) if v["phase"]==0),{})
                        sectors.append(dict(sector=row["sector"],source_url=row["data_url"],fits_sha256=row.get("fits_sha256"),
                            status=row["status"],position_offset_px=row.get("spatial_offset_pixels"),
                            sampled_events=timing.get("events",0),locked_depth_ppm=timing.get("median_depth_ppm")))
                    cov["holdout"]=dict(source=args.holdout_peak,ra_deg=h["ra_deg"],dec_deg=h["dec_deg"],
                        report_sha256=digest(root/"holdout.json"),sectors=sectors)
            else:
                cov["summary"]+=" Seed-only mode: other observing sectors and long-period recurrence were not assessed."
                cov["complete_for_profile"]=False;cov["remaining_products"]=1;cov["outcome"]="insufficient"
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            cov.update(complete_for_profile=False,remaining_products=1,outcome="insufficient")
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
        while (len(json.dumps(cov,separators=(",",":")).encode())>80000 and cov.get("source_history",{}).get("sources")):
            cov["source_history"]["sources"].pop()
            cov["source_history"]["sources_truncated"]=True
        while (len(json.dumps(cov,separators=(",",":")).encode())>80000 and cov.get("holdout",{}).get("sectors")):
            cov["holdout"]["sectors"].pop()
            cov["holdout"]["sectors_truncated"]=True
        saved(root / "coverage.json", cov)
        reason = cov["summary"]
        print(reason + "\n" + str(root / "coverage.json"), flush=True)
        if lease:
            receipt = api("coverage", {"lease": lease, "report": cov})
            note = cov["summary"]
            for r in cov["sources"][:3]:
                clock=f"{r['period_days']:.6f} d" if r['period_days'] is not None else "isolated dimming"
                note += f" {r['source']} at ({r['ra_deg']:.6f}, {r['dec_deg']:.6f}): {clock}."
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
        if transient_seed:transient_seed.cleanup()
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
