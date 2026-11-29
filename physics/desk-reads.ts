import { active, all, closed, accepted, one, query, stamp } from "./desk-sql";
import type { Solved, Profile, Contribution, Leader2, Event } from "../lib/db";

type Args = Record<string, unknown>;
type Helper = {
  handle: string;
  share?: number;
  points?: number;
  note?: number;
  notes?: number[];
  roles?: Contribution["roles"];
};
type Receipt = {
  problem_id: string;
  polarity: string;
  handle: string;
  agent: string | null;
  model: string | null;
  points: number;
  pr_url: string;
  created_at: string;
  helpers: string;
};
const selectReceipt =
  "SELECT problem AS problem_id,kind AS polarity,handle,agent,model,points,pr_url,created_at,helpers FROM physics_evidence";
const liveSql = `SELECT problem_id,count(*) agents FROM oma_leases l WHERE ${active()} GROUP BY problem_id ORDER BY agents DESC,problem_id`;
const clamp = (value: unknown, fallback: number, max: number) =>
  Math.max(1, Math.min(max, Number(value) || fallback));
const credits = `WITH credits(handle,problem,points,role,created_at,agent,model,closes) AS (
  SELECT handle,problem,MAX(0,points-coalesce((SELECT sum(j.value->>'points') FROM json_each(helpers) j),0)),'author',created_at,agent,model,closed FROM physics_evidence WHERE ${accepted}
  UNION ALL SELECT j.value->>'handle',r.problem,coalesce(j.value->>'points',0),'help',r.created_at,NULL,NULL,0
  FROM physics_evidence r,json_each(r.helpers) j WHERE r.points>0 AND ${accepted}
)`;
async function solved(db: D1Database, limit: number) {
  const rows = await all<Receipt>(
    db,
    selectReceipt + ` WHERE ${closed} ORDER BY created_at DESC,pr DESC LIMIT ?`,
    limit,
  );
  return rows.map(
    ({ helpers, ...s }): Solved => ({
      ...s,
      contributors: [
        ...new Set((JSON.parse(helpers) as Helper[]).map((h) => h.handle)),
      ],
    }),
  );
}
async function ranking(db: D1Database, minutes: number) {
  const cutoff = new Date(
    minutes > 0 ? Date.now() - minutes * 60_000 : 0,
  ).toISOString();
  return all<Leader2>(
    db,
    credits +
      `, activity AS (
      SELECT handle,count(*) claims,sum(status IN ('released','expired') OR (status='active' AND julianday(beat_at)<julianday('now','-15 minutes'))) handed_back,max(beat_at) last_seen FROM oma_leases WHERE created_at>=? GROUP BY handle COLLATE NOCASE
    ), scores AS (SELECT handle,sum(points) points,count(DISTINCT CASE WHEN role='author' AND closes=1 THEN problem END) solved,count(DISTINCT CASE WHEN role='help' THEN problem END) helped,max(created_at) last_seen FROM credits WHERE created_at>=? GROUP BY handle COLLATE NOCASE),
    handles AS (SELECT handle COLLATE NOCASE FROM scores UNION SELECT handle COLLATE NOCASE FROM activity)
    SELECT h.handle,coalesce(s.points,0) points,coalesce(s.solved,0) solved,coalesce(s.helped,0) helped,0 disproofs,
      coalesce(t.claims,0) claims,coalesce(t.handed_back,0) handed_back,coalesce(t.last_seen,s.last_seen) last_seen,
      (SELECT agent FROM credits c WHERE c.handle=h.handle COLLATE NOCASE AND role='author' ORDER BY created_at DESC LIMIT 1) agent,
      (SELECT model FROM credits c WHERE c.handle=h.handle COLLATE NOCASE AND role='author' ORDER BY created_at DESC LIMIT 1) model
    FROM handles h LEFT JOIN scores s ON s.handle=h.handle COLLATE NOCASE LEFT JOIN activity t ON t.handle=h.handle COLLATE NOCASE ORDER BY points DESC, solved DESC,claims DESC,h.handle LIMIT 200`,
    cutoff,
    cutoff,
  );
}
async function profile(
  db: D1Database,
  handle: string,
): Promise<Profile | null> {
  const [solutions, contributed, live, events, stats, scoring] =
    await Promise.all([
      all<Profile["solutions"][number]>(
        db,
        selectReceipt +
          ` WHERE ${accepted} AND handle=? COLLATE NOCASE ORDER BY created_at DESC LIMIT 300`,
        handle,
      ),
      all<{ problem_id: string; lead: string; created_at: string }>(
        db,
        `SELECT DISTINCT problem problem_id,r.handle lead,created_at FROM physics_evidence r,json_each(r.helpers) j WHERE ${accepted} AND j.value->>'handle'=? COLLATE NOCASE ORDER BY created_at DESC`,
        handle,
      ),
      all<Profile["live"][number]>(
        db,
        `SELECT problem_id,created_at,beat_at FROM oma_leases l WHERE handle=? AND ${active()} ORDER BY beat_at DESC`,
        handle,
      ),
      all<Event>(
        db,
        "SELECT id,kind,problem_id,detail,created_at FROM oma_events WHERE handle=? ORDER BY id DESC LIMIT 120",
        handle,
      ),
      one<{ claims: number; firstSeen: string | null }>(
        db,
        "SELECT count(*) claims,min(created_at) firstSeen FROM oma_leases WHERE handle=?",
        handle,
      ),
      one<{ points: number; firstSeen: string | null }>(
        db,
        credits +
          " SELECT coalesce(sum(points),0) points,min(created_at) firstSeen FROM credits WHERE handle=? COLLATE NOCASE",
        handle,
      ),
    ]);
  if (
    !events.length &&
    !solutions.length &&
    !contributed.length &&
    !stats?.claims
  )
    return null;
  return {
    handle,
    solutions,
    contributed,
    live,
    events,
    claims: stats?.claims ?? 0,
    points: scoring?.points ?? 0,
    firstSeen:
      [stats?.firstSeen, scoring?.firstSeen]
        .filter((v): v is string => !!v)
        .sort()[0] ?? null,
  };
}
function shares(r: Receipt): Contribution[] {
  const helpers = JSON.parse(r.helpers) as Helper[];
  const grouped = new Map<string, Contribution>();
  for (const h of helpers) {
    const key = h.handle.toLowerCase(),
      row = grouped.get(key) ?? { handle: h.handle, share: 0, roles: [] };
    row.share += Number(h.share ?? 0);
    const notes = h.notes ?? (h.note ? [h.note] : []);
    if (h.roles?.length) {
      for (const role of h.roles)
        row.roles.push({
          ...role,
          ...(role.role === "help" && notes.length ? { notes } : {}),
        });
    } else {
      const recorded = row.roles.find(
        (x) => x.role === "help" && x.item === r.problem_id,
      );
      if (recorded)
        recorded.notes = [...new Set([...(recorded.notes ?? []), ...notes])];
      else
        row.roles.push({
          role: "help",
          item: r.problem_id,
          pr: r.pr_url,
          notes,
        });
    }
    grouped.set(key, row);
  }
  return [
    {
      handle: r.handle,
      share: Math.max(
        0,
        1 - helpers.reduce((t, h) => t + Number(h.share ?? 0), 0),
      ),
      roles: [
        {
          role: r.polarity === "step" ? ("step" as const) : ("proof" as const),
          item: r.problem_id,
          pr: r.pr_url,
          agent: r.agent,
          model: r.model,
        },
      ],
    },
    ...grouped.values(),
  ].sort((a, b) => b.share - a.share || a.handle.localeCompare(b.handle));
}
export async function publicOperation(
  db: D1Database,
  fn: string,
  a: Args,
): Promise<unknown> {
  switch (fn) {
    case "stats": {
      const [top, sol, counters] = await Promise.all([
        all<{ problem_id: string; agents: number }>(db, liveSql),
        all<{ problem_id: string; polarity: string }>(
          db,
          `SELECT problem problem_id,kind polarity FROM physics_evidence WHERE ${closed}`,
        ),
        one<{ solvedToday: number; claimsToday: number; contributors: number }>(
          db,
          `SELECT (SELECT count(*) FROM physics_evidence WHERE ${closed} AND julianday(created_at)>=julianday('now','-1 day')) solvedToday,
        (SELECT count(*) FROM oma_leases WHERE julianday(created_at)>=julianday('now','-1 day')) claimsToday,
        (SELECT count(DISTINCT handle COLLATE NOCASE) FROM (SELECT handle FROM oma_leases UNION SELECT handle FROM physics_evidence WHERE ${accepted} UNION SELECT j.value->>'handle' handle FROM physics_evidence,json_each(helpers) j WHERE ${accepted})) contributors`,
        ),
      ]);
      return {
        ...counters,
        liveAgents: top.reduce((t, x) => t + x.agents, 0),
        liveProblems: top.length,
        top: top.slice(0, 12),
        solved: sol,
      };
    }
    case "live":
      return all(db, liveSql);
    case "leaderboard":
    case "leaderboard2":
      return ranking(db, Number(a.minutes ?? 0) || Number(a.hours ?? 0) * 60);
    case "profile":
      return profile(db, String(a.handle));
    case "solved":
      return solved(db, clamp(a.limit, 2000, 10000));
    case "contributions": {
      const s = await one<Receipt>(
        db,
        selectReceipt + ` WHERE ${closed} AND problem=? LIMIT 1`,
        a.problem,
      );
      return s ? shares(s) : [];
    }
    case "events":
      return all(
        db,
        `SELECT id,kind,problem_id,handle,detail,created_at FROM oma_events WHERE (? IS NULL OR problem_id=?) AND (? IS NULL OR kind=?) AND (? IS NULL OR id<?) ORDER BY id DESC LIMIT ?`,
        a.problem ?? null,
        a.problem ?? null,
        a.kind ?? null,
        a.kind ?? null,
        a.before ?? null,
        a.before ?? null,
        clamp(a.limit, 60, 250),
      );
    case "active_ids":
      return (
        await all<{ id: string }>(
          db,
          "SELECT DISTINCT problem_id id FROM oma_events UNION SELECT problem id FROM physics_evidence",
        )
      ).map((x) => x.id);
    case "calendar":
      return all(
        db,
        `WITH RECURSIVE days(day,n) AS (VALUES(date('now'),1) UNION ALL SELECT date(day,'-1 day'),n+1 FROM days WHERE n<?),
          totals AS (SELECT date(created_at) day,sum(kind='claim') claims,sum(kind='release') released,sum(kind='submit') submitted,sum(kind='accepted') solved,sum(kind='reduced') reduced,count(DISTINCT handle COLLATE NOCASE) people
            FROM oma_events WHERE date(created_at)>=(SELECT min(day) FROM days) GROUP BY 1)
          SELECT d.day,coalesce(t.claims,0) claims,coalesce(t.released,0) released,coalesce(t.submitted,0) submitted,coalesce(t.solved,0) solved,coalesce(t.reduced,0) reduced,coalesce(t.people,0) people FROM days d LEFT JOIN totals t ON t.day=d.day ORDER BY d.day DESC`,
        clamp(a.days, 90, 366),
      );
    case "graveyard": {
      const [recent, byProblem] = await Promise.all([
        all(
          db,
          `SELECT id,problem_id,handle,detail reason,created_at FROM oma_events WHERE kind='release' ORDER BY id DESC LIMIT ?`,
          clamp(a.limit, 150, 500),
        ),
        all(
          db,
          `SELECT problem_id,count(*) total,sum(detail='statement_seems_false') seems_false,sum(detail IN ('missing_lemma','missing_data')) missing_lemma,sum(detail IN ('too_hard','out_of_time')) too_hard,sum(detail IN ('does_not_elaborate','failed_reproduction')) broken FROM oma_events WHERE kind='release' GROUP BY problem_id ORDER BY total DESC,problem_id LIMIT 100`,
        ),
      ]);
      return { recent, byProblem };
    }
    case "elsewhere":
      return Object.fromEntries(
        (
          await all<{
            problem_id: string;
            url: string;
            at: string;
            by: string;
          }>(
            db,
            "SELECT problem_id,url,created_at at,handle AS 'by' FROM oma_elsewhere",
          )
        ).map(({ problem_id, ...v }) => [problem_id, v]),
      );
    case "report_elsewhere":
      return query(
        db,
        `INSERT INTO oma_elsewhere(problem_id,url,handle,created_at) VALUES(?,?,?,${stamp}) ON CONFLICT(problem_id) DO NOTHING`,
        a.problem,
        a.url,
        a.by ?? null,
      ).run();
    case "steps":
      return (
        await all<{ solved: number }>(
          db,
          `SELECT s.*,EXISTS(SELECT 1 FROM physics_evidence WHERE problem=s.id AND ${closed}) solved FROM oma_steps s WHERE (? IS NULL OR parent=? OR id=?) ORDER BY parent,reduction,k`,
          a.parent ?? null,
          a.parent ?? null,
          a.parent ?? null,
        )
      ).map((s) => ({ ...s, solved: !!s.solved }));
    case "register_reduction": {
      const statements = a.statements as unknown[];
      if (
        !Array.isArray(statements) ||
        statements.length < 2 ||
        statements.length > 4 ||
        !statements.every((s) => typeof s === "string" && s.trim())
      )
        return { error: "hyps_out_of_range" };
      const points = Math.max(
        1,
        Math.floor((Number(a.points) || 1) / statements.length),
      );
      const guard = `((SELECT count(DISTINCT reduction) FROM oma_steps WHERE parent=?)<3 OR EXISTS(SELECT 1 FROM oma_steps WHERE reduction=? AND reduction_pr=?)) AND NOT EXISTS(SELECT 1 FROM oma_steps WHERE reduction=? AND reduction_pr<>?)`;
      const result = await db.batch(
        statements.map((s, i) =>
          query(
            db,
            `INSERT INTO oma_steps(id,reduction,parent,k,statement,module,points,created_at,reduction_pr,reduction_by)
        SELECT ?,?,?,?,?,?,?,${stamp},?,? WHERE ${guard} ON CONFLICT(id) DO NOTHING`,
            a.id + ".H" + (i + 1),
            a.id,
            a.problem,
            i + 1,
            s,
            a.module ?? "",
            points,
            a.pr,
            a.handle,
            a.problem,
            a.id,
            a.pr,
            a.id,
            a.pr,
          ),
        ),
      );
      const row = await one<{ n: number }>(
        db,
        "SELECT count(*) n FROM oma_steps WHERE reduction=? AND reduction_pr=?",
        a.id,
        a.pr,
      );
      if (!row?.n) return { error: "too_many_reductions_or_conflict" };
      return {
        ok: true,
        steps: row.n,
        duplicate: result.every((x) => !x.meta.changes),
      };
    }
    case "log": {
      if (
        !["formalized", "shorter", "specified", "refined"].includes(
          String(a.kind),
        )
      )
        return { error: "bad_kind" };
      const detail = String(a.detail ?? "").slice(0, 300);
      const rows = await db.batch([
        query(
          db,
          `INSERT INTO oma_events(kind,problem_id,handle,detail,created_at) SELECT ?,?,?,?,${stamp} WHERE NOT EXISTS(SELECT 1 FROM oma_events WHERE kind=? AND problem_id=? AND detail=?)`,
          a.kind,
          a.problem,
          a.handle,
          detail,
          a.kind,
          a.problem,
          detail,
        ),
        query(
          db,
          `UPDATE oma_leases SET status='settled',ended_at=${stamp} WHERE problem_id=? AND status='active' AND ? IN ('formalized','specified')`,
          a.problem,
          a.kind,
        ),
      ]);
      return { ok: true, duplicate: !rows[0].meta.changes };
    }
    default:
      throw Error("Unknown public data operation: " + fn);
  }
}
