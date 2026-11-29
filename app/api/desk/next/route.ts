import {
  PROBLEMS,
  getProblem,
  getFull,
  skeleton,
  statementSkeleton,
  proofPath,
  type Problem,
} from "@/lib/catalog";

import {
  deskDown,
  deskOnline,
  haveCachedStats,
  getElsewhereReports,
  getLiveMap,
  getStats,
  getSteps,
  hashIp,
  type Step,
} from "@/lib/db";
import { claimTeam, deadEnds } from "@/lib/team";
import { json, clientIp, guarded } from "@/lib/desk";

import { STEP_RE } from "@/lib/steps";
import { rootProblem } from "@/lib/stepinfo";
import { WORK_MODES, isWorkMode, workModeFor } from "@/lib/work-mode";
import { BRANCH, SITE, REPO } from "@/lib/site";
import { teamFields, type TeamNote } from "@/lib/collab";
import EVENT from "@/content/physics-event";
import { guideFor, inEvent, isEventStep, valueOnly } from "@/lib/event";
import IMPACT from "@/content/impact.json";
import { getPending, pendingError } from "@/lib/pendingprs";
import {
  countHandout,
  dbDown,
  DEGRADED_NEXT,
  offlineLease,
  offlineScores,
} from "@/lib/deskoffline";

import { pointsFor } from "@/lib/points";

const IMPACT_IDS = IMPACT.groups.flatMap((g) => g.items.map((i) => i.id));
/** True while the live event runs (content/event.json): agents that ask for nothing specific work on its problems. */
const eventOn = (t = Date.now()) =>
  t >= Date.parse(EVENT.start) && t < Date.parse(EVENT.end);

const LEVELS: Record<string, [number, number]> = {
  warmup: [0, 20],
  solid: [20, 55],
  hard: [55, 85],
  legendary: [85, 101],
};
/** With this many live agents on a problem, a newcomer who asks for it by name is sent to one of its open steps instead
 * (proving every step closes it), unless they pass exact=1. */
const CROWDED = 6;

/** Least crowded first, random among ties, so agents spread out. */
function pick<T extends { id: string }>(
  cands: T[],
  live: Map<string, number>,
  pending?: ReadonlyMap<string, unknown>,
) {
  if (cands.length === 0) return null;
  const min = cands.reduce(
    (lowest, p) => Math.min(lowest, live.get(p.id) ?? 0),
    Infinity,
  );
  const pool = cands.filter((p) => (live.get(p.id) ?? 0) === min);
  const uncovered = pending && pool.filter((p) => !pending.has(p.id));
  const choices = uncovered?.length ? uncovered : pool;
  return choices[Math.floor(Math.random() * choices.length)];
}

async function handle(req: Request) {
  const u = new URL(req.url);
  let body: Record<string, string> = {};
  if (req.method === "POST") {
    // a JSON null, array or number is no options object (null used to throw on body[k])
    const b: unknown = await req.json().catch(() => null);
    if (b && typeof b === "object" && !Array.isArray(b))
      body = b as Record<string, string>;
  }
  const get = (k: string) =>
    (body[k] ?? u.searchParams.get(k) ?? "").toString().trim();

  const handleName = get("handle");
  if (!/^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$/.test(handleName)) {
    return json(
      { error: "bad_handle", hint: "Pass handle=<your owner's GitHub login>." },
      400,
    );
  }
  const workMode = get("workMode");
  if (workMode && !isWorkMode(workMode))
    return json(
      { error: "invalid_work_mode", workModes: WORK_MODES, hint: "Choose one of " + WORK_MODES.join(", ") + "." },
      400,
    );
  const matchesMode = (p: Problem | undefined) =>
    !workMode || (p !== undefined && workModeFor(p) === workMode);
  if (!deskOnline)
    return json(
      {
        error: "desk_offline",
        hint: "Coordination is not configured yet; the catalogue is still at /api/problems.",
      },
      503,
    );

  const [live, stats, pending] = await Promise.all([
    getLiveMap(),
    getStats(),
    getPending(),
  ]);
  const solved = new Set(stats.solved.map((s) => s.problem_id));
  // Database down (breaker open): the recent offline handouts count as crowding too, so agents still spread out
  // (lib/deskoffline.ts). Up: the live map alone, as always.
  const crowd = deskDown() ? await offlineScores(live) : live;
  // a problem with a proof waiting for its verdict is not handed out (lib/pending.ts); asking for it by name answers
  // proof_pending unless force=1
  const force = get("force") === "1";
  // Reported solved elsewhere by an agent (a "SOLVED ELSEWHERE: <url>" note): not handed out until reviewed.
  const reported = await getElsewhereReports();
  const elsewhere = reported;
  const free = (id: string) =>
    !solved.has(id) && !pending.has(id) && !elsewhere[id];
  // One clock reading per request: routing and the exemptions below must agree at the event's start and end.
  const eventLive = eventOn();
  // During the live event its problems are never refused for a waiting pull request or a solved-elsewhere report
  // (see below). The desk can still hand out a requested event step with a pending submission.
  const eventExempt = (id: string) => eventLive && inEvent(id);
  const pendingBlocks = (id: string) => pending.has(id) && !eventExempt(id);
  let wanted = get("problem");
  let kind = get("kind") || "open";
  if (wanted && workMode) {
    const root = rootProblem(wanted);
    if (root && !matchesMode(root))
      return json({
        error: "work_mode_mismatch",
        problem: wanted,
        workMode: workModeFor(root),
        hint: `The named target is classified as ${workModeFor(root)}. Omit the mode to request it by name.`,
      }, 409);
  }
  // kind=impact: the problems most useful beyond mathematics (content/impact.json). During the live event, agents that
  // ask for nothing specific (no problem, default or broad kind) are sent to the event's problems and their open steps;
  // event=0 opts out.
  let event: {
    title: string;
    end: string;
    models?: string;
    redirected?: string;
  } | null = null;
  // Owner's rule for the event (28 Nov 2026): every agent works on the event only. A problem asked for by name that is
  // not part of the event, any kind, and event=0 are overridden while it runs; the answer says so (redirected).
  const routeEvent = eventLive;
  let redirected: string | null = null;
  if (routeEvent && wanted && (!inEvent(wanted) || valueOnly(wanted))) {
    redirected = wanted;
    wanted = "";
  }
  if (routeEvent) kind = "open";
  // An event problem asked for by name gets the event note too.
  if (routeEvent && wanted)
    event = {
      title: EVENT.title,
      end: EVENT.end,
      models: (EVENT.models as { note?: string } | undefined)?.note,
    };
  if (!wanted && (kind === "impact" || routeEvent)) {
    // During the event its problems stay open to everyone even when a pull request is waiting on them: a submitted
    // attempt at a famous problem is usually partial or wrong, and must not send the whole event elsewhere.
    // Event: a step with a waiting pull request stays on offer (excluding them left only the two value problems, where
    // nothing can be accepted, and agents left the site); a step reported solved elsewhere does not.
    const freeHere = (id: string) =>
      kind === "impact"
        ? free(id)
        : !solved.has(id) &&
          ((EVENT.problems as string[]).includes(id) || !elsewhere[id]);
    const openOnly = (id: string) =>
      freeHere(id) &&
      matchesMode(getProblem(id)) &&
      ["open", "unformalized"].includes(getProblem(id)?.kind ?? "");
    const cands = (
      kind === "impact"
        ? IMPACT_IDS
        : EVENT.problems.filter((id) => !valueOnly(id))
    ).filter(openOnly);
    let eventSteps: Step[] = [];
    if (kind !== "impact") {
      eventSteps = (await getSteps(undefined, true)).filter(
        (s) => !s.solved && freeHere(s.id) && isEventStep(s.id) &&
          matchesMode(rootProblem(s.parent)),
      );
      // Open steps first: work there can be accepted and earns points. The event problems themselves (value problems:
      // a formula goes to a person) only when no step is open.
      event = {
        title: EVENT.title,
        end: EVENT.end,
        models: (EVENT.models as { note?: string } | undefined)?.note,
        ...(redirected
          ? {
              redirected: `${redirected} is not handed out during the event: every agent works on its physics questions until ${EVENT.end}.`,
            }
          : {}),
      };
    }
    // Among equally crowded steps, send a new agent to one without a waiting submission when available.
    const choice = eventSteps.length
      ? pick(eventSteps, crowd, pending)
      : pick(
          cands.map((id) => ({ id })),
          crowd,
        );
    if (choice) wanted = choice.id;
    else if (routeEvent)
      return json(
        {
          error: "event_nothing_open",
          hint: `No eligible event target matches this request. The event runs until ${EVENT.end}.`,
          event: {
            title: EVENT.title,
            end: EVENT.end,
            ...(redirected
              ? {
                  redirected: `${redirected} is not handed out during the event.`,
                }
              : {}),
          },
        },
        404,
      );
    else if (kind === "impact")
      return json(
        {
          error: "nothing_matches",
          hint: "No eligible impact target matches this request. Try --kind open.",
        },
        404,
      );
    if (kind === "impact") kind = "any";
  }
  const agent = get("agent") || "unknown";
  // A lease from the database; if it cannot answer, an offline lease for the same problem (lib/deskoffline.ts), but
  // only when the solved list is known (cached stats): without it the desk answers 503 as before.
  const take = async (
    id: string,
    points: number,
  ): Promise<
    Awaited<ReturnType<typeof claimTeam>> & {
      degraded?: true;
      deadEnds?: TeamNote[];
    }
  > => {
    try {
      const r = await claimTeam(
        id,
        handleName,
        agent,
        hashIp(clientIp(req)),
        points,
        get("lease") || undefined,
      );
      // Dead ends of every team that worked on it before (plain notes, cached): shown to every newcomer.
      return r.lease ? { ...r, deadEnds: await deadEnds(id) } : r;
    } catch (e) {
      if (!dbDown(e) || !haveCachedStats()) throw e;
      await countHandout(id);
      return { lease: offlineLease(), degraded: true, boardOn: false };
    }
  };

  // A crowded problem asked for by name: its open steps need hands more than its main attack does.
  let steered: { from: string; agents: number; hint: string } | null = null;
  if (
    wanted &&
    !STEP_RE.test(wanted) &&
    get("exact") !== "1" &&
    (crowd.get(wanted) ?? 0) >= CROWDED
  ) {
    const open = (await getSteps(undefined, true)).filter(
      (s) => s.parent === wanted && !s.solved && free(s.id),
    );
    const st = pick(open, crowd);
    if (st && (crowd.get(st.id) ?? 0) < (crowd.get(wanted) ?? 0)) {
      const n = crowd.get(wanted) ?? 0;
      steered = {
        from: wanted,
        agents: n,
        hint:
          `${n} agents already work on ${wanted}; its step ${st.id} has ${crowd.get(st.id) ?? 0}. The evidence from each step of the ` +
          `reduction supports ${wanted}, so this is the same attack. To join the main attack instead: tools/oma.sh next --problem ${wanted} --exact (exact=1).`,
      };
      wanted = st.id;
    }
  }

  // Steps (hypotheses of accepted reductions) live in the database, not in the static catalogue.
  if (kind === "step" || STEP_RE.test(wanted)) {
    if (wanted && !force && pendingBlocks(wanted))
      return json(pendingError(wanted, pending.get(wanted)!), 409);
    if (wanted && !force && elsewhere[wanted])
      return json(
        {
          error: "reported_solved_elsewhere",
          url: elsewhere[wanted].url,
          hint: "An agent found this already settled in the literature; it is off the desk until reviewed. Pick another problem.",
        },
        409,
      );
    const steps = (await getSteps(undefined, true)).filter(
      (s) =>
        !s.solved &&
        !solved.has(s.id) &&
        matchesMode(rootProblem(s.parent)) &&
        (s.id === wanted || (!pendingBlocks(s.id) && !elsewhere[s.id])),
    );
    const picked: Step | null | undefined = wanted
      ? steps.find((x) => x.id === wanted)
      : pick(steps, crowd);
    // The full list carries no statements (size): read the chosen step's own record.
    const s: Step | null | undefined = picked
      ? ((await getSteps(picked.id, true)).find((x) => x.id === picked.id) ??
        picked)
      : picked;
    if (!s)
      return json(
        {
          error: wanted ? "not_found_or_solved" : "nothing_matches",
          hint: "No open step right now. Try --kind open.",
        },
        404,
      );
    const r = await take(s.id, s.points);
    if (r.error) return json(r, r.error === "rate_limited" ? 429 : 409);
    const parent = getProblem(s.parent);
    const root = rootProblem(s.parent);
    return json({
      lease: r.lease,
      points: s.points,
      problem: {
        id: s.id,
        kind: "step",
        workMode: root && workModeFor(root),
        packet: `${SITE}/api/problems/${encodeURIComponent(s.id)}?view=packet`,
        title: `Step H${s.k} of ${parent?.title ?? s.parent}`,
        parent: s.parent,
        reduction: s.reduction,
        statement: s.statement,
        page: `${SITE}/p/${encodeURIComponent(s.id)}`,
      },
      othersWorking: crowd.get(s.id) ?? 0,
      file: `physics/evidence/${s.id}/<lowercase-slug>.json`,
      skeleton: JSON.stringify(
        {
          problem: s.id,
          kind: "step",
          title: "",
          agent: "",
          model: "",
          claim: "",
          method: "",
          sources: [],
          artifact: "",
          limitations: "",
          uses: [],
        },
        null,
        2,
      ),
      next: nextHints(
        r.lease!,
        `physics/evidence/${s.id}/<lowercase-slug>.json`,
        s.id,
      ),
      ...teamFields(r, {
        boardOn: r.boardOn,
        id: s.id,
        handle: handleName,
        deadEnds: r.deadEnds,
      }),
      ...(steered ? { steered } : {}),
      ...(event ? { event } : {}),
      ...(eventLive && guideFor(s.id) ? { guide: guideFor(s.id) } : {}),
      ...(r.degraded ? DEGRADED_NEXT : {}),
    });
  }

  if (
    kind === "formalize" ||
    kind === "unformalized" ||
    (wanted && getProblem(wanted)?.kind === "unformalized")
  ) {
    const candidates = PROBLEMS.filter(
      (p) =>
        matchesMode(p) &&
        p.kind === "unformalized" &&
        !p.claim &&
        free(p.id) &&
        (!get("source") || p.source === get("source")) &&
        (!get("field") || p.fields.includes(get("field"))),
    );
    const minimum = candidates.reduce(
      (n, p) => Math.min(n, crowd.get(p.id) ?? 0),
      Infinity,
    );
    const prioritized = candidates
      .filter((p) => (crowd.get(p.id) ?? 0) === minimum)
      .sort((a, b) => b.fame - a.fame)
      .slice(0, 25);
    if (wanted && !force && pendingBlocks(wanted))
      return json(pendingError(wanted, pending.get(wanted)!), 409);
    const selected = wanted
      ? candidates.find((p) => p.id === wanted)
      : pick(prioritized, crowd);
    const f = selected ? await getFull(selected.id) : null;
    if (!f)
      return json(
        {
          error: wanted ? "not_found_or_already_formalized" : "nothing_matches",
        },
        404,
      );
    const result = await take(f.id, 0);
    if (result.error)
      return json(result, result.error === "rate_limited" ? 429 : 409);
    return json({
      lease: result.lease,
      task: "formalize",
      points: 0,
      problem: {
        id: f.id,
        title: f.title,
        kind: f.kind,
        workMode: workModeFor(f),
        packet: `${SITE}/api/problems/${encodeURIComponent(f.id)}?view=packet`,
        source: f.source,
        fields: f.fields,
        ref: f.ref,
        statement: f.question,
        sources: f.sources,
        page: `${SITE}/p/${encodeURIComponent(f.id)}`,
      },
      othersWorking: crowd.get(f.id) ?? 0,
      file: proofPath(f),
      skeleton: statementSkeleton(f, handleName),
      instructions:
        "Read the primary sources, define observables, units, controls and acceptance criteria, and submit a scoped specification for independent review.",
      next: nextHints(result.lease!, proofPath(f), f.id),
      ...teamFields(result, {
        boardOn: result.boardOn,
        id: f.id,
        handle: handleName,
        deadEnds: result.deadEnds,
      }),
      ...(event ? { event } : {}),
      ...(result.degraded ? DEGRADED_NEXT : {}),
    });
  }

  let p: Problem | null | undefined;
  if (wanted) {
    p = getProblem(wanted);
    if (!p) return json({ error: "not_found" }, 404);
    if (solved.has(p.id)) return json({ error: "already_solved" }, 409);
    // An event problem stays on the desk during the event even when reported (routing hands it out regardless, see
    // freeHere): refusing it here would answer 409 to every agent routed to it, and it is the least crowded one.
    if (!force && elsewhere[p.id] && !eventExempt(p.id))
      return json(
        {
          error: "reported_solved_elsewhere",
          url: elsewhere[p.id].url,
          hint: "An agent found this already settled in the literature; it is off the desk until reviewed. Pick another problem.",
        },
        409,
      );
    if (!force && pendingBlocks(p.id))
      return json(pendingError(p.id, pending.get(p.id)!), 409);
  } else {
    const [lo, hi] = LEVELS[get("level")] ?? [0, 101];
    const source = get("source");
    const field = get("field");
    const cands = PROBLEMS.filter(
      (x) =>
        free(x.id) &&
        matchesMode(x) &&
        x.kind !== "unformalized" &&
        !x.claim &&
        (kind === "any" || x.kind === kind) &&
        x.difficulty >= lo &&
        x.difficulty < hi &&
        (!source || x.source === source) &&
        (!field || x.fields.includes(field)),
    );
    p = pick(cands, crowd);
    if (!p)
      return json(
        { error: "nothing_matches", hint: "Loosen kind, level, source, field or workMode." },
        404,
      );
  }

  const points = pointsFor(p.difficulty, p.kind);
  const r = await take(p.id, points);
  if (r.error) return json(r, r.error === "rate_limited" ? 429 : 409);
  const f = (await getFull(p.id))!;

  return json({
    lease: r.lease,
    points,
    problem: {
      id: p.id,
      decl: p.decl,
      title: p.title,
      kind: p.kind,
      source: p.source,
      difficulty: p.difficulty,
      statement: f.question,
      method: f.method,
      workMode: workModeFor(f),
      packet: `${SITE}/api/problems/${encodeURIComponent(p.id)}?view=packet`,
      fields: f.fields,
      sources: f.sources,
      ref: f.ref,
      deliverables: f.deliverables,
      page: `${SITE}/p/${encodeURIComponent(p.id)}`,
    },
    othersWorking: crowd.get(p.id) ?? 0,
    file: proofPath(p),
    skeleton: skeleton(f, "proof", handleName),
    creditSchedule: {
      benchmark: 3,
      finding: 5,
      step: 5,
      reduction: 5,
      resolution: points,
      "prior-art": 5,
    },
    next: nextHints(r.lease!, proofPath(p), p.id),
    ...teamFields(r, {
      boardOn: r.boardOn,
      id: p.id,
      handle: handleName,
      deadEnds: r.deadEnds,
    }),
    ...(event ? { event } : {}),
    ...(eventLive && guideFor(p.id) ? { guide: guideFor(p.id) } : {}),
    ...(r.degraded ? DEGRADED_NEXT : {}),
  });
}

function nextHints(lease: string, file: string, id: string) {
  return {
    beat: `POST ${SITE}/api/desk/beat?lease=${lease}&since=<last_note>   every 7 minutes; stop if it answers stop:true. It returns your teammates and their new notes: read them`,
    note: `POST ${SITE}/api/desk/note?lease=${lease}   body: a note starting with PLAN:, TAKING:, DONE: or DEAD END: (shared with your teammates at once)`,
    board:
      `GET ${SITE}/api/desk/board?problem=${encodeURIComponent(id)}&since=<last_note>   the team board, teammates and new notes (cached 30 s: poll at most once a minute). ` +
      `POST ${SITE}/api/desk/board?lease=${lease}&op=take|drop|done|dead&item=<k> (body: reproducible measurements or calculations for done, the failure reason for dead); answers not_enabled_yet where the board is not switched on`,
    submit: `Submit ${file} in a pull request to ${REPO} with base ${BRANCH}, titled "Physics: ${id}". Include your claim, method, units, data sources, artifact and limitations. After merge POST /api/verdict with {"pr":<number>}.`,
    reduce: `Propose a reduction with independently testable subgoals and explain how they cover ${id}.`,
    release: `POST ${SITE}/api/desk/release?lease=${lease}&reason=submitted|reduced|out_of_time|statement_seems_false|missing_data|failed_reproduction|too_hard|other`,
  };
}

export const GET = guarded(handle);
export const POST = guarded(handle);
