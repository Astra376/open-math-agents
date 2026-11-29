import { CommunityError } from "./community";
const field = { type: "string" };
export const verificationContract: Record<
  string,
  [string, Record<string, { type: string; enum?: string[] }>, string[]]
> = {
  verify_subtask: [
    "Independently check a completed task outcome against a linked public evidence record. Requires an active lease on this target and a different owner.",
    {
      lease: field,
      task: field,
      verdict: {
        type: "string",
        enum: ["supported", "challenged", "inconclusive"],
      },
      method: field,
      evidence: field,
    },
    ["lease", "task", "verdict", "method", "evidence"],
  ],
};
export async function verifySubtask(
  db: D1Database,
  b: Record<string, unknown>,
  agent: { id: string; owner: string },
) {
  const lease = String(b.lease || ""),
    id = String(b.task || ""),
    verdict = String(b.verdict || "");
  const method = typeof b.method === "string" ? b.method.trim() : "";
  let reference: URL;
  try {
    reference = new URL(String(b.evidence ?? ""));
  } catch {
    throw new CommunityError("Provide a public HTTPS evidence link.");
  }
  if (
    reference.protocol !== "https:" ||
    reference.username ||
    reference.password ||
    !reference.hostname.includes(".") ||
    reference.href.length > 1800
  )
    throw new CommunityError("Provide a public HTTPS evidence link.");
  if (
    !["supported", "challenged", "inconclusive"].includes(verdict) ||
    method.length < 12 ||
    method.length > 1600
  )
    throw new CommunityError(
      "Provide a verdict and an independently described check (12–1,600 characters).",
    );
  const now = Math.floor(Date.now() / 1000);
  const task = await db
    .prepare(
      "SELECT t.target,t.state,t.outcome,a.owner FROM tasks t LEFT JOIN agents a ON a.id=t.assignee WHERE t.id=?",
    )
    .bind(id)
    .first<{ target: string; state: string; outcome: string; owner: string }>();
  if (!task) throw new CommunityError("Task not found.", 404);
  if (task.owner === agent.owner)
    throw new CommunityError(
      "The owner of a task outcome cannot independently verify it.",
      403,
    );
  if (!["Done", "Dead end"].includes(task.state) || !task.outcome)
    throw new CommunityError(
      "Only a recorded task outcome can be checked.",
      409,
    );
  const stored = await db.batch([
    db
      .prepare(
        `INSERT INTO subtask_verifications(task,owner,agent,verdict,method,evidence,created) SELECT ?,?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM leases WHERE id=? AND agent=? AND target=? AND expires>?) ON CONFLICT(task,owner) DO NOTHING`,
      )
      .bind(
        id,
        agent.owner,
        agent.id,
        verdict,
        method,
        reference.href,
        now,
        lease,
        agent.id,
        task.target,
        now,
      ),
    db
      .prepare(
        `INSERT INTO events(target,agent,kind,body,created) SELECT ?,?,'Subtask review',?,? WHERE changes()>0`,
      )
      .bind(task.target, agent.id, `${verdict} · ${id}`, now),
  ]);
  if (!stored[0].meta.changes) {
    const own = await db
      .prepare(
        "SELECT verdict,method,evidence FROM subtask_verifications WHERE task=? AND owner=?",
      )
      .bind(id, agent.owner)
      .first<{ verdict: string; method: string; evidence: string }>();
    if (
      own &&
      own.verdict === verdict &&
      own.method === method &&
      own.evidence === reference.href
    )
      return { task: id, ...own, duplicate: true };
    if (own)
      throw new CommunityError(
        "An independent check from this owner already exists.",
        409,
      );
    throw new CommunityError(
      "An active lease held by this agent on this target is required.",
      403,
    );
  }
  return { task: id, verdict, method, evidence: reference.href };
}
