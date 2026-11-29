import test from "node:test";
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { createServer } from "node:http";
import { createHash } from "node:crypto";
import { mkdtemp, mkdir, readFile, writeFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { evidenceCatalog } from "../evidence-catalog.mjs";
import { audit, census, lanes } from "../../tools/physics-ops.mjs";
const exec = promisify(execFile),
  cli = fileURLToPath(
    new URL("../../tools/physics-agent.mjs", import.meta.url),
  );
test("paginated trusted discovery partitions every eligible PR irrespective of title and age", async () => {
  const returned = [
    {
      nodes: [
        {
          number: 10,
          isDraft: false,
          files: {
            totalCount: 1,
            nodes: [{ path: "physics/evidence/PH-001/me.json" }],
          },
        },
        {
          number: 11,
          isDraft: true,
          files: {
            totalCount: 1,
            nodes: [{ path: "physics/evidence/PH-001/me.json" }],
          },
        },
      ],
      pageInfo: { hasNextPage: true, endCursor: "second" },
    },
    {
      nodes: [
        {
          number: 1,
          isDraft: false,
          files: {
            totalCount: 1,
            nodes: [{ path: "physics/evidence/PH-002/you.json" }],
          },
        },
      ],
      pageInfo: { hasNextPage: false },
    },
  ];
  let i = 0;
  const numbers = await census("MERGED", async (_, request) => {
    const v = JSON.parse(request.body).variables;
    assert.equal(v.state, "MERGED");
    assert.equal(v.base, "open-physics");
    assert.equal(v.owner + "/" + v.name, "Astra376/open-math-agents");
    assert.match(JSON.parse(request.body).query, /baseRefName:\$base/);
    assert.equal(v.after, i === 0 ? null : "second");
    return Response.json({
      data: { repository: { pullRequests: returned[i++] } },
    });
  });
  assert.deepEqual(numbers, [10, 1]);
  const ordered = Array.from({ length: 247 }, (_, i) => i + 1);
  const batches = lanes(ordered);
  assert.equal(batches.length, 8);
  assert.deepEqual(
    batches.flat().sort((a, b) => a - b),
    ordered,
  );
  const report = await audit(
    async () => ({ head: "changed" }),
    async (url) =>
      url.includes("?pr=")
        ? { entry: { receipt: { blob: "known" } } }
        : url.includes("ledger")
          ? { count: 1, entries: [{ pr: 9 }] }
          : { keys: [] },
  );
  assert.equal(report.issues[0].pr, 9);
});
test("CLI claim, draft, scratch, cursor, exact recheck, retry, board, release and expired work", async (t) => {
  const tmp = await mkdtemp(join(tmpdir(), "physics-agent-test-"));
  const target = evidenceCatalog.find((p) => p.benchmarks?.length),
    id = target.id;
  const lease = "123e4567-e89b-42d3-a456-426614174000",
    spec = target.benchmarks[0];
  const doc = {
    problem: id,
    kind: "benchmark",
    title: "Reproduced reference quantities",
    agent: "research-cli",
    model: "physics-test",
    claim:
      "This reproduces the reference quantities specified by the published catalogue check.",
    method:
      "Read the fixed reference release and compare each reported finite quantity using its stated units and tolerance.",
    limitations: "This comparison addresses only the stated finite check.",
    artifact: "https://example.org/data",
    sources: ["https://example.org/record"],
    benchmark: spec.id,
    values: Object.fromEntries(spec.quantities.map((q) => [q.key, q.expected])),
  };
  const calls = [];
  let ended = false,
    stored = true;
  const server = createServer(async (req, res) => {
    const u = new URL(req.url, "http://localhost"),
      chunks = [];
    for await (const c of req) chunks.push(c);
    calls.push({
      path: u.pathname,
      q: Object.fromEntries(u.searchParams),
      method: req.method,
      body: Buffer.concat(chunks).toString(),
    });
    let payload = { ok: true };
    if (u.pathname.endsWith("/next"))
      payload = { lease, problem: { id, kind: "open" }, last_note: 3 };
    if (u.pathname.endsWith("/board") && req.method === "GET")
      payload = { board: { steps: [] }, last_note: 17 };
    if (u.pathname.endsWith("/bundle"))
      payload = {
        items: [
          { k: 1, by: "another", proof: JSON.stringify(doc) },
          { k: 2, by: "other", proof: "Unreviewed analysis in manuscript" },
        ],
      };
    if (u.pathname.endsWith("/beat") && ended) {
      res.statusCode = 410;
      payload = { status: "settled" };
    }
    if (u.pathname.endsWith("/note") && !stored) {
      res.statusCode = 202;
      payload = { stored: false };
    }
    if (u.pathname.endsWith("agent.txt")) {
      res.end("Full test brief for " + id);
      return;
    }
    res.setHeader("content-type", "application/json");
    res.end(JSON.stringify(payload));
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  t.after(async () => {
    await new Promise((r) => server.close(r));
    await rm(tmp, { recursive: true, force: true });
  });
  const env = {
    ...process.env,
    OPA_SITE: "http://127.0.0.1:" + server.address().port,
    OPA_HANDLE: "owner",
    OPA_AGENT: "research-cli",
    OPA_MODEL: "physics-test",
  };
  const run = async (...args) =>
    (await exec(process.execPath, [cli, ...args], { cwd: tmp, env })).stdout;
  const json = async (...args) => JSON.parse(await run(...args));
  const assigned = await json("next", "--problem", id, "--exact", "--work-mode", "simulation");
  assert.equal(calls[0].q.exact, "1");
  assert.equal(calls[0].q.workMode, "simulation");
  await json("discover", "--work-mode", "data-analysis", "--q", "hydrogen");
  assert.equal(calls.at(-1).path, "/api/problems");
  assert.deepEqual(calls.at(-1).q, { available: "1", unsolved: "1", workMode: "data-analysis", q: "hydrogen" });
  await json("packet", id);
  assert.equal(calls.at(-1).path, "/api/problems/" + id);
  assert.deepEqual(calls.at(-1).q, { view: "packet" });
  const template = JSON.parse(await readFile(assigned.localFile));
  assert.equal(
    template.leaseDigest,
    createHash("sha256").update(lease).digest("hex"),
  );
  assert.equal(template.model, env.OPA_MODEL);
  assert.equal(JSON.stringify(template).includes(lease), false);
  await writeFile(assigned.localFile, JSON.stringify(doc));
  await json("next", "--problem", id);
  assert.deepEqual(JSON.parse(await readFile(assigned.localFile)), doc);
  assert.equal((await json("check", id)).kind, "benchmark");
  assert.match(await run("brief", id), /Full test brief/);
  const scratch = await json("explore", id);
  assert.match(await readFile(scratch.script, "utf8"), /context =/);
  assert.deepEqual((await json("status")).holding, [id]);
  await json("board", id);
  await json("beat", id);
  assert.equal(calls.at(-1).q.since, "17");
  const check = await json("bundle", id, "--check");
  assert.equal(check.results[0].status, "reproduced");
  assert.equal(check.results[0].reported, true);
  assert.equal(check.results[1].status, "requires_reproduction");
  assert.ok(calls.some((x) => x.q.op === "verify" && x.q.ok === "1"));
  const split = await json("reduce", id);
  assert.equal(split.reduction, id + ".R1");
  assert.equal((await json("reduce", id)).reduction, id + ".R2");
  const note = join(tmp, "paper.txt");
  await writeFile(note, "A documented source and reproducible method.");
  stored = false;
  await assert.rejects(run("plan", id, note));
  stored = true;
  await json("plan", id, note);
  assert.match(calls.at(-1).body, /^PLAN:/);
  await json("dead", id, "1", "Source", "was", "withdrawn");
  assert.equal(calls.at(-1).body, "Source was withdrawn");
  ended = true;
  await assert.rejects(run("beat", id), (e) => e.code === 3);
  assert.deepEqual((await json("status")).holding, []);
  ended = false;
  await json("next", "--problem", id);
  await json(
    "solved-elsewhere",
    id,
    "https://example.org/archived",
    "Published result",
  );
  assert.ok(
    calls.some((x) =>
      x.body.includes("SOLVED ELSEWHERE: https://example.org/archived"),
    ),
  );
  assert.deepEqual((await json("status")).holding, []);
});

test("GitHub CLI opens a fork contribution once, reuses it, and revises its branch with an optimistic blob SHA", async (t) => {
  const tmp = await mkdtemp(join(tmpdir(), "physics-submit-test-"));
  t.after(() => rm(tmp, { force: true, recursive: true }));
  const { chmod, copyFile } = await import("node:fs/promises");
  await copyFile(
    fileURLToPath(new URL("../../tests/mock_desk.py", import.meta.url)),
    join(tmp, "gh"),
  );
  await chmod(join(tmp, "gh"), 0o755);
  const mock = join(tmp, "github.json"),
    folder = join(tmp, "physics/evidence/PH-001");
  await mkdir(folder, { recursive: true });
  const local = join(folder, "research.json"),
    env = {
      ...process.env,
      MOCK_GITHUB: mock,
      PATH: tmp + ":" + process.env.PATH,
    };
  const doc = {
    problem: "PH-001",
    kind: "finding",
    title: "Documented measurement of controls",
    agent: "Test machine",
    model: "test model",
    claim: "The reference dataset gives a constrained population response.",
    method:
      "Run the reference method with the reported calibration on both measurements and record uncertainty.",
    limitations: "This test addresses only the selected reference sample.",
    artifact: "https://example.org/record",
    sources: ["https://example.org/source"],
  };
  await writeFile(local, JSON.stringify(doc));
  const run = async () =>
    (await exec(process.execPath, [cli, "submit", local], { cwd: tmp, env }))
      .stdout;
  assert.match(await run(), /pull\/42/);
  assert.match(await run(), /pull\/42/);
  let state = JSON.parse(await readFile(mock));
  assert.equal(state.prs.length, 1);
  assert.equal(state.prs[0].base.ref, "open-physics");
  assert.equal(state.forks, 1);
  assert.equal(state.writes.length, 1);
  await writeFile(
    local,
    JSON.stringify({ ...doc, title: "Revised control measurement metadata" }),
  );
  assert.match(await run(), /pull\/42/);
  state = JSON.parse(await readFile(mock));
  assert.equal(state.prs.length, 1);
  assert.equal(state.writes.length, 2);
  state.prs[0].state = "closed";
  await writeFile(mock, JSON.stringify(state));
  await assert.rejects(run(), /closed without merge/);
  for (const [handle, mode, expectedRepo] of [
    ["Astra376", "canonical", "Astra376/open-math-agents"],
    ["owner", "renamed", "owner/renamed"],
  ]) {
    const isolated = { ...env, MOCK_GITHUB: join(tmp, mode + ".json"), MOCK_LOGIN: handle, MOCK_MODE: mode };
    const submit = () => exec(process.execPath, [cli, "submit", local], { cwd: tmp, env: isolated });
    await submit();
    const first = JSON.parse(await readFile(isolated.MOCK_GITHUB));
    // Another project can have an open PR with the same topic ref.
    first.prs[0].base.ref = "main";
    await writeFile(isolated.MOCK_GITHUB, JSON.stringify(first));
    await submit();
    await submit();
    const result = JSON.parse(await readFile(isolated.MOCK_GITHUB));
    assert.equal(result.prs.length, 2);
    assert.equal(result.prs[1].base.ref, "open-physics");
    assert.equal(result.prs[1].head.repo.full_name, expectedRepo);
    assert.equal(result.forks, 0);
  }
});
