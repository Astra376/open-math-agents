import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { DatabaseSync } from "node:sqlite";
import { mkdtemp, readFile, readdir, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { build } from "esbuild";

const temp = await mkdtemp(join(tmpdir(), "atlas-coverage-"));
const hash = (s) => createHash("sha256").update(s).digest("hex");
try {
  const file = join(temp, "desk.mjs");
  await build({
    entryPoints: ["lib/atlas/desk.ts"],
    outfile: file,
    bundle: true,
    platform: "node",
    format: "esm",
    logLevel: "silent",
  });
  const { createDesk } = await import(pathToFileURL(file));
  const conn = new DatabaseSync(":memory:");
  conn.exec("PRAGMA foreign_keys=ON");
  for (const path of (await readdir("drizzle"))
    .filter((s) => s.endsWith(".sql"))
    .sort())
    conn.exec(await readFile(join("drizzle", path), "utf8"));
  const prepare = (query, args = []) => {
    const statement = conn.prepare(query);
    return {
      bind: (...values) => prepare(query, values),
      run: () => ({ meta: statement.run(...args) }),
      all: () => ({ results: statement.all(...args) }),
      first: () => statement.get(...args),
    };
  };
  const db = {
    prepare,
    batch: async (operations) => {
      conn.exec("BEGIN");
      try {
        const r = operations.map((q) => q.run());
        conn.exec("COMMIT");
        return r;
      } catch (e) {
        conn.exec("ROLLBACK");
        throw e;
      }
    },
  };
  const desk = createDesk(
    db,
    undefined,
    undefined,
    async (path) => new Response(await readFile("public/" + path.slice(1))),
  );
  const req = (name) =>
    new Request("https://atlas.test/api/coverage", {
      headers: { "oai-authenticated-user-id": name },
    });
  const write = (op, b, name = "worker") =>
    desk.write(op, { ...b, agent_name: name }, req(name));
  const reject = (promise, status) =>
    assert.rejects(promise, (e) => e.status === status);
  const mission = "Local test programme";
  const target = (
    await write("import_target", {
      name: "Local test host",
      mission,
      catalog_id: "TEST-01",
      ra: 15.1,
      dec: 24,
      source_url: "https://archive.stsci.edu/",
      data_url: "https://archive.stsci.edu/missions/",
    })
  ).target;
  const { lease } = await write("claim", { target });
  const run_id = "test-history-01",
    search_family = "full_history_v2";
  const common = { lease, target, run_id, search_family };
  const { lease: other } = await write(
    "claim",
    { target, role: "Replication" },
    "other",
  );
  const quick = {
    outcome: "no_signal",
    method: "Earlier tranche",
    summary: "A small identified cadence tranche.",
    profile_id: "old-tranche",
    complete_for_profile: true,
    products: [{ url: "https://example.org/a", sha256: hash("a") }],
  };
  await write("coverage", { lease, report: quick });
  await write("release", { lease, reason: "Test lease handoff" });
  const next = await write("claim", { mission, kind: "blind" });
  assert.equal(next.target, target);
  common.lease = next.lease;
  const batch = (i) =>
    Array.from({ length: i === 6 ? 50 : 100 }, (_, j) => {
      const id = 100 * i + j;
      return {
        url: `https://archive.stsci.edu/test/${id}.fits`,
        sha256: hash("photometry" + id),
      };
    });
  await reject(
    write(
      "coverage_batch",
      { ...common, batch_index: 0, products: batch(0) },
      "other",
    ),
    409,
  );
  const receipts = [];
  for (let i = 0; i < 7; i++)
    receipts.push(
      await write("coverage_batch", {
        ...common,
        batch_index: i,
        products: batch(i),
      }),
    );
  assert.deepEqual(
    (
      await write("coverage_batch", {
        ...common,
        batch_index: 0,
        products: batch(0),
      })
    ).sha256,
    receipts[0].sha256,
  );
  await reject(
    write("coverage_batch", { ...common, batch_index: 0, products: batch(1) }),
    409,
  );
  const report = {
    run_id,
    search_family,
    batch_count: 7,
    product_count: 650,
    manifest_sha256: hash(receipts.map((r) => r.sha256).join("\n")),
    outcome: "joint_screened",
    inventory_checked_at: new Date().toISOString(),
    method: "Joint transit search",
    summary: "One joint search of the entire current inventory.",
    profile_id: "joint-test",
    eligible_products: 650,
    remaining_products: 0,
    inventory_complete: true,
    complete_for_profile: true,
    full_history: { baseline_days: 103.2, cadences: 30001 },
  };
  await reject(write("coverage", { lease: other, report }, "other"), 409);
  await reject(
    write("coverage", {
      lease: common.lease,
      report: { ...report, batch_count: 6 },
    }),
    409,
  );
  await reject(
    write("coverage", {
      lease: common.lease,
      report: { ...report, product_count: 649, eligible_products: 649 },
    }),
    409,
  );
  await reject(
    write("coverage", {
      lease: common.lease,
      report: { ...report, manifest_sha256: hash("wrong order") },
    }),
    409,
  );
  await reject(
    write("coverage", {
      lease: common.lease,
      report: { ...report, inventory_complete: false },
    }),
    422,
  );
  await reject(
    write("coverage", {
      lease: common.lease,
      report: { ...report, full_history: { cadences: 0 } },
    }),
    422,
  );
  await reject(
    write("coverage", {
      lease: common.lease,
      report: { ...report, inventory_checked_at: "2099-08-26T00:00:00Z" },
    }),
    422,
  );
  const done = await write("coverage", { lease: common.lease, report });
  assert.equal(done.duplicate, false);
  assert.equal(done.manifest.product_count, 650);
  assert.equal(
    (await write("coverage", { lease: common.lease, report })).duplicate,
    true,
  );
  assert.equal(
    (await desk.read("coverage_manifest", { manifest: done.manifest.id }))
      .sha256,
    report.manifest_sha256,
  );
  assert.equal(
    (
      await desk.read("coverage_manifest", {
        manifest: done.manifest.id,
        batch_index: 6,
      })
    ).products.length,
    50,
  );
  await reject(
    write("coverage_batch", { ...common, batch_index: 7, products: batch(7) }),
    409,
  );
  const row = conn
    .prepare("SELECT report FROM coverage WHERE id=?")
    .get(done.id);
  assert.equal("products" in JSON.parse(row.report), false);
  assert.ok(row.report.length < 1900);
  await write("release", { lease: common.lease, reason: "Search complete" });
  await write("release", { lease: other, reason: "Checks complete" }, "other");
  // An archived stellar run alone cannot suppress a target that lacks a current federated inventory.
  const missingWorld = await write("claim", { mission, kind: "blind" });
  assert.equal(missingWorld.target, target);
  await write("observations_batch", {
    lease: missingWorld.lease,
    target,
    run_id: "wide-01",
    search_family: "world_inventory",
    batch_index: 0,
    final_batch: true,
    providers: [
      {
        provider: "Target archive",
        query_url: "https://example.org/tap",
        status: "complete",
        checked_at: new Date().toISOString(),
        row_count: 0,
      },
    ],
  });
  await write("release", {
    lease: missingWorld.lease,
    reason: "Scoped worldwide checks recorded",
  });
  await reject(write("claim", { mission, kind: "blind" }), 409);
  const rerun = await write("claim", { target });
  assert.equal(rerun.target, target);
  await write("release", {
    lease: rerun.lease,
    reason: "Explicit rerun allowed",
  });
  conn
    .prepare(
      "UPDATE coverage SET report=json_set(report,'$.inventory_checked_at',strftime('%Y-%m-%dT%H:%M:%SZ','now','-31 days')) WHERE id=?",
    )
    .run(done.id);
  assert.equal(
    (await write("claim", { mission, search_family })).target,
    target,
  );
  console.log(
    "Passed 650-product full-history round trip, checksum/count validation, retry, lease isolation, retained historical reads, legacy coverage, explicit claims and inventory refresh.",
  );
} finally {
  await rm(temp, { force: true, recursive: true });
}
