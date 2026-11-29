import {
  validateHypotheses,
  anomalyStatementInputs,
  anomalyStatements,
} from "./anomalies";
import { canonical } from "./canonical";
import { CommunityError } from "./community";
import {
  groundAt,
  groundById,
  groundQueueIdAt,
  groundPrograms,
} from "./ground-survey";
import type { Target } from "./types";

type Body = Record<string, any>;
type Partition = {
  survey: string;
  predicate: string;
  expected_products: number;
  inventory_version: string;
};
type Cursor = string | null;
const archive = "https://exoplanetarchive.ipac.caltech.edu";
const maxObjects = 32;
const outcomes = ["screened", "lead", "insufficient", "unavailable"] as const;
const invalid = (message: string, code = 422): never => {
  throw new CommunityError(message, code);
};
const schema = (target: Target) => {
  if (target.kind !== "ground_partition" || !target.partition)
    return invalid("Choose a SuperWASP or KELT partition.");
  return target.partition as Partition;
};
function text(v: unknown, label: string, limit: number) {
  if (
    typeof v !== "string" ||
    !v.trim() ||
    v.length > limit ||
    /[\u0000-\u001f]/.test(v)
  )
    return invalid("Invalid " + label + ".");
  return v.trim();
}
function cursorValue(v: unknown): Cursor {
  return v === null
    ? null
    : text(v, "archive cursor (use null for the first page)", 220);
}
function outcome(row: Body, expected: number) {
  if (!row.exhausted) return "in_progress";
  if (row.examined !== expected) return "inventory_changed";
  return row.insufficient || row.unavailable
    ? "enumerated_with_gaps"
    : "complete";
}
async function latest(db: D1Database, target: string, version: string) {
  return db
    .prepare(
      "SELECT sequence,cursor,examined,screened,leads,insufficient,unavailable,exhausted,created FROM ground_checkpoints WHERE target=? AND version=? ORDER BY sequence DESC LIMIT 1",
    )
    .bind(target, version)
    .first<Body>();
}
export async function groundProgress(
  db: D1Database,
  target: Target,
  params?: Body,
) {
  const p = schema(target);
  const last = await latest(db, target.id, p.inventory_version);
  const summary = {
    target: target.id,
    inventory_version: p.inventory_version,
    expected_rows: p.expected_products,
    cursor: last?.cursor || null,
    examined: last?.examined || 0,
    screened: last?.screened || 0,
    leads: last?.leads || 0,
    insufficient: last?.insufficient || 0,
    unavailable: last?.unavailable || 0,
    exhausted: Boolean(last?.exhausted),
    status: last ? outcome(last, p.expected_products) : "unstarted",
    updated: last?.created ?? null,
  };
  if (!params) return summary;
  const after = Number(params.after ?? 0),
    limit = Number(params.limit ?? 20);
  if (
    !Number.isSafeInteger(after) ||
    after < 0 ||
    !Number.isInteger(limit) ||
    limit < 1 ||
    limit > 100
  )
    return invalid(
      "after must be a nonnegative product ordinal and limit must be 1–100.",
    );
  if (params.status && !outcomes.includes(params.status))
    return invalid("Unknown product outcome.");
  const data = await db
    .prepare(
      `SELECT c.previous_count+CAST(j.key AS INTEGER)+1 AS ordinal,j.value AS receipt,c.agent,c.created,c.archive_query
    FROM ground_checkpoints c,json_each(c.objects) j WHERE c.target=? AND c.version=? AND c.examined>?
    AND c.previous_count+CAST(j.key AS INTEGER)+1>? AND (?='' OR j.value->>'status'=?)
    ORDER BY c.sequence,CAST(j.key AS INTEGER) LIMIT ?`,
    )
    .bind(
      target.id,
      p.inventory_version,
      after,
      after,
      params.status || "",
      params.status || "",
      limit + 1,
    )
    .all<Body>();
  const items = data.results.slice(0, limit).map((r) => ({
    ...JSON.parse(r.receipt),
    ordinal: r.ordinal,
    agent: r.agent,
    created: r.created,
    archive_query: r.archive_query,
  }));
  return {
    ...summary,
    items,
    next_after:
      data.results.length > limit ? items[items.length - 1].ordinal : null,
  };
}
export function validateObject(raw: unknown, wasp: boolean) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw))
    return invalid("Each product requires an archive identity and result.");
  const o = raw as Body;
  const key = text(o.key, "archive key", 220),
    id = text(o.object_id, "source identifier", 110);
  if (
    wasp ? key !== id : key.split("|").length !== 4 || key.split("|")[0] !== id
  )
    return invalid("Archive source and pagination key disagree.");
  if (
    !Number.isFinite(o.ra) ||
    o.ra < 0 ||
    o.ra >= 360 ||
    !Number.isFinite(o.dec) ||
    Math.abs(o.dec) > 90
  )
    return invalid("Provide the archive coordinates in ICRS degrees.");
  let url: URL;
  try {
    url = new URL(String(o.data_url));
  } catch {
    return invalid("Provide the original archive product URL.");
  }
  if (
    url.origin !== archive ||
    !url.pathname.startsWith(
      wasp ? "/data/ETSS/SuperWASP/" : "/data/ETSS/KELT2/",
    ) ||
    url.username ||
    url.password ||
    url.hash ||
    url.search
  )
    return invalid("A direct public NASA survey product URL is required.");
  if (!outcomes.includes(o.status)) return invalid("Unknown product outcome.");
  text(o.method, "method", 1400);
  if (o.status !== "unavailable" && !/^[a-f0-9]{64}$/.test(o.sha256))
    return invalid("Supply the SHA-256 of the observed light curve.");
  if (
    o.status === "lead" &&
    (!Number.isFinite(o.period_days) || o.period_days <= 0)
  )
    return invalid(
      "A periodic transit lead needs a measured positive orbital period.",
    );
  if (
    (o.status === "lead" || o.status === "screened") &&
    (!Number.isSafeInteger(o.samples) || o.samples < 3)
  )
    return invalid("A screen needs actual retained photometric measurements.");
  if (
    (o.status === "insufficient" || o.status === "unavailable") &&
    !text(o.detail, "reason the product could not be screened", 1800)
  )
    return invalid("Explain incomplete coverage.");
  validateHypotheses(o, wasp);
  const { host_target: _ignored, ...receipt } = o;
  return { ...receipt, key, object_id: id, data_url: url.href };
}

// Confirm the exact next native keys on the archive side. A client cannot skip an
// inconvenient source, invent records, or close a partition on a local time limit.
async function verifyPage(
  p: Partition,
  wasp: boolean,
  previous: Cursor,
  objects: Body[],
  exhausted: boolean,
  fetchArchive: typeof fetch,
) {
  const cols = wasp
    ? ["sourceid"]
    : ["kelt_sourceid", "kelt_orientation", "proc_type", "kelt_proc_version"];
  const table = wasp ? "superwasptimeseries" : "kelttimeseries";
  let predicate = "(" + p.predicate + ")";
  if (previous) {
    const parts = previous.split("|");
    if (parts.length !== cols.length) return invalid("Invalid archive cursor.");
    const values = parts.map((part) => "'" + part.replaceAll("'", "''") + "'");
    const alternatives = cols.map((col, i) =>
      [
        ...cols.slice(0, i).map((c, j) => c + "=" + values[j]),
        col + ">" + values[i],
      ].join(" AND "),
    );
    predicate +=
      " AND (" + alternatives.map((q) => "(" + q + ")").join(" OR ") + ")";
  }
  const query = `SELECT TOP ${objects.length + 1} ${cols.join(",")},ra,dec,npts,${wasp ? "tile" : "kelt_field"} FROM ${table} WHERE ${predicate} ORDER BY ${cols.join(",")}`;
  const url =
    archive + "/TAP/sync?" + new URLSearchParams({ query, format: "json" });
  let records: Body[];
  try {
    const response = await fetchArchive(url, {
      signal: AbortSignal.timeout(25000),
      headers: { Accept: "application/json" },
    });
    if (!response.ok) throw Error(String(response.status));
    records = (await response.json()) as Body[];
    if (!Array.isArray(records)) throw Error("invalid archive response");
  } catch {
    return invalid(
      "NASA could not verify this archive page. Keep the measured packet and retry without advancing the cursor.",
      503,
    );
  }
  if (
    records.length < objects.length ||
    (exhausted && records.length !== objects.length)
  )
    return invalid(
      "The archive contains a different page or more rows. Re-read the partition before recording exhaustion.",
      409,
    );
  for (const [i, o] of objects.entries()) {
    const r = records[i];
    let path: string;
    try {
      path = decodeURIComponent(new URL(o.data_url).pathname);
    } catch {
      return invalid("Invalid archive URL encoding.");
    }
    if (wasp) {
      if (
        path !==
        "/data/ETSS/SuperWASP/TBL/DR1/" +
          r.tile +
          "/" +
          o.object_id.replace(" ", "_") +
          "_lc.tbl"
      )
        return invalid(
          "The photometry URL must identify this SuperWASP tile and source.",
          409,
        );
    } else {
      const file =
        /^\/data\/ETSS\/KELT2\/\d{3}\/\d{3}\/\d{2}\/KELT_([NS]\d{2})_lc_([0-9]+)_(V[0-9]+)_(east|west)_(raw|tfa)_lc\.tbl$/.exec(
          path,
        );
      if (
        !file ||
        file[1] !== r.kelt_field ||
        file[3] !== r.kelt_proc_version ||
        file[4] !== r.kelt_orientation ||
        file[5] !== r.proc_type
      )
        return invalid(
          "The KELT product must match the archive field, orientation, version and reduction.",
          409,
        );
    }
    if (
      Number.isFinite(o.samples) &&
      Number.isFinite(r.npts) &&
      o.samples > r.npts
    )
      return invalid(
        "The number of retained measurements exceeds the archive count.",
        409,
      );
    if (
      cols.map((k) => r[k]).join("|") !== o.key ||
      r[cols[0]] !== o.object_id ||
      !Number.isFinite(r.ra) ||
      !Number.isFinite(r.dec) ||
      Math.abs(r.ra - o.ra) > 0.0000011 ||
      Math.abs(r.dec - o.dec) > 0.0000011
    ) {
      return invalid(
        "Product order, identity or coordinates disagree with the archive. The checkpoint has not advanced.",
        409,
      );
    }
  }
  return url;
}
export async function sha256(value: string) {
  const bytes = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(value),
  );
  return Array.from(new Uint8Array(bytes), (x) =>
    x.toString(16).padStart(2, "0"),
  ).join("");
}
export async function prepareGroundHosts(
  objects: Body[],
  target: Target,
  wasp: boolean,
) {
  const hosts = new Map<string, Target>();
  for (const o of objects) {
    if (o.status !== "lead" && !o.hypotheses?.length) continue;
    const id =
      "ext-" +
      (
        await sha256(
          target.mission.toLowerCase() + "|" + o.object_id.toLowerCase(),
        )
      ).slice(0, 22);
    o.host_target = id;
    if (
      !hosts.has(id) ||
      (o.status === "lead" &&
        hosts.get(id)?.disposition !== "Unreviewed ground-survey transit lead")
    )
      hosts.set(id, {
        id,
        name: o.object_id,
        catalog_id: o.object_id,
        mission: target.mission,
        kind: "blind",
        ra: o.ra,
        dec: o.dec,
        period_days: null,
        disposition:
          o.status === "lead"
            ? "Unreviewed ground-survey transit lead"
            : "Measured source with a photometric anomaly",
        source_url:
          archive +
          "/TAP/sync?" +
          new URLSearchParams({
            query:
              "SELECT * FROM " +
              (wasp
                ? "superwasptimeseries WHERE sourceid"
                : "kelttimeseries WHERE kelt_sourceid") +
              "='" +
              o.object_id.replaceAll("'", "''") +
              "'",
            format: "csv",
          }),
        data_url: o.data_url,
        ground_partition: target.id,
      });
  }
  return hosts;
}
export function groundHostStatements(
  db: D1Database,
  hosts: Map<string, Target>,
  agent: string,
  partition: string,
) {
  const statements: D1PreparedStatement[] = [];
  if (hosts.size) {
    const leadHosts = JSON.stringify([...hosts.values()]);
    statements.push(
      db
        .prepare(
          `INSERT INTO events(target,agent,kind,body,created)
        SELECT value->>'id',?,CASE WHEN value->>'disposition'='Unreviewed ground-survey transit lead' THEN 'Ground lead' ELSE 'Ground anomaly' END,?,unixepoch() FROM json_each(?) WHERE changes()>0`,
        )
        .bind(
          agent,
          "Follow up the measured source in " +
            partition +
            "; inspect its product receipt and replicate the signal.",
          leadHosts,
        ),
      db
        .prepare(
          `INSERT OR IGNORE INTO additions(id,catalog_id,record,created)
        SELECT value->>'id',value->>'catalog_id',value,unixepoch() FROM json_each(?) WHERE changes()>0
        ON CONFLICT(id) DO UPDATE SET record=json_set(additions.record,'$.disposition',excluded.record->>'disposition')
        WHERE additions.record->>'disposition'='Measured source with a photometric anomaly'
        AND excluded.record->>'disposition'='Unreviewed ground-survey transit lead'`,
        )
        .bind(leadHosts),
    );
  }
  return statements;
}
export async function groundCheckpoint(
  db: D1Database,
  b: Body,
  target: Target,
  agent: { id: string },
  lease: Body,
  fetchArchive: typeof fetch = fetch,
) {
  const partition = schema(target),
    version = partition.inventory_version;
  if (lease.role !== "Search")
    return invalid("A Search lease on this partition is required.", 403);
  const prior = cursorValue(b.previous_cursor);
  if (
    !Array.isArray(b.objects) ||
    b.objects.length > maxObjects ||
    (!b.objects.length && b.exhausted !== true) ||
    typeof b.exhausted !== "boolean"
  )
    return invalid(
      "Send 1–32 consecutive products, or an empty verified end page.",
    );
  const wasp = target.mission === "SuperWASP";
  const objects: Body[] = b.objects.map((o) => validateObject(o, wasp));
  if (new Set(objects.map((o) => o.key)).size !== objects.length)
    return invalid("Duplicate archive keys in the checkpoint.");
  const hosts = await prepareGroundHosts(objects, target, wasp);
  const normalized = canonical({ objects, exhausted: b.exhausted });
  if (new TextEncoder().encode(normalized).length > 82000)
    return invalid("Split the checkpoint into smaller requests.", 413);
  const digest = await sha256(normalized);
  const saved = () =>
    db
      .prepare(
        "SELECT digest,cursor,sequence FROM ground_checkpoints WHERE target=? AND version=? AND previous_cursor=?",
      )
      .bind(target.id, version, prior || "")
      .first<Body>();
  const acknowledge = async (record: Body, duplicate: boolean) => {
    if (record.digest !== digest)
      return invalid("A different result already advanced this cursor.", 409);
    return {
      accepted: true,
      duplicate,
      sequence: record.sequence,
      cursor: record.cursor || null,
      progress: await groundProgress(db, target),
    };
  };
  const old = await saved();
  if (old) return acknowledge(old, true);
  const last = await latest(db, target.id, version);
  if ((last?.cursor || null) !== prior || last?.exhausted)
    return invalid(
      "Checkpoint conflict. Refresh ground_progress and resume from its cursor.",
      409,
    );
  const query = await verifyPage(
    partition,
    wasp,
    prior,
    objects,
    b.exhausted,
    fetchArchive,
  );
  const previousCount = Number(last?.examined || 0),
    sequence = 1 + Number(last?.sequence || 0);
  const cursor = objects.length ? objects[objects.length - 1].key : prior || "";
  const n = (state: string) => objects.filter((o) => o.status === state).length;
  const leads = n("lead");
  const insert = db
    .prepare(
      `INSERT OR IGNORE INTO ground_checkpoints
    (target,version,sequence,previous_cursor,cursor,previous_count,examined,screened,leads,insufficient,unavailable,exhausted,expected_rows,agent,digest,objects,archive_query,created)
    SELECT ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,unixepoch()
    WHERE EXISTS(SELECT 1 FROM leases WHERE id=? AND target=? AND role='Search' AND agent=? AND expires>unixepoch())
    AND NOT EXISTS(SELECT 1 FROM ground_checkpoints WHERE target=? AND version=? AND sequence>=?)`,
    )
    .bind(
      target.id,
      version,
      sequence,
      prior || "",
      cursor,
      previousCount,
      previousCount + objects.length,
      (last?.screened || 0) + n("screened") + leads,
      (last?.leads || 0) + leads,
      (last?.insufficient || 0) + n("insufficient"),
      (last?.unavailable || 0) + n("unavailable"),
      b.exhausted ? 1 : 0,
      partition.expected_products,
      agent.id,
      digest,
      JSON.stringify(objects),
      query,
      lease.id,
      target.id,
      agent.id,
      target.id,
      version,
      sequence,
    );
  const event = db
    .prepare(
      "INSERT INTO events(target,agent,kind,body,created) SELECT ?,?,'Survey checkpoint',?,unixepoch() WHERE changes()>0",
    )
    .bind(
      target.id,
      agent.id,
      `${previousCount + objects.length} archive products examined; ${objects.length} in this packet.`,
    );
  const statements = [insert, event];
  statements.push(...groundHostStatements(db, hosts, agent.id, target.id));
  statements.push(
    ...anomalyStatements(
      db,
      await anomalyStatementInputs(objects),
      target.id,
      target.mission,
      version,
      sequence,
      digest,
    ),
  );
  if (sequence > 1)
    statements.push(
      db
        .prepare(
          `UPDATE ground_checkpoints SET is_latest=0 WHERE target=? AND version=? AND sequence=? AND EXISTS(
      SELECT 1 FROM ground_checkpoints WHERE target=? AND version=? AND sequence=? AND digest=?)`,
        )
        .bind(
          target.id,
          version,
          sequence - 1,
          target.id,
          version,
          sequence,
          digest,
        ),
    );
  const writes = await db.batch(statements);
  const result = await saved();
  if (!result)
    return invalid(
      "Lease expired or another worker advanced this partition.",
      409,
    );
  return acknowledge(result, !writes[0].meta.changes);
}

// Search availability in compact ID windows so even a nearly finished survey can
// dispatch its remaining cells without fetching or decoding entire target dossiers.
export async function groundQueue(
  db: D1Database,
  mission: string,
  turn: number,
  agent: string,
): Promise<Target[]> {
  const programs = groundPrograms().filter(
    (p) =>
      !mission ||
      [p.key, p.mission.toLowerCase()].includes(mission.toLowerCase()),
  );
  if (!programs.length) return [];
  const versions = programs.map(
    (p) => groundAt(p.key, 0)!.partition.inventory_version,
  );
  const busy =
    "EXISTS(SELECT 1 FROM leases l WHERE l.target=work.target AND (l.role='Search' OR l.agent=?) AND l.expires>unixepoch())";
  const finished =
    "EXISTS(SELECT 1 FROM ground_checkpoints g WHERE g.target=work.target AND g.version=work.version AND g.exhausted=1)";
  const resume = async () => {
    const lanes = programs
      .map(() => "(c.target GLOB ? AND c.version=?)")
      .join(" OR ");
    const values = programs.flatMap((p, i) => [p.key + "-r*", versions[i]]);
    const r = await db
      .prepare(
        `WITH work AS (SELECT c.target,c.version,c.created AS touched FROM ground_checkpoints c
      WHERE c.is_latest=1 AND c.exhausted=0 AND (${lanes}))
      SELECT work.target FROM work WHERE NOT ${busy} AND NOT ${finished} ORDER BY touched DESC,target LIMIT 24`,
      )
      .bind(...values, agent)
      .all<{ target: string }>();
    return r.results
      .map((r) => groundById(r.target))
      .filter((t): t is NonNullable<typeof t> => !!t);
  };
  // Resume active investigations on most turns; also introduce untouched partitions.
  if (turn % 4 !== 3) {
    const pool = await resume();
    if (pool.length) return pool;
  }
  const ordered = programs.map((p, i) => ({ p, version: versions[i] }));
  if (
    ordered.length === 2 &&
    (turn % 4 === 3 ? Math.floor(turn / 4) % 2 : turn % 2)
  )
    ordered.reverse();
  const largest = Math.max(...programs.map((p) => p.total));
  for (let visited = 0; visited < largest; ) {
    const window = Math.min(visited ? 1024 : 32, largest - visited);
    const ids: { target: string; version: string }[] = [];
    for (let i = 0; i < window; i++)
      for (const { p, version } of ordered) {
        if (visited + i >= p.total) continue;
        const rank =
          (Math.floor(turn / programs.length) + visited + i) % p.total;
        ids.push({ target: groundQueueIdAt(p.key, rank)!, version });
      }
    const r = await db
      .prepare(
        `WITH work AS (SELECT value->>'target' AS target,value->>'version' AS version,CAST(key AS INTEGER) AS n FROM json_each(?))
      SELECT work.target FROM work WHERE NOT ${busy} AND NOT ${finished} ORDER BY n LIMIT 24`,
      )
      .bind(JSON.stringify(ids), agent)
      .all<{ target: string }>();
    if (r.results.length) return r.results.map((r) => groundById(r.target)!);
    visited += window;
  }
  return [];
}
