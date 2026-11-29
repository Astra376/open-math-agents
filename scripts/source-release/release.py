"""Publish an immutable Git bundle alongside an already-built physics Worker."""
import argparse
import hashlib
import html
import json
import re
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
CHUNK_SIZE = 12 * 1024 * 1024
UPSTREAM = "https://github.com/lefttosolve2/open-math-agents"
SHA256 = re.compile(r"[0-9a-f]{64}")
GIT_OID = re.compile(r"[0-9a-f]{40}")


def read_header(stream):
    first = stream.readline(100)
    if first not in (b"# v2 git bundle\n", b"# v3 git bundle\n"):
        raise ValueError("Expected a Git bundle")
    refs, prerequisites = {}, []
    for line in iter(lambda: stream.readline(8192), b"\n"):
        if not line or not line.endswith(b"\n") or stream.tell() > 1024 * 1024:
            raise ValueError("Invalid Git bundle header")
        if line.startswith(b"@"):
            continue
        oid, _, name = line.decode().rstrip("\n").partition(" ")
        if not GIT_OID.fullmatch(oid.removeprefix("-")):
            raise ValueError("Expected SHA-1 Git objects")
        if oid.startswith("-"):
            prerequisites.append(oid[1:])
        else:
            refs[name] = oid
    offset = stream.tell()
    if stream.read(4) != b"PACK" or "refs/heads/main" not in refs:
        raise ValueError("Bundle must contain a Git pack and refs/heads/main")
    return refs, prerequisites, offset


def make_manifest(bundle, prior_path):
    with bundle.open("rb") as source:
        refs, prerequisites, offset = read_header(source)
        commit = refs["refs/heads/main"]
        if prerequisites or refs.get("HEAD", commit) != commit:
            raise ValueError("The full bundle must contain a self-contained main branch")
        source.seek(0)
        digest, chunks = hashlib.sha256(), []
        while data := source.read(CHUNK_SIZE):
            digest.update(data)
            chunks.append({"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})

    sha = digest.hexdigest()
    locations = {}
    if prior_path:
        prior = json.loads(prior_path.read_text())
        if prior["chunkSize"] != CHUNK_SIZE or not SHA256.fullmatch(prior["sha256"]):
            raise ValueError("Invalid prior release namespace or chunk size")
        for i, chunk in enumerate(prior["chunks"]):
            release = chunk.get("sourceRelease", prior["sha256"])
            index = chunk.get("sourceIndex", i)
            if (not SHA256.fullmatch(release) or not SHA256.fullmatch(chunk["sha256"])
                    or type(index) is not int or index < 0):
                raise ValueError("Invalid physical chunk location in prior manifest")
            locations.setdefault((chunk["sha256"], chunk["size"]), []).append((release, index))

    for i, chunk in enumerate(chunks):
        matches = locations.get((chunk["sha256"], chunk["size"]), [])
        if matches:
            release, index = next((loc for loc in matches if loc[1] == i), matches[0])
            if release != sha:
                chunk["sourceRelease"] = release
            if index != i:
                chunk["sourceIndex"] = index
    return dict(commit=commit, sha256=sha, size=bundle.stat().st_size,
                packOffset=offset, chunkSize=CHUNK_SIZE, chunks=chunks)


def origin_url(value):
    parts = urlsplit(value)
    local = parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if ((parts.scheme != "https" and not local) or not parts.hostname or parts.username
            or parts.password or parts.path.strip("/") or parts.query or parts.fragment):
        raise ValueError("Specify an HTTPS origin or a local HTTP test server")
    return parts.scheme + "://" + parts.netloc


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def source_page(origin, manifest, base):
    origin = html.escape(origin, quote=True)
    delta = ""
    if base:
        delta = f"""<details><summary>Fetch the changes from the upstream fork point</summary>
<pre>git init -b main open-physics-agents
cd open-physics-agents
git fetch --no-tags {UPSTREAM}.git {base}
curl -fL {origin}/source/physics-changes.bundle -o .git/physics-changes.bundle
git fetch .git/physics-changes.bundle refs/heads/main
git switch -C main FETCH_HEAD</pre>
<p><a href="./physics-changes.bundle" download>Download the changes</a> ·
<a href="{UPSTREAM}/tree/{base}">Browse the fork point</a></p></details>"""
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Download the physics repository</title>
<style>html{{color-scheme:light dark}}body{{max-width:52rem;margin:8vh auto;padding:0 1.2rem;font:17px/1.6 system-ui}}h1{{font:2.1rem Georgia,serif}}pre{{padding:1rem;overflow:auto;border:1px solid #9996;border-radius:.4rem}}a{{color:inherit}}code{{overflow-wrap:anywhere}}</style>
<main><a href="/">← Physics desk</a><h1>Download the physics repository</h1>
<pre>git clone {origin}/open-physics-agents.git</pre>
<p>Revision <code>{manifest["commit"]}</code></p>
<p><a href="/open-physics-agents-repository.bundle" download>Download the complete Git bundle</a>
({manifest["size"]:,} bytes) · <a href="./manifest.json">Release manifest and SHA-256 checksums</a></p>
{delta}</main></html>
"""


def attach(args):
    dist = args.dist.resolve()
    server, client = dist / "server", dist / "client/source"
    app, wrapped = server / "index.js", server / "physics-app.js"
    config, hosting = server / "wrangler.json", dist / ".openai/hosting.json"
    worker_config = json.loads(config.read_text())
    hosting_config = json.loads(hosting.read_text()) if hosting.exists() else None
    if wrapped.exists() or Path(worker_config["main"]) != Path("index.js") or not app.is_file():
        raise ValueError("Attach to a clean build with dist/server/index.js as its entry")
    if hosting_config is not None and hosting_config.get("r2") not in (None, "SOURCE_RELEASE"):
        raise ValueError("This hosting project already uses its R2 binding for another purpose")
    buckets = worker_config.setdefault("r2_buckets", [])
    if not any(b.get("binding") == "SOURCE_RELEASE" for b in buckets):
        buckets.append({"binding": "SOURCE_RELEASE", "bucket_name": args.bucket})
    manifest = make_manifest(args.bundle, args.prior_manifest)
    if args.expected_commit and manifest["commit"] != args.expected_commit:
        raise ValueError("Bundle commit differs from the requested revision")
    base = None
    if args.delta:
        with args.delta.open("rb") as stream:
            refs, prerequisites, _ = read_header(stream)
        if refs["refs/heads/main"] != manifest["commit"] or len(prerequisites) != 1:
            raise ValueError("Delta must connect exactly one upstream fork point to the published revision")
        if args.delta.stat().st_size > 25 * 1024 * 1024:
            raise ValueError("Delta exceeds the static asset size limit")
        base, = prerequisites
    # Build the wrapper separately so esbuild cannot bundle or change the application.
    with tempfile.TemporaryDirectory(dir=server) as scratch:
        tmp = Path(scratch)
        write_json(tmp / "manifest.json", manifest)
        shutil.copyfile(HERE / "serve-release.mjs", tmp / "serve-release.mjs")
        entry = tmp / "entry.mjs"
        entry.write_text('''import {makeReleaseHandler} from "./serve-release.mjs";
import manifest from "./manifest.json";
import app from "./physics-app.js";
export * from "./physics-app.js";
const release = makeReleaseHandler(manifest);
export default {...app, async fetch(req, env, ctx) {
  return await release(req, env) || app.fetch(req, env, ctx);
}};''')
        esbuild = HERE.parents[1] / "node_modules/.bin/esbuild"
        subprocess.run([esbuild, entry, "--format=esm", "--target=es2022", "--bundle",
                        "--external:./physics-app.js", "--outfile=" + str(tmp / "index.js")], check=True)
        client.mkdir(parents=True, exist_ok=True)
        if args.delta:
            shutil.copyfile(args.delta, client / "physics-changes.bundle")
        (client / "index.html").write_text(source_page(args.origin, manifest, base))
        shutil.copyfile(tmp / "manifest.json", client / "manifest.json")
        write_json(config, worker_config)
        if hosting_config is not None:
            hosting_config["r2"] = "SOURCE_RELEASE"
            write_json(hosting, hosting_config)
        app.rename(wrapped)
        (tmp / "index.js").replace(app)
    print(manifest["commit"], manifest["sha256"], client / "manifest.json")


def upload(args):
    manifest = json.loads(args.manifest.read_text())
    # Compare every digest before the first request, including locations reused from prior releases.
    actual = make_manifest(args.bundle, None)
    for field in ("commit", "sha256", "size", "chunkSize", "packOffset"):
        if manifest[field] != actual[field]:
            raise ValueError(f"Supplied bundle differs from the published {field}")
    for recorded, local in zip(manifest["chunks"], actual["chunks"], strict=True):
        if recorded["sha256"] != local["sha256"] or recorded["size"] != local["size"]:
            raise ValueError("Supplied bundle differs from the published chunks")
    with args.bundle.open("rb") as stream:
        for index, chunk in enumerate(manifest["chunks"]):
            if not args.all and "sourceRelease" in chunk:
                stream.seek(chunk["size"], 1)
                continue
            data = stream.read(chunk["size"])
            if hashlib.sha256(data).hexdigest() != chunk["sha256"]:
                raise ValueError("Bundle changed during upload")
            request = urllib.request.Request(f"{args.origin}/release-chunk/{index}", data=data, method="PUT")
            with urllib.request.urlopen(request, timeout=120) as response:
                if response.status not in (201, 204):
                    raise ValueError(f"Unexpected upload status {response.status}")
            print(f"Chunk {index} verified", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    attach_parser = actions.add_parser("attach", help="Attach the source routes to an existing build")
    attach_parser.add_argument("--dist", type=Path, default=Path("dist"))
    attach_parser.add_argument("--delta", type=Path)
    attach_parser.add_argument("--prior-manifest", type=Path)
    attach_parser.add_argument("--expected-commit")
    attach_parser.add_argument("--bucket", default="physics-public-repository")
    upload_parser = actions.add_parser("upload", help="Upload the locally verified chunks to the deployed Worker")
    upload_parser.add_argument("--manifest", type=Path, default=Path("dist/client/source/manifest.json"))
    upload_parser.add_argument("--all", action="store_true", help="Also upload reused chunks when populating a fresh bucket")
    for cli in (attach_parser, upload_parser):
        cli.add_argument("--origin", required=True, type=origin_url)
        cli.add_argument("--bundle", required=True, type=Path)
    args = parser.parse_args()
    try:
        (attach if args.action == "attach" else upload)(args)
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")
