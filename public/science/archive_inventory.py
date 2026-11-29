#!/usr/bin/env python3
"""Find public MAST stellar light curves across dates, missions, cadences and reductions.

The archive identifies observations; the source FITS headers and timestamps must
still be checked before scientific use. A position-only neighbour is never
automatically combined with the assigned star. Requires only the Python stdlib.
"""

import argparse
import csv
import io
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

MAST_TAP = "https://mast.stsci.edu/vo-tap/api/v0.1/caom/sync"
MAST_API = "https://mast.stsci.edu/api/v0/invoke"
VIZIER = "https://vizier.cfa.harvard.edu/viz-bin/asu-tsv"
SIMBAD = "https://simbad.cfa.harvard.edu/simbad/sim-tap/sync"
ANCHOR_DISTANCE = 5.0
NEARBY_RADIUS = 8.0
MISSIONS = {"TIC": "TESS", "KIC": "Kepler", "EPIC": "K2"}
NAMES = {"TESS": "TIC", "Kepler": "KIC", "K2": "EPIC"}
SEGMENTS = {"TESS": "sector", "Kepler": "quarter", "K2": "campaign"}
CATALOG = re.compile(r"^(TIC|KIC|EPIC)[ -]*(\d+)$", re.IGNORECASE)


def finite(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def distance(ra, dec, other_ra, other_dec):
    values = [finite(v) for v in (ra, dec, other_ra, other_dec)]
    if any(v is None for v in values):
        return None
    a, d, b, e = map(math.radians, values)
    h = (
        math.sin((d - e) / 2) ** 2
        + math.cos(d) * math.cos(e) * math.sin((a - b) / 2) ** 2
    )
    return math.degrees(2 * math.asin(math.sqrt(min(1, max(0, h))))) * 3600


def request_bytes(url, timeout):
    req = Request(
        url, headers={"User-Agent": "Open-Exoplanet-Agents/archive-inventory/1"}
    )
    try:
        with urlopen(req, timeout=timeout) as response:
            payload = response.read(48_000_001)
    except (OSError, TimeoutError, HTTPError, URLError) as exc:
        raise ValueError(str(exc)) from exc
    if len(payload) > 48_000_000:
        raise ValueError("Archive response exceeded the transfer budget")
    return payload.decode("utf-8-sig")


class InventorySource:
    def __init__(self, name, timeout, fetch):
        self.info = {"name": name, "status": "complete", "queries": [], "rows": 0}
        self.timeout = timeout
        self.fetch = fetch

    def body(self, url):
        self.info["queries"].append(url)
        return self.fetch(url, self.timeout)

    def failed(self, exc):
        self.info["status"] = "partial" if self.info["rows"] else "unavailable"
        self.info.setdefault("errors", []).append(str(exc)[:350])

    def truncated(self):
        self.info["status"] = "partial"
        self.info["truncated"] = True


def quoted(text):
    return "'" + str(text).replace("'", "''") + "'"


def tap(source, endpoint, sql, columns, limit):
    url = (
        endpoint
        + "?"
        + urlencode(
            {
                "REQUEST": "doQuery",
                "LANG": "ADQL",
                "FORMAT": "csv",
                "MAXREC": limit + 1,
                "QUERY": sql,
            }
        )
    )
    reader = csv.DictReader(io.StringIO(source.body(url)))
    if not set(columns) <= set(reader.fieldnames or []):
        raise ValueError("Archive TAP did not return the required columns")
    rows = list(reader)
    if len(rows) > limit:
        source.truncated()
    result = rows[:limit]
    source.info["rows"] += len(result)
    return result


def mast(source, service, params, limit):
    result = []
    page, pages = 1, 1
    while page <= pages and len(result) < limit:
        size = min(limit, 2000)
        query = {
            "service": service,
            "params": params,
            "format": "json",
            "pagesize": size,
            "page": page,
        }
        doc = json.loads(
            source.body(
                MAST_API
                + "?"
                + urlencode({"request": json.dumps(query, separators=(",", ":"))})
            )
        )
        if doc.get("status") != "COMPLETE" or not isinstance(doc.get("data"), list):
            raise ValueError(doc.get("msg") or "Incomplete MAST response")
        paging = doc.get("paging") or {}
        chunk = doc["data"]
        pages = int(paging.get("pagesFiltered") or 1)
        if page > 1 and (int(paging.get("page") or page) != page or not chunk):
            raise ValueError("MAST returned an inconsistent page")
        if not paging and len(chunk) >= size:
            source.truncated()
        result.extend(chunk)
        page += 1
    if page <= pages or len(result) > limit:
        source.truncated()
    result = result[:limit]
    source.info["rows"] += len(result)
    return result


def vizier(source, table, columns, filters):
    cap = 80
    url = (
        VIZIER
        + "?"
        + urlencode(
            {
                "-source": table,
                "-out": ",".join(columns),
                "-out.max": cap + 1,
                **filters,
            }
        )
    )
    text = source.body(url)
    if "#Name: " + table not in text or re.search(
        r"^#(?:INFO|ERROR)[^\n]*\b(?:error|fatal)\b", text, re.MULTILINE | re.IGNORECASE
    ):
        raise ValueError("Catalog returned an error or unexpected VizieR table")
    if not all("#Column\t" + col + "\t" in text for col in columns):
        raise ValueError("VizieR catalog schema changed")
    lines = [
        line for line in text.splitlines() if line.strip() and not line.startswith("#")
    ]
    if not lines:
        return []
    header = lines[0].split("\t")
    if header != columns or len(lines) < 3 or not lines[2].startswith("---"):
        raise ValueError("Unexpected VizieR TSV layout")
    rows = [
        dict(zip(header, [v.strip() for v in line.split("\t")])) for line in lines[3:]
    ]
    if len(rows) > cap:
        source.truncated()
    source.info["rows"] += min(len(rows), cap)
    return rows[:cap]


def observed_k2_ids(source, column, value):
    """MAST's final K2 target catalog includes 2MASS IDs for its observed apertures."""
    params = {
        "action": "Search",
        column: value,
        "outputformat": "CSV",
        "selectedColumnsCsv": "ktc_k2_id,twomass,sci_ra,sci_dec",
        "max_records": 81,
    }
    payload = source.body(
        "https://archive.stsci.edu/k2/data_search/search.php?" + urlencode(params)
    )
    if payload.strip().lower() == "no rows found":
        return []
    rows = csv.DictReader(io.StringIO(payload))
    if rows.fieldnames != ["K2 ID", "2MASS ID", "RA (J2000)", "Dec (J2000)"]:
        raise ValueError("Unexpected MAST K2 cross-identifier table")
    unique = {}
    count = 0
    for row in rows:
        # The classic search result has one data-types row after the CSV header.
        if row["K2 ID"] == "integer":
            continue
        count += 1
        if not row["K2 ID"].isdigit():
            raise ValueError("Invalid K2 ID")
        if (row["K2 ID"] if column == "ktc_k2_id" else row["2MASS ID"]) != value:
            raise ValueError(
                "K2 lookup returned a row outside the exact identifier filter"
            )

        def angle(raw, hours):
            parts = [float(n) for n in raw.split()]
            if len(parts) != 3:
                raise ValueError("K2 position has unknown format")
            deg = abs(parts[0]) + parts[1] / 60 + parts[2] / 3600
            return (
                deg * (15 if hours else 1) * (-1 if raw.strip().startswith("-") else 1)
            )

        key = (row["K2 ID"], row["2MASS ID"])
        unique[key] = {
            "ID": key[0],
            "2MASS": key[1],
            "RAJ2000": angle(row["RA (J2000)"], True),
            "DEJ2000": angle(row["Dec (J2000)"], False),
        }
    if count >= 81:
        source.truncated()
    source.info["rows"] += count
    return list(unique.values())


def catalog_id(value):
    hit = CATALOG.fullmatch(str(value or "").strip())
    return hit[1].upper() + " " + str(int(hit[2])) if hit else None


def resolve_identity(target, timeout, fetch):
    primary = next(
        (
            x
            for key in ("catalog_id", "name", "id")
            if (x := catalog_id(target.get(key)))
        ),
        None,
    )
    ra, dec = finite(target.get("ra")), finite(target.get("dec"))
    ids = {primary: "assignment catalog ID"} if primary else {}
    evidence = []
    nearby = []
    sources = []

    def source(name):
        s = InventorySource(name, timeout, fetch)
        sources.append(s)
        return s

    def accept(key, why):
        if not key:
            return
        prefix = key.split()[0]
        existing = [k for k in ids if k.startswith(prefix + " ")]
        if existing and key not in existing:
            nearby.append(
                {
                    "id": key,
                    "reason": "conflicting catalog identity",
                    "match_method": why,
                }
            )
            return
        if key not in ids:
            ids[key] = why

    if not primary:
        name = str(target.get("catalog_id") or target.get("name") or "").strip()
        if name and len(name) < 100:
            s = source("SIMBAD exact object identifiers")
            sql = (
                "SELECT i.id FROM ident AS a JOIN ident AS i ON a.oidref=i.oidref WHERE a.id="
                + quoted(name)
            )
            try:
                aliases = {}
                for row in tap(s, SIMBAD, sql, ["id"], 1000):
                    ident = catalog_id(row["id"])
                    if ident:
                        aliases.setdefault(ident.split()[0], set()).add(ident)
                for values in aliases.values():
                    if len(values) == 1 and not s.info.get("truncated"):
                        accept(next(iter(values)), "SIMBAD exact object identifier")
                    else:
                        nearby.extend(
                            {
                                "id": v,
                                "reason": "multiple SIMBAD aliases in same catalog",
                            }
                            for v in sorted(values)
                        )
            except (OSError, ValueError) as err:
                s.failed(err)
    has_pos = ra is not None and dec is not None and 0 <= ra < 360 and -90 <= dec <= 90
    epics = []
    tic_rows = []
    two_mass = ""
    epic_cols = ["ID", "2MASS", "RAJ2000", "DEJ2000"]
    if has_pos:
        s = source("VizieR EPIC positions and 2MASS IDs")
        try:
            epics = vizier(
                s,
                "IV/34/epic",
                epic_cols,
                {"-c": f"{ra:.9f} {dec:.9f}", "-c.rs": NEARBY_RADIUS},
            )
        except (OSError, ValueError) as err:
            s.failed(err)
    epic = next((k.split()[1] for k in ids if k.startswith("EPIC ")), None)
    if epic:
        anchored = [r for r in epics if r["ID"] == epic]
        if not anchored:
            s = source("VizieR exact EPIC identifier")
            try:
                anchored = vizier(s, "IV/34/epic", epic_cols, {"ID": epic})
            except (OSError, ValueError) as err:
                s.failed(err)
        if not anchored:
            s = source("MAST observed K2 exact EPIC cross-ID")
            try:
                anchored = observed_k2_ids(s, "ktc_k2_id", epic)
            except (OSError, ValueError) as err:
                s.failed(err)
        if len(anchored) == 1 and anchored[0]["ID"] == epic:
            sep = distance(ra, dec, anchored[0]["RAJ2000"], anchored[0]["DEJ2000"])
            if sep is None or sep <= ANCHOR_DISTANCE:
                two_mass = anchored[0]["2MASS"].strip()
                evidence.append(
                    {
                        "id": "EPIC " + epic,
                        "twomass": two_mass,
                        "separation_arcsec": sep,
                    }
                )
    anchor = next((k for k in ids if k.startswith(("TIC ", "KIC "))), None)
    if anchor or two_mass:
        s = source("MAST TIC exact cross-identifiers")
        key, value = (
            ("TWOMASS", two_mass)
            if not anchor
            else ({"TIC": "ID", "KIC": "KIC"}[anchor.split()[0]], anchor.split()[1])
        )
        try:
            options = mast(
                s,
                "Mast.Catalogs.Filtered.Tic",
                {
                    "columns": "ID,ra,dec,TWOMASS,GAIA,KIC",
                    "filters": [{"paramName": key, "values": [value]}],
                },
                50,
            )
            eligible = [
                r
                for r in options
                if str(r.get(key) or "").strip() == value
                and (
                    not has_pos
                    or (
                        distance(ra, dec, r.get("ra"), r.get("dec")) is not None
                        and distance(ra, dec, r.get("ra"), r.get("dec"))
                        <= ANCHOR_DISTANCE
                    )
                )
            ]
            if len(eligible) == 1 and not s.info.get("truncated"):
                r = eligible[0]
                tid = "TIC " + str(r["ID"])
                accept(tid, f"TIC catalog exact {key} cross-ID")
                if r.get("KIC"):
                    accept(
                        catalog_id("KIC " + str(r["KIC"])), "TIC catalog KIC cross-ID"
                    )
                two_mass = str(r.get("TWOMASS") or two_mass).strip()
                if r.get("GAIA"):
                    accept(
                        "Gaia DR2 " + str(r["GAIA"]), "TIC catalog Gaia DR2 cross-ID"
                    )
                evidence.append(
                    {
                        "id": tid,
                        "twomass": two_mass,
                        "separation_arcsec": distance(
                            ra, dec, r.get("ra"), r.get("dec")
                        ),
                    }
                )
            else:
                nearby.extend(
                    {
                        "id": "TIC " + str(r["ID"]),
                        "reason": "ambiguous cross-ID or inconsistent position",
                        "separation_arcsec": distance(
                            ra, dec, r.get("ra"), r.get("dec")
                        ),
                    }
                    for r in options
                )
        except (OSError, ValueError) as err:
            s.failed(err)
    if two_mass and not epic and not any(row.get("2MASS") == two_mass for row in epics):
        s = source("MAST observed K2 exact 2MASS cross-ID")
        try:
            epics += observed_k2_ids(s, "twomass", two_mass)
        except (OSError, ValueError) as err:
            s.failed(err)
    matched = [
        r
        for r in epics
        if two_mass
        and r.get("2MASS") == two_mass
        and (
            not has_pos
            or distance(ra, dec, r["RAJ2000"], r["DEJ2000"]) is not None
            and distance(ra, dec, r["RAJ2000"], r["DEJ2000"]) <= ANCHOR_DISTANCE
        )
    ]
    if len(matched) == 1 and not any(
        s.info.get("truncated")
        for s in sources
        if s.info["name"].startswith(("VizieR", "MAST observed K2"))
    ):
        accept("EPIC " + matched[0]["ID"], "shared 2MASS catalog identifier")
    for row in epics:
        key = "EPIC " + row["ID"]
        if key not in ids:
            nearby.append(
                {
                    "id": key,
                    "reason": "position only or ambiguous 2MASS ID",
                    "separation_arcsec": distance(
                        ra, dec, row["RAJ2000"], row["DEJ2000"]
                    ),
                }
            )
    if has_pos:
        s = source("VizieR TIC local neighbour check")
        try:
            tic_rows = vizier(
                s,
                "IV/39/tic82",
                ["TIC", "RAJ2000", "DEJ2000"],
                {"-c": f"{ra:.9f} {dec:.9f}", "-c.rs": NEARBY_RADIUS},
            )
        except (OSError, ValueError) as err:
            s.failed(err)
        for r in tic_rows:
            key = "TIC " + r["TIC"]
            if key not in ids:
                nearby.append(
                    {
                        "id": key,
                        "reason": "positional candidate only",
                        "separation_arcsec": distance(
                            ra, dec, r["RAJ2000"], r["DEJ2000"]
                        ),
                    }
                )
    return ids, evidence, nearby, [s.info for s in sources]


def mast_names(ids):
    names = {}
    for key in ids:
        prefix, number = key.split(" ", 1)
        if prefix == "Gaia":
            number = key.split()[-1]
            forms = [number, "Gaia DR2 " + number, "GAIA DR2 " + number]
        elif prefix in MISSIONS:
            forms = [key, number]
            if prefix in ("KIC", "EPIC"):
                forms.append(("kplr" if prefix == "KIC" else "ktwo") + number.zfill(9))
        else:
            continue
        for name in forms:
            names.setdefault(name.lower(), []).append(key)
    return names


def observation_host(row, names, ids, target):
    mission = {"TESS": "TESS", "KEPLER": "Kepler", "K2": "K2"}.get(
        (row.get("project") or row["obs_collection"]).upper()
    )
    if not mission:
        return None, None
    candidates = names.get(row["target_name"].lower().strip(), [])
    key = next((k for k in candidates if k.startswith(NAMES[mission] + " ")), None)
    if (
        not key
        and mission == "TESS"
        and (
            row["target_name"].lower().startswith("gaia dr2 ")
            or row["provenance_name"].upper() == "CDIPS"
        )
        and any(k.startswith("Gaia DR2 ") for k in candidates)
    ):
        key = next((k for k in ids if k.startswith("TIC ")), None)
    if not key:
        return None, None
    sep = distance(target.get("ra"), target.get("dec"), row["s_ra"], row["s_dec"])
    if sep is not None and sep > ANCHOR_DISTANCE:
        return None, {
            "id": key,
            "obs_id": row["obs_id"],
            "separation_arcsec": round(sep, 4),
            "reason": "observation center conflicts with catalog position",
        }
    return (mission, key, sep), None


def lightcurve(product, obs, host):
    mission, key, sep = host
    filename = product.get("productFilename") or ""
    lower = filename.lower()
    uri = product.get("dataURI") or ""
    if not re.fullmatch(r"[a-z0-9._+-]+\.fits(?:\.gz)?", lower):
        return None
    group = (product.get("productSubGroupDescription") or "").upper()
    desc = product.get("description") or ""
    if (product.get("dataRights") or "PUBLIC") != "PUBLIC" or (
        product.get("productType") or "SCIENCE"
    ) != "SCIENCE":
        return None
    is_lc = (
        group in {"LC", "LLC", "SLC", "LCTYPE", "LC_FAST"}
        or bool(
            re.search(
                r"(?:[._-](?:llc|slc|lc|lc_fast)|-lc|[-_]cor-filt-inp)\.fits(?:\.gz)?$",
                lower,
            )
        )
        or bool(re.search(r"light[ -]?curve", desc, re.IGNORECASE))
    )
    if not is_lc or any(
        x in lower for x in ("_dvt.", "_tpf.", "_tp.", "_ffic.", "_targ.", "_dvm.")
    ):
        return None
    if uri.startswith("mast:"):
        url = "https://mast.stsci.edu/api/v0.1/Download/file?" + urlencode({"uri": uri})
    elif urlsplit(uri).hostname in ("archive.stsci.edu", "mast.stsci.edu") and urlsplit(
        uri
    ).scheme in ("http", "https"):
        url = "https:" + uri.split(":", 1)[1]
    else:
        return None
    if uri.lower().split("/")[-1] != lower:
        return None
    # Prevent a mission bundle or an overlapping aperture from changing stellar identity.
    match = re.search(r"^tess\d+-s\d+-(\d+)-|^kplr(\d+)-|^ktwo(\d+)-", lower)
    if match and int(next(g for g in match.groups() if g)) != int(key.split()[1]):
        return None
    source = obs["provenance_name"] or product.get("project") or mission
    seg = (
        int(obs["sequence_number"])
        if re.fullmatch(r"\d+", obs.get("sequence_number") or "")
        else None
    )
    if mission == "Kepler":
        m = re.search(r"\bQ(\d+)\b", desc, re.IGNORECASE)
        if m:
            seg = int(m[1])
    else:
        m = re.search(r"(?:[-_]s(\d{4})(?:[-_])|-c(\d+)[-_])", lower)
        if m:
            seg = int(next(g for g in m.groups() if g))
    # Compound K2 campaign parts 101/102 and 111/112 are not separated by a new pointing.
    exposure_segment = (
        seg // 10 if mission == "K2" and seg in (101, 102, 111, 112) else seg
    )
    group_id = (
        mission + ":" + SEGMENTS[mission] + ":" + str(exposure_segment)
        if seg is not None
        else mission + ":mixed-or-unknown"
    )
    return {
        "url": url,
        "uri": uri,
        "filename": filename,
        "mission": mission,
        "pipeline": source,
        "segment": seg,
        "segment_type": SEGMENTS[mission],
        "expected_target": key,
        "cadence_seconds": finite(obs.get("t_exptime")),
        "exposure_group": group_id,
        "start_mjd": finite(obs.get("t_min")),
        "end_mjd": finite(obs.get("t_max")),
        "time_bounds_scope": "archive observation (may enclose several files)",
        "obs_id": obs["obs_id"],
        "obsid": str(obs["obsid"]),
        "ra": finite(obs.get("s_ra")),
        "dec": finite(obs.get("s_dec")),
        "separation_arcsec": None if sep is None else round(sep, 5),
        "size_bytes": product.get("size"),
        "reader_hint": source,
        "reader_supported": source.upper() in FORMATS,
        "followup_guidance": KEPSEISMIC_NOTE
        if source.upper() == "KEPSEISMIC"
        else None,
        "independence_scope": "shared mission segment"
        if seg is not None
        else "overlaps unspecified mission segments",
        "independent_reduction": False,
    }


def discover_products(target, *, timeout=35, max_rows=20000, _fetch=request_bytes):
    """Return archive products, identity evidence, quarantined neighbours and query provenance."""
    if not 1 <= int(max_rows) <= 100000:
        raise ValueError("max_rows must be 1..100000")
    if not 0 < float(timeout) <= 180:
        raise ValueError("timeout must be positive and at most 180 seconds")
    ids, evidence, nearby, sources = resolve_identity(target, timeout, _fetch)
    names = mast_names(ids)
    result = {
        "status": "unavailable",
        "as_of": datetime.now(timezone.utc).isoformat(),  # noqa: UP017 (Python 3.10)
        "catalog_ids": ids,
        "identity_evidence": evidence,
        "products": [],
        "nearby": nearby,
        "sources": sources,
        "scope": "Public target-matched timeseries FITS for TESS, Kepler and K2 at MAST, including HLSP reductions. No observing-date restriction. Position-only associations are excluded.",
    }
    if not names:
        return result
    obs_source = InventorySource(
        "MAST public time-series observations", timeout, _fetch
    )
    sources.append(obs_source.info)
    columns = "obsid,obs_collection,obs_id,target_name,project,provenance_name,sequence_number,s_ra,s_dec,t_min,t_max,t_exptime,dataurl"
    # Query the stored forms directly; avoid a table-wide case-conversion scan on the archive.
    keys = {k for k in names}
    keys.update(ids)
    for k in ids:
        if k.startswith("Gaia DR2"):
            keys.add("GAIA DR2 " + k.split()[-1])
    sql = (
        f"SELECT TOP {max_rows + 1} {columns} FROM dbo.ObsPointing WHERE dataproduct_type='timeseries' AND datarights='PUBLIC' AND target_name IN ("
        + ",".join(quoted(v) for v in sorted(keys))
        + ")"
    )
    try:
        observations = tap(obs_source, MAST_TAP, sql, columns.split(","), max_rows)
    except (OSError, ValueError) as err:
        obs_source.failed(err)
        return result
    matched = {}
    for row in observations:
        host, conflict = observation_host(row, names, ids, target)
        if host:
            matched[str(row["obsid"])] = (row, host)
        if conflict:
            nearby.append(conflict)
    products = {}

    def add(pd, obs, host):
        entry = lightcurve(pd, obs, host)
        if entry:
            entry["match_method"] = ids[host[1]]
            products.setdefault((entry["filename"].lower(), entry["mission"]), entry)

    # Preserve declared public FITS even if a subsequent grouped product-list request fails.
    for obs, host in matched.values():
        uri = obs.get("dataurl") or ""
        if uri.startswith("mast:"):
            add({"dataURI": uri, "productFilename": uri.rsplit("/", 1)[-1]}, obs, host)
    obsids = sorted(matched)

    def batch(keys):
        source = InventorySource(
            "MAST science products " + keys[0] + "…" + keys[-1], timeout, _fetch
        )
        try:
            rows = mast(
                source, "Mast.Caom.Products", {"obsid": ",".join(keys)}, max_rows
            )
        except (OSError, ValueError) as err:
            source.failed(err)
            rows = []
        return source.info, rows

    blocks = [obsids[i : i + 30] for i in range(0, len(obsids), 30)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for info, rows in pool.map(batch, blocks):
            sources.append(info)
            for pd in rows:
                parent = str(pd.get("parent_obsid") or pd.get("obsID") or "")
                if parent in matched:
                    obs, host = matched[parent]
                    entry = lightcurve(pd, obs, host)
                    if entry:
                        entry["match_method"] = ids[host[1]]
                        # Product metadata wins over the observation's primary-product fallback.
                        products[(entry["filename"].lower(), entry["mission"])] = entry
    all_products = sorted(
        products.values(),
        key=lambda x: (
            x["mission"],
            x["segment"] if x["segment"] is not None else -1,
            x["pipeline"],
            x["filename"],
        ),
    )
    if len(all_products) > max_rows:
        obs_source.truncated()
    result["products"] = all_products[:max_rows]
    result["status"] = (
        "complete" if all(s["status"] == "complete" for s in sources) else "partial"
    )
    return result


# Per-pipeline times, brightness and spacecraft/pipeline quality fields.
# Only formats verified against actual public products are enrolled.
KEPSEISMIC_NOTE = "High-pass asteroseismic reduction with interpolated gaps; use original Kepler measurements for transits. Retain for stellar variability review."
FORMATS = {
    "SPOC": ("TIME", "PDCSAP_FLUX", "PDCSAP_FLUX_ERR", ("QUALITY",)),
    "TESS-SPOC": ("TIME", "PDCSAP_FLUX", "PDCSAP_FLUX_ERR", ("QUALITY",)),
    "KEPLER": ("TIME", "PDCSAP_FLUX", "PDCSAP_FLUX_ERR", ("SAP_QUALITY",)),
    "K2": ("TIME", "PDCSAP_FLUX", "PDCSAP_FLUX_ERR", ("SAP_QUALITY",)),
    "QLP": ("TIME", "KSPSAP_FLUX", "KSPSAP_FLUX_ERR", ("QUALITY",)),
    "TGLC": ("TIME", "CAL_PSF_FLUX", None, ("TESS_FLAGS", "TGLC_FLAGS")),
    "GSFC-ELEANOR-LITE": ("TIME", "CORR_FLUX", None, ("QUALITY",)),
    "TASOC": ("TIME", "FLUX_CORR", "FLUX_CORR_ERR", ("QUALITY", "PIXEL_QUALITY")),
    "TARS": ("TIME", "FLUX", None, ()),
    "CDIPS": ("TMID_BJD", "PCA1", None, ("IRQ1",)),
    "EVEREST": ("TIME", "FLUX", None, ("QUALITY",)),
    "K2SFF": ("T", "FCOR", None, ("MOVING",)),
    "K2SC": ("TIME", "FLUX", "ERROR", ("QUALITY", "MFLAGS")),
}


def read_product(path, product, target):
    """Return (BJD_TDB, linear flux, error or None, quality or None), metadata.

    Reads exactly one reduction/aperture. Unknown formats, timing conventions or
    discrepant object IDs raise ValueError and should be recorded as skipped.
    """
    import numpy as np
    from astropy.io import fits

    pipeline = str(product.get("reader_hint") or product.get("pipeline") or "").upper()
    if pipeline == "KEPSEISMIC":
        raise ValueError(
            "No verified automatic transit reader for KEPSEISMIC. " + KEPSEISMIC_NOTE
        )
    if pipeline not in FORMATS:
        raise ValueError(
            f"No verified automatic FITS reader for {pipeline or 'unknown pipeline'}"
        )
    expected = catalog_id(product.get("expected_target"))
    assigned = next(
        (a for k in ("catalog_id", "id", "name") if (a := catalog_id(target.get(k)))),
        None,
    )
    if not expected:
        raise ValueError("Missing verified target identity on the archive product")
    if assigned and assigned.split()[0] == expected.split()[0] and assigned != expected:
        raise ValueError("Archive host conflicts with the assignment catalog ID")
    if expected != assigned and not product.get("match_method"):
        raise ValueError("Cross-mission product lacks a documented identity match")
    mission = product.get("mission")
    if mission != MISSIONS[expected.split()[0]]:
        raise ValueError("Archive mission and target identifier namespace disagree")
    tc, fc, ec, flags = FORMATS[pipeline]
    with fits.open(path, memmap=False) as hdus:
        if pipeline == "QLP":
            # MIT renamed the detrended optimum-aperture series in the v02 release.
            qlp_columns = {
                str(c).upper()
                for hdu in hdus
                if getattr(hdu, "columns", None) is not None
                for c in hdu.columns.names
            }
            if fc not in qlp_columns and {"DET_FLUX", "DET_FLUX_ERR"} <= qlp_columns:
                fc, ec = "DET_FLUX", "DET_FLUX_ERR"
        tables = [
            h
            for h in hdus
            if getattr(h, "columns", None) is not None
            and tc in {str(c).upper() for c in h.columns.names}
            and fc in {str(c).upper() for c in h.columns.names}
        ]
        if pipeline == "K2SFF":
            tables = [h for h in tables if h.name.upper() == "BESTAPER"]
        if pipeline == "K2SC":
            tables = [h for h in tables if h.name.upper() == "PDC"]
        if len(tables) != 1:
            raise ValueError(
                f"{pipeline} file has no unique supported light-curve table/aperture"
            )
        hdu = tables[0]
        h = hdus[0].header.copy()
        h.update(hdu.header)
        names = {str(n).upper(): n for n in hdu.columns.names}
        identifiers = set()
        for keyword in ("OBJECT", "HLSPTARG"):
            identity = catalog_id(h.get(keyword))
            if identity and identity.split()[0] == expected.split()[0]:
                identifiers.add(identity)
        keys = {
            "TESS": ("TICID", "TIC_ID"),
            "Kepler": ("KEPLERID",),
            "K2": ("KEPLERID", "EPIC", "EPICID"),
        }[mission]
        for keyword in keys:
            value = str(h.get(keyword) or "").strip()
            if value.isdigit():
                identifiers.add(NAMES[mission] + " " + str(int(value)))
        if identifiers != {expected}:
            raise ValueError(
                f"FITS identity disagrees with {expected} or is missing: {sorted(identifiers)}"
            )
        if mission == "Kepler" and (
            "CAMPAIGN" in h or str(h.get("MISSION", "")).upper() == "K2"
        ):
            raise ValueError(
                "FITS header identifies a K2 campaign rather than a Kepler quarter"
            )
        sep = distance(
            target.get("ra"),
            target.get("dec"),
            h.get("RA_OBJ", h.get("RA_TARG")),
            h.get("DEC_OBJ", h.get("DEC_TARG")),
        )
        if sep is not None and sep > ANCHOR_DISTANCE:
            raise ValueError(
                f"FITS astrometry differs from the assignment by {sep:.2f} arcsec"
            )
        segment_key = {"TESS": "SECTOR", "K2": "CAMPAIGN", "Kepler": "QUARTER"}[mission]
        segment = finite(h.get(segment_key))

        def parent_segment(n):
            return n // 10 if mission == "K2" and n in (101, 102, 111, 112) else n

        if (
            segment is not None
            and product.get("segment") is not None
            and parent_segment(int(segment)) != parent_segment(int(product["segment"]))
        ):
            raise ValueError(
                "FITS observing segment conflicts with the archive metadata"
            )
        if str(h.get("TIMESYS", "")).upper() != "TDB":
            raise ValueError(f"{pipeline} header does not affirm the TDB time scale")
        timeunit = (
            str(h.get("TIMEUNIT") or hdu.columns[names[tc]].unit or "").strip().lower()
        )
        if timeunit not in {"day", "days", "d"} and not (
            "bjd" in timeunit and ("day" in timeunit or "245" in timeunit)
        ):
            raise ValueError(f"Unverified time unit {timeunit!r} in {pipeline} product")
        reference = finite(h.get("BJDREFI"))
        if reference is None:
            raise ValueError("FITS file does not declare its BJD origin")
        reference += float(h.get("BJDREFF", h.get("BJDREFR", 0)))
        timezero = float(h.get("TIMEZERO", 0))

        def array(key):
            return np.array(hdu.data[names[key]], dtype=float, copy=True)

        t = array(tc) + reference + timezero
        flux = array(fc)
        err = array(ec) if ec and ec in names else None
        if (
            t.ndim != 1
            or flux.shape != t.shape
            or (err is not None and err.shape != t.shape)
        ):
            raise ValueError("FITS table does not contain scalar times and fluxes")
        dates = t[np.isfinite(t)]
        if not len(dates) or min(dates) < 2400000 or max(dates) > 2600000:
            raise ValueError(
                "FITS timestamps do not resolve to full barycentric Julian dates"
            )
        quality = np.zeros(len(t), dtype=np.int16) if flags else None
        for flag in flags:
            if flag not in names:
                raise ValueError(f"Expected quality column {flag} is missing")
            v = np.asarray(hdu.data[names[flag]])
            if v.shape != t.shape:
                raise ValueError("Invalid FITS quality column shape")
            bad = (
                (np.char.upper(np.char.strip(v.astype("U"))) != "G")
                if pipeline == "CDIPS"
                else (v != 0)
            )
            quality[bad] = 1
        transform = "linear flux"
        if pipeline == "TASOC":
            if str(hdu.columns[names[fc]].unit).lower() != "ppm":
                raise ValueError("TASOC FLUX_CORR does not declare ppm")
            flux = 1 + flux / 1e6
            if err is not None:
                err = err / 1e6
            transform = "one plus relative ppm / 1e6"
        elif pipeline == "CDIPS":
            if str(hdu.columns[names[fc]].unit).lower() != "mag":
                raise ValueError("CDIPS PCA1 does not declare magnitudes")
            center = np.nanmedian(flux)
            flux = np.power(10.0, -0.4 * (flux - center))
            transform = (
                "relative flux from PCA1 magnitude, referenced to the median magnitude"
            )
        elif pipeline == "K2SC":
            if "TRPOSI" not in names:
                raise ValueError("K2SC position-dependent model is missing")
            position = array("TRPOSI")
            flux = flux - position + np.nanmedian(position)
            transform = "PDC flux minus position-dependent model plus its median"
        if not np.isfinite(np.nanmedian(flux)) or np.nanmedian(flux) <= 0:
            raise ValueError("FITS flux has no positive finite baseline")
        meta = {
            "header_target": expected,
            "mission": mission,
            "pipeline": pipeline,
            "flux_column": names[fc],
            "time_column": names[tc],
            "quality_column": "+".join(flags) or None,
            "quality_rule": "retain G"
            if pipeline == "CDIPS"
            else "all supplied flags zero"
            if flags
            else "no quality flags provided",
            "flux_transform": transform,
            "bjd_reference": reference,
            "timezero": timezero,
            "timesys": "TDB",
            "sector": h.get("SECTOR"),
            "quarter": h.get("QUARTER"),
            "campaign": h.get("CAMPAIGN"),
            "exposure_group": product.get("exposure_group"),
            "ra": finite(h.get("RA_OBJ", h.get("RA_TARG"))),
            "dec": finite(h.get("DEC_OBJ", h.get("DEC_TARG"))),
            "header_separation_arcsec": sep,
            "first_bjd_tdb": float(min(dates)),
            "last_bjd_tdb": float(max(dates)),
            "table": hdu.name,
        }
        return (t, flux, err, quality), meta


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "target", help="TIC/KIC/EPIC catalog ID, or an exact SIMBAD object name"
    )
    parser.add_argument("--ra", type=float)
    parser.add_argument("--dec", type=float)
    parser.add_argument("--timeout", type=float, default=35)
    parser.add_argument("--max-rows", type=int, default=20000)
    args = parser.parse_args()
    if (args.ra is None) != (args.dec is None):
        parser.error("Supply both coordinates or neither.")
    outcome = discover_products(
        {"catalog_id": args.target, "ra": args.ra, "dec": args.dec},
        timeout=args.timeout,
        max_rows=args.max_rows,
    )
    print(json.dumps(outcome, indent=2))


if __name__ == "__main__":
    main()
