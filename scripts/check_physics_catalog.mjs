// Verify the assembled founding and approved-proposal catalogue used by the desk.
import assert from "node:assert/strict";
import { evidenceCatalog } from "../physics/evidence-catalog.mjs";

import workModes from "../physics/work-modes.json" with { type: "json" };

const ids = new Set();
const text = value => typeof value === "string" && value.trim().length > 0;
const https = value => URL.canParse(value) && new URL(value).protocol === "https:";

assert.ok(evidenceCatalog.length, "The physics catalogue is empty.");
for (const row of evidenceCatalog) {
  const check = (condition, field) => assert.ok(condition, `${row.id || "Unnamed problem"}: invalid ${field}`);
  for (const field of ["id", "title", "question", "brief", "summary", "program", "method"]) check(text(row[field]), field);
  if (!row.proposer || row.workMode !== undefined) check(Object.hasOwn(workModes, row.workMode), "workMode");
  check(!ids.has(row.id), "duplicate ID");
  ids.add(row.id);
  for (const field of ["fields", "deliverables"]) {
    check(Array.isArray(row[field]) && row[field].length && row[field].every(text), field);
  }
  for (const field of ["difficulty", "fame"]) check(Number.isFinite(row[field]) && row[field] >= 0 && row[field] <= 100, field);
  check(Array.isArray(row.sources) && row.sources.length && row.sources.every(s => text(s.label) && https(s.url)), "sources");
  if (row.prize) {
    const { amount, currency, sponsor, url } = row.prize;
    check(Number.isFinite(amount) && amount > 0 && /^[A-Z]{3}$/.test(currency) && text(sponsor) && https(url), "prize");
  }
  const benchmarks = new Set();
  for (const b of row.benchmarks || []) {
    check(text(b.id) && !benchmarks.has(b.id) && text(b.title) && text(b.brief), "benchmark");
    benchmarks.add(b.id);
    const quantities = new Set();
    check(Array.isArray(b.quantities) && b.quantities.length, "benchmark quantities");
    for (const q of b.quantities) {
      check(text(q.key) && !quantities.has(q.key) && text(q.unit) && Number.isFinite(q.expected) &&
        Number.isFinite(q.absTolerance) && q.absTolerance >= 0, "benchmark quantity");
      quantities.add(q.key);
    }
  }
}
console.log(`Prepared ${ids.size} source-linked physics problems.`);
