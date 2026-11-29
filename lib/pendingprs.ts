import "server-only";
import { env } from "cloudflare:workers";
import { readSnapshot, type PendingKv } from "@/lib/pending-snapshot";
import { database } from "@/physics/desk-binding";

import { fetchOpenQueue, type GitHubQueue } from "./github-queue";
import { REPO, BRANCH, REPO_URL } from "./site";

export type Pending = { pr?: number; url?: string; since: string };
export const PENDING_KEY = `physics-pending:${REPO}:${BRANCH}:v1`;
const githubKey = PENDING_KEY + ":github";
export const fresh = (data: { at: string } | null | undefined, ms: number) =>
  !!data && Date.now() - Date.parse(data.at) < ms;
// Retain the original immutable snapshot protocol, backed by the deployment's D1.
const queueStore: PendingKv = {
  async get(key) {
    const r = await database()
      .prepare(
        "SELECT data FROM oma_queue_pages WHERE id=? AND expires>unixepoch() ORDER BY part",
      )
      .bind(key)
      .all<{ data: string }>();
    return r.results.length
      ? JSON.parse(r.results.map((x) => x.data).join(""))
      : null;
  },
  async put(key, value, { expirationTtl }) {
    const db = database();
    const changes = [
      db
        .prepare(
          "DELETE FROM oma_queue_pages WHERE id=? OR expires<=unixepoch()",
        )
        .bind(key),
    ];
    // D1 limits the size of each value. Split by Unicode code point so a chunk
    // boundary can never corrupt a non-ASCII rejection reason.
    const chunks = Array.from(value);
    for (let start = 0; start < chunks.length; start += 64000) {
      changes.push(
        db
          .prepare(
            "INSERT INTO oma_queue_pages(id,part,data,expires) VALUES(?,?,?,unixepoch()+?)",
          )
          .bind(
            key,
            changes.length,
            chunks.slice(start, start + 64000).join(""),
            expirationTtl,
          ),
      );
    }
    await db.batch(changes);
  },
};
export const pendingKv = () => (env.DB ? queueStore : undefined);
let cached: GitHubQueue | null = null;
let nextRead = 0;
let inflight: Promise<GitHubQueue | null> | null = null;
async function refreshQueue() {
  const stored = await queueStore.get(githubKey, { type: "json" }).catch(() => null) as GitHubQueue | null;
  if (stored && (!cached || stored.at > cached.at)) cached = stored;
  if (!fresh(cached, 5 * 60_000)) {
    try {
      cached = await fetchOpenQueue();
      await queueStore.put(githubKey, JSON.stringify(cached), { expirationTtl: 7200 }).catch(() => {});
    } catch {
      if (!fresh(cached, 7200_000)) cached = null;
    }
  }
  nextRead = Date.now() + (fresh(cached, 5 * 60_000) ? 5 * 60_000 : 60_000);
  return cached;
}
export async function readGitHubQueue() {
  if (Date.now() < nextRead) return cached;
  if (!inflight) inflight = refreshQueue().finally(() => { inflight = null; });
  return inflight;
}

let recent = new Map<string, Pending>();
let lastHealthy = 0;
export async function getPending({ requireFresh = false } = {}): Promise<Map<string, Pending>> {
  try {
    const data = await database()
      .prepare(
        `SELECT problem,pr,pr_url,created_at FROM physics_evidence WHERE verdict='under_review'
      AND kind IN ('prior-art','resolution','step') AND NOT EXISTS(SELECT 1 FROM physics_evidence done WHERE done.problem=physics_evidence.problem AND done.closed=1)
      UNION ALL SELECT problem_id,NULL,NULL,created_at FROM oma_events e WHERE kind='submit' AND detail='submitted'
      AND julianday(created_at)>julianday('now','-6 hours') AND NOT EXISTS(SELECT 1 FROM physics_evidence p WHERE p.problem=e.problem_id AND p.created_at>=e.created_at)
      ORDER BY created_at`,
      )
      .all<{ problem: string; pr: number | null; pr_url: string | null; created_at: string }>();
    const merged = new Map<string, Pending>(
      data.results.map((r) => [
        r.problem,
        { ...(r.pr ? { pr: r.pr, url: r.pr_url || undefined } : {}), since: r.created_at },
      ]),
    );
    const published = await readSnapshot<
      { id: string; pr: number; since: string },
      "items",
      { at: string; items: { id: string; pr: number; since: string }[] }
    >(queueStore, PENDING_KEY, "items").catch(() => null);
    const fallback = fresh(published, 15 * 60_000) ? null : await readGitHubQueue();
    const live = fallback && (!published || fallback.at >= published.at) ? fallback : published;
    if (requireFresh && (!fresh(live, 15 * 60_000) || !Array.isArray(live?.items)))
      throw Error("A current, complete GitHub review queue is unavailable.");
    lastHealthy = Date.now();
    for (const item of live?.items ?? [])
      merged.set(item.id, { pr: item.pr, url: `${REPO_URL}/pull/${item.pr}`, since: item.since });
    recent = merged;
  } catch (e) {
    if (requireFresh) throw e;
    if (Date.now() - lastHealthy > 2 * 3600_000) recent = new Map();
    console.warn("Pending evidence read deferred", e);
  }
  return recent;
}
export function pendingError(id: string, p: Pending) {
  return {
    error: "proof_pending",
    problem: id,
    pr: p.url || null,
    since: p.since,
    hint: "A reported result is awaiting independent assessment. Request another question or use force=1 to work on a separate line of evidence.",
  };
}
