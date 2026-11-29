"""Match the public CoRoT faint-star inventory to confirmed NASA planetary systems."""

import argparse
import gzip
import hashlib
import json
import math
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen
from datetime import UTC, datetime

QUERY = "SELECT pl_name,hostname,ra,dec,pl_orbper,pl_tranmid,pl_trandur,tran_flag,pl_tsystemref FROM ps WHERE default_flag=1 AND ((ra BETWEEN 85 AND 115) OR (ra BETWEEN 265 AND 300)) AND dec BETWEEN -20 AND 20"
URL = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync?" + urlencode(
    {"query": QUERY, "format": "json"}
)
ROOT = Path(__file__).resolve().parents[2] / "public/research/corot"


def make(raw):
    planets = json.loads(raw)
    sky = {}
    for planet in planets:
        a, d = planet["ra"], planet["dec"]
        sky.setdefault((int(a * 100), math.floor(d * 100)), []).append(planet)
    hosts = {}
    for p in sorted((ROOT / "hosts").glob("*.json.gz")):
        for host, a5, d5, *_ in json.loads(gzip.decompress(p.read_bytes())):
            a, d = a5 / 100000, d5 / 100000
            ix = int(100 * a)
            iy = math.floor(100 * d)
            for i in (ix - 1, ix, ix + 1):
                for j in (iy - 1, iy, iy + 1):
                    for pl in sky.get((i, j), []):
                        sep = 3600 * math.hypot(
                            (a - pl["ra"]) * math.cos(math.radians(d)), d - pl["dec"]
                        )
                        if sep > 2 or not pl["pl_orbper"]:
                            continue
                        timescale = pl["pl_tsystemref"]
                        row = {
                            "name": pl["pl_name"],
                            "period_days": pl["pl_orbper"],
                            "duration_hours": pl["pl_trandur"],
                            "epoch_jd": pl["pl_tranmid"],
                            "epoch_time_standard": timescale,
                            "match": "within_2_arcsec",
                            "separation_arcsec": round(sep, 4),
                            "disposition": "Published planet near aperture",
                            "source": "NASA Exoplanet Archive PS",
                            "source_url": "https://exoplanetarchive.ipac.caltech.edu/overview/"
                            + pl["pl_name"].replace(" ", "%20"),
                        }
                        if (
                            timescale
                            and timescale.upper().replace(" ", "_")
                            in ("BJD_TDB", "BJD-TDB")
                            and pl["pl_tranmid"]
                        ):
                            row["epoch_bjd_tdb"] = pl["pl_tranmid"]
                        hosts.setdefault(host, []).append(row)
    return {
        "source": URL,
        "checked_at": datetime.now(UTC).isoformat(),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "catalog_rows": len(planets),
        "matched_hosts": len(hosts),
        "matched_planets": sum(map(len, hosts.values())),
        "scope": "Default published planetary-system solutions within the two mission-sky boxes, associated within 2 arcseconds. Candidate catalogues, other apertures and all ephemeris harmonics require further checks. Epochs without an explicitly declared BJD TDB reference remain unconverted.",
        "hosts": hosts,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--response", type=Path)
    args = parser.parse_args()
    raw = (
        args.response.read_bytes() if args.response else urlopen(URL, timeout=60).read()
    )
    result = make(raw)
    (ROOT / "catalog-associations.json").write_text(json.dumps(result, indent=2) + "\n")
    print(result["matched_hosts"], result["matched_planets"])
