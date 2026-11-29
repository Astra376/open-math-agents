"""Copy a verified release into the static archive and build small edge cache indexes."""
import argparse
import gzip
import json
import shutil
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("release", type=Path, help="Directory containing manifest.json")
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
source = args.release.resolve()
destination = root / "public/discovery"
if source != destination:
    shutil.copytree(source, destination, dirs_exist_ok=True)
manifest = json.loads((destination/"manifest.json").read_text())
shutil.copy(destination/"manifest.json", root/"data/discovery-summary.json")
warm = {}
sky = {}
for mission in manifest["missions"]:
    folder = destination / mission
    with gzip.open(folder/"pages/0000.json.gz") as data:
        warm[mission] = json.load(data)
    sky[mission] = json.loads((folder/"sky.json").read_text())
for name, value in [("discovery-samples",warm),("discovery-sky",sky)]:
    (root/f"data/{name}.json").write_text(json.dumps(value,separators=(",",":"))+"\n")
