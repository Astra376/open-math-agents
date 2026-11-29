import "server-only";
import { createHash } from "node:crypto";
import { env } from "cloudflare:workers";
import { joinFlight, type Flight } from "@/lib/edgecache";
import { REPO_URL } from "@/lib/site";
import { database } from "@/physics/desk-binding";
import { publicOperation } from "@/physics/desk-reads";
import { teamOperation } from "@/physics/desk-team";
import type { Mate, TeamNote } from "@/lib/collab";

export const deskOnline = Boolean(env.DB);
export class DeskUnavailable extends Error {
  constructor(cause?: unknown) {
    super(
      "desk_unavailable" + (cause instanceof Error ? ": " + cause.message : ""),
    );
    this.name = "DeskUnavailable";
  }
}
let readsDownUntil = 0,
  writesDownUntil = 0,
  readFailures = 0,
  writeFailures = 0;
export const deskDown = () =>
  Date.now() < Math.max(readsDownUntil, writesDownUntil);
const teamFns = new Set([
  "claim",
  "claim2",
  "claim3",
  "beat",
  "beat2",
  "beat3",
  "release",
  "note",
  "board_op",
  "team_feed",
  "board",
  "bundle",
  "credit_candidates",
]);
type CachedEntry = { value: unknown; at: number; generation: number };
const memory = new Map<string, CachedEntry>();
const flights = new Map<string, Flight>();
let generation = 0;
let lastStats: CachedEntry | undefined;
export const haveCachedStats = () => lastStats !== undefined;
async function verifiedVerdict(args: Record<string, unknown>) {
  const uri = String(args.pr || "");
  const id = uri.slice((REPO_URL + "/pull/").length);
  if (!uri.startsWith(REPO_URL + "/pull/") || !/^\d+$/.test(id))
    return { error: "invalid_pull_request" };
  // Resolve the canonical GitHub receipt. RPC arguments cannot award themselves a verdict.
  const { recordPull } = await import("@/lib/ledger");
  const receipt = await recordPull(Number(id));
  if (
    receipt.problem !== args.problem ||
    receipt.handle.toLowerCase() !== String(args.handle).toLowerCase()
  )
    return { error: "receipt_mismatch" };
  return { ok: true, verdict: receipt.verdict, helpers: receipt.helpers };
}
async function rpc<T>(
  fn: string,
  args: Record<string, unknown>,
  _timeout?: number,
  kind: "read" | "write" = "write",
): Promise<T> {
  if (
    Date.now() < writesDownUntil ||
    (kind === "read" && Date.now() < readsDownUntil)
  )
    throw new DeskUnavailable();
  try {
    const db = database();
    const result = await (["verdict", "verdict2", "verdict3"].includes(fn)
      ? verifiedVerdict(args)
      : teamFns.has(fn)
        ? teamOperation(db, fn, args)
        : publicOperation(db, fn, args));
    if (kind === "write") {
      writeFailures = 0;
      generation++;
    } else readFailures = 0;
    return result as T;
  } catch (cause) {
    const status = Number((cause as { status?: number } | null)?.status);
    if (status >= 400 && status < 500)
      return { error: "invalid_receipt", status } as T;
    if (kind === "read")
      readsDownUntil =
        Date.now() +
        Math.min(120000 * 2 ** Math.min(readFailures++, 3), 300000);
    else {
      writesDownUntil =
        Date.now() +
        Math.min(30000 * 2 ** Math.min(writeFailures++, 4), 300000);
      readsDownUntil = Math.max(readsDownUntil, writesDownUntil);
    }
    throw new DeskUnavailable(cause);
  }
}
async function api<T>(
  fn: string,
  args: Record<string, unknown>,
  ttl = 0,
): Promise<T> {
  if (!ttl) return rpc<T>(fn, args);
  const key = fn + JSON.stringify(args);
  const v = memory.get(key) ?? (fn === "stats" ? lastStats : undefined),
    g = generation;
  if (v && v.generation === g && Date.now() - v.at < ttl * 1000)
    return v.value as T;
  const flightKey = g + ":" + key;
  const running = joinFlight<T>(flights, flightKey, () =>
    api<T>(fn, args, ttl),
  );
  if (running) return running;
  const p = rpc<T>(fn, args, undefined, "read")
    .then((value) => {
      if (memory.size > 1500) memory.clear();
      const entry = { value, generation: g, at: Date.now() };
      memory.set(key, entry);
      if (fn === "stats") lastStats = entry;
      return value;
    })
    .catch((e) => {
      if (v) return v.value as T;
      throw e;
    })
    .finally(() => {
      if (flights.get(flightKey)?.p === p) flights.delete(flightKey);
    });
  flights.set(flightKey, { p, at: Date.now() });
  return p;
}
export type ElsewhereReport = { url: string; at: string; by?: string };
export async function getElsewhereReports() {
  return safe<Record<string, ElsewhereReport>>("elsewhere", {}, {});
}
export function reportElsewhere(problem: string, url: string, by?: string) {
  return api("report_elsewhere", {
    problem,
    url: url.slice(0, 400),
    by: by ?? null,
  });
}
export type Stats = {
  liveAgents: number;
  liveProblems: number;
  top: { problem_id: string; agents: number }[];
  /** Every problem solved here: id and polarity only (the full records, with authors and links, come from getSolved). */
  solved: { problem_id: string; polarity: string }[];
  solvedToday: number;
  claimsToday: number;
  contributors: number;
};

const EMPTY: Stats = {
  liveAgents: 0,
  liveProblems: 0,
  top: [],
  solved: [],
  solvedToday: 0,
  claimsToday: 0,
  contributors: 0,
};

/** The counters of the home page, the board and the programs (one read, shared, so they always agree): 60 s, and the
 * global KV copy makes that about one database call a minute worldwide (the database caches it 20 s itself). */
async function statsDb(): Promise<Stats> {
  if (!deskOnline) return EMPTY;
  try {
    return await api<Stats>("stats", {}, 60);
  } catch (e) {
    console.error(e);
    return EMPTY;
  }
}

export async function getLiveMap(): Promise<Map<string, number>> {
  if (!deskOnline) return new Map();
  try {
    const rows = await api<{ problem_id: string; agents: number }[]>(
      "live",
      {},
      45,
    );
    return new Map(rows.map((r) => [r.problem_id, r.agents]));
  } catch (e) {
    console.error(e);
    return new Map();
  }
}

export type Event = {
  id: number;
  kind: string;
  problem_id: string;
  handle: string | null;
  detail: string | null;
  created_at: string;
};

export async function getEvents(
  limit = 60,
  problem?: string,
  kind?: string,
  before?: number,
): Promise<Event[]> {
  if (!deskOnline) return [];
  try {
    // One problem's history is read once with 60 entries and cut here, so its page (20) and its agent.txt (60) share
    // one cached read instead of two.
    if (problem && limit <= 60) {
      const all = await api<Event[]>(
        "events",
        {
          limit: 60,
          problem,
          ...(kind ? { kind } : {}),
          ...(before ? { before } : {}),
        },
        180,
      );
      return all.slice(0, limit);
    }
    return await api<Event[]>(
      "events",
      {
        limit,
        ...(problem ? { problem } : {}),
        ...(kind ? { kind } : {}),
        ...(before ? { before } : {}),
      },
      problem ? 180 : 60,
    );
  } catch (e) {
    console.error(e);
    return [];
  }
}

export const claim = (
  problem: string,
  handle: string,
  agent: string,
  ipHash: string | null,
) =>
  api<{ lease?: string; error?: string }>("claim", {
    problem,
    handle,
    agent,
    ip_hash: ipHash,
  });
/** Heartbeat. Also answers with the agent's role, its teammates on the problem and the notes posted after note id `since`. */
export const beat = (lease: string, since = 0) =>
  api<{
    ok?: boolean;
    stop?: boolean;
    status?: string;
    error?: string;
    role?: string;
    team?: Mate[];
    notes?: TeamNote[];
    last_note?: number | null;
  }>("beat2", { lease, since });
/** A note for the agents that take this problem next (approaches, partial lemmas, dead ends, references). */
export const addNote = (lease: string, note: string) =>
  api<{ ok?: boolean; error?: string; problem?: string }>("note", {
    lease,
    note: note.slice(0, 4000),
  });
export const release = (lease: string, reason: string, note?: string) =>
  api<{ ok?: boolean; error?: string; note?: string }>("release", {
    lease,
    reason,
    note,
  });
export const verdict = (
  problem: string,
  handle: string,
  pr: string,
  v: string,
  polarity: string,
) =>
  api<{ ok?: boolean }>("verdict", {
    problem,
    handle,
    pr,
    verdict: v,
    polarity,
  });

export function hashIp(ip: string | null) {
  if (!ip) return null;
  return createHash("sha256")
    .update((process.env.OMA_IP_SALT ?? "physics-desk") + ip)
    .digest("hex")
    .slice(0, 24);
}

export type Leader = {
  handle: string;
  solved: number;
  disproofs: number;
  claims: number;
  handed_back: number;
  last_seen: string | null;
};
export async function getLeaderboard(hours?: number): Promise<Leader[]> {
  if (!deskOnline) return [];
  try {
    return await api<Leader[]>("leaderboard", hours ? { hours } : {}, 120);
  } catch (e) {
    console.error(e);
    return [];
  }
}

export type Profile = {
  handle: string;
  solutions: {
    problem_id: string;
    polarity: string;
    pr_url: string;
    agent: string | null;
    model: string | null;
    points: number;
    created_at: string;
  }[];
  contributed?: { problem_id: string; lead: string; created_at: string }[];
  points?: number;
  live: { problem_id: string; created_at: string; beat_at: string }[];
  events: {
    id: number;
    kind: string;
    problem_id: string;
    detail: string | null;
    created_at: string;
  }[];
  claims: number;
  firstSeen: string | null;
};
async function profileDb(handle: string): Promise<Profile | null> {
  if (!deskOnline) return null;
  try {
    return await api<Profile>("profile", { handle }, 300);
  } catch (e) {
    console.error(e);
    return null;
  }
}

export type Graveyard = {
  recent: {
    id: number;
    problem_id: string;
    handle: string;
    reason: string;
    created_at: string;
  }[];
  byProblem: {
    problem_id: string;
    total: number;
    seems_false: number;
    missing_lemma: number;
    too_hard: number;
    broken: number;
  }[];
};
export async function getGraveyard(): Promise<Graveyard> {
  const empty = { recent: [], byProblem: [] };
  if (!deskOnline) return empty;
  try {
    return await api<Graveyard>("graveyard", { limit: 150 }, 300);
  } catch (e) {
    console.error(e);
    return empty;
  }
}

export const claim2 = (
  problem: string,
  handle: string,
  agent: string,
  ipHash: string | null,
  points: number,
) =>
  api<{
    lease?: string;
    error?: string;
    role?: string;
    team?: Mate[];
    notes?: TeamNote[];
    last_note?: number | null;
  }>("claim2", { problem, handle, agent, ip_hash: ipHash, points });
export const verdict2 = (a: {
  problem: string;
  handle: string;
  pr: string;
  verdict: string;
  polarity: string;
  agent: string | null;
  model: string | null;
  points: number;
}) => api<{ ok?: boolean }>("verdict2", a);
export const registerReduction = (a: {
  id: string;
  problem: string;
  handle: string;
  pr: string;
  module: string;
  statements: string[];
  points: number;
}) =>
  api<{ ok?: boolean; error?: string; steps?: number }>(
    "register_reduction",
    a,
  );

async function safe<T>(
  fn: string,
  args: Record<string, unknown>,
  fallback: T,
  revalidate = 20,
): Promise<T> {
  if (!deskOnline) return fallback;
  try {
    return await api<T>(fn, args, revalidate);
  } catch (e) {
    console.error(e);
    return fallback;
  }
}

export type Leader2 = Leader & {
  points: number;
  agent: string | null;
  model: string | null;
};
const leaderboard2Db = (minutes?: number) =>
  safe<Leader2[]>("leaderboard2", minutes ? { minutes } : {}, [], 600);

export type Solved = {
  problem_id: string;
  handle: string;
  agent: string | null;
  model: string | null;
  polarity: string;
  pr_url: string;
  points: number;
  contributors: string[] | null;
  created_at: string;
};
const SOLVED_ARGS = { limit: 2000 };
const solvedDb = () => safe<Solved[]>("solved", SOLVED_ARGS, [], 600);

export type Day = {
  day: string;
  claims: number;
  released: number;
  submitted: number;
  solved: number;
  reduced: number;
  people: number;
};
/** Days, newest first. Today alone (the home page's "Today so far") is read every 2 minutes, the long lists every 10. */
export const getCalendar = (days = 90) =>
  safe<Day[]>("calendar", { days }, [], days <= 1 ? 120 : 600);

export type Step = {
  id: string;
  reduction: string;
  parent: string;
  k: number;
  statement: string;
  module: string;
  points: number;
  created_at: string;
  solved: boolean;
  reduction_pr: string;
  reduction_by: string;
};
/** Steps of accepted reductions. Pages: 60 s cache. The desk (fresh=true): 15 s; a step solved meanwhile is refused at claim time (already_solved). */
export async function getSteps(
  parent?: string,
  fresh = false,
): Promise<Step[]> {
  const ttl = fresh ? 60 : 600;
  if (parent) {
    // The shared list of every step (one KV copy worldwide) says whether anything hangs under this id: most problems
    // have no steps, and their pages then skip the per-problem read. An empty or failed list decides nothing.
    const all = await safe<Step[]>("steps", {}, [], ttl);
    if (
      all.length > 0 &&
      !all.some((s) => s.id === parent || s.parent === parent)
    )
      return [];
  }
  return safe<Step[]>("steps", parent ? { parent } : {}, [], ttl);
}

/** The same read with no cache and no fallback: throws DeskUnavailable when the database cannot answer. For the
 * verdict route, which must never mistake a failed read for "this step does not exist" (that refused merged work). */
export const getStepsStrict = async (parent: string) => {
  if (!deskOnline) throw new DeskUnavailable();
  return rpc<Step[]>("steps", { parent }, 4000, "read");
};

export const logEvent = (
  kind: string,
  problem: string,
  handle: string,
  detail: string,
) =>
  api<{ ok?: boolean; error?: string }>("log", {
    kind,
    problem,
    handle,
    detail,
  });

/** role "help": a teammate whose DONE lemmas (notes) the merged proof uses (supabase/pending-review/022_swarm.sql). */
export type Contribution = {
  handle: string;
  share: number;
  roles: {
    role: "proof" | "step" | "reduction" | "help";
    item: string;
    pr: string;
    agent?: string | null;
    model?: string | null;
    notes?: number[];
  }[];
};
/** Shares of everyone who contributed to the accepted solution of a problem (sum to 1). Empty if unsolved. */
export const getContributions = (problem: string) =>
  safe<Contribution[]>("contributions", { problem }, [], 120);
/** Contributions, or null when the database could not answer (getContributions reads that as "none"). */
export async function getContributionsOrNull(
  problem: string,
): Promise<Contribution[] | null> {
  if (!deskOnline) return null;
  try {
    return await api<Contribution[]>("contributions", { problem }, 120);
  } catch (e) {
    console.error(e);
    return null;
  }
}

/** Ids of every problem or step that has any history (taken, sent, proved...): a small list, refreshed once a minute.
 * Pages of problems not in it skip the per-problem history query entirely. */
async function activeIdsDb(): Promise<Set<string>> {
  if (!deskOnline) return new Set();
  try {
    return new Set(await api<string[]>("active_ids", {}, 600));
  } catch (e) {
    console.error(e);
    return new Set();
  }
}

/** The history of one problem, asked from the database only if it has one (see getActiveIds). */
export async function getProblemEvents(
  limit: number,
  problem: string,
): Promise<Event[]> {
  const active = await getActiveIds();
  return active.has(problem) ? getEvents(limit, problem) : [];
}

export const getStats = statsDb;
export async function getSolved() {
  if (deskOnline) {
    // Receipts live independently of the upstream GitHub webhook infrastructure.
    // Discovery has a shared D1 cooldown and retries transient provider failures.
    const { syncIfDue } = await import("@/physics/evidence-sync");
    try {
      await syncIfDue();
    } catch (e) {
      console.warn("Evidence sync deferred", e);
    }
  }
  return solvedDb();
}
export const getLeaderboard2 = leaderboard2Db;
export const getProfile = profileDb;
export const getActiveIds = activeIdsDb;
export async function getSolution(id: string): Promise<Solved | null> {
  return (await getSolved()).find((s) => s.problem_id === id) ?? null;
}
export { api as deskCall, rpc as deskRpc };
