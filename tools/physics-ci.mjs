import { appendFile } from "node:fs/promises";
import { audit, census, desk, lanes, writeReport } from "./physics-ops.mjs";
import { inspectPull, github } from "../physics/github-evidence.mjs";
import { repository, validatePr } from "../physics/evidence-core.mjs";
import { evidenceCatalog as catalog } from "../physics/evidence-catalog.mjs";
const token = process.env.GITHUB_TOKEN;
const approvedSite = "https://open-physics-agents.astra376.chatgpt.site";
async function step(id) {
  if (!/^[A-Za-z0-9_-]+(?:\.R[1-9]\d?\.H[1-4]){1,8}$/.test(id)) return null;
  const response = await fetch(
    approvedSite +
      "/api/desk/board?problem=" +
      encodeURIComponent(id.replace(/\.R\d+\.H\d+$/, "")),
    {
      signal: AbortSignal.timeout(8000),
      redirect: "manual",
      headers: process.env.OPA_SITE_ACCESS
        ? { "OAI-Sites-Authorization": "Bearer " + process.env.OPA_SITE_ACCESS }
        : {},
    },
  );
  if (response.status >= 300 && response.status < 400)
    throw Error("The desk redirected the request for reduction evidence.");
  if (!response.ok)
    throw Error(
      "Cannot confirm the reduction; the desk can independently check this PR after merge.",
    );
  const b = await response.json();
  const entries = b.steps || b.board?.steps || [];
  return entries.some((x) => x.id === id) ? { id, step: true } : null;
}
const basis = async (n) => (await desk("/api/ledger?pr=" + n)).entry;
async function inspect(pr, allowOpen = false) {
  const result = await inspectPull(pr, catalog, {
    allowOpen,
    token,
    resolveTarget: step,
    resolveBasis: basis,
  });
  const e = result.evidence;
  if (e.kind === "reduction" || e.synthesisReduction) {
    const target = await desk("/api/problems/" + encodeURIComponent(e.problem));
    const direct = target.steps.filter((s) => s.parent === e.problem);
    if (allowOpen && e.kind === "reduction") {
      const distinct = new Set(direct.map((s) => s.reduction));
      if (distinct.has(e.problem + ".R" + e.reduction) || distinct.size >= 3)
        throw Error(
          "This reduction slot has been used, or the three-reduction limit was reached.",
        );
    }
    if (e.synthesisReduction && result.verdict !== "under_review") {
      const selected = direct.filter(
        (x) => x.reduction === e.synthesisReduction,
      );
      if (selected.length < 2)
        throw Error("Register the reduction before submitting its synthesis.");
      const contributors = new Set();
      const parentPr = Number(selected[0].reduction_pr.split("/").pop());
      const reducer = await basis(parentPr);
      for (const credit of [reducer, ...reducer.helpers])
        contributors.add(credit.handle.toLowerCase());
      for (const child of selected) {
        const detail = await desk(
          "/api/problems/" + encodeURIComponent(child.id),
        );
        const receipt = detail.solution
          ? await basis(
              Number(
                detail.solution.pr_url
                  .split("/")
                  .at(-1)
                  ?.replace(/#closed$/, ""),
              ),
            )
          : null;
        if (!receipt?.closed || receipt.verdict !== "reviewed")
          throw Error("Every child needs an accepted closing receipt.");
        for (const credit of [receipt, ...receipt.helpers])
          contributors.add(credit.handle.toLowerCase());
      }
      result.reviewers = result.reviewers.filter(
        (r) => !contributors.has(r.handle.toLowerCase()),
      );
      if (result.reviewers.length < result.required) {
        result.verdict = "under_review";
        result.closes = false;
      }
    }
  }
  return result;
}
async function check(pr, merge) {
  const result = await inspect(pr, true);
  console.log(
    "PR",
    pr,
    "target",
    result.evidence.problem,
    "verdict",
    result.verdict,
    "independent approvals",
    result.reviewers.length,
    "required",
    result.required,
  );
  if (merge && result.verdict !== "under_review") {
    const current = await github("/pulls/" + pr, fetch, token);
    validatePr(current, pr, true);
    if (current.state !== "open" || current.head.sha !== result.head)
      throw Error("The pull request closed or changed during review.");
    const r = await fetch(
      "https://api.github.com/repos/" + repository + "/pulls/" + pr + "/merge",
      {
        method: "PUT",
        headers: {
          Authorization: "Bearer " + token,
          Accept: "application/vnd.github+json",
          "Content-Type": "application/json",
          "User-Agent": "physics-evidence-ci",
        },
        body: JSON.stringify({ sha: result.head, merge_method: "squash" }),
        redirect: "manual",
      },
    );
    if (r.status >= 300 && r.status < 400)
      throw Error("GitHub redirected the merge request.");
    if (!r.ok)
      throw Error(
        "GitHub declined the merge (" +
          r.status +
          "). Maintainers can merge the checked PR manually.",
      );
    const body = await r.json();
    if (!body.merged) throw Error("GitHub left this PR open.");
    await notify(pr);
  }
}
async function notify(pr) {
  return desk("/api/verdict", { pr });
}
const [op, number] = process.argv.slice(2);
const trustedInspect = (pr) => inspect(pr);
if (op === "check") await check(Number(number), false);
else if (op === "notify") await notify(Number(number));
else if (op === "plan") {
  const list = await census("OPEN");
  const batches = lanes(list);
  await appendFile(
    process.env.GITHUB_OUTPUT,
    "matrix=" +
      JSON.stringify({ include: batches.map((prs) => ({ prs })) }) +
      "\ncount=" +
      list.length +
      "\n",
  );
} else if (op === "check-lane" || op === "merge-ready" || op === "recover") {
  const recovery = op === "recover";
  const numbers =
    op === "check-lane"
      ? JSON.parse(number)
      : await census(recovery ? "MERGED" : "OPEN");
  if (
    !Array.isArray(numbers) ||
    numbers.some((n) => !Number.isSafeInteger(n) || n <= 0)
  )
    throw Error("Invalid PR list.");
  const successes = [],
    issues = [];
  for (const n of numbers) {
    try {
      if (recovery) {
        const info = await desk("/api/ledger?pr=" + n).catch(() => null);
        if (!info?.entry || info.entry.verdict === "under_review")
          await notify(n);
      } else await check(n, op === "merge-ready");
      successes.push(n);
    } catch (e) {
      issues.push({ pr: n, error: e.message });
    }
  }
  await writeReport(op, { examined: numbers.length, successes, issues });
  if (issues.length) process.exitCode = 1;
} else if (op === "audit") {
  const report = await audit(trustedInspect);
  await writeReport("audit-receipts", report);
  if (report.issues.length) process.exitCode = 1;
} else if (op === "status") {
  const [external, settled] = await Promise.all([
    desk("/api/solved-elsewhere"),
    desk("/api/solved"),
  ]);
  const closed = new Set(settled.solved.map((r) => r.problem_id));
  const reports = Object.entries(external.reports).map(([problem, entry]) => ({
    problem,
    entry,
    closed: closed.has(problem),
  }));
  await writeReport("source-status", {
    reviewed: settled.solved.filter((r) => r.outcome === "known"),
    reported: reports,
  });
} else
  throw Error(
    "Choose check, notify, plan, check-lane, merge-ready, recover, audit or status.",
  );
