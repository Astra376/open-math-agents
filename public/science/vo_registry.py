#!/usr/bin/env python3
"""Discover sky-overlapping public observation metadata through RegTAP, ObsCore and DataLink.

No measurements are downloaded. Service discovery and observing dates are open-ended
unless explicit limits are supplied. SQLite checkpoints retain source-specific
errors, page boundaries and public metadata for a subsequent invocation.
"""

import argparse
import hashlib
import io
import ipaddress
import json
import math
import re
import sqlite3
import time
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

REGISTRIES = (
    "https://dc.g-vo.org/tap",
    "https://registry.euro-vo.org/regtap/tap",
    "https://vao.stsci.edu/RegTAP/TapService.aspx",
)
FALLBACK = (
    "https://mast.stsci.edu/vo-tap/api/v0.1/caom",
    "https://ws.cadc-ccda.hia-iha.nrc-cnrc.gc.ca/argus",
    "https://archive.eso.org/tap_obs",
    "https://almascience.eso.org/tap",
    "https://irsa.ipac.caltech.edu/TAP",
    "https://dc.g-vo.org/tap",
)
AXES = (
    "obs_publisher_did",
    "obs_id",
    "access_url",
    "t_min",
    "t_max",
    "em_min",
    "em_max",
)
NUMERIC_AXES = {"t_min", "t_max", "em_min", "em_max"}
METADATA_TTL = 7 * 86400
PROTOCOLS = {
    "RegTAP": "https://www.ivoa.net/documents/RegTAP/",
    "ObsCore": "https://www.ivoa.net/documents/ObsCore/",
    "DataLink": "https://www.ivoa.net/documents/DataLink/",
}


class ArchiveError(RuntimeError):
    pass


def checked_url(value):
    u = urlsplit(str(value or "").strip())
    host = (u.hostname or "").strip(".").lower()
    if (
        u.scheme not in ("https", "http")
        or not host
        or u.username
        or u.password
        or any(ord(c) < 32 for c in str(value))
    ):
        raise ArchiveError("Unsupported access URL")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if (
        address is not None
        and not address.is_global
        or host in ("localhost", "localhost.localdomain")
        or host.endswith((".localhost", ".local", ".internal"))
        or "." not in host
        and address is None
    ):
        raise ArchiveError("Non-public endpoint")
    return urlunsplit((u.scheme, u.netloc, u.path, u.query, ""))


class PublicRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(
            req, fp, code, msg, headers, checked_url(newurl)
        )


def fetch_bytes(url, timeout):
    """Fetch metadata only, without browser credentials, cookies or desk authentication."""
    opener = build_opener(PublicRedirects())
    req = Request(
        checked_url(url),
        headers={
            "User-Agent": "Open-Exoplanet-Agents/VO-archive-inventory",
            "Accept": "application/x-votable+xml, text/xml, */*;q=0.2",
        },
    )
    try:
        with opener.open(req, timeout=timeout) as reply:
            raw = reply.read(48_000_001)
    except HTTPError as e:
        body = e.read(30_000)
        try:
            read_votable(body)
        except ArchiveError as reason:
            if "QUERY_STATUS" in str(reason):
                raise ArchiveError(f"HTTP {e.code}: {reason}") from e
        raise ArchiveError(f"HTTP {e.code} from {urlsplit(url).netloc}") from e
    except OSError as e:
        raise ArchiveError(str(e)) from e
    if len(raw) > 48_000_000:
        raise ArchiveError("Metadata response exceeded 48 MB; reduce the row page size")
    return raw


def base_url(raw):
    q = urlsplit(checked_url(raw))
    path = q.path.rstrip("/")
    if path.lower().endswith(("/sync", "/async")):
        path = path.rsplit("/", 1)[0]
    return urlunsplit((q.scheme, q.netloc.lower(), path, q.query, ""))


def tap_url(service, sql, limit, fmt):
    u = urlsplit(base_url(service))
    args = dict(parse_qsl(u.query, keep_blank_values=True))
    args.update(
        REQUEST="doQuery", LANG="ADQL", FORMAT=fmt, MAXREC=str(limit), QUERY=sql
    )
    return urlunsplit(
        (u.scheme, u.netloc, u.path.rstrip("/") + "/sync", urlencode(args), "")
    )


def localname(el):
    return el.tag.rsplit("}", 1)[-1]


def json_value(v):
    if v is None or getattr(v, "mask", False) is True:
        return None
    if isinstance(v, bytes):
        return v.decode("utf8", "replace")
    if hasattr(v, "tolist"):
        return json_value(v.tolist())
    if isinstance(v, (tuple, list)):
        return [json_value(k) for k in v]
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, (str, int, float, bool)):
        return v
    return str(v)


def fields_meta(table):
    return [
        {
            k: el.get(k)
            for k in ("name", "ID", "datatype", "arraysize", "unit", "ucd", "utype")
            if el.get(k)
        }
        for el in table
        if localname(el) == "FIELD"
    ]


def scalar(text, field):
    if text is None or text == "":
        return None
    kind = field.get("datatype", "")
    if field.get("arraysize") and kind not in ("char", "unicodeChar"):
        return text
    try:
        if kind in ("float", "double"):
            return json_value(float(text))
        if kind in ("short", "int", "long", "unsignedByte"):
            return int(text)
        if kind == "boolean":
            return text.lower() in ("1", "true", "t")
    except (ValueError, OverflowError):
        return text
    return text


def read_votable(raw):
    try:
        doc = ET.fromstring(raw)
    except ET.ParseError as e:
        raise ArchiveError("Invalid VOTable XML") from e
    if localname(doc) != "VOTABLE":
        raise ArchiveError("Expected an IVOA VOTable metadata response")
    results = next(
        (
            r
            for r in doc.iter()
            if localname(r) == "RESOURCE" and r.get("type", "").lower() == "results"
        ),
        doc,
    )
    statuses = [
        (x.get("value", "").upper(), " ".join("".join(x.itertext()).split())[:500])
        for x in results.iter()
        if localname(x) == "INFO" and x.get("name", "").upper() == "QUERY_STATUS"
    ]
    for v, msg in statuses:
        if v == "ERROR":
            raise ArchiveError("QUERY_STATUS ERROR: " + msg)
    table = next((el for el in results.iter() if localname(el) == "TABLE"), None)
    if table is None:
        raise ArchiveError("No result table in the VOTable")
    fields = fields_meta(table)
    names = [str(f.get("name") or f.get("ID") or "").lower() for f in fields]
    data = next((x for x in table.iter() if localname(x) == "TABLEDATA"), None)
    if data is not None:
        rows = [
            dict(zip(names, (scalar(cell.text, f) for cell, f in zip(tr, fields))))
            for tr in data
            if localname(tr) == "TR"
        ]
    elif any(localname(el) in ("BINARY", "BINARY2", "FITS") for el in table.iter()):
        if any(
            localname(el) == "STREAM" and any(k.endswith("href") for k in el.attrib)
            for el in table.iter()
        ):
            raise ArchiveError(
                "An external VOTable binary stream requires manual retrieval"
            )
        try:
            from astropy.io.votable import parse as parse_votable

            parsed = parse_votable(io.BytesIO(raw), verify="ignore").get_first_table()
            rows = [
                {
                    k: json_value(row[col])
                    for k, col in zip(names, parsed.array.dtype.names)
                }
                for row in parsed.array
            ]
        except (ImportError, ValueError, TypeError, OSError) as e:
            raise ArchiveError(
                "Cannot decode the VOTable binary table: " + str(e)
            ) from e
    else:
        rows = []
    descriptors = []
    for el in doc.iter():
        if (
            localname(el) != "RESOURCE"
            or "adhoc:service" not in el.get("utype", "").lower()
        ):
            continue
        details = {"id": el.get("ID"), "parameters": []}
        for child in el:
            if localname(child) == "PARAM":
                details[str(child.get("name", "")).lower()] = child.get("value")
            if (
                localname(child) == "GROUP"
                and child.get("name", "").lower() == "inputparams"
            ):
                details["parameters"] = [
                    {
                        k: v
                        for k, v in c.attrib.items()
                        if k
                        in (
                            "name",
                            "ref",
                            "value",
                            "unit",
                            "datatype",
                            "xtype",
                            "arraysize",
                        )
                    }
                    for c in child
                    if localname(c) == "PARAM"
                ]
        descriptors.append(details)
    return rows, fields, any(v == "OVERFLOW" for v, _ in statuses), descriptors


def tap_format(service, sql, limit, fetch, timeout):
    for fmt in ("votable/td", "votable"):
        url = tap_url(service, sql, limit, fmt)
        try:
            rows, fields, overflow, _ = read_votable(fetch(url, timeout))
            return rows, fields, overflow, url
        except (OSError, ArchiveError) as e:
            if fmt == "votable/td" and re.search(
                "format|votable/td|HTTP (406|415)", str(e), re.IGNORECASE
            ):
                continue
            raise
    raise ArchiveError("No supported VOTable serialization")


def tap(service, sql, limit, fetch, timeout):
    # Some historical registry entries still advertise HTTP after a move to HTTPS.
    if service.startswith("http://"):
        try:
            return tap_format("https://" + service[7:], sql, limit, fetch, timeout)
        except (OSError, ArchiveError) as exc:
            if "QUERY_STATUS" in str(exc):
                raise
    return tap_format(service, sql, limit, fetch, timeout)


def quote(v):
    return "'" + str(v).replace("'", "''") + "'"


def query_registry(endpoint, fetch, timeout, page_size, tagged=False):
    """Keyset pagination handles registries with an administrative MAXREC below our page size."""
    urls = []
    queries = []
    after = ""
    while True:
        guard = (" AND i.access_url>" + quote(after)) if after else ""
        extra = (
            " AND c.ivoid IN (SELECT ivoid FROM rr.res_detail WHERE detail_xpath='/capability/dataModel/@ivo-id' AND detail_value LIKE 'ivo://ivoa.net/std/obscore%')"
            if tagged
            else ""
        )
        sql = (
            f"SELECT DISTINCT TOP {page_size + 1} i.access_url FROM rr.capability AS c JOIN rr.interface AS i ON c.ivoid=i.ivoid AND c.cap_index=i.cap_index WHERE c.standard_id LIKE 'ivo://ivoa.net/std/tap%' AND i.access_url IS NOT NULL"
            + extra
            + guard
            + " ORDER BY i.access_url"
        )
        rows, fields, overflow, url = tap(endpoint, sql, page_size + 1, fetch, timeout)
        queries.append(url)
        if not any(str(f.get("name", "")).lower() == "access_url" for f in fields):
            raise ArchiveError("RegTAP returned an unexpected schema")
        vals = [r["access_url"] for r in rows if r.get("access_url")]
        urls.extend(vals)
        if not overflow and len(rows) < page_size + 1:
            break
        if not vals or vals[-1] == after:
            raise ArchiveError("RegTAP pagination did not advance")
        after = vals[-1]
    return urls, queries


def registry_services(db, fetch, timeout, refresh, page_size):
    saved = db.execute("SELECT body FROM memo WHERE id='registry'").fetchone()
    previous = json.loads(saved[0]) if saved else None
    if previous and not refresh and time.time() - previous["at"] < METADATA_TTL:
        return {**previous, "cache_hit": True}
    errors = []
    for name in REGISTRIES:
        try:
            urls, pages = query_registry(name, fetch, timeout, page_size)
            public = {}
            discarded = []
            for v in urls:
                try:
                    public.setdefault(base_url(v), False)
                except (ValueError, ArchiveError):
                    discarded.append(str(v))
            if not public:
                raise ArchiveError("RegTAP yielded no usable public TAP endpoints")
            try:
                tagged, extra = query_registry(name, fetch, timeout, page_size, True)
                for v in tagged:
                    try:
                        public[base_url(v)] = True
                    except (ValueError, ArchiveError):
                        pass
                pages += extra
            except (OSError, ValueError, ArchiveError) as e:
                errors.append(
                    {
                        "service_url": name,
                        "step": "optional ObsCore priority metadata",
                        "error": str(e),
                    }
                )
            result = {
                "status": "complete",
                "at": time.time(),
                "registry_url": name,
                "pages": pages,
                "attempts": errors,
                "discarded_nonpublic": discarded,
                "endpoints": public,
                "cache_hit": False,
            }
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO memo VALUES('registry',?)",
                    (json.dumps(result),),
                )
            return result
        except (OSError, ValueError, ArchiveError) as e:
            errors.append(
                {"service_url": name, "step": "service discovery", "error": str(e)}
            )
    fallback = dict(previous["endpoints"]) if previous else {}
    for v in FALLBACK:
        fallback.setdefault(v, True)
    return {
        "status": "partial",
        "at": time.time(),
        "registry_url": None,
        "pages": [],
        "attempts": errors,
        "endpoints": fallback,
        "fallback": "last complete registry plus known endpoints"
        if previous
        else "known endpoints only",
        "cache_hit": False,
    }


def database(path):
    db = sqlite3.connect(path, timeout=45)
    db.execute("PRAGMA busy_timeout=45000")
    return db


def setup(path):
    with database(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
        CREATE TABLE IF NOT EXISTS memo(id TEXT PRIMARY KEY,body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS service(scope TEXT,endpoint TEXT,body TEXT NOT NULL,PRIMARY KEY(scope,endpoint));
        CREATE TABLE IF NOT EXISTS scan_lock(scope TEXT,endpoint TEXT,owner TEXT,expires REAL,PRIMARY KEY(scope,endpoint));
        CREATE TABLE IF NOT EXISTS observation(scope TEXT,endpoint TEXT,id TEXT,body TEXT NOT NULL,PRIMARY KEY(scope,endpoint,id));
        """)
    db.close()


def fingerprint(item):
    return hashlib.sha256(
        json.dumps(
            item, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
    ).hexdigest()


def number(v):
    try:
        n = float(v)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None


def separation(a, d, b, e):
    if b is None or e is None:
        return None
    a, d, b, e = map(math.radians, (a, d, b, e))
    x = (
        math.sin((d - e) / 2) ** 2
        + math.cos(d) * math.cos(e) * math.sin((a - b) / 2) ** 2
    )
    return 3600 * math.degrees(2 * math.asin(math.sqrt(min(1, max(0, x)))))


def filters(scope, mode):
    ra, dec, r = scope["ra"], scope["dec"], scope["radius_arcsec"] / 3600
    circle = f"CIRCLE('ICRS',{ra:.10f},{dec:.10f},{r:.12f})"
    if mode == "footprint":
        where = [f"1=INTERSECTS(s_region,{circle})"]
    elif mode == "center_covered":
        where = [f"1=CONTAINS(POINT('ICRS',{ra:.10f},{dec:.10f}),s_region)"]
    else:
        # Numeric constraints also work on archives with no spatial functions.
        # The returned rectangle is clipped to the exact sphere in scan_pages.
        where = [f"s_dec>={max(-90, dec - r):.12f}", f"s_dec<={min(90, dec + r):.12f}"]
        if abs(dec) + r < 90:
            width = math.degrees(
                math.asin(
                    min(1, math.sin(math.radians(r)) / math.cos(math.radians(dec)))
                )
            )
            low, high = (ra - width) % 360, (ra + width) % 360
            where.append(
                f"(s_ra>={low:.12f} AND s_ra<={high:.12f})"
                if low <= high
                else f"(s_ra>={low:.12f} OR s_ra<={high:.12f})"
            )
        if mode == "null_region":
            where.append("s_region IS NULL")
    if scope["start_mjd"] is not None:
        where.append(f"t_max>={scope['start_mjd']}")
    if scope["end_mjd"] is not None:
        where.append(f"t_min<={scope['end_mjd']}")
    if scope["product_types"]:
        where.append(
            "dataproduct_type IN ("
            + ",".join(quote(x) for x in scope["product_types"])
            + ")"
        )
    return where


def literal(axis, value):
    if axis in NUMERIC_AXES:
        n = number(value)
        if n is None:
            raise ArchiveError("Invalid numeric key in archive row")
        return repr(n)
    return quote(value)


def query_page(service, scope, state, limit, fetch, timeout):
    if not state.get("quick_probe_done"):
        sql = f"SELECT TOP {limit + 1} * FROM ivoa.obscore WHERE " + " AND ".join(
            filters(scope, state.get("secondary_stage") or state["spatial_coverage"])
        )
        rows, fields, overflow, url = tap(service, sql, limit + 1, fetch, timeout)
        return rows, fields, overflow or len(rows) > limit, url, "__probe__"
    node = state["stack"][-1]
    axis = AXES[node["level"]] if node["level"] < len(AXES) else None
    conditions = (
        filters(scope, state.get("secondary_stage") or state["spatial_coverage"])
        + node["guard"]
    )
    if axis:
        conditions.append(
            axis + (" IS NOT NULL" if node["part"] == "values" else " IS NULL")
        )
        if node["after"] is not None:
            conditions.append(axis + ">" + literal(axis, node["after"]))
    order = " ORDER BY " + axis if axis and node["part"] == "values" else ""
    sql = (
        f"SELECT TOP {limit + 1} * FROM ivoa.obscore WHERE "
        + " AND ".join(conditions)
        + order
    )
    rows, fields, overflow, url = tap(service, sql, limit + 1, fetch, timeout)
    return rows, fields, overflow or len(rows) > limit, url, axis


def child(node, guard):
    return {
        "level": node["level"] + 1,
        "guard": node["guard"] + [guard],
        "part": "values",
        "after": None,
    }


def consume(rows, more, axis, stack, limit):
    """Partition a full boundary group on a secondary key, including null groups.

    An unorderable final tie is explicitly incomplete rather than skipped.
    """
    node = stack[-1]
    if not more:
        if axis and node["part"] == "values":
            node.update(part="null", after=None)
        else:
            stack.pop()
        return rows
    if not axis:
        raise ArchiveError(
            "Row ceiling within an indistinguishable ObsCore key group; reduce the spatial/time window"
        )
    if node["part"] == "null":
        stack.pop()
        stack.append(child(node, axis + " IS NULL"))
        return []
    if not rows:
        raise ArchiveError("Service indicated OVERFLOW without any row")
    last = rows[-1].get(axis)
    if last is None:
        raise ArchiveError("Service returned a null key from a non-null page")
    prefix = [r for r in rows if r.get(axis) != last]
    if prefix:
        marker = prefix[-1].get(axis)
        if marker == node["after"]:
            raise ArchiveError("Observation pagination stalled")
        node["after"] = marker
        return prefix[:limit]
    if last == node["after"]:
        raise ArchiveError("Observation pagination repeated a boundary")
    node["after"] = last
    stack.append(child(node, axis + "=" + literal(axis, last)))
    return []


def asset_kind(url, fmt):
    fmt = str(fmt or "").lower()
    if not url:
        return "metadata_only"
    if "datalink" in fmt:
        return "datalink"
    if "html" in fmt:
        return "service"
    if not fmt:
        return "unclassified"
    return "direct"


def normalize(row, endpoint, scope):
    r = dict(row)
    ra, dec = number(r.get("s_ra")), number(r.get("s_dec"))
    sep = separation(scope["ra"], scope["dec"], ra, dec)
    url = r.get("access_url")
    if url:
        try:
            url = checked_url(urljoin(endpoint + "/", str(url)))
        except (ValueError, ArchiveError):
            url = None
    fmt = r.get("access_format")

    def known(v):
        return (
            None
            if v is None or str(v).strip().lower() in ("", "none", "null", "nan")
            else v
        )

    r.update(
        service_url=endpoint,
        facility=known(r.get("facility_name")),
        instrument=known(r.get("instrument_name")),
        collection=r.get("obs_collection"),
        publisher_did=r.get("obs_publisher_did"),
        ra=ra,
        dec=dec,
        time_min_mjd=number(r.get("t_min")),
        time_max_mjd=number(r.get("t_max")),
        wavelength_min_m=number(r.get("em_min")),
        wavelength_max_m=number(r.get("em_max")),
        data_rights=str(
            r.get("data_rights") or r.get("datarights") or "unknown"
        ).lower(),
        access_url=url,
        access_kind=asset_kind(url, fmt),
        separation_arcsec=None if sep is None else round(sep, 6),
        match_status="sky-footprint query; host identity unverified",
        analyzed=False,
        data_links=[],
    )
    return r


def datalink(row, fetch, timeout):
    if not row.get("access_url"):
        raise ArchiveError("Missing DataLink access URL")
    url = row["access_url"]
    u = urlsplit(url)
    args = dict(parse_qsl(u.query, keep_blank_values=True))
    if (
        not any(k.lower() == "id" for k in args)
        and (u.path.rstrip("/").endswith(("/links", "/datalink", "/dlget")) or not args)
        and row.get("publisher_did")
    ):
        args["ID"] = row["publisher_did"]
        url = urlunsplit((u.scheme, u.netloc, u.path, urlencode(args), ""))
    rows, fields, overflow, desc = read_votable(fetch(url, timeout))
    if not {"id", "semantics"} <= {str(f.get("name", "")).lower() for f in fields}:
        raise ArchiveError("Unexpected DataLink response schema")
    links = []
    for r in rows:
        link = r.get("access_url")
        if link:
            try:
                link = checked_url(urljoin(url, link))
            except (ValueError, ArchiveError):
                link = None
        links.append(
            {
                "id": r.get("id"),
                "url": link,
                "semantics": r.get("semantics"),
                "description": r.get("description"),
                "content_type": r.get("content_type"),
                "content_length": r.get("content_length"),
                "service_def": r.get("service_def"),
                "error_message": r.get("error_message"),
                "service_url": url,
                "analyzed": False,
            }
        )
    return {
        "data_links": links,
        "service_descriptors": desc,
        "datalink_url": url,
        "datalink_status": "partial"
        if overflow or any(x["error_message"] for x in links)
        else "complete",
    }


def save(db, scope_id, endpoint, state, new=()):
    with db:
        for key, value in new:
            cur = db.execute(
                "INSERT OR IGNORE INTO observation VALUES(?,?,?,?)",
                (
                    scope_id,
                    endpoint,
                    key,
                    json.dumps(value, ensure_ascii=False, separators=(",", ":")),
                ),
            )
            state["rows"] += cur.rowcount
        db.execute(
            "INSERT OR REPLACE INTO service VALUES(?,?,?)",
            (scope_id, endpoint, json.dumps(state, separators=(",", ":"))),
        )


def initial():
    return {
        "status": "pending",
        "rows": 0,
        "pages": 0,
        "attempts": 0,
        "error": None,
        "truncated": False,
        "spatial_coverage": "footprint",
        "stack": [{"level": 0, "guard": [], "part": "values", "after": None}],
        "fields": [],
        "last_query": None,
    }


def human_state(url, s):
    return {
        "service_url": url,
        **{k: v for k, v in s.items() if k != "stack"},
        "resume_pending": bool(s.get("stack")),
    }


def service_scan(
    path,
    scope_id,
    endpoint,
    scope,
    old,
    limit,
    page_size,
    timeout,
    fetch,
    expand,
    deadline,
):
    db = database(path)
    owner = uuid.uuid4().hex
    ttl = max(300.0, timeout * 12.0)
    now = time.time()
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM scan_lock WHERE expires < ?", (now,))
            stored = db.execute(
                "SELECT body FROM service WHERE scope=? AND endpoint=?",
                (scope_id, endpoint),
            ).fetchone()
            state = json.loads(stored[0]) if stored else dict(old)
            if state["status"] in ("complete", "unsupported"):
                return state
            acquired = db.execute(
                "INSERT OR IGNORE INTO scan_lock VALUES(?,?,?,?)",
                (scope_id, endpoint, owner, now + ttl),
            ).rowcount
            if not acquired:
                return {
                    **state,
                    "error": "A concurrent worker is scanning this service; committed checkpoints are available.",
                }

        def renew():
            with db:
                retained = db.execute(
                    "UPDATE scan_lock SET expires=? WHERE scope=? AND endpoint=? AND owner=?",
                    (time.time() + ttl, scope_id, endpoint, owner),
                ).rowcount
            if not retained:
                raise ArchiveError("A different worker resumed this expired scan")

        return scan_pages(
            db,
            scope_id,
            endpoint,
            scope,
            state,
            limit,
            page_size,
            timeout,
            fetch,
            expand,
            deadline,
            renew,
        )
    finally:
        with db:
            db.execute(
                "DELETE FROM scan_lock WHERE scope=? AND endpoint=? AND owner=?",
                (scope_id, endpoint, owner),
            )
        db.close()


def pending_links(db, scope_id, endpoint):
    after = ""
    while True:
        rows = db.execute(
            "SELECT id,body FROM observation WHERE scope=? AND endpoint=? AND id>? AND json_extract(body,'$.datalink_status') IN ('pending','partial','unavailable') ORDER BY id LIMIT 64",
            (scope_id, endpoint, after),
        ).fetchall()
        if not rows:
            return
        after = rows[-1][0]
        yield from rows


def scan_pages(
    db,
    scope_id,
    endpoint,
    scope,
    state,
    limit,
    page_size,
    timeout,
    fetch,
    expand,
    deadline,
    renew,
):
    state["attempts"] += 1
    state.update(status="partial", error=None, truncated=False)
    added = 0
    table_known = bool(state.get("fields"))
    try:
        while state["stack"]:
            renew()
            if deadline is not None and time.monotonic() >= deadline:
                state.update(error="Run time budget reached", truncated=True)
                break
            if limit is not None and added >= limit:
                state.update(error="Per-run row budget reached", truncated=True)
                break
            count = min(page_size, limit - added) if limit is not None else page_size
            try:
                rows, fields, more, url, axis = query_page(
                    endpoint, scope, state, count, fetch, timeout
                )
            except (ArchiveError, OSError, ValueError) as err:
                message = str(err)
                if (
                    not table_known
                    and "obscore" in message.lower()
                    and re.search(
                        r"(unknown table|table.*does not exist|table.*not found|no such table|unresolved table|unknown relation|invalid object name|table name could not be found)",
                        message,
                        re.IGNORECASE,
                    )
                ):
                    state.update(
                        status="unsupported",
                        error="Archive reports no ivoa.obscore table: " + message[:350],
                        stack=[],
                    )
                    break
                if (
                    re.search(
                        r"INTERSECTS|CONTAINS|geometr|s_region|function.*not|not implemented|timed? ?out|time.?out|HTTP 500|unsupported (?:function|feature)",
                        message,
                        re.IGNORECASE,
                    )
                    and state["pages"] == 0
                    and state["spatial_coverage"] != "centers_only"
                ):
                    state.setdefault("spatial_attempts", []).append(
                        {"mode": state["spatial_coverage"], "error": message[:400]}
                    )
                    state["spatial_coverage"] = (
                        "center_covered"
                        if state["spatial_coverage"] == "footprint"
                        else "centers_only"
                    )
                    continue
                raise
            header = {str(f.get("name", "")).lower() for f in fields}
            if not {"obs_id", "obs_publisher_did", "access_url"} <= header:
                raise ArchiveError("Archive did not return the ObsCore result schema")
            table_known = True
            state.update(last_query=url, fields=fields, pages=state["pages"] + 1)
            if axis == "__probe__":
                state["quick_probe_done"] = True
                # Most sky/service pairs are sparse. This avoids sorting an entire
                # remote archive just to establish that a search is empty.
                accepted = rows[:count]
                if not more:
                    state["stack"] = []
            else:
                accepted = consume(rows, more, axis, state["stack"], count)
            new = []
            for native in accepted:
                row = normalize(native, endpoint, scope)
                if (state.get("secondary_stage") or state["spatial_coverage"]) in (
                    "null_region",
                    "centers_only",
                ):
                    separation_arcsec = row["separation_arcsec"]
                    if (
                        separation_arcsec is None
                        or separation_arcsec > scope["radius_arcsec"] + 1e-6
                    ):
                        continue
                row["datalink_status"] = (
                    "pending"
                    if row["access_kind"] == "datalink"
                    and expand
                    and row["data_rights"]
                    not in ("secure", "proprietary", "restricted")
                    else "restricted"
                    if row["access_kind"] == "datalink"
                    and row["data_rights"] in ("secure", "proprietary", "restricted")
                    else "not_requested"
                    if row["access_kind"] == "datalink"
                    else "not_applicable"
                )
                new.append((fingerprint(native), row))
            added += len(accepted)
            if (
                not state["stack"]
                and not state.get("secondary_stage")
                and state["spatial_coverage"] in ("footprint", "center_covered")
            ):
                # Geometrically unknown footprints still have searchable sky positions.
                state["secondary_stage"] = (
                    "null_region"
                    if state["spatial_coverage"] == "footprint"
                    else "centers_only"
                )
                state["quick_probe_done"] = False
                state["stack"] = initial()["stack"]
            renew()
            save(db, scope_id, endpoint, state, new)
        if expand:
            for key, raw in pending_links(db, scope_id, endpoint):
                if deadline is not None and time.monotonic() >= deadline:
                    break
                renew()
                row = json.loads(raw)
                try:
                    row.update(datalink(row, fetch, timeout))
                except (ArchiveError, OSError, ValueError) as e:
                    row.update(
                        datalink_status="unavailable", datalink_error=str(e)[:400]
                    )
                renew()
                with db:
                    db.execute(
                        "UPDATE observation SET body=? WHERE scope=? AND endpoint=? AND id=?",
                        (json.dumps(row), scope_id, endpoint, key),
                    )
        unresolved = db.execute(
            "SELECT count(*) FROM observation WHERE scope=? AND endpoint=? AND json_extract(body,'$.datalink_status') IN ('pending','partial','unavailable')",
            (scope_id, endpoint),
        ).fetchone()[0]
        state["unresolved_datalinks"] = unresolved
        if state["status"] != "unsupported" and not state["stack"]:
            if state["spatial_coverage"] != "footprint":
                state.update(
                    status="partial",
                    error="Service provided limited footprint geometry",
                )
            elif unresolved:
                state.update(
                    status="partial", error="DataLink expansion remains incomplete"
                )
            else:
                state.update(status="complete", error=None)
    except (ArchiveError, OSError, ValueError) as err:
        state.update(
            status="partial" if table_known else "unavailable",
            error=str(err)[:600],
            truncated=True,
        )
    finally:
        renew()
        state["last_attempt"] = time.time()
        save(db, scope_id, endpoint, state)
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
    page_size=250,
    expand_datalinks=True,
    start_mjd=None,
    end_mjd=None,
    product_types=None,
    service_urls=None,
    max_seconds=None,
    refresh=False,
    include_observations=True,
    _fetch=fetch_bytes,
):
    """Collect public metadata for a stellar position or an un-catalogued sky cell.

    Budgets apply to new work this invocation. Calling again with the same cache
    continues pending services and row cursors. Observations are cumulative. To
    start a fresh snapshot after new archive releases pass refresh=True.
    """
    ra, dec = number(target.get("ra")), number(target.get("dec"))
    if ra is None or dec is None or not (0 <= ra < 360 and -90 <= dec <= 90):
        raise ValueError("Provide a finite ICRS position in degrees")
    if not 0 < float(radius_arcsec) <= 648000:
        raise ValueError("radius_arcsec must be >0 and <=180 degrees")
    if (
        not 1 <= int(page_size) <= 10000
        or not 1 <= int(concurrency) <= 24
        or not 0 < float(timeout) <= 240
    ):
        raise ValueError("Invalid pagination, concurrency or timeout")
    for name, budget in (
        ("max_services", max_services),
        ("max_rows_per_service", max_rows_per_service),
    ):
        if budget is not None and (
            isinstance(budget, bool)
            or int(budget) != budget
            or budget < (0 if name == "max_services" else 1)
        ):
            raise ValueError(f"Invalid {name} budget")
    if max_seconds is not None and not float(max_seconds) > 0:
        raise ValueError("max_seconds must be positive")
    if (start_mjd is not None and number(start_mjd) is None) or (
        end_mjd is not None and number(end_mjd) is None
    ):
        raise ValueError("MJD bounds must be finite")
    lo, hi = number(start_mjd), number(end_mjd)
    if lo is not None and hi is not None and hi < lo:
        raise ValueError("The end MJD precedes the start")
    if isinstance(product_types, str):
        product_types = [product_types]
    types = sorted({str(v).lower().strip() for v in product_types or []})
    if any(not re.fullmatch(r"[a-z][a-z0-9_-]{0,40}", s) for s in types):
        raise ValueError("Invalid ObsCore data product type")
    scope = {
        "ra": ra,
        "dec": dec,
        "radius_arcsec": float(radius_arcsec),
        "start_mjd": lo,
        "end_mjd": hi,
        "product_types": types,
        "expand_datalinks": bool(expand_datalinks),
        "protocol": "RegTAP / ObsCore / DataLink",
        "match": "spatial overlap",
        "hosting": "publicly exposed metadata; access rights are recorded per observation",
    }
    if isinstance(service_urls, str):
        service_urls = [service_urls]
    explicit = (
        sorted({base_url(v) for v in service_urls})
        if service_urls is not None
        else None
    )
    scope["service_selection"] = (
        "explicit endpoints"
        if explicit is not None
        else "all registered TAP endpoints, including endpoints without a declared ObsCore model"
    )
    scope_id = fingerprint({**scope, "explicit": explicit, "schema_version": 1})
    dest = Path(cache)
    path = (
        dest
        if dest.suffix.lower() in (".sqlite", ".sqlite3", ".db")
        else dest / "vo-registry.sqlite3"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    setup(path)
    deadline = time.monotonic() + max_seconds if max_seconds is not None else None
    with database(path) as db:
        if explicit is None:
            registry = registry_services(db, _fetch, timeout, refresh, page_size)
        else:
            registry = {
                "status": "explicit",
                "at": time.time(),
                "registry_url": None,
                "endpoints": {url: True for url in explicit},
                "attempts": [],
                "pages": [],
                "cache_hit": False,
            }
        services = registry["endpoints"]
        if refresh:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute(
                    "SELECT 1 FROM scan_lock WHERE scope=? AND expires>=? LIMIT 1",
                    (scope_id, time.time()),
                ).fetchone():
                    raise ArchiveError(
                        "A worker is scanning this sky selection. Refresh after the scan completes."
                    )
                db.execute("DELETE FROM observation WHERE scope=?", (scope_id,))
                db.execute("DELETE FROM service WHERE scope=?", (scope_id,))
        found = {
            u: json.loads(b)
            for u, b in db.execute(
                "SELECT endpoint,body FROM service WHERE scope=?", (scope_id,)
            )
        }
    db.close()
    states = {u: found.get(u, initial()) for u in services}
    todo = [
        u for u, s in states.items() if s["status"] not in ("complete", "unsupported")
    ]
    # Untouched archives precede retries; tier a registry-declared ObsCore service
    # first within each round without ever dropping an unadvertised TAP endpoint.
    todo.sort(key=lambda u: (states[u].get("attempts", 0), not services[u], u))
    if max_services is not None:
        todo = todo[:max_services]

    def run(url):
        if deadline is not None and time.monotonic() >= deadline:
            return url, states[url]
        return url, service_scan(
            path,
            scope_id,
            url,
            scope,
            states[url],
            max_rows_per_service,
            page_size,
            timeout,
            _fetch,
            expand_datalinks,
            deadline,
        )

    with ThreadPoolExecutor(max_workers=int(concurrency)) as pool:
        for url, state in pool.map(run, todo):
            states[url] = state
    observations = []
    with database(path) as db:
        if include_observations:
            for u, b in db.execute(
                "SELECT endpoint,body FROM observation WHERE scope=? ORDER BY endpoint,id",
                (scope_id,),
            ):
                if u in services:
                    observations.append(json.loads(b))
    db.close()
    reports = [
        human_state(u, states[u])
        for u in sorted(services, key=lambda v: (not services[v], v))
    ]
    counts = {
        k: sum(1 for s in reports if s["status"] == k)
        for k in ("complete", "partial", "unavailable", "unsupported", "pending")
    }
    status = (
        "complete"
        if registry["status"] in ("complete", "explicit")
        and all(r["status"] in ("complete", "unsupported") for r in reports)
        else "partial"
    )
    if reports and counts["unavailable"] == len(reports) and not observations:
        status = "unavailable"
    return {
        "status": status,
        "scope": scope,
        "registry": registry,
        "services": reports,
        "service_counts": counts,
        "observations": observations,
        "observation_count": sum(s.get("rows", 0) for s in reports),
        "cache": {
            "path": str(path),
            "scope_id": scope_id,
            "resume": "Call with the same scope and cache to continue. Use refresh for a new archive snapshot.",
        },
        "requested_budgets": {
            "max_services": max_services,
            "max_rows_per_service": max_rows_per_service,
            "max_seconds": max_seconds,
        },
        "standards": PROTOCOLS,
        "analyzed": False,
    }


def iter_observations(report, service_urls=None):
    """Stream cumulative normalized metadata for the returned scope from its cache."""
    ref = report["cache"]
    allowed = set(report["registry"]["endpoints"])
    if service_urls is not None:
        if isinstance(service_urls, str):
            service_urls = [service_urls]
        allowed.intersection_update(base_url(v) for v in service_urls)
    conn = database(ref["path"])
    try:
        for endpoint, body in conn.execute(
            "SELECT endpoint,body FROM observation WHERE scope=? ORDER BY endpoint,id",
            (ref["scope_id"],),
        ):
            if endpoint in allowed:
                yield json.loads(body)
    finally:
        conn.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ra", type=float, required=True)
    p.add_argument("--dec", type=float, required=True)
    p.add_argument("--radius-arcsec", type=float, default=5)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument(
        "--service",
        action="append",
        help="Explicit TAP base URL; repeat to scope a test",
    )
    p.add_argument("--max-services", type=int)
    p.add_argument("--max-rows-per-service", type=int)
    p.add_argument("--timeout", type=float, default=20)
    p.add_argument("--max-seconds", type=float)
    p.add_argument("--concurrency", type=int, default=6)
    p.add_argument("--page-size", type=int, default=250)
    p.add_argument("--start-mjd", type=float)
    p.add_argument("--end-mjd", type=float)
    p.add_argument("--type", action="append", dest="types")
    p.add_argument("--no-datalinks", action="store_true")
    p.add_argument("--summary-only", action="store_true")
    p.add_argument("--refresh", action="store_true")
    p.add_argument("--output", type=Path)
    a = p.parse_args()
    result = gather_observations(
        {"ra": a.ra, "dec": a.dec},
        a.cache,
        radius_arcsec=a.radius_arcsec,
        service_urls=a.service,
        max_services=a.max_services,
        max_rows_per_service=a.max_rows_per_service,
        timeout=a.timeout,
        max_seconds=a.max_seconds,
        concurrency=a.concurrency,
        page_size=a.page_size,
        start_mjd=a.start_mjd,
        end_mjd=a.end_mjd,
        product_types=a.types,
        expand_datalinks=not a.no_datalinks,
        include_observations=not a.summary_only,
        refresh=a.refresh,
    )
    if a.output:
        a.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
