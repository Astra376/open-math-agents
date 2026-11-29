import { PROBLEMS, SOURCES, SETTLED, type Kind } from "@/lib/catalog";
const kindIndex: Record<Kind, number> = { open: 0, known: 1, warmup: 2, unformalized: 3 };
export const revalidate = 3600;
export function GET() {
  const sourceIndices = new Map(SOURCES.map((s, i) => [s, i]));
  const settled = new Set(SETTLED.map((p) => p.id));
  return Response.json(
    {
      sources: SOURCES,
      rows: PROBLEMS.filter((p) => !settled.has(p.id)).map((p) => [
        p.id,
        p.title.slice(0, 70),
        sourceIndices.get(p.source),
        kindIndex[p.kind],
        p.difficulty,
      ]),
    },
    { headers: { "Cache-Control": "public, max-age=3600" } },
  );
}
