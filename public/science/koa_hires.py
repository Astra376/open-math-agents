"""Discover Keck HIRES, KPF, NIRC2 and NIRSPEC science exposures in the native KOA."""

import argparse
import calendar
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

from specialist_archives import (
    csv_rows,
    finite,
    get,
    normalized_name,
    quote_sql,
    separation,
    tap_url,
)

TAP = "https://koa.ipac.caltech.edu/TAP/sync"
DOWNLOAD = "https://koa.ipac.caltech.edu/cgi-bin/getKOA/nph-getKOA"
ACCESS_POLICY = "https://koa.ipac.caltech.edu/UserGuide/access.html"
INSTRUMENTS = {
    "HIRES": ("iodin", "iodout", "slitname"),
    "KPF": ("mjd_obs", "datalvl", "obsmode"),
    "NIRC2": ("mjd_obs", "camera", "filter", "simdata", "slitname", "grsname"),
    "NIRSPEC": ("camera", "obsmode", "filter", "slitname"),
}
COMMON = (
    "koaid",
    "ra",
    "dec",
    "object",
    "targname",
    "utdatetime",
    "date_obs",
    "propint",
    "koaimtyp",
    "filehand",
    "elaptime",
    "instrume",
    "progid",
    "progpi",
)
PAGE = 1024
ID = re.compile(r"^[A-Za-z0-9_.+-]+$")
MJD_ZERO = datetime(1858, 11, 17, tzinfo=UTC)


def utc(value):
    try:
        when = datetime.fromisoformat(str(value))
        return when.astimezone(UTC) if when.tzinfo else when.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return None


def release(row, today):
    """Estimate release from the per-observation period, never from an instrument default."""
    epoch = utc(row["date_obs"])
    try:
        months = int(row["propint"])
        if epoch is None or not 0 <= months <= 1200:
            return "unknown", None
        index = epoch.month - 1 + months
        year, month = epoch.year + index // 12, 1 + index % 12
        day = min(epoch.day, calendar.monthrange(year, month)[1])
        date = epoch.date().replace(year=year, month=month, day=day)
    except (TypeError, ValueError, OverflowError):
        return "unknown", None
    return ("public" if date <= today else "proprietary"), date.isoformat()


def product_url(row):
    path = row["filehand"].strip()
    if (
        not path.startswith("/")
        or ".." in path.split("/")
        or "\\" in path
        or path.rsplit("/", 1)[-1] not in {row["koaid"], row["koaid"] + ".gz"}
        or any(ord(c) < 32 for c in path)
    ):
        return None
    return DOWNLOAD + "?" + urlencode({"return_mode": "json", "filehand": path})


def project(row, instrument, ra, dec, aliases, today):
    koaid = row["koaid"]
    table = "koa_" + instrument.lower()
    cite = tap_url(TAP, f"SELECT * FROM {table} WHERE koaid={quote_sql(koaid)}")
    rights, release_date = release(row, today)
    link = product_url(row) if rights == "public" else None
    dist = separation(ra, dec, row["ra"], row["dec"])
    matched = any(normalized_name(row[k]) in aliases for k in ("object", "targname"))
    alt = str(row.get("camera", "")).strip().lower()
    kind = "spectrum"
    if instrument == "NIRC2":
        # NIRC2 has a grism mode as well as adaptive-optics imaging.
        setup = str(row.get("filter", "")).lower()
        grism = str(row.get("grsname", "")).strip().lower()
        slit = str(row.get("slitname", "")).strip().lower()
        if "grism" in setup or grism not in {
            "",
            "clear",
            "open",
            "none",
            "undefined",
            "unknown",
        }:
            kind = "spectrum"
        elif slit.startswith(("corona", "vortex")) or slit in {
            "",
            "open",
            "none",
            "clear",
        }:
            kind = "image"
        else:
            kind = "other"
    elif instrument == "NIRSPEC":
        if alt in {"scam", "slitcam", "slit-viewing"} or koaid.startswith("NC."):
            kind = "image"
        elif alt not in {"spec", "spectrograph"} and not koaid.startswith("NS."):
            kind = "other"
    mode = {k: row[k] for k in INSTRUMENTS[instrument] if row.get(k)}
    description = f"Keck {instrument} science exposure {koaid}, archive target {row['targname'] or row['object'] or 'unreported'}"
    out = {
        "source": "Keck Observatory Archive / " + instrument,
        "kind": kind,
        "instrument": instrument,
        "obs_id": koaid,
        "url": cite,
        "access_url": link,
        "access_format": "application/fits" if link else None,
        "title": description,
        "association": "exact_identifier" if matched else "position_cone",
        "separation_arcsec": dist,
        "ra": finite(row["ra"]),
        "dec": finite(row["dec"]),
        "object": row["object"],
        "targname": row["targname"],
        "program": row["progid"],
        "principal_investigator": row["progpi"],
        "data_rights": rights,
        "release_date_estimate": release_date,
        "access_status": "restricted"
        if rights == "proprietary"
        else ("archive_filehandle" if link else "metadata_only"),
        "data_level": row.get("datalvl") or "0",
        "instrument_metadata": mode,
        "exposure_seconds": finite(row["elaptime"]),
        "archive_timestamp": row["utdatetime"],
        "access_policy": ACCESS_POLICY,
        "is_simulation": str(row.get("simdata") or "").strip().lower()
        not in {"", "0", "false", "f", "no", "off", "none"},
        "reduced_products_query": tap_url(
            TAP, "SELECT * FROM koa_reduced_data WHERE koaid=" + quote_sql(koaid)
        ),
    }
    mjd = finite(row.get("mjd_obs"))
    when = utc(row["utdatetime"])
    if mjd is None and when:
        mjd = (when - MJD_ZERO).total_seconds() / 86400
    if mjd is not None:
        out.update(
            time_min_mjd=mjd, time_scale="MJD UTC (archive observation timestamp)"
        )
    return out


def count_partition(source, table, where, cache):
    sql = f"SELECT COUNT(*) AS n,MIN(koaid) AS min_id,MAX(koaid) AS max_id FROM {table} WHERE {where}"
    stats = csv_rows(
        get(source, tap_url(TAP, sql), "text/csv", cache), ["n", "min_id", "max_id"]
    )
    if len(stats) != 1 or not stats[0]["n"].isdigit():
        raise ValueError("Unexpected KOA exposure count")
    n, lo, hi = int(stats[0]["n"]), stats[0]["min_id"], stats[0]["max_id"]
    if n and (not ID.fullmatch(lo) or not ID.fullmatch(hi) or lo > hi):
        raise ValueError("Unexpected KOAID partition boundaries")
    return n, lo, hi


def verified_pages(source, table, fields, where, stats, cache):
    # Native TOP may select an unordered subset before sorting. Partition the
    # fully counted identifier range and validate every leaf response instead.
    count, lo, hi = stats
    if not count:
        return
    if count <= PAGE:
        query = f"SELECT {','.join(fields)} FROM {table} WHERE {where} ORDER BY koaid"
        url = tap_url(TAP, query) + "&MAXREC=" + str(count + 1)
        rows = csv_rows(get(source, url, "text/csv", cache), fields)
        keys = [r["koaid"] for r in rows]
        if (
            len(rows) == count
            and keys == sorted(set(keys))
            and keys[0] == lo
            and keys[-1] == hi
        ):
            yield rows
            return
    if lo == hi:
        raise ValueError("KOA response disagrees with the count for a single KOAID")
    # Choose a lexical boundary between the two real IDs. The right split
    # includes the pivot, so even adjacent IDs or variable lengths terminate.
    i = next((i for i in range(len(lo)) if lo[i] != hi[i]), len(lo))
    pivot = (
        hi[: i + 1]
        if i == len(lo)
        else lo[:i] + chr((ord(lo[i]) + ord(hi[i]) + 1) // 2)
    )
    left, right = (
        where + " AND koaid<" + quote_sql(pivot),
        where + " AND koaid>=" + quote_sql(pivot),
    )
    a, b = (
        count_partition(source, table, left, cache),
        count_partition(source, table, right, cache),
    )
    if min(a[0], b[0]) < 1 or a[0] + b[0] != count or a[2] >= b[1]:
        raise ValueError(
            "KOA partition totals or bounds changed during inventory; rerun the query"
        )
    yield from verified_pages(source, table, fields, left, a, cache)
    yield from verified_pages(source, table, fields, right, b, cache)


def gather_observations(
    target, cache, *, instruments=None, radius_arcsec=126, limit=10000, after=None
):
    """All-date cone, count cross-check and keyset pages with explicit per-instrument cursors."""
    target = target.get("target", target)
    ra, dec = (finite(target.get(k, target.get(k + "_deg"))) for k in ("ra", "dec"))
    if ra is None or dec is None or not (0 <= ra < 360 and -90 <= dec <= 90):
        raise ValueError("Valid ICRS coordinates in degrees required")
    if not (0 < radius_arcsec <= 3600) or (
        limit is not None and (not isinstance(limit, int) or limit < 1)
    ):
        raise ValueError(
            "Radius must be within (0, 3600] arcsec and row limit positive"
        )
    selected = (
        list(INSTRUMENTS) if instruments is None else list(dict.fromkeys(instruments))
    )
    after = after or {}
    if not set(selected) <= set(INSTRUMENTS) or not set(after) <= set(INSTRUMENTS):
        raise ValueError("Unknown KOA instrument")
    if not all(isinstance(v, str) and ID.fullmatch(v) for v in after.values()):
        raise ValueError("Invalid KOAID continuation")
    labels = target.get("aliases") or []
    labels = labels if isinstance(labels, (list, tuple)) else [labels]
    aliases = {
        normalized_name(v)
        for v in [target.get("name"), target.get("catalog_id"), *labels]
        if isinstance(v, str) and v.strip()
    }
    today = datetime.now(UTC).date()
    scope = f"Publicly returned object pointings within {radius_arcsec:g} arcsec, all observation dates. Header names and coordinates are retained for identity checks. Native archived exposures require reduction."

    def run(instrument):
        table = "koa_" + instrument.lower()
        fields = [*COMMON, *INSTRUMENTS[instrument]]
        source = {
            "name": "Keck Observatory Archive / " + instrument,
            "service_url": TAP,
            "status": "complete",
            "queries": [],
            "responses": [],
            "scope": scope,
            "detail": scope,
        }
        where = (
            "1=CONTAINS(POINT('ICRS',ra,dec),"
            f"CIRCLE('ICRS',{ra:.10f},{dec:.10f},{radius_arcsec / 3600:.12f})) AND koaimtyp='object'"
        )
        cursor = after.get(instrument)
        if cursor:
            where += " AND koaid>" + quote_sql(cursor)
        records = []
        try:
            stats = count_partition(source, table, where, cache)
            total = stats[0]
            source["reported_rows"] = total
            maximum = min(total, limit) if limit is not None else total
            for rows in verified_pages(source, table, fields, where, stats, cache):
                for row in rows[: maximum - len(records)]:
                    key = row["koaid"]
                    if not ID.fullmatch(key) or (cursor and key <= cursor):
                        raise ValueError("KOAID cursor did not advance uniquely")
                    obs = project(row, instrument, ra, dec, aliases, today)
                    if (
                        obs["separation_arcsec"] is None
                        or obs["separation_arcsec"] > radius_arcsec + 0.01
                    ):
                        raise ValueError(
                            "Returned position is inconsistent with the requested cone"
                        )
                    records.append(obs)
                    cursor = key
                if len(records) >= maximum:
                    break
            if len(records) < total:
                source.update(
                    status="partial",
                    detail=f"{scope} Row budget reached, resume after the last KOAID.",
                    resume_after=cursor,
                )
        except (OSError, ValueError, TypeError, KeyError) as exc:
            source.update(
                status="partial" if records else "failed",
                detail=f"{scope} {exc}",
                resume_after=cursor,
            )
        source["rows"] = len(records)
        return source, records

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(run, selected))
    sources = [s for s, _ in results]
    return {
        "status": "complete"
        if all(s["status"] == "complete" for s in sources)
        else "partial",
        "scope": scope,
        "sources": sources,
        "observations": [v for _, vs in results for v in vs],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ra", required=True, type=float)
    p.add_argument("--dec", required=True, type=float)
    p.add_argument("--name")
    p.add_argument("--alias", action="append", default=[])
    p.add_argument("--instrument", choices=INSTRUMENTS, action="append")
    p.add_argument("--radius-arcsec", type=float, default=126)
    p.add_argument(
        "--limit", type=int, default=10000, help="Positive per-instrument row budget"
    )
    p.add_argument("--after", action="append", default=[], metavar="INSTRUMENT=KOAID")
    p.add_argument("--cache", type=Path, default=Path("koa-cache"))
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    cursors = {}
    for spec in args.after:
        key, sep, value = spec.partition("=")
        if not sep:
            p.error("--after requires INSTRUMENT=KOAID")
        cursors[key] = value
    result = gather_observations(
        {"ra": args.ra, "dec": args.dec, "name": args.name, "aliases": args.alias},
        args.cache,
        instruments=args.instrument,
        radius_arcsec=args.radius_arcsec,
        limit=args.limit,
        after=cursors,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(
        json.dumps(
            {
                s["name"]: {
                    "status": s["status"],
                    "rows": s["rows"],
                    "detail": s["detail"],
                }
                for s in result["sources"]
            }
        )
    )


if __name__ == "__main__":
    main()
