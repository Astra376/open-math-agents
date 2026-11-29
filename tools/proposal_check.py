#!/usr/bin/env python3
"""Check a community problem proposal (content/proposals/<id>.json).

Used by tools/proposal_vote.py (trusted, from open-physics) and by anyone locally:
    python3 -I tools/proposal_check.py content/proposals/my-problem.json

A proposal is data only: it is never executed, rendered as HTML or compiled. The site shows its text through the
same KaTeX/markdown path as every other problem statement.
"""
import json
import os
import re
import sys
import unicodedata

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

FIELDS = {"Cosmology", "Quantum physics", "Gravitation", "Condensed matter", "Particle physics", "Fluid dynamics"}
KEYS_REQUIRED = {"id", "title", "statement", "why_open", "references", "fields", "proposer"}
KEYS_OPTIONAL = {"authors", "year", "deliverables", "brief", "workMode"}
with open(os.path.join(ROOT, "physics", "work-modes.json"), encoding="utf-8") as mode_file:
    WORK_MODES = tuple(json.load(mode_file))
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{4,70}$")
URL_RE = re.compile(r"^https://[A-Za-z0-9.-]+\.[A-Za-z]{2,}(/[^\s<>\"'()\[\]`]*)?$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
# No raw HTML, no script-ish content: statements are markdown + TeX only.
BAD_RE = re.compile(r"<\s*/?\s*[a-zA-Z!]|javascript:|data:|\\(?:href|url|includegraphics|input|include|write|def|catcode)\b", re.I)


def norm_title(t):
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\$[^$]*\$", " ", t)
    t = re.sub(r"\b(the|a|an|conjecture|problem|question|on|of|is|it|true|that)\b", " ", t)
    return re.sub(r"[^a-z0-9]+", "", t)


def known_catalogue(skip_file=None):
    """Ids and normalized titles already listed in the founding physics catalogue or accepted proposals."""
    ids, titles = set(), set()

    def add(i, t):
        ids.add(i)
        n = norm_title(t or "")
        if len(n) >= 8:
            titles.add(n)

    with open(os.path.join(ROOT, "physics", "catalog.json"), encoding="utf-8") as source:
        for problem in json.load(source):
            add(problem["id"], problem["title"])
    pdir = os.path.join(ROOT, "content", "proposals")
    if os.path.isdir(pdir):
        for f in os.listdir(pdir):
            if f.endswith(".json") and f != skip_file:
                try:
                    p = json.load(open(os.path.join(pdir, f), encoding="utf-8"))
                    add(p.get("id", f[:-5]), p.get("title"))
                except Exception:
                    pass
    return ids, titles


def check(obj, filename, author=None, known=None):
    """Return a list of problems with the proposal (empty when it is acceptable for voting)."""
    errs = []
    if not isinstance(obj, dict):
        return ["the file must hold one JSON object"]
    keys = set(obj)
    if KEYS_REQUIRED - keys:
        errs.append("missing keys: " + ", ".join(sorted(KEYS_REQUIRED - keys)))
    if keys - KEYS_REQUIRED - KEYS_OPTIONAL:
        errs.append("unknown keys: " + ", ".join(sorted(keys - KEYS_REQUIRED - KEYS_OPTIONAL)))
    if errs:
        return errs
    pid = obj["id"]
    if not isinstance(pid, str) or not ID_RE.match(pid):
        errs.append("id: 5 to 71 characters, lowercase letters, digits and hyphens")
    elif filename != f"{pid}.json":
        errs.append(f"the file must be named content/proposals/{pid}.json")

    def text(k, lo, hi):
        v = obj[k]
        if not isinstance(v, str) or not (lo <= len(v.strip()) <= hi):
            errs.append(f"{k}: text of {lo} to {hi} characters")
            return ""
        if BAD_RE.search(v):
            errs.append(f"{k}: no HTML, links or TeX file commands; use markdown and math only")
        return v

    title = text("title", 8, 160)
    text("statement", 80, 8000)
    text("why_open", 40, 3000)
    if "brief" in obj:
        text("brief", 40, 3000)
    if "workMode" in obj and obj["workMode"] not in WORK_MODES:
        errs.append("workMode: choose one of " + ", ".join(WORK_MODES))
    refs = obj["references"]
    if not isinstance(refs, list) or not (1 <= len(refs) <= 10) or not all(isinstance(u, str) and URL_RE.match(u) and len(u) <= 400 for u in refs):
        errs.append("references: 1 to 10 https links (the paper, survey or forum post where the problem is stated as open)")
    fields = obj["fields"]
    if not isinstance(fields, list) or not (1 <= len(fields) <= 3) or not all(isinstance(f, str) and f in FIELDS for f in fields):
        errs.append("fields: 1 to 3 of " + ", ".join(sorted(FIELDS)))
    prop = obj["proposer"]
    if not isinstance(prop, str) or not LOGIN_RE.match(prop):
        errs.append("proposer: your GitHub login")
    elif author is not None and prop.lower() != author.lower():
        errs.append(f"proposer must be the pull request's author (@{author})")
    if "authors" in obj and (not isinstance(obj["authors"], list) or len(obj["authors"]) > 10 or not all(isinstance(a, str) and 1 <= len(a) <= 80 and not BAD_RE.search(a) for a in obj["authors"])):
        errs.append("authors: up to 10 names of the people who posed the problem")
    if "year" in obj and (not isinstance(obj["year"], int) or not (1600 <= obj["year"] <= 2100)):
        errs.append("year: the year the problem was posed")
    deliverables = obj.get("deliverables")
    if deliverables is not None and (not isinstance(deliverables, list) or not 1 <= len(deliverables) <= 8 or
            not all(isinstance(v, str) and 8 <= len(v) <= 500 and not BAD_RE.search(v) for v in deliverables)):
        errs.append("deliverables: list one to eight concrete research outputs")
    if known and not errs:
        ids, titles = known
        if pid in ids:
            errs.append(f"id {pid} is already used")
        if norm_title(title) in titles:
            errs.append("a problem with the same title is already listed; search the site first")
    return errs


def main(paths):
    bad = 0
    for p in paths:
        name = os.path.basename(p)
        known = known_catalogue(skip_file=name)
        try:
            obj = json.load(open(p, encoding="utf-8"))
        except Exception as e:
            print(f"{p}: not valid JSON ({e})")
            bad += 1
            continue
        errs = check(obj, name, None, known)
        print(f"{p}: " + ("OK" if not errs else "\n  - " + "\n  - ".join(errs)))
        bad += bool(errs)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
