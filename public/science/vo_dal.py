#!/usr/bin/env python3
"""Search public SIA and SSA services, including archives independent of TAP.

Use a shared cache for coordinated workers. All returned records are archive
metadata. A matched image footprint or spectrum does not identify a planet.
"""

import argparse
import collections
import hashlib
import json
import math
import time
import uuid
import xml.etree.ElementTree as ET
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from vo_registry import (
    METADATA_TTL,
    REGISTRIES,
    ArchiveError,
    asset_kind,
    checked_url,
    database,
    fetch_bytes,
    fingerprint,
    localname,
    number,
    quote,
    read_votable,
    separation,
    tap,
)

STANDARDS = {
    "sia1": "https://www.ivoa.net/documents/SIA/20091116/",
    "sia2": "https://www.ivoa.net/documents/SIA/20151223/",
    "ssa": "https://www.ivoa.net/documents/SSA/20120210/",
    "RegTAP": "https://www.ivoa.net/documents/RegTAP/",
}
FALLBACK = [
    {
        "protocol": "sia1",
        "url": "https://irsa.ipac.caltech.edu/cgi-bin/2MASS/IM/nph-im_sia?type=at&ds=asky",
        "ivoid": "ivo://irsa.ipac/2mass/images/asky-at",
        "title": "2MASS All-Sky Atlas Image Service",
    },
    {
        "protocol": "sia2",
        "url": "https://mast.stsci.edu/vo-sia/api/v0.1/query",
        "ivoid": "ivo://archive.stsci.edu/images/obscore",
        "title": "MAST ObsCore Images",
    },
    {
        "protocol": "ssa",
        "url": "https://archive.stsci.edu/ssap/search2.php?id=IUE",
        "ivoid": "ivo://mast.stsci/ssap/iue",
        "title": "International Ultraviolet Explorer",
    },
]
CAP = "(c.standard_id LIKE 'ivo://ivoa.net/std/sia%' OR c.standard_id LIKE 'ivo://ivoa.net/std/ssa%')"
JOIN = (
    " FROM rr.capability AS c JOIN rr.interface AS i ON c.ivoid=i.ivoid AND c.cap_index=i.cap_index JOIN rr.resource AS r ON c.ivoid=r.ivoid WHERE i.intf_role='std' AND "
    + CAP
)
TERMINAL = {"complete", "outside_footprint", "restricted", "excluded_type", "overflow"}


def endpoint(raw):
    p = urlsplit(checked_url(raw))
    return urlunsplit(
        (
            p.scheme,
            p.netloc,
            p.path,
            urlencode(parse_qsl(p.query, keep_blank_values=True)),
            "",
        )
    )


def protocol(row):
    std = str(row.get("standard_id") or "").lower()
    if std.startswith("ivo://ivoa.net/std/ssa"):
        return "ssa"
    if std.startswith("ivo://ivoa.net/std/sia"):
        return (
            "sia2"
            if "query-2" in std or str(row.get("std_version") or "").startswith("2")
            else "sia1"
        )
    raise ArchiveError("Unrecognised image/spectrum standard")


def service_record(row):
    return {
        "url": endpoint(row["access_url"]),
        "protocol": protocol(row),
        "ivoid": row["ivoid"],
        "title": row.get("res_title"),
        "rights": row.get("rights"),
        "content_type": row.get("content_type"),
        "auth_only": str(row.get("authenticated_only") or "").lower()
        in {"1", "true", "t"},
        "security_methods": row.get("security_method_id"),
    }


def key(s):
    return s["protocol"] + " " + s["url"]


def setup(path):
    db = database(path)
    try:
        with db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS memo(k TEXT PRIMARY KEY,at REAL,body TEXT);
            CREATE TABLE IF NOT EXISTS results(scope TEXT,service TEXT,signature TEXT,body TEXT,PRIMARY KEY(scope,service,signature));
            CREATE TABLE IF NOT EXISTS checkpoint(scope TEXT,service TEXT,body TEXT,PRIMARY KEY(scope,service));
            CREATE TABLE IF NOT EXISTS response(sha TEXT PRIMARY KEY,body BLOB);
            CREATE TABLE IF NOT EXISTS lease(scope TEXT,service TEXT,host TEXT,token TEXT,expires REAL,PRIMARY KEY(scope,service));
            """)
    finally:
        db.close()


def registry_rows(reg, fetch, timeout, limit):
    result = {}
    pages = []
    last = None
    while True:
        cursor = ""
        if last:
            ivo, cap, iface = last
            cursor = f" AND (c.ivoid>{quote(ivo)} OR (c.ivoid={quote(ivo)} AND (c.cap_index>{cap} OR (c.cap_index={cap} AND i.intf_index>{iface}))))"
        sql = (
            f"SELECT TOP {limit + 1} c.ivoid,c.cap_index,i.intf_index,c.standard_id,i.std_version,i.access_url,i.authenticated_only,i.security_method_id,r.res_title,r.rights,r.content_type"
            + JOIN
            + cursor
            + " ORDER BY c.ivoid,c.cap_index,i.intf_index"
        )
        rows, _, over, url = tap(reg, sql, limit + 1, fetch, timeout)
        pages.append(url)
        for r in rows:
            try:
                s = service_record(r)
            except (ArchiveError, ValueError, KeyError):
                continue
            k = key(s)
            if k not in result:
                result[k] = {**s, "resources": []}
            entry = result[k]
            entry["auth_only"] = entry["auth_only"] and s["auth_only"]
            if s["ivoid"] not in entry["resources"]:
                entry["resources"].append(s["ivoid"])
        if not over and len(rows) < limit + 1:
            break
        if not rows:
            raise ArchiveError("Registry announced overflow without a row cursor")
        r = rows[-1]
        next_key = (r["ivoid"], int(r["cap_index"]), int(r["intf_index"]))
        if next_key == last:
            raise ArchiveError("Registry cursor did not advance")
        last = next_key
    if not result:
        raise ArchiveError("Registry returned no image or spectrum services")
    return list(result.values()), pages


def cached(db, k):
    row = db.execute("SELECT at,body FROM memo WHERE k=?", (k,)).fetchone()
    return (row[0], json.loads(row[1])) if row else (0, None)


def remember(db, k, j):
    with db:
        db.execute(
            "INSERT OR REPLACE INTO memo VALUES(?,?,?)", (k, time.time(), json.dumps(j))
        )


def registry(db, scope, fetch, timeout, page, refresh):
    ts, prev = cached(db, "registry-v1")
    if prev and not refresh and time.time() - ts < METADATA_TTL:
        return {**prev, "cache_hit": True}
    failures = []
    for url in REGISTRIES:
        try:
            services, pages = registry_rows(url, fetch, timeout, page)
            result = {
                "status": "complete",
                "registry_url": url,
                "checked_at": time.time(),
                "endpoints": services,
                "page_queries": pages,
                "attempts": failures,
                "cache_hit": False,
            }
            remember(db, "registry-v1", result)
            return result
        except (ArchiveError, OSError, ValueError, KeyError) as e:
            failures.append({"url": url, "error": str(e)[:400]})
    return {
        "status": "partial",
        "registry_url": None,
        "endpoints": prev["endpoints"] if prev else FALLBACK,
        "attempts": failures,
        "cache_hit": bool(prev),
        "fallback": "previous registry snapshot"
        if prev
        else "three documented archive interfaces",
    }


def footprints(db, reg, scope, fetch, timeout, page, refresh):
    if not reg.get("registry_url"):
        return {
            "status": "unknown",
            "known": [],
            "matched": [],
            "reason": "No coverage-capable registry available",
        }
    ra, dec, r = scope["ra"], scope["dec"], scope["radius_arcsec"] / 3600
    out = {"status": "complete", "queries": []}
    for mode in ["known", "matched"]:
        cachekey = "moc-v1-" + fingerprint(
            [reg["registry_url"], mode, (ra, dec, r) if mode == "matched" else None]
        )
        ts, prior = cached(db, cachekey)
        if prior and not refresh and time.time() - ts < METADATA_TTL:
            out[mode] = prior["ids"]
            out["queries"] += prior["queries"]
            continue
        vals = []
        queries = []
        after = ""
        try:
            while True:
                sql = f"SELECT DISTINCT TOP {page + 1} s.ivoid FROM rr.stc_spatial AS s WHERE s.ref_system_name IS NULL AND s.coverage IS NOT NULL AND s.ivoid IN (SELECT c.ivoid FROM rr.capability AS c WHERE {CAP})"
                if mode == "matched":
                    sql += f" AND 1=INTERSECTS(s.coverage,CIRCLE('ICRS',{ra:.10f},{dec:.10f},{r:.12f}))"
                if after:
                    sql += " AND s.ivoid>" + quote(after)
                rows, _, over, url = tap(
                    reg["registry_url"],
                    sql + " ORDER BY s.ivoid",
                    page + 1,
                    fetch,
                    timeout,
                )
                vals.extend(x["ivoid"] for x in rows)
                queries.append(url)
                if not over and len(rows) < page + 1:
                    break
                if not rows or rows[-1]["ivoid"] == after:
                    raise ArchiveError("Footprint cursor did not advance")
                after = rows[-1]["ivoid"]
            out[mode] = vals
            out["queries"] += queries
            remember(db, cachekey, {"ids": vals, "queries": queries})
        except (ArchiveError, OSError, ValueError, KeyError) as e:
            return {
                "status": "unknown",
                "known": [],
                "matched": [],
                "error": str(e)[:350],
                "queries": out["queries"] + queries,
            }
    return out


def query_url(service, scope, maxrec):
    p = urlsplit(service["url"])
    params = dict(parse_qsl(p.query, keep_blank_values=True))
    ra, dec, r = scope["ra"], scope["dec"], scope["radius_arcsec"] / 3600
    proto = service["protocol"]
    if proto == "sia2":
        params["POS"] = f"CIRCLE {ra:.10f} {dec:.10f} {r:.12f}"
        if scope["start_mjd"] is not None or scope["end_mjd"] is not None:
            lo, hi = scope["start_mjd"], scope["end_mjd"]
            params["TIME"] = (
                f"{lo if lo is not None else '-Inf'} {hi if hi is not None else '+Inf'}"
            )
    else:
        params.update(POS=f"{ra:.10f},{dec:.10f}", SIZE=f"{2 * r:.12f}")
        if proto == "ssa":
            params["REQUEST"] = "queryData"
        else:
            params["INTERSECT"] = "OVERLAPS"
            if abs(dec) == 90:
                # SIA1 defines no local RA axis at a pole and prescribes a 360-degree RA width.
                params["SIZE"] = f"360,{2 * r:.12f}"
    if proto != "sia1":
        params["MAXREC"] = str(maxrec)
    return urlunsplit((p.scheme, p.netloc, p.path, urlencode(params), ""))


def response_data(raw):
    rows, fields, overflow, descriptors = read_votable(raw)
    doc = ET.fromstring(raw)
    resources = [
        x
        for x in doc.iter()
        if localname(x) == "RESOURCE" and x.get("type", "").lower() == "results"
    ]
    parent = resources[0] if resources else doc
    defaults = {}
    statuses = []
    for x in parent.iter():
        if localname(x) not in ("INFO", "PARAM"):
            continue
        name = str(x.get("name") or x.get("ID") or "").lower()
        if name == "query_status" and localname(x) == "INFO":
            statuses.append(str(x.get("value") or "").upper())
        if name in {"error", "query_error"}:
            raise ArchiveError(
                "Legacy service error: " + str(x.get("value") or x.text)[:500]
            )
        if localname(x) == "PARAM" and name and x.get("value") is not None:
            defaults[name] = x.get("value")
            fields.append({**x.attrib, "name": name})
    return rows, fields, overflow, defaults, descriptors, statuses


def columns(fields):
    names = {}
    for f in fields:
        name = str(f.get("name") or f.get("ID") or "").lower()
        for value in (name, f.get("ID"), f.get("utype"), f.get("ucd")):
            if not value:
                continue
            v = str(value).lower().strip()
            names.setdefault(v, (name, str(f.get("unit") or "")))
            if ":" in v:
                names.setdefault(v.split(":", 1)[1], (name, str(f.get("unit") or "")))
    return names


def scale(v, unit, axis, default=""):
    val = number(v)
    if val is None:
        return None
    unit = str(unit or default).lower().replace(" ", "")
    factors = {
        "wavelength": {
            "m": 1,
            "cm": 0.01,
            "mm": 0.001,
            "um": 1e-6,
            "µm": 1e-6,
            "nm": 1e-9,
            "angstrom": 1e-10,
            "angstroms": 1e-10,
            "angstroem": 1e-10,
        },
        "angle": {
            "deg": 1,
            "degree": 1,
            "degrees": 1,
            "rad": 180 / math.pi,
            "h": 15,
            "hour": 15,
            "arcmin": 1 / 60,
            "arcsec": 1 / 3600,
        },
        "time": {
            "d": 1,
            "day": 1,
            "days": 1,
            "s": 1 / 86400,
            "sec": 1 / 86400,
            "h": 1 / 24,
        },
    }
    return val * factors[axis][unit] if unit in factors[axis] else None


def utc_mjd(value):
    if isinstance(value, str) and len(value) >= 10 and value[4:5] == "-":
        try:
            t = datetime.fromisoformat(value.strip())
            if t.tzinfo is None:
                t = t.replace(tzinfo=UTC)
            return t.timestamp() / 86400 + 40587
        except (ValueError, OverflowError, OSError):
            pass
    return None


def normalize(native, fields, service, scope, qurl):
    names = fields

    def get(*keys):
        for k in keys:
            if k not in names:
                continue
            c, u = names[k]
            v = native.get(c)
            if v is not None and v != "":
                return v, u
        return None, ""

    def value(*ks):
        return get(*ks)[0]

    def val(axis, default, *ks):
        v, u = get(*ks)
        return scale(v, u, axis, default)

    proto = service["protocol"]
    access = value(
        "access_url",
        "access.reference",
        "image_accessreference",
        "meta.ref.url;meta.dataset",
        "acref",
        "accessreference",
    )
    try:
        access = checked_url(urljoin(qurl, str(access))) if access else None
    except (ArchiveError, ValueError):
        access = None
    mime = value(
        "access_format", "access.format", "image_format", "meta.code.mime", "mime"
    )
    did = value(
        "obs_publisher_did", "curation.publisherdid", "image_pubdid", "publisherdid"
    )
    dataset = value(
        "obs_id",
        "dataid.datasetid",
        "dataid.creatordid",
        "image_datasetid",
        "creator_did",
    )
    ra = val("angle", "deg", "s_ra", "pos_eq_ra_main", "pos.eq.ra;meta.main", "ra")
    dec = val("angle", "deg", "s_dec", "pos_eq_dec_main", "pos.eq.dec;meta.main", "dec")
    if ra is None or dec is None:
        pos, u = get("char.spatialaxis.coverage.location.value")
        if pos is not None:
            parts = (
                pos
                if isinstance(pos, (list, tuple))
                else str(pos).replace(",", " ").split()
            )
            if len(parts) == 2:
                ra, dec = [scale(v, u, "angle", "deg") for v in parts]
    if (
        ra is not None
        and dec is not None
        and (not 0 <= ra <= 360 or not -90 <= dec <= 90)
    ):
        ra = dec = None
    sep = separation(scope["ra"], scope["dec"], ra, dec)
    start = val("time", "d", "t_min", "char.timeaxis.coverage.bounds.start")
    end = val("time", "d", "t_max", "char.timeaxis.coverage.bounds.stop")
    mid = val(
        "time",
        "d",
        "char.timeaxis.coverage.location.value",
        "image_mjdateobs",
        "mjd_obs",
        "mjd-obs",
    )
    if mid is None:
        mid = utc_mjd(value("date-obs", "date_obs", "time.epoch;obs"))
    duration = val("time", "s", "char.timeaxis.coverage.bounds.extent", "t_exptime")
    if (
        mid is not None
        and start is None
        and end is None
        and proto == "ssa"
        and duration is not None
        and duration >= 0
    ):
        start, end = mid - duration / 2, mid + duration / 2

    wmin = val("wavelength", "m", "em_min", "char.spectralaxis.coverage.bounds.start")
    wmax = val("wavelength", "m", "em_max", "char.spectralaxis.coverage.bounds.stop")
    bandunit = value("bandpass_unit")
    if wmin is None:
        v, u = get("bandpass_lolimit")
        wmin = scale(v, u, "wavelength", bandunit or "")
    if wmax is None:
        v, u = get("bandpass_hilimit")
        wmax = scale(v, u, "wavelength", bandunit or "")
    dt = str(
        value("dataproduct_type", "dataset.type")
        or ("spectrum" if proto == "ssa" else "image")
    ).lower()
    rights = str(
        value("data_rights", "datarights", "curation.rights") or "unknown"
    ).lower()
    creation = value("dataid.creationtype", "creation_type")
    source = value("dataid.datasource", "data_source")
    level = value("calib_level", "dataset.calibrationlevel")
    title = value("obs_title", "dataid.title", "image_title", "meta.title")
    association = [did, dataset, access, mime, level, creation]
    if not did and not dataset:
        association += [title, ra, dec, start, end, mid, wmin, wmax]
    if not any(association):
        association.append(fingerprint(native))
    asset_id = "dal-asset:" + fingerprint([service["url"], *association])
    simulated = any(
        v in str(source or "").lower()
        for v in ("theory", "theoretical", "simulation", "synthetic")
    )
    return {
        "source": service.get("title") or service["url"],
        "service_url": service["url"],
        "protocol": proto,
        "resource_ivoids": service.get("resources", [service.get("ivoid")]),
        "service_rights": service.get("rights"),
        "query_url": qurl,
        "publisher_did": did,
        "obs_publisher_did": did,
        "obs_id": dataset,
        "asset_id": asset_id,
        "spatial_footprint": value(
            "s_region", "char.spatialaxis.coverage.support.area"
        ),
        "band": value("bandpass_id", "em_ucd"),
        "dataproduct_type": dt,
        "collection": value("obs_collection", "dataid.collection")
        or service.get("title"),
        "title": title,
        "target_name": value("target_name", "target.name"),
        "instrument": value(
            "instrument_name", "dataid.instrument", "instr_id", "instr.name"
        ),
        "facility": value("facility_name", "dataid.facility", "instr.tel"),
        "ra": ra,
        "dec": dec,
        "separation_arcsec": sep,
        "time_min_mjd": start,
        "time_max_mjd": end,
        "time_location_mjd": mid,
        "wavelength_min_m": wmin,
        "wavelength_max_m": wmax,
        "access_url": access,
        "access_format": mime,
        "access_kind": asset_kind(access, mime),
        "data_rights": rights,
        "release_date": value(
            "obs_release_date", "data_release", "curation.releasedate"
        ),
        "processing_level": level,
        "creation_type": creation,
        "data_source": source,
        "is_simulation": simulated
        or str(service.get("content_type") or "").strip("#").lower()
        in {"simulation", "simulations"},
        "service_content_type": service.get("content_type"),
        "match_status": "SIA1 overlap with the enclosing sky rectangle; host identity unverified"
        if proto == "sia1"
        else "Archive cone/footprint intersection; host identity unverified",
        "analyzed": False,
    }


def acceptable(row, scope):
    types = scope["product_types"]
    if types and row["dataproduct_type"] not in types:
        return False
    if (
        scope["start_mjd"] is not None
        and row["time_max_mjd"] is not None
        and row["time_max_mjd"] < scope["start_mjd"]
    ):
        return False
    return not (
        scope["end_mjd"] is not None
        and row["time_min_mjd"] is not None
        and row["time_min_mjd"] > scope["end_mjd"]
    )


def initial():
    return {
        "status": "pending",
        "rows": 0,
        "attempts": 0,
        "requests": 0,
        "error": None,
        "response_sha256": None,
        "offset": 0,
        "overflow": False,
    }


def save(db, scope_id, k, state, rows=()):
    with db:
        for sig, r in rows:
            state["rows"] += db.execute(
                "INSERT OR IGNORE INTO results VALUES(?,?,?,?)",
                (scope_id, k, sig, json.dumps(r, separators=(",", ":"))),
            ).rowcount
        db.execute(
            "INSERT OR REPLACE INTO checkpoint VALUES(?,?,?)",
            (scope_id, k, json.dumps(state, separators=(",", ":"))),
        )


def read_state(db, scope_id, k):
    row = db.execute(
        "SELECT body FROM checkpoint WHERE scope=? AND service=?", (scope_id, k)
    ).fetchone()
    return json.loads(row[0]) if row else initial()


def public_response(url, fetch, timeout):
    if url.startswith("http://"):
        secure = "https://" + url[7:]
        try:
            return fetch(secure, timeout), secure
        except (OSError, ArchiveError):
            pass
    return fetch(url, timeout), url


def scan(path, scope_id, scope, s, limit, page, timeout, fetch, per_host, deadline):
    db = database(path)
    k = key(s)
    host = urlsplit(s["url"]).hostname
    token = uuid.uuid4().hex
    ttl = max(300, timeout * 8)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM lease WHERE expires<=?", (time.time(),))
            state = read_state(db, scope_id, k)
            if state["status"] in TERMINAL:
                return state
            if (
                db.execute(
                    "SELECT count(*) FROM lease WHERE host=?", (host,)
                ).fetchone()[0]
                >= per_host
            ):
                return {
                    **state,
                    "error": "Host concurrency limit in a concurrent run; pending retry",
                }
            if not db.execute(
                "INSERT OR IGNORE INTO lease VALUES(?,?,?,?,?)",
                (scope_id, k, host, token, time.time() + ttl),
            ).rowcount:
                return {**state, "error": "Another worker owns this service checkpoint"}
        state.update(
            attempts=state["attempts"] + 1,
            checked_at=time.time(),
            error=None,
            status="partial",
        )
        added = 0
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                state["error"] = "Run time budget reached"
                break
            with db:
                if not db.execute(
                    "UPDATE lease SET expires=? WHERE token=?",
                    (time.time() + ttl, token),
                ).rowcount:
                    raise ArchiveError("Expired service lease")
            if state.get("current"):
                raw = zlib.decompress(
                    db.execute(
                        "SELECT body FROM response WHERE sha=?", (state["current"],)
                    ).fetchone()[0]
                )
                url = state["query_url"]
                rows, fields, overflow, defaults, descriptors, statuses = response_data(
                    raw
                )
            else:
                want = state.get("next_maxrec", page)
                raw, url = public_response(query_url(s, scope, want), fetch, timeout)
                rows, fields, overflow, defaults, descriptors, statuses = response_data(
                    raw
                )
                sha = hashlib.sha256(raw).hexdigest()
                with db:
                    db.execute(
                        "INSERT OR IGNORE INTO response VALUES(?,?)",
                        (sha, zlib.compress(raw, 3)),
                    )
                state.update(
                    current=sha,
                    response_sha256=sha,
                    query_url=url,
                    offset=0,
                    requests=state["requests"] + 1,
                    requested_maxrec=want if s["protocol"] != "sia1" else None,
                    overflow=overflow,
                    last_response_rows=len(rows),
                    before=state["rows"],
                    service_descriptors=descriptors,
                )
            fields_index = columns(fields)
            if not any(
                name in fields_index
                for name in (
                    "access_url",
                    "access.reference",
                    "image_accessreference",
                    "meta.ref.url;meta.dataset",
                    "acref",
                    "accessreference",
                    "obs_publisher_did",
                    "curation.publisherdid",
                    "image_pubdid",
                    "publisherdid",
                    "obs_id",
                    "dataid.datasetid",
                    "image_datasetid",
                )
            ):
                raise ArchiveError(
                    "Archive returned a table without a recognized access reference or dataset identifier"
                )
            state["archive_query_status"] = statuses
            start = state["offset"]
            end = len(rows) if limit is None else min(len(rows), start + limit - added)
            new = []
            for native in rows[start:end]:
                row = normalize({**defaults, **native}, fields_index, s, scope, url)
                if acceptable(row, scope):
                    # Complete native-row signature preserves alternate reductions, source IDs and multi-object files.
                    new.append((fingerprint(native), row))
            state["offset"] = end
            added += end - start
            if end < len(rows):
                state["error"] = (
                    "Local row budget reached; stored VOTable resumes without contacting the archive"
                )
                save(db, scope_id, k, state, new)
                break
            save(db, scope_id, k, state, new)
            if not overflow:
                if "OK" in statuses:
                    state.update(status="complete", error=None, current=None)
                else:
                    state.update(
                        status="partial",
                        error="Archive omitted the mandatory completion status; retained returned metadata. Refresh to verify a later snapshot.",
                        current=None,
                        retry_after_refresh=True,
                    )
                break
            if s["protocol"] == "sia1" or (
                state["requests"] > 1 and state["before"] == state["rows"]
            ):
                state.update(
                    status="overflow",
                    error="Archive reports overflow without a standard continuation. The returned subset is preserved.",
                    current=None,
                )
                break
            state.update(
                next_maxrec=max(2 * state["requested_maxrec"], len(rows) + 1),
                current=None,
                offset=0,
                error="Service reported overflow; next request increases MAXREC",
            )
            if limit is not None and added >= limit:
                break
        save(db, scope_id, k, state)
    except (OSError, ArchiveError, ValueError, ET.ParseError) as exc:
        status = (
            "restricted"
            if "HTTP 401" in str(exc) or "HTTP 403" in str(exc)
            else ("partial" if state["rows"] else "unavailable")
        )
        state.update(status=status, error=str(exc)[:500])
        save(db, scope_id, k, state)
    finally:
        with db:
            db.execute("DELETE FROM lease WHERE token=?", (token,))
        db.close()
    return state


def gather_observations(
    target,
    cache,
    *,
    radius_arcsec=5,
    max_services=None,
    max_rows_per_service=None,
    concurrency=6,
    timeout=20,
    start_mjd=None,
    end_mjd=None,
    product_types=None,
    service_urls=None,
    per_host=1,
    page_size=250,
    max_seconds=None,
    refresh=False,
    include_observations=True,
    _fetch=fetch_bytes,
):
    """Search every eligible registered service unless an explicit budget or selection is supplied.

    The per-service budget counts native metadata rows per call. Cached raw VOTables
    preserve cursors across invocations. Remote hard limits remain explicit.
    service_urls accepts registered URLs or dictionaries containing protocol and url.
    """
    ra, dec = number(target.get("ra")), number(target.get("dec"))
    if ra is None or dec is None or not 0 <= ra < 360 or not -90 <= dec <= 90:
        raise ValueError("Supply finite ICRS coordinates")
    if number(radius_arcsec) is None or not 0 < float(radius_arcsec) <= 324000:
        raise ValueError("Radius must be between 0 and 90 degrees")
    if max_services is not None and (
        isinstance(max_services, bool)
        or int(max_services) != max_services
        or max_services < 0
    ):
        raise ValueError("max_services must be a nonnegative integer or None")
    for v in (max_rows_per_service, concurrency, per_host, page_size):
        if v is not None and (isinstance(v, bool) or int(v) != v or v < 1):
            raise ValueError(
                "Service, row and concurrency limits must be positive integers"
            )
    if (
        concurrency > 24
        or per_host > concurrency
        or page_size > 10000
        or not 0 < timeout <= 240
    ):
        raise ValueError("Invalid concurrency, row page size, or timeout")
    if max_seconds is not None and (number(max_seconds) is None or max_seconds <= 0):
        raise ValueError("max_seconds must be positive")
    if any(t is not None and number(t) is None for t in (start_mjd, end_mjd)) or (
        start_mjd is not None
        and end_mjd is not None
        and float(end_mjd) < float(start_mjd)
    ):
        raise ValueError("Invalid time interval")
    if isinstance(product_types, str):
        product_types = [product_types]
    types = sorted({str(v).strip().lower() for v in product_types or []})
    scope = {
        "ra": ra,
        "dec": dec,
        "radius_arcsec": float(radius_arcsec),
        "start_mjd": number(start_mjd),
        "end_mjd": number(end_mjd),
        "product_types": types,
        "protocols": ["sia1", "sia2", "ssa"],
        "selection": "all registered standard image and spectrum interfaces"
        if service_urls is None
        else "explicit interfaces",
        "matching": "Archive footprint intersection; SIA1 uses the enclosing rectangle. Unknown exposure dates are retained.",
        "analysis": "metadata only",
    }
    scope_id = fingerprint({"schema": 1, **scope})
    dest = Path(cache)
    path = (
        dest
        if dest.suffix.lower() in {".sqlite3", ".sqlite", ".db"}
        else dest / "vo-dal.sqlite3"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    setup(path)
    db = database(path)
    deadline = time.monotonic() + max_seconds if max_seconds is not None else None
    if isinstance(service_urls, (str, dict)):
        service_urls = [service_urls]
    explicit = service_urls is not None
    only_specs = explicit and all(isinstance(x, dict) for x in service_urls)
    try:
        if only_specs:
            specs = []
            for x in service_urls:
                s = {**x, "url": endpoint(x.get("url") or x.get("service_url"))}
                if s.get("protocol") not in ("sia1", "sia2", "ssa"):
                    raise ValueError(
                        "Explicit endpoints require protocol sia1, sia2, or ssa"
                    )
                specs.append(s)
            reg = {
                "status": "explicit",
                "registry_url": None,
                "endpoints": specs,
                "cache_hit": False,
            }
            spatial = {"status": "explicit", "known": [], "matched": [], "queries": []}
        else:
            reg = registry(db, scope, _fetch, timeout, page_size, refresh)
            if explicit:
                if any(isinstance(x, dict) for x in service_urls):
                    raise ValueError(
                        "Select registered URL strings or explicit interface dictionaries"
                    )
                wanted = {endpoint(x) for x in service_urls}
                specs = [s for s in reg["endpoints"] if s["url"] in wanted]
                missing = wanted - {s["url"] for s in specs}
                if missing:
                    raise ValueError(
                        "Endpoint is not registered with a supported DAL protocol: "
                        + ", ".join(sorted(missing))
                    )
            else:
                specs = reg["endpoints"]
            spatial = footprints(db, reg, scope, _fetch, timeout, page_size, refresh)
        services = {key(s): s for s in specs}
        if refresh:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute(
                    "SELECT 1 FROM lease WHERE scope=? AND expires>? LIMIT 1",
                    (scope_id, time.time()),
                ).fetchone():
                    raise ArchiveError(
                        "Refresh requires that active queries for this scope finish"
                    )
                for k in services:
                    db.execute(
                        "DELETE FROM checkpoint WHERE scope=? AND service=?",
                        (scope_id, k),
                    )
                    db.execute(
                        "DELETE FROM results WHERE scope=? AND service=?", (scope_id, k)
                    )
        known = set(spatial["known"])
        matches = set(spatial["matched"])
        states = {}
        priorities = {}
        for k, s in services.items():
            st = read_state(db, scope_id, k)
            rr = set(s.get("resources") or [s.get("ivoid")])
            covered = rr <= known and not rr & matches
            if s.get("auth_only"):
                st.update(
                    status="restricted",
                    error="Registry interface requires authentication",
                )
            elif spatial["status"] == "complete" and covered:
                st.update(status="outside_footprint", error=None)
            elif types and not set(types) & (
                {"spectrum"}
                if s["protocol"] == "ssa"
                else {"image", "cube"}
                if s["protocol"] == "sia2"
                else {"image"}
            ):
                st.update(status="excluded_type", error=None)
            states[k] = st
            priorities[k] = (st["attempts"], not bool(rr & matches), k)
        groups = collections.defaultdict(collections.deque)
        for k in sorted(states, key=priorities.get):
            if states[k]["status"] not in TERMINAL and not states[k].get(
                "retry_after_refresh"
            ):
                groups[urlsplit(services[k]["url"]).hostname].append(k)
        chosen = []
        while groups and (max_services is None or len(chosen) < max_services):
            for host in sorted(groups, key=lambda h: priorities[groups[h][0]]):
                if max_services is not None and len(chosen) >= max_services:
                    break
                chosen.append(groups[host].popleft())
                if not groups[host]:
                    del groups[host]
        grouped = collections.defaultdict(list)
        for k in chosen:
            grouped[urlsplit(services[k]["url"]).hostname].append(k)
        lanes = [
            ks[i::per_host]
            for ks in grouped.values()
            for i in range(min(per_host, len(ks)))
        ]

        def run(keys):
            result = {}
            for k in keys:
                if deadline is not None and time.monotonic() >= deadline:
                    break
                result[k] = scan(
                    path,
                    scope_id,
                    scope,
                    services[k],
                    max_rows_per_service,
                    page_size,
                    timeout,
                    _fetch,
                    per_host,
                    deadline,
                )
            return result

        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            for result in pool.map(run, lanes):
                states.update(result)
        reports = [
            {
                "service_url": s["url"],
                "protocol": s["protocol"],
                "title": s.get("title"),
                "resource_ivoids": s.get("resources", [s.get("ivoid")]),
                "registry_rights": s.get("rights"),
                "footprint": "overlap"
                if set(s.get("resources") or [s.get("ivoid")]) & matches
                else "outside"
                if states[k]["status"] == "outside_footprint"
                else "unknown",
                **{
                    n: v
                    for n, v in states[k].items()
                    if n not in ("current", "before", "next_maxrec")
                },
            }
            for k, s in sorted(services.items())
        ]
        counts = dict(collections.Counter(s["status"] for s in reports))
        okay = {"complete", "excluded_type", "outside_footprint"}
        if reg["status"] in ("complete", "explicit") and all(
            s["status"] in okay for s in reports
        ):
            status = "complete"
        elif reports and all(s["status"] == "unavailable" for s in reports):
            status = "unavailable"
        else:
            status = "partial"
        report = {
            "schema_version": 1,
            "scope": scope,
            "status": status,
            "registry": {
                **{k: v for k, v in reg.items() if k != "endpoints"},
                "endpoint_count": len(reg["endpoints"]),
                "footprints": {
                    "status": spatial["status"],
                    "declared_resources": len(known),
                    "matching_resources": len(matches),
                    "query_urls": spatial.get("queries", []),
                    "error": spatial.get("error"),
                },
            },
            "services": reports,
            "service_counts": counts,
            "observation_count": sum(s["rows"] for s in reports),
            "observations": [],
            "cache": {"path": str(path), "scope_id": scope_id},
            "requested_budgets": {
                "max_services": max_services,
                "max_rows_per_service": max_rows_per_service,
                "max_seconds": max_seconds,
                "per_host": per_host,
            },
            "standards": STANDARDS,
            "analyzed": False,
        }
        if include_observations:
            report["observations"] = list(iter_observations(report))
        return report
    finally:
        db.close()


def iter_observations(report, service_urls=None):
    db = database(report["cache"]["path"])
    allowed = {
        s["protocol"] + " " + s["service_url"]
        for s in report["services"]
        if s["status"] not in ("excluded_type", "outside_footprint", "restricted")
    }
    if service_urls is not None:
        if isinstance(service_urls, str):
            service_urls = [service_urls]
        selected = {endpoint(url) for url in service_urls}
        allowed = {k for k in allowed if k.split(" ", 1)[1] in selected}
    try:
        for k, row in db.execute(
            "SELECT service,body FROM results WHERE scope=? ORDER BY service,signature",
            (report["cache"]["scope_id"],),
        ):
            if k in allowed:
                yield json.loads(row)
    finally:
        db.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ra", type=float, required=True)
    p.add_argument("--dec", type=float, required=True)
    p.add_argument("--radius-arcsec", type=float, default=5)
    p.add_argument("--cache", required=True)
    p.add_argument("--max-services", type=int)
    p.add_argument("--max-rows-per-service", type=int)
    p.add_argument("--max-seconds", type=float)
    p.add_argument("--timeout", type=float, default=20)
    p.add_argument(
        "--service",
        action="append",
        help="Select a registered interface by its published URL",
    )
    p.add_argument("--output", type=Path)
    p.add_argument("--refresh", action="store_true")
    a = p.parse_args()
    out = gather_observations(
        {"ra": a.ra, "dec": a.dec},
        a.cache,
        radius_arcsec=a.radius_arcsec,
        max_services=a.max_services,
        max_rows_per_service=a.max_rows_per_service,
        max_seconds=a.max_seconds,
        timeout=a.timeout,
        service_urls=a.service,
        refresh=a.refresh,
    )
    data = json.dumps(out, indent=2, ensure_ascii=False) + "\n"
    if a.output:
        a.output.write_text(data, encoding="utf-8")
    else:
        print(data, end="")


if __name__ == "__main__":
    main()
