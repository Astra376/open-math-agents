"""Discover public target observations across archives, publications and contributed URLs.

Keep query outcomes, associations, reductions and actual measurements distinct. This
module runs on the researcher's machine and never sends desk credentials to archives.
"""

import concurrent.futures
import hashlib
import importlib
import ipaddress
import json
import math
import os
import re
import socket
import time
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib import error, parse, request
from uuid import uuid4

PROVIDERS = {
    "hgca": ("Hipparcos–Gaia astrometric anomalies", "https://vizier.cfa.harvard.edu/viz-bin/asu-tsv"),
    "corot_archive": (
        "CoRoT N2-4.4 faint-star light curves",
        "https://vizier.cfa.harvard.edu/viz-bin/asu-tsv",
    ),
    "catalog_observations": (
        "Gaia and IRSA observation tables",
        "https://gea.esac.esa.int/tap-server/tap",
    ),
    "vo_registry": ("IVOA ObsCore registry", "https://dc.g-vo.org/tap"),
    "vo_dal": ("IVOA image and spectrum services", "https://dc.g-vo.org/tap"),
    "vo_conesearch": ("IVOA planet-related catalogues", "https://dc.g-vo.org/tap"),
    "publications_inventory": (
        "Publication and dataset archives",
        "https://api.datacite.org/dois",
    ),
    "specialist_archives": ("Instrument archives", "https://archive.eso.org/"),
    "koa_hires": ("Keck Observatory Archive", "https://koa.ipac.caltech.edu/TAP/sync"),
}


def now():
    return datetime.now(UTC).isoformat()


def public_url(url, resolve=False):
    u = parse.urlsplit(str(url or ""))
    if (
        u.scheme != "https"
        or not u.hostname
        or u.username
        or u.password
        or u.port not in (None, 443)
    ):
        raise ValueError("A public HTTPS data or source URL is required.")
    host = u.hostname.rstrip(".").lower()
    if "." not in host or host.endswith(
        (".localhost", ".local", ".internal", ".test", ".invalid")
    ):
        raise ValueError("Public archive hostname required.")
    addresses = []
    try:
        addresses.append(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        if resolve:
            try:
                addresses = [
                    ipaddress.ip_address(info[4][0])
                    for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
                ]
            except socket.gaierror:
                # A configured forward proxy can resolve public archive names itself.
                # Only delegate known institutional hosts when local DNS is unavailable.
                trusted = {
                    "vizier.cfa.harvard.edu",
                    "vizier.cds.unistra.fr",
                    "cdsarc.cds.unistra.fr",
                    "mast.stsci.edu",
                    "archive.stsci.edu",
                    "archive.eso.org",
                    "dataportal.eso.org",
                    "www.cadc-ccda.hia-iha.nrc-cnrc.gc.ca",
                    "ws.cadc-ccda.hia-iha.nrc-cnrc.gc.ca",
                    "zenodo.org",
                    "doi.org",
                    "dataverse.harvard.edu",
                    "figshare.com",
                    "irsa.ipac.caltech.edu",
                    "svo2.cab.inta-csic.es",
                    "dc.g-vo.org",
                }
                if host not in trusted or not request.getproxies().get("https"):
                    raise
    if any(not a.is_global for a in addresses):
        raise ValueError("This URL does not resolve to a public archive.")
    return parse.urlunsplit(("https", u.netloc, u.path, u.query, ""))


class PublicRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        public_url(newurl, True)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, cache, byte_limit=None):
    """Refresh mutable public products daily and retain immutable versions by content."""
    url = public_url(url)
    cache = Path(cache) / "linked-products"
    cache.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(url.encode()).hexdigest()
    suffix = "".join(Path(parse.urlsplit(url).path).suffixes[-2:])[-18:]
    if not re.fullmatch(r"[.a-zA-Z0-9]*", suffix):
        suffix = ""
    entry = cache / (key + ".cache.json")
    try:
        meta = json.loads(entry.read_text())
    except (OSError, ValueError):
        meta = {}
    cached = None
    if re.fullmatch(r"[a-f0-9]{64}", str(meta.get("sha256", ""))):
        candidate = cache / (meta["sha256"] + suffix)
        if candidate.is_file():
            cached = candidate
    if cached and 0 <= time.time() - meta.get("checked", 0) < 86400:
        if byte_limit is not None and cached.stat().st_size > byte_limit:
            raise ValueError("User byte budget reached.")
        return cached
    public_url(url, True)
    headers = {"User-Agent": "OpenExoplanetAgents/3 (public astronomy research)"}
    if cached:
        for k, h in (("etag", "If-None-Match"), ("last_modified", "If-Modified-Since")):
            if meta.get(k):
                headers[h] = meta[k]
    token = uuid4().hex
    tmp = cache / (key + "." + token + ".part")
    note = cache / (key + "." + token + ".metadata")
    try:
        try:
            response = request.build_opener(PublicRedirect()).open(
                request.Request(url, headers=headers), timeout=45
            )
        except error.HTTPError as exc:
            if exc.code != 304 or cached is None:
                raise
            if byte_limit is not None and cached.stat().st_size > byte_limit:
                raise ValueError("User byte budget reached.") from exc
            path = cached
        else:
            with response as src, tmp.open("xb") as out:
                if (
                    byte_limit is not None
                    and int(src.headers.get("Content-Length") or 0) > byte_limit
                ):
                    raise ValueError("User byte budget reached.")
                digest = hashlib.sha256()
                count = 0
                while chunk := src.read(262144):
                    count += len(chunk)
                    if byte_limit is not None and count > byte_limit:
                        raise ValueError("User byte budget reached.")
                    out.write(chunk)
                    digest.update(chunk)
                meta = {
                    "url": url,
                    "sha256": digest.hexdigest(),
                    "etag": src.headers.get("ETag"),
                    "last_modified": src.headers.get("Last-Modified"),
                }
            path = cache / (meta["sha256"] + suffix)
            os.replace(tmp, path)
        meta["checked"] = time.time()
        note.write_text(json.dumps(meta))
        os.replace(note, entry)
        return path
    finally:
        tmp.unlink(missing_ok=True)
        note.unlink(missing_ok=True)


class DatasetLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.script = False
        self.buff = []
        self.urls = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == "script" and d.get("type", "").lower() == "application/ld+json":
            self.script = True
            self.buff = []
        if (
            tag == "link"
            and "alternate" in (d.get("rel") or "").lower()
            and re.search("fits|votable|csv", d.get("type") or "", re.IGNORECASE)
        ):
            self.urls.append(d.get("href"))

    def handle_data(self, text):
        if self.script:
            self.buff.append(text)

    def handle_endtag(self, tag):
        if tag != "script" or not self.script:
            return
        self.script = False
        try:
            stack = [json.loads("".join(self.buff))]
        except ValueError:
            return
        while stack:
            obj = stack.pop()
            if isinstance(obj, list):
                stack.extend(obj)
            if isinstance(obj, dict):
                types = obj.get("@type", [])
                types = [types] if isinstance(types, str) else types
                if any(
                    str(v).rsplit("/", 1)[-1]
                    in {"DataDownload", "MediaObject", "Dataset"}
                    for v in types
                ):
                    value = obj.get("contentUrl")
                    self.urls.extend(value if isinstance(value, list) else [value])
                stack.extend(v for v in obj.values() if isinstance(v, (dict, list)))


def nomination(url):
    url = public_url(url)
    return {
        "source": parse.urlsplit(url).hostname,
        "kind": "other",
        "title": "Contributed public observation",
        "url": url,
        "access_url": url,
        "association": "unverified",
        "nominated": True,
    }


def search_web(target):
    key = os.getenv("BRAVE_SEARCH_API_KEY")
    endpoint = "https://api.search.brave.com/res/v1/web/search"
    scope = {
        "name": "Brave public web search",
        "status": "not_queried",
        "queries": [endpoint],
        "detail": "Optional broad web index requires a researcher-supplied API key.",
    }
    observations = []
    if key:
        q = (
            '"'
            + str(target.get("catalog_id") or target.get("name") or target["id"])
            + '" (photometry OR velocities OR lightcurve OR observations) dataset'
        )
        scope.update(
            status="partial",
            detail="Ranked web results only. Dataset links and target identity need verification.",
        )
        for page in range(10):
            url = (
                endpoint + "?" + parse.urlencode({"q": q, "count": 20, "offset": page})
            )

            # Never propagate this API credential to another host on redirects.
            class NoRedirect(request.HTTPRedirectHandler):
                def redirect_request(self, *a):
                    return None

            try:
                req = request.Request(
                    url,
                    headers={"X-Subscription-Token": key, "Accept": "application/json"},
                )
                with request.build_opener(NoRedirect()).open(req, timeout=25) as resp:
                    payload = json.load(resp)
                rows = payload.get("web", {}).get("results", [])
                for row in rows:
                    try:
                        item = nomination(row["url"])
                    except (ValueError, KeyError):
                        continue
                    item.update(title=row.get("title"), web_lead=True)
                    observations.append(item)
                if not rows or not payload.get("query", {}).get(
                    "more_results_available"
                ):
                    break
            except (OSError, ValueError) as exc:
                scope["detail"] += " " + str(exc)[:200]
                break
    scope["rows"] = len(observations)
    return {"sources": [scope], "observations": observations}


def classification(o):
    if o.get("catalog_ivoid") and o.get("classification") == "catalog":
        return "catalog"
    k = str(
        o.get("kind") or o.get("dataproduct_type") or o.get("classification") or ""
    ).lower()
    if "microlens" in k:
        return "microlensing"
    if k in ("rv", "radial_velocity", "velocities"):
        return "radial_velocity"
    if k in ("timeseries", "time_series"):
        # Generic archive time series can be event counts, velocities or fluxes.
        ucd = str(o.get("o_ucd") or "").lower()
        if "spect.dopplerveloc" in ucd:
            return "radial_velocity"
        if not ("phot.flux" in ucd or "phot.mag" in ucd):
            return "other"
        return "photometry"
    if k in ("lightcurve", "light_curve", "photometry"):
        return "photometry"
    if "spect" in k:
        return "spectrum"
    if k in ("image", "imaging", "cube", "high_contrast_imaging", "interferometry"):
        return "image"
    if k in ("astrometry", "timing", "catalog"):
        return k
    return "other"


def first(o, keys):
    return next((o[k] for k in keys if o.get(k) is not None and o[k] != ""), None)


def link(*values):
    for value in values:
        if isinstance(value, dict):
            value = value.get("url") or value.get("access_url")
        if isinstance(value, str) and len(value) <= 4000:
            try:
                u = parse.urlsplit(value)
                if (
                    u.scheme in ("http", "https")
                    and u.hostname
                    and u.username is None
                    and u.password is None
                    and u.port in (None, 80, 443, 8080, 8443)
                ):
                    # A citation may use a port the HTTPS download client does not fetch.
                    public_url("https://" + u.hostname)
                    return parse.urlunsplit((u.scheme, u.netloc, u.path, u.query, ""))
            except ValueError:
                pass
    return None


def observation(raw, target, provider):
    access = link(raw.get("access_url"))
    url = access or link(
        raw.get("url"),
        raw.get("query_url"),
        raw.get("service_url"),
        raw.get("source_url"),
    )
    if not url:
        return None
    provider = str(
        first(raw, ["source", "service_title", "collection", "facility", "provider"])
        or provider
    )[:140]
    did = str(raw.get("publisher_did") or "")
    if did.lower().startswith("ivo://"):
        # A publisher dataset identifier is portable across registry mirrors.
        provider = parse.urlsplit(did).hostname or provider
    category = classification(raw)
    association = str(
        first(raw, ["association", "match_status", "match_method", "target_name"])
        or "Unresolved target association"
    )
    basis = "unresolved"
    if association in {
        "exact_identifier",
        "exact_id",
        "identifier",
        "verified_identifier",
        "exact_target",
    }:
        basis = "identifier"
    elif "footprint" in association or "field" in association:
        basis = "field"
    elif "position" in association or "cone" in association:
        basis = "position"
    identity = {"basis": basis, "value": association[:1200]}
    sep = raw.get("separation_arcsec")
    if isinstance(sep, (int, float)) and math.isfinite(sep) and 0 <= sep <= 648000:
        identity["separation_arcsec"] = sep
    origin = first(
        raw, ["asset_id", "publisher_did", "obs_id", "product_id", "origin_id"]
    )
    state = "needs_reduction" if category != "other" else "found"
    if raw.get("data_rights") in ("proprietary", "secure", "private") or (
        access and not access.startswith("https:")
    ):
        state = "inaccessible"
    if not access and raw.get("access_status") in {"restricted", "inaccessible"}:
        state = "inaccessible"
    if (
        state != "inaccessible"
        and basis == "unresolved"
        and category in {"photometry", "radial_velocity"}
    ):
        state = "ambiguous"
    row = {
        "provider": provider,
        "url": url,
        "classification": category,
        "status": state,
        "identity": identity,
        "provenance_url": link(
            raw.get("url"), raw.get("query_url"), raw.get("service_url"), url
        ),
        "note": str(first(raw, ["title", "collection", "kind"]) or association)[:900],
    }
    if category == "catalog" and raw.get("catalog_ivoid"):
        row["note"] = (
            f"Catalogue {raw['catalog_ivoid']}, row {raw.get('source_identifier') or origin}. "
            f"Verify the source match, epoch, units and linked observations. "
            f"Cone response SHA-256 {raw.get('result_votable_sha256') or 'unavailable'}."
        )[:900]
    if origin:
        row["origin_id"] = str(origin)[:512]
    if raw.get("instrument"):
        row["instrument"] = str(raw["instrument"])[:160]
    for fld, keys in [
        ("start_mjd", ["time_min_mjd", "t_min", "start_mjd"]),
        ("end_mjd", ["time_max_mjd", "t_max", "end_mjd"]),
    ]:
        value = first(raw, keys)
        if isinstance(value, (float, int)) and -1000000 <= value <= 10000000:
            row[fld] = value
    if "start_mjd" in row or "end_mjd" in row:
        row["time_scale"] = str(raw.get("time_scale") or "MJD (archive metadata)")[:50]
    if raw.get("source")=="Hipparcos–Gaia Catalog of Accelerations" and raw.get("hgca_measurement") and basis=="identifier" and category=="astrometry":
        m=raw["hgca_measurement"]
        row.update(status="analyzed",sha256=raw["source_sha256"],method="Calibrated HGCA constant-motion chi-square with 2 degrees of freedom and Gaia-minus-long-baseline motion vector.",
                   note=f"HIP {m['hip']}, EDR3 {m['gaia_edr3']}. Constant-motion log10 tail {m['log10_null_tail']:.4g}; projected velocity difference {m['projected_velocity_difference_kms']} km/s. Companion interpretation requires independent evidence.")
    return row


def provider_records(entries, default_name, endpoint):
    for s in entries:
        q = s.get("queries") or [
            s.get("query_url")
            or s.get("last_query")
            or s.get("service_url")
            or s.get("access_url")
            or s.get("registry_url")
            or s.get("url")
            or endpoint
        ]
        if isinstance(q, str):
            q = [q]
        raw = str(s.get("status", "partial")).lower()
        status = {
            "ok": "complete",
            "unavailable": "failed",
            "error": "failed",
            "not applicable": "not_queried",
            "not_applicable": "not_queried",
            "skipped": "not_queried",
            "pending": "not_queried",
            "unsupported": "partial",
            "outside_footprint": "not_queried",
            "excluded": "not_queried",
            "excluded_type": "not_queried",
            "restricted": "failed",
            "explicit": "complete",
        }.get(raw, raw)
        if status not in ("complete", "partial", "failed", "not_queried"):
            status = "partial"
        for query in q:
            url = link(query, s.get("service_url"), s.get("registry_url"), endpoint)
            if not url:
                continue
            count = first(s, ["row_count", "rows", "reported_rows", "count"])
            response = next(
                (
                    r
                    for r in (s.get("responses") or [])
                    if isinstance(r, dict) and r.get("url") == url
                ),
                {},
            )
            when = response.get("retrieved_utc") or s.get("checked_at")
            epoch = (
                (query.get("retrieved_unix") if isinstance(query, dict) else None)
                or s.get("last_attempt")
                or s.get("at")
            )
            if isinstance(when, (int, float)):
                epoch, when = when, None
            if isinstance(epoch, (int, float)) and epoch > 0:
                when = datetime.fromtimestamp(epoch, UTC).isoformat()
            detail = str(
                first(s, ["detail", "errors", "error", "reason", "scope", "message"])
                or ("Query scope: " + raw)
            )
            if raw == "unsupported":
                detail = "This interface could not search these holdings. " + detail
            if status == "not_queried":
                detail = (
                    "Inventory evaluation only; no archive request was made. " + detail
                )
            elif not when:
                detail = (
                    "Time records inventory evaluation; archive retrieval time unavailable. "
                    + detail
                )
            yield {
                "provider": str(
                    first(
                        s,
                        [
                            "name",
                            "title",
                            "provider",
                            "service_title",
                            "ivoid",
                            "service_url",
                        ],
                    )
                    or default_name
                )[:140],
                "query_url": url,
                "status": status,
                "checked_at": when or now(),
                "row_count": count if isinstance(count, int) and count >= 0 else None,
                "detail": detail[:1800],
            }


def collect(
    target,
    cache,
    nominations=(),
    max_services=None,
    adapters=None,
    *,
    all_cone_catalogues=False,
):
    rows = []
    providers = []
    inventory = {}
    adapters = PROVIDERS if adapters is None else adapters

    def run(pair):
        name, (label, endpoint) = pair
        try:
            mod = importlib.import_module(name)
            kwargs = (
                {"max_services": max_services}
                if name in ("vo_registry", "vo_dal", "vo_conesearch")
                and max_services is not None
                else {}
            )
            if name == "vo_conesearch" and all_cone_catalogues:
                kwargs["terms"] = ["*"]
            out = mod.gather_observations(target, Path(cache) / name, **kwargs)
            return name, label, endpoint, out
        except (
            ImportError,
            OSError,
            ValueError,
            TypeError,
            RuntimeError,
            KeyError,
            IndexError,
        ) as exc:
            return (
                name,
                label,
                endpoint,
                {
                    "status": "failed",
                    "sources": [{"status": "failed", "detail": str(exc)[:700]}],
                },
            )

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(run, pair) for pair in adapters.items()]
        web = pool.submit(search_web, target)
        results = [f.result() for f in futures]
        results.append(
            (
                "web",
                "Brave public web search",
                "https://api.search.brave.com/",
                web.result(),
            )
        )
    for name, label, endpoint, data in results:
        sources = data.get("sources") or data.get("services") or []
        registry = data.get("registry")
        if isinstance(registry, dict) and registry not in sources:
            sources = [registry, *sources]
        if not sources:
            sources = [
                {"status": data.get("status", "partial"), "scope": data.get("scope")}
            ]
        providers.extend(provider_records(sources, label, endpoint))
        for o in data.get("observations", []):
            if o.get("is_simulation"):
                continue
            o = dict(o)
            o["_catalog_adapter_alias"] = (
                o.get("verified_catalog_alias")
                if name == "catalog_observations"
                else None
            )
            if (
                o.get("kind") == "dataset_reference"
                and not o.get("access_url")
                and link(o.get("url"))
            ):
                o.update(access_url=o["url"], dataset_landing=True)
            for asset in o.get("data_links") or []:
                semantics = str(asset.get("semantics") or "").split("#")[-1]
                if semantics in (
                    "this",
                    "science",
                    "timeseries",
                    "calibrated",
                ) and link(asset.get("url"), asset.get("access_url")):
                    child = {
                        **o,
                        "access_url": asset.get("url") or asset.get("access_url"),
                        "access_format": asset.get("content_type"),
                        "publisher_did": None,
                        "obs_id": None,
                        "url": o.get("access_url"),
                    }
                    child["kind"] = (
                        "timeseries" if semantics == "timeseries" else o.get("kind")
                    )
                    cr = observation(child, target, label)
                    if cr:
                        rows.append((cr, child))
            r = observation(o, target, label)
            if r:
                rows.append((r, o))
        inventory[name] = {
            "scope": data.get("scope"),
            "status": data.get("status"),
            "returned": len(data.get("observations", [])),
        }
    for url in nominations:
        raw = nomination(url)
        rows.append((observation(raw, target, "Contributed observation"), raw))
    return inventory, providers, rows


def supported_candidate(o):
    k = str(o.get("kind") or o.get("dataproduct_type") or "").lower()
    if k in {"publication", "measurement_table_reference"}:
        return False
    if o.get("access_status") == "restricted":
        return False
    if not (link(o.get("access_url")) or "").startswith("https://"):
        return False
    if str(o.get("data_rights", "")).lower() in {"proprietary", "private", "secure"}:
        return False
    fmt = str(o.get("access_format") or "").lower()
    if "datalink" in fmt:
        return False
    return (
        o.get("nominated")
        or o.get("dataset_landing")
        or classification(o) in {"photometry", "radial_velocity"}
        or (
            k == "repository_file"
            and bool(
                re.search(
                    r"\.(csv|ecsv|vot|votable|fits)(\.gz)?$",
                    parse.urlsplit(o["access_url"]).path,
                    re.IGNORECASE,
                )
            )
        )
    )


def record_key(row):
    origin = row.get("origin_id") or ""
    if origin.lower().startswith("ivo://"):
        return ("publisher", origin)
    if origin:
        return (row["provider"].casefold(), origin)
    return ("url", row["url"])


def deduplicate(rows):
    states = {
        "found": 0,
        "inaccessible": 1,
        "ambiguous": 2,
        "needs_reduction": 3,
        "analyzed": 4,
    }
    items = {}
    for r in rows:
        k = record_key(r)
        if k not in items or states[r["status"]] >= states[items[k]["status"]]:
            items[k] = r
    return list(items.values())


def inspect(rows, target, cache, byte_limit=None, file_limit=None):
    """Read public measurement tables. Retain failed or unprocessable products for the desk."""
    import search as transit
    from vo_timeseries import inspect_product

    used = attempted = 0
    extracted = []
    pending = list(rows)
    expanded = set()
    files = {}
    while pending:
        row, raw = pending.pop(0)
        if not supported_candidate(raw) or raw.get("source") == "DACE spectroscopy":
            continue
        url = raw["access_url"]
        if url not in files and file_limit is not None and attempted >= file_limit:
            row.update(note="Product pending the requested file budget.")
            continue
        try:
            if url not in files:
                attempted += 1
                stored = raw.get("file")
                if stored and not raw.get("nominated") and Path(stored).is_file():
                    path = Path(stored)
                else:
                    path = fetch(
                        url,
                        cache,
                        None if byte_limit is None else max(0, byte_limit - used),
                    )
                if byte_limit is not None and path.stat().st_size + used > byte_limit:
                    raise ValueError("User byte budget reached.")
                files[url] = path
                used += path.stat().st_size
            path = files[url]
            with path.open("rb") as src:
                signature = src.read(2048).lower().lstrip()
            if b"<html" in signature or signature.startswith(b"<!doctype html"):
                if (
                    raw.get("nominated") or raw.get("dataset_landing")
                ) and url not in expanded:
                    expanded.add(url)
                    parser = DatasetLinks()
                    with path.open(errors="replace") as src:
                        parser.feed(src.read(2_000_000))
                    for value in dict.fromkeys(
                        v for v in parser.urls if isinstance(v, str)
                    ):
                        u = link(parse.urljoin(url, value))
                        if not u or u in expanded:
                            continue
                        child = nomination(u)
                        child.update(
                            url=url,
                            nominated=True,
                            kind="repository_file",
                            title="Data distribution declared by " + url,
                        )
                        r = observation(child, target, row["provider"])
                        if r:
                            pending.append((r, child))
                            rows.append((r, child))
                row["note"] = (
                    "Dataset landing page. Only published data distributions can supply measurements."
                )
                continue
            digest = transit.file_hash(path)
            if raw.get("sha256") and raw["sha256"].lower() != digest:
                raise ValueError("Original product digest changed.")
            obs = {
                **raw,
                "expected_target": target.get("catalog_id")
                or target.get("name")
                or target["id"],
            }
            verified = raw.get("_catalog_adapter_alias")
            source_target = target
            if isinstance(verified, str) and verified:
                source_target = dict(
                    target, identifiers=[*(target.get("identifiers") or []), verified]
                )
            if obs.get("format") == "corot":
                from corot_archive import read_product as read_corot

                series, header = read_corot(path, obs, source_target)
                out = {
                    "type": "photometry",
                    "series": [{"series": series, "header": header}],
                }
            else:
                out = inspect_product(path, obs, source_target)
            row["sha256"] = digest
            if out.get("series"):
                by_type = {}
                for part in out["series"]:
                    kind = part["header"]["type"]
                    if kind not in {"photometry", "radial_velocity"}:
                        continue
                    if kind not in by_type:
                        if out["type"] == "mixed":
                            typed = dict(
                                row,
                                classification=kind,
                                status="needs_reduction",
                                origin_id=hashlib.sha256(
                                    (row["url"] + ":" + kind).encode()
                                ).hexdigest(),
                            )
                            rows.append((typed, raw))
                        else:
                            typed = row
                            typed.update(classification=kind, status="needs_reduction")
                        by_type[kind] = typed
                    extracted.append((kind, part, by_type[kind]))
                if out["type"] == "mixed":
                    row.update(classification="other", status="found")
            elif out.get("reasons"):
                row["status"] = (
                    "ambiguous"
                    if any(
                        w in " ".join(map(str, out["reasons"])).lower()
                        for w in ("identity", "source association", "target match")
                    )
                    else "needs_reduction"
                )
            row["note"] = (
                "; ".join(map(str, out.get("reasons", [])))[:2000]
                or "Verified original bytes. Scientific search pending."
            )
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            row["status"] = (
                "inaccessible" if isinstance(exc, OSError) else "needs_reduction"
            )
            row["note"] = str(exc)[:1800] or type(exc).__name__
    return extracted


def incorporate(parts, extracted, known):
    """Merge validated photometry with native inputs. Fit velocities in their own units."""
    import numpy as np
    import search as transit
    from history_products import fresh_exposures, merge_intervals, occupied_intervals

    used = {}

    def inst(s):
        origin = (
            (s.get("mission") or s.get("instrument") or "")
            .upper()
            .replace("KEPLER/K2", "K2")
        )
        for mission in ("TESS", "KEPLER", "ZTF"):
            if mission in origin:
                origin = mission
                break
        band = str(s.get("band") or "").upper()
        if origin in {"TESS", "KEPLER", "K2"}:
            band = "mission band"
        return origin, band

    for p in parts:
        src = p["source"]
        key = inst(src)
        used[key] = merge_intervals(
            used.get(key), occupied_intervals(p["t"], src["exposure_days"])
        )
    receipts = []
    phot_rows = []
    velocities = {}
    for kind, part, row in extracted:
        h = part["header"]
        if kind == "radial_velocity":
            # Archive releases may re-reduce the same exposures. Fit each homogeneous
            # series separately, preserving alternative results without pooling them.
            group = h.get("zero_point_group") or h.get("instrument") or row["provider"]
            velocities.setdefault((row["url"], str(group)), []).append((part, row))
            continue
        if kind != "photometry":
            continue
        try:
            t, y, dy, selection = transit.prepare(
                part["series"],
                0,
                minimum_rows=3 if part["series"][2] is not None else 10,
            )
            src = {
                "sha256": row["sha256"],
                "url": row["url"],
                "data_url": row["url"],
                "mission": h.get("mission")
                or h.get("instrument")
                or row.get("instrument")
                or row["provider"],
                "band": str(h.get("band") or ""),
                "filename": row.get("origin_id")
                or parse.urlsplit(row["url"]).path.rsplit("/", 1)[-1]
                or "archive-product",
                "header_target": str(
                    h.get("header_target")
                    or h.get("archive_object_id")
                    or "position-verified"
                ),
                "series_key": str(
                    (h.get("instrument"), h.get("band"), h.get("zero_point_group"))
                ),
                "exposure_days": float(h.get("exposure_days") or 1 / 86400),
                "rows_read": selection["rows_read"],
            }
            if not h.get("exposure_days"):
                src["exposure_width_source"] = (
                    "One-second matching tolerance; exposure duration unknown"
                )
            key = inst(src)
            old = used.get(key)
            width = src["exposure_days"]
            fresh = fresh_exposures(t, width, old)
            src.update(
                rows_duplicate=int(sum(~fresh)),
                rows_quality_selected=len(t),
                start_bjd_tdb=float(t[0]),
                end_bjd_tdb=float(t[-1]),
            )
            t, y, dy = t[fresh], y[fresh], dy[fresh]
            mask = np.ones(len(t), bool)
            for orbit in known:
                if orbit["maskable"]:
                    period = orbit["period_days"]
                    mask &= (
                        np.abs(
                            (t - orbit["epoch_bjd_tdb"] + period / 2) % period
                            - period / 2
                        )
                        > 0.75 * orbit["duration_hours"] / 24
                    )
            src.update(
                rows_used=int(mask.sum()),
                rows_known_masked=int(sum(~mask)),
                coverage_role="joint_input" if mask.any() else "overlap_or_mask",
            )
            receipts.append(src)
            if len(t):
                used[key] = merge_intervals(old, occupied_intervals(t, width))
            if mask.any():
                parts.append({"t": t, "y": y, "dy": dy, "ok": mask, "source": src})
                phot_rows.append(row)
            if h.get("header_target"):
                row["identity"] = {
                    "basis": "position"
                    if "position" in str(h.get("attribution", ""))
                    or str(h.get("attribution", "")).startswith(
                        "single publisher source"
                    )
                    else "identifier",
                    "value": str(h["header_target"])[:1200],
                }
            elif row["identity"]["basis"] == "unresolved":
                row["identity"] = {
                    "basis": "position",
                    "value": str(
                        h.get("archive_object_id")
                        or "Source-level association validated by measurement reader"
                    ),
                }
        except (ValueError, TypeError, KeyError) as exc:
            row.update(status="needs_reduction", note=str(exc)[:1700])
    results = []
    if velocities:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "atlas_velocity_search",
            Path(__file__).resolve().parents[1] / "rv-discovery/search_rv.py",
        )
        rv = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rv)
        orbits = [
            {"period_days": v["period_days"]} for v in known if v.get("period_days")
        ]
        for (url, group), datasets in velocities.items():
            row = datasets[0][1]
            try:
                vectors = [p["series"] for p, r in datasets]
                t, y, dy = [
                    np.concatenate([np.array(v[i], float) for v in vectors])
                    for i in range(3)
                ]
                good = np.isfinite(t) & np.isfinite(y) & np.isfinite(dy) & (dy > 0)
                ids = np.flatnonzero(good)
                _, ix = np.unique(np.round(t[ids], 8), return_index=True)
                ids = ids[ix]
                if len(ids) < 32:
                    raise ValueError(
                        "Insufficient distinct RV epochs for chronological validation."
                    )
                result = rv.analyse(
                    t[ids], y[ids], dy[ids], np.full(len(ids), group), orbits
                )
                if row["identity"]["basis"] == "unresolved":
                    h = datasets[0][0]["header"]
                    row["identity"] = {
                        "basis": "identifier" if h.get("header_target") else "position",
                        "value": str(
                            h.get("header_target")
                            or "Source-level position verified by measurement reader"
                        ),
                    }
                row.update(
                    status="analyzed",
                    method="Uncertainty-weighted residual radial-velocity search with a chronological holdout.",
                )
                results.append(
                    {
                        "url": url,
                        "instrument_group": group,
                        "sha256": row["sha256"],
                        "result": result,
                    }
                )
            except (ValueError, RuntimeError, TypeError, np.linalg.LinAlgError) as exc:
                row.update(status="needs_reduction", note=str(exc)[:1700])
    return receipts, phot_rows, results


def ledger_native(target, receipts, skipped, providers, success):
    rows = []
    for p in [*receipts, *skipped]:
        url = link(p.get("url"))
        if not url:
            continue
        verified = bool(success and p.get("rows_used", 0))
        r = {
            "provider": str(p.get("mission") or "MAST"),
            "origin_id": str(p.get("filename") or url)[:512],
            "url": url,
            "classification": "photometry",
            "status": "analyzed"
            if verified
            else "needs_reduction"
            if "reason" in p
            else "found",
            "identity": {
                "basis": "identifier" if p.get("header_target") else "unresolved",
                "value": str(
                    p.get("header_target") or "Awaiting archive file validation"
                ),
            },
            "note": str(
                p.get("reason")
                or p.get("coverage_role")
                or "Available archive product."
            ),
        }
        if p.get("sha256"):
            r["sha256"] = p["sha256"]
        if verified:
            r["method"] = (
                "Joint BJD_TDB multi-season transit search after quality filtering, overlapping-exposure rejection and available catalogue masks."
            )
        if p.get("start_bjd_tdb"):
            r.update(
                start_mjd=p["start_bjd_tdb"] - 2400000.5,
                end_mjd=p["end_bjd_tdb"] - 2400000.5,
                time_scale="Barycentric TDB (BJD minus 2400000.5)",
            )
        rows.append(r)
    return rows, list(
        provider_records(providers, "Mission inventory", "https://mast.stsci.edu/")
    )


def send_ledger(desk, site, key, lease, target, run, records, queries):
    batch = {"records": [], "providers": []}
    index = 0
    size = 0

    def send(final=False):
        desk(
            site,
            key,
            "observations_batch",
            dict(
                batch,
                lease=lease,
                target=target,
                run_id=run,
                batch_index=index,
                search_family="world_inventory",
                final_batch=final,
            ),
        )

    for kind, items in [("records", deduplicate(records)), ("providers", queries)]:
        for item in items:
            length = len(json.dumps(item, ensure_ascii=True).encode()) + 1
            if (
                size + length > 60000
                or len(batch["records"]) + len(batch["providers"]) >= 70
            ):
                send()
                index += 1
                batch = {"records": [], "providers": []}
                size = 0
            batch[kind].append(item)
            size += length
    if size:
        send(True)


def region_run(dossier, args, lease):
    import importlib.util
    import sys

    script = Path(__file__).with_name("sky-observations.py")
    spec = importlib.util.spec_from_file_location("atlas_region_client", script)
    client = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = client
    spec.loader.exec_module(client)
    folder = args.output / re.sub("[^A-Za-z0-9_.-]", "-", str(dossier["target"]["id"]))
    result = client.run_dossier_region(
        dossier,
        folder,
        args.site,
        lease=lease,
        max_services=args.max_services,
        all_cone_catalogues=getattr(args, "all_cone_catalogues", False),
    )
    print(json.dumps(result, default=str), flush=True)
    return f"Regional observation inventory recorded at {folder}."


def main():
    import argparse
    import sys
    import threading
    from types import SimpleNamespace

    from discover import desk, full_run, saved

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--site",
        default=os.getenv(
            "ATLAS_SITE", "https://open-exoplanet-agents.astra376.chatgpt.site"
        ),
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--target",
        help="Claim this desk target, including a field, imported source or RV target.",
    )
    group.add_argument(
        "--dossier", type=Path, help="Analyze a saved dossier locally without posting."
    )
    group.add_argument(
        "--ra",
        type=float,
        help="ICRS right ascension in degrees for an independent coordinate search.",
    )
    parser.add_argument("--dec", type=float)
    parser.add_argument("--name")
    parser.add_argument("--observation-url", action="append", default=[])
    parser.add_argument("--max-services", type=int)
    parser.add_argument(
        "--all-cone-catalogues",
        action="store_true",
        help="Enumerate all registered Simple Cone Search catalogues. The default selects planet-related registry titles and subjects.",
    )
    parser.add_argument("--max-products", type=int)
    parser.add_argument("--max-mib", type=int)
    parser.add_argument("--cache", type=Path, default=Path("atlas-data"))
    parser.add_argument("--output", type=Path, default=Path("atlas-worldwide"))
    a = parser.parse_args()
    lease = None
    key = os.getenv("ATLAS_KEY")
    stop = threading.Event()
    if a.ra is not None or a.dec is not None:
        if (
            a.ra is None
            or a.dec is None
            or not (0 <= a.ra < 360 and -90 <= a.dec <= 90)
        ):
            parser.error("Both valid ICRS coordinates are required.")
        label = a.name or f"ICRS {a.ra:.8f} {a.dec:+.8f}"
        target = {
            "id": f"sky-{a.ra:.8f}-{a.dec:+.8f}",
            "name": label,
            "ra": a.ra,
            "dec": a.dec,
        }
        dossier = {"target": target}
    elif a.dossier:
        dossier = json.loads(a.dossier.read_text())
        dossier = dossier.get("dossier", dossier)
        if "target" not in dossier:
            dossier = {"target": dossier}
    else:
        if not key:
            parser.error(
                "Set ATLAS_KEY to claim work, or supply local coordinates or --dossier."
            )
        claim = (
            {"target": a.target} if a.target else {"search_family": "world_inventory"}
        )
        answer = desk(a.site, key, "claim", dict(claim, role="Catalog check"))
        lease = answer["lease"]
        dossier = answer["dossier"]

        def beat():
            while not stop.wait(300):
                try:
                    desk(a.site, key, "beat", {"lease": lease})
                except (OSError, ValueError, RuntimeError) as exc:
                    print("Lease heartbeat:", exc, file=sys.stderr)

        threading.Thread(target=beat, daemon=True).start()
    target = dossier["target"]
    reason = "World inventory interrupted"
    try:
        if target.get("kind") in {"sky_region", "blind_field"}:
            reason = region_run(dossier, a, lease)
            return
        args = SimpleNamespace(
            **vars(a),
            products=None,
            indexed_only=False,
            trend_days=2,
            min_period=0.5,
            max_period=None,
            max_trials=12000,
            durations_hours=[1.5, 3, 6, 12, 24],
        )
        report = full_run(dossier, None, args)
        data = report["worldwide_inventory"]
        path = a.output / (
            re.sub("[^A-Za-z0-9_.-]", "-", str(target["id"]))
            + "-"
            + report["run_id"]
            + ".json"
        )
        saved(path, report)
        reason = f"{len(data['observations'])} public observation or reference records and {len(data['query_reports'])} archive queries. {report['summary']}"
        if lease:
            send_ledger(
                desk,
                a.site,
                key,
                lease,
                target["id"],
                report["run_id"],
                data["observations"],
                data["query_reports"],
            )
        print(reason)
        print(path)
    finally:
        stop.set()
        if lease:
            desk(a.site, key, "release", {"lease": lease, "reason": reason[:1400]})


if __name__ == "__main__":
    main()
