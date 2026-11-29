import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { mkdtemp, readFile, readdir, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { build } from "esbuild";

const temp = await mkdtemp(join(tmpdir(), "atlas-ground-"));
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
  let conn = new DatabaseSync(":memory:");
  conn.exec("PRAGMA foreign_keys=ON");
  for (const path of (await readdir("drizzle"))
    .filter((s) => s.endsWith(".sql") && (s < "0015" || s.startsWith("0016")))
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
  const id = "KELT_S17_lc_055224_V01_east";
  const target = "kelt-r000-d025";
  const archiveRows = ["east", "west"].map((side, i) => ({
    kelt_sourceid: id,
    kelt_orientation: side,
    proc_type: "raw",
    kelt_proc_version: "V01",
    kelt_field: "S17",
    ra: 0.51898,
    dec: -64.63406,
    npts: [3318, 4356][i],
  }));
  let requests = 0,
    offline = false,
    expire = false;
  const desk = createDesk(
    db,
    undefined,
    undefined,
    async (path) => new Response(await readFile("public/" + path.slice(1))),
    async (url) => {
      requests++;
      if (offline)
        return new Response("Archive temporarily unavailable", { status: 503 });
      if (expire) conn.exec("UPDATE leases SET expires=0 WHERE role='Search'");
      const { origin, searchParams } = new URL(url);
      assert.equal(origin, "https://exoplanetarchive.ipac.caltech.edu");
      const query = searchParams.get("query");
      assert.match(
        query,
        /WHERE \(ra >= 0 AND ra < 1 AND dec >= -65 AND dec < -64\)/,
      );
      assert.match(
        query,
        /ORDER BY kelt_sourceid,kelt_orientation,proc_type,kelt_proc_version$/,
      );
      const start = query.includes("kelt_orientation>'east'")
        ? 1
        : query.includes("kelt_orientation>'west'")
          ? 2
          : 0;
      return Response.json(
        archiveRows.slice(
          start,
          start + Number(query.match(/SELECT TOP (\d+)/)[1]),
        ),
      );
    },
  );
  const sources = await desk.read("data_sources", {
    method: "transit",
    mode: "numerical",
    q: "KELT",
  });
  assert.ok(
    sources.items.some((s) => s.id === "kelt" && s.access_checks.length),
  );
  const plan = await desk.read("data_plan", { target });
  assert.equal(plan.target.id, target);
  assert.match(plan.steps[0].url, /ground_progress/);
  assert.ok(
    plan.source_groups.some(
      (g) =>
        g.method === "transit" && g.sources.some((s) => s.id === "superwasp"),
    ),
  );
  const write = (op, body, name = "worker") =>
    desk.write(
      op,
      { ...body, agent_name: name },
      new Request("https://atlas.example/api/" + op, {
        headers: { "oai-authenticated-user-id": name },
      }),
    );
  const reject = (p, status) => assert.rejects(p, (e) => e.status === status);
  const queue = await desk.read("programs", {});
  const wasp = queue.find((p) => p.mission === "SuperWASP"),
    kelt = queue.find((p) => p.mission === "KELT");
  assert.deepEqual(
    [wasp.total, wasp.products, kelt.total, kelt.products],
    [31209, 17971001, 19810, 7670549],
  );
  const found = await desk.read("targets", { mission: "KELT", q: target });
  assert.equal(found.items[0].partition.expected_products, 2);
  assert.equal(
    (await desk.read("targets", { kind: "ground_partition", limit: 1 })).total,
    51019,
  );
  const pick = await write("claim", { mission: "SuperWASP", role: "Search" });
  assert.equal(pick.dossier.target.mission, "SuperWASP");
  assert.equal(pick.dossier.target.kind, "ground_partition");
  const one = await write("claim", { target, role: "Search" }),
    lease = one.lease;
  assert.equal(one.dossier.ground_progress.status, "unstarted");
  assert.equal(one.dossier.followup.length, 1);
  const reviewer = await write(
    "claim",
    { target, role: "Replication" },
    "peer",
  );
  const v1 = "Ground photometry BLS v1; chronological locked-ephemeris holdout";
  const v2 =
    "Ground photometry v2; frozen multi-period BLS, residual and sparse-event screens";
  const sparse = {
    kind: "single_event",
    epoch_archive_day: 2457000,
    event_epochs: [2457000],
    duration_hours: 2,
    depth_ppm: 4200,
    time_system: "archive BJD",
    detail: "Synthetic isolated dip for the regression test.",
  };
  const periodic = {
    ...sparse,
    kind: "periodic",
    period_days: 3,
    holdout_events: 2,
    holdout_event_score: 5,
  };
  delete periodic.event_epochs;
  const objects = archiveRows.map((row, i) => ({
    key: [id, row.kelt_orientation, "raw", "V01"].join("|"),
    object_id: id,
    ra: row.ra,
    dec: row.dec,
    data_url:
      "https://exoplanetarchive.ipac.caltech.edu/data/ETSS/KELT2/001/000/01/KELT_S17_lc_" +
      ["055224", "054687"][i] +
      "_V01_" +
      row.kelt_orientation +
      "_raw_lc.tbl",
    status: i ? "insufficient" : "lead",
    samples: i ? 3 : 3000,
    sha256: (i ? "1" : "0").repeat(64),
    period_days: 2.95,
    method: i ? v2 : v1,
    ...(i ? { hypotheses: [sparse] } : {}),
    detail: "No accepted quality flags",
  }));
  const packet = {
    lease,
    previous_cursor: null,
    objects: objects.slice(0, 1),
    exhausted: false,
  };
  await reject(
    write("ground_checkpoint", { ...packet, lease: reviewer.lease }, "peer"),
    403,
  );
  await reject(write("submit", { lease, report: {} }), 422);
  await reject(write("coverage", { lease, report: {} }), 422);
  await reject(write("ground_checkpoint", { ...packet, exhausted: true }), 409);
  await reject(
    write("ground_checkpoint", { ...packet, objects: [objects[1]] }),
    409,
  );
  await reject(
    write("ground_checkpoint", {
      ...packet,
      objects: [{ ...objects[0], ra: 1 }],
    }),
    409,
  );
  await reject(
    write("ground_checkpoint", {
      ...packet,
      objects: [{ ...objects[0], samples: 100000 }],
    }),
    409,
  );
  offline = true;
  await reject(write("ground_checkpoint", packet), 503);
  offline = false;
  expire = true;
  await reject(write("ground_checkpoint", packet), 409);
  assert.equal((await desk.read("ground_progress", { target })).examined, 0);
  expire = false;
  packet.lease = (await write("claim", { target, role: "Search" })).lease;
  const [ack, again] = await Promise.all([
    write("ground_checkpoint", packet),
    write("ground_checkpoint", packet),
  ]);
  assert.equal(Number(ack.duplicate) + Number(again.duplicate), 1);
  const n = requests;
  assert.equal((await write("ground_checkpoint", packet)).duplicate, true);
  assert.equal(requests, n);
  await reject(
    write("ground_checkpoint", {
      ...packet,
      objects: [{ ...objects[0], method: "Different result" }],
    }),
    409,
  );
  const progress = await desk.read("ground_progress", {
    target,
    status: "lead",
  });
  assert.equal(progress.examined, 1);
  assert.equal(progress.screened, 1);
  assert.equal(progress.status, "in_progress");
  const host = (
    await desk.read("target", { target: progress.items[0].host_target })
  ).target;
  assert.equal(host.catalog_id, id);
  assert.equal(host.ground_partition, target);
  assert.deepEqual([host.ra, host.dec], [objects[0].ra, objects[0].dec]);
  assert.equal(
    conn
      .prepare("SELECT COUNT(*) AS n FROM events WHERE kind='Ground lead'")
      .get().n,
    1,
  );
  await write("release", { lease: packet.lease, reason: "Hand off cursor" });
  const resumed = await write(
    "claim",
    { mission: "KELT", kind: "ground_partition", role: "Search" },
    "second",
  );
  assert.equal(resumed.target, target);
  assert.equal(resumed.dossier.ground_progress.cursor, objects[0].key);
  const final = await write(
    "ground_checkpoint",
    {
      lease: resumed.lease,
      previous_cursor: objects[0].key,
      objects: [objects[1]],
      exhausted: true,
    },
    "second",
  );
  assert.equal(final.progress.examined, 2);
  assert.equal(final.progress.insufficient, 1);
  assert.equal(final.progress.status, "enumerated_with_gaps");
  const waitingRecheck = await desk.read("ground_rechecks", {
    target,
    status: "pending",
  });
  assert.equal(waitingRecheck.total, 1);
  const remeasure = {
    lease: resumed.lease,
    sequence: 1,
    objects: [{ ...objects[0], method: v2, hypotheses: [sparse, periodic] }],
  };
  await reject(
    write(
      "ground_recheck",
      {
        ...remeasure,
        objects: [{ ...remeasure.objects[0], sha256: "f".repeat(64) }],
      },
      "second",
    ),
    409,
  );
  await reject(
    write(
      "ground_recheck",
      {
        ...remeasure,
        objects: [
          {
            ...remeasure.objects[0],
            hypotheses: [{ ...sparse, period_days: 2 }],
          },
        ],
      },
      "second",
    ),
    422,
  );
  const reanalysis = await write("ground_recheck", remeasure, "second");
  assert.equal(reanalysis.duplicate, false);
  assert.equal(
    (await write("ground_recheck", remeasure, "second")).duplicate,
    true,
  );
  assert.equal((await desk.read("ground_progress", { target })).examined, 2);
  assert.equal(
    (await desk.read("ground_rechecks", { target, status: "pending" })).total,
    0,
  );
  assert.equal(
    (
      await desk.read("ground_rechecks", {
        target,
        sequence: 1,
        status: "finished",
      })
    ).items[0].rechecked_objects[0].method,
    v2,
  );
  let cases = await desk.read("anomaly_queue", { target: host.id });
  assert.equal(cases.total, 2);
  assert.equal(cases.items[0].kind, "periodic");
  const anomaly = cases.items[1].id;
  const sample = (await desk.read("anomaly_queue", { id: anomaly })).items[0];
  assert.equal(sample.period_days, null);
  assert.equal(sample.observation_count, 2);
  assert.deepEqual(
    sample.observations.map((o) => o.sha256).sort(),
    objects.map((o) => o.sha256).sort(),
  );
  assert.equal(sample.observations.find((o) => o.recheck).method, v2);
  assert.equal(sample.observations[0].evidence.kind, "single_event");
  assert.ok(
    (await desk.read("target", { target: host.id })).anomalies.items.some(
      (c) => c.id === anomaly,
    ),
  );
  const hostLease = await write(
    "claim",
    { role: "Follow-up", search_family: "anomaly_review" },
    "triager",
  );
  assert.equal(hostLease.target, host.id);
  assert.equal(hostLease.dossier.anomalies.total, 2);
  assert.equal(
    (await desk.read("anomaly_queue", { status: "claimed", target: host.id }))
      .total,
    2,
  );
  await reject(
    write(
      "claim",
      { role: "Follow-up", search_family: "anomaly_review" },
      "other",
    ),
    409,
  );
  const result = {
    lease: hostLease.lease,
    anomaly,
    disposition: "needs_data",
    reason: "No independent observation at this measured time.",
    evidence_url: objects[0].data_url,
    expected_revision: 0,
  };
  const review = await write("anomaly_review", result, "triager");
  assert.equal(review.status, "waiting");
  assert.equal(
    (await write("anomaly_review", result, "triager")).duplicate,
    true,
  );
  await reject(
    write(
      "anomaly_review",
      { ...result, reason: "Conflict", expected_revision: 0 },
      "triager",
    ),
    409,
  );
  const reopened = await write(
    "anomaly_review",
    {
      ...result,
      disposition: "reopen",
      reason: "Additional exposure found.",
      expected_revision: 1,
    },
    "triager",
  );
  assert.equal(reopened.revision, 2);
  const closed = await write(
    "anomaly_review",
    {
      ...result,
      disposition: "instrumental",
      reason: "A detector feature coincides with the dip.",
      expected_revision: 2,
    },
    "triager",
  );
  assert.equal(closed.status, "resolved");
  assert.equal(
    (await desk.read("anomaly_queue", { id: anomaly })).items[0].reviews.length,
    3,
  );
  await write(
    "release",
    { lease: hostLease.lease, reason: "Case review complete." },
    "triager",
  );
  assert.equal(
    (await desk.read("anomaly_queue", { status: "open", target: host.id }))
      .total,
    1,
  );
  const paged = await desk.read("ground_progress", { target, limit: 1 });
  assert.equal(paged.next_after, 1);
  assert.deepEqual(
    (await desk.read("ground_progress", { target, after: 1 })).items.map(
      (r) => r.key,
    ),
    [objects[1].key],
  );
  await write(
    "release",
    { lease: resumed.lease, reason: "Hand off finished survey" },
    "second",
  );
  const next = await write(
    "claim",
    { mission: "KELT", kind: "ground_partition", role: "Search" },
    "second",
  );
  assert.notEqual(next.target, target);
  const mixed = [];
  for (let i = 0; i < 3; i++)
    mixed.push(
      (
        await write(
          "claim",
          { role: "Search", search_family: "transit_discovery" },
          "mixed" + i,
        )
      ).dossier.target.kind,
    );
  assert.deepEqual(mixed, ["blind", "blind", "ground_partition"]);
  const migration = await readFile(
    "drizzle/0015_verified_ground_searches.sql",
    "utf8",
  );
  const checkSeed = async () => {
    const waspProgress = await desk.read("ground_progress", {
      target: "superwasp-r019-d042",
    });
    assert.equal(waspProgress.status, "enumerated_with_gaps");
    assert.equal(waspProgress.examined, 8);
    assert.equal(waspProgress.screened, 5);
    assert.equal(waspProgress.insufficient, 3);
  };
  // An upgrade preserves an existing worker's incompatible first checkpoint.
  conn.exec(migration);
  conn.exec(migration);
  await checkSeed();
  assert.equal((await desk.read("ground_progress", { target })).leads, 1);
  assert.equal(
    conn
      .prepare(
        "SELECT COUNT(*) AS n FROM events WHERE kind='Survey checkpoint' AND target='superwasp-r019-d042'",
      )
      .get().n,
    1,
  );
  const checkOverview = async (fully, screened) => {
    const overview = await desk.read("overview", {});
    assert.equal(overview.ground_examined, 10);
    assert.equal(overview.ground_screened, screened);
    assert.equal(overview.ground_enumerated, 2);
    assert.equal(overview.ground_fully_screened, fully);
  };
  await checkOverview(0, 6);
  conn.close();
  conn = new DatabaseSync(":memory:");
  conn.exec("PRAGMA foreign_keys=ON");
  for (const path of (await readdir("drizzle"))
    .filter((s) => s.endsWith(".sql"))
    .sort())
    conn.exec(await readFile(join("drizzle", path), "utf8"));
  conn.exec(migration);
  await checkSeed();
  await checkOverview(1, 7);
  const seeded = await desk.read("ground_progress", { target });
  assert.equal(seeded.status, "complete");
  assert.equal(seeded.screened, 2);
  const verifiedRechecks = await desk.read("ground_rechecks", {
    status: "finished",
  });
  assert.equal(verifiedRechecks.total, 2);
  assert.equal(
    verifiedRechecks.items.reduce((n, r) => n + r.expected_products, 0),
    10,
  );
  assert.equal(
    (await desk.read("ground_rechecks", { status: "pending" })).total,
    0,
  );
  assert.equal(
    conn.prepare("SELECT COUNT(*) AS n FROM ground_checkpoints").get().n,
    2,
  );
  for (const mission of ["KELT", "SuperWASP"]) {
    const claim = await write(
      "claim",
      { mission, kind: "ground_partition", role: "Search" },
      "new-scanner",
    );
    assert.equal(claim.dossier.ground_progress.status, "unstarted");
  }
  console.log(
    "Ground partitions: mission selection, resume, live membership validation, truthful gaps, retries and measured host attribution passed.",
  );
} finally {
  await rm(temp, { recursive: true, force: true });
}
