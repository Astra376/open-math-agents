"""Find published measurements associated with a star, preserving evidence and access status.

The returned coverage is relative to the queried registries. A literature citation or
a repository landing page is never counted as a verified time series. Original
VOTables are saved byte-for-byte so consumers can retain units and time standards.
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import math
import os
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import Request, urlopen

SIMBAD = "https://simbad.harvard.edu/simbad/sim-tap/sync"
NASA = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
DATACITE = "https://api.datacite.org/dois"
VIZIER = "https://vizier.cfa.harvard.edu/viz-bin/votable"
ZENODO = "https://zenodo.org/api/records/"
MAX_BYTES = 64 * 1024 * 1024


def quoted(v):
    return "'" + str(v).replace("'", "''") + "'"


def safe_url(v):
    return (
        v
        if isinstance(v, str) and urlsplit(v).scheme == "https" and urlsplit(v).hostname
        else None
    )


def registry_text(value):
    return '"' + re.sub(r'(["\\])', r"\\\1", value) + '"'


def clean(value):
    return re.sub(r"[^A-Z0-9]", "", str(value).upper())


def host_name(s):
    return " ".join(re.sub(r"^(?:NAME |\* +)", "", str(s).strip()).split())


def named(text, name):
    # Word and digit boundaries prevent, for example, HD 12 matching HD 123.
    pattern = r"[\s_-]*".join(
        map(re.escape, re.findall(r"[A-Za-z]+|\d+|[^\s\w]", name))
    )
    return bool(
        pattern
        and re.search(r"(?<!\w)" + pattern + r"(?!\w)", str(text), re.IGNORECASE)
    )


class Cache:
    def __init__(self, root):
        self.root = Path(root) / "publications-inventory"
        self.root.mkdir(parents=True, exist_ok=True)

    def get(self, url):
        path = self.root / hashlib.sha256(url.encode()).hexdigest()
        if not path.is_file() or path.stat().st_mtime < time.time() - 86400:
            with urlopen(
                Request(
                    url,
                    headers={
                        "User-Agent": "Open-Exoplanet-Agents/1 (public research inventory)"
                    },
                ),
                timeout=35,
            ) as r:
                data = r.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("Query exceeds 64 MiB; incomplete response withheld.")
            with NamedTemporaryFile(dir=self.root, delete=False) as f:
                f.write(data)
                tmp = f.name
            os.replace(tmp, path)
        raw = path.read_bytes()
        return raw, {
            "url": url,
            "path": str(path.resolve()),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
            "retrieved_unix": int(path.stat().st_mtime),
        }


class Source:
    def __init__(self, name, cache):
        self.cache = cache
        self.info = {
            "name": name,
            "status": "complete",
            "queries": [],
            "rows": 0,
            "errors": [],
        }

    def get(self, url):
        try:
            raw, audit = self.cache.get(url)
        except Exception:
            self.info["queries"].append({"url": url, "fetched": False})
            raise
        self.info["queries"].append(audit)
        return raw, audit

    def fail(self, exc):
        self.info["errors"].append(str(exc)[:350])
        self.info["status"] = (
            "partial"
            if any(q.get("sha256") for q in self.info["queries"])
            else "unavailable"
        )

    def tap(self, endpoint, sql):
        url = (
            endpoint
            + "?"
            + urlencode(
                {"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv", "QUERY": sql}
            )
        )
        raw, _ = self.get(url)
        table = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        if not table.fieldnames or any("<" in f for f in table.fieldnames):
            raise ValueError("TAP returned no CSV schema.")
        rows = list(table)
        self.info["rows"] += len(rows)
        return rows


def simbad_names(target, source):
    name = host_name(target.get("catalog_id") or target.get("name") or target["id"])
    names = [name]
    position = (target.get("ra"), target.get("dec"))
    rows = source.tap(
        SIMBAD,
        "SELECT b.oid,b.main_id,b.ra,b.dec FROM basic AS b JOIN ident AS i "
        "ON b.oid=i.oidref WHERE i.id=" + quoted(name),
    )
    if len(rows) != 1:
        source.info["identity"] = "No unique exact SIMBAD identifier."
        return names, position
    row = rows[0]
    names.append(host_name(row["main_id"]))
    position = (float(row["ra"]), float(row["dec"]))
    source.info.update(
        oid=int(row["oid"]), main_id=row["main_id"], position_icrs_deg=position
    )
    # This query addresses one indexed integer object; page the aliases by their unique spelling.
    last = ""
    while True:
        response = source.tap(
            SIMBAD,
            "SELECT TOP 300 id FROM ident WHERE oidref="
            + str(int(row["oid"]))
            + (" AND id>" + quoted(last) if last else "")
            + " ORDER BY id",
        )
        names.extend(host_name(v["id"]) for v in response)
        if len(response) < 300:
            break
        if response[-1]["id"] == last:
            raise ValueError("SIMBAD alias cursor did not advance.")
        last = response[-1]["id"]
    names = list(dict.fromkeys(n for n in names if n))
    source.info["aliases"] = names
    return names, position


def search_names(names):
    # Published dataset titles rarely use survey epoch designations; record the actual searched aliases.
    pattern = r"(?:HD|HIP|TIC|KIC|EPIC|Kepler|K2|TOI|WASP|HAT-P|HATS|GJ|GL|CoRoT|TRAPPIST|LHS|LTT)\s*[- ]?\d+[A-Za-z]?"
    return list(
        dict.fromkeys(
            n
            for i, n in enumerate(names)
            if n and (i < 2 or re.fullmatch(pattern, n, re.IGNORECASE))
        )
    )


def nasa_refs(names, source, target):
    vals = ",".join(quoted(n) for n in names)
    selector = (
        "("
        + " OR ".join(
            col + " IN (" + vals + ")"
            for col in ("hostname", "hd_name", "hip_name", "tic_id")
        )
        + ")"
    )
    last = ""
    refs = []
    while True:
        rows = source.tap(
            NASA,
            "SELECT DISTINCT TOP 300 pl_refname FROM ps WHERE "
            + selector
            + " AND pl_refname IS NOT NULL"
            + (" AND pl_refname>" + quoted(last) if last else "")
            + " ORDER BY pl_refname",
        )
        for row in rows:
            raw = html.unescape(row["pl_refname"])
            m = re.search(r"""href=["']?(https?://[^\s"'<>]+)""", raw, re.IGNORECASE)
            if not m:
                continue
            url = m[1]
            if not safe_url(url):
                continue
            bib = re.search(r"/abs/([^/]+)", url)
            refs.append(
                {
                    "source": "NASA Exoplanet Archive",
                    "collection": "Planetary Systems references",
                    "kind": "publication",
                    "title": re.sub(r"<[^>]+>", "", raw).strip(),
                    "target": target,
                    "url": url,
                    "access_url": None,
                    "access_status": "citation_only",
                    "association": "host_reference",
                    "bibcode": unquote(bib[1]) if bib else None,
                }
            )
        if len(rows) < 300:
            return refs
        if rows[-1]["pl_refname"] == last:
            raise ValueError("NASA reference cursor did not advance.")
        last = rows[-1]["pl_refname"]


def datacite(query, source):
    url = (
        DATACITE
        + "?"
        + urlencode(
            {
                "query": "types.resourceTypeGeneral:Dataset AND (" + query + ")",
                "page[size]": 100,
                "page[cursor]": "1",
                "detail": "true",
            }
        )
    )
    seen = set()
    results = []
    expected = None
    while url:
        try:
            if url in seen or urlsplit(url).hostname != "api.datacite.org":
                raise ValueError("Invalid DataCite registry cursor.")
            seen.add(url)
            data = json.loads(source.get(url)[0])
            if not isinstance(data.get("data"), list):
                raise TypeError("Missing DOI list.")
            expected = data["meta"]["total"]
            results.extend(item["attributes"] for item in data["data"])
            source.info["rows"] += len(data["data"])
            url = data.get("links", {}).get("next")
        except (ValueError, OSError, KeyError, TypeError) as exc:
            source.fail(exc)
            return results
    if len({r["doi"] for r in results}) != expected:
        source.fail(
            ValueError("Registry total changed or cursor returned an incomplete set.")
        )
    return results


def obs(target, source, collection, kind, title, url, access=None, **extra):
    return {
        "target": target,
        "source": source,
        "collection": collection,
        "kind": kind,
        "title": title,
        "url": url,
        "access_url": access,
        **extra,
    }


def viz_id(ds):
    for i in ds.get("identifiers") or []:
        v = i.get("identifier", "")
        if (
            i.get("identifierType", "").lower() == "internal id"
            and re.fullmatch(r"[A-Za-z0-9+._/-]+", v)
            and "/" in v
        ):
            return v
    return None


def read_vot(source, params):
    url = VIZIER + "?" + urlencode(params)
    raw, audit = source.get(url)
    xml = ET.fromstring(raw)
    for e in xml.iter():
        e.tag = e.tag.split("}")[-1]
    if xml.tag != "VOTABLE":
        raise ValueError("VizieR did not return a VOTable.")
    for e in xml.iter("INFO"):
        if (
            e.get("value", "").upper() in ("ERROR", "OVERFLOW")
            or e.get("name", "").lower() == "error"
        ):
            source.fail(ValueError("VizieR query: " + str(e.text or e.attrib)))
            if (
                e.get("value", "").upper() == "ERROR"
                or e.get("name", "").lower() == "error"
            ):
                raise ValueError("VizieR query failed.")
    return xml, audit


def descriptors(t):
    return [
        {
            **{k: f.get(k, "") for k in ("name", "ucd", "unit", "datatype")},
            "description": (f.findtext("DESCRIPTION") or "").strip(),
        }
        for f in t.findall("FIELD")
    ]


def measurement_fields(fields):
    times = [v["name"] for v in fields if v["ucd"].split(";")[0] == "time.epoch"]
    signal = [v for v in fields if not v["ucd"].startswith(("stat.", "meta."))]
    rv = [
        v["name"]
        for v in signal
        if v["ucd"].startswith(("spect.dopplerVeloc", "phys.veloc"))
        or v["name"].upper() in ("RV", "VR", "RVEL")
    ]
    flux = [
        v["name"]
        for v in signal
        if v["ucd"].startswith(
            ("phot.flux", "phot.mag", "phot.count", "phot.intensity")
        )
    ]
    return times, rv or flux, "radial_velocity" if rv else "photometry"


def vot_rows(table):
    return [
        [x.text or "" for x in r.findall("TD")]
        for r in table.findall("./DATA/TABLEDATA/TR")
    ]


def finite(v):
    try:
        return math.isfinite(float(v))
    except (TypeError, ValueError):
        return False


def named_series(text, names):
    return any(
        re.search(
            r"(?i)(?:of(?: (?:the )?star)?|for(?: (?:the )?star)?|of observations of(?: star)?)\s+$",
            text[: m.start()],
        )
        and not re.search(
            r"(?i)^(?:\s*(?:,\s*(?:(?:HD|HIP|TIC|KIC|Kepler)\b|\d)|/|&|and\b|and/or\b|[a-z]\b))",
            text[m.end() :],
        )
        for n in names
        for m in re.finditer(r"(?<!\w)" + re.escape(n) + r"(?!\w)", text, re.IGNORECASE)
    )


def cls_keys(cat, names, position, source):
    """Rosenthal et al. publish the CPS-to-SIMBAD object crosswalk in table 2."""
    if cat != "J/ApJS/255/8":
        return []
    if all(finite(v) for v in position):
        matches = [
            {"-c": f"{float(position[0]):.8f} {float(position[1]):+.8f}", "-c.rs": "3"}
        ]
    else:
        matches = [{"SimbadName": "=" + n} for n in names]
    allowed = {clean(n) for n in names}
    cps = set()
    for args in matches:
        root, _ = read_vot(
            source,
            {
                "-source": cat + "/table2",
                "-out.all": "",
                "-out.max": "unlimited",
                **args,
            },
        )
        for table in root.findall(".//TABLE"):
            cols = [c["name"] for c in descriptors(table)]
            if table.get("name") != cat + "/table2" or not {"SimbadName", "CPS"} <= set(
                cols
            ):
                continue
            for row in vot_rows(table):
                if clean(row[cols.index("SimbadName")]) in allowed:
                    cps.add(row[cols.index("CPS")].strip())
    return sorted(cps)


def vizier_series(ds, names, position, target, cache):
    cat = viz_id(ds)
    source = Source("CDS VizieR " + cat, cache)
    result = []
    try:
        xml, _ = read_vot(
            source, {"-source": cat, "-out.max": 0, "-out.all": "", "-meta": "huD"}
        )
        roster = cls_keys(cat, names, position, source)
        for table in xml.findall(".//TABLE"):
            table_id = table.get("name", "")
            if not table_id.startswith(cat + "/") or not re.fullmatch(
                r"[\w.+/-]+", table_id
            ):
                continue
            fields = descriptors(table)
            times, vals, kind = measurement_fields(fields)
            if not times or not vals:
                continue
            desc = table.findtext("DESCRIPTION") or ""
            title = ds["titles"][0]["title"]
            landing = safe_url(ds.get("url")) or "https://doi.org/" + ds["doi"]
            filters = []
            # Match only the identifier semantics actually described by the table.
            for fld in fields:
                col = fld["name"]
                prefix = col.upper()
                if col == "CPS" and roster:
                    filters.extend(
                        ({col: "=" + key}, "catalogue_crosswalk", col, key)
                        for key in roster
                    )
                if prefix in ("HD", "HIP", "TIC", "KIC", "EPIC"):
                    for n in names:
                        m = re.fullmatch(prefix + r"[ -]?(\d+)", n, re.IGNORECASE)
                        if m:
                            filters.append(
                                ({col: "=" + m[1]}, "row_identifier", col, m[1])
                            )
                elif col.lower() in (
                    "star",
                    "name",
                    "object",
                    "target",
                    "starname",
                ) and fld["datatype"] in ("char", "unicodeChar"):
                    for n in names:
                        filters.append(({col: "=" + n}, "row_identifier", col, n))
            has_coords = any(f["ucd"].startswith("pos.eq.ra") for f in fields) and any(
                f["ucd"].startswith("pos.eq.dec") for f in fields
            )
            if has_coords and all(finite(v) for v in position):
                filters.append(
                    (
                        {
                            "-c": f"{float(position[0]):.8f} {float(position[1]):+.8f}",
                            "-c.rs": "3",
                        },
                        "position_candidate",
                        None,
                        None,
                    )
                )
            if not filters and (
                named_series(desc, names) or named_series(title, names)
            ):
                filters.append(({}, "single_target_publication", None, None))
            if not filters:
                result.append(
                    obs(
                        target,
                        "CDS VizieR",
                        cat,
                        "measurement_table_reference",
                        desc or title,
                        landing,
                        None,
                        access_status="target_rows_unresolved",
                        association="publication_only",
                        table=table_id,
                        fields=fields,
                        doi=ds["doi"],
                    )
                )
            for extra, association, col, expected in filters:
                try:
                    out, audit = read_vot(
                        source,
                        {
                            "-source": table_id,
                            "-out.all": "",
                            "-out.max": "unlimited",
                            **extra,
                        },
                    )
                    for tab in out.findall(".//TABLE"):
                        if tab.get("name") != table_id:
                            continue
                        actual = descriptors(tab)
                        keys = [f["name"] for f in actual]
                        if col and col not in keys:
                            raise ValueError("Row ID column missing.")
                        for k in times + vals:
                            if k not in keys:
                                raise ValueError("Measurement column missing.")
                        rows = vot_rows(tab)
                        if col and any(
                            clean(r[keys.index(col)]) != clean(expected) for r in rows
                        ):
                            raise ValueError(
                                "VizieR returned rows outside the requested object identifier."
                            )
                        good = [
                            r
                            for r in rows
                            if any(finite(r[keys.index(c)]) for c in times)
                            and any(finite(r[keys.index(c)]) for c in vals)
                        ]
                        if not good:
                            continue
                        source.info["rows"] += len(good)
                        result.append(
                            obs(
                                target,
                                "CDS VizieR",
                                cat,
                                kind,
                                desc or title,
                                landing,
                                audit["url"],
                                table=table_id,
                                fields=actual,
                                time_columns=times,
                                value_columns=vals,
                                row_count=len(rows),
                                finite_measurement_rows=len(good),
                                association=association,
                                access_status="rows_retrieved",
                                file=audit["path"],
                                sha256=audit["sha256"],
                                bytes=audit["bytes"],
                                format="application/x-votable+xml",
                                doi=ds["doi"],
                                sample=dict(zip(keys, good[0])),
                            )
                        )
                except (OSError, ValueError, ET.ParseError) as e:
                    source.fail(e)
    except (OSError, ValueError, ET.ParseError, KeyError) as e:
        source.fail(e)
    return source.info, result


def zenodo_files(doi, target, cache):
    recid = doi.rsplit(".", 1)[-1]
    source = Source("Zenodo " + recid, cache)
    rows = []
    try:
        raw, _ = source.get(ZENODO + recid)
        rec = json.loads(raw)
        canonical = str(rec["id"])
        if not canonical.isdigit():
            raise ValueError("Unexpected repository record.")
        page = ZENODO + canonical + "/files"
        seen = set()
        while page:
            if page in seen or urlsplit(page).hostname != "zenodo.org":
                raise ValueError("Invalid Zenodo pagination URL.")
            seen.add(page)
            data = json.loads(source.get(page)[0])
            entries = data.get("entries")
            if not isinstance(entries, list):
                raise TypeError("Zenodo file list is unavailable.")
            for f in entries:
                links = f.get("links") or {}
                u = safe_url(links.get("content"))
                rows.append(
                    obs(
                        target,
                        "Zenodo",
                        canonical,
                        "repository_file",
                        f.get("key", ""),
                        rec["links"]["self_html"],
                        u,
                        dataset_title=rec["metadata"]["title"],
                        doi=rec["doi"],
                        format=f.get("mimetype"),
                        bytes=f.get("size"),
                        repository_checksum=f.get("checksum"),
                        association="dataset_reference",
                        access_status=(
                            "restricted"
                            if (f.get("access") or {}).get("hidden")
                            else "repository_listed"
                            if u
                            else "download_url_unlisted"
                        ),
                    )
                )
            source.info["rows"] += len(entries)
            page = data.get("links", {}).get("next")
    except (OSError, ValueError, KeyError, TypeError) as e:
        source.fail(e)
    return source.info, rows


def gather_observations(target, cache):
    """Resolve public published-observation references, export measured rows when attributable."""
    target = target.get("target", target)
    name = host_name(target.get("catalog_id") or target.get("name") or target["id"])
    vault = Cache(cache)
    sid = Source("SIMBAD identity", vault)
    nasa = Source("NASA Exoplanet Archive references", vault)
    dc = Source("DataCite", vault)
    sources = [sid.info, nasa.info, dc.info]
    observations = []
    try:
        names, position = simbad_names(target, sid)
    except (OSError, ValueError, KeyError, TypeError) as e:
        sid.fail(e)
        names = [name]
        position = (target.get("ra"), target.get("dec"))
    names = search_names(names)
    dc.info["searched_names"] = names
    try:
        observations.extend(nasa_refs(names, nasa, name))
    except (OSError, ValueError, KeyError, TypeError) as e:
        nasa.fail(e)
    bibs = [r["bibcode"] for r in observations if r.get("bibcode")]
    terms = [
        "("
        + " OR ".join(
            k + ":" + registry_text(n)
            for k in ("titles.title", "descriptions.description", "subjects.subject")
        )
        + ")"
        for n in names
    ]
    terms.extend(
        "relatedIdentifiers.relatedIdentifier:" + registry_text(b) for b in bibs
    )
    # Keep HTTP URIs within proxy limits; each query consumes the registry's complete cursor chain.
    datasets = {}
    for batch in range(0, len(terms), 8):
        try:
            for row in datacite(" OR ".join(terms[batch : batch + 8]), dc):
                datasets[row["doi"].lower()] = row
        except (OSError, ValueError, KeyError, TypeError) as e:
            dc.fail(e)
    workers = []
    for doi, ds in datasets.items():
        title = ds["titles"][0]["title"]
        landing = safe_url(ds.get("url")) or "https://doi.org/" + doi
        desc = " ".join(v["description"] for v in ds.get("descriptions") or [])
        biblinks = [
            v.get("relatedIdentifier")
            for v in ds.get("relatedIdentifiers") or []
            if v.get("relatedIdentifierType", "").lower() == "bibcode"
        ]
        association = (
            "target_in_title"
            if any(named(title, n) for n in names)
            else "target_in_description"
            if any(named(desc, n) for n in names)
            else "publication_reference"
        )
        observations.append(
            obs(
                name,
                "DataCite",
                ds.get("publisher"),
                "dataset_reference",
                title,
                landing,
                None,
                doi=doi,
                access_status="metadata_only",
                association=association,
                bibcodes=biblinks,
            )
        )
        for u in ds.get("contentUrl") or []:
            if safe_url(u):
                observations.append(
                    obs(
                        name,
                        "DataCite",
                        ds.get("publisher"),
                        "repository_file",
                        title,
                        landing,
                        u,
                        doi=doi,
                        access_status="repository_listed",
                        association=association,
                    )
                )
        if viz_id(ds) and (
            "cds/vizier" in doi or "vizier" in str(ds.get("publisher", "")).lower()
        ):
            workers.append((vizier_series, (ds, names, position, name, vault)))
        if re.fullmatch(r"10\.5281/zenodo\.\d+", doi):
            workers.append((zenodo_files, (doi, name, vault)))
    with ThreadPoolExecutor(max_workers=5) as pool:
        for future in [pool.submit(fn, *args) for fn, args in workers]:
            info, items = future.result()
            sources.append(info)
            observations.extend(items)
    unique = {}
    for item in observations:
        k = (item["kind"], item["access_url"] or item["url"], item.get("table"))
        unique.setdefault(k, item)
    state = "complete" if all(s["status"] == "complete" for s in sources) else "partial"
    if not any(q.get("sha256") for s in sources for q in s["queries"]):
        state = "unavailable"
    return {
        "status": state,
        "sources": sources,
        "observations": list(unique.values()),
        "scope": "Exact SIMBAD name aliases, NASA Planetary Systems references, DataCite datasets, supported VizieR tables and Zenodo file inventories. Position-only candidates and publication metadata require further vetting.",
    }
