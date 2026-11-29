import { canonical } from "./canonical";
import { CommunityError } from "./community";
import { anomalyStatements, anomalyStatementInputs } from "./anomalies";
import {
  validateObject,
  sha256,
  prepareGroundHosts,
  groundHostStatements,
} from "./ground-progress";
import type { Target } from "./types";
type Body = Record<string, any>;
const fail = (message: string, status = 422): never => {
  throw new CommunityError(message, status);
};
const method =
  "Ground photometry v2; frozen multi-period BLS, residual and sparse-event screens";
export async function groundRechecks(db: D1Database, b: Body) {
  const limit = Number(b.limit ?? 25),
    offset = Number(b.offset ?? 0),
    status = b.status || "pending";
  if (
    !["pending", "finished"].includes(status) ||
    !Number.isSafeInteger(limit) ||
    limit <= 0 ||
    limit > 100 ||
    !Number.isSafeInteger(offset) ||
    offset < 0
  )
    fail("Choose pending or finished, limit 1–100 and a nonnegative offset.");
  const filter = [
    "r.target IS " + (status === "pending" ? "" : "NOT ") + "NULL",
  ];
  if (b.available === true || b.available === "true") {
    filter.push(
      "NOT EXISTS (SELECT 1 FROM leases l WHERE l.target=w.target AND l.role='Search' AND l.expires>unixepoch())",
    );
  }
  const args: (string | number)[] = [];
  if (b.target) {
    filter.push("w.target=?");
    args.push(String(b.target));
  }
  if (b.sequence != null) {
    const seq = Number(b.sequence);
    if (!b.target || !Number.isSafeInteger(seq) || seq <= 0)
      fail("Select a partition and a positive original checkpoint sequence.");
    filter.push("w.sequence=?");
    args.push(seq);
  }
  const includeObjects = b.target && b.sequence != null;
  const from = ` FROM ground_recheck_work w JOIN ground_checkpoints c USING(target,version,sequence)
 LEFT JOIN ground_recheck_results r USING(target,version,sequence) WHERE ${filter.join(" AND ")}`;
  const [data, count] = await Promise.all([
    db
      .prepare(
        `SELECT w.*,NULLIF(c.previous_cursor,'') AS previous_cursor,NULLIF(c.cursor,'') AS cursor,c.examined-c.previous_count AS expected_products,
 c.digest AS original_digest,r.digest AS recheck_digest,c.created AS original_created,r.created AS rechecked_at
 ${includeObjects ? ",c.objects AS original_objects,r.objects AS rechecked_objects" : ""}${from} ORDER BY c.created,w.target,w.sequence LIMIT ? OFFSET ?`,
      )
      .bind(...args, limit, offset)
      .all<Body>(),
    db
      .prepare("SELECT count(*) AS n" + from)
      .bind(...args)
      .first<{ n: number }>(),
  ]);
  const total = Number(count?.n || 0);
  const items = data.results.map((r) =>
    includeObjects
      ? {
          ...r,
          original_objects: JSON.parse(r.original_objects),
          rechecked_objects: r.rechecked_objects
            ? JSON.parse(r.rechecked_objects)
            : null,
        }
      : r,
  );
  return {
    profile: "ground_multi_v2",
    status,
    total,
    items,
    next_offset: offset + limit < total ? offset + limit : null,
  };
}
export async function groundRecheck(
  db: D1Database,
  b: Body,
  target: Target,
  agent: { id: string },
  lease: Body,
) {
  if (lease.role !== "Search" || target.kind !== "ground_partition")
    fail("Use a Search lease on the original survey partition.", 403);
  const sequence = b.sequence,
    version = (target.partition as { inventory_version: string })
      .inventory_version;
  if (
    !Number.isSafeInteger(sequence) ||
    sequence < 1 ||
    !Array.isArray(b.objects) ||
    !b.objects.length ||
    b.objects.length > 32
  )
    fail(
      "Provide the original checkpoint sequence and its complete remeasured product page.",
    );
  const row = await db
    .prepare(
      "SELECT c.objects FROM ground_checkpoints c JOIN ground_recheck_work w USING(target,version,sequence) WHERE c.target=? AND c.version=? AND c.sequence=?",
    )
    .bind(target.id, version, sequence)
    .first<{ objects: string }>();
  if (!row)
    return fail(
      "No eligible earlier detector page exists at this sequence.",
      404,
    );
  const old: Body[] = JSON.parse(row.objects),
    wasp = target.mission === "SuperWASP";
  const objects: Body[] = b.objects.map((o: unknown) =>
    validateObject(o, wasp),
  );
  if (
    old.length !== objects.length ||
    objects.some(
      (o, i) =>
        o.key !== old[i].key ||
        o.object_id !== old[i].object_id ||
        o.data_url !== old[i].data_url ||
        o.ra !== old[i].ra ||
        o.dec !== old[i].dec ||
        o.sha256 !== old[i].sha256 ||
        o.method !== method,
    )
  )
    fail(
      "Use v2 measurements from exactly the original keys, positions, URLs and bytes.",
      409,
    );
  const hosts = await prepareGroundHosts(objects, target, wasp);
  const normalized = canonical(objects);
  if (new TextEncoder().encode(normalized).length > 82000)
    fail("Recheck payload exceeds 82 kB.", 413);
  const digest = await sha256(normalized);
  const entries = await anomalyStatementInputs(objects);
  const result = await db.batch([
    db
      .prepare(
        `INSERT OR IGNORE INTO ground_recheck_results(target,version,sequence,digest,objects,agent,created) SELECT ?,?,?,?,?,?,unixepoch()
     WHERE EXISTS(SELECT 1 FROM leases WHERE id=? AND target=? AND role='Search' AND agent=? AND expires>unixepoch())`,
      )
      .bind(
        target.id,
        version,
        sequence,
        digest,
        JSON.stringify(objects),
        agent.id,
        lease.id,
        target.id,
        agent.id,
      ),
    db
      .prepare(
        "INSERT INTO events(target,agent,kind,body,created) SELECT ?,?,'Survey reanalysis',?,unixepoch() WHERE changes()>0",
      )
      .bind(
        target.id,
        agent.id,
        "Remeasured " + objects.length + " original ground products using v2.",
      ),
    ...groundHostStatements(db, hosts, agent.id, target.id),
    ...anomalyStatements(
      db,
      entries,
      target.id,
      target.mission,
      version,
      sequence,
      digest,
      true,
    ),
  ]);
  const saved = await db
    .prepare(
      "SELECT digest FROM ground_recheck_results WHERE target=? AND version=? AND sequence=?",
    )
    .bind(target.id, version, sequence)
    .first<{ digest: string }>();
  if (saved?.digest !== digest)
    fail(
      "Lease expired or a different immutable reanalysis has been recorded.",
      409,
    );
  return {
    accepted: true,
    duplicate: !result[0].meta.changes,
    target: target.id,
    sequence,
    profile: "ground_multi_v2",
    digest,
    products: objects.length,
    hypotheses: entries.length,
  };
}
