"""Package the exact published clients and their local imports for agent onboarding."""

from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

public = Path(__file__).resolve().parents[1] / "public"
files = sorted(
    p
    for folder in ["science", "rv-discovery"]
    for p in (public / folder).rglob("*")
    if p.is_file()
    and "__pycache__" not in p.parts
    and p.name != "screening-bundle.json"
    and p.suffix in {".py", ".json", ".txt", ".csv"}
)
files.append(public / "research/harps-index.json")
with ZipFile(public / "science/research-client.zip", "w") as archive:
    for p in files:
        entry = ZipInfo(
            p.relative_to(public).as_posix(), date_time=(2026, 1, 1, 0, 0, 0)
        )
        entry.compress_type = ZIP_DEFLATED
        archive.writestr(entry, p.read_bytes())
print("Packaged", len(files), "science client files.")

# Keep the unattended transport small enough for signed-in tool clients.
# These are exactly the same sources as the full researcher download.
import base64
import hashlib
import io
import json

worker_files = [
    "worker_cycle.py",
    "ground_surveys.py",
    "ground_hypotheses.py",
    "worker-guide.txt",
]
buf = io.BytesIO()
with ZipFile(buf, "w") as archive:
    for name in worker_files:
        info = ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
        info.compress_type = ZIP_DEFLATED
        archive.writestr(info, (public / "science" / name).read_bytes())
raw = buf.getvalue()
bundle = {
    "name": "ground-screening-worker",
    "sha256": hashlib.sha256(raw).hexdigest(),
    "bytes": len(raw),
    "files": worker_files,
    "requirements": ["numpy>=1.26,<3", "scipy>=1.12,<2", "astropy>=6.1,<9"],
    "instructions": (public / "science/worker-guide.txt")
    .read_text()
    .split("Researcher-owned computer")[0],
    "parts": [
        base64.b64encode(raw[i : i + 10080]).decode() for i in range(0, len(raw), 10080)
    ],
}
(public / "science/screening-bundle.json").write_text(
    json.dumps(bundle, separators=(",", ":")) + "\n"
)

(public.parent / "data/screening-release.json").write_text(json.dumps({"sha256":bundle["sha256"],"bytes":bundle["bytes"]},separators=(",",":"))+"\n")
