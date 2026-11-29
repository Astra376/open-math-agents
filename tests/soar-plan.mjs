import assert from "node:assert/strict";
import test from "node:test";
import { targetPlan } from "../lib/atlas/data-sources.ts";

const db = {
  prepare() {
    return { bind() { return {
      async all() { return {results: []}; },
      async first() { return null; }
    }; } };
  }
};

const star = {
  id: "tic-158623531", name: "TOI 246", catalog_id: "TIC 158623531",
  kind: "candidate", mission: "TESS", ra: 24.16805, dec: -50.65919
};
const imaging = (plan) => plan.steps.find((step) => step.url === "/science/speckle_imaging.py");

test("SOAR integration offers the exact target, filter and coordinate only for observed TIC IDs", async () => {
  const step = imaging(await targetPlan(db, star));
  assert.ok(step.detail.includes("--tic 158623531 --filter I --position 24.16805 -50.65919"));
  assert.equal(imaging(await targetPlan(db, {...star, catalog_id:"TIC 1"})), undefined);
  assert.equal(imaging(await targetPlan(db, {...star, aliases:["TIC 1"]})), undefined);
  assert.equal(imaging(await targetPlan(db, {...star, catalog_id:null})), undefined);
});
