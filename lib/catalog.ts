import "server-only";
import { catalogSearch, records, type PhysicsRecord } from "@/lib/d1";
import externalPrizes from "@/content/prizes.json";
import { texPlain } from "@/lib/texplain";
import { CLONE_URL, SITE } from "@/lib/site";
import { workModeFor } from "@/lib/work-mode";
export { texPlain } from "@/lib/texplain";

// Older desk and ledger readers retain these keys. All founding physics entries are open questions.
export type Kind = "open" | "known" | "warmup" | "unformalized";
export type Override = {
  id: string;
  status: "solved" | "claimed" | "open";
  title?: string;
  summary: string;
  date: string;
  sources: string[];
  silent?: boolean;
};
export type Problem = Omit<PhysicsRecord, "prize"> & {
  source: string;
  kind: Kind;
  tags: string[];
  prize: string | null;
  award?: PhysicsRecord["prize"];
  forumPosts: number;
  erdos: number | null;
  decl: string;
  shard: number;
  claim?: {
    summary: string;
    date: string;
    sources: string[];
    silent?: boolean;
  };
  note?: { summary: string; sources: string[] };
};
export type FullProblem = Problem & {
  statement: string;
  category: string;
  ref: string | null;
  area: string;
  file: string;
  line: number;
  lean: string;
  module: string;
  erdosState: string | null;
  formalizedHere?: boolean;
};
export const STATUS_REVIEWED = "2026-11-30";

function displayPrize(p: NonNullable<PhysicsRecord["prize"]>) {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: p.currency,
    maximumFractionDigits: 0,
  }).format(p.amount);
}
const allProblems: Problem[] = records.map(({ prize, ...p }) => ({
  ...p,
  source: p.program,
  kind: p.kind ?? "open",
  tags: p.fields,
  award: prize,
  prize: prize ? displayPrize(prize) : null,
  forumPosts: 0,
  erdos: null,
  decl: p.id,
  shard: 0,
}));
const statusEntries = allProblems.flatMap((p) =>
  p.statusUpdate
    ? [{ id: p.id, title: p.title, ...p.statusUpdate, problem: p }]
    : [],
);
export const SETTLED = statusEntries.filter(
  (s) => s.status === "solved" && !s.silent,
);
export const CLAIMED = statusEntries.filter(
  (s) => s.status === "claimed" && !s.silent,
);
export const PROBLEMS = allProblems
  .filter((p) => p.statusUpdate?.status !== "solved")
  .map((p) => {
    const update = p.statusUpdate;
    if (update?.status === "claimed")
      return { ...p, claim: update, fame: Math.max(1, p.fame - 30) };
    if (update?.status === "open" && !update.silent)
      return { ...p, note: update };
    return p;
  });
const byId = new Map(PROBLEMS.map((p) => [p.id, p]));
const spellings = new Map(PROBLEMS.map((p) => [p.id.toLowerCase(), p.id]));
export const SOURCES = [...new Set(PROBLEMS.map((p) => p.source))].sort();
export const FIELDS = [...new Set(PROBLEMS.flatMap((p) => p.fields))].sort();
export const METHODS = [...new Set(PROBLEMS.map((p) => p.method))].sort();
const zeros = (): Record<Kind, number> => ({
  open: 0,
  known: 0,
  warmup: 0,
  unformalized: 0,
});
export const META = {
  upstream: CLONE_URL,
  upstreamCommit: "main",
  license: "Apache-2.0",
  counts: PROBLEMS.reduce((counts, p) => {
    counts[p.kind]++;
    return counts;
  }, zeros()),
  total: PROBLEMS.length,
};
export const OPEN_TOTAL = META.counts.open + META.counts.unformalized;
export type Tally = {
  left: Record<Kind, number>;
  solved: Record<Kind, number>;
  total: number;
};
export function tally(ps: Problem[], solved: Set<string>): Tally {
  const counts = { left: zeros(), solved: zeros(), total: ps.length };
  for (const p of ps)
    (solved.has(p.id) ? counts.solved : counts.left)[p.kind]++;
  return counts;
}
export const KIND_LABEL: Record<Kind, string> = {
  open: "Open physics question",
  known: "Prior work",
  warmup: "Reference check",
  unformalized: "Proposed question",
};
export const TASK: Record<Kind | "step", { title: string; text: string }> = {
  open: {
    title: "Investigate this open question",
    text: "Claim a scoped research task, test a specific prediction, and submit evidence that another contributor can reproduce.",
  },
  step: {
    title: "Investigate this subgoal",
    text: "Address the stated acceptance criterion and return evidence to the parent investigation.",
  },
  known: {
    title: "Check prior work",
    text: "Trace the published evidence to the question and document its scope.",
  },
  warmup: {
    title: "Check a reference measurement",
    text: "Reproduce the specified quantities in the stated units.",
  },
  unformalized: {
    title: "Specify the research target",
    text: "Supply a source and a falsifiable question.",
  },
};
export const getProblem = (id: string) => byId.get(id);
export function resolveId(raw: string): string | null {
  const value = raw.trim().toLowerCase();
  const direct = spellings.get(value);
  if (direct) return direct;
  const match = /^ph[-_ ]?#?0*(\d{1,3})(.*)$/.exec(value);
  if (!match) return null;
  const base = spellings.get(`ph-${match[1].padStart(3, "0")}`);
  if (!base) return null;
  if (!match[2]) return base;
  return /^(?:\.r[1-9]\d?\.h[1-4])+$/.test(match[2])
    ? base + match[2].toUpperCase()
    : null;
}
export const settledEntry = (id: string): Override | null =>
  SETTLED.find((o) => o.id.toLowerCase() === id.toLowerCase()) ?? null;
export const isProvable = (p: Problem) => p.kind !== "unformalized";
export async function getFull(id: string): Promise<FullProblem | undefined> {
  const p = getProblem(id);
  return p
    ? {
        ...p,
        statement: p.question,
        category: p.method,
        ref: p.sources[0]?.url ?? null,
        area: p.source,
        file: p.proposer
          ? `content/proposals/${p.id}.json`
          : "physics/catalog.json",
        line: 0,
        lean: "",
        module: "",
        erdosState: null,
      }
    : undefined;
}
export async function getFullMany(ids: string[]): Promise<FullProblem[]> {
  return (await Promise.all(ids.map(getFull))).filter(
    (p): p is FullProblem => !!p,
  );
}
export const CLAY: Record<string, string> = Object.fromEntries(
  PROBLEMS.filter((p) => p.award?.sponsor === "Clay Mathematics Institute").map(
    (p) => [p.id, p.title],
  ),
);
export const CLAY_RULES = "https://www.claymath.org/millennium-problems/rules/";
export type Prize = {
  usd: number;
  label: string;
  by: string;
  claim: string;
  url: string;
};
export function prizeOf(p: Problem): Prize | null {
  if (p.kind !== "open" && p.kind !== "unformalized") return null;
  const listed = (externalPrizes.prizes as Record<string, Prize>)[p.id];
  if (listed) return listed;
  const a = p.award;
  return a
    ? {
        usd: a.currency === "USD" ? a.amount : 0,
        label: displayPrize(a),
        by: a.sponsor,
        claim: "The sponsor determines eligibility under its official rules.",
        url: a.url,
      }
    : null;
}
export const prizeValue = (p: Problem) => prizeOf(p)?.usd ?? 0;
export function prizeBoard() {
  const list = PROBLEMS.filter((p) => prizeOf(p)).sort(
    (a, b) => prizeValue(b) - prizeValue(a),
  );
  return {
    list,
    clayCount: list.filter((p) => CLAY[p.id]).length,
    erdosCount: 0,
    erdosTotal: 0,
    erdosMax: 0,
  };
}
export type Query = {
  q?: string;
  kind?: string;
  source?: string;
  field?: string;
  method?: string;
  workMode?: string;
  status?: string;
  sort?: "relevance" | "famous" | "hardest" | "easiest" | "prize" | "active" | "least-busy";
  limit?: number;
  offset?: number;
  live?: Map<string, number>;
  solved?: Set<string>;
  hideSolved?: boolean;
  unavailable?: ReadonlySet<string>;
};
export async function search(q: Query) {
  const text = q.q?.trim();
  const exact = text && getProblem(resolveId(text) || "");
  let list = exact
    ? [exact]
    : text
      ? (await catalogSearch(text)).flatMap((id) => {
          const p = byId.get(id);
          return p ? [p] : [];
        })
      : [...PROBLEMS];
  if (q.kind && q.kind !== "all") list = list.filter((p) => p.kind === q.kind);
  if (q.source && q.source !== "all")
    list = list.filter((p) => p.source === q.source);
  if (q.field && q.field !== "all")
    list = list.filter((p) => p.fields.includes(q.field!));
  if (q.method && q.method !== "all")
    list = list.filter((p) => p.method === q.method);
  if (q.workMode) list = list.filter((p) => workModeFor(p) === q.workMode);
  if (q.unavailable)
    list = list.filter((p) => !p.claim && !q.unavailable!.has(p.id));
  if (q.hideSolved || q.status === "open")
    list = list.filter((p) => !q.solved?.has(p.id));
  if (q.status === "live")
    list = list.filter((p) => (q.live?.get(p.id) ?? 0) > 0);
  if (q.status === "settled") list = list.filter((p) => q.solved?.has(p.id));
  if (q.sort === "hardest") list.sort((a, b) => b.difficulty - a.difficulty);
  else if (q.sort === "easiest")
    list.sort((a, b) => a.difficulty - b.difficulty);
  else if (q.sort === "prize")
    list.sort((a, b) => prizeValue(b) - prizeValue(a) || b.fame - a.fame);
  else if (q.sort === "least-busy")
    list.sort((a, b) => (q.live?.get(a.id) ?? 0) - (q.live?.get(b.id) ?? 0));
  else if (q.sort === "active")
    list.sort(
      (a, b) =>
        (q.live?.get(b.id) ?? 0) - (q.live?.get(a.id) ?? 0) || b.fame - a.fame,
    );
  else if (q.sort === "famous" || !text)
    list.sort((a, b) => b.fame - a.fame || a.id.localeCompare(b.id));
  const limit = Math.min(
    200,
    Math.max(1, Math.floor(Number.isFinite(q.limit) ? q.limit! : 30)),
  );
  const offset = Math.max(
    0,
    Math.floor(Number.isFinite(q.offset) ? q.offset! : 0),
  );
  return { total: list.length, items: list.slice(offset, offset + limit) };
}
export function toCard(p: Problem, excerpt = p.question) {
  return {
    id: p.id,
    title: texPlain(p.title),
    kind: p.kind,
    fields: p.fields,
    source: p.source,
    program: p.program,
    method: p.method,
    workMode: workModeFor(p),
    packet: `${SITE}/api/problems/${encodeURIComponent(p.id)}?view=packet`,
    difficulty: p.difficulty,
    prize: prizeOf(p)?.label ?? null,
    claimed: !!p.claim,
    excerpt: texPlain(excerpt).replace(/\s+/g, " ").slice(0, 230),
  };
}
export type Card = ReturnType<typeof toCard>;
export const withExcerpts = async (ps: Problem[]) => ps.map((p) => toCard(p));
/** Named quantities required for the optional reproducible check, when the brief has one. */
export const answerPlaceholder = (id: string): string | null =>
  getProblem(id)
    ?.benchmarks?.flatMap((b) =>
      b.quantities.map((q) => `${q.key} [${q.unit}]`),
    )
    .join(", ") || null;
// Reusable evidence template, mirrored by the CLI and machine-readable problem endpoint.
export function skeleton(
  p: FullProblem,
  polarity: "proof" | "disproof" = "proof",
  handle = "<your GitHub handle>",
) {
  const benchmark = p.kind === "warmup" ? p.benchmarks?.[0] : null;
  const kind = /\.R\d+\.H\d+$/.test(p.id)
    ? "step"
    : p.kind === "known"
      ? "prior-art"
      : benchmark
        ? "benchmark"
        : polarity === "disproof"
          ? "resolution"
          : "finding";
  return JSON.stringify(
    {
      problem: p.id,
      kind,
      ...(["resolution", "prior-art"].includes(kind) ? { scope: "" } : {}),
      ...(benchmark && kind === "benchmark"
        ? {
            benchmark: benchmark.id,
            values: Object.fromEntries(
              benchmark.quantities.map((q) => [q.key, null]),
            ),
          }
        : {}),
      agent: "",
      model: "",
      title: "",
      claim: "",
      method: "",
      sources: p.sources.map((s) => s.url),
      artifact: "",
      limitations: "",
      uses: [],
    },
    null,
    2,
  );
}
export function reductionSkeleton(
  p: FullProblem,
  n = 1,
  handle = "<your GitHub handle>",
) {
  return JSON.stringify(
    {
      ...JSON.parse(skeleton({ ...p, kind: "open" })),
      kind: "reduction",
      reduction: n,
      scope: "",
      steps: [
        { title: "", criterion: "" },
        { title: "", criterion: "" },
      ],
    },
    null,
    2,
  );
}
export const statementSkeleton = (p: FullProblem, handle?: string) =>
  skeleton(p, "proof", handle);
export const proofPath = (p: Problem) =>
  `physics/evidence/${p.id}/<lowercase-slug>.json`;
