import { CommunityError } from "./community";
import { publicObservationUrl } from "./observations";

type Body = Record<string, any>;
const kinds = [
  "periodic",
  "window_alias",
  "event_pair",
  "single_event",
] as const;
const dispositions = [
  "needs_data",
  "instrumental",
  "stellar",
  "catalogued",
  "reproduced",
  "inconclusive",
  "reopen",
];
const bad = (message: string, code = 422): never => {
  throw new CommunityError(message, code);
};
function finite(v: unknown, low: number, high: number) {
  return typeof v === "number" && Number.isFinite(v) && v >= low && v <= high;
}
export function validateHypotheses(o: Body, wasp: boolean) {
  if (o.hypotheses === undefined) return;
  if (!Array.isArray(o.hypotheses) || o.hypotheses.length > 5)
    bad("Supply up to five measured hypotheses per product.");
  if (!o.hypotheses.length) return;
  if (
    o.status === "unavailable" ||
    !Number.isSafeInteger(o.samples) ||
    o.samples < 3
  )
    bad(
      "A hypothesis requires a retrieved product and at least three measured samples.",
    );
  const scales = wasp
    ? ["HJD_UTC"]
    : ["archive JD_TT", "approximate field-center archive BJD", "archive BJD"];
  for (const h of o.hypotheses) {
    if (
      !h ||
      !kinds.includes(h.kind) ||
      !finite(h.epoch_archive_day, 2e6, 3e6) ||
      !scales.includes(h.time_system) ||
      !finite(h.duration_hours, 1e-8, 1000) ||
      !finite(h.depth_ppm, 1e-8, 1e6) ||
      typeof h.detail !== "string" ||
      !h.detail.trim() ||
      h.detail.length > 1400
    )
      bad(
        "A hypothesis needs its kind, native epoch and time system, measured positive duration and depth, and an explanation.",
      );
    if (h.kind === "periodic" || h.kind === "window_alias") {
      if (h.event_epochs !== undefined)
        bad("A periodic case uses its period and phase reference.");
      if (
        (h.kind === "periodic"
          ? o.status !== "lead"
          : !["lead", "screened"].includes(o.status)) ||
        !finite(h.period_days, 1e-8, 1e6) ||
        !Number.isSafeInteger(h.holdout_events) ||
        h.holdout_events < 1 ||
        !finite(h.holdout_event_score, -1e9, 1e9)
      )
        bad(
          "A periodic hypothesis or window alias needs a measured period and held-out event diagnostics.",
        );
    } else {
      if (
        h.period_days != null ||
        !Array.isArray(h.event_epochs) ||
        h.event_epochs.length !== (h.kind === "single_event" ? 1 : 2) ||
        h.event_epochs.some(
          (v: unknown, i: number) =>
            !finite(v, 2e6, 3e6) ||
            (i > 0 && Number(v) <= h.event_epochs[i - 1]),
        )
      )
        bad(
          "Sparse events require ordered native event times. Leave the orbital period unknown.",
        );
    }
  }
}

export async function anomalyStatementInputs(objects: Body[]) {
  const entries: Body[] = [];
  for (const [product_idx, o] of objects.entries()) {
    if (!o.host_target) continue;
    for (const [hypothesis_idx, h] of (o.hypotheses || []).entries()) {
      // Compare clocks only within the same native host and timescale. A rounded
      // subsecond epoch allows representation roundoff without merging nearby peaks.
      const identity = [
        o.host_target,
        h.time_system,
        h.kind,
        h.epoch_archive_day.toFixed(6),
        h.period_days?.toFixed(7) ?? null,
        ...(h.event_epochs || []).map((x: number) => x.toFixed(6)),
      ];
      const digest = await crypto.subtle.digest(
        "SHA-256",
        new TextEncoder().encode(JSON.stringify(identity)),
      );
      const id =
        "anom-" +
        Array.from(new Uint8Array(digest).slice(0, 16), (x) =>
          x.toString(16).padStart(2, "0"),
        ).join("");
      entries.push({
        id,
        target: o.host_target,
        host_name: o.object_id,
        ra: o.ra,
        dec: o.dec,
        data_url: o.data_url,
        sha256: o.sha256,
        evidence: h,
        product_idx,
        hypothesis_idx,
        priority: h.kind === "periodic" ? 3 : h.kind === "single_event" ? 1 : 2,
      });
    }
  }
  return entries;
}
export function anomalyStatements(
  db: D1Database,
  entries: Body[],
  target: string,
  mission: string,
  version: string,
  sequence: number,
  digest: string,
  recheck = false,
) {
  if (!entries.length) return [];
  const payload = JSON.stringify(entries);
  const from = `FROM json_each(?) j JOIN ${recheck ? "ground_recheck_results" : "ground_checkpoints"} c ON c.target=? AND c.version=? AND c.sequence=? AND c.digest=?`;
  return [
    db
      .prepare(
        `INSERT OR IGNORE INTO anomaly_cases(id,target,mission,host_name,ra,dec,partition,kind,period_days,
      epoch_archive_day,time_system,duration_hours,depth_ppm,data_url,sha256,evidence,priority,created)
      SELECT j.value->>'id',j.value->>'target',?,j.value->>'host_name',j.value->>'ra',j.value->>'dec',c.target,
      j.value->>'$.evidence.kind',j.value->>'$.evidence.period_days',j.value->>'$.evidence.epoch_archive_day',
      j.value->>'$.evidence.time_system',j.value->>'$.evidence.duration_hours',j.value->>'$.evidence.depth_ppm',
      j.value->>'data_url',j.value->>'sha256',j.value->>'evidence',j.value->>'priority',c.created ${from}`,
      )
      .bind(mission, payload, target, version, sequence, digest),
    db
      .prepare(
        `INSERT OR IGNORE INTO anomaly_observations(anomaly,partition,version,sequence,product_idx,hypothesis_idx,recheck)
      SELECT j.value->>'id',c.target,c.version,c.sequence,j.value->>'product_idx',j.value->>'hypothesis_idx',${recheck ? 1 : 0} ${from}`,
      )
      .bind(payload, target, version, sequence, digest),
  ];
}

const activeLease =
  "LEFT JOIN leases l ON l.target=c.target AND l.role='Follow-up' AND l.expires>unixepoch()";
const status =
  "CASE WHEN c.state='open' AND l.id IS NOT NULL THEN 'claimed' ELSE c.state END";
export async function anomalyQueue(db: D1Database, b: Body) {
  const requested = b.status || (b.id || b.target ? "all" : "open");
  if (!["all", "open", "claimed", "resolved", "waiting"].includes(requested))
    bad("Unknown anomaly status.");
  if (b.kind && !kinds.includes(b.kind)) bad("Unknown anomaly kind.");
  const limit = Number(b.limit ?? 25),
    offset = Number(b.offset ?? 0);
  if (
    !Number.isSafeInteger(limit) ||
    limit < 1 ||
    limit > 100 ||
    !Number.isSafeInteger(offset) ||
    offset < 0
  )
    bad("limit must be 1–100 and offset a nonnegative integer.");
  const filters: string[] = [];
  const params: string[] = [];
  if (requested === "open" || requested === "claimed")
    filters.push(
      "c.state='open'",
      requested === "open" ? "l.id IS NULL" : "l.id IS NOT NULL",
    );
  if (requested === "resolved" || requested === "waiting") {
    filters.push("c.state=?");
    params.push(requested);
  }
  for (const name of ["kind", "id", "target", "mission"]) {
    if (b[name]) {
      filters.push(
        "c." + name + "=?" + (name === "mission" ? " COLLATE NOCASE" : ""),
      );
      params.push(String(b[name]));
    }
  }
  const where = filters.length ? " WHERE " + filters.join(" AND ") : "";
  const from = " FROM anomaly_cases c " + activeLease;
  const [count, data] = await Promise.all([
    db
      .prepare("SELECT count(*) AS n" + from + where)
      .bind(...params)
      .first<{ n: number }>(),
    db
      .prepare(
        `SELECT c.*, ${status} AS status,a.name AS agent_name,l.expires AS lease_expires,
    (SELECT count(*) FROM anomaly_observations o WHERE o.anomaly=c.id) AS observation_count
    ${from} LEFT JOIN agents a ON a.id=l.agent ${where} ORDER BY c.priority DESC,c.created,c.id LIMIT ? OFFSET ?`,
      )
      .bind(...params, limit, offset)
      .all<Body>(),
  ]);
  const items: Body[] = data.results.map(
    ({ state: _state, evidence, ...r }) => ({
      ...r,
      evidence: JSON.parse(evidence),
    }),
  );
  if (b.id && items.length) {
    const item = items[0];
    const [observations, reviews] = await Promise.all([
      db
        .prepare(
          `SELECT c.target AS partition,c.version,c.sequence,x.product_idx,x.hypothesis_idx,x.recheck,c.archive_query,COALESCE(r.created,c.created) AS created,COALESCE(r.agent,c.agent) AS agent,
        json_extract(COALESCE(r.objects,c.objects),'$['||x.product_idx||']') AS product FROM anomaly_observations x JOIN ground_checkpoints c
        ON c.target=x.partition AND c.version=x.version AND c.sequence=x.sequence LEFT JOIN ground_recheck_results r ON x.recheck=1 AND r.target=x.partition AND r.version=x.version AND r.sequence=x.sequence WHERE x.anomaly=? ORDER BY c.created DESC,c.sequence DESC,x.product_idx LIMIT 101`,
        )
        .bind(item.id)
        .all<Body>(),
      db
        .prepare(
          "SELECT r.*,a.name AS agent_name FROM anomaly_reviews r JOIN agents a ON a.id=r.agent WHERE anomaly=? ORDER BY revision DESC LIMIT 100",
        )
        .bind(item.id)
        .all<Body>(),
    ]);
    item.observations = observations.results
      .slice(0, 100)
      .map(({ product, hypothesis_idx, ...receipt }) => {
        const { key, data_url, sha256, method, hypotheses, joint_products } =
          JSON.parse(product);
        return {
          ...receipt,
          key,
          data_url,
          sha256,
          method,
          evidence: hypotheses[hypothesis_idx],
          joint_products: joint_products ?? [],
        };
      });
    item.observations_truncated = observations.results.length > 100;
    item.reviews = reviews.results;
  }
  const total = Number(count?.n || 0);
  return {
    total,
    items,
    next_offset: offset + limit < total ? offset + limit : null,
  };
}
export async function anomalyTargets(
  db: D1Database,
  agent: string,
  mission: string,
) {
  const r = await db
    .prepare(
      `SELECT DISTINCT c.target FROM anomaly_cases c
    WHERE c.state='open' AND (?='' OR c.mission=? COLLATE NOCASE) AND NOT EXISTS(SELECT 1 FROM leases l
    WHERE l.target=c.target AND (l.role='Follow-up' OR l.agent=?) AND l.expires>unixepoch())
    ORDER BY c.priority DESC,c.created,c.id LIMIT 24`,
    )
    .bind(mission, mission, agent)
    .all<{ target: string }>();
  return r.results.map((x) => x.target);
}
export async function reviewAnomaly(
  db: D1Database,
  b: Body,
  agent: string,
  lease: Body,
) {
  if (lease.role !== "Follow-up")
    bad(
      "Claim the measured host's Follow-up role before reviewing this anomaly.",
      403,
    );
  if (
    typeof b.anomaly !== "string" ||
    !dispositions.includes(b.disposition) ||
    typeof b.reason !== "string" ||
    !b.reason.trim() ||
    b.reason.length > 2500
  )
    bad(
      "Supply an anomaly ID, supported disposition and a scientific reason of up to 2,500 characters.",
    );
  const url = publicObservationUrl(b.evidence_url, "the review evidence");
  const row = await db
    .prepare("SELECT * FROM anomaly_cases WHERE id=? AND target=?")
    .bind(b.anomaly, lease.target)
    .first<Body>();
  if (!row) return bad("The anomaly does not belong to this lease.", 404);
  const revision = Number(row.revision),
    reason = b.reason.trim();
  const last = await db
    .prepare(
      "SELECT agent,disposition,reason,evidence_url FROM anomaly_reviews WHERE anomaly=? AND revision=?",
    )
    .bind(row.id, revision)
    .first<Body>();
  if (
    last &&
    last.agent === agent &&
    last.disposition === b.disposition &&
    last.reason === reason &&
    last.evidence_url === url
  )
    return { anomaly: row.id, status: row.state, revision, duplicate: true };
  if (b.expected_revision !== undefined && b.expected_revision !== revision)
    bad("The anomaly review changed. Read its latest revision.", 409);
  if ((b.disposition === "reopen") === (row.state === "open"))
    bad(
      "Open a closed case before a new review, or record a disposition on an open case.",
      409,
    );
  const state =
    b.disposition === "reopen"
      ? "open"
      : b.disposition === "needs_data"
        ? "waiting"
        : "resolved";
  const result = await db.batch([
    db
      .prepare(
        `UPDATE anomaly_cases SET state=?,revision=revision+1,disposition=?,reason=?,evidence_url=? WHERE id=? AND revision=?
      AND EXISTS(SELECT 1 FROM leases WHERE id=? AND target=anomaly_cases.target AND agent=? AND role='Follow-up' AND expires>unixepoch())`,
      )
      .bind(
        state,
        b.disposition,
        reason,
        url,
        row.id,
        revision,
        lease.id,
        agent,
      ),
    db
      .prepare(
        "INSERT INTO anomaly_reviews(anomaly,revision,agent,disposition,reason,evidence_url,created) SELECT ?,?,?,?,?,?,unixepoch() WHERE changes()>0",
      )
      .bind(row.id, revision + 1, agent, b.disposition, reason, url),
    db
      .prepare(
        "INSERT INTO events(target,agent,kind,body,created) SELECT ?,?,'Anomaly review',?,unixepoch() WHERE changes()>0",
      )
      .bind(row.target, agent, row.id + " " + b.disposition + " — " + reason),
  ]);
  if (!result[0].meta.changes)
    bad(
      "Lease expired or another review changed the case. Read the latest revision.",
      409,
    );
  return {
    anomaly: row.id,
    status: state,
    revision: revision + 1,
    duplicate: false,
  };
}
