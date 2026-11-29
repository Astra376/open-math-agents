#!/usr/bin/env python3
"""Fake the GitHub API subset used by the physics shell client. Local files only."""
import base64
import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def main():
    args = sys.argv[1:]
    assert args.pop(0) == "api"
    method = "GET"
    if args[0] == "--method":
        _, method, *args = args
    route = urlsplit(args.pop(0))
    data = json.load(sys.stdin) if "--input" in args else {}
    stored = Path(os.environ["MOCK_GITHUB"])
    root = "lefttosolve2/open-math-agents"
    repo = "Astra376/open-math-agents"
    target = "open-physics"
    tip = "2" * 40
    handle = os.environ.get("MOCK_LOGIN", "owner")
    mode = os.environ.get("MOCK_MODE", "new")
    fork = repo if handle == "Astra376" else handle + "/" + ("renamed" if mode == "renamed" else "open-math-agents")
    base = "repos/" + repo
    mine = "repos/" + fork
    records = json.loads(stored.read_text()) if stored.exists() else {
        "content": {}, "refs": {"main": "1" * 40}, "prs": [], "writes": [], "forks": 0,
    }
    path = route.path
    query = parse_qs(route.query)
    metadata = {"owner": {"login": handle}, "full_name": fork, "fork": True, "source": {"full_name": root},
                "parent": {"full_name": root if mode == "renamed" else repo}}
    if path == "user":
        result = {"login": handle}
    elif path == base:
        result = {"full_name": repo, "source": {"full_name": root}}
    elif path == mine:
        result = metadata if records["forks"] or mode == "renamed" else None
    elif path == "repos/" + handle + "/open-math-agents":
        result = None
    elif path == "user/repos":
        assert query["affiliation"] == ["owner"]
        result = [metadata] if mode == "renamed" else []
    elif path == base + "/forks":
        assert handle != "Astra376" and not records["forks"]
        if mode == "renamed":
            print("gh: You already have a fork of this repository. (HTTP 422)", file=sys.stderr)
            return 1
        records["forks"] += 1
        result = metadata
    elif path == base + "/pulls" and method == "GET":
        head = query["head"][0].split(":", 1)[1]
        assert query["base"] == [target]
        result = [p for p in records["prs"] if p["head"]["ref"] == head and p["base"]["ref"] == target]
    elif path == base + "/pulls":
        assert data["base"] == target
        head = data["head"].split(":")[-1]
        assert data["head"] == (head if mine == base else handle + ":" + head)
        result = {"number": 42, "state": "open", "html_url": "https://github.com/" + repo + "/pull/42",
                  "user": {"login": handle}, "base": {"ref": target, "repo": {"full_name": repo}},
                  "head": {"ref": head, "repo": {"full_name": fork}}}
        records["prs"].append(result)
    elif path == base + "/git/ref/heads/" + target:
        result = {"object": {"sha": tip}}
    elif path == mine + "/git/commits/" + tip:
        result = {"sha": tip}
    elif path.startswith(mine + "/git/ref/heads/"):
        head = path.partition("/git/ref/heads/")[2]
        result = {"object": {"sha": records["refs"][head]}} if head in records["refs"] else None
    elif path == mine + "/git/refs":
        assert data["sha"] == tip and data["ref"].startswith("refs/heads/physics/")
        records["refs"][data["ref"].removeprefix("refs/heads/")] = data["sha"]
        result = {"ok": True}
    elif "/contents/" in path:
        filename = path.partition("/contents/")[2]
        if method == "PUT":
            assert path.startswith(mine + "/")
            key = data["branch"] + ":" + filename
            old = records["content"].get(key)
            assert data.get("sha") == (old["sha"] if old else None)
            val = {"sha": hashlib.sha1(base64.b64decode(data["content"])).hexdigest(), "content": data["content"]}
            records["content"][key] = val
            records["writes"].append(key)
            result = val
        else:
            result = records["content"].get(query["ref"][0] + ":" + filename)
    else:
        raise AssertionError(path)
    stored.write_text(json.dumps(records))
    if result is None:
        print("gh: Not Found (HTTP 404)", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
