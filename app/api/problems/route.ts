import { shownSolved } from "@/lib/outcome";
import { NextRequest, NextResponse } from "next/server";
import { META, search, toCard, getFullMany } from "@/lib/catalog";
import { deskDown, deskOnline, getElsewhereReports, getLiveMap, getStats, haveCachedStats } from "@/lib/db";
import { getPending } from "@/lib/pendingprs";
import { cachedJSON } from "@/lib/edgecache";
import { WORK_MODES, isWorkMode } from "@/lib/work-mode";

export async function GET(req: NextRequest) {
  const sp = new URLSearchParams(
    [...req.nextUrl.searchParams].sort(([a], [b]) =>
      a < b ? -1 : a > b ? 1 : 0,
    ),
  );
  if (sp.has("available") && !["0", "1", ""].includes(sp.get("available")!))
    return NextResponse.json(
      { error: "invalid_available", hint: "Use available=1 to check current eligibility or available=0 to browse." },
      { status: 400, headers: { "Access-Control-Allow-Origin": "*" } },
    );
  const mode = sp.get("workMode")?.trim();
  if (mode && !isWorkMode(mode))
    return NextResponse.json(
      { error: "invalid_work_mode", workModes: WORK_MODES },
      { status: 400, headers: { "Access-Control-Allow-Origin": "*" } },
    );
  // The same query is answered from the cache for 30 s (agents repeat the same searches): no scan, no D1 read.
  let body: Awaited<ReturnType<typeof compute>>;
  try {
    body = await cachedJSON(`problems?${sp}`, 30, () => compute(sp));
  } catch (e) {
    console.error("api/problems", String(sp), e);
    return NextResponse.json(
      sp.get("available") === "1"
        ? { error: "availability_unknown", hint: "Retry in a minute for current availability, or browse the catalogue with available=0." }
        : { error: "temporarily_unavailable", hint: "Retry in a minute." },
      {
        status: 503,
        headers: { "Retry-After": "60", "Access-Control-Allow-Origin": "*" },
      },
    );
  }
  return NextResponse.json(body, {
    headers: {
      // max-age: the same search repeated by the same visitor within a minute is answered by the browser.
      "Cache-Control": "public, max-age=60",
      "Access-Control-Allow-Origin": "*",
    },
  });
}

async function compute(sp: URLSearchParams) {
  const available = sp.get("available") === "1";
  const sort = (sp.get("sort") ?? (available ? "least-busy" : undefined)) as
    | "relevance"
    | "famous"
    | "hardest"
    | "easiest"
    | "prize"
    | "active"
    | "least-busy"
    | undefined;
  const [live, stats, pending, elsewhere] = await Promise.all([
    getLiveMap(),
    getStats(),
    available ? getPending({ requireFresh: true }) : null,
    available ? getElsewhereReports() : null,
  ]);
  if (available && (!deskOnline || deskDown() || !haveCachedStats()))
    throw Error("Current desk availability is unavailable.");
  const solved = new Set(stats.solved.map((s) => s.problem_id));
  const { total, items } = await search({
    q: sp.get("q") ?? undefined,
    kind:
      sp.get("kind") ??
      (["open", "known", "warmup", "unformalized"].includes(
        sp.get("status") || "",
      )
        ? sp.get("status")!
        : undefined),
    status: sp.get("status") ?? undefined,
    method: sp.get("method") ?? undefined,
    workMode: sp.get("workMode")?.trim(),
    source: sp.get("source") ?? sp.get("program") ?? undefined,
    field: sp.get("field") ?? undefined,
    sort,
    limit: Number(sp.get("limit") ?? 30),
    offset: Number(sp.get("offset") ?? 0),
    live,
    solved,
    hideSolved: available || sp.get("unsolved") === "1",
    unavailable: pending && elsewhere
      ? new Set([...pending.keys(), ...Object.keys(elsewhere)])
      : undefined,
  });
  const full = sp.get("full") === "1";
  const details = full
    ? new Map((await getFullMany(items.map((p) => p.id))).map((p) => [p.id, p]))
    : null;
  return {
    total,
    ...(available ? { availabilityCheckedAt: new Date().toISOString() } : {}),
    workModes: WORK_MODES,
    upstream: { repo: META.upstream, commit: META.upstreamCommit },
    items: items.map((p) => ({
      ...toCard(p),
      ...(details ? details.get(p.id) : {}),
      liveAgents: live.get(p.id) ?? 0,
      solved: shownSolved(solved, p.kind, p.id),
    })),
  };
}
