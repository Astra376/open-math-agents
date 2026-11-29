"""Build the KMTNet main released-season event index. Use --cache for exact snapshots."""

import argparse
import base64
import hashlib
import html
import json
import re
import struct
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
BASE = "https://kmtnet.kasi.re.kr/~ulens/event"
ROW = struct.Struct("<HHii")


def degrees(value, longitude):
    a, m, s = map(float, value.lstrip("+-").split(":"))
    v = a + m / 60 + s / 3600
    return v * 15 if longitude else -v if value.startswith("-") else v


def season(body, year):
    rows = {}
    missing = []
    for tr in re.findall(
        r"<tr\b[^>]*>(.*?)</tr>",
        body.decode("utf-8", errors="replace"),
        re.IGNORECASE | re.DOTALL,
    ):
        event = re.search(
            r"view\.php\?event=KMT-(\d{4})-BLG-(\d{4,5})", tr, re.IGNORECASE
        )
        if not event:
            continue
        assert int(event[1]) == year
        idx = int(event[2])
        cells = [
            html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
            for c in re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.IGNORECASE | re.DOTALL)
        ]
        sky = [c for c in cells if re.fullmatch(r"[+-]?\d{1,2}:\d{2}:\d{2}(\.\d+)?", c)]
        if len(sky) != 2:
            missing.append(idx)
            continue
        ra, dec = degrees(sky[0], True), degrees(sky[1], False)
        assert 0 <= ra < 360 and abs(dec) <= 90
        assert idx not in rows
        rows[idx] = ROW.pack(year, idx, round(ra * 1e6), round(dec * 1e6))
    if not rows:
        raise ValueError(f"No native event rows in {year}")
    return [rows[i] for i in sorted(rows)], missing


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--last-year", type=int)
    args = p.parse_args()
    now = datetime.now(UTC)
    end = now.year - (1 if now.month >= 7 else 2)
    last = args.last_year or end
    if not 2015 <= last <= end:
        raise ValueError(
            "Only seasons released under the published July 1 rule can be indexed."
        )
    args.cache.mkdir(parents=True, exist_ok=True)
    items = []
    reports = []
    for y in range(2015, last + 1):
        url = f"{BASE}/{y}/"
        file = args.cache / f"{y}.html"
        if not file.exists():
            with urlopen(url, timeout=40) as response:
                file.write_bytes(response.read())
        data = file.read_bytes()
        rows, missing = season(data, y)
        items += rows
        reports.append(
            {
                "year": y,
                "url": url,
                "index_sha256": hashlib.sha256(data).hexdigest(),
                "events": len(rows),
                "omitted_missing_position": missing,
            }
        )
    raw = b"".join(items)
    cat = {
        "total": len(items),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "records": base64.b64encode(raw).decode("ascii"),
    }
    (ROOT / "data/kmt-event-index.json").write_text(
        json.dumps(cat, separators=(",", ":")) + "\n"
    )
    summary = {
        "events": len(items),
        "index_sha256": cat["sha256"],
        "reviewed": now.date().isoformat(),
        "seasons": reports,
        "scope": "Positioned event identifiers in the released main KMTNet annual event-finder tables. Multiple identifiers may describe the same astrophysical event. An indexed event needs its own photometry retrieval, status checks and fit. Excludes specialty lists and proprietary seasons.",
        "unit": "catalogued event assignments",
        "policy": "https://kmtnet.kasi.re.kr/ulens/",
        "credit": "This research has made use of publicly available data from the Korea Microlensing Telescope Network (KMTNet). See the original season page for its acknowledgement, required citations and current data policy.",
    }
    (ROOT / "public/research/microlensing/inventory.json").write_text(
        json.dumps(summary, indent=2) + "\n"
    )
    print(
        json.dumps(
            {k: v for k, v in summary.items() if k in ["events", "index_sha256"]}
        )
    )


if __name__ == "__main__":
    main()
