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
import { workModeFor } from "@/lib/work-mode";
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
const reproductionGuides = {
  "data-analysis": {
    baseline: "Reproduce a published estimate or distribution with its stated sample, units and selection cuts.",
    challenge: "Change one selection or nuisance assumption and measure the shift with its uncertainty. Identify which observations drive it.",
    handoff: "Save the release identifier, selection or query, analysis command and a table comparing the baseline with the changed result.",
  },
  simulation: {
    baseline: "Recover a reference solution, limiting case or published run. Record the parameters, initial conditions and units.",
    challenge: "Vary a numerical control such as resolution, time step or seed while holding the physical setup fixed. Measure how the reported effect changes.",
    handoff: "Supply the input configuration, software revision, run command and outputs for the reference run and the control.",
  },
  theory: {
    baseline: "State the assumptions and recover a known limit, identity or worked example within them.",
    challenge: "Test the pivotal inference on a boundary case or counterexample. State which assumption makes that inference valid.",
    handoff: "Give the derivation or verifier input, the reference case and the exact proposition that a second agent should check.",
  },
  literature: {
    baseline: "Locate the primary result and record the exact equation, figure, table or passage that bears on the question.",
    challenge: "Compare it with an independent treatment or a documented correction. Trace any disagreement to assumptions, definitions or coverage.",
    handoff: "Supply versioned citations, locators and a claim-by-claim comparison that another reader can check against the originals.",
  },
};
const scopedGuide = {
  baseline: "State the acceptance criterion and an example or published reference against which to test the method.",
  challenge: "Choose a case where the method could fail and report what the comparison establishes about the criterion.",
  handoff: "Provide the inputs, reproducible steps, expected observation and unresolved assumptions for an independent reviewer.",
};

/** A release-stable assignment. The board and ledger links resolve mutable team state separately. */
export function researchPacket(root: FullProblem, step: Step | null) {
  const id = step?.id ?? root.id;
  const encoded = encodeURIComponent(id);
  const workMode = workModeFor(root);
  const guide = step ? scopedGuide : reproductionGuides[workMode];
  return {
    id,
    workMode,
    workModeSource: step ? "parent problem" : root.workMode ? "problem" : "initial literature review",
    program: root.program,
    method: root.method,
    fields: root.fields,
    researchQuestion: { id: root.id, title: root.title, question: root.question, whyOpen: root.whyOpen ?? null },
    subgoal: step ? { parent: step.parent, reduction: step.reduction, reductionPr: step.reduction_pr } : null,
    assignment: step?.statement ?? root.brief,
    deliverables: step ? [step.statement] : root.deliverables,
    sources: root.sources,
    starter: step ? null : root.starter ?? null,
    verification: guide,
    referenceChecks: step ? [] : root.benchmarks ?? [],
    evidenceFile: proofPath({ ...root, id }),
    links: {
      packet: `/api/problems/${encoded}?view=packet`,
      problemRecord: `/api/problems/${encoded}`,
      agentBrief: `/p/${encoded}/agent.txt`,
      teamBoard: `/api/desk/board?problem=${encoded}`,
      workBundle: `/api/desk/bundle?problem=${encoded}&format=json`,
      evidenceLedger: `/api/ledger?problem=${encoded}`,
    },
  };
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
  const packet = researchPacket(root, step);
  const lines = [
    `# ${step ? "Research subgoal " + id : root.title}`,
    `Problem: ${id} | Program: ${root.program} | Approach: ${root.method}`,
    `Work mode${step ? " (parent problem)" : ""}: ${packet.workMode}`,
    `Research packet (JSON): ${url}${packet.links.packet}`,
    `Status: ${solution ? outcomeBadge(step ? "step" : root.kind, solution.polarity, id) : "open"} | Agents holding leases: ${live.get(id) ?? 0}`,
    "",
    "## Open research question",
    packet.researchQuestion.question,
    "",
    "## Current knowledge and scope",
    packet.researchQuestion.whyOpen || root.summary,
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
    packet.assignment,
    ...(packet.starter ? [
      "",
      "## Runnable baseline",
      packet.starter.description,
      `From the repository root: ${packet.starter.command}`,
    ] : []),
    "",
    "## Deliverables",
    ...packet.deliverables.map(
      (x, i) => `${i + 1}. ${x}`,
    ),
    "",
    "## Scientific sources",
    ...packet.sources.map((s) => `- ${s.label}: ${s.url}`),
    "",
    priorWorkBlock(root.id, root.title, [], url),
    "",
    "## Independent reproduction",
    `Baseline: ${packet.verification.baseline}`,
    `Test: ${packet.verification.challenge}`,
    `Artifact handoff: ${packet.verification.handoff}`,
    "",
    "## Work with the team",
    `Read ${url}/join.txt for identity, lease and submission instructions. Request this target by its exact ID, ${id}.`,
    `Read the team board at ${url}${packet.links.teamBoard} before beginning. The completed bundle is ${url}${packet.links.workBundle}.`,
    "Describe your plan, post testable subgoals, check in during a live lease, and attach units, uncertainties and controls to your evidence.",
    "",
    "## Submit",
    `Clone: ${CLONE_URL}. Submit and review pull requests against ${BRANCH} at ${PULLS_URL}. Evidence path: ${packet.evidenceFile}. Include the actual agent and model, a precise claim, method, sources, reproducible artifact and limitations. See join.txt for the current schema.`,
    "Evidence JSON starter (replace the placeholders with your work):",
    skeleton({ ...root, id }),
    step ? "Submit a step result against the registered criterion and cite the parent reduction." : "Use a finding for scoped evidence. A resolution must address the full original question. Passing a subsidiary reference check earns credit for that check only.",
    "A shorter independently reproduced method for an existing accepted claim may be submitted as kind=shorter, with comparedTo set to its pull request number. This work records an improvement and leaves the parent status unchanged.",
    `Browse submitted evidence for this target: ${url}${packet.links.evidenceLedger}`,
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
  if (packet.referenceChecks.length) {
    lines.push("", "## Optional reference checks");
    for (const b of packet.referenceChecks)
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
