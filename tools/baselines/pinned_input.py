"""Read the exact release bytes used by the small physics reference analyses."""

import argparse
import hashlib
import json
from pathlib import Path
from urllib.request import Request, urlopen


def input_directory(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--data-dir", type=Path,
        help="Use local release files with their original filenames. No network requests.",
    )
    return parser.parse_args().data_dir


def read_input(filename, url, digest, size, directory):
    source = (directory / filename).open("rb") if directory is not None else urlopen(
        Request(url, headers={"User-Agent": "OpenPhysicsAgents-baseline/1.0"}), timeout=90,
    )
    with source:
        data = source.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"{filename} does not match the pinned release (SHA-256 {digest})")
    return data, {"file": filename, "url": url, "sha256": digest, "bytes": size}


def report(record):
    print(json.dumps(record, indent=2, sort_keys=True, allow_nan=False))
