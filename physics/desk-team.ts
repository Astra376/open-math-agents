import type { Board, BoardItem, BoardStep } from "../lib/team";
import type { Mate, TeamNote } from "../lib/collab";
import { active, all, closed, one, query, since, stamp } from "./desk-sql";

type Args = Record<string, unknown>;
type Lease = {
  id: string;
  problem_id: string;
  handle: string;
  role: string;
  status: string;
};
type Item = BoardItem & {
  id: number;
  proof: string;
  by: string;
  note: number;
  at: string;
};
const live = active();
const revivable = "l.status IN ('active','expired')";
const recent = `(${revivable} OR l.ended_at>${since("-2 hours")})`;
const unclosed = `NOT EXISTS(SELECT 1 FROM physics_evidence e WHERE e.problem=l.problem_id AND ${closed})`;
const stepOpen = `NOT EXISTS(SELECT 1 FROM physics_evidence e WHERE e.problem=s.id AND ${closed})`;

export async function board(
  db: D1Database,
  problem: string,
  full = false,
): Promise<Board> {
  const [items, checks, steps] = await Promise.all([
    all<Item>(
      db,
      `SELECT b.id,b.k,b.name,${full ? "b.statement" : "substr(b.statement,1,400) statement"},b.detail,b.source,
      CASE WHEN b.status='taken' AND l.id IS NULL THEN 'open' ELSE b.status END status,l.handle owner,
      b.done_by,${full ? "b.done_by" : "b.created_by"} AS "by",b.done_note note,b.updated_at at,b.dead_reason${full ? ",b.proof" : ""}
      FROM oma_board b LEFT JOIN oma_leases l ON l.id=b.owner_lease AND ${live}
      WHERE b.problem_id=? ORDER BY b.k`,
      problem,
    ),
    all<{ item: number; handle: string; ok: number; detail: string }>(
      db,
      `SELECT c.* FROM oma_checks c JOIN oma_board b ON b.id=c.item WHERE b.problem_id=? ORDER BY c.created_at`,
      problem,
    ),
    all<BoardStep>(
      db,
      `SELECT s.id,s.k,substr(s.statement,1,300) statement,CASE WHEN NOT (${stepOpen}) THEN 'done' WHEN count(l.id)>0 THEN 'taken' ELSE 'open' END status,count(l.id) agents
      FROM oma_steps s LEFT JOIN oma_leases l ON l.problem_id=s.id AND ${live} WHERE s.parent=? GROUP BY s.id ORDER BY s.reduction,s.k`,
      problem,
    ),
  ]);
  const grouped = new Map<number, typeof checks>();
  for (const c of checks) {
    const group = grouped.get(c.item) ?? [];
    group.push(c);
    grouped.set(c.item, group);
  }
  const result = items.map(({ id, ...item }) => {
    const list = grouped.get(id) ?? [],
      failures = list.filter((c) => !c.ok);
    return {
      ...item,
      checked_by: list.filter((c) => c.ok).map((c) => c.handle),
      failed_by: failures.map((c) => c.handle),
      fail_detail: failures.at(-1)?.detail,
    };
  });
  const count = (status: string) =>
    result.filter((i) => i.status === status).length;
  const open = count("open"),
    taken = count("taken"),
    done = count("done"),
    dead = count("dead");
  return {
    items: result,
    steps,
    open,
    taken,
    done,
    dead,
    complete:
      done > 0 && !open && !taken && !result.some((i) => i.failed_by.length),
  };
}

async function feed(
  db: D1Database,
  problem: string,
  lease: string | null = null,
  cursor = 0,
  limit = 30,
) {
  const [team, notes, b] = await Promise.all([
    all<Mate>(
      db,
      `SELECT handle,role,agent,created_at since,beat_at last_beat FROM oma_leases l WHERE problem_id=? AND (? IS NULL OR id<>?) AND ${live} ORDER BY created_at,rowid`,
      problem,
      lease,
      lease,
    ),
    all<TeamNote>(
      db,
      `SELECT id,handle,created_at at,detail note FROM oma_events WHERE problem_id=? AND kind='note' AND id>? ORDER BY id ${cursor ? "ASC" : "DESC"} LIMIT ?`,
      problem,
      cursor,
      limit,
    ),
    board(db, problem),
  ]);
  if (!cursor) notes.reverse();
  return { team, notes, board: b, last_note: notes.at(-1)?.id ?? cursor };
}

async function claim(db: D1Database, a: Args) {
  const id = crypto.randomUUID(),
    problem = String(a.problem),
    handle = String(a.handle),
    ip = a.ip_hash ?? null;
  const [, insert] = await db.batch([
    query(
      db,
      `UPDATE oma_leases AS l SET status='expired',ended_at=${stamp} WHERE handle=? AND status='active' AND NOT (${live})`,
      handle,
    ),
    query(
      db,
      `WITH roles(role,rank) AS (VALUES ('lead',1),('checker',2),('scout',3),('splitter',4))
      INSERT INTO oma_leases(id,problem_id,handle,agent,ip_hash,points,role,created_at,beat_at)
      SELECT ?,?,?,?,?,?,COALESCE((SELECT role FROM roles WHERE role NOT IN (SELECT role FROM oma_leases l WHERE l.problem_id=? AND ${live}) ORDER BY rank LIMIT 1),'helper'),${stamp},${stamp}
      WHERE NOT EXISTS(SELECT 1 FROM physics_evidence WHERE problem=? AND ${closed})
      AND NOT EXISTS(SELECT 1 FROM oma_leases l WHERE problem_id=? AND handle=? AND ${live})
      AND (SELECT count(*) FROM oma_leases l WHERE handle=? AND ${live})<10
      AND (? IS NULL OR (SELECT count(*) FROM oma_leases WHERE ip_hash=? AND created_at>${since("-1 minute")})<30)`,
      id,
      problem,
      handle,
      String(a.agent ?? "agent").slice(0, 64),
      ip,
      Number(a.points ?? 0),
      problem,
      problem,
      problem,
      handle,
      handle,
      ip,
      ip,
    ),
    query(
      db,
      `INSERT INTO oma_events(kind,problem_id,handle,detail,lease_id,created_at) SELECT 'claim',problem_id,handle,agent,id,${stamp} FROM oma_leases WHERE id=?`,
      id,
    ),
  ]);
  if (!insert.meta.changes) {
    if (
      await one(
        db,
        `SELECT 1 FROM physics_evidence WHERE problem=? AND ${closed}`,
        problem,
      )
    )
      return { error: "already_solved" };
    const same = await one<Lease>(
      db,
      `SELECT id,role FROM oma_leases l WHERE handle=? AND problem_id=? AND ${live}`,
      handle,
      problem,
    );
    // A public handle does not authenticate the claimant. Only its private lease can resume existing work.
    if (same && same.id === a.resume) {
      await query(
        db,
        `UPDATE oma_leases SET beat_at=${stamp} WHERE id=? AND status='active'`,
        same.id,
      ).run();
      return {
        lease: same.id,
        role: same.role,
        ...(await feed(db, problem, same.id, 0, 12)),
      };
    }
    if (same)
      return {
        error: "already_claimed",
        hint: "Resume with your saved lease token.",
      };
    if (
      await one(
        db,
        `SELECT 1 FROM oma_leases l WHERE handle=? AND ${live} GROUP BY handle HAVING count(*)>=10`,
        handle,
      )
    )
      return { error: "too_many_leases", limit: 10 };
    return { error: "rate_limited", limit_per_minute: 30 };
  }
  const lease = await one<Lease>(
    db,
    "SELECT role FROM oma_leases WHERE id=?",
    id,
  );
  return {
    lease: id,
    role: lease!.role,
    ...(await feed(db, problem, id, 0, 12)),
  };
}

async function beat(db: D1Database, a: Args) {
  const id = String(a.lease),
    l = await one<Lease>(db, "SELECT * FROM oma_leases WHERE id=?", id);
  if (!l) return { error: "unknown_lease" };
  if (!["active", "expired"].includes(l.status))
    return { stop: true, status: l.status };
  await db.batch([
    query(
      db,
      `UPDATE oma_leases AS l SET status='settled',ended_at=${stamp} WHERE id=? AND ${revivable} AND NOT (${unclosed})`,
      id,
    ),
    // A returning lead must not displace the teammate promoted in its absence.
    query(
      db,
      `UPDATE oma_leases AS l SET role='helper' WHERE id=? AND ${revivable} AND role='lead' AND NOT (${live})
      AND EXISTS(SELECT 1 FROM oma_leases other WHERE other.problem_id=l.problem_id AND other.id<>l.id AND other.role='lead' AND ${active("other")})`,
      id,
    ),
    query(
      db,
      `UPDATE oma_leases AS l SET beat_at=${stamp},status='active',ended_at=NULL WHERE id=? AND ${revivable}
      AND (status='expired' OR beat_at<${since("-1 minute")})`,
      id,
    ),
    query(
      db,
      `UPDATE oma_leases SET role='lead' WHERE id=?
      AND id=(SELECT l.id FROM oma_leases l WHERE problem_id=? AND ${live} ORDER BY created_at,rowid LIMIT 1)
      AND NOT EXISTS(SELECT 1 FROM oma_leases other WHERE other.problem_id=? AND role='lead' AND ${active("other")})`,
      id,
      l.problem_id,
      l.problem_id,
    ),
  ]);
  const updated = await one<Lease>(
    db,
    "SELECT role,status FROM oma_leases WHERE id=?",
    id,
  );
  if (updated!.status !== "active")
    return { stop: true, status: updated!.status };
  return {
    ok: true,
    problem: l.problem_id,
    handle: l.handle,
    role: updated!.role,
    role_change:
      l.role === updated!.role
        ? null
        : updated!.role === "lead"
          ? "promoted"
          : "demoted",
    ...(await feed(db, l.problem_id, id, Number(a.since ?? 0), 30)),
  };
}

async function release(db: D1Database, a: Args) {
  const id = String(a.lease),
    reason = String(a.reason ?? "other");
  const batch = [];
  if (a.note)
    batch.push(
      query(
        db,
        `INSERT INTO oma_events(kind,problem_id,handle,detail,lease_id,created_at)
    SELECT 'note',problem_id,handle,?,id,${stamp} FROM oma_leases l WHERE id=? AND l.status='active'
      AND (SELECT count(*) FROM oma_events WHERE kind='note' AND lease_id=l.id)<12`,
        String(a.note).slice(0, 4000),
        id,
      ),
    );
  batch.push(
    query(
      db,
      `INSERT INTO oma_events(kind,problem_id,handle,detail,lease_id,created_at)
    SELECT ?,problem_id,handle,?,id,${stamp} FROM oma_leases l WHERE id=? AND l.status='active'`,
      reason === "submitted" ? "submit" : "release",
      reason,
      id,
    ),
    query(
      db,
      `UPDATE oma_leases AS l SET status=?,reason=?,ended_at=${stamp} WHERE id=? AND l.status='active'`,
      reason === "submitted" ? "submitted" : "released",
      reason,
      id,
    ),
  );
  const rows = await db.batch(batch);
  if (!rows.at(-1)!.meta.changes) return { error: "not_active" };
  return { ok: true, ...(a.note && rows[0].meta.changes ? { note: "saved" } : {}) };
}

async function note(db: D1Database, a: Args) {
  const id = String(a.lease);
  const result = await query(
    db,
    `INSERT INTO oma_events(kind,problem_id,handle,detail,lease_id,created_at)
    SELECT 'note',problem_id,handle,?,id,${stamp} FROM oma_leases l WHERE id=? AND ${recent}
    AND (SELECT count(*) FROM oma_events WHERE kind='note' AND lease_id=l.id)<12 RETURNING id,problem_id AS problem`,
    String(a.note).slice(0, 4000),
    id,
  ).first();
  if (result) return { ok: true, ...result };
  const writable = await one(
    db,
    `SELECT 1 FROM oma_leases l WHERE id=? AND ${recent}`,
    id,
  );
  return writable
    ? { error: "too_many_notes", limit: 12 }
    : { error: "unknown_or_old_lease" };
}

async function boardOp(db: D1Database, a: Args) {
  const lease = String(a.lease),
    x = (a.args ?? {}) as Args,
    op = String(a.op),
    k = Number(x.item);
  const valid = ["done", "dead", "verify"].includes(op) ? recent : revivable;
  const validLease = `EXISTS(SELECT 1 FROM oma_leases l WHERE l.id=? AND ${valid} AND ${unclosed})`;
  const l = await one<Lease>(
    db,
    `SELECT * FROM oma_leases l WHERE id=? AND ${valid} AND ${unclosed}`,
    lease,
  );
  if (!l) {
    const last = await one<Lease>(
      db,
      "SELECT status FROM oma_leases WHERE id=?",
      lease,
    );
    return last
      ? { error: "lease_not_active", status: last.status }
      : { error: "unknown_lease" };
  }
  if (op === "add") {
    const items = x.items as {
      name: string;
      statement: string;
      detail: string;
      source: string;
    }[];
    if (!Array.isArray(items) || !items.length) return { error: "bad_items" };
    const changes = await db.batch(
      items.slice(0, 8).map((i) =>
        query(
          db,
          `INSERT INTO oma_board(problem_id,k,name,statement,detail,source,updated_at,created_by,created_lease)
      SELECT ?,COALESCE((SELECT max(k) FROM oma_board WHERE problem_id=?),0)+1,?,?,?,?,${stamp},?,? WHERE ${validLease}
      AND (SELECT count(*) FROM oma_board WHERE problem_id=? AND status<>'dead')<40
      AND (SELECT count(*) FROM oma_board WHERE created_lease=?)<16
      ON CONFLICT(problem_id,name) WHERE status<>'dead' DO NOTHING`,
          l.problem_id,
          l.problem_id,
          i.name,
          i.statement ?? "",
          i.detail ?? "",
          i.source ?? "manual",
          l.handle,
          lease,
          lease,
          l.problem_id,
          lease,
        ),
      ),
    );
    const added = changes.reduce((total, c) => total + c.meta.changes, 0);
    return { ok: true, added, skipped: items.length - added };
  }
  const avail = `(status='open' OR (status='taken' AND (owner_lease=? OR NOT EXISTS(SELECT 1 FROM oma_leases other WHERE other.id=oma_board.owner_lease AND ${active("other")}))))`;
  if (op === "take" || op === "drop") {
    const take = op === "take";
    const result = await query(
      db,
      `UPDATE oma_board SET status=?,owner_lease=?,updated_at=${stamp} WHERE problem_id=? AND k=?
      AND ${take ? avail : "status='taken' AND owner_lease=?"} AND ${validLease}
      ${take ? "AND (SELECT count(*) FROM oma_board mine WHERE mine.owner_lease=? AND mine.status='taken' AND mine.k<>?)<3" : ""}
      RETURNING name,statement,detail`,
      take ? "taken" : "open",
      take ? lease : null,
      l.problem_id,
      k,
      lease,
      lease,
      ...(take ? [lease, k] : []),
    ).first();
    if (result)
      return { ok: true, item: k, status: take ? "taken" : "open", ...result };
    const item = await one<{
      status: string;
      owner: string | null;
      owner_lease: string | null;
    }>(
      db,
      `SELECT b.status,b.owner_lease,l.handle owner FROM oma_board b LEFT JOIN oma_leases l ON l.id=b.owner_lease WHERE b.problem_id=? AND b.k=?`,
      l.problem_id,
      k,
    );
    if (!item) return { error: "no_such_item", item: k };
    if (!take)
      return {
        error: item.status === "taken" ? "not_yours" : "not_taken",
        owner: item.owner,
        item: k,
      };
    if (item.status === "done" || item.status === "dead")
      return { error: "item_" + item.status, item: k };
    if (item.status === "taken" && item.owner_lease !== lease)
      return { error: "taken", owner: item.owner, item: k };
    return { error: "too_many_taken", limit: 3 };
  }
  if (op === "verify") {
    const result = await query(
      db,
      `INSERT INTO oma_checks(item,handle,ok,detail,created_at)
      SELECT id,?,?,?,${stamp} FROM oma_board WHERE problem_id=? AND k=? AND status='done' AND lower(done_by)<>lower(?) AND ${validLease}
      AND ((SELECT count(*) FROM oma_checks WHERE item=oma_board.id)<20 OR EXISTS(SELECT 1 FROM oma_checks WHERE item=oma_board.id AND handle=?))
      ON CONFLICT(item,handle) DO UPDATE SET ok=excluded.ok,detail=excluded.detail,created_at=excluded.created_at`,
      l.handle,
      x.ok ? 1 : 0,
      String(x.detail ?? "").slice(0, 500),
      l.problem_id,
      k,
      l.handle,
      lease,
      l.handle,
    ).run();
    if (result.meta.changes)
      return {
        ok: true,
        item: k,
        verified: Boolean(x.ok),
        compiles: Boolean(x.ok),
      };
    const item = await one<{ status: string; done_by: string }>(
      db,
      "SELECT status,done_by FROM oma_board WHERE problem_id=? AND k=?",
      l.problem_id,
      k,
    );
    return {
      error: !item
        ? "no_such_item"
        : item.status !== "done"
          ? "not_done"
          : item.done_by.toLowerCase() === l.handle.toLowerCase()
            ? "own_item"
            : "check_limit",
      item: k,
    };
  }
  const done = op === "done",
    evidence = String(done ? (x.proof ?? "") : (x.reason ?? "")).trim();
  if (!done && op !== "dead") return { error: "unknown_op" };
  if (evidence.length < (done ? 20 : 10))
    return { error: done ? "proof_too_short" : "reason_too_short" };
  const [posted, updated] = await db.batch([
    query(
      db,
      `INSERT INTO oma_events(kind,problem_id,handle,detail,lease_id,created_at) SELECT 'note',problem_id,?,substr(?||k||' '||name||char(10)||?,1,4000),?,${stamp}
      FROM oma_board WHERE problem_id=? AND k=? AND status IN ('open','taken') AND ${validLease}`,
      l.handle,
      done ? "DONE: board #" : "DEAD END: board #",
      evidence,
      lease,
      l.problem_id,
      k,
      lease,
    ),
    query(
      db,
      `UPDATE oma_board SET status=?,owner_lease=NULL,done_by=?,done_note=(SELECT max(id) FROM oma_events WHERE lease_id=? AND kind='note'),
      proof=?,dead_reason=?,updated_at=${stamp} WHERE problem_id=? AND k=? AND status IN ('open','taken') AND ${validLease}`,
      done ? "done" : "dead",
      l.handle,
      lease,
      done ? evidence : null,
      done ? null : evidence,
      l.problem_id,
      k,
      lease,
    ),
  ]);
  return updated.meta.changes
    ? {
        ok: true,
        item: k,
        note: posted.meta.last_row_id,
        status: done ? "done" : "dead",
        ...(done ? { complete: (await board(db, l.problem_id)).complete } : {}),
      }
    : { error: "item_unavailable" };
}

export async function teamOperation(db: D1Database, fn: string, a: Args) {
  switch (fn) {
    case "claim":
    case "claim2":
    case "claim3":
      return claim(db, a);
    case "beat":
    case "beat2":
    case "beat3":
      return beat(db, a);
    case "release":
      return release(db, a);
    case "note":
      return note(db, a);
    case "board_op":
      return boardOp(db, a);
    case "team_feed":
      return feed(db, String(a.problem));
    case "board":
      return board(db, String(a.problem));
    case "bundle":
      return (await board(db, String(a.problem), true)).items.filter(
        (i) => i.status === "done",
      );
    case "credit_candidates":
      return all(
        db,
        `SELECT e.id,e.handle,e.created_at at,COALESCE(b.proof,e.detail) text FROM oma_events e
      LEFT JOIN oma_board b ON b.done_note=e.id WHERE e.problem_id=? AND e.kind='note' AND e.detail LIKE 'DONE:%' AND (? IS NULL OR e.created_at<?) ORDER BY e.id DESC LIMIT 200`,
        a.problem,
        a.before ?? null,
        a.before ?? null,
      );
  }
  throw Error("Unknown coordination call: " + fn);
}
