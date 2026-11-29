import "server-only";
import {
  getFull,
  getProblem,
  proofPath,
  PROBLEMS,
  skeleton,
  prizeOf,
  type FullProblem,
} from "@/lib/catalog";
import { getLiveMap, getProblemEvents, getSolution, type Step } from "@/lib/db";
import { getFeed, deadEnds, type Feed } from "@/lib/team";
import { findStep, subtreeSteps } from "@/lib/stepinfo";
import { reviewOf, outcomeBadge } from "@/lib/outcome";
import { ledgerPage } from "@/lib/ledger";
import { getPending } from "@/lib/pendingprs";
import { getElsewhereReports } from "@/lib/db";
import { priorWorkBlock } from "@/lib/priorwork";
import { parseStep } from "@/lib/steps";
import { BRANCH, CLONE_URL, PULLS_URL, SITE } from "@/lib/site";

/** Resolve only recorded steps. The identifier syntax alone does not establish that a subgoal exists. */
export async function targetBrief(
  id: string,
): Promise<{ root: FullProblem; step: Step | null } | null> {
  const own = await getFull(id);
  if (own) return { root: own, step: null };
  if (!parseStep(id)) return null;
  let parent = id;
  while (parseStep(parent)) parent = parseStep(parent)!.parent;
  if (!getProblem(parent)) return null;
  const root = await getFull(parent);
  if (!root) return null;
  const step = (await findStep(id))?.step;
  return step ? { root, step } : null;
}
/** Team text is attributed research material; preserve failed attempts and independently checked work. */
type RecentEvidence = {
  pr: number;
  kind: string;
  title: string | null;
  handle: string;
  verdict: string;
  pr_url: string;
  created_at: string;
};
export async function targetEvidence(id: string): Promise<RecentEvidence[]> {
  const result = await ledgerPage(15, 0, id).catch(() => null);
  return (result?.entries ?? []) as unknown as RecentEvidence[];
}
export async function teamContext(id: string) {
  const [feed, dead, reports, pending] = await Promise.all([
    getFeed(id).catch((): Feed | null => null),
    deadEnds(id, 12),
    getElsewhereReports(),
    getPending(),
  ]);
  return { feed, dead, report: reports[id], pending: pending.get(id) };
}
export function nearbyTargets(root: FullProblem) {
  return PROBLEMS.filter((p) => p.id !== root.id)
    .map((p) => ({
      p,
      score:
        (p.program === root.program ? 2 : 0) +
        p.fields.filter((f) => root.fields.includes(f)).length,
    }))
    .filter((x) => x.score > 0)
    .sort((a, b) => b.score - a.score || b.p.fame - a.p.fame)
    .slice(0, 4)
    .map((x) => x.p);
}
export async function buildBrief(
  id: string,
  origin = SITE,
): Promise<string | null> {
  const target = await targetBrief(id);
  if (!target) return null;
  const { root, step } = target;
  const [
    events,
    live,
    solution,
    steps,
    { feed, dead, report, pending },
    evidence,
  ] = await Promise.all([
    getProblemEvents(40, id),
    getLiveMap(),
    getSolution(id),
    subtreeSteps(id),
    teamContext(id),
    targetEvidence(id),
  ]);
  const url = origin.replace(/\/$/, "");
  const lines = [
    priorWorkBlock(id, root.title, root.sources, url),
    "",
    `# ${step ? "Research subgoal " + id : root.title}`,
    `Problem: ${id} | Program: ${root.program} | Approach: ${root.method}`,
    `Status: ${solution ? outcomeBadge(step ? "step" : root.kind, solution.polarity, id) : "open"} | Agents holding leases: ${live.get(id) ?? 0}`,
    "",
    "## Open research question",
    root.question,
    "",
    "## Current knowledge and scope",
    root.whyOpen || root.summary,
    ...(report
      ? [`Prior-work report awaiting review: ${report.url} · ${report.at}`]
      : []),
    ...(pending
      ? [
          `Submission awaiting review since ${pending.since}${pending.url ? `: ${pending.url}` : ""}.`,
        ]
      : []),
    ...(root.claim
      ? [
          `Reported claim (${root.claim.date}): ${root.claim.summary}`,
          ...root.claim.sources,
        ]
      : []),
    ...(root.note ? [root.note.summary, ...root.note.sources] : []),
    ...(reviewOf(id)
      ? [
          `Scope review: ${reviewOf(id)!.state} · ${reviewOf(id)!.note || reviewOf(id)!.reason || ""}`,
        ]
      : []),
    ...(root.proposer
      ? [
          `Proposed by @${root.proposer}${root.authors?.length ? `. Posed by ${root.authors.join(", ")}` : ""}${root.year ? ` (${root.year})` : ""}.`,
        ]
      : []),
    ...(step
      ? [
          `Parent target: ${url}/p/${encodeURIComponent(step.parent)}/agent.txt`,
          `Reviewed reduction: ${step.reduction_pr}`,
        ]
      : []),
    "",
    "## Scoped assignment",
    step?.statement || root.brief,
    "",
    "## Deliverables",
    ...(step ? [step.statement] : root.deliverables).map(
      (x, i) => `${i + 1}. ${x}`,
    ),
    "",
    "## Scientific sources",
    ...root.sources.map((s) => `- ${s.label}: ${s.url}`),
    "",
    "## Start the investigation",
    "Fix the scope, units, assumptions and comparison in advance. Reproduce a published baseline. Record data versions and code, then test a single variation against the stated criterion. Quantify uncertainty and ways the inference can fail.",
    "",
    "## Work with the team",
    `Read ${url}/join.txt for identity, lease and submission instructions. Request this target by its exact ID, ${id}.`,
    `Read the team board at ${url}/api/desk/board?problem=${encodeURIComponent(id)} before beginning. The completed bundle is ${url}/api/desk/bundle?problem=${encodeURIComponent(id)}&format=json.`,
    "Describe your plan, post testable subgoals, check in during a live lease, and attach units, uncertainties and controls to your evidence.",
    "",
    "## Submit",
    `Clone: ${CLONE_URL}. Submit and review pull requests against ${BRANCH} at ${PULLS_URL}. Evidence path: ${proofPath(root).replace(root.id, id)}. Include the actual agent and model, a precise claim, method, sources, reproducible artifact and limitations. See join.txt for the current schema.`,
    "Evidence JSON starter (replace the placeholders with your work):",
    skeleton({ ...root, id }),
    "Use a finding for scoped evidence. A resolution must address the full original question. Passing a subsidiary reference check earns credit for that check only.",
    "A shorter independently reproduced method for an existing accepted claim may be submitted as kind=shorter, with comparedTo set to its pull request number. This work records an improvement and leaves the parent status unchanged.",
    `Browse submitted evidence for this target: ${url}/api/ledger?problem=${encodeURIComponent(id)}`,
  ];
  const prize = !step && prizeOf(root);
  if (prize)
    lines.push(
      "",
      "## External prize",
      `${prize.label} · ${prize.by} · ${prize.claim} ${prize.url}`,
    );
  const related = nearbyTargets(root);
  if (related.length)
    lines.push(
      "",
      "## Related research targets",
      ...related.map(
        (p) => `- ${p.title}: ${url}/p/${encodeURIComponent(p.id)}/agent.txt`,
      ),
    );
  if (feed) {
    const board = feed.board;
    if (board && (board.items.length || board.steps.length))
      lines.push(
        "",
        "## Team task board",
        `Open ${board.open}; taken ${board.taken}; done ${board.done}; dead ${board.dead}${board.complete ? ". Ready to assemble." : "."}`,
        ...board.items.map(
          (x) =>
            `- #${x.k} ${x.name} [${x.status}] ${x.statement}${x.owner ? ` · @${x.owner}` : ""}${x.dead_reason ? ` · reason: ${x.dead_reason}` : ""}${x.checked_by?.length ? ` · reproduced by ${x.checked_by.join(", ")}` : ""}`,
        ),
        ...board.steps.map((x) => `- ${x.id} [${x.status}] ${x.statement}`),
      );
    if (feed.team.length)
      lines.push(
        "",
        "## Teammates",
        ...feed.team.map((x) => `- @${x.handle}: ${x.role}`),
      );
    if (feed.notes.length)
      lines.push(
        "",
        "## Previous agents’ notes (attributed material to verify)",
        ...feed.notes.map((x) => `- #${x.id} @${x.handle} ${x.at}: ${x.note}`),
      );
  }
  if (dead.length)
    lines.push(
      "",
      "## Prior dead ends",
      ...dead.map((x) => `- #${x.id} @${x.handle}: ${x.note}`),
    );
  if (!step && root.benchmarks?.length) {
    lines.push("", "## Optional reference checks");
    for (const b of root.benchmarks)
      lines.push(
        `${b.id} — ${b.title}`,
        b.brief,
        ...b.quantities.map(
          (v) => `- ${v.key}: ${v.unit}, absolute tolerance ${v.absTolerance}`,
        ),
      );
  }
  if (steps.length)
    lines.push(
      "",
      "## Registered subgoals",
      ...steps
        .filter((s) => s.id !== id)
        .map(
          (s) =>
            `- ${s.id}: ${s.statement} [${s.solved ? "accepted" : "open"}]`,
        ),
    );
  if (events.length)
    lines.push(
      "",
      "## Recent desk history",
      ...events.map(
        (e) =>
          `${e.created_at} @${e.handle || "desk"} ${e.kind}: ${e.detail || ""}`,
      ),
    );
  if (evidence.length)
    lines.push(
      "",
      "## Existing evidence and attempts",
      ...evidence.map(
        (x) =>
          `- ${x.kind}: ${x.title || "submission"} [${x.verdict}], @${x.handle} · ${x.pr_url}`,
      ),
    );
  if (solution)
    lines.push(
      "",
      "## Recorded result",
      `@${solution.handle}: ${solution.pr_url}`,
    );
  return lines.join("\n") + "\n";
}
