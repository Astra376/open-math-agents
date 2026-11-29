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
