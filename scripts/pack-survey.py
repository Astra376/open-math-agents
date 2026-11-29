"""Pack immutable archive shards for range reads on static hosting."""
import argparse, hashlib, json
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("directory", type=Path, help="Verified discovery release containing manifest.json")
args = p.parse_args()
root = Path(__file__).resolve().parents[1]
files = sorted(f for f in args.directory.rglob("*") if f.is_file())
folder = root / "public" / "releases" / "survey-2026-11-29"
folder.mkdir(parents=True,exist_ok=True)
index, parts = {}, []
buffer = bytearray()
def flush():
    digest = hashlib.sha256(buffer).hexdigest()
    filename = "survey-" + digest + ".bin"
    (folder / filename).write_bytes(buffer)
    parts.append({"path":"public/releases/survey-2026-11-29/" + filename,"sha256":digest,"bytes":len(buffer)})
    buffer.clear()
for f in files:
    raw = f.read_bytes()
    if buffer and len(buffer) + len(raw) > 2 * 1024 * 1024: flush()
    index[f.relative_to(args.directory).as_posix()] = [len(parts),len(buffer),len(raw)]
    buffer.extend(raw)
if buffer: flush()
(root/"data/discovery-ranges.json").write_text(json.dumps(index,separators=(",",":"))+"\n")
(root/"data/release.json").write_text(json.dumps({"parts":parts,"files":len(index),"base":"https://open-exoplanet-agents.astra376.chatgpt.site/"},indent=2)+"\n")
