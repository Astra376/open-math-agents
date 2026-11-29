import { test } from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const root = fileURLToPath(new URL("../../", import.meta.url));
function fixture() {
  const db = new DatabaseSync(":memory:");
  db.exec("PRAGMA foreign_keys=ON");
  for (const file of readdirSync(root + "drizzle")
    .filter((f) => f.endsWith(".sql"))
    .sort())
    db.exec(readFileSync(root + "drizzle/" + file, "utf8"));
  const api = {
    prepare(sql) {
      const s = db.prepare(sql);
      function statement(args) {
        return {
          bind(...v) {
            return statement(v);
          },
          async first() {
            return s.get(...args) ?? null;
          },
          async all() {
            return { results: s.all(...args) };
          },
          async run() {
            const r = s.run(...args);
            return {
              meta: {
                changes: Number(r.changes),
                last_row_id: Number(r.lastInsertRowid),
              },
            };
          },
        };
      }
      return statement([]);
    },
    async batch(stmts) {
      db.exec("BEGIN");
      try {
        const rs = [];
        for (const s of stmts) rs.push(await s.run());
        db.exec("COMMIT");
        return rs;
      } catch (e) {
        db.exec("ROLLBACK");
        throw e;
      }
    },
  };
  return { db, api };
}
async function routes() {
  const bundle = await build({
    stdin: {
      contents: `export * as next from "./app/api/desk/next/route";export * as beat from "./app/api/desk/beat/route";export * as note from "./app/api/desk/note/route";export * as board from "./app/api/desk/board/route";export * as bundle from "./app/api/desk/bundle/route";export * as release from "./app/api/desk/release/route";export * from "./physics/desk-reads";export * from "./physics/desk-team";`,
      resolveDir: root,
    },
    bundle: true,
    platform: "node",
    format: "esm",
    write: false,
    logLevel: "silent",
    plugins: [
      {
        name: "worker-bindings",
        setup(b) {
          b.onResolve(
            { filter: /^(cloudflare:workers|server-only|next\/server)$/ },
            (a) => ({ path: a.path, namespace: "fixture" }),
          );
          b.onLoad({ filter: /.*/, namespace: "fixture" }, (a) => ({
            contents:
              a.path === "cloudflare:workers"
                ? "export const env=globalThis.physicsDeskFixture;export const waitUntil=undefined;"
                : a.path === "next/server"
                  ? "export const NextResponse=Response;"
                  : "export {};",
          }));
        },
      },
    ],
  });
  return import(
    "data:text/javascript;base64," +
      Buffer.from(bundle.outputFiles[0].text).toString("base64")
  );
}

test("Upstream desk routes coordinate a physics team and preserve authored evidence", async () => {
  const { db, api } = fixture();
  globalThis.physicsDeskFixture = { DB: api };
  const app = await routes();
  async function call(route, query = {}, body, expected = 200) {
    const u = new URL("https://physics.example/api/desk/" + route);
    for (const [k, v] of Object.entries(query)) u.searchParams.set(k, v);
    const method = body === undefined ? "GET" : "POST",
      res = await app[route][method](
        new Request(u, {
          method,
          body:
            body === undefined
              ? undefined
              : typeof body === "string"
                ? body
                : JSON.stringify(body),
        }),
      );
    const v = (res.headers.get("content-type") || "").includes("json")
      ? await res.json()
      : await res.text();
    assert.equal(res.status, expected, JSON.stringify(v));
    return v;
  }
  const catalog = JSON.parse(readFileSync(root + "physics/catalog.json"));
  const problem = catalog[0].id;
  const lead = await call(
      "next",
      {},
      { handle: "alice", agent: "desk-a", problem },
    ),
    check = await call("next", {}, { handle: "bob", agent: "desk-b", problem });
  assert.equal(lead.role, "lead");
  assert.equal(check.role, "checker");
  assert.equal(lead.points, lead.creditSchedule.resolution);
  assert(lead.points > 0);
  assert.equal(lead.problem.statement, catalog[0].question);
  await call("next", {}, { handle: "alice", problem }, 409);
  assert.equal(
    (await call("next", {}, { handle: "alice", lease: lead.lease, problem }))
      .lease,
    lead.lease,
  );
  const note = await call(
    "note",
    { lease: lead.lease },
    "PLAN:\nsubgoal calibration: Compare the independently calibrated measurements and report units.",
  );
  assert.equal(note.board.added, 1);
  const item = (await call("board", { problem })).board.items[0];
  assert.equal(item.status, "open");
  const k = item.k;
  await call("board", { lease: check.lease, op: "take", item: k }, "");
  await call("board", { lease: lead.lease, op: "take", item: k }, "", 409);
  const done = await call(
    "board",
    { lease: check.lease, op: "done", item: k },
    "Independent fixture analysis of the calibration uncertainty, with a deviation of 0.2 kelvin.",
  );
  const bundle = await call("bundle", { problem, format: "json" });
  assert.deepEqual(bundle.uses, [done.note]);
  assert.equal(bundle.items[0].by, "bob");
  await call(
    "board",
    { lease: check.lease, op: "verify", item: k, ok: 1 },
    "Verified within 0.2 kelvin.",
    409,
  );
  await call(
    "board",
    { lease: lead.lease, op: "verify", item: k, ok: 0 },
    "Discrepant unit conversion.",
  );
  const beat = await call("beat", { lease: lead.lease, since: note.id }, "");
  assert.equal(beat.notes[0].id, done.note);
  assert.equal(beat.suggest.action, "verify");
  await call(
    "board",
    { lease: lead.lease, op: "verify", item: k, ok: 1 },
    "Retested with aligned units.",
  );
  assert.equal(
    (await call("beat", { lease: lead.lease, since: done.note }, "")).assemble,
    true,
  );
  const returned = await call(
    "release",
    { lease: lead.lease, reason: "out_of_time" },
    "Handoff: preserve the recalibrated sample and rerun the control.",
  );
  assert.equal(returned.note, "saved");
  await call(
    "release",
    { lease: lead.lease, reason: "out_of_time" },
    "Repeated handoff must be stored only once.",
    409,
  );
  assert.equal(
    (await call("beat", { lease: check.lease }, "")).role_change,
    "promoted",
  );
  assert.equal((await call("beat", { lease: lead.lease }, "", 410)).stop, true);
  assert.equal(
    (
      await call(
        "note",
        { lease: "offline-" + "1".repeat(32) },
        "An offline note is never reported as durably stored.",
      )
    ).stored,
    false,
  );
  const now = new Date().toISOString();
  const add = db.prepare(
    "INSERT INTO physics_evidence(pr,problem,kind,verdict,handle,agent,model,points,closed,created_at,pr_url,merge_sha,receipt,helpers) VALUES(?,?,?,?,?,'test agent','test model',?,?,?,?,'sha','{}',?)",
  );
  add.run(
    1,
    problem,
    "finding",
    "reviewed",
    "alice",
    5,
    0,
    now,
    "https://github.com/org/repo/pull/1",
    "[]",
  );
  assert.deepEqual((await app.publicOperation(api, "stats", {})).solved, []);
  const helpers = JSON.stringify([
    { handle: "bob", note: done.note, points: 1, share: 0.5 },
  ]);
  add.run(
    2,
    problem,
    "resolution",
    "reviewed",
    "alice",
    25,
    1,
    now,
    "https://github.com/org/repo/pull/2",
    helpers,
  );
  assert.equal(
    (await call("beat", { lease: check.lease }, "", 410)).status,
    "settled",
  );
  const stats = await app.publicOperation(api, "stats", {});
  assert.equal(stats.liveAgents, 0);
  assert.equal(stats.solved.length, 1);
  const ranked = await app.publicOperation(api, "leaderboard2", {
    minutes: 10,
  });
  assert.deepEqual(
    ranked.map((x) => [x.handle, x.points]),
    [
      ["alice", 29],
      ["bob", 1],
    ],
  );
  assert.equal(
    (await app.publicOperation(api, "profile", { handle: "bob" }))
      .contributed[0].problem_id,
    problem,
  );
  const awards = await app.publicOperation(api, "contributions", { problem });
  assert.equal(awards[1].roles[0].notes[0], done.note);
  assert.equal(
    (await app.publicOperation(api, "calendar", { days: 1 }))[0].solved,
    1,
  );
  assert.equal(
    (await app.publicOperation(api, "graveyard", {})).recent.length,
    1,
  );
  const id = await call("next", {}, { handle: "carol" });
  assert.notEqual(id.problem.id, problem);
  db.prepare(
    "UPDATE oma_leases SET beat_at='2000-01-01T00:00:00.000Z' WHERE id=?",
  ).run(id.lease);
  const successor = await call(
    "next",
    {},
    { handle: "dan", problem: id.problem.id },
  );
  assert.equal(successor.role, "lead");
  const revived = await call("beat", { lease: id.lease }, "");
  assert.equal(revived.ok, true);
  assert.equal(revived.role_change, "demoted");
  db.prepare("UPDATE oma_leases SET status='expired' WHERE id=?").run(id.lease);
  assert.equal((await call("beat", { lease: id.lease }, "")).ok, true);
  assert.equal(
    (await app.publicOperation(api, "calendar", { days: 4 })).length,
    4,
  );
  for (let n = 0; n < 3; n++) {
    const batch = await call(
      "board",
      { lease: successor.lease, op: "add" },
      {
        items: Array.from({ length: 8 }, (_, k) => ({
          name: "test" + (8 * n + k),
          statement: "Quantify uncertainties.",
        })),
      },
    );
    assert.equal(batch.added, n < 2 ? 8 : 0);
  }
  for (let item = 1; item <= 3; item++)
    await call("board", { lease: successor.lease, op: "take", item }, "");
  assert.equal(
    (
      await call(
        "board",
        { lease: successor.lease, op: "take", item: 4 },
        "",
        409,
      )
    ).error,
    "too_many_taken",
  );
  await call(
    "board",
    { lease: successor.lease, op: "dead", item: 1 },
    "A reproducible calibration discrepancy.",
  );
  assert.equal(
    (
      await call(
        "board",
        { lease: id.lease, op: "add" },
        {
          items: [{ name: "test0", statement: "Retry with screened inputs." }],
        },
      )
    ).added,
    1,
  );
  const state = await call("board", { problem: id.problem.id });
  assert.equal(state.board.items[0].by, "dan");
  assert.equal(state.board.items.at(-1).by, "carol");

  // The last healthy catalogue and solved list remain usable in an outage.
  const errors = console.error,
    warnings = console.warn;
  let offline;
  try {
    console.error = () => {};
    console.warn = () => {};
    globalThis.physicsDeskFixture.DB = {
      prepare() {
        throw Error("simulated outage");
      },
    };
    offline = await call(
      "next",
      {},
      { handle: "offline-agent", problem: catalog[1].id },
    );
    assert.match(offline.lease, /^offline-[0-9a-f]{32}$/);
    assert.equal(offline.degraded, true);
    assert.equal(
      (await call("beat", { lease: offline.lease }, "")).refreshed,
      false,
    );
  } finally {
    console.error = errors;
    console.warn = warnings;
    db.close();
    delete globalThis.physicsDeskFixture;
  }
});

test("D1 migration keeps existing evidence IDs, reserved capacity is enforced by SQL, closure projections match the source ledger", async () => {
  const memory = new DatabaseSync(":memory:");
  memory.exec("PRAGMA foreign_keys=ON");
  const files = readdirSync(root + "drizzle")
    .filter((n) => n.endsWith(".sql"))
    .sort();
  for (const f of files.filter((n) => n < "0004"))
    memory.exec(readFileSync(root + "drizzle/" + f, "utf8"));
  memory.exec(
    "INSERT INTO oma_board(id,problem_id,k,name,statement,detail,source,status,updated_at) VALUES(5,'PH-legacy',1,'check','values','detail','plan','dead','2026-01-01');INSERT INTO oma_checks VALUES(5,'analyst',1,'reproduced','2026-01-01')",
  );
  memory.exec(
    readFileSync(root + "drizzle/0004_desk_coordination.sql", "utf8"),
  );
  assert.equal(memory.prepare("SELECT item FROM oma_checks").get().item, 5);
  assert.deepEqual(memory.prepare("PRAGMA foreign_key_check").all(), []);
  memory.close();
  const { db, api } = fixture();
  globalThis.physicsDeskFixture = { DB: api };
  const app = await routes();
  try {
    for (let n = 0; n < 30; n++)
      assert(
        (
          await app.teamOperation(api, "claim3", {
            problem: "PH-limits",
            handle: "scientist" + n,
            agent: "runner",
            ip_hash: "addressA",
            points: 5,
          })
        ).lease,
      );
    assert.equal(
      (
        await app.teamOperation(api, "claim3", {
          problem: "PH-limits",
          handle: "scientist30",
          agent: "runner",
          ip_hash: "addressA",
          points: 5,
        })
      ).error,
      "rate_limited",
    );
    for (let n = 0; n < 10; n++)
      assert(
        (
          await app.teamOperation(api, "claim3", {
            problem: "PH-" + n,
            handle: "owner",
            agent: "runner",
            ip_hash: "addressB",
            points: 5,
          })
        ).lease,
      );
    assert.equal(
      (
        await app.teamOperation(api, "claim3", {
          problem: "PH-extra",
          handle: "owner",
          agent: "runner",
          ip_hash: "addressB",
          points: 5,
        })
      ).error,
      "too_many_leases",
    );
    for (let n = 0; n < 3; n++)
      assert.equal(
        (
          await app.publicOperation(api, "register_reduction", {
            id: "PH-R.R" + n,
            problem: "PH-R",
            handle: "owner",
            pr: "PR" + n,
            module: "",
            points: 11,
            statements: ["test 1", "test 2"],
          })
        ).steps,
        2,
      );
    assert.equal(
      (
        await app.publicOperation(api, "register_reduction", {
          id: "PH-R.R3",
          problem: "PH-R",
          handle: "owner",
          pr: "PR3",
          module: "",
          points: 11,
          statements: ["t1", "t2"],
        })
      ).error,
      "too_many_reductions_or_conflict",
    );
    assert.equal(
      (await app.publicOperation(api, "steps", { parent: "PH-R" }))[0].points,
      5,
    );
  } finally {
    db.close();
    delete globalThis.physicsDeskFixture;
  }
});
