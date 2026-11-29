"""Publish approved JSON proposals through the same catalogue as the founding research questions."""
from pathlib import Path
import importlib.util
import json

root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("proposal_check", root / "tools/proposal_check.py")
validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validator)

rows = []
for source in sorted((root / "content/proposals").glob("*.json")):
    obj = json.loads(source.read_text())
    errors = validator.check(obj, source.name, known=validator.known_catalogue(source.name))
    if errors:
        raise ValueError(f"{source.name}: {', '.join(errors)}")
    rows.append({
        "id": obj["id"], "title": obj["title"], "question": obj["statement"],
        "brief": obj.get("brief", obj["why_open"]), "whyOpen": obj["why_open"], "summary": obj["statement"], "program": obj["fields"][0],
        "fields": obj["fields"], "difficulty": 50, "fame": 0,
        "sources": [{"label": url, "url": url} for url in obj["references"]],
        "deliverables": obj.get("deliverables", ["Document the evidence, assumptions, limitations and reproducible artifacts for one bounded contribution."]),
        "method": "Community-proposed research brief", "proposer": obj["proposer"],
        **{key: obj[key] for key in ("authors", "year", "workMode") if key in obj}
    })
(root / "physics/community.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
