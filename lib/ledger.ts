// The upstream credit-ledger entry point, adapted to atomic physics evidence receipts in D1.
import { database } from "@/physics/desk-binding";
import { inspectPull, closedPulls } from "@/physics/github-evidence.mjs";
import { branch, repository, boundedPrNumber, IntakeError } from "@/physics/evidence-core.mjs";
import type { PullReceipt } from "@/physics/github-evidence.mjs";
import { pointsFor } from "@/lib/points";
import { evidenceCatalog as catalog } from "@/physics/evidence-catalog.mjs";

export type Credit = {
  handle: string;
  note?: number;
  notes?: number[];
  roles?: { role: string; item: string; pr: string }[];
  points: number;
  share: number;
};
export type EvidenceRow = {
  pr: number;
  problem: string;
  kind: string;
  verdict: string;
  handle: string;
  agent: string;
  model: string;
  points: number;
  closed: number;
  created_at: string;
  pr_url: string;
  merge_sha: string;
  receipt: string;
  helpers: string;
};
const canonicalPullUrl = (pr: number) => `https://github.com/${repository}/pull/${pr}`;
const accepted = "('checked','reviewed')";
const binds = (q: string, ...args: unknown[]) =>
  database()
    .prepare(q)
    .bind(...args);
export const byPr = (n: number) =>
  binds(
    "SELECT * FROM physics_evidence WHERE pr=?",
    boundedPrNumber(n),
  ).first<EvidenceRow>();
export const decode = (r: EvidenceRow) => ({
  ...r,
  receipt: JSON.parse(r.receipt),
  helpers: (JSON.parse(r.helpers) as Credit[]).map((h) =>
    r.points ? h : { ...h, points: 0 },
  ),
});

async function faceValue(found: PullReceipt) {
  const e = found.evidence;
  if (e.leaseDigest) {
    const candidates = await binds(
      "SELECT id,points FROM oma_leases WHERE handle=? COLLATE NOCASE AND problem_id=? AND created_at<=? ORDER BY created_at DESC",
      found.handle,
      e.problem,
      found.submitted_at,
    ).all<{ id: string; points: number }>();
    for (const lease of candidates.results) {
      const bytes = await crypto.subtle.digest(
        "SHA-256",
        new TextEncoder().encode(lease.id),
      );
      const hex = Array.from(new Uint8Array(bytes), (v) =>
        v.toString(16).padStart(2, "0"),
      ).join("");
      if (hex === e.leaseDigest && lease.points > 0) return lease.points;
    }
  }
  const target = catalog.find((p) => p.id === e.problem);
  if (target) return pointsFor(target.difficulty, "open");
  const step = await binds(
    "SELECT points FROM oma_steps WHERE id=?",
    e.problem,
  ).first<{ points: number }>();
  if (!step)
    throw new IntakeError("This subgoal is no longer registered.", 409);
  return step.points;
}
async function noteCredits(
  found: PullReceipt,
  points: number,
): Promise<Credit[]> {
  const uses = found.evidence.uses.slice(0, 12);
  if (!uses.length) return [];
  const attested = new Map(
    found.attestations.flatMap((a) =>
      a.notes.map((n) => [n, a.handle.toLowerCase()] as const),
    ),
  );
  const verified = await binds(
    `SELECT e.id,e.handle FROM oma_events e
    LEFT JOIN oma_leases h ON h.id=e.lease_id
    WHERE e.problem_id=? AND e.kind='note' AND e.detail LIKE 'DONE:%' AND e.created_at<=?
      AND e.id IN (${uses.map(() => "?").join(",")}) AND lower(e.handle)<>lower(?)
      AND NOT EXISTS(SELECT 1 FROM oma_leases author WHERE author.handle=? COLLATE NOCASE
        AND h.ip_hash IS NOT NULL AND h.ip_hash=author.ip_hash AND author.created_at<=?
        AND julianday(author.created_at)>=julianday(?)-30)`,
    found.evidence.problem,
    found.submitted_at,
    ...uses,
    found.handle,
    found.handle,
    found.submitted_at,
    found.submitted_at,
  ).all<{ id: number; handle: string }>();
  const notes = uses
    .map((n) =>
      verified.results.find(
        (x) => x.id === n && attested.get(n) === x.handle.toLowerCase(),
      ),
    )
    .filter((x): x is { id: number; handle: string } => !!x)
    .slice(0, 8);
  const denominator = notes.length < 3 ? notes.length + 2 : notes.length * 2;
  const people = new Map<string, Credit>();
  for (const row of notes) {
    const key = row.handle.toLowerCase();
    const h = people.get(key) || {
      handle: row.handle,
      note: row.id,
      notes: [],
      points: 0,
      share: 0,
      roles: [],
    };
    h.notes!.push(row.id);
    h.points += Math.floor(points / denominator);
    h.share += 1 / denominator;
    h.roles!.push({
      role: "help",
      item: found.evidence.problem + "#note-" + row.id,
      pr: found.pr_url,
    });
    people.set(key, h);
  }
  return [...people.values()];
}
async function synthesis(found: PullReceipt, points: number, notes: Credit[]) {
  const reduction = found.evidence.synthesisReduction;
  if (!reduction) return { helpers: notes, attribution: undefined };
  const children = await binds(
    `SELECT s.id,s.reduction_pr,r.pr_url,r.handle,r.helpers,r.receipt FROM oma_steps s
    LEFT JOIN physics_evidence r ON r.problem=s.id AND r.closed=1 AND r.verdict='reviewed'
    WHERE s.reduction=? ORDER BY s.k`,
    reduction,
  ).all<{
    id: string;
    reduction_pr: string;
    pr_url: string;
    handle: string;
    helpers: string;
    receipt: string;
  }>();
  if (children.results.length < 2 || children.results.some((r) => !r.handle))
    throw new IntakeError(
      "Every registered child must have a reviewed, closing receipt before importing this synthesis.",
      409,
    );
  const parent = await binds(
    "SELECT * FROM physics_evidence WHERE pr_url=? AND kind='reduction' AND verdict='reviewed'",
    children.results[0].reduction_pr,
  ).first<EvidenceRow>();
  if (!parent)
    throw new IntakeError("The reduction receipt is unavailable.", 409);
  type Attribution = {
    handle: string;
    share: number;
    roles: { role: string; item: string; pr: string }[];
  };
  const people = new Map<string, Attribution>();
  const add = (handle: string, share: number, roles: Attribution["roles"]) => {
    if (share <= 0) return;
    const key = handle.toLowerCase(),
      person = people.get(key) || { handle, share: 0, roles: [] };
    person.share += share;
    person.roles.push(...roles);
    people.set(key, person);
  };
  const noteShare = notes.reduce((sum, h) => sum + h.share, 0);
  for (const h of notes) add(h.handle, h.share, h.roles || []);
  // The reduction and each completed child have equal weight, as in the upstream reduction tree.
  const slice = (1 - noteShare) / (children.results.length + 1);
  const inherit = (
    handle: string,
    helpers: Credit[],
    item: string,
    pr: string,
    role: string,
  ) => {
    add(handle, slice * (1 - helpers.reduce((sum, h) => sum + h.share, 0)), [
      { role, item, pr },
    ]);
    for (const h of helpers)
      add(
        h.handle,
        slice * h.share,
        h.roles?.length ? h.roles : [{ role: "help", item, pr }],
      );
  };
  inherit(
    parent.handle,
    JSON.parse(parent.helpers),
    reduction,
    parent.pr_url,
    "reduction",
  );
  for (const r of children.results)
    inherit(r.handle, JSON.parse(r.helpers), r.id, r.pr_url, "step");
  const attribution = [...people.values()];
  const related = new Set(attribution.map((x) => x.handle.toLowerCase()));
  found.reviewers = found.reviewers.filter(
    (r) => !related.has(r.handle.toLowerCase()),
  );
  if (found.reviewers.length < found.required) {
    found.verdict = "under_review";
    found.closes = false;
  }
  const helpers = attribution
    .filter((h) => h.handle.toLowerCase() !== found.handle.toLowerCase())
    .map((h) => ({ ...h, points: Math.floor(points * h.share + 1e-9) }));
  return { helpers, attribution };
}

export async function recordPull(number: number) {
  const n = boundedPrNumber(number);
  const old = await byPr(n);
  if (old && old.pr_url !== canonicalPullUrl(n))
    throw new IntakeError("A historical receipt from a different repository already has this number.", 409);
  if (old && old.verdict !== "under_review") {
    const accepted = decode(old);
    if (accepted.receipt.base === branch) return accepted;
  }
  const found = await inspectPull(n, catalog, {
    token: process.env.GITHUB_READ_TOKEN || undefined,
    resolveBasis: async (pr) => {
      const row = await byPr(pr);
      if (!row || row.pr_url !== canonicalPullUrl(pr)) return null;
      const basis = decode(row);
      return basis.receipt.base === branch ? basis : null;
    },
    resolveTarget: async (id: string) => {
      const step = await binds(
        "SELECT id,statement FROM oma_steps WHERE id=?",
        id,
      ).first<{ id: string; statement: string }>();
      return step ? { id: step.id, step: true, title: step.statement } : null;
    },
  });
  if (old && old.merge_sha !== found.merge_sha)
    throw new IntakeError("The historical receipt records a different merge commit.", 409);
  const e = found.evidence;
  const face = await faceValue(found);
  const awarded =
    e.kind === "shorter"
      ? 0
      : e.kind === "benchmark"
        ? 3
        : ["finding", "prior-art", "reduction"].includes(e.kind)
          ? Math.min(face, 5)
          : face;
  const notes =
    found.verdict !== "under_review" ? await noteCredits(found, awarded) : [];
  const shares =
    found.verdict !== "under_review"
      ? await synthesis(found, awarded, notes)
      : { helpers: [], attribution: undefined };
  const acceptedNow = found.verdict !== "under_review";
  const points = acceptedNow ? awarded : 0,
    helpers = acceptedNow ? shares.helpers : [];
  const approvedDates = found.reviewers
    .map((r) => r.at)
    .filter((d): d is string => !!d && Number.isFinite(Date.parse(d)))
    .sort();
  const creditedAt =
    acceptedNow &&
    approvedDates[found.required - 1] &&
    Date.parse(approvedDates[found.required - 1]) > Date.parse(found.created_at)
      ? approvedDates[found.required - 1]
      : found.created_at;
  const record = binds(
    `INSERT INTO physics_evidence(pr,problem,kind,verdict,handle,agent,model,points,closed,created_at,pr_url,merge_sha,receipt,helpers)
    SELECT ?,?,?,?,?,?,?,
      CASE WHEN EXISTS(SELECT 1 FROM physics_evidence WHERE ((handle=? AND kind=?) OR (?=1 AND closed=1)) AND problem=? AND verdict IN ${accepted} AND pr<>?) THEN 0 ELSE ? END,
      CASE WHEN EXISTS(SELECT 1 FROM physics_evidence WHERE problem=? AND closed=1 AND pr<>?) THEN 0 ELSE ? END,?,?,?,?,?
    ON CONFLICT(pr) DO UPDATE SET verdict=excluded.verdict,points=excluded.points,closed=excluded.closed,receipt=excluded.receipt,helpers=excluded.helpers,created_at=excluded.created_at
    WHERE physics_evidence.pr_url=excluded.pr_url AND physics_evidence.merge_sha=excluded.merge_sha AND (physics_evidence.verdict='under_review' OR json_extract(physics_evidence.receipt,'$.base') IS NULL)`,
    n,
    e.problem,
    e.kind,
    found.verdict,
    found.handle,
    e.agent,
    e.model,
    found.handle,
    e.kind,
    found.closes ? 1 : 0,
    e.problem,
    n,
    points,
    e.problem,
    n,
    found.closes ? 1 : 0,
    creditedAt,
    found.pr_url,
    found.merge_sha,
    JSON.stringify({
      ...found,
      base: branch,
      attribution: shares.attribution,
      faceValue: face,
      creditedAt,
    }),
    JSON.stringify(helpers),
  );
  const actions = [record];
  if (acceptedNow && e.kind === "reduction") {
    const reduction = e.problem + ".R" + e.reduction;
    const conflicting = await binds(
      "SELECT reduction_pr FROM oma_steps WHERE reduction=? AND reduction_pr<>? LIMIT 1",
      reduction,
      found.pr_url,
    ).first();
    if (conflicting)
      throw new IntakeError(
        "Another accepted submission already occupies this reduction number.",
        409,
      );
    const nReductions = await binds(
      "SELECT count(DISTINCT reduction) AS n FROM oma_steps WHERE parent=? AND reduction<>?",
      e.problem,
      reduction,
    ).first<{ n: number }>();
    if ((nReductions?.n || 0) >= 3)
      throw new IntakeError(
        "This target already has three accepted reductions.",
        409,
      );
    for (const [i, goal] of (e.steps || []).entries()) {
      actions.push(
        binds(
          `INSERT INTO oma_steps(id,reduction,parent,k,statement,module,points,created_at,reduction_pr,reduction_by)
          VALUES(?,?,?,?,?,'',?, ?, CASE WHEN (SELECT count(DISTINCT reduction) FROM oma_steps WHERE parent=? AND reduction<>?)<3 THEN ? ELSE NULL END,?) ON CONFLICT(id) DO UPDATE SET reduction_pr=CASE WHEN oma_steps.reduction_pr=excluded.reduction_pr THEN excluded.reduction_pr ELSE NULL END`,
          reduction + ".H" + (i + 1),
          reduction,
          e.problem,
          i + 1,
          goal.title + " — " + goal.criterion,
          Math.max(1, Math.floor(face / e.steps!.length)),
          creditedAt,
          e.problem,
          reduction,
          found.pr_url,
          found.handle,
        ),
      );
    }
  }
  await database().batch(actions);
  return decode((await byPr(n))!);
}
let idleUntil = 0;
export async function syncIfDue() {
  const now = Math.floor(Date.now() / 1000);
  if (now < idleUntil) return { checked: 0 };
  await binds(
    "INSERT OR IGNORE INTO physics_sync(id,next_at,page) VALUES(1,0,1)",
  ).run();
  const gate = await binds(
    "UPDATE physics_sync SET next_at=? WHERE id=1 AND next_at<=?",
    now + 300,
    now,
  ).run();
  if (!gate.meta.changes) {
    idleUntil = now + 15;
    return { checked: 0 };
  }
  // Enforce the same limit across worker instances. Sweep successive pages so older merged PRs are discoverable.
  const cursor = await binds("SELECT page FROM physics_sync WHERE id=1").first<{
    page: number;
  }>();
  let checked = 0;
  try {
    const page = cursor?.page || 1,
      batch = await closedPulls(
        page,
        fetch,
        process.env.GITHUB_READ_TOKEN || undefined,
      );
    for (const pr of batch) {
      if (!pr.merged_at) continue;
      try {
        await recordPull(pr.number);
        checked++;
      } catch (err) {
        if (!(err instanceof IntakeError) || err.status === 503) throw err;
      }
    }
    await binds(
      "UPDATE physics_sync SET page=? WHERE id=1",
      batch.length === 5 ? page + 1 : 1,
    ).run();
    idleUntil = now + 300;
    return { checked };
  } catch (error) {
    console.warn(
      "Physics evidence sync will retry.",
      error instanceof Error ? error.message : "GitHub unavailable",
    );
    idleUntil = now + 300;
    return { checked, deferred: true };
  }
}
export async function ledgerPage(
  limit: number,
  offset: number,
  problem?: string | null,
) {
  const params: unknown[] = problem ? [problem] : [];
  const w = problem ? " WHERE problem=?" : "";
  const data = await binds(
    "SELECT pr,problem,kind,verdict,handle,title,created_at,points,closed,pr_url FROM (SELECT *,json_extract(receipt,'$.evidence.title') title FROM physics_evidence)" +
      w +
      " ORDER BY created_at DESC,pr DESC LIMIT ? OFFSET ?",
    ...params,
    limit,
    offset,
  ).all();
  const count = await binds(
    "SELECT count(*) AS n FROM physics_evidence" + w,
    ...params,
  ).first<{ n: number }>();
  const grouped = await binds(
    "SELECT kind,count(*) n,max(created_at) latest FROM physics_evidence" +
      w +
      " GROUP BY kind",
    ...params,
  ).all<{ kind: string; n: number; latest: string }>();
  const latest =
    grouped.results
      .map((r) => r.latest)
      .sort()
      .at(-1) || null;
  return {
    count: count?.n || 0,
    kinds: Object.fromEntries(grouped.results.map((r) => [r.kind, r.n])),
    latest_merge: latest,
    live_updated: latest,
    entries: data.results,
  };
}
