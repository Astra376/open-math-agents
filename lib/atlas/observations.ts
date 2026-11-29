import { canonical } from "./canonical";
import { CommunityError } from "./community";

const classes = [
  "photometry",
  "radial_velocity",
  "spectrum",
  "image",
  "astrometry",
  "microlensing",
  "timing",
  "catalog",
  "other",
] as const;
const states = [
  "found",
  "analyzed",
  "needs_reduction",
  "ambiguous",
  "inaccessible",
] as const;
const queryStates = ["complete", "partial", "failed", "not_queried"] as const;
const textField = { type: "string" },
  intField = { type: "number" };
const objectList = { type: "array", items: { type: "object" } };
export const observationReads = [
  "observation_index",
  "observation_providers",
  "observation_followups",
];
export const observationContract: Record<
  string,
  [
    string,
    Record<
      string,
      {
        type: string;
        description?: string;
        enum?: string[];
        items?: { type: string };
      }
    >,
    string[],
  ]
> = {
  observations_batch: [
    "Attach an immutable packet to the leased target. Up to 80 records plus query reports combined, 80 kB. Each record has provider, origin_id when available, URL, classification, status, identity {basis,value}, and optional provenance_url, instrument, MJD range and time_scale. Analyzed requires sha256 and method. Each provider report has provider, query_url, checked_at, status and optional row_count, detail. Indices start at zero and can be retried unchanged. For a federated inventory, send search_family=world_inventory in every packet and set final_batch=true only on the terminal packet. An empty terminal packet is permitted after dated archive checks.",
    {
      lease: textField,
      target: textField,
      run_id: textField,
      batch_index: intField,
      search_family: { type: "string", enum: ["world_inventory"] },
      final_batch: { type: "boolean" },
      records: objectList,
      providers: objectList,
    },
    ["lease", "run_id", "batch_index"],
  ],
  observation_index: [
    "Public product index. Filter by target, provider, classification or status. Pass id to read one item and its attributed evidence history. Paginate using next_before or next_history_before.",
    {
      target: textField,
      provider: textField,
      classification: { type: "string", enum: [...classes] },
      status: { type: "string", enum: [...states] },
      before: intField,
      limit: intField,
      id: textField,
      history_before: intField,
    },
    [],
  ],
  observation_providers: [
    "Read the latest dated outcome for each observed target, provider and query URL. Pass history=1 for every recorded attempt, including failures. A completed query is limited to its stated scope.",
    {
      target: textField,
      provider: textField,
      status: { type: "string", enum: [...queryStates] },
      history: intField,
      before: intField,
      limit: intField,
    },
    [],
  ],
  observation_followups: [
    "Browse specialist work arising from observation records. Open is the default; state can also be Taken, Done, Dead end or all. Claim the target and use the ordinary subtask API with the returned task ID.",
    {
      target: textField,
      provider: textField,
      classification: textField,
      state: textField,
      before: intField,
      limit: intField,
    },
    [],
  ],
};
type Dict = Record<string, unknown>;
type Agent = { id: string; owner: string };
type Lease = { id: string; target: string };
const bad = (message: string, status = 400): never => {
  throw new CommunityError(message, status);
};
function obj(value: unknown, label: string): Dict {
  if (!value || typeof value !== "object" || Array.isArray(value))
    return bad(`Supply ${label} as an object.`);
  return value as Dict;
}
function string(value: unknown, label: string, limit: number): string {
  if (
    typeof value !== "string" ||
    !value.trim() ||
    value.trim().length > limit ||
    value.includes("\0")
  )
    return bad(`Supply ${label} (1–${limit} characters).`);
  return value.trim();
}
function optional(value: unknown, label: string, limit: number) {
  return value == null || value === "" ? null : string(value, label, limit);
}
function choice<T extends readonly string[]>(
  value: unknown,
  label: string,
  options: T,
): T[number] {
  if (!options.includes(String(value)))
    return bad("Choose " + label + " from " + options.join(", ") + ".");
  return value as T[number];
}
function positiveInt(value: unknown, label: string, min: number, max: number) {
  const n = Number(value);
  if (!Number.isSafeInteger(n) || n < min || n > max)
    return bad(`Invalid ${label}.`);
  return n;
}
function finite(value: unknown, label: string, min: number, max: number) {
  if (value === null || value === undefined) return null;
  if (
    typeof value !== "number" ||
    !Number.isFinite(value) ||
    value < min ||
    value > max
  )
    return bad(`Invalid ${label}.`);
  return value;
}
export function publicObservationUrl(value: unknown, label: string) {
  const s = string(value, label, 4000);
  try {
    const u = new URL(s);
    if (
      ["http:", "https:"].includes(u.protocol) &&
      !/(?:^|\.)(?:localhost|local|internal|test|invalid)\.?$/i.test(
        u.hostname,
      ) &&
      !/^(?:0|10|127)\.|^169\.254\.|^172\.(?:1[6-9]|2\d|3[01])\.|^192\.168\.|^100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.|^(?:22[4-9]|23\d|24\d|25[0-5])\./.test(
        u.hostname,
      ) &&
      u.hostname.includes(".") &&
      !u.username &&
      !u.password
    ) {
      return u.href;
    }
  } catch {}
  return bad(`Supply a public HTTP or HTTPS URL for ${label}.`);
}
function timestamp(value: unknown) {
  const s = string(value, "UTC archive query time", 50);
  const n = Date.parse(s);
  if (
    !/T.+(?:Z|[+-]\d\d:\d\d)$/.test(s) ||
    !Number.isFinite(n) ||
    n > Date.now() + 300000
  )
    return bad(
      "checked_at must identify an actual, dated archive query, with its time zone.",
    );
  return new Date(n).toISOString();
}
async function digest(value: unknown) {
  const bytes = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(canonical(value)),
  );
  return Array.from(new Uint8Array(bytes), (n) =>
    n.toString(16).padStart(2, "0"),
  ).join("");
}
const providerName = (v: unknown) =>
  string(v, "an archive or origin provider", 140).replace(/\s+/g, " ");
function evidenceRecord(raw: unknown) {
  const b = obj(raw, "observation"),
    i = obj(b.identity, "target identity evidence");
  const provider = providerName(b.provider),
    origin_id = optional(b.origin_id, "provider product identifier", 512),
    url = publicObservationUrl(b.url, "observation record or data product");
  const classification = choice(b.classification, "classification", classes),
    status = choice(b.status, "status", states);
  const identity = {
    basis: choice(i.basis, "identity basis", [
      "identifier",
      "position",
      "field",
      "unresolved",
    ] as const),
    value: string(i.value, "identity evidence", 1200),
    separation_arcsec: finite(
      i.separation_arcsec,
      "coordinate separation",
      0,
      648000,
    ),
  };
  const method = optional(b.method, "analysis or reduction method", 1400),
    sha256 =
      b.sha256 == null || b.sha256 === ""
        ? null
        : String(b.sha256).toLowerCase();
  if (sha256 && !/^[a-f0-9]{64}$/.test(sha256))
    bad("A product digest must be a complete SHA-256.");
  if (
    status === "analyzed" &&
    (!sha256 || !method || identity.basis === "unresolved")
  )
    bad(
      "An analyzed record requires a product digest, a method and a stated source association.",
    );
  const start_mjd = finite(b.start_mjd, "start MJD", -1000000, 10000000),
    end_mjd = finite(b.end_mjd, "end MJD", -1000000, 10000000),
    time_scale = optional(b.time_scale, "time standard", 50);
  if (start_mjd !== null && end_mjd !== null && end_mjd < start_mjd)
    bad("End MJD precedes the start.");
  return {
    provider,
    origin_id,
    url,
    classification,
    status,
    identity,
    provenance_url: b.provenance_url
      ? publicObservationUrl(b.provenance_url, "provenance")
      : url,
    method,
    sha256,
    start_mjd,
    end_mjd,
    time_scale,
    instrument: optional(b.instrument, "instrument", 160),
    note: optional(b.note, "evidence note", 3000),
  };
}
function queryRecord(raw: unknown) {
  const q = obj(raw, "provider report");
  const status = choice(q.status, "query status", queryStates);
  const detail = optional(q.detail, "query scope or failure reason", 2400);
  if (["partial", "failed", "not_queried"].includes(status) && !detail)
    bad(
      "An incomplete or failed provider query needs a scope or failure reason.",
    );
  return {
    provider: providerName(q.provider),
    query_url: publicObservationUrl(q.query_url, "archive query"),
    status,
    checked_at: timestamp(q.checked_at),
    row_count:
      q.row_count == null
        ? null
        : positiveInt(q.row_count, "row count", 0, Number.MAX_SAFE_INTEGER),
    detail,
  };
}
const workTypes: Record<string, string> = {
  needs_reduction: "Reduce observation product",
  ambiguous: "Resolve source association",
  inaccessible: "Recover archive product",
};
const emptyDate = () => Math.floor(Date.now() / 1000);

export async function appendObservations(
  db: D1Database,
  b: Dict,
  agent: Agent,
  lease: Lease,
) {
  const run = string(b.run_id, "stable run ID", 140);
  if (!/^[A-Za-z0-9:._-]+$/.test(run)) bad("Invalid run ID.");
  const index = positiveInt(b.batch_index, "batch index", 0, 1000000);
  const world = b.search_family === "world_inventory";
  if (b.search_family != null && !world)
    bad("Unknown observation inventory family.");
  if (b.final_batch != null && typeof b.final_batch !== "boolean")
    bad("final_batch must be a Boolean.");
  const terminal = b.final_batch === true;
  if (terminal && !world)
    bad("Finalizing an inventory requires search_family=world_inventory.");
  const raw = b.records ?? [],
    queries = b.providers ?? [];
  if (
    !Array.isArray(raw) ||
    !Array.isArray(queries) ||
    (!terminal && raw.length + queries.length < 1) ||
    raw.length + queries.length > 80
  )
    return bad(
      "Send between one and 80 observation or provider records per packet.",
    );
  const payload = {
    records: raw.map(evidenceRecord),
    providers: queries.map(queryRecord),
  };
  if (new TextEncoder().encode(canonical(payload)).length > 80000)
    return bad("Split observation packets above 80,000 UTF-8 bytes.", 413);
  const target = lease.target,
    agentId = agent.id,
    now = emptyDate();
  const packetId = await digest([target, agentId, run, index]),
    checksum = await digest(
      world
        ? {
            ...payload,
            search_family: "world_inventory",
            final_batch: terminal,
          }
        : payload,
    ),
    nonce = crypto.randomUUID();
  const records = await Promise.all(
    payload.records.map(async (evidence) => {
      const natural = evidence.origin_id
        ? ["origin", evidence.origin_id]
        : ["url", evidence.url];
      const id =
        "obs-" +
        (await digest([target, evidence.provider.toLowerCase(), ...natural]));
      const report = await digest([id, agentId, evidence]);
      const task = workTypes[evidence.status]
        ? `${id}-${evidence.status}-${report.slice(0, 16)}`
        : null;
      const label =
        evidence.origin_id ||
        evidence.instrument ||
        new URL(evidence.url).pathname;
      return {
        id,
        report,
        evidence,
        provider: evidence.provider,
        classification: evidence.classification,
        status: evidence.status,
        task,
        title: task
          ? `${workTypes[evidence.status]} · ${evidence.provider} · ${label}`.slice(
              0,
              230,
            )
          : null,
      };
    }),
  );
  if (new Set(records.map((r) => r.id)).size !== records.length)
    return bad(
      "The same observation appears twice in this packet; attach subsequent status reports in a later packet.",
    );
  const providerRows = await Promise.all(
    payload.providers.map(async (evidence) => ({
      ...evidence,
      id: await digest([target, agentId, evidence]),
    })),
  );
  const attempted = providerRows.filter((r) => r.status !== "not_queried");
  const partial = providerRows.some((r) => r.status !== "complete");
  const oldest = attempted.length
    ? Math.min(
        now,
        ...attempted.map((r) => Math.floor(Date.parse(r.checked_at) / 1000)),
      )
    : null;
  const received = async () => {
    const known = await db
      .prepare("SELECT sha256 FROM observation_packets WHERE id=?")
      .bind(packetId)
      .first<{ sha256: string }>();
    if (known && known.sha256 !== checksum)
      return bad("A different packet already occupies this batch index.", 409);
    return !!known;
  };
  const response = (duplicate: boolean) => ({
    run_id: run,
    batch_index: index,
    sha256: checksum,
    observation_ids: records.map((r) => r.id),
    provider_reports: providerRows.length,
    duplicate,
    ...(world
      ? { search_family: "world_inventory", final_batch: terminal }
      : {}),
  });
  if (await received()) return response(true);
  const entries = JSON.stringify(records),
    reports = JSON.stringify(providerRows);
  const q = (s: string, ...v: (string | number | null)[]) =>
    db.prepare(s).bind(...v);
  const from = ` FROM json_each(?) j JOIN observation_packets pkt ON pkt.nonce=?`;
  // Guard every derived mutation with the insertion nonce. A concurrent replay can never reapply it.
  const result = await db.batch([
    q(
      `WITH prior AS (SELECT * FROM observation_packets WHERE target=? AND agent=? AND run_id=?)
       INSERT INTO observation_packets(id,nonce,target,agent,run_id,batch_index,sha256,created,search_family,final_batch,provider_count,oldest_query,partial)
       SELECT ?,?,?,?,?,?,?,?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM leases WHERE id=? AND agent=? AND target=? AND expires>unixepoch())
       AND NOT EXISTS(SELECT 1 FROM prior WHERE final_batch=1 OR search_family<>?)
       AND (?=0 OR ((SELECT COUNT(*) FROM prior)=? AND COALESCE((SELECT MAX(batch_index) FROM prior),-1)=?-1
          AND ? + COALESCE((SELECT SUM(provider_count) FROM prior),0)>0)) ON CONFLICT(id) DO NOTHING`,
      target,
      agentId,
      run,
      packetId,
      nonce,
      target,
      agentId,
      run,
      index,
      checksum,
      now,
      world ? "world_inventory" : "",
      Number(terminal),
      attempted.length,
      oldest,
      Number(partial),
      lease.id,
      agentId,
      target,
      world ? "world_inventory" : "",
      Number(terminal),
      index,
      index,
      attempted.length,
    ),
    q(
      `INSERT INTO observation_world_runs(target,agent,run_id,terminal_packet,batch_count,provider_reports,checked_at,partial,expires)
       SELECT p.target,p.agent,p.run_id,terminal.id,COUNT(*),SUM(p.provider_count),MIN(p.oldest_query),MAX(p.partial),
              MIN(p.oldest_query)+CASE WHEN MAX(p.partial)=1 THEN 86400 ELSE 2592000 END
       FROM observation_packets terminal JOIN observation_packets p ON p.target=terminal.target AND p.agent=terminal.agent AND p.run_id=terminal.run_id
       WHERE terminal.nonce=? AND terminal.final_batch=1 GROUP BY p.target,p.agent,p.run_id,terminal.id`,
      nonce,
    ),
    q(
      `INSERT INTO observation_records(id,target,provider,classification,status,preferred,first_seen,last_seen)
     SELECT j.value->>'id',pkt.target,j.value->>'provider',j.value->>'classification',j.value->>'status',j.value->>'report',pkt.created,pkt.created ${from} WHERE NOT EXISTS(SELECT 1 FROM observation_reports h WHERE h.id=j.value->>'report')
     ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen,
      preferred=CASE WHEN observation_records.status IN ('analyzed','needs_reduction','ambiguous') AND excluded.status='found' THEN observation_records.preferred ELSE excluded.preferred END,
      classification=CASE WHEN observation_records.status IN ('analyzed','needs_reduction','ambiguous') AND excluded.status='found' THEN observation_records.classification ELSE excluded.classification END,
      status=CASE WHEN observation_records.status IN ('analyzed','needs_reduction','ambiguous') AND excluded.status='found' THEN observation_records.status ELSE excluded.status END`,
      entries,
      nonce,
    ),
    q(
      `INSERT OR IGNORE INTO observation_reports(id,observation,packet,agent,evidence,created) SELECT j.value->>'report',j.value->>'id',pkt.id,pkt.agent,json_extract(j.value,'$.evidence'),pkt.created ${from}`,
      entries,
      nonce,
    ),
    q(
      `INSERT OR IGNORE INTO observation_queries(id,target,provider,query_url,status,checked_at,row_count,detail,agent,packet,created) SELECT j.value->>'id',pkt.target,j.value->>'provider',j.value->>'query_url',j.value->>'status',j.value->>'checked_at',j.value->>'row_count',j.value->>'detail',pkt.agent,pkt.id,pkt.created ${from}`,
      reports,
      nonce,
    ),
    q(
      `INSERT OR IGNORE INTO tasks(id,target,title,creator,state,created) SELECT j.value->>'task',pkt.target,j.value->>'title',pkt.agent,'Open',pkt.created ${from} JOIN observation_records o ON o.id=j.value->>'id' WHERE j.value->>'task' IS NOT NULL AND o.preferred=j.value->>'report' AND NOT EXISTS (SELECT 1 FROM observation_followup_tasks ongoing JOIN tasks work ON work.id=ongoing.task WHERE ongoing.observation=o.id AND ongoing.reason=o.status AND work.state IN ('Open','Taken'))`,
      entries,
      nonce,
    ),
    q(
      `INSERT OR IGNORE INTO observation_followup_tasks(task,observation,reason) SELECT j.value->>'task',j.value->>'id',j.value->>'status' ${from} JOIN tasks t ON t.id=j.value->>'task'`,
      entries,
      nonce,
    ),
    q(
      `UPDATE tasks SET state='Done',assignee=?,outcome='Resolved by the analyzed observation record in packet '||? WHERE state='Open' AND id IN (SELECT f.task ${from} JOIN observation_followup_tasks f ON f.observation=j.value->>'id' JOIN observation_records o ON o.id=f.observation WHERE j.value->>'status'='analyzed' AND o.preferred=j.value->>'report')`,
      agentId,
      packetId,
      entries,
      nonce,
    ),
    q(
      `INSERT INTO events(target,agent,kind,body,created) SELECT target,agent,'Observation inventory',?,created FROM observation_packets WHERE nonce=?`,
      `${records.length} product records and ${providerRows.length} provider query reports · run ${run}, batch ${index}`,
      nonce,
    ),
  ]);
  if (!result[0].meta.changes) {
    if (await received()) return response(true);
    return bad(
      "The lease must be active, the run family must match, and finalization requires contiguous batches with a dated provider check. Sealed runs cannot be extended.",
      409,
    );
  }
  return response(false);
}

type PublicRow = { seq: number; [key: string]: unknown };
function page<T extends PublicRow>(list: T[], limit: number) {
  return {
    items: list.slice(0, limit),
    next_before: list.length > limit ? list[limit - 1].seq : null,
  };
}
function unpack(row: PublicRow) {
  const { evidence, ...meta } = row;
  return { ...JSON.parse(String(evidence)), ...meta };
}
export async function readObservations(
  db: D1Database,
  action: string,
  b: Dict,
) {
  const limit = positiveInt(b.limit ?? 30, "page size", 1, 100),
    before = positiveInt(
      b.before ?? Number.MAX_SAFE_INTEGER,
      "cursor",
      1,
      Number.MAX_SAFE_INTEGER,
    );
  const target = optional(b.target, "target ID", 200),
    provider = optional(b.provider, "provider", 140);
  const rows = async (query: string, ...values: (string | number | null)[]) =>
    (
      await db
        .prepare(query)
        .bind(...values)
        .all<PublicRow>()
    ).results;
  const clauses: string[] = [],
    bind: (string | number)[] = [];
  function equal(column: string, value: string | null) {
    if (value !== null) {
      clauses.push(`${column}=?`);
      bind.push(value);
    }
  }
  if (action === "observation_providers") {
    equal("q.target", target);
    equal("q.provider", provider);
    equal(
      "q.status",
      b.status ? choice(b.status, "query status", queryStates) : null,
    );
    if (String(b.history ?? "0") !== "1")
      clauses.push(
        `NOT EXISTS(SELECT 1 FROM observation_queries later WHERE later.target=q.target AND later.provider=q.provider AND later.query_url=q.query_url AND (later.checked_at>q.checked_at OR (later.checked_at=q.checked_at AND later.seq>q.seq)))`,
      );
    const where = ["q.seq<?", ...clauses].join(" AND ");
    const list = await rows(
      `SELECT q.seq,q.id,q.target,q.provider,q.query_url,q.status,q.checked_at,q.row_count,q.detail,q.created,q.agent,a.name AS agent_name,p.run_id,p.batch_index FROM observation_queries q JOIN agents a ON a.id=q.agent JOIN observation_packets p ON p.id=q.packet WHERE ${where} ORDER BY q.seq DESC LIMIT ?`,
      before,
      ...bind,
      limit + 1,
    );
    return {
      ...page(list, limit),
      scope:
        "Recorded checks of the specified archive queries. A complete query is limited to its documented scope.",
    };
  }
  equal("o.target", target);
  equal("o.provider", provider);
  equal(
    "o.classification",
    b.classification
      ? choice(b.classification, "classification", classes)
      : null,
  );
  if (action === "observation_followups") {
    const state = b.state ?? "Open";
    if (state !== "all")
      equal(
        "t.state",
        choice(state, "task state", [
          "Open",
          "Taken",
          "Done",
          "Dead end",
        ] as const),
      );
    const list = await rows(
      `SELECT t.rowid AS seq,t.id AS task,t.target,t.title,t.state,t.creator,t.assignee,t.outcome,t.created,f.observation AS observation_id,f.reason,o.classification,o.status AS observation_status,o.provider,json_extract(h.evidence,'$.url') AS url,json_extract(h.evidence,'$.origin_id') AS origin_id,json_extract(h.evidence,'$.identity') AS identity FROM tasks t JOIN observation_followup_tasks f ON f.task=t.id JOIN observation_records o ON o.id=f.observation JOIN observation_reports h ON h.id=o.preferred WHERE ${["t.rowid<?", ...clauses].join(" AND ")} ORDER BY t.rowid DESC LIMIT ?`,
      before,
      ...bind,
      limit + 1,
    );
    const result = page(list, limit);
    return {
      ...result,
      items: result.items.map((r) => ({
        ...r,
        identity: JSON.parse(String(r.identity)),
      })),
    };
  }
  if (action === "observation_index") {
    equal(
      "o.status",
      b.status ? choice(b.status, "observation status", states) : null,
    );
    const id = optional(b.id, "observation ID", 100);
    equal("o.id", id);
    const list = await rows(
      `SELECT o.seq,o.id,o.target,o.first_seen,o.last_seen,h.agent,a.name AS agent_name,h.created AS reported_at,h.evidence FROM observation_records o JOIN observation_reports h ON h.id=o.preferred JOIN agents a ON a.id=h.agent WHERE ${["o.seq<?", ...clauses].join(" AND ")} ORDER BY o.seq DESC LIMIT ?`,
      before,
      ...bind,
      limit + 1,
    );
    const result = page(list, limit);
    const base = { ...result, items: result.items.map(unpack) };
    if (!id) return base;
    if (!list.length) return bad("Observation record not found.", 404);
    const cursor = positiveInt(
      b.history_before ?? Number.MAX_SAFE_INTEGER,
      "history cursor",
      1,
      Number.MAX_SAFE_INTEGER,
    );
    const history = page(
      await rows(
        `SELECT h.seq,h.id AS report_id,h.agent,a.name AS agent_name,h.evidence,h.created AS reported_at,p.run_id,p.batch_index FROM observation_reports h JOIN agents a ON a.id=h.agent JOIN observation_packets p ON p.id=h.packet WHERE h.observation=? AND h.seq<? ORDER BY h.seq DESC LIMIT ?`,
        id,
        cursor,
        limit + 1,
      ),
      limit,
    );
    return {
      ...base,
      history: history.items.map(unpack),
      next_history_before: history.next_before,
    };
  }
  return bad("Unknown observation operation.", 404);
}
