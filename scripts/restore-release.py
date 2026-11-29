"""Verify and restore the release files required for a checkout and offline local serving."""
from concurrent.futures import ThreadPoolExecutor
import hashlib,json,os
from pathlib import Path
from urllib.request import urlopen
from urllib.error import URLError
from tempfile import NamedTemporaryFile
root=Path(__file__).resolve().parents[1]
manifest=json.loads((root/"data/release.json").read_text())
def restore(item):
    path=root/item["path"]
    if path.is_file() and path.stat().st_size==item["bytes"] and hashlib.sha256(path.read_bytes()).hexdigest()==item["sha256"]: return
    path.parent.mkdir(parents=True,exist_ok=True)
    error=None
    for base in [os.environ.get("EXOPLANET_RELEASE_BASE") or manifest["base"]]:
        try:
            with urlopen(base.rstrip("/")+"/"+item["path"].removeprefix("public/"),timeout=120) as response:
                data=response.read()
            if len(data)!=item["bytes"] or hashlib.sha256(data).hexdigest()!=item["sha256"]: raise ValueError("Release checksum mismatch: "+item["path"])
            with NamedTemporaryFile(dir=path.parent,delete=False) as tmp:
                tmp.write(data)
            os.replace(tmp.name,path)
            return
        except (OSError,ValueError,URLError) as exc: error=exc
    raise RuntimeError("Could not restore "+item["path"]) from error
with ThreadPoolExecutor(max_workers=4) as pool: list(pool.map(restore,manifest["parts"]))
print("Verified",len(manifest["parts"]),"survey packs containing",manifest["files"],"archive index files.")
