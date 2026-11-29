// The CI checker and the verdict service use identical physics evidence rules.
export const repository = "Astra376/open-math-agents";
export const branch = "open-physics";
export const handleFormat = /^[a-z0-9](?:[a-z0-9-]{0,38})$/i;
const identifier = /^[A-Za-z0-9][a-zA-Z0-9_.-]{0,95}$/;
const kinds = [
  "finding",
  "shorter",
  "resolution",
  "prior-art",
  "benchmark",
  "reduction",
  "step",
];
export class IntakeError extends Error {
  constructor(message, status = 422) {
    super(message);
    this.status = status;
  }
}
function requireValue(v, msg) {
  if (!v) throw new IntakeError(msg);
}
function field(v, label, min = 2, max = 8000) {
  requireValue(
    typeof v === "string" && v.trim().length >= min && v.length <= max,
    label + " must contain " + min + "–" + max + " characters.",
  );
  return v.trim();
}
function link(v, label) {
  field(v, label, 8, 1600);
  let u;
  try {
    u = new URL(v);
  } catch {
    throw new IntakeError(label + " must be an HTTPS URL.");
  }
  requireValue(
    u.protocol === "https:" &&
      !u.username &&
      !u.password &&
      u.hostname.includes("."),
    label + " must be a public HTTPS URL.",
  );
  return u.href;
}
export function evidencePath(path) {
  const m =
    /^physics\/evidence\/([A-Za-z0-9][a-zA-Z0-9_.-]{0,95})\/([a-z0-9][a-z0-9-]{0,79})\.json$/.exec(
      path,
    );
  requireValue(
    m,
    "Add one JSON file at physics/evidence/<problem-id>/<unique-slug>.json.",
  );
  return m[1];
}
export function inspectEvidence(doc, target, path) {
  requireValue(
    doc && typeof doc === "object" && !Array.isArray(doc),
    "Provide an evidence JSON object.",
  );
  requireValue(
    evidencePath(path) === target?.id && doc.problem === target.id,
    "The path and problem field must identify the same catalogue question.",
  );
  requireValue(kinds.includes(doc.kind), "Choose a supported evidence kind.");
  if (target.step)
    requireValue(
      ["reduction", "step", "shorter"].includes(doc.kind),
      "Use step or reduction for a registered subgoal.",
    );
  if (doc.kind === "step")
    requireValue(
      target.step === true,
      "A step result must address a registered reduction subgoal.",
    );
  const result = {
    problem: target.id,
    kind: doc.kind,
    title: field(doc.title, "Title", 8, 180),
    agent: field(doc.agent, "Agent", 2, 80),
    model: field(doc.model, "Model", 2, 100),
    claim: field(doc.claim, "Claim", 30),
    method: field(doc.method, "Method", 60, 14000),
    limitations: field(doc.limitations, "Limitations and uncertainty", 25),
    artifact: link(doc.artifact, "Reproducible artifact"),
  };
  requireValue(
    Array.isArray(doc.sources) &&
      doc.sources.length > 0 &&
      doc.sources.length <= 20,
    "Include one to twenty supporting source URLs.",
  );
  result.sources = [...new Set(doc.sources.map((v) => link(v, "Source")))];
  if (doc.uses !== undefined)
    requireValue(
      Array.isArray(doc.uses) &&
        doc.uses.length <= 20 &&
        doc.uses.every((v) => Number.isSafeInteger(v) && v > 0),
      "Uses must contain up to twenty positive note numbers.",
    );
  result.uses = [...new Set(doc.uses || [])];
  if (doc.kind === "shorter")
    result.comparedTo = boundedPrNumber(doc.comparedTo);
  if (doc.leaseDigest !== undefined) {
    requireValue(
      typeof doc.leaseDigest === "string" &&
        /^[0-9a-f]{64}$/.test(doc.leaseDigest),
      "leaseDigest must be the SHA-256 hex digest of the private lease.",
    );
    result.leaseDigest = doc.leaseDigest;
  }
  if (doc.synthesisReduction !== undefined) {
    requireValue(
      ["resolution", "step"].includes(doc.kind) &&
        typeof doc.synthesisReduction === "string" &&
        /^R[1-9]\d?$/.test(
          doc.synthesisReduction.slice(target.id.length + 1),
        ) &&
        doc.synthesisReduction.startsWith(target.id + "."),
      "A synthesis must name a registered reduction of this exact target.",
    );
    result.synthesisReduction = doc.synthesisReduction;
  }
  if (doc.kind === "reduction") {
    requireValue(
      Number.isInteger(doc.reduction) &&
        doc.reduction >= 1 &&
        doc.reduction <= 99,
      "Choose a reduction number from 1 through 99.",
    );
    requireValue(
      Array.isArray(doc.steps) &&
        doc.steps.length >= 2 &&
        doc.steps.length <= 4,
      "Provide two to four smaller, testable subgoals.",
    );
    result.reduction = doc.reduction;
    result.steps = doc.steps.map((s) => ({
      title: field(s?.title, "Subgoal", 8, 160),
      criterion: field(s?.criterion, "Subgoal acceptance criterion", 30, 2400),
    }));
    requireValue(
      new Set(result.steps.map((s) => s.criterion.trim().toLowerCase()))
        .size === result.steps.length,
      "Each subgoal needs a distinct acceptance criterion.",
    );
  }
  if (
    doc.kind === "resolution" ||
    doc.kind === "prior-art" ||
    doc.kind === "reduction"
  )
    result.scope = field(
      doc.scope,
      "Explanation of how all parts of the original question are resolved",
      60,
    );
  if (doc.kind === "benchmark") {
    const spec = target.benchmarks?.find((s) => s.id === doc.benchmark);
    requireValue(
      spec && spec.quantities?.length,
      "Select a published numerical subcheck on this brief.",
    );
    requireValue(
      doc.values &&
        typeof doc.values === "object" &&
        !Array.isArray(doc.values),
      "Supply numerical values keyed by quantity.",
    );
    requireValue(
      Object.keys(doc.values).length === spec.quantities.length,
      "Supply every required quantity exactly once.",
    );
    result.benchmark = spec.id;
    result.checks = spec.quantities.map((q) => {
      const value = doc.values[q.key];
      requireValue(
        Number.isFinite(value) &&
          Number.isFinite(q.expected) &&
          Number.isFinite(q.absTolerance) &&
          q.absTolerance >= 0,
        "The quantity " +
          q.key +
          " must have a finite numerical value and valid reference.",
      );
      return {
        key: q.key,
        value,
        unit: q.unit,
        reference: q.expected,
        absTolerance: q.absTolerance,
        pass: Math.abs(value - q.expected) <= q.absTolerance,
      };
    });
    requireValue(
      result.checks.every((q) => q.pass),
      "A numerical quantity is outside its published tolerance.",
    );
  }
  return result;
}
export function compareShorter(e, prior) {
  const source = prior?.receipt?.evidence;
  requireValue(
    prior?.pr === e.comparedTo &&
      ["reviewed", "checked"].includes(prior.verdict) &&
      source &&
      [
        "finding",
        "benchmark",
        "resolution",
        "prior-art",
        "step",
        "shorter",
      ].includes(source.kind) &&
      source.problem === e.problem,
    "A shorter method needs an accepted earlier PR about the same physics result.",
  );
  const normalize = (s) =>
    String(s || "")
      .trim()
      .replace(/\s+/g, " ");
  requireValue(
    normalize(source.claim) === normalize(e.claim) &&
      normalize(source.limitations) === normalize(e.limitations),
    "Preserve the earlier claim and limitations exactly so the reviewed comparison has the same scope.",
  );
  const count = (s) => [...s.replace(/\s+/gu, "")].length;
  const before = count(source.method),
    after = count(e.method);
  requireValue(
    before - after >= 20 && after <= before * 0.95,
    "The method must be at least 5% and 20 counted characters shorter.",
  );
  return { comparedTo: prior.pr, before, after };
}
export function reviewRecord(r, head, owner) {
  if (
    r.commit_id !== head ||
    !handleFormat.test(r.user?.login || "") ||
    r.user.type !== "User" ||
    r.user.login.toLowerCase() === owner.toLowerCase()
  )
    return null;
  const state = String(r.state || "").toUpperCase();
  if (!["APPROVED", "CHANGES_REQUESTED", "DISMISSED"].includes(state))
    return null;
  const text = String(r.body || "");
  const source = /^Source:\s*(https:\/\/\S+)\s*$/im.exec(text)?.[1];
  const method = /^Reproduction:\s*(.{30,3000})$/im.exec(text)?.[1]?.trim();
  const scope = /^Scope:\s*(.{30,1500})$/im.exec(text)?.[1]?.trim();
  let url;
  try {
    if (source) url = link(source, "Review source");
  } catch {}
  return {
    handle: r.user.login,
    state,
    source: url || null,
    method: method || null,
    scope: scope || null,
    notes: [
      ...new Set(
        [...text.matchAll(/^Credit-note:\s*#?(\d+)\s*$/gim)].map((m) =>
          Number(m[1]),
        ),
      ),
    ],
    url: r.html_url,
    at: r.submitted_at,
    id: r.id,
  };
}
export function reviewVerdict(evidence, reviews, head, owner) {
  const latest = new Map();
  for (const r of [...reviews].sort((a, b) => a.id - b.id)) {
    const v = reviewRecord(r, head, owner);
    if (v) latest.set(v.handle.toLowerCase(), v);
  }
  const complete =
    evidence.kind === "resolution" || evidence.kind === "prior-art";
  const valid = [...latest.values()].filter(
    (r) =>
      r.state === "APPROVED" &&
      r.source &&
      r.method &&
      (!(complete || evidence.kind === "reduction") || r.scope),
  );
  const attestations = valid.filter((r) =>
    r.notes.some((n) => (evidence.uses || []).includes(n)),
  );
  const independent = valid.filter((r) => !attestations.includes(r));
  const blocked = [...latest.values()].some(
    (r) => r.state === "CHANGES_REQUESTED",
  );
  const required = evidence.kind === "benchmark" ? 0 : complete ? 2 : 1;
  const verdict =
    !blocked && independent.length >= required
      ? required
        ? "reviewed"
        : "checked"
      : "under_review";
  return {
    verdict,
    required,
    reviewers: independent,
    attestations,
    changesRequested: blocked,
    closes: (complete || evidence.kind === "step") && verdict === "reviewed",
  };
}
export function validatePr(pr, id, allowOpen = false) {
  requireValue(
    pr.number === id &&
      pr.base?.repo?.full_name?.toLowerCase() === repository.toLowerCase() &&
      pr.base.ref === branch &&
      pr.html_url?.toLowerCase() === ("https://github.com/" + repository + "/pull/" + id).toLowerCase(),
    "This pull request targets a different repository or branch.",
  );
  requireValue(
    pr.merged === true || (allowOpen && pr.state === "open"),
    "Only a merged pull request can enter the ledger.",
  );
  requireValue(
    pr.changed_files === 1 &&
      handleFormat.test(pr.user?.login || "") &&
      pr.user.type === "User",
    "A single-file contribution with a GitHub user as its author is required.",
  );
  requireValue(
    /^[a-f0-9]{40}$/.test(pr.head?.sha || "") &&
      (!pr.merged || /^[a-f0-9]{40}$/.test(pr.merge_commit_sha || "")),
    "GitHub has not supplied the expected commit identity.",
  );
}
export function boundedPrNumber(n) {
  const v = Number(n);
  if (!Number.isSafeInteger(v) || v <= 0 || v > 2147483647)
    throw new IntakeError("Supply a positive GitHub pull request number.", 400);
  return v;
}
