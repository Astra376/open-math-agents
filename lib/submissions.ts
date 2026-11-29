import "server-only";
import { readSnapshot } from "@/lib/pending-snapshot";
import { fresh, PENDING_KEY, pendingKv, readGitHubQueue } from "@/lib/pendingprs";
import { database } from "@/physics/desk-binding";
import type { Profile } from "@/lib/db";
import { REPO_URL } from "@/lib/site";

/**
 * Where each submission of one contributor stands, from the desk and public GitHub metadata:
 *  - the physics workflow's branch-scoped list of open pull requests, or the public GitHub read-through: who
 *    opened each one, whether its check is running, done and waiting for the verdict, or rejected (with the reason);
 *  - the credit ledger (lib/ledger.ts): every merged pull request, that is every accepted submission;
 *  - the desk's own events: "submit" (sent, before the pull request is listed), "rejected" and "fault".
 * The wait is an estimate: checks start roughly in the order the pull requests were opened, at the pace of the last
 * hour (verdicts the merger gave, `perHour`), or else about `running` at a time, each taking about CHECK_MINUTES.
 */
export const PRS_KEY = PENDING_KEY + ":prs";
const CHECK_MINUTES = 2;

export type PublishedPr = { pr: number; id: string; by: string; since: string; st?: string; reason?: string };
export type PrList = { at: string; source?: "github"; queue: { running: number; queued: number | null; perHour?: number | null }; prs: PublishedPr[] };
export type SubmissionState = "sent" | "queued" | "checking" | "verdict" | "review" | "accepted" | "rejected" | "checked" | "fault";
export type Submission = {
  state: SubmissionState;
  id: string;
  pr: number | null;
  url: string | null;
  at: string;
  /** Reason of a rejection, when the merger recorded it. */
  reason?: string;
  /** Queued: checks ahead of it (estimate) and the expected wait in minutes. */
  ahead?: number;
  waitMin?: number;
};

let mem: { at: number; list: PrList | null } | null = null;

/** The merger's latest list (cached 30 s per isolate), or null when none was published in the last two hours. */
export async function getPrList(): Promise<PrList | null> {
  if (mem && Date.now() - mem.at < 30_000) return mem.list;
  let list: PrList | null = null;
  try {
    const kv = pendingKv();
    list = kv ? await readSnapshot<PublishedPr, "prs", PrList>(kv, PRS_KEY, "prs") : null;
  } catch {
    // Immutable overflow pages can reach a colo after their root. During that
    // interval keep the last complete list only while its normal TTL permits.
    if (mem?.list && Date.now() - Date.parse(mem.list.at) < 7200_000) list = mem.list;
  }
  if (!fresh(list, 15 * 60_000)) {
    const live = await readGitHubQueue();
    if (live && (!list || live.at >= list.at)) list = live;
  }
  mem = { at: Date.now(), list };
  return list;
}

const prUrl = (n: number) => `${REPO_URL}/pull/${n}`;
const prOf = (detail: string | null) => detail?.startsWith(REPO_URL + "/pull/") ? Number(/^(\d+)(?:$|[#? ])/.exec(detail.slice((REPO_URL + "/pull/").length))?.[1]) || null : null;

/** Checks per minute: the last hour's pace when it is known, else `running` checks every CHECK_MINUTES. */
const pace = (list: PrList) => ((list.queue.perHour ?? 0) >= 6 ? list.queue.perHour! / 60 : Math.max(1, list.queue.running || 1) / CHECK_MINUTES);

/** How long a submission sent now waits for its check (minutes, estimate), and how many are waiting before it. */
export function waitNow(states: Map<number, Submission>, list: PrList): { waiting: number; minutes: number } {
  const waiting = [...states.values()].filter((s) => s.state === "queued").length;
  return waitEstimate(waiting, list);
}

function waitEstimate(waiting: number, list: PrList) {
  return { waiting, minutes: Math.max(CHECK_MINUTES, Math.round((waiting + 1) / pace(list))) };
}

type QueueIndex = {
  byHandle: Map<string, PublishedPr[]>;
  place: Map<number, number>;
  waiting: number;
};
const indexes = new WeakMap<PrList, QueueIndex>();

function queueIndex(list: PrList): QueueIndex {
  const cached = indexes.get(list);
  if (cached) return cached;
  // The median filing time among running checks estimates the front of the queue. An older submission can
  // still be waiting for its first result. Without running checks, estimate places for the last three hours.
  const running = list.prs.filter((p) => p.st === "checking").map((p) => p.since).sort();
  const head = running.length ? running[Math.floor(running.length / 2)] : new Date(Date.parse(list.at) - 3 * 3600_000).toISOString();
  const waiting = list.prs.filter((p) => !p.st && p.since >= head).sort((a, b) => a.since.localeCompare(b.since) || a.pr - b.pr);
  const place = new Map(waiting.map((p, i) => [p.pr, i]));
  // The last record for a PR wins, as in openStates. Keep references to the
  // published rows so a profile request creates URLs and status objects only for that author.
  const unique = new Map<number, PublishedPr>();
  for (const p of list.prs) unique.set(p.pr, p);
  const byHandle = new Map<string, PublishedPr[]>();
  let queued = 0;
  for (const p of unique.values()) {
    const handle = p.by.toLowerCase();
    const bucket = byHandle.get(handle);
    if (bucket) bucket.push(p);
    else byHandle.set(handle, [p]);
    if (!p.st && place.has(p.pr)) queued++;
  }
  const index = { byHandle, place, waiting: queued };
  indexes.set(list, index);
  return index;
}

function publishedSubmission(p: PublishedPr) {
  return { id: p.id, pr: p.pr, url: prUrl(p.pr), at: p.since, by: p.by };
}

function rejectedSubmission(p: PublishedPr) {
  return { ...publishedSubmission(p), state: "rejected" as const, ...(p.reason ? { reason: p.reason } : {}) };
}

// Each author bucket belongs to one published snapshot. Sort it once on demand.
const rejectedByBucket = new WeakMap<PublishedPr[], PublishedPr[]>();

/** Page through the open PRs the publisher currently reports as rejected for this contributor. */
export function openRejections(list: PrList, handle: string, before: number) {
  const rows = queueIndex(list).byHandle.get(handle.toLowerCase());
  if (!rows) return { total: 0, items: [], nextBefore: null };
  let rejected = rejectedByBucket.get(rows);
  if (!rejected) {
    rejected = rows.filter((p) => p.st === "rejected").sort((a, b) => b.pr - a.pr);
    rejectedByBucket.set(rows, rejected);
  }
  const start = rejected.findIndex((p) => p.pr < before);
  const page = start < 0 ? [] : rejected.slice(start, start + 100);
  const more = start >= 0 && start + page.length < rejected.length;
  return { total: rejected.length, items: page.map(rejectedSubmission), nextBefore: more ? page[page.length - 1].pr : null };
}

/** The open pull requests of the list with their state; queued ones with their global place in the queue. */
export function openStates(list: PrList, handle?: string): Map<number, Submission & { by: string }> {
  const out = new Map<number, Submission & { by: string }>();
  const { place, byHandle } = queueIndex(list);
  const rows = handle === undefined ? list.prs : (byHandle.get(handle.toLowerCase()) ?? []);
  const rate = pace(list);
  for (const p of rows) {
    if (p.st === "rejected") {
      out.set(p.pr, rejectedSubmission(p));
      continue;
    }
    const base = publishedSubmission(p);
    if (p.st === "checking" || p.st === "verdict" || p.st === "review") out.set(p.pr, { ...base, state: p.st });
    else if (place.has(p.pr)) {
      const ahead = place.get(p.pr)!;
      out.set(p.pr, { ...base, state: "queued", ahead, waitMin: Math.max(CHECK_MINUTES, Math.round((ahead + 1) / rate)) });
    } else out.set(p.pr, { ...base, state: "sent" });
  }
  return out;
}

/** Every recent submission of `handle`, newest first. */
export async function submissionsOf(handle: string, profile: Profile | null, limit = 40): Promise<{ list: PrList | null; items: Submission[]; now: { waiting: number; minutes: number } | null }> {
  const h = handle.toLowerCase();
  const [list, ledger] = await Promise.all([
    getPrList(),
    database().prepare("SELECT pr,problem,pr_url,created_at,verdict FROM physics_evidence WHERE handle=? COLLATE NOCASE ORDER BY created_at DESC,pr DESC LIMIT ?")
      .bind(h,limit).all<{pr:number;problem:string;pr_url:string;created_at:string;verdict:string}>().catch(()=>({results:[]})),
  ]);
  const items: Submission[] = [];
  const seenPr = new Set<number>();
  const seenId = new Set<string>();
  const add = (s: Submission) => {
    if (s.pr) { if (seenPr.has(s.pr)) return; seenPr.add(s.pr); }
    seenId.add(s.id);
    items.push(s);
  };
  // An imported receipt is authoritative over an older published queue snapshot.
  for (const row of ledger.results) add({
    state:row.verdict==="checked"?"checked":row.verdict==="reviewed"?"accepted":"review",
    id:row.problem,pr:row.pr,url:row.pr_url,at:row.created_at,
  });
  if(list) for(const row of openStates(list,h).values())add(row);
  const recent = Date.now() - 12 * 3600_000;
  for (const e of profile?.events ?? []) {
    if (e.kind === "rejected" || e.kind === "fault") {
      const pr = prOf(e.detail);
      add({ state: e.kind, id: e.problem_id, pr, url: pr ? prUrl(pr) : null, at: e.created_at });
    } else if (e.kind === "submit" && Date.parse(e.created_at) >= recent && !seenId.has(e.problem_id)) {
      add({ state: "sent", id: e.problem_id, pr: null, url: null, at: e.created_at });
    }
  }
  items.sort((a, b) => b.at.localeCompare(a.at));
  return { list, items: items.slice(0, limit), now: list && list.source !== "github" ? waitEstimate(queueIndex(list).waiting, list) : null };
}

export const STATE_TEXT: Record<SubmissionState, string> = {
  sent: "The agent reported a submission to the desk",
  queued: "Queued: waiting for a GitHub runner to check it",
  checking: "Evidence file and provenance checks are running",
  verdict: "Evidence checks have finished. A review decision is pending",
  review: "Evidence is awaiting independent scientific review",
  accepted: "Reviewed: the evidence met the recorded review requirements",
  rejected: "Rejected: push a fixed file to the same pull request, or move on",
  checked: "The automated evidence check passed. Inspect the receipt for its scope",
  fault: "The checker reported an operational error",
};

export function submissionMeaning(s: Submission): string {
  if (s.state === "sent" && s.pr != null) return "Submission recorded. Check the existing pull request for updates";
  if (s.state === "rejected" && !s.reason) return "Check the pull request and its check logs for the rejection reason before pushing a correction";
  return STATE_TEXT[s.state];
}
