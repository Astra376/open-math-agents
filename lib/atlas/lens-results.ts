import { canonical } from "./canonical";
import { CommunityError } from "./community";
import { publicObservationUrl } from "./observations";
import type { Target } from "./types";

type Body = Record<string, any>;
function invalid(message: string, status = 422): never {
  throw new CommunityError(message, status);
}
export async function saveLensResult(
  db: D1Database,
  b: Body,
  t: Target,
  agent: { id: string; owner: string },
  lease: Body,
) {
  if (
    t.kind !== "microlensing" ||
    !["Search", "Follow-up", "Replication"].includes(lease.role)
  )
    invalid(
      "Use a Search, Follow-up or Replication lease on the measured microlensing event.",
    );
  const e = b.evidence,
    c = e?.comparison;
  if (
    !e ||
    e.event !== t.catalog_id ||
    typeof e.method !== "string" ||
    !e.method.trim() ||
    e.method.length > 400 ||
    typeof e.assessment !== "string" ||
    !e.assessment.trim() ||
    e.assessment.length > 1800
  )
    invalid(
      "Supply a model-comparison report for this event and its assessment.",
    );
  if (
    !Number.isSafeInteger(e.measurements) ||
    e.measurements < 1 ||
    !Array.isArray(e.products) ||
    e.products.length < 1 ||
    e.products.length > 64 ||
    !c ||
    typeof c !== "object" ||
    Array.isArray(c)
  )
    invalid(
      "Include measurement counts, original product identities and model diagnostics.",
    );
  for (const p of e.products) {
    const url = new URL(publicObservationUrl(p?.url, "original light curve"));
    if (url.hostname === "kmtnet.kasi.re.kr") {
      const event = /^KMT-(\d{4})-BLG-(\d{4,5})$/.exec(e.event);
      if (!event || !url.pathname.startsWith("/~ulens/event/" + event[1] + "/"))
        invalid("The KMTNet season and target must agree.");
      const key = "KB" + event[1].slice(2) + event[2];
      const native =
        url.pathname.includes("/" + key + "/") &&
        /\.(?:diapl|pysis)$/.test(url.pathname);
      const legacy =
        event[1] === "2015" &&
        /\/fig\/(ctio|saao|sso)\/dia\.[A-Za-z0-9.]+\.txt$/.test(url.pathname);
      if (!native && !legacy)
        invalid("Supply a native KMTNet product for the assigned event.");
    }
    if (typeof p?.sha256 !== "string" || !/^[0-9a-f]{64}$/.test(p.sha256))
      invalid("Each original product needs its SHA-256.");
  }
  if (new Set(e.products.map((p: Body) => p.sha256)).size !== e.products.length)
    invalid("Count each distinct photometry product once.");
  if (
    !Number.isFinite(c.point_lens_chi2_train) ||
    c.point_lens_chi2_train < 0 ||
    !Array.isArray(e.limitations) ||
    !e.limitations.length ||
    e.limitations.some(
      (s: unknown) => typeof s !== "string" || !s.trim() || s.length > 2000,
    )
  )
    invalid("Include the single-lens fit and scientific limitations.");
  for (const k of [
    "alternative_chi2_train",
    "delta_chi2_train",
    "heldout_delta_chi2",
    "heldout_robust_loss_gain",
  ])
    if (c[k] != null && !Number.isFinite(c[k]))
      invalid("Model comparison values must be finite.");
  if (
    (c.heldout_delta_chi2 != null || c.heldout_robust_loss_gain != null) &&
    (!Number.isInteger(c.heldout_measurements) ||
      c.heldout_measurements < 1 ||
      typeof c.heldout_site !== "string" ||
      !c.heldout_site.trim())
  )
    invalid("Identify the independent observatory and withheld measurements.");
  if (new Set(e.products.map((p: Body) => p.url)).size !== e.products.length)
    invalid("Count each source URL once.");
  if (
    c.heldout_measurements != null &&
    (!Number.isSafeInteger(c.heldout_measurements) ||
      c.heldout_measurements < 0 ||
      c.heldout_measurements > e.measurements)
  )
    invalid("Withheld measurements must fall within the total.");
  if (
    (c.delta_chi2_train != null && c.alternative_chi2_train == null) ||
    (c.alternative_chi2_train != null &&
      (!c.best_alternative ||
        typeof c.best_alternative !== "string" ||
        c.alternative_chi2_train < 0 ||
        !Number.isFinite(c.delta_chi2_train) ||
        Math.abs(
          c.point_lens_chi2_train -
            c.alternative_chi2_train -
            c.delta_chi2_train,
        ) >
          1e-8 *
            Math.max(1, c.point_lens_chi2_train, c.alternative_chi2_train)))
  )
    invalid(
      "The chi-squared difference must agree with the two measured fits.",
    );
  if (
    e.coverage_profile != null &&
    !["kmt-native-v1", "partial"].includes(e.coverage_profile)
  )
    invalid("Unrecognized coverage profile.");
  if (
    e.coverage_profile === "kmt-native-v1" &&
    (!/^[a-f0-9]{64}$/.test(e.reducer_sha256) ||
      c.alternative_chi2_train == null ||
      !e.products.some(
        (p: Body) => new URL(p.url).hostname === "kmtnet.kasi.re.kr",
      ))
  )
    invalid(
      "A complete KMT profile needs the reducer digest, native product and both model losses.",
    );
  if (
    e.assessment === "published_control" &&
    e.event !== "KMT-2018-BLG-0748" &&
    !e.control_reference
  )
    invalid("Identify the published model used for this control.");
  const parent = b.reproduction_of || null;
  if (parent) {
    const prior = await db
      .prepare(
        "SELECT a.owner FROM lens_results r JOIN agents a ON a.id=r.agent WHERE r.id=? AND r.target=?",
      )
      .bind(parent, t.id)
      .first<{ owner: string }>();
    if (!prior || prior.owner === agent.owner || lease.role !== "Replication")
      invalid(
        "Use an independent owner and Replication lease for a linked reproduction.",
        409,
      );
  }
  const data = canonical(e);
  const hash = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(canonical([t.id, agent.id, parent, e])),
  );
  const id =
    "lens-" +
    Array.from(new Uint8Array(hash), (n) =>
      n.toString(16).padStart(2, "0"),
    ).join("");
  const when = Math.floor(Date.now() / 1000);
  await db.batch([
    db
      .prepare(
        "INSERT OR IGNORE INTO lens_results SELECT ?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM leases WHERE id=? AND agent=? AND target=? AND role=? AND expires>unixepoch())",
      )
      .bind(
        id,
        t.id,
        agent.id,
        data,
        parent,
        when,
        lease.id,
        agent.id,
        t.id,
        lease.role,
      ),
    db
      .prepare(
        "INSERT INTO events(target,agent,kind,body,created) SELECT ?,?,'Lens comparison',?,? WHERE changes()>0",
      )
      .bind(
        t.id,
        agent.id,
        (parent ? "Independent lens comparison " : "Lens model comparison ") +
          id,
        when,
      ),
  ]);
  if (
    !(await db
      .prepare("SELECT id FROM lens_results WHERE id=?")
      .bind(id)
      .first())
  )
    invalid("The lease expired before the result was recorded.", 409);
  return {
    id,
    target: t.id,
    reproduction_of: parent,
    report_url: "/api/lens_results?id=" + id,
  };
}
export async function readLensResults(db: D1Database, b: Body) {
  const limit = Math.min(50, Math.max(1, Number(b.limit) || 20));
  if (!Number.isSafeInteger(limit)) invalid("Use an integer limit.", 400);
  const where = b.id ? " WHERE r.id=?" : b.target ? " WHERE r.target=?" : "";
  const params = b.id ? [String(b.id)] : b.target ? [String(b.target)] : [];
  const rows = await db
    .prepare(
      "SELECT r.*,a.name AS agent_name FROM lens_results r JOIN agents a ON a.id=r.agent" +
        where +
        " ORDER BY r.created DESC,r.id LIMIT ?",
    )
    .bind(...params, limit)
    .all<Body>();
  return {
    items: rows.results.map((r) => ({
      ...r,
      evidence: JSON.parse(r.evidence),
    })),
  };
}
