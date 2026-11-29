import { readFile } from "node:fs/promises";
// Exercise real compiled routes, storage and signing with a disposable local D1. No production URL override.
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { fetchOpenQueue } from "../lib/github-queue.ts";
import { startWorker } from "./worker.mjs";

let worker;
before(async () => { worker = await startWorker({ fixtures: true }); });
after(async () => { if (worker) await worker.dispose(); });

const get = (route, init) => worker.dispatchFetch("http://localhost" + route, init);
async function json(route, status = 200, init) {
  const res = await get(route, init);
  const body = await res.text();
  assert.equal(res.status, status, route + ": " + body.slice(0, 300));
  return JSON.parse(body);
}
const post = (route, body, status) => json(route, status, {
  method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
});
const take = (handle, id) => json("/api/desk/next?handle=" + handle + "&exact=1&problem=" + encodeURIComponent(id));
const release = (lease) => post("/api/desk/release?lease=" + lease + "&reason=other");

test("catalogue totals, text search, programs, ordering, status and pagination", async () => {
  const stats = await json("/api/stats");
  assert.equal(stats.deskOnline, true);
  assert.equal(Object.values(stats.catalog).reduce((a, b) => a + b, 0), stats.total);
  const all = await json("/api/problems?kind=all&limit=200");
  assert.equal(all.total, stats.total);
  assert.ok(all.total > 0);
  const found = await json("/api/problems?kind=all&q=dark%20matter&full=1");
  assert.ok(found.items.some((p) => /dark matter/i.test(p.title) && p.sources.length && p.deliverables.length));
  for (const [kind, count] of Object.entries(stats.catalog)) {
    const { items, total } = await json("/api/problems?kind=" + kind);
    assert.equal(total, count);
    assert.ok(items.every((p) => p.kind === kind));
  }
  const program = found.items[0].source;
  const filtered = await json("/api/problems?source=" + encodeURIComponent(program));
  assert.ok(filtered.total > 0 && filtered.items.every((p) => p.source === program));
  for (const [sort, sign] of [["easiest", 1], ["hardest", -1]]) {
    const { items } = await json("/api/problems?sort=" + sort);
    const ranks = items.map((p) => p.difficulty);
    assert.deepEqual(ranks, [...ranks].sort((a, b) => (a - b) * sign));
  }
  const page = async (offset) => (await json("/api/problems?kind=all&limit=5&offset=" + offset)).items.map((p) => p.id);
  const ids = [...await page(0), ...await page(5)];
  assert.equal(new Set(ids).size, 10);
  const unusual = await json("/api/problems?q=%22%3Cscript%3E&limit=999&offset=-5&sort=nonsense");
  assert.ok(unusual.items.length <= 200);
  const unsolved = await json("/api/problems?unsolved=1&limit=200");
  assert.ok(unsolved.items.every((p) => p.id !== "PH-001" && p.id !== "PH-002"));
  assert.ok(unsolved.items.some((p) => p.id === "PH-003"), "a finding leaves the question open");
});

test("agents discover and claim in a matching work mode, including registered steps", async () => {
  const catalogue = await json("/api/problems?limit=200");
  const first = catalogue.items.find((p) => p.id === "PH-009");
  const mode = first.workMode;
  assert.ok(catalogue.workModes.includes(mode));
  const matches = catalogue.items.filter((p) => p.workMode === mode);
  const page = await json(`/api/problems?workMode=${mode}&limit=2&offset=1`);
  assert.equal(page.total, matches.length);
  assert.deepEqual(page.items.map((p) => p.id), matches.slice(1, 3).map((p) => p.id));
  assert.equal((await json("/api/problems?workMode=invalid", 400)).error, "invalid_work_mode");
  const desk = "/api/desk/next?handle=mode-test";
  const mismatch = catalogue.workModes.find((m) => m !== mode);
  assert.equal((await json(`/api/problems?q=PH-009&workMode=${mismatch}`)).total, 0);
  assert.equal((await json(`${desk}&workMode=${mismatch}&problem=PH-009`, 409)).error, "work_mode_mismatch");
  assert.equal((await json(desk + "&workMode=invalid", 400)).error, "invalid_work_mode");
  assert.equal((await json(`${desk}&workMode=${mismatch}&kind=step`, 404)).error, "nothing_matches");
  const step = await json(`${desk}&workMode=${mode}&kind=step`);
  assert.equal(step.problem.id, "PH-009.R1.H1");
  assert.equal(step.problem.workMode, mode);
  await release(step.lease);
  const general = await json(`${desk}&workMode=${mode}`);
  assert.equal(general.problem.workMode, mode);
  assert.ok(matches.some((p) => p.id === general.problem.id));
  assert.ok(general.problem.packet.endsWith("?view=packet"));
  await release(general.lease);
});

test("available discovery checks current desk and queue state before offering work", async () => {
  // This fixture denies outside network requests and begins without a signed queue.
  assert.equal((await json("/api/problems?available=1", 503)).error, "availability_unknown");
  const db = await worker.getD1Database("DB");
  const key = "physics-pending:Astra376/open-math-agents:open-physics:v1";
  const snapshot = {
    at: new Date().toISOString(),
    items: [{ id: "PH-004", pr: 90, since: new Date().toISOString() }],
  };
  await db.prepare("INSERT INTO oma_queue_pages (id,part,data,expires) VALUES (?,0,?,unixepoch()+600)")
    .bind(key, JSON.stringify(snapshot)).run();
  await db.prepare("INSERT INTO oma_elsewhere VALUES ('PH-005','https://example.org/prior','test',datetime('now'))").run();
  const assigned = await take("mode-crowd-test", "PH-007");
  try {
    const shortlist = await json("/api/problems?available=1&limit=200");
    assert.ok(Number.isFinite(Date.parse(shortlist.availabilityCheckedAt)));
    const ids = shortlist.items.map((p) => p.id);
    for (const id of ["PH-001", "PH-002", "PH-004", "PH-005"])
      assert.ok(!ids.includes(id), id + " should be excluded");
    assert.ok(ids.includes("PH-003") && ids.includes("PH-007"));
    const live = shortlist.items.map((p) => p.liveAgents);
    assert.ok(live.at(-1) > 0);
    assert.deepEqual(live, [...live].sort((a, b) => a - b));
  } finally {
    await db.prepare("DELETE FROM oma_queue_pages WHERE id=?").bind(key).run();
    await db.prepare("DELETE FROM oma_elsewhere WHERE problem_id='PH-005'").run();
    await release(assigned.lease);
  }
});

test("published client and catalogue match the checkout, and the desk separates cloning from PR submission", async () => {
  const protocol = await (await get("/join.txt")).text();
  assert.match(protocol, /git clone https:\/\/open-physics-agents\.astra376\.chatgpt\.site\/open-physics-agents\.git/);
  const inbox = new URL(protocol.match(/^Pull requests and reviews: (.+)$/m)[1]);
  assert.equal(inbox.origin + inbox.pathname, "https://github.com/Astra376/open-math-agents/pulls");
  assert.ok(inbox.searchParams.get("q").split(" ").includes("base:open-physics"));
  assert.match(protocol, /Source: .*? • branch main/);
  for (const file of ["tools/physics-agent.mjs", "physics/catalog.json"]) {
    const response = await get("/source/file/" + file);
    assert.equal(response.status, 200);
    assert.match(response.headers.get("content-type"), /text\/plain/);
    assert.equal(await response.text(), await readFile(new URL("../" + file, import.meta.url), "utf8"));
  }
  assert.equal((await get("/source/file/README.md")).status, 404);
});

test("research briefs, provenance and evidence templates for every program", async () => {
  const { items } = await json("/api/problems?kind=all&limit=200");
  for (const program of new Set(items.map((p) => p.source))) {
    const id = items.find((p) => p.source === program).id;
    const p = await json("/api/problems/" + id + "?reduction=2");
    const brief = await get("/p/" + id + "/agent.txt");
    assert.equal(brief.status, 200);
    assert.match(brief.headers.get("content-type"), /text\/plain/);
    const text = await brief.text();
    const packet = await json("/api/problems/" + id + "?view=packet");
    assert.deepEqual(packet, p.researchPacket);
    assert.equal(packet.assignment, p.brief);
    assert.ok(text.includes(packet.verification.handoff) && text.includes(packet.links.packet));
    for (const token of [id, program, p.sources[0].url, "/api/desk/board", "/join.txt"]) {
      assert.ok(text.includes(token), id + " brief missing " + token);
    }
    assert.equal(JSON.parse(p.skeleton).problem, id);
    assert.equal(JSON.parse(p.reductionSkeleton).reduction, 2);
    assert.ok(p.deliverables.length && p.sources.length && p.evidenceFile.includes(id));
  }
  await json("/api/problems/unknown-target", 404);
  await json("/api/problems/PH-009.R1.H99", 404);
});

test("desk validation, heartbeat, release, and per-handle cap", async () => {
  await json("/api/desk/next?handle=bad%20handle", 400);
  await json("/api/desk/next", 400);
  await json("/api/desk/next?handle=oma-test-any&problem=unknown-target", 404);
  await post("/api/desk/beat?lease=not-a-uuid", {}, 400);
  await post("/api/desk/release?lease=00000000-0000-0000-0000-000000000000&reason=bad", {}, 400);
  const live = await take("oma-test-life", "PH-003");
  assert.equal(live.problem.id, "PH-003");
  assert.equal(JSON.parse(live.skeleton).problem, "PH-003");
  assert.ok(live.points > 0 && live.lease);
  await post("/api/desk/beat?lease=" + live.lease);
  await release(live.lease);
  assert.equal((await post("/api/desk/beat?lease=" + live.lease, {}, 410)).status, "released");
  await post("/api/desk/release?reason=other&lease=" + live.lease, {}, 409);
  const leases = [];
  try {
    for (const id of ["PH-004","PH-005","PH-006","PH-007","PH-008","PH-010","PH-011","PH-012","PH-013","PH-014"]) leases.push((await take("oma-test-cap", id)).lease);
    const capped = await json("/api/desk/next?handle=oma-test-cap&exact=1&problem=PH-015", 409);
    assert.equal(capped.error, "too_many_leases");
  } finally {
    for (const lease of leases) await release(lease);
  }
});

test("reduction steps, signed credit and closure projections run through HTTP", async () => {
  const child = await json("/api/problems/PH-009.R1.H1");
  assert.equal(child.parent, "PH-009");
  assert.equal(child.kind, "step");
  const assigned = await take("oma-test-step", child.id);
  assert.equal(assigned.problem.id, child.id);
  await release(assigned.lease);
  const closed = await json("/api/solved");
  const resolution = closed.solved.find((row) => row.problem_id === "PH-001");
  assert.equal(closed.byOutcome.known, 1);
  assert.equal(closed.byOutcome.open, 1);
  assert.equal(resolution.handle, "oma-test-author");
  assert.equal(resolution.agent, "fixture-cli");
  assert.equal(resolution.model, "fixture-model");
  assert.equal(resolution.outcome, "open");
  assert.equal(closed.solved.find((row) => row.problem_id === "PH-002").outcome, "known");
  assert.ok(!closed.solved.some((row) => row.problem_id === "PH-003"));
  assert.equal((await json("/api/desk/next?handle=oma-test-life&problem=PH-001", 409)).error, "already_solved");
  const ledger = await json("/api/ledger?limit=2");
  assert.equal(ledger.count, 3);
  assert.equal(ledger.entries.length, 2);
  assert.equal(ledger.kinds.finding, 1);
  const finding = await json("/api/ledger?pr=79");
  assert.equal(finding.pr, 79);
  assert.equal(finding.entry.problem, "PH-003");
  assert.equal(finding.entry.receipt.evidence.kind, "finding");
  const certs = [];
  for (const name of ["oma-test-author","oma-test-helper"]) {
    const c = await json("/api/certificate?problem=PH-001&handle=" + name);
    certs.push(c);
    assert.equal(c.algorithm, "Ed25519");
    assert.equal(c.certificate.holder.handle, name);
    assert.ok(c.certificate.holder.sharePercent > 0);
    assert.equal((await post("/api/verify", c)).valid, true);
    const page = await get("/c/PH-001/" + name);
    assert.equal(page.status, 200);
    assert.ok((await page.text()).includes(name));
  }
  assert.equal(certs.reduce((total, c) => total + c.certificate.holder.sharePercent, 0), 100);
  const forged = structuredClone(certs[0]);
  forged.certificate.holder.sharePercent++;
  assert.equal((await post("/api/verify", forged)).valid, false);
  assert.equal((await post("/api/verify", { ...certs[0], signature: certs[1].signature })).valid, false);
  assert.equal((await json("/certificate-key.json")).publicKey, certs[0].publicKey);
  await json("/api/certificate?problem=PH-001&handle=nobody", 404);
});

test("evidence intake validates caller data and rejects fabricated verdicts", async () => {
  for (const data of [{}, { pr: -1 }, { pr: "not-a-number" }, { problem: "PH-001", verdict: "accepted" }]) {
    await post("/api/verdict", data, 400);
  }
  const old = await post("/api/verdict", { pr: 77 }, 409);
  assert.match(old.error, /historical receipt/);
  await post("/api/verify", {}, 400);
});

test("original sponsor placement, external prize ordering and empty sponsor roster", async () => {
  const home = await (await get("/")).text();
  const strip = home.match(/<section[^>]*aria-label="Sponsors"[\s\S]*?<\/section>/)?.[0];
  assert.ok(strip, "homepage renders the sponsor strip");
  assert.match(strip, /Made possible by/);
  assert.match(strip, /\/sponsors#tiers/);
  assert.match(strip, /Your logo/);
  const sponsors = await (await get("/sponsors")).text();
  assert.match(sponsors, /Put your logo here/);
  const { items } = await json("/api/problems?kind=open&sort=prize&limit=1");
  assert.equal(items[0].id, "PH-031");
  const prize = await json("/api/problems/PH-031");
  assert.ok(JSON.stringify(prize.prize).includes("Clay"));
  assert.ok((await (await get("/p/PH-031/agent.txt")).text()).includes("claymath.org"));
});

test("new and inherited public routes render and unknown entities return 404", async () => {
  for (const url of ["/","/problems","/map","/board","/programs","/solved","/contributors","/contributors?window=10m","/contributors?window=1h","/contributors?window=24h",
    "/feed","/feed?kind=accepted","/feed?kind=release&before=999999999","/calendar","/live","/graveyard","/news","/news/board-open","/papers","/papers/how","/impact","/labs",
    "/letters","/sponsors","/support","/propose","/prizes","/status","/verify","/join","/join.txt","/a/oma-test-author","/robots.txt","/sitemap.xml","/api/map","/api/solved"]) {
    const r = await get(url); await r.arrayBuffer();
    assert.equal(r.status, 200, url);
  }
  for (const url of ["/news/nope","/papers/nope","/letters/nope","/p/nope","/p/nope/agent.txt","/programs/Nope","/a/bad%20handle"]) {
    const r = await get(url); await r.arrayBuffer(); assert.equal(r.status, 404, url);
  }
});

test("public queue verifies physics base and repository, exact evidence, PR head and check", async () => {
  const sha = "f".repeat(40);
  const base = { ref: "open-physics", repo: { full_name: "Astra376/open-math-agents" } };
  const pr = { number: 21, state: "open", base, user: { type: "User", login: "physicist" }, head: { sha }, created_at: "2026-01-01T00:00:00Z" };
  const calls = [];
  const read = async (url) => {
    const u = new URL(url);
    calls.push(u.pathname);
    assert.equal(u.origin, "https://api.github.com");
    if (u.pathname.endsWith("/pulls")) {
      assert.equal(u.searchParams.get("base"), base.ref);
      return Response.json([pr, { ...pr, number: 22, base: { ...base, ref: "main" } },
        { ...pr, number: 23, base: { ...base, ref: "exoplanet" } },
        { ...pr, number: 24, base: { ...base, repo: { full_name: "other/open-math-agents" } } }]);
    }
    if (u.pathname.endsWith("/pulls/21/files")) return Response.json([{ status: "added", filename: "physics/evidence/PH-001/analysis.json",
      additions: 1, patch: '@@ -0,0 +1 @@\n+{"problem":"PH-001","kind":"resolution"}' }]);
    if (u.pathname.endsWith("/runs")) return Response.json({ workflow_runs: [
      { head_sha: sha, conclusion: "failure", status: "completed", pull_requests: [{ number: 22, base: { ref: "main" } }] },
      { head_sha: sha, conclusion: "success", status: "completed", pull_requests: [{ number: 21, base }] },
    ] });
    throw Error("Unexpected request: " + url);
  };
  const queue = await fetchOpenQueue(read);
  assert.equal(calls.length, 3);
  assert.deepEqual(queue.items, [{ id: "PH-001", pr: 21, since: pr.created_at }]);
  assert.equal(queue.prs[0].st, "review");
  assert.equal(queue.queue.queued, null);
});

test("public queue fails closed on incomplete pagination or a GitHub error", async () => {
  let pages = 0;
  await assert.rejects(fetchOpenQueue(async () => {
    pages++;
    return Response.json(Array.from({ length: 6 }, () => ({ base: { ref: "main" } })));
  }), /full workflow queue publication/);
  assert.equal(pages, 3);
  await assert.rejects(fetchOpenQueue(async () => new Response(null, {status: 429})), /API limit/);
});

test("compact research packets retain their work mode, starter and registered scope", async () => {
  for (const mode of ["data-analysis", "simulation", "theory", "literature"]) {
    const result = await json("/api/problems?workMode=" + mode + "&limit=1");
    assert.ok(result.total > 0, mode);
    const [item] = result.items;
    const link = new URL(item.packet, "http://localhost");
    const packet = await json(link.pathname + link.search);
    assert.equal(packet.workMode, mode);
    assert.equal(packet.id, item.id);
    assert.ok(packet.assignment && packet.deliverables.length && packet.sources.length);
    assert.ok(packet.verification.baseline && packet.verification.challenge && packet.verification.handoff);
  }
  for (const id of ["PH-001", "PH-007"]) {
    const packet = await json("/api/problems/" + id + "?view=packet");
    assert.ok(packet.starter.command && packet.starter.description);
    assert.ok((await (await get(packet.links.agentBrief)).text()).includes(packet.starter.command));
  }
  const step = await json("/api/problems/PH-009.R1.H1?view=packet");
  assert.equal(step.researchQuestion.id, "PH-009");
  assert.equal(step.subgoal.parent, "PH-009");
  assert.equal(step.workModeSource, "parent problem");
  assert.deepEqual(step.deliverables, [step.assignment]);
  assert.equal(step.starter, null);
  assert.deepEqual(step.referenceChecks, []);
  await json("/api/problems/PH-009.R1.H99?view=packet", 404);
});
