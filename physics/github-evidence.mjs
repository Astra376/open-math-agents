import {
  repository,
  branch,
  evidencePath,
  inspectEvidence,
  validatePr,
  reviewVerdict,
  compareShorter,
  boundedPrNumber,
  IntakeError,
} from "./evidence-core.mjs";
const api = "https://api.github.com/repos/" + repository;
export async function github(path, fetcher = fetch, token) {
  const r = await fetcher(api + path, {
    headers: {
      Accept: "application/vnd.github+json",
      "User-Agent": "Open-Physics-Agents",
      "X-GitHub-Api-Version": "2022-11-28",
      ...(token ? { Authorization: "Bearer " + token } : {}),
    },
    redirect: "manual",
    cache: "no-store",
    signal: AbortSignal.timeout(8000),
  });
  if (r.status >= 300 && r.status < 400)
    throw new IntakeError(
      "GitHub returned a redirect for the canonical repository.",
      503,
    );
  if (!r.ok)
    throw new IntakeError(
      r.status === 404
        ? "GitHub record or commit not found."
        : "GitHub is unavailable or its API limit was reached.",
      r.status === 404 ? 404 : 503,
    );
  return r.json();
}
async function fileBytes(path, ref, fetcher, token) {
  const file = await github(
    "/contents/" + path + "?ref=" + ref,
    fetcher,
    token,
  );
  if (
    file.type !== "file" ||
    file.encoding !== "base64" ||
    file.size > 65536 ||
    typeof file.content !== "string" ||
    file.content.length > 92000
  )
    throw new IntakeError(
      "Evidence must be an ordinary JSON file of at most 64 KiB.",
    );
  return {
    sha: file.sha,
    text: new TextDecoder("utf-8", { fatal: true }).decode(
      Uint8Array.from(atob(file.content.replace(/\s/g, "")), (c) =>
        c.charCodeAt(0),
      ),
    ),
  };
}
export async function inspectPull(
  number,
  catalog,
  {
    fetcher = fetch,
    token,
    allowOpen = false,
    resolveTarget = null,
    resolveBasis = null,
  } = {},
) {
  const n = boundedPrNumber(number),
    pr = await github("/pulls/" + n, fetcher, token);
  validatePr(pr, n, allowOpen);
  const paths = await github(
    "/pulls/" + n + "/files?per_page=2",
    fetcher,
    token,
  );
  if (paths.length !== 1 || paths[0].status !== "added")
    throw new IntakeError("A contribution must add exactly one evidence file.");
  const file = paths[0],
    id = evidencePath(file.filename),
    target =
      catalog.find((p) => p.id === id) ||
      (resolveTarget ? await resolveTarget(id) : null);
  if (!target)
    throw new IntakeError(
      "This question is absent from the physics catalogue.",
    );
  const ref = pr.merged ? pr.merge_commit_sha : pr.head.sha;
  const content = await fileBytes(file.filename, ref, fetcher, token);
  if (content.sha !== file.sha)
    throw new IntakeError("The submitted blob differs at the selected commit.");
  let doc;
  try {
    doc = JSON.parse(content.text);
  } catch {
    throw new IntakeError("Evidence is not valid UTF-8 JSON.");
  }
  const evidence = inspectEvidence(doc, target, file.filename);
  if (evidence.kind === "shorter") {
    if (!resolveBasis)
      throw new IntakeError(
        "A receipt from the original result is required.",
        409,
      );
    evidence.comparison = compareShorter(
      evidence,
      await resolveBasis(evidence.comparedTo),
    );
  }
  const reviews = [];
  for (let page = 1; page <= 5; page++) {
    const chunk = await github(
      "/pulls/" + n + "/reviews?per_page=100&page=" + page,
      fetcher,
      token,
    );
    reviews.push(...chunk);
    if (chunk.length < 100) break;
    if (page === 5)
      throw new IntakeError(
        "Review history exceeds the automatic intake limit.",
        409,
      );
  }
  if (!pr.merged) {
    const current = await github("/pulls/" + n, fetcher, token);
    validatePr(current, n, true);
    if (current.state !== "open" || current.head.sha !== pr.head.sha)
      throw new IntakeError("The submission changed during review. Retry against the current revision.", 409);
  }
  return {
    pr: n,
    handle: pr.user.login,
    pr_url: pr.html_url,
    head: pr.head.sha,
    merge_sha: pr.merge_commit_sha,
    created_at: pr.merged_at || pr.created_at,
    submitted_at: pr.created_at,
    path: file.filename,
    blob: content.sha,
    evidence,
    ...reviewVerdict(evidence, reviews, pr.head.sha, pr.user.login),
  };
}
export async function closedPulls(page = 1, fetcher = fetch, token) {
  return github(
    "/pulls?state=closed&base=" +
      branch +
      "&sort=updated&direction=desc&per_page=5&page=" +
      page,
    fetcher,
    token,
  );
}
