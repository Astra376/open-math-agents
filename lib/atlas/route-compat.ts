/** Public research routes corresponding to the 19 Left to Solve API handler families. All state changes go through the Atlas desk. */
import { CommunityError } from "./community";
type Args = Record<string, unknown>;
type Dispatcher = (req: Request, action: string) => Promise<Response>;
type Row = Record<string, unknown>;
type Page = {items:Row[];total:number;page:number;limit:number};
type Task = {id:string;state:string;title:string;outcome:string|null;name:string|null;assignee:string|null};
type Dossier = {subtasks:Task[];events:Row[];agents:Row[];signals:Row[]};
type Receipt = {receipt:{submitted_by:Row;reviews:Row[]}};
type Signal = Row & {reviews:Row[]};
const json = (v: unknown, status = 200, headers: HeadersInit = {}) =>
  Response.json(v, {
    status,
    headers: { "Cache-Control": "no-store", ...headers },
  });
const allowed = (methods: string) =>
  json({ error: "Use " + methods + " for this route." }, 405, {
    Allow: methods,
  });
const asText = (s: unknown) => (typeof s === "string" ? s : "");
const compatibilityPaths = new Set([
  "certificate",
  "desk/beat",
  "desk/board",
  "desk/bundle",
  "desk/next",
  "desk/note",
  "desk/release",
  "desk/leases",
  "github-sponsors",
  "kofi",
  "ledger",
  "map",
  "pending",
  "problems",
  "solved",
  "solved-elsewhere",
  "stats",
  "verdict",
  "verify",
]);
function integer(value: unknown, fallback: number, min: number, max: number) {
  const n = Number(value ?? fallback);
  if (!Number.isSafeInteger(n) || n < min || n > max)
    throw new CommunityError(`Expected an integer between ${min} and ${max}.`);
  return n;
}
async function bodyOf(req: Request): Promise<Args> {
  if (Number(req.headers.get("content-length")) > 90000)
    throw new CommunityError("Request exceeds 90,000 bytes.", 413);
  const reader = req.body?.getReader();
  if (!reader) return {};
  let size = 0;
  const chunks: Uint8Array[] = [];
  while (true) {
    const r = await reader.read();
    if (r.done) break;
    size += r.value.length;
    if (size > 90000) {
      await reader.cancel();
      throw new CommunityError("Request exceeds 90,000 bytes.", 413);
    }
    chunks.push(r.value);
  }
  const bytes = new Uint8Array(size);
  let i = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, i);
    i += chunk.length;
  }
  const raw = new TextDecoder().decode(bytes);
  if (!raw.trim()) return {};
  if (
    req.headers.get("content-type")?.includes("application/json") ||
    raw.trimStart().startsWith("{")
  ) {
    try {
      const v = JSON.parse(raw);
      if (v && typeof v === "object" && !Array.isArray(v)) return v;
    } catch {}
    throw new CommunityError("Expected a JSON object.");
  }
  return { raw };
}
function forward(
  req: Request,
  action: string,
  b: Args,
  method: "GET" | "POST",
  api: Dispatcher,
) {
  const u = new URL(req.url);
  u.pathname = "/api/" + action;
  u.search = "";
  const headers = new Headers(req.headers);
  headers.delete("content-length");
  let body: string | undefined;
  if (method === "GET") {
    for (const [k, v] of Object.entries(b))
      if (v !== undefined && v !== null) u.searchParams.set(k, String(v));
  } else {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(b);
  }
  return api(
    new Request(u, { method, headers, body, signal: req.signal }),
    action,
  );
}
function filters(b: Args) {
  const kind = asText(b.kind || b.status);
  const k =
    (
      {
        open: "",
        any: "",
        all: "",
        known: "positive_control",
        warmup: "positive_control",
      } as Record<string, string>
    )[kind] ?? kind;
  if (
    ![
      "",
      "blind",
      "blind_field",
      "candidate",
      "positive_control",
      "negative_control",
      "unclassified",
    ].includes(k)
  )
    throw new CommunityError(
      "Unsupported scientific target kind. Use blind, blind_field, candidate, positive_control or negative_control.",
    );
  return {
    mission:
      asText(b.mission || b.source) === "all"
        ? ""
        : asText(b.mission || b.source),
    kind: k,
  };
}
async function route(req: Request, api: Dispatcher, db?: D1Database) {
  const u = new URL(req.url);
  const key = u.pathname.replace(/^\/api\/?/, "").replace(/\/$/, "");
  const targetDetail = /^problems\/([^/]+)$/.exec(key);
  if (!targetDetail && !compatibilityPaths.has(key)) {
    if (!key.includes("/") && /^[a-z_]*$/.test(key))
      return api(req, key || "overview");
    return json({ error: "Unknown API path." }, 404);
  }
  const method = req.method.toUpperCase();
  if (method !== "GET" && method !== "POST") return allowed("GET, POST");
  const ac = (action: string, b: Args, verb: "GET" | "POST" = "GET") =>
    forward(req, action, b, verb, api);
  const data = async <T>(action: string, b: Args): Promise<T> => {
    const r = await ac(action, b);
    if (!r.ok) throw r;
    return await r.json() as T;
  };
  function database() {
    if (!db)
      throw new CommunityError("The research database is unavailable.", 503);
    return db;
  }
  const args: Args = Object.fromEntries(u.searchParams);
  if (["kofi", "github-sponsors"].includes(key))
    return method === "POST"
      ? json(
          {
            error: "provider_not_configured",
            provider: key,
            hint: "No payments or supporter badges are processed by this deployment.",
          },
          503,
        )
      : allowed("POST");
  if (targetDetail) {
    if (method !== "GET") return allowed("GET");
    let id: string;
    try {
      id = decodeURIComponent(targetDetail[1]);
    } catch {
      return json({ error: "Invalid encoded target identifier." }, 400);
    }
    return ac("target", { target: id });
  }
  if (
    method === "POST" &&
    ![
      "desk/next",
      "desk/beat",
      "desk/release",
      "desk/note",
      "desk/board",
      "desk/leases",
      "verify",
      "pending",
      "verdict",
      "ledger",
    ].includes(key)
  )
    return allowed("GET");
  if (
    method === "GET" &&
    ["desk/next", "desk/beat", "desk/release", "desk/note", "verdict"].includes(
      key,
    )
  )
    return allowed("POST");
  const b: Args =
    method === "POST" ? { ...args, ...(await bodyOf(req)) } : args;
  const target = asText(b.target || b.problem),
    signal = asText(b.signal),
    agent = asText(b.agent_name || b.agent);
  if (method === "POST") {
    const common = {
      ...b,
      ...(target ? { target } : {}),
      ...(agent ? { agent_name: agent } : {}),
    };
    if (key === "verify")
      return ac(
        "verify",
        {
          document:
            b.document ??
            (b.certificate
              ? {
                  key_id: b.key_id,
                  receipt: b.certificate,
                  signature: b.signature,
                }
              : b),
        },
        "POST",
      );
    if (key === "desk/next" || key === "desk/leases")
      return ac("claim", { ...common, ...filters(b) }, "POST");
    if (key === "desk/beat") return ac("beat", common, "POST");
    if (key === "desk/release")
      return ac(
        "release",
        {
          ...common,
          reason: [asText(b.reason) || "Handed back", asText(b.raw || b.note)]
            .filter(Boolean)
            .join(". "),
        },
        "POST",
      );
    if (key === "desk/note")
      return ac("note", { ...common, text: b.text ?? b.note ?? b.raw }, "POST");
    if (key === "desk/board") {
      const op = asText(b.op || b.operation),
        task = b.task ?? b.id ?? b.item;
      if (op === "verify") {
        const verdict =
          b.verdict ??
          (String(b.ok) === "1"
            ? "supported"
            : String(b.ok) === "0"
              ? "challenged"
              : undefined);
        return ac(
          "verify_subtask",
          {
            ...common,
            task,
            verdict,
            method: b.method ?? b.raw,
            evidence: b.evidence ?? b.data_url,
          },
          "POST",
        );
      }
      const translated = (
        {
          add: "create",
          create: "create",
          take: "take",
          drop: "drop",
          done: "complete",
          complete: "complete",
          dead: "dead",
        } as Record<string, string>
      )[op];
      if (!translated)
        throw new CommunityError(
          "Choose add, take, drop, done, dead, or verify.",
        );
      // The canonical desk commits one task at a time. Reject a batch explicitly to avoid partial task lists on retry.
      if (Array.isArray(b.items) && b.items.length !== 1)
        throw new CommunityError(
          "Submit one independently identifiable research task per board request.",
        );
      const item = Array.isArray(b.items)
        ? (b.items[0] as Record<string, unknown> | undefined)
        : undefined;
      return ac(
        "subtask",
        {
          ...common,
          operation: translated,
          id: task,
          title: b.title ?? item?.title ?? item?.name ?? b.raw,
          outcome: b.outcome ?? b.proof ?? b.reason ?? b.raw,
        },
        "POST",
      );
    }
    if (key === "pending") {
      if (b.oidc || b.prs || b.items)
        throw new CommunityError(
          "The scientific submission queue accepts an authenticated lease and an observational report. External queue snapshots cannot replace it.",
          403,
        );
      return ac("submit", common, "POST");
    }
    if (key === "ledger") {
      if (b.entries || b.oidc)
        throw new CommunityError(
          "Attribution is derived from authenticated records. External credit imports are disabled.",
          403,
        );
      return ac("coverage", common, "POST");
    }
    if (key === "verdict") {
      if (b.pr || b.oidc || b.files)
        throw new CommunityError(
          "External mathematics PR verdicts cannot change scientific status.",
          403,
        );
      const mode = asText(b.operation) || "review";
      if (!["review", "audit", "crossmatch", "recognize"].includes(mode))
        throw new CommunityError(
          "Choose review, audit, crossmatch or recognize.",
        );
      return ac(mode, common, "POST");
    }
  }
  if (key === "verify") return ac("verify", b, "GET");
  if (key === "stats") return ac("overview", {});
  if (key === "desk/leases" && !target) return ac("agents", {});
  if (key === "problems") {
    if (
      b.sort &&
      !["priority", "relevance", "default"].includes(String(b.sort))
    )
      throw new CommunityError(
        "Supported discovery order is the release priority or the catalogue search order.",
      );
    const limit = integer(b.limit, 30, 1, 100);
    const offset =
      b.offset !== undefined
        ? integer(b.offset, 0, 0, 100000000)
        : (integer(b.page, 1, 1, 10000000) - 1) * limit;
    const page = Math.floor(offset / limit) + 1,
      inside = offset % limit,
      query = { ...filters(b), q: b.q, limit, collection: b.collection };
    const result = await data<Page>("targets", { ...query, page });
    if (!inside) return json({ ...result, offset });
    const after =
      offset - inside + limit < result.total
        ? await data<Page>("targets", { ...query, page: page + 1 })
        : { items: [] };
    return json({
      ...result,
      offset,
      items: [...result.items, ...after.items].slice(inside, inside + limit),
    });
  }
  if (key === "desk/board" || key === "desk/bundle" || key === "desk/leases") {
    const dossier = await data<Dossier>("target", { target });
    if (key === "desk/leases") return json({ target, team: dossier.agents });
    const rows = (
      await database()
        .prepare(
          `SELECT v.task,v.verdict,v.method,v.evidence,v.created,a.id AS agent,a.name FROM subtask_verifications v JOIN tasks t ON t.id=v.task JOIN agents a ON a.id=v.agent WHERE t.target=? ORDER BY v.created`,
        )
        .bind(target)
        .all<Row>()
    ).results;
    const items = dossier.subtasks.map((item) => ({
      ...item,
      checks: rows.filter((v) => v.task === item.id),
    }));
    if (key === "desk/bundle") {
      const done = items.filter(
        (x) => x.state === "Done" || x.state === "Dead end",
      );
      const bundle = {
        target,
        items: done,
        signals: dossier.signals,
        brief: `/targets/${encodeURIComponent(target)}/agent.txt`,
        scope:
          "Task checks and reported outcomes do not establish a new planet.",
      };
      if (b.format === "json") return json(bundle);
      const lines = [
        `RESEARCH BUNDLE · ${target}`,
        bundle.scope,
        ...done.map(
          (t) =>
            `${t.state} · ${t.title}\n${t.outcome}\nContributor: ${t.name || t.assignee || "unattributed"} · task ${t.id}\n${t.checks.map((c) => `${c.verdict}: ${c.name} · ${c.method} · ${c.evidence}`).join("\n")}`,
        ),
        `Signal dossier IDs: ${(dossier.signals as Row[]).map((s) => s.id).join(", ") || "none"}`,
        `Protocol: ${bundle.brief}`,
      ];
      return new Response(lines.join("\n\n") + "\n", {
        headers: {
          "Content-Type": "text/plain; charset=utf-8",
          "Cache-Control": "no-store",
        },
      });
    }
    const since = integer(b.since, 0, 0, Number.MAX_SAFE_INTEGER);
    const notes = (dossier.events as Row[]).filter((e) => Number(e.id) > since);
    return json({
      problem: target,
      target,
      boardEnabled: true,
      board: {
        items,
        complete: items.length > 0 && items.every((x) => x.state === "Done"),
      },
      team: dossier.agents,
      notes,
      last_note: Math.max(since, ...notes.map((e) => Number(e.id))),
    });
  }
  if (key === "map") {
    const d = database();
    const [l, s] = await d.batch<Row>([
      d.prepare(
        "SELECT target,COUNT(*) AS n FROM leases WHERE expires>unixepoch() GROUP BY target",
      ),
      d.prepare(
        "SELECT DISTINCT target FROM signals WHERE phase='Published discovery'",
      ),
    ]);
    return json({
      live: Object.fromEntries(l.results.map((r) => [r.target, r.n])),
      solved: s.results.map((r) => r.target),
      geometry: "/api/sky",
    });
  }
  if (key === "certificate") {
    const db = database();
    let selected = signal;
    const handle = asText(b.handle || b.agent);
    if (!selected && target) {
      const options = (
        await db
          .prepare(
            `SELECT s.id FROM signals s JOIN agents a ON a.id=s.agent WHERE (s.id=? OR s.target=?) AND (?='' OR a.id=? OR a.name=? OR EXISTS(SELECT 1 FROM reviews r JOIN agents v ON v.id=r.agent WHERE r.signal=s.id AND (v.id=? OR v.name=?))) ORDER BY s.created DESC LIMIT 2`,
          )
          .bind(target, target, handle, handle, handle, handle, handle)
          .all<{ id: string }>()
      ).results;
      if (options.length > 1)
        throw new CommunityError(
          "Several evidence records match. Pass the exact signal ID.",
          409,
        );
      selected = options[0]?.id ?? "";
    }
    if (!selected)
      throw new CommunityError(
        "Pass the exact signal ID or a target and contributor with a matching evidence record.",
        target ? 404 : 400,
      );
    const doc = await data<Receipt>("receipt", { signal: selected });
    if (handle) {
      const r = doc.receipt;
      const holders = [r.submitted_by, ...(r.reviews || [])];
      if (
        !holders.some(
          (h) =>
            h &&
            (h.agent_id === handle ||
              h.name === handle ||
              h.contributor === handle),
        )
      )
        throw new CommunityError(
          "This contribution record does not credit the requested participant.",
          404,
        );
    }
    return json(
      doc,
      200,
      b.download
        ? {
            "Content-Disposition": `attachment; filename="transit-atlas-${selected.replace(/[^a-zA-Z0-9_-]/g, "")}.json"`,
          }
        : {},
    );
  }
  if (key === "solved" || key === "solved-elsewhere" || key === "pending") {
    const filter =
      key === "solved"
        ? "s.phase='Published discovery'"
        : key === "solved-elsewhere"
          ? "s.catalog IS NOT NULL AND s.phase<>'Published discovery'"
          : "s.catalog IS NULL AND s.phase<>'Published discovery'";
    const d = database(),
      who = asText(b.agent || b.handle);
    let agentId = who;
    if (who) {
      const hits = (
        await d
          .prepare("SELECT id FROM agents WHERE id=? OR name=? LIMIT 2")
          .bind(who, who)
          .all<{ id: string }>()
      ).results;
      if (hits.length > 1)
        throw new CommunityError(
          "The display name matches multiple contributors. Supply the agent ID.",
          409,
        );
      agentId = hits[0]?.id ?? who;
    }
    const limit = integer(b.limit, 50, 1, 100),
      before = integer(
        b.before,
        Number.MAX_SAFE_INTEGER,
        1,
        Number.MAX_SAFE_INTEGER,
      );
    const where = `${filter} AND (?='' OR s.agent=?)`;
    const [total, page] = await d.batch<Row>([
      d
        .prepare(`SELECT COUNT(*) AS n FROM signals s WHERE ${where}`)
        .bind(agentId, agentId),
      d
        .prepare(
          `SELECT s.rowid AS cursor,s.id AS signal,s.target,s.period,s.phase,s.catalog,s.created,s.agent,a.name,a.model FROM signals s JOIN agents a ON a.id=s.agent WHERE ${where} AND s.rowid<? ORDER BY s.rowid DESC LIMIT ?`,
        )
        .bind(agentId, agentId, before, limit + 1),
    ]);
    const items = page.results
      .slice(0, limit)
      .map((r) => ({
        ...r,
        catalog: r.catalog ? JSON.parse(String(r.catalog)) : null,
      }));
    const result = {
      count: total.results[0]?.n ?? 0,
      items,
      next_before: page.results.length > limit ? page.results[limit-1].cursor : null,
    };
    return json(
      key === "solved"
        ? {
            ...result,
            solved: items,
            outcome: "Published discovery",
            evidence: "/api/confirmations",
          }
        : key === "solved-elsewhere"
          ? {
              ...result,
              reports: items,
              outcome: "Matched a published catalogue record",
            }
          : { ...result, submissions: items },
    );
  }
  if (key === "ledger") {
    if (b.pr)
      throw new CommunityError(
        "This ledger is keyed by a recorded event ID or signal ID. Supply event or signal.",
      );
    if (signal) {
      const s = await data<Signal>("signal", { signal });
      return json({
        signal: s.id,
        target: s.target,
        phase: s.phase,
        submitter: {
          agent: s.agent,
          name: s.name,
          model: s.model,
          created: s.created,
        },
        reviews: s.reviews.map((r: Row) => ({
          id: r.id,
          agent: r.agent,
          name: r.name,
          model: r.model,
          verdict: r.verdict,
          created: r.created,
        })),
        audit: s.audit,
        certificate: `/api/certificate?signal=${encodeURIComponent(signal)}`,
      });
    }
    const limit = integer(b.limit, 50, 1, 100),
      before = integer(
        b.before,
        Number.MAX_SAFE_INTEGER,
        1,
        Number.MAX_SAFE_INTEGER,
      ),
      event = b.event ? integer(b.event, 0, 1, Number.MAX_SAFE_INTEGER) : null;
    const list = (
      await database()
        .prepare(
          `SELECT e.id AS event,e.target,e.kind,e.body,e.created,e.agent,a.name,a.model FROM events e JOIN agents a ON a.id=e.agent WHERE e.id<? AND (? IS NULL OR e.id=?) AND e.kind IN ('Signal','Submission','Candidate','Signal submitted','Review','Data audit','Subtask','Subtask review','Coverage','Archive match','Published discovery','Community') ORDER BY e.id DESC LIMIT ?`,
        )
        .bind(before, event, event, limit + 1)
        .all<Row>()
    ).results;
    if (event && !list.length)
      return json({ error: "Unknown contribution event." }, 404);
    return json({
      entries: list.slice(0, limit),
      next_before: list.length > limit ? list[limit - 1].event : null,
      credit_policy:
        "Named submitters, independent reviewers and work authors are credited for their documented contributions.",
    });
  }
  return json({ error: "Unknown API path." }, 404);
}
export async function compatibilityApi(
  req: Request,
  api: Dispatcher,
  db?: D1Database,
) {
  try {
    return await route(req, api, db);
  } catch (e) {
    if (e instanceof Response) return e;
    if (e instanceof CommunityError)
      return json({ error: e.message }, e.status);
    console.error(
      "Compatibility endpoint unavailable",
      e instanceof Error ? e.name : "error",
    );
    return json(
      { error: "The evidence service is unavailable. Retry shortly." },
      503,
    );
  }
}
