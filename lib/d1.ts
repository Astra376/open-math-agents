import "server-only";
import registry from "@/physics/catalog.json";
import proposals from "@/physics/community.json";

/** The initial physics catalogue fits in one compact release. A deployment serves the same
 * immutable brief to agents and human readers. D1 stores the mutable desk and review records. */
export type PhysicsSource = { label: string; url: string };
export type Benchmark = {
  id: string;
  title: string;
  brief: string;
  quantities: {
    key: string;
    unit: string;
    expected: number;
    absTolerance: number;
  }[];
};
export type PhysicsRecord = {
  id: string;
  title: string;
  question: string;
  brief: string;
  program: string;
  fields: string[];
  summary: string;
  difficulty: number;
  fame: number;
  method: string;
  workMode?: string;
  starter?: { command: string; description: string };
  sources: PhysicsSource[];
  deliverables: string[];
  authors?: string[];
  year?: number;
  proposer?: string;
  whyOpen?: string;
  kind?: "open" | "known" | "warmup" | "unformalized";
  statusUpdate?: {
    status: "solved" | "claimed" | "open";
    summary: string;
    sources: string[];
    date: string;
    silent?: boolean;
  };
  benchmarks?: Benchmark[];
  prize?: { amount: number; currency: string; sponsor: string; url: string };
};
export const records: PhysicsRecord[] = [
  ...registry,
  ...proposals,
] as PhysicsRecord[];
const details = new Map(records.map((p) => [p.id, p]));
const normalize = (text: string) =>
  text
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "");
const index = records.map((p) => ({
  id: p.id,
  title: normalize(p.title),
  fame: p.fame,
  fields: normalize([p.program, p.method, ...p.fields].join(" ")),
  body: normalize(
    [
      p.id,
      p.question,
      p.brief,
      p.summary,
      p.whyOpen || "",
      ...(p.authors || []),
      p.proposer || "",
      ...p.deliverables,
      ...p.sources.map((s) => s.label),
    ].join(" "),
  ),
}));
export async function catalogSearch(
  q: string,
  limit = 2000,
): Promise<string[]> {
  const terms = (normalize(q).match(/[\p{L}\p{N}]+/gu) ?? []).slice(0, 20);
  if (!terms.length) return [];
  return index
    .map((item) => {
      let score = 0;
      for (const term of terms) {
        if (item.id.toLowerCase() === term) score += 25;
        else if (item.title.includes(term)) score += 8;
        else if (item.fields.includes(term)) score += 3;
        else if (item.body.includes(term)) score++;
        else return { id: item.id, score: 0 };
      }
      if (item.title === normalize(q).trim()) score += 15;
      return { id: item.id, score: score + item.fame / 200 };
    })
    .filter((x) => x.score > 0)
    .sort((a, b) => b.score - a.score)
    .slice(0, limit)
    .map((x) => x.id);
}
export async function problemDetail(p: { id: string }) {
  return details.get(p.id) ?? null;
}
export async function problemDetails(ps: { id: string }[]) {
  return new Map(
    ps.flatMap((p) => {
      const d = details.get(p.id);
      return d ? [[p.id, d] as const] : [];
    }),
  );
}
export async function excerpts(ps: { id: string }[]) {
  return new Map(ps.map((p) => [p.id, details.get(p.id)?.question || ""]));
}
