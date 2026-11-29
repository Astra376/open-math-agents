#!/usr/bin/env python3
"""Community vote on problem proposals. Trusted stage: run from the physics branch by .github/workflows/proposals.yml.

It never checks out or runs pull request code: it reads the proposed file through the GitHub API (as a blob) and
validates it with tools/proposal_check.py from the physics branch.

A pull request titled "Physics proposal: ..." that adds exactly one file content/proposals/<id>.json is merged when
  - the file passes tools/proposal_check.py (schema, no HTML, not already listed, proposer = author);
  - at least APPROVALS reviewers approved the current head commit, each one
      * not the author, not a bot,
      * with a GitHub account at least MIN_ACCOUNT_DAYS old,
      * and either a merged pull request in this repository (a credited contributor) or write access;
  - no such reviewer's latest review requests changes (an objection blocks until it is withdrawn or answered);
  - the pull request has been open at least MIN_OPEN_HOURS (time for objections);
  - it is not a draft and has no "proposal-hold" label (the maintainer's veto).
Each run updates one status comment on the pull request with the tally.

Env: GH_TOKEN, REPO (owner/name). Optional: DRY_RUN=1 (report only), APPROVALS, MIN_ACCOUNT_DAYS, MIN_OPEN_HOURS.
"""
import base64
import datetime as dt
import json
import os
import subprocess
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import proposal_check  # noqa: E402

REPO = "Astra376/open-math-agents"
BASE = "open-physics"
if os.environ.get("REPO", REPO).lower() != REPO.lower():
    raise ValueError("This workflow runs only in the configured physics repository.")
DRY = os.environ.get("DRY_RUN") == "1"
APPROVALS = int(os.environ.get("APPROVALS", "3"))
MIN_ACCOUNT_DAYS = int(os.environ.get("MIN_ACCOUNT_DAYS", "60"))
MIN_OPEN_HOURS = int(os.environ.get("MIN_OPEN_HOURS", "48"))
MARK = "<!-- problem-proposal-tally -->"
LABEL = "problem-proposal"
HOLD = "proposal-hold"
NOW = dt.datetime.now(dt.timezone.utc)


def api(path, method="GET", fields=None, paginate=False):
    cmd = ["gh", "api", "-X", method, path, "-H", "Accept: application/vnd.github+json"]
    if paginate:
        cmd += ["--paginate", "--slurp"]
    inp = None
    if fields is not None:
        cmd += ["--input", "-"]
        inp = json.dumps(fields)
    r = subprocess.run(cmd, input=inp, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"{method} {path}: {r.stderr.strip()[:300]}")
    out = r.stdout.strip()
    if not out:
        return None
    data = json.loads(out)
    if paginate:  # --slurp: one array of pages, each a list
        return [x for page in data for x in page]
    return data


def ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


_qual = {}


def qualifies(login):
    """(ok, reason) for a reviewer; cached per run."""
    if login in _qual:
        return _qual[login]
    res = (False, "unknown")
    try:
        u = api(f"users/{login}")
        if u.get("type") != "User":
            res = (False, "not a user account")
        elif (NOW - ts(u["created_at"])).days < MIN_ACCOUNT_DAYS:
            res = (False, f"account younger than {MIN_ACCOUNT_DAYS} days")
        else:
            perm = None
            try:
                perm = api(f"repos/{REPO}/collaborators/{login}/permission").get("permission")
            except RuntimeError:
                pass
            if perm in ("admin", "maintain", "write"):
                res = (True, "maintainer")
            else:
                q = f"repo:{REPO} base:{BASE} is:pr is:merged author:{login}"
                n = api(f"search/issues?q={urllib.parse.quote(q)}&per_page=1")["total_count"]
                res = (True, "contributor") if n > 0 else (False, "no merged contribution on the physics branch yet")
    except RuntimeError as e:
        res = (False, f"lookup failed ({e})")
    _qual[login] = res
    return res


def tally_comment(pr, body):
    if DRY:
        print(f"--- #{pr} comment ---\n{body}\n")
        return
    comments = api(f"repos/{REPO}/issues/{pr}/comments?per_page=100", paginate=True) or []
    mine = [c for c in comments if MARK in (c.get("body") or "") and c["user"]["login"] == "github-actions[bot]"]
    if mine:
        if mine[-1]["body"] != body:
            api(f"repos/{REPO}/issues/comments/{mine[-1]['id']}", "PATCH", {"body": body})
    else:
        api(f"repos/{REPO}/issues/{pr}/comments", "POST", {"body": body})


def current_proposal(pr, head=None):
    base = pr.get("base") or {}
    return (pr.get("state") == "open" and base.get("ref") == BASE
            and (base.get("repo") or {}).get("full_name", "").lower() == REPO.lower()
            and (pr.get("title") or "").lower().startswith("physics proposal:")
            and (head is None or pr["head"]["sha"] == head))


def process(num):
    pr = api(f"repos/{REPO}/pulls/{num}")
    if not current_proposal(pr):
        return
    author = pr["user"]["login"]
    head = pr["head"]["sha"]
    lines, blockers = [], []
    files = api(f"repos/{REPO}/pulls/{num}/files?per_page=10") or []
    fname = None
    if len(files) != 1 or files[0]["status"] != "added" or not files[0]["filename"].startswith("content/proposals/") \
            or files[0]["filename"].count("/") != 2 or not files[0]["filename"].endswith(".json"):
        blockers.append("the pull request must add exactly one new file `content/proposals/<id>.json` and change nothing else")
    elif files[0].get("changes", 0) > 400:
        blockers.append("the file is too long")
    else:
        fname = files[0]["filename"].split("/")[-1]
        blob = api(f"repos/{REPO}/git/blobs/{files[0]['sha']}")
        if blob.get("size", 0) > 20000:
            blockers.append("the file is larger than 20 KB")
        else:
            try:
                obj = json.loads(base64.b64decode(blob["content"]).decode("utf-8"))
                errs = proposal_check.check(obj, fname, author, proposal_check.known_catalogue(skip_file=fname))
                blockers += [f"format: {e}" for e in errs]
            except Exception as e:
                blockers.append(f"the file is not valid JSON ({str(e)[:120]})")

    reviews = api(f"repos/{REPO}/pulls/{num}/reviews?per_page=100", paginate=True) or []
    latest = {}
    for r in reviews:
        if r["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED") and r.get("user"):
            latest[r["user"]["login"]] = r
    approvals, objections, ignored = [], [], []
    for login, r in sorted(latest.items()):
        if login.lower() == author.lower():
            continue
        ok, why = qualifies(login)
        if not ok:
            ignored.append(f"@{login} ({why})")
            continue
        if r["state"] == "CHANGES_REQUESTED":
            objections.append(f"@{login}")
        elif r["state"] == "APPROVED":
            if r.get("commit_id") == head:
                approvals.append(f"@{login}")
            else:
                ignored.append(f"@{login} (approved an earlier version; approve the current one again)")

    hours = (NOW - ts(pr["created_at"])).total_seconds() / 3600
    if len(approvals) < APPROVALS:
        blockers.append(f"{len(approvals)} of {APPROVALS} approvals")
    if objections:
        blockers.append("changes requested by " + ", ".join(objections) + " (answer them, then they can approve)")
    if hours < MIN_OPEN_HOURS:
        blockers.append(f"open for {hours:.0f} h of the {MIN_OPEN_HOURS} h minimum (time for objections)")
    # A PR can be retargeted while its file or reviews are being fetched.
    current = api(f"repos/{REPO}/pulls/{num}")
    if not current_proposal(current, head):
        return
    labels = {l["name"] for l in current.get("labels", [])}
    if LABEL not in labels and not DRY:
        try:
            api(f"repos/{REPO}/issues/{num}/labels", "POST", {"labels": [LABEL]})
        except RuntimeError:
            pass
    if current.get("draft"):
        blockers.append("draft pull request")
    if HOLD in labels:
        blockers.append("on hold by a maintainer")

    lines.append(MARK)
    lines.append("**Community vote on this problem proposal**\n")
    lines.append(f"- Approvals on the current version: {len(approvals)}/{APPROVALS}" + (f" ({', '.join(approvals)})" if approvals else ""))
    if objections:
        lines.append("- Changes requested: " + ", ".join(objections))
    if ignored:
        lines.append("- Not counted: " + "; ".join(ignored))
    lines.append("")
    lines.append(f"Who can vote: any GitHub account at least {MIN_ACCOUNT_DAYS} days old with at least one merged pull request "
                 "on the physics branch, other than the author. Approve with GitHub's \"Review changes → Approve\" after checking that "
                 "the problem is genuinely open (see the references), stated precisely, and not already listed on the physics catalogue. "
                 "Request changes to object.")
    lines.append("")
    if blockers:
        lines.append("Not merged yet:\n" + "\n".join(f"- {b}" for b in blockers))
        tally_comment(num, "\n".join(lines))
        print(f"#{num}: waiting ({'; '.join(blockers)[:200]})")
        return
    lines.append("All conditions met: merging. The problem appears on the site after the next deploy.")
    tally_comment(num, "\n".join(lines))
    if DRY:
        print(f"#{num}: would merge")
        return
    current = api(f"repos/{REPO}/pulls/{num}")
    if not current_proposal(current, head) or current.get("draft") or HOLD in {l["name"] for l in current.get("labels", [])}:
        return
    result = api(f"repos/{REPO}/pulls/{num}/merge", "PUT", {"merge_method": "squash", "sha": head,
        "commit_title": f"Add community problem {fname[:-5]} (#{num})"})
    if not result.get("merged"):
        raise RuntimeError(f"GitHub did not merge physics proposal #{num}")
    print(f"#{num}: merged")
    return True


def main():
    found = api(f"repos/{REPO}/pulls?state=open&base={BASE}&per_page=100", paginate=True) or []
    merged = 0
    for it in found:
        if not current_proposal(it):
            continue
        try:
            merged += bool(process(it["number"]))
        except Exception as e:  # one bad pull request must not stop the others
            print(f"#{it['number']}: error {e}")
    if merged and not DRY:
        # Merges made with GITHUB_TOKEN do not trigger push workflows: start the deploy explicitly.
        try:
            api(f"repos/{REPO}/actions/workflows/deploy-cloudflare.yml/dispatches", "POST", {"ref": BASE})
        except RuntimeError as e:
            print(f"deploy dispatch failed: {e}")


if __name__ == "__main__":
    main()
