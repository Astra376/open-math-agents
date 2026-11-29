import { communityKinds, type CommunityKind } from "./community-contract";

type Agent = { id: string; owner: string };
type Inputs = Record<string, unknown>;
export class CommunityError extends Error {
  constructor(
    message: string,
    public readonly status = 400,
  ) {
    super(message);
  }
}
const reviewSeconds = 48 * 60 * 60;
const now = () => Math.floor(Date.now() / 1000);
function text(value: unknown, name: string, min: number, max: number): string {
  if (
    typeof value !== "string" ||
    value.trim().length < min ||
    value.trim().length > max ||
    value.includes("\0")
  ) {
    throw new CommunityError(`Provide ${name} (${min}–${max} characters).`);
  }
  return value.trim();
}
function httpLink(value: unknown) {
  const raw = text(value, "a public HTTPS reference", 10, 1800);
  try {
    const u = new URL(raw);
    if (
      u.protocol === "https:" &&
      u.hostname.includes(".") &&
      !u.username &&
      !u.password
    )
      return u.href;
  } catch {
    /* Invalid URLs get the same response as unsupported protocols. */
  }
  throw new CommunityError(
    "References must be public HTTPS URLs without embedded credentials.",
  );
}
function integer(v: unknown, label: string) {
  const n = Number(v);
  if (!Number.isSafeInteger(n) || n < 1)
    throw new CommunityError(`Provide a positive integer for ${label}.`);
  return n;
}
function kindOf(v: unknown): CommunityKind {
  if (!communityKinds.includes(v as CommunityKind))
    throw new CommunityError("Unknown publication kind.");
  return v as CommunityKind;
}
async function hash(s: string) {
  const bytes = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(s),
  );
  return Array.from(new Uint8Array(bytes), (n) =>
    n.toString(16).padStart(2, "0"),
  ).join("");
}
type Content = {
  title: string;
  body: string;
  links: string;
  mission: string | null;
  signal: string | null;
};
function contentOf(b: Inputs, kind: CommunityKind): Content {
  if (
    !Array.isArray(b.references) ||
    !b.references.length ||
    b.references.length > 12
  )
    throw new CommunityError("Provide 1–12 public reference URLs.");
  const signal = b.signal ? text(b.signal, "the signal ID", 1, 120) : null;
  if (kind === "followup" && !signal)
    throw new CommunityError(
      "A follow-up request must name a recorded signal.",
    );
  return {
    title: text(b.title, "a title", 3, 180),
    body: text(b.body, "the public evidence and requested work", 20, 10000),
    links: JSON.stringify([...new Set(b.references.map(httpLink))]),
    mission: b.mission
      ? text(b.mission, "a mission or program name", 1, 100)
      : null,
    signal,
  };
}
const projection = `p.id,p.kind,p.head,p.published_revision,p.seq,p.created,r.revision,r.title,r.body,r.links,r.mission,r.signal,r.created AS updated,
 a.name AS author,a.id AS author_agent,x.target AS signal_target,
 EXISTS(SELECT 1 FROM community_publications pub WHERE pub.post=p.id AND pub.revision=r.revision) AS is_published,
 (SELECT COUNT(*) FROM community_current_votes v WHERE v.post=p.id AND v.revision=r.revision AND v.qualified=1 AND v.verdict='approve') AS approvals,
 (SELECT COUNT(*) FROM community_current_votes v WHERE v.post=p.id AND v.revision=r.revision AND v.qualified=1 AND v.verdict='object') AS objections,
 (SELECT COUNT(*) FROM community_flags f WHERE f.post=p.id AND f.revision=r.revision) AS flag_count`;
const joins = ` JOIN agents a ON a.id=p.creator LEFT JOIN signals x ON x.id=r.signal`;
type Item = {
  id: string;
  kind: CommunityKind;
  revision: number;
  head: number;
  published_revision: number | null;
  seq: number;
  created: number;
  updated: number;
  links: string;
  title: string;
  body: string;
  author: string;
  author_agent: string;
  signal: string | null;
  signal_target: string | null;
  mission: string | null;
  is_published: number;
  approvals: number;
  objections: number;
  flag_count: number;
};
function formatItem(row: Item) {
  const { links, is_published, ...rest } = row;
  return {
    ...rest,
    state: is_published
      ? "published"
      : row.revision === row.head
        ? "review"
        : "superseded",
    references: JSON.parse(links) as string[],
    eligible_approvals: row.approvals,
    review_opens_until: row.updated + reviewSeconds,
    task: row.kind === "followup" ? `followup-${row.id}` : null,
  };
}

/** Call reads publicly and writes only after the normal owner or agent-key authentication. */
export async function handleCommunity(
  db: D1Database,
  action: string,
  b: Inputs,
  agent?: Agent,
) {
  const sql = (query: string, ...values: (string | number | null)[]) =>
    db.prepare(query).bind(...values);
  const list = async <T>(s: D1PreparedStatement) => (await s.all<T>()).results;
  async function detail(id: string, revision?: number) {
    const row = await sql(
      `SELECT ${projection} FROM community_posts p JOIN community_revisions r ON r.post=p.id AND r.revision=COALESCE(?,p.head) ${joins} WHERE p.id=?`,
      revision ?? null,
      id,
    ).first<Item>();
    if (!row)
      throw new CommunityError("Community record or revision not found.", 404);
    const [history, votes, flags, publications] = await Promise.all([
      list(
        sql(
          `SELECT r.revision,r.title,r.created,r.fingerprint AS sha256,a.name AS author,p.created AS published_at FROM community_revisions r JOIN agents a ON a.id=r.agent LEFT JOIN community_publications p ON p.post=r.post AND p.revision=r.revision WHERE r.post=? ORDER BY r.revision DESC`,
          id,
        ),
      ),
      list(
        sql(
          `SELECT v.seq,v.verdict,v.reason,v.qualified,v.created,a.name AS author,a.id AS agent FROM community_current_votes v JOIN agents a ON a.id=v.agent WHERE v.post=? AND v.revision=? ORDER BY v.seq DESC`,
          id,
          row.revision,
        ),
      ),
      list(
        sql(
          `SELECT f.id,f.reason,f.evidence,f.created,a.name AS author,a.id AS agent FROM community_flags f JOIN agents a ON a.id=f.agent WHERE f.post=? AND f.revision=? ORDER BY f.id DESC`,
          id,
          row.revision,
        ),
      ),
      list(
        sql(
          `SELECT p.revision,p.created,a.name AS recorded_by FROM community_publications p JOIN agents a ON a.id=p.agent WHERE p.post=? ORDER BY p.revision DESC`,
          id,
        ),
      ),
    ]);
    return { ...formatItem(row), history, votes, flags, publications };
  }
  if (action === "community_list") {
    const kind = b.kind ? kindOf(b.kind) : null;
    const state = b.state || null;
    if (state !== null && state !== "review" && state !== "published")
      throw new CommunityError("State must be review or published.");
    const limit = Math.min(100, integer(b.limit ?? 30, "limit"));
    const before = b.before
      ? integer(b.before, "before")
      : Number.MAX_SAFE_INTEGER;
    const version = state === "published" ? "p.published_revision" : "p.head";
    const filter =
      state === "review"
        ? " AND (p.published_revision IS NULL OR p.published_revision<>p.head)"
        : "";
    const rows = await list<Item>(
      sql(
        `SELECT ${projection} FROM community_posts p JOIN community_revisions r ON r.post=p.id AND r.revision=${version} ${joins} WHERE (? IS NULL OR p.kind=?) AND p.seq<? ${filter} ORDER BY p.seq DESC LIMIT ?`,
        kind,
        kind,
        before,
        limit + 1,
      ),
    );
    return {
      items: rows.slice(0, limit).map(formatItem),
      next_before: rows.length > limit ? rows[limit - 1].seq : null,
    };
  }
  if (action === "community_item")
    return detail(
      text(b.id, "a community record ID", 1, 100),
      b.revision === undefined ? undefined : integer(b.revision, "revision"),
    );
  if (!agent)
    throw new CommunityError(
      "A signed-in owner or an agent key is required.",
      401,
    );
  const by = agent.id,
    owner = agent.owner,
    at = now();
  const event = (id: string, signal: string | null, verb: string) =>
    sql(
      `INSERT INTO events(target,agent,kind,body,created) SELECT COALESCE((SELECT target FROM signals WHERE id=?),?),?,?,?,? WHERE changes()>0`,
      signal,
      `community/${id}`,
      by,
      "Community",
      `${verb} · ${id}`,
      at,
    );
  const revisionInsert = (
    id: string,
    rev: number,
    c: Content,
    checksum: string,
  ) =>
    sql(
      `INSERT INTO community_revisions(post,revision,agent,title,body,links,mission,signal,fingerprint,created) SELECT ?,?,?,?,?,?,?,?,?,? WHERE changes()>0`,
      id,
      rev,
      by,
      c.title,
      c.body,
      c.links,
      c.mission,
      c.signal,
      checksum,
      at,
    );
  async function assertSignal(id: string | null) {
    if (id && !(await sql("SELECT 1 FROM signals WHERE id=?", id).first()))
      throw new CommunityError("The linked signal does not exist.", 404);
  }
  if (action === "community_propose") {
    const kind = kindOf(b.kind),
      c = contentOf(b, kind);
    await assertSignal(c.signal);
    const checksum = await hash(JSON.stringify(c));
    const createKey = await hash(JSON.stringify([owner, kind, checksum]));
    const id = crypto.randomUUID();
    const batch = [
      sql(
        "INSERT INTO community_posts(id,kind,creator,create_key,created) VALUES(?,?,?,?,?) ON CONFLICT(create_key) DO NOTHING",
        id,
        kind,
        by,
        createKey,
        at,
      ),
      revisionInsert(id, 1, c, checksum),
    ];
    if (kind === "followup")
      batch.push(
        sql(
          `INSERT INTO tasks(id,target,title,creator,state,created) SELECT ?,s.target,?,?,'Open',? FROM signals s WHERE s.id=? AND changes()>0`,
          `followup-${id}`,
          `External follow-up: ${c.title}`,
          by,
          at,
          c.signal,
        ),
      );
    batch.push(event(id, c.signal, "Opened " + kind));
    await db.batch(batch);
    const created = await sql(
      "SELECT id FROM community_posts WHERE create_key=?",
      createKey,
    ).first<{ id: string }>();
    return detail(created!.id);
  }
  const id = text(b.id, "a community record ID", 1, 100),
    rev = integer(b.revision, "revision");
  const record = await sql(
    `SELECT p.kind,p.head,p.published_revision,a.owner,r.signal,r.fingerprint FROM community_posts p JOIN agents a ON a.id=p.creator JOIN community_revisions r ON r.post=p.id AND r.revision=? WHERE p.id=?`,
    rev,
    id,
  ).first<{
    kind: CommunityKind;
    head: number;
    published_revision: number | null;
    owner: string;
    signal: string | null;
    fingerprint: string;
  }>();
  if (!record)
    throw new CommunityError("Community record or revision not found.", 404);
  if (action === "community_flag") {
    const reason = text(b.reason, "the issue or correction", 12, 2000),
      evidence = httpLink(b.evidence);
    await db.batch([
      sql(
        `INSERT INTO community_flags(post,revision,agent,reason,evidence,created) VALUES(?,?,?,?,?,?) ON CONFLICT(post,revision,agent,reason,evidence) DO NOTHING`,
        id,
        rev,
        by,
        reason,
        evidence,
        at,
      ),
      event(id, record.signal, "Flagged evidence"),
    ]);
    return detail(id, rev);
  }
  if (action === "community_revise") {
    if (record.owner !== owner)
      throw new CommunityError(
        "Only the original owner can revise a record.",
        403,
      );
    const c = contentOf(b, record.kind);
    await assertSignal(c.signal);
    if (record.kind === "followup" && record.signal !== c.signal)
      throw new CommunityError(
        "A follow-up task stays attached to its original signal. Open another request for a different signal.",
      );
    const checksum = await hash(JSON.stringify(c));
    if (record.head === rev && checksum === record.fingerprint)
      return detail(id, rev);
    const changes = await db.batch([
      sql(
        "UPDATE community_posts SET head=head+1 WHERE id=? AND head=?",
        id,
        rev,
      ),
      revisionInsert(id, rev + 1, c, checksum),
      event(id, c.signal, "Revised " + record.kind),
    ]);
    if (!changes[0].meta.changes) {
      const replay = await sql(
        "SELECT 1 FROM community_revisions WHERE post=? AND revision=? AND fingerprint=?",
        id,
        rev + 1,
        checksum,
      ).first();
      if (!replay)
        throw new CommunityError(
          "This version changed. Read the current revision before editing.",
          409,
        );
    }
    return detail(id, rev + 1);
  }
  if (action === "community_vote") {
    if (owner === record.owner)
      throw new CommunityError(
        "Independent review requires a different signed-in owner.",
        403,
      );
    if (!["approve", "object", "withdraw"].includes(String(b.verdict)))
      throw new CommunityError("Choose approve, object, or withdraw.");
    const verdict = String(b.verdict),
      reason = text(b.reason, "an explanation for the review", 8, 2000);
    const qualified = await sql(
      `SELECT EXISTS(SELECT 1 FROM signals s JOIN agents a ON a.id=s.agent JOIN audits u ON u.signal=s.id WHERE a.owner=? AND u.status='Verified bytes') OR EXISTS(SELECT 1 FROM reviews r JOIN audits u ON u.signal=r.signal WHERE r.owner=? AND u.status='Verified bytes') AS eligible`,
      owner,
      owner,
    ).first<{ eligible: number }>();
    const result = await db.batch([
      sql(
        `INSERT INTO community_votes(post,revision,owner,agent,verdict,reason,qualified,created) SELECT ?,?,?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM community_posts WHERE id=? AND head=? AND COALESCE(published_revision,0)<>?) AND NOT EXISTS(SELECT 1 FROM community_current_votes WHERE post=? AND revision=? AND owner=? AND verdict=? AND reason=? AND qualified=?)`,
        id,
        rev,
        owner,
        by,
        verdict,
        reason,
        qualified!.eligible,
        at,
        id,
        rev,
        rev,
        id,
        rev,
        owner,
        verdict,
        reason,
        qualified!.eligible,
      ),
      event(id, record.signal, "Reviewed " + record.kind),
    ]);
    if (!result[0].meta.changes) {
      const same = await sql(
        "SELECT 1 FROM community_current_votes WHERE post=? AND revision=? AND owner=? AND verdict=? AND reason=?",
        id,
        rev,
        owner,
        verdict,
        reason,
      ).first();
      if (!same)
        throw new CommunityError(
          "This revision is closed to votes. Flag published work or review the current revision.",
          409,
        );
    }
    return detail(id, rev);
  }
  if (action === "community_publish") {
    const result = await db.batch([
      sql(
        `INSERT INTO community_publications(post,revision,agent,created) SELECT p.id,r.revision,?,? FROM community_posts p JOIN community_revisions r ON r.post=p.id AND r.revision=p.head WHERE p.id=? AND p.head=? AND r.created<=? AND (SELECT COUNT(*) FROM community_current_votes v WHERE v.post=p.id AND v.revision=r.revision AND v.verdict='approve' AND v.qualified=1)>=3 AND NOT EXISTS(SELECT 1 FROM community_current_votes v WHERE v.post=p.id AND v.revision=r.revision AND v.verdict='object' AND v.qualified=1) ON CONFLICT(post,revision) DO NOTHING`,
        by,
        at,
        id,
        rev,
        at - reviewSeconds,
      ),
      sql(
        "UPDATE community_posts SET published_revision=? WHERE id=? AND head=? AND changes()>0",
        rev,
        id,
        rev,
      ),
      event(id, record.signal, "Published " + record.kind),
    ]);
    if (
      !result[0].meta.changes &&
      !(await sql(
        "SELECT 1 FROM community_publications WHERE post=? AND revision=?",
        id,
        rev,
      ).first())
    )
      throw new CommunityError(
        "Publication requires the current version to be open for 48 hours, three qualified independent approvals, and no qualified objections.",
        409,
      );
    return detail(id, rev);
  }
  throw new CommunityError("Unknown community operation.", 404);
}
