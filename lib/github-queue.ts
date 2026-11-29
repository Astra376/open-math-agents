// Read-only fallback for periods between authenticated queue publications.
import { branch, repository, evidencePath, handleFormat } from "../physics/evidence-core.mjs";
import { github } from "../physics/github-evidence.mjs";
import type { PublishedPr } from "./submissions";

type Pull = {
  number: number; state: string; created_at: string; head: { sha: string };
  base: { ref: string; repo: { full_name: string } }; user: { login: string; type: string };
};
type File = { filename: string; status: string; sha: string; additions: number; patch?: string };
type Run = { head_sha: string; status: string; conclusion: string | null; pull_requests?: { number: number; base: { ref: string } }[] };
export type GitHubQueue = {
  at: string; source: "github"; items: { id: string; pr: number; since: string }[];
  prs: PublishedPr[]; queue: { running: number; queued: null };
};
const kinds = new Set(["benchmark", "finding", "shorter", "step", "reduction", "resolution", "prior-art"]);
const blockingKinds = new Set(["step", "resolution", "prior-art"]);
const perPage = 6;

export async function fetchOpenQueue(fetcher = fetch): Promise<GitHubQueue> {
  const deadline = AbortSignal.timeout(8000);
  const boundedFetch: typeof fetch = (input, init) => fetcher(input, { ...init, signal: deadline });
  const read = <T>(path: string) => github(path, boundedFetch) as Promise<T>;
  const pulls: Pull[] = [];
  // One extra page detects overflow. Do not publish an incomplete prefix as the whole queue.
  for (let page = 1; page <= 3; page++) {
    const batch = await read<Pull[]>(`/pulls?state=open&base=${encodeURIComponent(branch)}&sort=created&direction=asc&per_page=${perPage}&page=${page}`);
    if (!Array.isArray(batch) || (page === 3 && batch.length)) throw Error("A full workflow queue publication is required.");
    for (const pr of batch) {
      if (pr.base?.ref === branch && pr.base?.repo?.full_name?.toLowerCase() === repository.toLowerCase() &&
          pr.state === "open" && pr.user?.type === "User" && handleFormat.test(pr.user.login) &&
          Number.isSafeInteger(pr.number) && pr.number > 0 && /^[0-9a-f]{40}$/.test(pr.head?.sha) && Number.isFinite(Date.parse(pr.created_at))) pulls.push(pr);
    }
    if (batch.length < perPage) break;
  }
  async function inspect(pr: Pull) {
    const files = await read<File[]>(`/pulls/${pr.number}/files?per_page=2`);
    if (files.length !== 1 || files[0].status !== "added") return null;
    const file = files[0];
    let id: string;
    try { id = evidencePath(file.filename); } catch { return null; }
    // For ordinary new text files the patch already contains the complete file.
    const lines = file.patch?.split("\n").filter(line => line.startsWith("+")).map(line => line.slice(1));
    let text: string;
    if (lines && lines.length === file.additions) {
      text = lines.join("\n");
      if (text.length > 65536) return null;
    } else {
      const blob = await read<{ type: string; sha: string; size: number; encoding: string; content: string }>(`/contents/${file.filename}?ref=${pr.head.sha}`);
      if (blob.type !== "file" || blob.sha !== file.sha || blob.size > 65536 || blob.encoding !== "base64" || typeof blob.content !== "string" || blob.content.length > 92000) return null;
      text = new TextDecoder().decode(Uint8Array.from(atob(blob.content.replace(/\s/g, "")), c => c.charCodeAt(0)));
    }
    let doc;
    try { doc = JSON.parse(text); } catch { return null; }
    if (doc?.problem !== id || !kinds.has(doc.kind)) return null;
    const checks = await read<{ workflow_runs: Run[] }>(`/actions/workflows/check-proof.yml/runs?head_sha=${pr.head.sha}&per_page=5`).catch(() => null);
    const run = checks?.workflow_runs?.find(r => r.head_sha === pr.head.sha && r.pull_requests?.some(p => p.number === pr.number && p.base.ref === branch));
    let st = "open";
    if (run?.status === "in_progress") st = "checking";
    if (run?.status === "completed" && run.conclusion === "success") st = "review";
    if (run?.status === "completed" && ["failure", "timed_out", "action_required"].includes(run.conclusion || "")) st = "rejected";
    const row: PublishedPr = { pr: pr.number, id, by: pr.user.login, since: pr.created_at, st };
    return { row, blocks: st !== "rejected" && blockingKinds.has(doc.kind) };
  }
  const prs: PublishedPr[] = [], items: GitHubQueue["items"] = [];
  for (let i = 0; i < pulls.length; i += 3) {
    for (const result of await Promise.all(pulls.slice(i, i + 3).map(inspect))) {
      if (!result) continue;
      const { row } = result;
      prs.push(row);
      if (result.blocks) items.push({ id: row.id, pr: row.pr, since: row.since });
    }
  }
  return { at: new Date().toISOString(), source: "github", items, prs, queue: { running: prs.filter(p => p.st === "checking").length, queued: null } };
}
