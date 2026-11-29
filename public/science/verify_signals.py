"""Check a frozen transit ephemeris against public catalogues and original exposures.

python science/verify_signals.py --dossier target.json --period 3.2 --epoch 2458000 \
    --duration-hours 2 --output check.json

Use --superwasp-cache CACHE to measure original SuperWASP curves within the aperture.
Add --discovery-report training.json, repeatable --photometry-report report.json and
--product-cache CACHE to measure the predicted events in SHA-verified originals.
--inventory inventory.json can supply the archive cross-identifiers used by a reader.
Repeat --vo-product manifest.json for independent VOTable/FITS or calibrated tabular
photometry. This JSON requires path (relative to the manifest), url and sha256.
The source must identify the star, time standard, band and uncertainties. Optional
observation metadata follows the vo_timeseries reader contract; it cannot assert
source identity. Only a named, recognized facility contributes independent counts.
Catalogue queries retain their URLs, timestamps, errors and response digests.
"""

import argparse
import hashlib
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from urllib.parse import urlencode, urlsplit

import archive_inventory as archive
import discover
import ground_surveys
import history_products
import numpy as np
import search
import vet_windows
import vo_timeseries
from astropy import units as u
from astropy.constants import c
from astropy.coordinates import SkyCoord, get_body_barycentric
from astropy.io import fits
from astropy.time import Time

NASA = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
GAIA = "https://mast.stsci.edu/vo-tap/api/v0.1/gaiadr3/sync"
ESO = "https://archive.eso.org/tap_obs/sync"
ROW_CAP = 200
# name, table, columns, identifiers, period, epoch, duration, time reference
CATALOGUES = {
    "NASA confirmed planets": (
        "ps",
        "pl_name,hostname,tic_id,ra,dec,pl_orbper,pl_tranmid,pl_trandur,pl_tsystemref",
        "pl_name",
        "tic_id",
        "pl_orbper",
        "pl_tranmid",
        "pl_trandur",
        "pl_tsystemref",
    ),
    "TESS objects of interest and dispositions": (
        "toi",
        "toi,tid,tfopwg_disp,ra,dec,pl_orbper,pl_tranmid,pl_trandurh",
        "toi",
        "tid",
        "pl_orbper",
        "pl_tranmid",
        "pl_trandurh",
        "BJD (subscale unspecified)",
    ),
    "Kepler objects of interest and false-positive flags": (
        "cumulative",
        "kepoi_name,kepid,koi_disposition,koi_fpflag_nt,koi_fpflag_ss,koi_fpflag_co,koi_fpflag_ec,ra,dec,koi_period,koi_time0bk,koi_duration",
        "kepoi_name",
        "kepid",
        "koi_period",
        "koi_time0bk",
        "koi_duration",
        "BKJD",
    ),
    "Kepler DR25 threshold crossing events": (
        "q1_q17_dr25_tce",
        "kepid,tce_plnt_num,ra,dec,tce_period,tce_time0bk,tce_duration",
        "tce_plnt_num",
        "kepid",
        "tce_period",
        "tce_time0bk",
        "tce_duration",
        "BKJD",
    ),
    "K2 planets, candidates and dispositions": (
        "k2pandc",
        "pl_name,epic_hostname,disposition,ra,dec,pl_orbper,pl_tranmid,pl_trandur,pl_tsystemref",
        "pl_name",
        "epic_hostname",
        "pl_orbper",
        "pl_tranmid",
        "pl_trandur",
        "pl_tsystemref",
    ),
}
VIZIER_EB = {
    "TESS eclipsing binaries, sectors 1–26": (
        "J/ApJS/258/16/tess-ebs",
        ["TIC", "m_TIC", "RAJ2000", "DEJ2000", "BJD0", "Per"],
    ),
    "Gaia DR3 eclipsing binaries": (
        "I/358/veb",
        ["Source", "RA_ICRS", "DE_ICRS", "Freq"],
    ),
}


def utc():
    return datetime.now(UTC).isoformat()


def candidate(period, epoch, duration):
    if not all(math.isfinite(x) for x in (period, epoch, duration)) or not (
        0 < duration / 24 < period and 2_000_000 < epoch < 3_000_000
    ):
        raise ValueError(
            "Supply a positive period, a shorter event duration and an absolute BJD TDB epoch."
        )
    return {"period_days": period, "epoch_bjd_tdb": epoch, "duration_hours": duration}


def target_ids(target):
    values = [target.get(k) for k in ("id", "name", "catalog_id", "gaia_source_id")]
    values.extend(a for a in target.get("aliases", []) if isinstance(a, str))
    ids = {c for v in values if (c := archive.catalog_id(v))}
    for value in values:
        match = re.fullmatch(r"Gaia DR3[ -](\d+)", str(value), re.IGNORECASE)
        if match:
            ids.add("Gaia DR3 " + match[1])
    return ids


def cone(target, radius, ra="ra", dec="dec"):
    a, d = float(target["ra"]), float(target["dec"])
    if not (0 <= a < 360 and -90 <= d <= 90 and 0 < radius <= 3600):
        raise ValueError(
            "Supply valid ICRS coordinates and an aperture radius in (0,3600] arcseconds."
        )
    return f"1=CONTAINS(POINT('ICRS',{ra},{dec}),CIRCLE('ICRS',{a:.10f},{d:.10f},{radius / 3600:.10f}))"


def bounding_box(target, radius):
    """Limit NASA table scans using indexed coordinates, then cut the true cone locally."""
    a, d, r = float(target["ra"]), float(target["dec"]), radius / 3600
    clause = f"dec BETWEEN {max(-90, d - r):.12f} AND {min(90, d + r):.12f}"
    if abs(d) + r >= 90:
        return clause
    delta = math.degrees(
        math.asin(math.sin(math.radians(r)) / math.cos(math.radians(d)))
    )
    lo, hi = (a - delta) % 360, (a + delta) % 360
    ras = (
        f"ra BETWEEN {lo:.12f} AND {hi:.12f}"
        if lo <= hi
        else f"(ra >= {lo:.12f} OR ra <= {hi:.12f})"
    )
    return f"({clause} AND {ras})"


def clock_input(provider, row, ids, target):
    if provider in CATALOGUES:
        table, _, label, idcol, pcol, ecol, dcol, time_key = CATALOGUES[provider]
        identifier = row.get(idcol, "")
        if table in {"toi", "cumulative", "q1_q17_dr25_tce"}:
            identifier = ("TIC " if table == "toi" else "KIC ") + identifier
        source_id = archive.catalog_id(identifier)
        label = row[label]
        if table == "q1_q17_dr25_tce":
            label = f"{source_id} TCE {label}"
        fmt = (
            row.get(time_key, time_key)
            if time_key != "pl_tsystemref"
            else row.get(time_key)
        )
        raw_epoch = archive.finite(row.get(ecol))
        epoch = None
        if raw_epoch is not None:
            if fmt == "BKJD":
                epoch = raw_epoch + 2454833
            elif re.sub(r"[^A-Z]", "", str(fmt).upper()) == "BJDTDB":
                epoch = raw_epoch
        per, dur = archive.finite(row.get(pcol)), archive.finite(row.get(dcol))
        ra, dec = row.get("ra"), row.get("dec")
        disp = next(
            (
                row[k]
                for k in ("tfopwg_disp", "koi_disposition", "disposition")
                if row.get(k)
            ),
            "confirmed planet"
            if table == "ps"
            else "threshold crossing event"
            if table == "q1_q17_dr25_tce"
            else "unclassified",
        )
    elif provider.startswith("TESS eclipsing"):
        source_id = "TIC " + str(int(row["TIC"]))
        label = f"{source_id} EB {row['m_TIC']}"
        fmt = "TESS BJD minus 2457000"
        raw_epoch = archive.finite(row["BJD0"])
        epoch = raw_epoch + 2457000 if raw_epoch is not None else None
        per, dur = archive.finite(row["Per"]), None
        ra, dec, disp = row["RAJ2000"], row["DEJ2000"], "eclipsing binary"
    else:
        source_id = "Gaia DR3 " + row["Source"]
        label, fmt, raw_epoch, epoch, dur = source_id, None, None, None, None
        freq = archive.finite(row["Freq"])
        per = 1 / freq if freq and freq > 0 else None
        ra, dec, disp = row["RA_ICRS"], row["DE_ICRS"], "eclipsing binary"
    return {
        "name": label,
        "source": provider,
        "source_id": source_id,
        "association": "catalog_identifier"
        if source_id and source_id in ids
        else "aperture_position_only",
        "separation_arcsec_at_catalog_coordinates": archive.distance(
            target["ra"], target["dec"], ra, dec
        ),
        "period_days": per,
        "epoch_bjd_tdb": epoch,
        "duration_hours": dur,
        "published_epoch": raw_epoch,
        "published_time_reference": fmt,
        "disposition": disp,
        "false_positive_flags": {
            k: v for k, v in row.items() if k.startswith("koi_fpflag_")
        },
    }


def catalogue_jobs(target, radius):
    ids = target_ids(target)
    pos = bounding_box(target, radius)

    def exact_where(col):
        prefix = {
            "tid": "TIC",
            "tic_id": "TIC",
            "kepid": "KIC",
            "epic_hostname": "EPIC",
        }[col]
        values = sorted(i for i in ids if i.startswith(prefix + " "))
        if not values:
            return pos
        sql = ",".join(
            i.split()[1] if col in {"tid", "kepid"} else archive.quoted(i)
            for i in values
        )
        return f"({pos} OR {col} IN ({sql}))"

    def tap_job(name, endpoint, columns, where, table, role):
        sql = f"SELECT TOP {ROW_CAP + 1} {columns} FROM {table} WHERE {where}"
        return (
            name,
            role,
            lambda source: archive.tap(
                source, endpoint, sql, columns.split(","), ROW_CAP
            ),
        )

    jobs = []
    for name, (table, cols, _, idcol, *_) in CATALOGUES.items():
        clause = exact_where(idcol)
        if table in {"ps", "k2pandc"}:
            clause = "default_flag=1 AND " + clause
        jobs.append(tap_job(name, NASA, cols, clause, table, "known_signals"))
    for name, (table, cols) in VIZIER_EB.items():

        def vquery(s, table=table, cols=cols):
            return archive.vizier(
                s,
                table,
                cols,
                {"-c": f"{target['ra']} {target['dec']}", "-c.rs": radius},
            )

        jobs.append((name, "known_signals", vquery))
    jobs.append(
        tap_job(
            "Gaia DR3 aperture neighbours",
            GAIA,
            "source_id,ra,dec,phot_g_mean_mag,ref_epoch,pmra,pmdec",
            cone(target, radius),
            "dbo.gaia_source",
            "neighbours",
        )
    )
    for name, table, columns in (
        (
            "SuperWASP light curves",
            "superwasptimeseries",
            "sourceid,tile,ra,dec,hjdstart,hjdstop,npts",
        ),
        (
            "KELT light curves",
            "kelttimeseries",
            "kelt_sourceid,kelt_field,kelt_orientation,ra,dec,bjdstart,bjdstop,npts",
        ),
    ):
        jobs.append(
            tap_job(name, NASA, columns, pos, table, "ground_photometry_holdings")
        )
    spec = "dataproduct_type='spectrum' AND " + cone(target, radius, "s_ra", "s_dec")
    jobs.append(
        tap_job(
            "ESO spectral follow-up",
            ESO,
            "obs_id,obs_collection,instrument_name,s_ra,s_dec,t_min,t_max,access_url",
            spec,
            "ivoa.obscore",
            "followup_holdings",
        )
    )
    tic = next((i.split()[1] for i in sorted(ids) if i.startswith("TIC ")), None)
    if tic:

        def followup(s):
            payload = json.loads(
                s.body(
                    "https://exofop.ipac.caltech.edu/tess/download_spect.php?"
                    + urlencode({"target": tic, "output": "json"})
                )
            )
            if payload is None:
                return []
            if isinstance(payload, dict):
                groups = [
                    v
                    for k, v in payload.items()
                    if "spect" in k.lower() and isinstance(v, list)
                ]
                if len(groups) != 1:
                    raise ValueError("Unrecognized ExoFOP spectroscopy response")
                payload = groups[0]
            if not isinstance(payload, list) or not all(
                isinstance(v, dict) for v in payload
            ):
                raise ValueError("Expected ExoFOP spectroscopy records")
            if len(payload) > ROW_CAP:
                s.truncated()
            s.info["rows"] = min(ROW_CAP, len(payload))
            return payload[:ROW_CAP]

        jobs.append(("ExoFOP TESS spectroscopy log", "followup_holdings", followup))
    return jobs


def check_catalogues(target, radius, timeout, fetch=archive.request_bytes):
    def check(job):
        name, role, query = job
        receipts = []

        def recorded(url, seconds):
            text = fetch(url, seconds)
            receipts.append(
                {
                    "url": url,
                    "checked_at": utc(),
                    "response_text_sha256": hashlib.sha256(text.encode()).hexdigest(),
                }
            )
            return text

        s = archive.InventorySource(name, timeout, recorded)
        rows = []
        try:
            rows = query(s)
            if role == "known_signals":
                rows = [clock_input(name, r, target_ids(target), target) for r in rows]
                rows = [
                    r
                    for r in rows
                    if r["association"] == "catalog_identifier"
                    or (
                        r["separation_arcsec_at_catalog_coordinates"] is not None
                        and r["separation_arcsec_at_catalog_coordinates"] <= radius
                    )
                ]
            elif role == "ground_photometry_holdings":
                rows = [
                    r
                    for r in rows
                    if (
                        sep := archive.distance(
                            target["ra"], target["dec"], r["ra"], r["dec"]
                        )
                    )
                    is not None
                    and sep <= radius
                ]
            elif role == "neighbours":
                for row in rows:
                    row["separation_arcsec_at_reference_epoch"] = archive.distance(
                        target["ra"], target["dec"], row["ra"], row["dec"]
                    )
                    row["association"] = "within_selected_cone_at_catalog_coordinates"
        except (ValueError, KeyError, OSError, TypeError) as err:
            rows = []
            s.failed(err)
        return {
            "role": role,
            **s.info,
            "checked_at": utc(),
            "responses": receipts,
            "entries_in_aperture_or_exact_id": len(rows),
            "entries": rows,
        }

    with ThreadPoolExecutor(max_workers=5) as pool:
        return list(pool.map(check, catalogue_jobs(target, radius)))


def prediction_grid(lo, hi, signal):
    epoch, period, hours = (
        signal[k] for k in ("epoch_bjd_tdb", "period_days", "duration_hours")
    )
    start = math.ceil((lo - hours / 48 - epoch) / period)
    stop = math.floor((hi + hours / 48 - epoch) / period)
    return start, stop


def telescope(p):
    key = str(p.get("mission") or p.get("facility") or "").upper()
    return {
        "KEPLER": "Kepler spacecraft",
        "K2": "Kepler spacecraft",
        "TESS": "TESS spacecraft",
        "ZTF": "Palomar ZTF",
        "SUPERWASP": "SuperWASP",
        "KELT": "KELT",
        "TMMT": "Three-hundred Millimeter Telescope",
        "CHEOPS": "CHEOPS spacecraft",
        "COROT": "CoRoT spacecraft",
        "NGTS": "Next Generation Transit Survey",
        "TRAPPIST-SOUTH": "TRAPPIST-South",
        "TRAPPIST-NORTH": "TRAPPIST-North",
    }.get(key)


def independent(product, training, epoch, halfwidth):
    if training is None:
        return "discovery_inputs_unspecified"
    if not product.get("sha256") or not training:
        return "discovery_inputs_incomplete"
    if any(
        not (p.get("url") and re.fullmatch(r"[0-9a-f]{64}", str(p.get("sha256", ""))))
        for p in training
    ):
        return "discovery_inputs_incomplete"
    if any(
        product["sha256"] == p.get("sha256") or product["url"] == p.get("url")
        for p in training
    ):
        return "reused_discovery_product"
    platform = telescope(product)

    def verified_platform(p):
        declared = telescope(p)
        ident = archive.catalog_id(p.get("header_target"))
        if ident and declared in {"TESS spacecraft", "Kepler spacecraft"}:
            actual = (
                "TESS spacecraft" if ident.startswith("TIC ") else "Kepler spacecraft"
            )
            if actual != declared:
                return None
        return declared

    if not platform or any(verified_platform(p) is None for p in training):
        return "observatory_unverified"
    same = [p for p in training if telescope(p) == platform]
    if not same:
        return "independent_observatory"
    for p in same:
        a, b = (
            archive.finite(p.get("start_bjd_tdb")),
            archive.finite(p.get("end_bjd_tdb")),
        )
        if a is None or b is None:
            return "discovery_intervals_unspecified"
        if a <= epoch + halfwidth and b >= epoch - halfwidth:
            return "possible_shared_exposures"
    return "time_disjoint_same_observatory"


def host_key(value):
    return archive.catalog_id(value) or str(value or "").strip().casefold()


def adequately_sampled(window):
    return (
        window["inside"] >= 3
        and min(window["comparison_before"], window["comparison_after"]) >= 3
        and window.get("dimming_ppm") is not None
    )


def test_epoch(series, epoch, signal):
    duration, period = signal["duration_hours"], signal["period_days"]
    w = vet_windows.measure(series, epoch, duration)
    w["sampling"] = (
        "two_sided_sampled" if adequately_sampled(w) else "insufficient_sampling"
    )
    # Controls also require their full comparison band to be clear of the on-transit window.
    controls = []
    if 0.25 * period > 4.5 * duration / 24:
        for phase in (-0.25, 0.25):
            control = vet_windows.measure(series, epoch + phase * period, duration)
            if adequately_sampled(control):
                controls.append(
                    {"phase_offset": phase, "dimming_ppm": control["dimming_ppm"]}
                )
    w["phase_controls"] = controls
    if adequately_sampled(w) and len(controls) == 2:
        w["dimming_minus_control_median_ppm"] = w["dimming_ppm"] - median(
            c["dimming_ppm"] for c in controls
        )
    return w


def measure_products(
    target, signal, training_report, reports, cache, inventory, window_budget
):
    """Read each digest once, test fixed event times, and retain failed/skipped products."""
    seen = set()
    products = []
    windows = []
    by_url = {p["url"]: p for p in inventory}
    identity = target_ids(target)
    for key in ("id", "name", "catalog_id"):
        if target.get(key):
            identity.add(host_key(target[key]))
    if training_report and host_key(training_report.get("target_id")) not in identity:
        raise ValueError("Discovery report identifies a different target")
    training = training_report["products"] if training_report is not None else None
    if cache is not None and not cache.is_dir():
        raise ValueError("Light-curve cache must be a directory")
    paths = list(cache.iterdir()) if cache else []
    budget_used = 0
    for report in reports:
        if host_key(report.get("target_id")) not in identity:
            raise ValueError("Photometry report identifies a different target")
        for p in report["products"]:
            url, digest = p.get("url", ""), p.get("sha256", "")
            if (url, digest) in seen:
                continue
            seen.add((url, digest))
            result = {
                "url": url,
                "sha256": digest,
                "mission": p.get("mission"),
                "pipeline": p.get("pipeline"),
                "segment": p.get("segment"),
                "report_run": report.get("run_id"),
            }
            products.append(result)
            try:
                parsed = urlsplit(url)
                if (
                    parsed.scheme != "https"
                    or not parsed.hostname
                    or not re.fullmatch(r"[0-9a-f]{64}", digest)
                ):
                    raise ValueError(
                        "Original public HTTPS URL and complete digest are required"
                    )
                lo, hi = (
                    archive.finite(p.get("start_bjd_tdb")),
                    archive.finite(p.get("end_bjd_tdb")),
                )
                if lo is None or hi is None or lo > hi:
                    raise ValueError("Missing exposure interval in BJD TDB")
                start, stop = prediction_grid(lo, hi, signal)
                result["predicted_events_in_product_interval"] = max(
                    0, stop - start + 1
                )
                if start > stop:
                    result["status"] = "no_predicted_event_in_product_interval"
                    continue
                if budget_used >= window_budget:
                    result["status"] = "window_budget_reached"
                    continue
                path = next(
                    (
                        f
                        for f in paths
                        if f.is_file()
                        and f.name.endswith("-" + p["filename"])
                        and search.file_hash(f) == digest
                    ),
                    None,
                )
                if path is None:
                    raise ValueError(
                        "Original with matching digest absent from supplied cache"
                    )
                item = {**p, "reader_hint": p.get("pipeline"), **by_url.get(url, {})}
                series, header = history_products.load_series(path, item, target)
                header_id = host_key(header.get("header_target"))
                # Cross-namespace identity must be established in the dossier or by the archive reader.
                if not header_id or header_id != host_key(p.get("header_target")):
                    raise ValueError(
                        "Original source and product receipt disagree on target"
                    )
                if header_id not in identity:
                    raise ValueError(
                        "Documented alias in the target dossier required for this source"
                    )
                result["header_target"] = header["header_target"]
                if not header.get("mission") and item.get("format") != "ztf":
                    # The native reader returns a validated BJD and target but omits its observatory.
                    with fits.open(path, memmap=False) as hdus:
                        header["mission"] = hdus[0].header.get("TELESCOP")
                if telescope(header) != telescope(p) or not telescope(header):
                    raise ValueError(
                        "Original reader and manifest do not identify the same observatory"
                    )
                limit = min(stop + 1, start + window_budget - budget_used)
                for cycle in range(start, limit):
                    epoch = signal["epoch_bjd_tdb"] + cycle * signal["period_days"]
                    w = test_epoch(series, epoch, signal)
                    w.update(
                        cycle=cycle,
                        epoch_bjd_tdb=epoch,
                        source_url=url,
                        sha256=digest,
                        mission=p.get("mission"),
                        independence=independent(
                            p, training, epoch, signal["duration_hours"] / 48
                        ),
                    )
                    windows.append(w)
                budget_used += limit - start
                result["status"] = (
                    "windows_checked" if limit == stop + 1 else "partial_window_budget"
                )
            except (OSError, KeyError, TypeError, ValueError) as err:
                result.update(status="unavailable", error=str(err))
    return {
        "products": products,
        "windows": windows,
        "maximum_product_windows": window_budget,
        "discovery_manifest_supplied": training is not None,
        "discovery_run": (training_report or {}).get("run_id"),
    }


def superwasp_bjd(hjd, ra, dec):
    """Plane-wave HJD UTC to BJD TDB using the projected Sun-to-barycentre displacement."""
    direction = SkyCoord(ra * u.deg, dec * u.deg, frame="icrs").cartesian
    t = Time(hjd, format="jd", scale="utc")
    sun = get_body_barycentric("sun", t.tdb, ephemeris="builtin")
    correction = (sun.dot(direction) / c).to_value(u.day)
    return t.tdb.jd + correction


def measure_superwasp(
    cache, target, signal, checks, training_report, measured, limit, budget
):
    source = next((s for s in checks if s["name"] == "SuperWASP light curves"), None)
    if not source or not cache:
        return
    aliases = {
        str(name).strip().casefold()
        for name in [
            target.get("catalog_id"),
            target.get("name"),
            *target.get("aliases", []),
        ]
        if name
    }
    training = (training_report or {}).get("products")

    def separation(row):
        return archive.distance(target["ra"], target["dec"], row["ra"], row["dec"])

    rows = sorted(source["entries"], key=separation)
    measured["superwasp_aperture_products"] = {
        "returned": len(rows),
        "requested": min(limit, len(rows)),
        "order": "increasing separation at catalogue coordinates",
    }
    for row in rows[:limit]:
        record = {
            "mission": "SuperWASP",
            "archive_target": row["sourceid"],
            "separation_arcsec": separation(row),
        }
        measured["products"].append(record)
        try:
            native = {**row, **{k: float(row[k]) for k in ("hjdstart", "hjdstop")}}
            url, path, data = ground_surveys.resolve(cache, "superwasp", native)
            digest = search.file_hash(path)
            t, flux, err, flag = data
            good = (
                np.isfinite(t)
                & np.isfinite(flux)
                & np.isfinite(err)
                & (flux > 0)
                & (err > 0)
                & np.isin(flag, [0, 32])
            )
            if not good.any():
                raise ValueError("No valid SuperWASP observations")
            order = np.lexsort((err[good], t[good]))
            unique = order[np.r_[True, np.diff(t[good][order]) != 0]]
            t, flux, err = (x[good][unique] for x in (t, flux, err))
            times = superwasp_bjd(t, float(row["ra"]), float(row["dec"]))
            series = (times, flux, err, None)
            exact = row["sourceid"].casefold() in aliases
            record.update(
                url=url,
                sha256=digest,
                header_target=row["sourceid"],
                attribution="catalog_identifier" if exact else "aperture_position_only",
                rows_raw=len(data[0]),
                rows_used=len(times),
                start_bjd_tdb=float(times[0]),
                end_bjd_tdb=float(times[-1]),
                time_provenance="Archive HJD_UTC, converted to TDB plus the solar barycentric position projected along the archive source direction divided by light speed. Geometric approximation for hours-long transit windows.",
                timing_reference="https://exoplanetarchive.ipac.caltech.edu/docs/SuperWASPProcessing.html",
            )
            start, stop = prediction_grid(times[0], times[-1], signal)
            count = max(0, stop - start + 1)
            used = min(count, budget - len(measured["windows"]))
            record.update(predicted_events=count, windows_checked=used)
            for cycle in range(start, start + used):
                epoch = signal["epoch_bjd_tdb"] + cycle * signal["period_days"]
                w = test_epoch(series, epoch, signal)
                origin = (
                    independent(record, training, epoch, signal["duration_hours"] / 48)
                    if exact
                    else "position_only_source"
                )
                w.update(
                    cycle=cycle,
                    epoch_bjd_tdb=epoch,
                    source_url=url,
                    sha256=digest,
                    mission="SuperWASP",
                    independence=origin,
                )
                measured["windows"].append(w)
            record["status"] = (
                "windows_checked" if used == count else "partial_window_budget"
            )
        except (OSError, ValueError, KeyError, TypeError) as err:
            record.update(status="unavailable", error=str(err))


def measure_vo(manifests, target, signal, training_report, measured, budget):
    """Verify externally published photometry at the frozen clock in its native passband."""
    seen = {r.get("sha256") for r in measured["products"]}
    training = (training_report or {}).get("products")
    for manifest in manifests:
        asset = json.loads(manifest.read_text())
        url, expected = asset["url"], asset["sha256"]
        if expected in seen:
            continue
        row = {"url": url, "sha256": expected, "reader": "vo_timeseries"}
        measured["products"].append(row)
        try:
            if (
                urlsplit(url).scheme != "https"
                or not urlsplit(url).hostname
                or not re.fullmatch(r"[0-9a-f]{64}", expected)
            ):
                raise ValueError("Public HTTPS source URL and SHA-256 are required")
            path = manifest.parent / asset["path"]
            if search.file_hash(path) != expected:
                raise ValueError("Local bytes differ from the input receipt")
            seen.add(expected)
            item = vo_timeseries.inspect_product(
                path,
                {
                    **{
                        k: v
                        for k, v in asset.get("observation", {}).items()
                        if vo_timeseries.key(k)
                        not in {"instrume", "instrumentname", "instrument"}
                    },
                    "access_url": url,
                },
                target,
            )
            row["reasons"] = item["reasons"]
            groups = []
            row["photometry_groups"] = groups
            for group in item["series"]:
                header, series = group["header"], group["series"]
                if header["type"] != "photometry":
                    continue
                record = {
                    k: header[k]
                    for k in (
                        "header_target",
                        "attribution",
                        "instrument",
                        "band",
                        "time_provenance",
                        "rows_used",
                        "quality_columns",
                    )
                }
                groups.append(record)
                lo, hi = float(min(series[0])), float(max(series[0]))
                start, stop = prediction_grid(lo, hi, signal)
                count = max(0, stop - start + 1)
                record.update(start_bjd_tdb=lo, end_bjd_tdb=hi, predicted_events=count)
                used = min(count, budget - len(measured["windows"]))
                for cycle in range(start, start + used):
                    epoch = signal["epoch_bjd_tdb"] + cycle * signal["period_days"]
                    window = test_epoch(series, epoch, signal)
                    # An ObsCore footprint or a position-only row cannot establish the host.
                    identifier = header["attribution"] in {
                        "matching per-measurement source identifier",
                        "matching product source identifier",
                    }
                    origin = (
                        independent(
                            {**row, "mission": header["instrument"]},
                            training,
                            epoch,
                            signal["duration_hours"] / 48,
                        )
                        if identifier
                        else "position_only_source"
                    )
                    window.update(
                        cycle=cycle,
                        epoch_bjd_tdb=epoch,
                        source_url=url,
                        sha256=expected,
                        mission=header["instrument"],
                        band=header["band"],
                        independence=origin,
                    )
                    measured["windows"].append(window)
                record["windows_checked"] = used
            row["status"] = (
                "unavailable"
                if not groups
                else "partial_window_budget"
                if any(g["windows_checked"] < g["predicted_events"] for g in groups)
                else "checked"
            )
        except (ValueError, TypeError, OSError, KeyError) as err:
            row.update(status="unavailable", error=str(err))


def summarize(target, signal, sources, measurements, dossier):
    known, loaded = discover.ephemerides(dossier)
    evaluated = []
    for s in sources:
        if s["role"] == "known_signals":
            evaluated.extend(s["entries"])
    evaluated.extend(
        {
            **k,
            "association": "catalog_identifier"
            if k.get("match") in {"id", "identifier", "exact_identifier"}
            else "dossier_association_unverified",
        }
        for k in known
    )
    matches = []
    for k in evaluated:
        for m in discover.match_peak(signal, [k]):
            m.update(association=k["association"], disposition=k.get("disposition"))
            matches.append(m)
    windows = measurements["windows"]
    independent_windows = [
        w
        for w in windows
        if w["sampling"] == "two_sided_sampled"
        and w["independence"]
        in ("independent_observatory", "time_disjoint_same_observatory")
    ]
    per_cycle = {}
    for w in independent_windows:
        if "dimming_minus_control_median_ppm" in w:
            per_cycle.setdefault(w["cycle"], []).append(
                w["dimming_minus_control_median_ppm"]
            )
    return {
        "target_id": target["id"],
        "input_clock": signal,
        "independent_cycles_with_both_controls": len(per_cycle),
        "independent_cycles_dimmer_than_control_median": sum(
            median(offsets) > 0 for offsets in per_cycle.values()
        ),
        "catalogue_matches": matches,
        "catalogue_checks": len(sources),
        "incomplete_catalogue_checks": [
            s["name"] for s in sources if s["status"] != "complete"
        ],
        "known_signals_in_dossier": len(known),
        "dossier_catalogue_supplied": loaded,
        "distinct_sampled_independent_cycles": len(
            {w["cycle"] for w in independent_windows}
        ),
        "sampled_independent_product_windows": len(independent_windows),
        "measured_product_windows": len(windows),
        "confirmation": "not_established",
        "next_checks": [
            "Inspect original images and difference-image centroid at each event; resolve catalogue neighbours at the observing epoch.",
            "Check spacecraft or ground-instrument events and activity, odd/even depths and secondary eclipses.",
            "Seek independent time-resolved photometry or calibrated velocities at the frozen clock; review alternate periods.",
        ],
    }


def input_provenance(training, purpose, origin):
    training = training or {}
    fields = (
        "url",
        "sha256",
        "mission",
        "header_target",
        "start_bjd_tdb",
        "end_bjd_tdb",
    )
    return {
        "purpose": purpose,
        "clock_source": origin,
        "discovery_run": training.get("run_id"),
        "discovery_product_intervals": [
            {k: p.get(k) for k in fields} for p in training.get("products", [])
        ],
    }


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    for name in ("dossier", "output"):
        p.add_argument("--" + name, required=True, type=Path)
    p.add_argument("--period", required=True, type=float, help="Days")
    p.add_argument("--epoch", required=True, type=float, help="Absolute BJD TDB")
    p.add_argument("--duration-hours", required=True, type=float)
    p.add_argument(
        "--aperture-arcsec",
        type=float,
        default=63,
        help="Neighbour search radius; default 63 arcsec. Adjust to the actual aperture and PRF.",
    )
    p.add_argument(
        "--purpose",
        choices=["candidate_check", "published_planet_control"],
        default="candidate_check",
    )
    p.add_argument(
        "--clock-source",
        help="Public data source or derivation of the pre-specified ephemeris",
    )
    p.add_argument("--discovery-report", type=Path)
    p.add_argument("--photometry-report", type=Path, action="append", default=[])
    p.add_argument(
        "--superwasp-cache",
        type=Path,
        help="Download and test native SuperWASP light curves returned inside this aperture",
    )
    p.add_argument(
        "--max-ground-products",
        type=int,
        default=3,
        help="Closest SuperWASP sources to measure per target (1–50)",
    )
    p.add_argument("--product-cache", type=Path)
    p.add_argument("--vo-product", action="append", type=Path, default=[])
    p.add_argument(
        "--inventory",
        type=Path,
        help="Optional live archive inventory and verified aliases for nonstandard product readers",
    )
    p.add_argument("--max-windows", type=int, default=10000)
    p.add_argument("--timeout", type=float, default=25)
    a = p.parse_args()

    def read(path):
        return json.loads(path.read_text())

    try:
        signal = candidate(a.period, a.epoch, a.duration_hours)
        if not 0 < a.timeout <= 180 or not 0 < a.max_windows <= 100000:
            raise ValueError(
                "Specify timeout (0,180] seconds and a positive window budget up to 100,000"
            )
        if not 1 <= a.max_ground_products <= 50:
            raise ValueError("Ground product budget must be 1 to 50")
        if a.photometry_report and not a.product_cache:
            raise ValueError("Specify --product-cache for a photometry report")
        dossier = read(a.dossier)
        dossier = dossier.get("dossier", dossier)
        target = dossier["target"]
        cone(target, a.aperture_arcsec)
        inv = read(a.inventory) if a.inventory else []
        ids, links, neighbours, resolvers = archive.resolve_identity(
            target, a.timeout, archive.request_bytes
        )
        target = {**target, "aliases": [*target.get("aliases", []), *ids]}
        checks = check_catalogues(target, a.aperture_arcsec, a.timeout)
        training = read(a.discovery_report) if a.discovery_report else None
        measured = measure_products(
            target,
            signal,
            training,
            [read(v) for v in a.photometry_report],
            a.product_cache,
            inv["products"] if isinstance(inv, dict) else inv,
            a.max_windows,
        )
        measure_vo(a.vo_product, target, signal, training, measured, a.max_windows)
        measure_superwasp(
            a.superwasp_cache,
            target,
            signal,
            checks,
            training,
            measured,
            a.max_ground_products,
            a.max_windows,
        )
        result = {
            "schema": "exo/frozen-transit-vetting/1",
            "checked_at": utc(),
            "target": target["id"],
            "aperture_arcsec": a.aperture_arcsec,
            "coordinate_epoch": target.get("coord_epoch"),
            "scope": "Aperture cone at catalogue coordinates. Survey footprints, follow-up logs and interval endpoints are holdings only. No non-detection excludes an orbit without a detection-efficiency analysis.",
            "method": "Fixed periods and phases. For sampled windows, measure depths at both quarter-cycle offsets when comparison bands clear the transit. These controls are descriptive. Catalogue period ratios within 0.5 percent are flagged at 1, 1/2, 2, 1/3 and 3. Unknown clock standards permit period-only comparisons. A local linear trend is fitted to comparison samples one to four durations from each predicted event.",
            "summary": summarize(target, signal, checks, measured, dossier),
            "input_provenance": input_provenance(training, a.purpose, a.clock_source),
            "identity": {
                "identifiers": ids,
                "links": links,
                "positional_candidates": neighbours,
                "sources": resolvers,
            },
            "checks": checks,
            "photometry": measured,
        }
        a.output.parent.mkdir(parents=True, exist_ok=True)
        a.output.write_text(
            json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        )
        print(json.dumps(result["summary"], ensure_ascii=False))
    except (KeyError, ValueError, OSError) as err:
        p.exit(2, f"verification failed: {err}\n")


if __name__ == "__main__":
    main()
