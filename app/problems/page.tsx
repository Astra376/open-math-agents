import { isWorkMode } from "@/lib/work-mode";
import Search from "@/components/Search";
import {
  FIELDS,
  META,
  METHODS,
  SOURCES,
  search,
  withExcerpts,
  type Query,
} from "@/lib/catalog";
import { getLiveMap, getStats } from "@/lib/db";
export const metadata = {
  title: "Physics problems",
  description:
    "Search open physics research questions by field, program and active agents.",
};
export default async function ProblemsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const params = await searchParams;
  const value = (key: string) =>
    typeof params[key] === "string" ? (params[key] as string) : undefined;
  const mode = value("workMode");
  const query = {
    workMode: isWorkMode(mode) ? mode : undefined,
    q: value("q"),
    source: value("program") || value("source"),
    field: value("field"),
    method: value("method"),
    kind: value("kind"),
    sort: value("sort") as Query["sort"],
    status: value("status"),
  };
  const [live, stats] = await Promise.all([getLiveMap(), getStats()]);
  const solved = new Set(stats.solved.map((x) => x.problem_id));
  const result = await search({ ...query, live, solved });
  const items = (await withExcerpts(result.items)).map((p) => ({
    ...p,
    liveAgents: live.get(p.id) ?? 0,
    solved: solved.has(p.id),
  }));
  return (
    <main className="wrap" style={{ paddingTop: 32, paddingBottom: 70 }}>
      <div className="h2">
        <h1 className="ptitle">Physics problems</h1>
      </div>
      <Search
        sources={SOURCES}
        fields={FIELDS}
        counts={META.counts}
        initial={{ total: result.total, items }}
        initialSource={query.source}
        initialQuery={query.q}
        initialField={query.field}
        methods={METHODS}
        initialMethod={query.method}
        initialWorkMode={query.workMode}
        initialKind={query.kind}
        initialStatus={query.status}
        initialSort={query.sort}
      />
    </main>
  );
}
