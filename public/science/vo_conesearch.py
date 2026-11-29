#!/usr/bin/env python3
"""Find subject-relevant, published Simple Cone Search catalogues and their rows.

python vo_conesearch.py --ra 217.429 --dec -62.679 --radius-arcsec 8 --cache work
python vo_conesearch.py --ra 26.017 --dec -15.938 --term 'radial velocit' --out results.json

Registry subjects and titles select services. A catalogue coordinate or linked
publication is a follow-up lead. Provider metadata and local limits determine
coverage. Repeat with the same cache to advance the registry and service work.
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from vo_registry import (
    REGISTRIES,
    ArchiveError,
    checked_url,
    fetch_bytes,
    localname,
    number,
    quote,
    read_votable,
    separation,
    tap,
)

TERMS = (
    "exoplanet",
    "extrasolar",
    "transit timing",
    "radial velocit",
    "microlens",
    "eclipsing binar",
    "pulsar timing",
    "substellar companion",
    "planetary companion",
)
STANDARD = "https://www.ivoa.net/documents/latest/ConeSearch.html"
PROFILE = "simple-cone-catalogues/1"


def hexdigest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def connect(path):
    db = sqlite3.connect(path, timeout=45)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS registries(id TEXT PRIMARY KEY, body TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS resources(request TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(request,id));
    CREATE TABLE IF NOT EXISTS checks(scope TEXT, service TEXT, body TEXT NOT NULL, PRIMARY KEY(scope,service));
    CREATE TABLE IF NOT EXISTS rows(scope TEXT, service TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(scope,service,id));
    """)
    return db


def requirements(terms):
    if not terms or isinstance(terms, str):
        terms = [terms] if terms else TERMS
    values = tuple(sorted({s.strip().lower() for s in terms}))
    if values == ("*",):
        return values
    if len(values) > 20 or any(
        not re.fullmatch(r"[a-z0-9][a-z0-9 /+.-]{0,59}", t) for t in values
    ):
        raise ValueError("Use up to 20 short catalogue subjects or title fragments")
    return values


def cursor_of(row):
    return [row["ivoid"], int(row["cap_index"]), int(row["intf_index"])]


def registry_sql(terms, limit, cursor):
    def conditions(column):
        return " OR ".join(
            f"1=ivo_nocasematch({column},{quote('%' + term + '%')})" for term in terms
        )

    extra = ""
    if cursor:
        ivo, c, i = cursor
        extra = f" AND (c.ivoid>{quote(ivo)} OR (c.ivoid={quote(ivo)} AND (c.cap_index>{c} OR (c.cap_index={c} AND i.intf_index>{i}))))"
    return (
        f"SELECT TOP {limit + 1} c.ivoid,c.cap_index,i.intf_index,i.access_url,i.authenticated_only,r.res_title,r.reference_url "
        "FROM rr.capability AS c JOIN rr.interface AS i ON c.ivoid=i.ivoid AND c.cap_index=i.cap_index "
        "JOIN rr.resource AS r ON c.ivoid=r.ivoid "
        "WHERE c.standard_id='ivo://ivoa.net/std/conesearch' AND i.intf_role='std' "
        + (
            ""
            if terms == ("*",)
            else f"AND ({conditions('r.res_title')} OR c.ivoid IN (SELECT ivoid FROM rr.res_subject WHERE {conditions('res_subject')}))"
        )
        + extra
        + " ORDER BY c.ivoid,c.cap_index,i.intf_index"
    )


def catalog_registry(
    db, terms, budget, page, timeout, fetch, refresh, registries, deadline
):
    key = hexdigest([PROFILE, terms, list(registries)])
    old = db.execute("SELECT body FROM registries WHERE id=?", (key,)).fetchone()
    state = (
        json.loads(old[0])
        if old and not refresh
        else {"cursor": None, "status": "partial", "registry_url": None, "pages": 0}
    )
    if refresh:
        with db:
            db.execute("DELETE FROM resources WHERE request=?", (key,))
    if state["status"] != "complete" and budget != 0:
        attempts = []
        remaining = budget
        endpoints = (
            [state["registry_url"]]
            if state.get("cursor") and state.get("registry_url")
            else list(registries)
        )
        for endpoint in endpoints:
            if deadline is not None and time.monotonic() >= deadline:
                state["error"] = (
                    "Per-run deadline reached; registry cursor is resumable."
                )
                break
            try:
                while remaining is None or remaining > 0:
                    if deadline is not None and time.monotonic() >= deadline:
                        state["error"] = (
                            "Per-run deadline reached; registry cursor is resumable."
                        )
                        break
                    take = min(page, remaining) if remaining else page
                    sql = registry_sql(terms, take, state["cursor"])
                    rows, _, overflow, url = tap(
                        endpoint, sql, take + 1, fetch, timeout
                    )
                    work = rows[:take]
                    with db:
                        for r in work:
                            query = r.get("access_url")
                            try:
                                query = checked_url(query)
                            except ArchiveError:
                                continue
                            r = dict(
                                r,
                                url=query,
                                auth_only=str(r.get("authenticated_only")).lower()
                                in ("1", "true", "t"),
                                reference_url=r.get("reference_url"),
                            )
                            rid = hexdigest(
                                [r["ivoid"], r["cap_index"], r["intf_index"], query]
                            )
                            db.execute(
                                "INSERT OR REPLACE INTO resources VALUES(?,?,?)",
                                (key, rid, json.dumps(r)),
                            )
                        after = cursor_of(work[-1]) if work else None
                        additional = overflow or len(rows) > take
                        if additional and (not after or after == state["cursor"]):
                            raise ArchiveError(
                                "Registry paginated results without an advancing cursor"
                            )
                        state.update(
                            status="partial" if additional else "complete",
                            cursor=after or state["cursor"],
                            registry_url=endpoint,
                            last_query=url,
                            pages=state["pages"] + 1,
                            at=time.time(),
                            error=None,
                        )
                        db.execute(
                            "INSERT OR REPLACE INTO registries VALUES(?,?)",
                            (key, json.dumps(state)),
                        )
                    if not additional:
                        break
                    if remaining is not None:
                        remaining -= len(work)
                break
            except (OSError, ValueError, ArchiveError) as exc:
                attempts.append({"url": endpoint, "error": str(exc)[:460]})
                if state.get("cursor"):
                    break
        if attempts:
            state["attempts"] = attempts
            if not state.get("last_query") or state["status"] != "complete":
                state["error"] = attempts[-1]["error"]
        with db:
            db.execute(
                "INSERT OR REPLACE INTO registries VALUES(?,?)",
                (key, json.dumps(state)),
            )
    items = {
        k: json.loads(b)
        for k, b in db.execute(
            "SELECT id,body FROM resources WHERE request=? ORDER BY id", (key,)
        )
    }
    return key, state, items


def cone_url(service, a, d, radius):
    u = urlsplit(service)
    query = [
        (k, v)
        for k, v in parse_qsl(u.query, keep_blank_values=True)
        if k.upper() not in ("RA", "DEC", "SR", "VERB")
    ]
    query.extend(
        [
            ("RA", f"{a:.12g}"),
            ("DEC", f"{d:.12g}"),
            ("SR", f"{radius / 3600:.12g}"),
            ("VERB", "3"),
        ]
    )
    return urlunsplit((u.scheme, u.netloc, u.path, urlencode(query), ""))


def hfield(fields, *ucds):
    return next(
        (
            str(f.get("name") or f.get("ID")).lower()
            for f in fields
            if str(f.get("ucd") or "").lower() in ucds
        ),
        None,
    )


def normalize(native, fields, service, query, digest, scope):
    ident = hfield(fields, "id_main", "meta.id;meta.main", "meta.main;meta.id")
    ra = hfield(fields, "pos_eq_ra_main", "pos.eq.ra;meta.main", "meta.main;pos.eq.ra")
    dec = hfield(
        fields, "pos_eq_dec_main", "pos.eq.dec;meta.main", "meta.main;pos.eq.dec"
    )
    a, d = number(native.get(ra)), number(native.get(dec))
    links = []
    for f in fields:
        name = str(f.get("name") or f.get("ID") or "")
        if not name:
            continue
        v = native.get(name.lower())
        if not isinstance(v, str) or not v.startswith(("http://", "https://")):
            continue
        try:
            link = checked_url(urljoin(query, v))
        except ArchiveError:
            continue
        links.append(
            {
                "url": link,
                "column": name,
                "ucd": f.get("ucd"),
                "semantics": "catalogue supplied reference; content and source identity require inspection",
                "analyzed": False,
            }
        )
    raw_id = native.get(ident)
    rid = str(raw_id if raw_id not in (None, "") else hexdigest(native))
    offset = (
        separation(scope["ra"], scope["dec"], a, d)
        if a is not None and d is not None
        else None
    )
    # VizieR adds _r for distance from the query position. It changes across
    # overlapping cones even when the original catalogue row is identical.
    # Preserve all scientific epoch, identifier and measurement fields.
    stable_row = {k: v for k, v in native.items() if k != "_r"}
    origin = f"{service['ivoid']}#{service['cap_index']}:{service['intf_index']}:{hexdigest(stable_row)}"
    return {
        "reported_position_status": "unknown"
        if offset is None
        else "inside_returned_cone"
        if offset <= scope["radius_arcsec"] + 1e-6
        else "outside_requested_cone",
        "obs_id": origin,
        "origin_id": origin,
        "source_identifier": rid if ident else None,
        "collection": service["res_title"],
        "obs_collection": service["res_title"],
        "service_url": service["url"],
        "query_url": query,
        "access_url": query,
        "access_format": "application/x-votable+xml",
        "access_kind": "service",
        "dataproduct_type": "measurements",
        "classification": "catalog",
        "protocol": "scs",
        "catalog_ivoid": service["ivoid"],
        "catalog_reference_url": service.get("reference_url"),
        "ra": a,
        "dec": d,
        "s_ra": a,
        "s_dec": d,
        "separation_arcsec": offset,
        "linked_resources": links,
        "data_links": [],
        "catalog_row": native,
        "result_votable_sha256": digest,
        "match_status": "Catalog cone match; association, units and observation content require validation.",
        "analyzed": False,
    }


def retrieve_cone(query, fetch, timeout):
    options = [query]
    u = urlsplit(query)
    if u.scheme == "http":
        options.insert(0, urlunsplit(("https", u.netloc, u.path, u.query, "")))
    # CDS publishes this mirror for the same VizieR table catalogue. Record
    # the selected endpoint and failures, preserving the IVOA registry entry.
    if u.hostname in (
        "vizier.cds.unistra.fr",
        "vizier.u-strasbg.fr",
    ) and u.path.startswith("/viz-bin/conesearch/"):
        options.append(
            urlunsplit(("https", "vizier.cfa.harvard.edu", u.path, u.query, ""))
        )
    attempts = []
    for endpoint in options:
        try:
            raw = fetch(endpoint, timeout)
            doc = ET.fromstring(raw)
            errors = [
                el
                for el in doc.iter()
                if localname(el) in ("PARAM", "INFO")
                and str(el.get("name") or el.get("ID") or "").lower() == "error"
            ]
            if errors:
                raise ArchiveError(
                    "Cone service error: "
                    + str(errors[0].get("value") or errors[0].text or "unspecified")
                )
            return raw, endpoint, attempts
        except (OSError, ArchiveError, ET.ParseError) as exc:
            attempts.append({"url": endpoint, "error": str(exc)[:260]})
    raise ArchiveError(" ; ".join(f"{v['url']}: {v['error']}" for v in attempts))


def inspect_service(
    path, cache, scope_id, key, service, scope, budget, timeout, fetch, refresh
):
    query = cone_url(service["url"], scope["ra"], scope["dec"], scope["radius_arcsec"])
    with closing(connect(path)) as db:
        hit = db.execute(
            "SELECT body FROM checks WHERE scope=? AND service=?", (scope_id, key)
        ).fetchone()
        state = json.loads(hit[0]) if hit and not refresh else {}
        row_cursor = state.get("cursor", 0)
        query = (
            state.get("query_url", query)
            if state.get("result_votable_sha256")
            else query
        )
        state.update(
            service_url=service["url"],
            query_url=query,
            name=service["res_title"],
            ivoid=service["ivoid"],
            attempts=state.get("attempts", 0) + 1,
            checked_at=time.time(),
        )
        try:
            if service["auth_only"]:
                state.update(
                    status="restricted",
                    error="Registry advertises an authenticated-only interface.",
                    rows=0,
                )
            else:
                sha = state.get("result_votable_sha256")
                if sha and (cache / (sha + ".vot")).exists():
                    raw = (cache / (sha + ".vot")).read_bytes()
                    if hashlib.sha256(raw).hexdigest() != sha:
                        raise ValueError("Cached VOTable changed since acquisition")
                else:
                    raw, query, attempts = retrieve_cone(query, fetch, timeout)
                    state.update(query_url=query, fetch_attempts=attempts)
                    sha = hashlib.sha256(raw).hexdigest()
                    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as f:
                        f.write(raw)
                        tmp = f.name
                    os.replace(tmp, cache / (sha + ".vot"))
                rows, fields, overflow, _ = read_votable(raw)
                if not hfield(
                    fields, "id_main", "meta.id;meta.main", "meta.main;meta.id"
                ) and not hfield(
                    fields,
                    "pos_eq_ra_main",
                    "pos.eq.ra;meta.main",
                    "meta.main;pos.eq.ra",
                ):
                    raise ArchiveError(
                        "Response is missing expected source ID and positional field metadata"
                    )
                chosen = rows[row_cursor : row_cursor + budget if budget else None]
                with db:
                    for row in chosen:
                        o = normalize(row, fields, service, query, sha, scope)
                        db.execute(
                            "INSERT OR REPLACE INTO rows VALUES(?,?,?,?)",
                            (
                                scope_id,
                                key,
                                hexdigest([o["obs_id"], row]),
                                json.dumps(o, allow_nan=False),
                            ),
                        )
                row_cursor += len(chosen)
                done = row_cursor >= len(rows)
                state.update(
                    status="complete" if done and not overflow else "partial",
                    cursor=row_cursor,
                    rows_received=len(rows),
                    rows=row_cursor,
                    fields=fields,
                    result_votable_sha256=sha,
                    truncated=bool(overflow),
                    provider_response_read=done,
                    error="Provider reported OVERFLOW; Simple Cone Search has no standard cursor. Repeat with smaller regions."
                    if overflow
                    else None
                    if done
                    else "Saved response contains further rows; continue with the same cache.",
                )
        except (OSError, ValueError, ET.ParseError, ArchiveError) as exc:
            state.update(status="unavailable", error=str(exc)[:500])
        with db:
            db.execute(
                "INSERT OR REPLACE INTO checks VALUES(?,?,?)",
                (scope_id, key, json.dumps(state)),
            )
        return state


def gather_observations(
    target,
    cache,
    *,
    radius_arcsec=5,
    max_services=8,
    max_seconds=None,
    max_rows_per_service=100,
    max_registry_resources=160,
    terms=None,
    timeout=20,
    page_size=80,
    concurrency=4,
    refresh=False,
    registries=REGISTRIES,
    include_observations=True,
    _fetch=fetch_bytes,
):
    """Discover/query CS catalogues. Limits apply to new services/rows per invocation; None removes that limit."""
    a, d = number(target.get("ra")), number(target.get("dec"))
    if (
        a is None
        or d is None
        or not 0 <= a < 360
        or not -90 <= d <= 90
        or not 0 < radius_arcsec <= 648000
    ):
        raise ValueError(
            "Require ICRS RA/Dec and a positive radius up to 648000 arcsec"
        )
    if max_services is not None and (
        not isinstance(max_services, int)
        or isinstance(max_services, bool)
        or max_services < 0
    ):
        raise ValueError("max_services must be a nonnegative integer or None")
    if max_seconds is not None and (
        number(max_seconds) is None or float(max_seconds) <= 0
    ):
        raise ValueError("max_seconds must be a finite positive duration")
    deadline = (
        time.monotonic() + float(max_seconds) if max_seconds is not None else None
    )

    def timed_fetch(url, timeout):
        if deadline is not None and time.monotonic() >= deadline:
            raise ArchiveError("Per-run deadline reached before the next request")
        return _fetch(url, timeout)

    for v in (
        max_rows_per_service,
        max_registry_resources,
        page_size,
        concurrency,
        timeout,
    ):
        if v is not None and (not isinstance(v, int) or v < 1):
            raise ValueError("Acquisition budgets must be positive integers or None")
    if page_size > 10000 or concurrency > 24:
        raise ValueError("Page size or concurrency exceeds the supported range")
    terms = requirements(terms)
    cache = Path(cache) / "vo-conesearch"
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / "state.sqlite"
    scope = {
        "ra": a,
        "dec": d,
        "radius_arcsec": radius_arcsec,
        "terms": list(terms),
        "frame": "ICRS",
        "standard": "Simple Cone Search",
        "standard_url": STANDARD,
    }
    with closing(connect(path)) as db:
        rid, reg, resources = catalog_registry(
            db,
            terms,
            max_registry_resources if max_services != 0 else 0,
            page_size,
            timeout,
            timed_fetch,
            refresh and max_services != 0,
            registries,
            deadline,
        )
        sid = hexdigest([rid, scope])
        if refresh and max_services != 0:
            with db:
                db.execute("DELETE FROM checks WHERE scope=?", (sid,))
                db.execute("DELETE FROM rows WHERE scope=?", (sid,))
        states = {
            k: json.loads(b)
            for k, b in db.execute(
                "SELECT service,body FROM checks WHERE scope=?", (sid,)
            )
        }
    pending = sorted(
        (
            k
            for k in resources
            if states.get(k, {}).get("status") not in ("complete", "restricted")
            and not states.get(k, {}).get("provider_response_read")
        ),
        key=lambda k: (states.get(k, {}).get("attempts", 0), k),
    )

    def run(k):
        if deadline is not None and time.monotonic() >= deadline:
            return k, states.get(
                k,
                {
                    "status": "pending",
                    "error": "Per-run deadline reached",
                    "service_url": resources[k]["url"],
                    "ivoid": resources[k]["ivoid"],
                    "name": resources[k]["res_title"],
                    "rows": 0,
                },
            )
        return k, inspect_service(
            path,
            cache,
            sid,
            k,
            resources[k],
            scope,
            max_rows_per_service,
            timeout,
            timed_fetch,
            refresh,
        )

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for k, v in pool.map(run, pending[:max_services]):
            states[k] = v
    with closing(connect(path)) as db:
        observations = (
            [
                json.loads(b)
                for k, b in db.execute(
                    "SELECT service,body FROM rows WHERE scope=? ORDER BY service,id",
                    (sid,),
                )
                if k in resources
            ]
            if include_observations
            else []
        )

        distinct_count = db.execute(
            "SELECT COUNT(*) FROM rows AS x JOIN resources r ON r.id=x.service AND r.request=? WHERE x.scope=?",
            (rid, sid),
        ).fetchone()[0]
    services = [
        states.get(
            k,
            {
                "service_url": r["url"],
                "ivoid": r["ivoid"],
                "name": r["res_title"],
                "status": "pending",
                "rows": 0,
                "error": "Service budget reached.",
            },
        )
        for k, r in resources.items()
    ]
    status = (
        "complete"
        if reg["status"] == "complete"
        and all(s["status"] == "complete" for s in services)
        else "partial"
    )
    return {
        "status": status,
        "scope": scope,
        "registry": reg,
        "services": services,
        "sources": [reg, *services],
        "observations": observations,
        "observation_count": distinct_count,
        "returned_catalog_rows_read": sum(s.get("rows", 0) for s in services),
        "cache_registry": rid,
        "cache_scope": sid,
        "requested_budgets": {
            "max_registry_resources": max_registry_resources,
            "max_seconds": max_seconds,
            "max_services": max_services,
            "max_rows_per_service": max_rows_per_service,
        },
        "cache": str(cache),
        "limits": [
            "Registry title and subject metadata determine selection. Unregistered, untagged and inaccessible catalogs can be absent.",
            "A completed service read covers its returned cone response. Some providers silently impose server-side row limits.",
            "Catalog positions, listed hyperlinks and nearby stars require source attribution and product inspection. These are not planetary detections.",
        ],
        "analyzed": False,
    }


def iter_observations(report):
    """Stream accumulated catalog rows from the normalized local evidence cache."""
    with closing(connect(Path(report["cache"]) / "state.sqlite")) as db:
        for (body,) in db.execute(
            "SELECT x.body FROM rows x JOIN resources r ON r.id=x.service AND r.request=? WHERE x.scope=? ORDER BY x.service,x.id",
            (report["cache_registry"], report["cache_scope"]),
        ):
            yield json.loads(body)


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--ra", type=float, required=True)
    p.add_argument("--dec", type=float, required=True)
    p.add_argument("--radius-arcsec", type=float, default=5)
    p.add_argument(
        "--term",
        action="append",
        help="catalogue title/subject fragment; use a single quoted * for every registered standard SCS interface",
    )
    p.add_argument("--cache", type=Path, default=Path("science-cache"))
    p.add_argument("--out", type=Path)
    p.add_argument("--max-services", type=int, default=8)
    p.add_argument("--max-rows-per-service", type=int, default=100)
    p.add_argument("--max-registry-resources", type=int, default=160)
    p.add_argument(
        "--max-seconds",
        type=float,
        help="soft acquisition deadline; in-flight HTTP requests can finish later",
    )
    p.add_argument("--timeout", type=int, default=20)
    p.add_argument("--refresh", action="store_true")
    a = p.parse_args()
    r = gather_observations(
        {"ra": a.ra, "dec": a.dec},
        a.cache,
        radius_arcsec=a.radius_arcsec,
        terms=a.term,
        max_services=a.max_services,
        max_rows_per_service=a.max_rows_per_service,
        max_registry_resources=a.max_registry_resources,
        timeout=a.timeout,
        max_seconds=a.max_seconds,
        refresh=a.refresh,
    )
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(r, indent=2))
        print(
            f"{r['status']}; {len(r['services'])} services; {len(r['observations'])} catalogue rows; {a.out}"
        )
    else:
        print(json.dumps(r, indent=2))


if __name__ == "__main__":
    main()
