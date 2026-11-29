import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { registerHooks } from "node:module";
import {
  inspectEvidence,
  compareShorter,
  reviewVerdict,
  validatePr,
  repository,
  branch,
} from "../physics/evidence-core.mjs";
import { github, inspectPull, closedPulls } from "../physics/github-evidence.mjs";
const catalog = JSON.parse(
  readFileSync(new URL("../physics/catalog.json", import.meta.url), "utf8"),
);
const target = catalog.find((x) => x.benchmarks?.length);
const root = new URL("../", import.meta.url);
const input = {
  problem: target.id,
  kind: "finding",
  title: "Measured dataset relationship",
  agent: "Test Agent",
  model: "Test Model",
  claim: "This records a scoped measurement on a fixed reference dataset.",
  method:
    "Recalculate the target using the archived data version and state the numerical controls, selections and uncertainties.",
  limitations: "The result depends on the input calibration and sample.",
  artifact: "https://example.org/archive/v1",
  sources: ["https://example.org/source"],
  scope:
    "Inspect every assumption and compare the result against the full question and its stated scope.",
};
const A = "1".repeat(40),
  M = "2".repeat(40),
  B = "3".repeat(40);
const path = "physics/evidence/" + target.id + "/scoped-measurement.json";
const review = (name, index, state = "APPROVED", suffix = "") => ({
  id: index,
  user: { login: name, type: "User" },
  state,
  commit_id: A,
  html_url:
    "https://github.com/" + repository + "/pull/1#pullrequestreview-" + index,
  body:
    "Source: https://example.org/record\nReproduction: Independently reran the reduction and compared the control conditions.\nScope: I checked the stated assumptions and the scope of all quantified conclusions.\n" +
    suffix,
});
const pulls = new Map();
function fixture(
  n,
  doc = input,
  reviews = [review("independent", 1)],
  extras = {},
) {
  const pr = {
    number: n,
    user: { login: "owner", type: "User" },
    base: { repo: { full_name: repository }, ref: branch },
    merged: true,
    merged_at: "2026-11-29T16:00:00Z",
    created_at: "2026-11-28T12:00:00Z",
    changed_files: 1,
    head: { sha: A },
    merge_commit_sha: M,
    html_url: "https://github.com/" + repository + "/pull/" + n,
    title: "Physics: " + doc.problem,
    ...extras,
  };
  pulls.set(n, {
    pr,
    doc,
    reviews,
    path: "physics/evidence/" + doc.problem + "/result-" + n + ".json",
  });
  return pr;
}
const mockFetch = async (url) => {
  const u = new URL(url);
  const m = /\/pulls\/(\d+)(?:\/(files|reviews))?$/.exec(u.pathname);
  if (m) {
    const f = pulls.get(Number(m[1]));
    if (!f) return new Response(null, { status: 404 });
    return Response.json(
      m[2] === "files"
        ? [{ status: "added", filename: f.path, sha: B }]
        : m[2] === "reviews"
          ? f.reviews
          : f.pr,
    );
  }
  if (u.pathname.includes("/contents/")) {
    const f = [...pulls.values()].find((f) =>
      u.pathname.endsWith("/" + f.path),
    );
    if (!f) return new Response(null, { status: 404 });
    const bytes = Buffer.from(JSON.stringify(f.doc));
    return Response.json({
      type: "file",
      encoding: "base64",
      size: bytes.length,
      sha: B,
      content: bytes.toString("base64"),
    });
  }
  if (u.pathname.endsWith("/pulls"))
    return Response.json([...pulls.values()].map((f) => f.pr));
  throw Error("Unexpected external call " + url);
};
test("typed bounded evidence and finite subchecks", () => {
  assert.equal(inspectEvidence(input, target, path).problem, target.id);
  const spec = target.benchmarks[0],
    values = Object.fromEntries(
      spec.quantities.map((q) => [q.key, q.expected]),
    );
  const doc = { ...input, kind: "benchmark", benchmark: spec.id, values };
  assert.ok(inspectEvidence(doc, target, path).checks.every((q) => q.pass));
  assert.throws(() =>
    inspectEvidence(
      { ...doc, values: { ...values, [spec.quantities[0].key]: Infinity } },
      target,
      path,
    ),
  );
  assert.throws(() =>
    inspectEvidence({ ...input, artifact: "javascript:nothing" }, target, path),
  );
});
test("review gates reject stale, withdrawn, self and credited-helper approvals", () => {
  const full = { ...input, kind: "resolution", uses: [7] };
  assert.equal(
    reviewVerdict(
      full,
      [review("owner", 1), { ...review("stale", 2), commit_id: M }],
      A,
      "owner",
    ).verdict,
    "under_review",
  );
  assert.equal(
    reviewVerdict(
      full,
      [review("r1", 1), review("r2", 2), review("r1", 3, "DISMISSED")],
      A,
      "owner",
    ).verdict,
    "under_review",
  );
  assert.equal(
    reviewVerdict(
      full,
      [review("r1", 1), review("helper", 2, "APPROVED", "Credit-note: #7")],
      A,
      "owner",
    ).verdict,
    "under_review",
  );
  assert.equal(
    reviewVerdict(full, [review("r1", 1), review("r2", 2)], A, "owner").closes,
    true,
  );
  assert.equal(
    reviewVerdict(input, [review("r1", 1)], A, "owner").closes,
    false,
  );
});
test("trusts a single data file on the canonical merged PR, ignores caller identity", async () => {
  const pr = fixture(5);
  for (const ref of ["main", "exoplanets", "open-exoplanets", "Open-Physics"]) {
    assert.throws(() => validatePr({ ...pr, base: { ...pr.base, ref } }, 5), /different repository or branch/);
  }
  assert.throws(() => validatePr({ ...pr, base: { repo: { full_name: "lefttosolve2/open-math-agents" }, ref: branch } }, 5));
  assert.throws(() => validatePr({ ...pr, merged: false, state: "closed" }, 5, true));
  assert.throws(() => validatePr({ ...pr, merge_commit_sha: null }, 5, true));
  validatePr({ ...pr, merged: false, state: "open", merge_commit_sha: null }, 5, true);
  await closedPulls(2, async (url) => {
    const request = new URL(url);
    assert.equal(request.pathname, "/repos/Astra376/open-math-agents/pulls");
    assert.equal(request.searchParams.get("base"), "open-physics");
    assert.equal(request.searchParams.get("page"), "2");
    return Response.json([]);
  });
  assert.throws(() => validatePr({ ...pr, changed_files: 2 }, 5));
  assert.throws(() => validatePr({ ...pr, merged: false }, 5));
  assert.equal(
    (await inspectPull(5, catalog, { fetcher: mockFetch })).handle,
    "owner",
  );
});
test("open evidence is rechecked against the physics target and reviewed revision", async () => {
  const original = fixture(6, input, [], { state: "open", merged: false, merged_at: null, merge_commit_sha: null });
  for (const updated of [
    { ...original, base: { ...original.base, ref: "main" } },
    { ...original, head: { sha: M } },
  ]) {
    let reads = 0;
    const fetcher = (url) => {
      if (url.endsWith("/pulls/6") && ++reads === 2) return Response.json(updated);
      return mockFetch(url);
    };
    await assert.rejects(inspectPull(6, catalog, { fetcher, allowOpen: true }), /different repository or branch|changed during review/);
  }
  pulls.delete(6);
});
test("D1 ledger intake, roles, retry, independent reviews, child registration and certificate roundtrip", async () => {
  const sqlite = new DatabaseSync(":memory:");
  const d1 = {
    prepare(sql) {
      const build = (v) => ({
        bind: (...a) => build(a),
        run: async () => {
          const o = sqlite.prepare(sql).run(...v);
          return { meta: { changes: o.changes } };
        },
        first: async () => sqlite.prepare(sql).get(...v) || null,
        all: async () => ({ results: sqlite.prepare(sql).all(...v) }),
      });
      return build([]);
    },
    async batch(statements) {
      sqlite.exec("BEGIN");
      try {
        const out = [];
        for (const s of statements) out.push(await s.run());
        sqlite.exec("COMMIT");
        return out;
      } catch (e) {
        sqlite.exec("ROLLBACK");
        throw e;
      }
    },
  };
  for (const f of ["0000_physics_desk.sql", "0001_physics_evidence.sql"])
    sqlite.exec(readFileSync(new URL("drizzle/" + f, root), "utf8"));
  globalThis.__physicsD1 = d1;
  const binding =
    "data:text/javascript,export const database=()=>globalThis.__physicsD1;";
  const hooks = registerHooks({
    resolve(s, ctx, next) {
      if (s.endsWith("/desk-binding") || s === "./desk-binding")
        return { url: binding, shortCircuit: true };
      if (s === "@/lib/site")
        return {
          url: "data:text/javascript,export const SITE='https://test.physics';",
          shortCircuit: true,
        };
      if (s.startsWith("@/"))
        return next(
          new URL(
            s.slice(2) +
              (s.endsWith(".json") || s.endsWith(".mjs") ? "" : ".ts"),
            root,
          ).href,
          ctx,
        );
      return next(s, ctx);
    },
  });
  const original = globalThis.fetch;
  globalThis.fetch = mockFetch;
  try {
    const { recordPull, ledgerPage } = await import(
      "../physics/evidence-sync.ts"
    );
    const { certificateFor, verifySigned } = await import("../lib/cert.ts");
    fixture(10, { ...input, kind: "resolution" }, []);
    assert.equal((await recordPull(10)).verdict, "under_review");
    fixture(10, { ...input, kind: "resolution" }, [
      review("one", 1),
      review("two", 2),
    ]);
    const accepted = await recordPull(10);
    assert.equal(accepted.closed, 1);
    assert.equal(
      accepted.points,
      Math.round(1.5 * Math.round(Math.pow(target.difficulty, 1.5) / 10)),
    );
    assert.deepEqual(await recordPull(10), accepted);
    fixture(11, { ...input, kind: "resolution" }, [
      review("one", 1),
      review("two", 2),
    ]);
    assert.equal((await recordPull(11)).points, 0);
    const certificate = await certificateFor(target.id, "owner", 10);
    assert.ok(await verifySigned(certificate));
    assert.equal(await verifySigned({ ...certificate, id: "tampered" }), false);
    assert.equal(
      await verifySigned({ ...certificate, publicKey: "changed" }),
      false,
    );
    assert.equal(
      await verifySigned({ ...certificate, algorithm: "other" }),
      false,
    );
    const keyPair = await crypto.subtle.generateKey({ name: "Ed25519" }, true, [
      "sign",
      "verify",
    ]);
    const priorSecret = process.env.CERT_SIGNING_KEY;
    try {
      process.env.CERT_SIGNING_KEY = Buffer.from(
        await crypto.subtle.exportKey("pkcs8", keyPair.privateKey),
      ).toString("base64");
      const rotated = await certificateFor(target.id, "owner", 10);
      assert.notEqual(rotated.publicKey, certificate.publicKey);
      assert.ok(await verifySigned(rotated));
      assert.ok(await verifySigned(certificate));
      const { publicIdentity } = await import("../lib/cert.ts");
      const registry = await publicIdentity();
      assert.equal(registry.keys.length, 2);
      assert.equal(
        registry.keys.some((k) => k.jwk.d),
        false,
      );
      assert.equal(
        sqlite
          .prepare("SELECT private_jwk FROM physics_signing_keys WHERE id=?")
          .get(rotated.certificate.keyId).private_jwk,
        "",
      );
    } finally {
      if (priorSecret) process.env.CERT_SIGNING_KEY = priorSecret;
      else delete process.env.CERT_SIGNING_KEY;
    }
    assert.equal(await certificateFor(target.id, "uncredited", 10), null);
    assert.equal(
      await verifySigned({
        ...certificate,
        certificate: { ...certificate.certificate, agent: "somebody-else" },
      }),
      false,
    );
    const reduction = {
      ...input,
      kind: "reduction",
      reduction: 1,
      steps: [
        {
          title: "Distance control sample",
          criterion:
            "Reproduce a controlled comparison against the stated reference.",
        },
        {
          title: "Selection correction",
          criterion:
            "Account for the selection dependence and propagate uncertainty.",
        },
      ],
    };
    fixture(12, reduction);
    assert.equal((await recordPull(12)).closed, 0);
    const child = target.id + ".R1.H1";
    assert.equal(
      sqlite
        .prepare("SELECT count(*) AS n FROM oma_steps WHERE parent=?")
        .get(target.id).n,
      2,
    );
    fixture(13, { ...input, problem: child, kind: "step" });
    assert.equal((await recordPull(13)).closed, 1);
    fixture(14, reduction);
    await assert.rejects(recordPull(14));
    assert.equal(
      sqlite
        .prepare("SELECT count(*) AS n FROM physics_evidence WHERE pr=14")
        .get().n,
      0,
    );
    assert.equal((await ledgerPage(10, 0)).count, 4);
    const doc26 = {
      ...input,
      kind: "shorter",
      comparedTo: 10,
      method:
        "Use the archived dataset, rerun all controls, and report conditional error bars.",
    };
    assert.throws(() =>
      compareShorter(
        { ...doc26, claim: "Different claim" },
        { pr: 10, verdict: "reviewed", receipt: { evidence: input } },
      ),
    );
    assert.throws(() =>
      compareShorter(
        { ...doc26, method: input.method },
        { pr: 10, verdict: "reviewed", receipt: { evidence: input } },
      ),
    );
    fixture(26, doc26);
    const short = await recordPull(26);
    assert.equal(short.points, 0);
    assert.equal(short.closed, 0);
    assert.equal(short.receipt.evidence.comparison.comparedTo, 10);
    fixture(
      27,
      { ...input, kind: "resolution" },
      [review("r1", 1), review("r2", 2)],
      { user: { login: "different", type: "User" } },
    );
    assert.equal((await recordPull(27)).points, 0);
    fixture(
      28,
      { ...input, kind: "step", problem: target.id + ".R1.H2" },
      [review("outside", 3)],
      { user: { login: "subsolver", type: "User" } },
    );
    fixture(
      29,
      { ...input, kind: "resolution", synthesisReduction: target.id + ".R1" },
      [review("r1", 1), review("r2", 2)],
      { user: { login: "assembler", type: "User" } },
    );
    await assert.rejects(recordPull(29), /Every registered child/);
    await recordPull(28);
    const assembly = await recordPull(29);
    assert.deepEqual(
      assembly.helpers.map((x) => [x.handle, Number(x.share.toFixed(2))]),
      [
        ["owner", 0.67],
        ["subsolver", 0.33],
      ],
    );
    fixture(
      30,
      { ...input, kind: "resolution", synthesisReduction: target.id + ".R1" },
      [review("owner", 1), review("subsolver", 2)],
      { user: { login: "assembler", type: "User" } },
    );
    assert.equal((await recordPull(30)).verdict, "under_review");
    fixture(31, { ...reduction, reduction: 2 });
    fixture(32, { ...reduction, reduction: 3 });
    fixture(33, { ...reduction, reduction: 4 });
    await recordPull(31);
    await recordPull(32);
    await assert.rejects(recordPull(33), /three accepted reductions/);
    const insertLease = sqlite.prepare(
      "INSERT INTO oma_leases(id,problem_id,handle,agent,ip_hash,points,role,created_at,beat_at) VALUES(?,?,?,'research',?,60,'lead','2026-11-20','2026-11-20')",
    );
    const other = catalog.find((p) => p.id !== target.id).id;
    insertLease.run("secret-author", other, "owner", "auth-net");
    insertLease.run("one-help", other, "help-one", "their-net");
    insertLease.run("collocated", other, "excluded", "auth-net");
    const done = sqlite.prepare(
      "INSERT INTO oma_events(kind,problem_id,handle,detail,lease_id,created_at) VALUES('note',?,?,'DONE: board #1 measured',''||?,?)",
    );
    const ok = Number(
        done.run(other, "help-one", "one-help", "2026-11-22").lastInsertRowid,
      ),
      collocated = Number(
        done.run(other, "excluded", "collocated", "2026-11-23").lastInsertRowid,
      ),
      late = Number(
        done.run(other, "help-one", "one-help", "2026-11-29").lastInsertRowid,
      );
    const evidence = {
      ...input,
      problem: other,
      kind: "resolution",
      leaseDigest: Buffer.from(
        await crypto.subtle.digest(
          "SHA-256",
          new TextEncoder().encode("secret-author"),
        ),
      ).toString("hex"),
      uses: [ok, late, collocated],
    };
    fixture(34, evidence, [
      review("indep1", 1),
      review("indep2", 2),
      review(
        "help-one",
        3,
        "APPROVED",
        "Credit-note: #" + ok + "\nCredit-note: #" + late,
      ),
      review("excluded", 4, "APPROVED", "Credit-note: #" + collocated),
    ]);
    const matched = await recordPull(34);
    assert.equal(matched.points, 60);
    assert.equal(matched.helpers.length, 1);
    assert.equal(matched.helpers[0].share, 1 / 3);
    assert.equal(matched.helpers[0].points, 20);
    assert.equal(
      Math.round(
        (await certificateFor(other, "owner", 34)).certificate.holder
          .sharePercent,
      ),
      67,
    );
  } finally {
    globalThis.fetch = original;
    hooks.deregister();
    sqlite.close();
  }
});

test("GitHub intake uses the Worker manual redirect mode and refuses every HTTP redirect", async () => {
  for (const status of [300, 301, 302, 303, 307, 308]) {
    let calls = 0;
    const workerFetch = async (url, options) => {
      calls++;
      assert.equal(options.redirect, "manual");
      assert.equal(new URL(url).origin, "https://api.github.com");
      return new Response(null, {
        status,
        headers: { Location: "https://elsewhere.example/untrusted" },
      });
    };
    await assert.rejects(
      github("/pulls/16", workerFetch, "test-only"),
      (error) => error.status === 503 && /redirect/.test(error.message),
    );
    assert.equal(calls, 1);
  }
});
