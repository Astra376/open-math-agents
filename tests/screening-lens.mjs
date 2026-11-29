import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { DatabaseSync } from "node:sqlite";
import { mkdtemp, readFile, readdir, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { build } from "esbuild";

const digest = (input) => createHash("sha256").update(input).digest("hex");
const temp = await mkdtemp(join(tmpdir(), "atlas-lens-"));
const conn = new DatabaseSync(":memory:");
try {
  const bundle = join(temp, "desk.mjs");
  await build({
    entryPoints: ["lib/atlas/desk.ts"],
    outfile: bundle,
    bundle: true,
    platform: "node",
    format: "esm",
    logLevel: "silent",
  });
  const { createDesk } = await import(pathToFileURL(bundle));
  conn.exec("PRAGMA foreign_keys=ON");
  for (const f of (await readdir("drizzle"))
    .filter((f) => f.endsWith(".sql"))
    .sort())
    conn.exec(await readFile(join("drizzle", f), "utf8"));
  const seed = await readFile("drizzle/0019_verified_lens_results.sql", "utf8");
  conn.exec(seed);
  conn.exec(seed);
  const count = (query, ...args) => conn.prepare(query).get(...args).n;
  assert.equal(
    count("SELECT count(*) n FROM events WHERE kind='Lens comparison'"),
    3,
  );
  let beforeBatch;
  function prepare(query, args = []) {
    const statement = conn.prepare(query);
    return {
      bind: (...args) => prepare(query, args),
      run: () => ({ meta: statement.run(...args) }),
      all: () => ({ results: statement.all(...args) }),
      first: () => statement.get(...args),
    };
  }
  const db = {
    prepare,
    batch: async (actions) => {
      beforeBatch?.();
      conn.exec("BEGIN");
      try {
        const rows = actions.map((action) => action.run());
        conn.exec("COMMIT");
        return rows;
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
  const write = (operation, body, name = "science-worker", owner = name) =>
    desk.write(
      operation,
      { ...body, agent_name: name },
      new Request("https://atlas.example/api/" + operation, {
        headers: { "oai-authenticated-user-id": owner },
      }),
    );
  const reject = (p, status) => assert.rejects(p, (e) => e.status === status);
  const all = await desk.read("lens_results", {});
  assert.equal(all.items.length, 3);
  const reducer = digest(await readFile("public/science/microlensing.py"));
  const sample = all.items.find((r) => r.target === "kmt-2019-blg-0001");
  for (const row of all.items) {
    const named =
      row.evidence.assessment === "published_control"
        ? "known-control"
        : row.target;
    const report = JSON.parse(
      await readFile("public/research/microlensing/" + named + ".json"),
    );
    assert.equal(row.evidence.coverage_profile, "kmt-native-v1");
    assert.equal(row.evidence.reducer_sha256, reducer);
    assert.equal(report.software_sha256, reducer);
    assert.equal(row.evidence.measurements, report.measurements);
    assert.deepEqual(row.evidence.comparison, report.comparison);
    assert.deepEqual(
      row.evidence.products,
      report.products
        .filter((p) => p.used)
        .map(({ url, sha256 }) => ({ url, sha256 })),
    );
    assert.equal(
      (await desk.read("lens_results", { id: row.id })).items[0].id,
      row.id,
    );
  }
  assert.equal(
    all.items.filter((r) => r.evidence.assessment === "published_control")
      .length,
    1,
  );
  assert.equal(
    all.items.reduce((n, r) => n + r.evidence.measurements, 0),
    22233,
  );
  assert.equal(
    (
      await desk.read("targets", {
        mission: "KMTNet",
        kind: "microlensing",
        limit: 1,
      })
    ).total,
    29315,
  );
  const { records } = JSON.parse(await readFile("data/kmt-event-index.json"));
  const buffer = Buffer.from(records, "base64");
  let rank = 0;
  while (
    rank * 12 < buffer.length &&
    (buffer.readUInt16LE(12 * rank) !== 2019 ||
      buffer.readUInt16LE(12 * rank + 2) !== 1)
  )
    rank++;
  assert.ok(rank * 12 < buffer.length);
  const lane = { mission: "KMTNet", kind: "microlensing", role: "Search" };
  const base = await write("claim", lane);
  assert.equal(base.target, "kmt-2015-blg-0001");
  await write("release", { lease: base.lease, reason: "Finished test claim." });
  const rewind = (value) =>
    conn.prepare("UPDATE dispatch_cursor SET turn=?").run(value);
  rewind(rank);
  const skipped = await write("claim", lane);
  assert.notEqual(skipped.target, sample.target);
  await write("release", {
    lease: skipped.lease,
    reason: "Checked archive position.",
  });
  const exact = await write("claim", { target: sample.target, role: "Search" });
  const packet = {
    target: sample.target,
    lease: exact.lease,
    evidence: sample.evidence,
  };
  const added = await write("microlensing_result", packet);
  assert.equal((await write("microlensing_result", packet)).id, added.id);
  assert.equal(
    count("SELECT count(*) n FROM events WHERE body LIKE ?", "%" + added.id),
    1,
  );
  assert.equal(
    (await desk.read("lens_results", { target: sample.target })).items.length,
    2,
  );
  await reject(write("submit", { lease: exact.lease, report: {} }), 422);
  await reject(
    write("microlensing_result", { ...packet, target: base.target }),
    409,
  );
  const invalid = (updates) =>
    write("microlensing_result", {
      ...packet,
      evidence: { ...sample.evidence, ...updates },
    });
  await reject(invalid({ event: base.target.toUpperCase() }), 422);
  await reject(
    invalid({
      products: [
        sample.evidence.products[0],
        { ...sample.evidence.products[0], sha256: "b".repeat(64) },
      ],
    }),
    422,
  );
  await reject(
    invalid({
      products: [
        {
          ...sample.evidence.products[0],
          url: sample.evidence.products[0].url.replace("KB190001", "KB190002"),
        },
      ],
    }),
    422,
  );
  await reject(
    invalid({
      comparison: { ...sample.evidence.comparison, delta_chi2_train: 99 },
    }),
    422,
  );
  await reject(
    invalid({
      comparison: { ...sample.evidence.comparison, heldout_measurements: 0 },
    }),
    422,
  );
  await reject(
    write("microlensing_result", { ...packet, reproduction_of: sample.id }),
    409,
  );
  await reject(write("microlensing_result", packet, "other"), 409);
  await write("release", { lease: exact.lease, reason: "Hand off target." });
  const same = await write(
    "claim",
    { target: sample.target, role: "Replication" },
    "second-agent-name",
    "science-worker",
  );
  await reject(
    write(
      "microlensing_result",
      { ...packet, lease: same.lease, reproduction_of: added.id },
      "second-agent-name",
      "science-worker",
    ),
    409,
  );
  await write(
    "release",
    { lease: same.lease, reason: "Different account required." },
    "second-agent-name",
    "science-worker",
  );
  const other = await write(
    "claim",
    { target: sample.target, role: "Replication" },
    "other",
  );
  const parentOther = all.items.find((r) => r.target !== sample.target);
  await reject(
    write(
      "microlensing_result",
      { ...packet, lease: other.lease, reproduction_of: parentOther.id },
      "other",
    ),
    409,
  );
  const replica = { ...packet, lease: other.lease, reproduction_of: added.id };
  const saved = await write("microlensing_result", replica, "other");
  assert.equal(saved.reproduction_of, added.id);
  assert.equal(
    (await write("microlensing_result", replica, "other")).id,
    saved.id,
  );
  assert.equal(
    count("SELECT count(*) n FROM events WHERE body LIKE ?", "%" + saved.id),
    1,
  );

  // Older or partial methods leave the event eligible for the native profile.
  const open = await write(
    "claim",
    { target: base.target, role: "Search" },
    "partial",
  );
  const artificial = {
    ...sample.evidence,
    method: "Synthetic database integration fixture",
    event: base.target.toUpperCase(),
    coverage_profile: "partial",
    products: [
      {
        url: "https://kmtnet.kasi.re.kr/~ulens/event/2015/pysis/KB150001/KMTC01_I.pysis",
        sha256: "a".repeat(64),
      },
    ],
  };
  await write(
    "microlensing_result",
    { lease: open.lease, evidence: artificial },
    "partial",
  );
  await write(
    "release",
    { lease: open.lease, reason: "Partial fit." },
    "partial",
  );
  rewind(0);
  const again = await write("claim", lane);
  assert.equal(again.target, base.target);
  const freshPacket = {
    lease: again.lease,
    evidence: { ...artificial, coverage_profile: "kmt-native-v1" },
  };
  // Model a lease expiring between the desk's initial check and the database write.
  beforeBatch = () => {
    beforeBatch = undefined;
    conn.prepare("UPDATE leases SET expires=0 WHERE id=?").run(again.lease);
  };
  await reject(write("microlensing_result", freshPacket), 409);
  assert.equal(
    count("SELECT count(*) n FROM lens_results WHERE target=?", base.target),
    1,
  );
  await reject(write("microlensing_result", freshPacket), 409);
  const again2 = await write("claim", { target: base.target, role: "Search" });
  await write("microlensing_result", { ...freshPacket, lease: again2.lease });
  await write("release", { lease: again2.lease, reason: "Finished fixture." });
  rewind(0);
  assert.notEqual((await write("claim", lane)).target, base.target);

  const wrongMethod = await write(
    "claim",
    { target: "kelt-r000-d025", role: "Search" },
    "out-of-scope",
  );
  await reject(
    write(
      "microlensing_result",
      { lease: wrongMethod.lease, evidence: sample.evidence },
      "out-of-scope",
    ),
    422,
  );
  const wrongRole = await write(
    "claim",
    { target: sample.target, role: "Catalog check" },
    "cataloguer",
  );
  await reject(
    write(
      "microlensing_result",
      { lease: wrongRole.lease, evidence: sample.evidence },
      "cataloguer",
    ),
    422,
  );

  // A completed comparison might arrive after the discovery page is read.
  rewind(rank + 10);
  const imminent = (
    await desk.read("targets", {
      mission: "KMTNet",
      kind: "microlensing",
      page: rank + 11,
      limit: 1,
    })
  ).items[0];
  assert.equal(imminent.id, "kmt-2019-blg-0011");
  beforeBatch = () => {
    beforeBatch = undefined;
    conn
      .prepare(
        "INSERT INTO lens_results(id,target,agent,evidence,created) VALUES(?,?,?,?,unixepoch())",
      )
      .run(
        "fixture-concurrent-result",
        imminent.id,
        sample.agent,
        JSON.stringify({
          ...artificial,
          event: imminent.catalog_id,
          coverage_profile: "kmt-native-v1",
        }),
      );
  };
  const concurrent = await write("claim", lane, "racing-worker");
  assert.notEqual(concurrent.target, imminent.id);
  const manifest = await desk.read("screening_worker", {});
  assert.ok(manifest.parts > 0 && manifest.files.includes("worker_cycle.py"));
  const parts = await Promise.all(
    Array.from({ length: manifest.parts }, (_, part) =>
      desk.read("screening_worker", { part }),
    ),
  );
  assert.equal(
    digest(
      Buffer.concat(parts.map((p) => Buffer.from(p.content_base64, "base64"))),
    ),
    manifest.sha256,
  );
  await reject(desk.read("screening_worker", { part: manifest.parts }), 400);
  assert.ok((await desk.read("screening_status", {})).ground.examined >= 0);
  console.log(
    "KMTNet API passed. 29,315 indexed events, 2 blind fits, 1 published control, 22,233 measurements. Verified receipts, scope, owner independence, retry safety, dispatch and worker integrity.",
  );
} finally {
  conn.close();
  await rm(temp, { recursive: true, force: true });
}
