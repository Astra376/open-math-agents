"""Run the original v7 scientific work from the exact released source files.

Use 'partition --dossier DOSSIER --max-sources N --cache DIR --output REPORT'
to reproduce a native ground-survey receipt. Use 'calibration --cache DIR
--out DIR' for the full matched benchmark. The original benchmark uses the
v6 commit from the repository history. Measured CPU times can differ.
"""

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RELEASE = ROOT / "public/research/calibration"
ARCHIVE_SHA256 = "8963cb9f66b0140e4be4c9c63880da3fa83f8cb314f72f0109e2c93d88ab8a3f"
ENTRIES = {
    "calibration": "scripts/discovery/ground-recovery.py",
    "partition": "public/science/ground_surveys.py",
}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ENTRIES:
        raise SystemExit(__doc__)
    source = (RELEASE / "ground-search-v7.zip").read_bytes()
    if hashlib.sha256(source).hexdigest() != ARCHIVE_SHA256:
        raise ValueError("Historical source archive SHA-256 mismatch")
    hashes = json.loads((RELEASE / "summary.json").read_text())["client_hashes"]
    entry = ENTRIES[sys.argv[1]]
    args = sys.argv[2:]
    env = os.environ.copy()
    if sys.argv[1] == "calibration":
        args = ["--manifest", str(RELEASE / "inputs.json"), *args]
        env["GIT_DIR"] = subprocess.check_output(
            ["git", "rev-parse", "--absolute-git-dir"], cwd=ROOT, text=True
        ).strip()
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(io.BytesIO(source)) as z:
        for name in (*ENTRIES.values(), "public/science/ground_hypotheses.py"):
            data = z.read(name)
            if hashlib.sha256(data).hexdigest() != hashes[Path(name).name]:
                raise ValueError("Released profile fingerprint mismatch: " + name)
            path = Path(tmp) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return subprocess.run(
            [sys.executable, str(Path(tmp) / entry), *args], env=env, check=False
        ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
