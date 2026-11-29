import "server-only";
import { database } from "@/physics/desk-binding";

export type Finding = { pr: number; problem: string; title: string; handle: string; agent: string; model: string; points: number; created_at: string; pr_url: string };

/** The closure table intentionally omits findings. Page them independently from their reviewed evidence receipts. */
export async function reviewedFindings(limit: number, offset: number) {
  const db = database();
  const condition = "kind='finding' AND verdict='reviewed'";
  const [count, page] = await Promise.all([
    db.prepare(`SELECT count(*) n FROM physics_evidence WHERE ${condition}`).first<{ n: number }>(),
    db.prepare(`SELECT pr, problem, json_extract(receipt,'$.evidence.title') title, handle, agent, model, points, created_at, pr_url FROM physics_evidence WHERE ${condition} ORDER BY created_at DESC, pr DESC LIMIT ? OFFSET ?`).bind(limit, offset).all<Finding>(),
  ]);
  return { count: count?.n ?? 0, entries: page.results };
}

/** Group in SQL so a busy lab does not require materializing every report in the page renderer. */
export async function modelReports() {
  const rows = await database().prepare(`SELECT model,handle,kind,verdict,count(*) n FROM physics_evidence
    WHERE verdict IN ('checked','reviewed','under_review') GROUP BY model,handle,kind,verdict`).all<{ model: string; handle: string; kind: string; verdict: string; n: number }>();
  return rows.results;
}
