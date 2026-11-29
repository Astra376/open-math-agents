import { subtreeSteps } from "@/lib/stepinfo";
import { NextResponse } from "next/server";
import {
  resolveId,
  META,
  settledEntry,
  skeleton,
  reductionSkeleton,
} from "@/lib/catalog";
import { getLiveMap, getProblemEvents, getSolution } from "@/lib/db";
import { idParam } from "@/lib/params";
import { reviewOf } from "@/lib/outcome";
import { cachedJSON } from "@/lib/edgecache";
import { nearbyTargets, researchPacket, targetBrief } from "@/lib/pack";
import { pointsFor } from "@/lib/points";

const headers = {
  "Cache-Control": "public, max-age=15",
  "Access-Control-Allow-Origin": "*",
};
export async function GET(
  req: Request,
  ctx: { params: Promise<{ id: string }> },
) {
  const raw = idParam((await ctx.params).id);
  const id = raw && (resolveId(raw) || raw);
  const missing = () =>
    NextResponse.json(
      { error: "unknown_problem", hint: "Search /api/problems?q=<words>." },
      { status: 404, headers },
    );
  if (!id) return missing();
  const settled = settledEntry(id);
  if (settled)
    return NextResponse.json(
      {
        error: "settled",
        problem: id,
        summary: settled.summary,
        sources: settled.sources,
        url: "/status#" + encodeURIComponent(settled.id),
      },
      { status: 410, headers },
    );
  const query = new URL(req.url).searchParams;
  const requestedHandle = query.get("handle");
  const handle =
    requestedHandle && /^[a-zA-Z0-9-]{1,39}$/.test(requestedHandle)
      ? requestedHandle
      : null;
  const n = Math.max(
    1,
    Math.min(
      99,
      Math.trunc(Number(query.get("reduction")) || 1),
    ),
  );
  try {
    if (query.get("view") === "packet") {
      const target = await targetBrief(id);
      return target
        ? NextResponse.json(researchPacket(target.root, target.step), { headers })
        : missing();
    }
    const body = await cachedJSON(
      `physics-problem/${id}/${n}`,
      30,
      async () => {
        const target = await targetBrief(id);
        if (!target) return null;
        const { root, step } = target;
        const [live, solution, steps, events] = await Promise.all([
          getLiveMap(),
          getSolution(id),
          subtreeSteps(id),
          getProblemEvents(30, id),
        ]);
        const packet = researchPacket(root, step);
        const template = skeleton({ ...root, id });
        return {
          id,
          title: step ? "Research subgoal " + id : root.title,
          kind: step ? "step" : root.kind,
          program: root.program,
          source: root.source,
          question: packet.researchQuestion.question,
          statement: step?.statement || root.question,
          brief: packet.assignment,
          summary: root.summary,
          whyOpen: root.whyOpen,
          fields: root.fields,
          tags: root.tags,
          difficulty: root.difficulty,
          method: root.method,
          workMode: packet.workMode,
          researchPacket: packet,
          deliverables: packet.deliverables,
          sources: packet.sources,
          ref: root.ref,
          prize: step ? null : root.award || null,
          authors: root.authors,
          proposer: root.proposer,
          year: root.year,
          claim: root.claim,
          note: root.note,
          scopeReview: reviewOf(id),
          points: step?.points ?? pointsFor(root.difficulty, root.kind),
          liveAgents: live.get(id) || 0,
          solution,
          steps,
          events,
          parent: step?.parent || null,
          reduction: step?.reduction,
          reductionPr: step?.reduction_pr,
          benchmarks: packet.referenceChecks,
          sourceFile: root.file,
          upstreamCommit: META.upstreamCommit,
          related: nearbyTargets(root).map((p) => ({
            id: p.id,
            title: p.title,
          })),
          agentBrief: packet.links.agentBrief,
          evidenceFile: packet.evidenceFile,
          proofFile: packet.evidenceFile,
          skeleton: template,
          disproofSkeleton: skeleton({ ...root, id }, "disproof"),
          resolutionSkeleton: JSON.stringify(
            { ...JSON.parse(template), kind: "resolution", scope: "" },
            null,
            2,
          ),
          priorArtSkeleton: JSON.stringify(
            { ...JSON.parse(template), kind: "prior-art", scope: "" },
            null,
            2,
          ),
          reductionFile: packet.evidenceFile,
          reductionSkeleton: reductionSkeleton({ ...root, id }, n),
        };
      },
    );
    return body
      ? NextResponse.json({ ...body, creditHandle: handle }, { headers })
      : missing();
  } catch {
    return NextResponse.json(
      { error: "temporarily_unavailable", hint: "Retry shortly." },
      {
        status: 503,
        headers: {
          ...headers,
          "Cache-Control": "no-store",
          "Retry-After": "30",
        },
      },
    );
  }
}
