// Operations run from the trusted physics branch. Pull request data is never executed.
import { createHash, createPublicKey, verify } from "node:crypto";
import { writeFile } from "node:fs/promises";
import { repository, branch } from "../physics/evidence-core.mjs";
export const site = "https://open-physics-agents.astra376.chatgpt.site";
const [owner, name] = repository.split("/");
export async function census(state, request = fetch) {
  if (!["OPEN", "MERGED"].includes(state)) throw Error("Unknown census state.");
  const result = [];
  let after = null;
  const query = `query($owner:String!,$name:String!,$base:String!,$state:PullRequestState!,$after:String){repository(owner:$owner,name:$name){pullRequests(states:[$state],baseRefName:$base,first:100,after:$after,orderBy:{field:CREATED_AT,direction:ASC}){pageInfo{hasNextPage endCursor}nodes{number isDraft files(first:1){totalCount nodes{path}}}}}}`;
  do {
    const r = await request("https://api.github.com/graphql", {
      method: "POST",
      headers: {
        Authorization: "Bearer " + process.env.GITHUB_TOKEN,
        "Content-Type": "application/json",
        "User-Agent": "physics-receipt-census",
      },
      body: JSON.stringify({ query, variables: { owner, name, base: branch, state, after } }),
      redirect: "manual",
      signal: AbortSignal.timeout(20000),
    });
    if (!r.ok) throw Error("GitHub census returned " + r.status);
    const body = await r.json();
    if (body.errors?.length)
      throw Error("GitHub returned incomplete census data.");
    const page = body.data.repository.pullRequests;
    for (const pr of page.nodes)
      if (
        !pr.isDraft &&
        pr.files.totalCount === 1 &&
        /^physics\/evidence\/.+\.json$/.test(pr.files.nodes[0]?.path || "")
      )
        result.push(pr.number);
    after = page.pageInfo.hasNextPage ? page.pageInfo.endCursor : null;
  } while (after);
  return result;
}
export async function desk(path, body) {
  const r = await fetch(site + path, {
    method: body ? "POST" : "GET",
    headers: {
      ...(body ? { "Content-Type": "application/json" } : {}),
      ...(process.env.OPA_SITE_ACCESS
        ? { "OAI-Sites-Authorization": "Bearer " + process.env.OPA_SITE_ACCESS }
        : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
    redirect: "manual",
    signal: AbortSignal.timeout(20000),
  });
  if (!r.ok)
    throw Error(
      "Physics desk returned " + r.status + " for " + path.split("?")[0],
    );
  return r.json();
}
export function canonical(value) {
  if (!value || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
  return (
    "{" +
    Object.keys(value)
      .sort()
      .map((k) => JSON.stringify(k) + ":" + canonical(value[k]))
      .join(",") +
    "}"
  );
}
export function verifyCertificate(envelope, registry) {
  const cert = envelope.certificate;
  const identity = (registry.keys || [registry]).find(
    (k) => k.keyId === cert?.keyId,
  );
  if (
    !identity ||
    envelope.algorithm !== "Ed25519" ||
    envelope.publicKey !== identity.publicKey
  )
    return false;
  const bytes = Buffer.from(canonical(cert), "utf8");
  return (
    envelope.id === createHash("sha256").update(bytes).digest("base64url") &&
    verify(
      null,
      bytes,
      createPublicKey({ key: identity.jwk, format: "jwk" }),
      Buffer.from(envelope.signature, "base64url"),
    )
  );
}
export function lanes(numbers, size = 8) {
  const count = Math.min(size, numbers.length);
  return Array.from({ length: count }, (_, i) =>
    numbers.filter((_, j) => j % count === i),
  );
}
export async function audit(inspect, read = desk) {
  const report = { examined: 0, pending: 0, issues: [] };
  let offset = 0;
  const registry = await read("/certificate-key.json");
  do {
    const page = await read("/api/ledger?limit=100&offset=" + offset);
    for (const entry of page.entries) {
      report.examined++;
      try {
        const { entry: record } = await read("/api/ledger?pr=" + entry.pr);
        const fresh = await inspect(entry.pr);
        if (
          !record ||
          fresh.pr !== entry.pr ||
          fresh.pr_url !== record.pr_url ||
          fresh.pr_url !== record.receipt.pr_url ||
          fresh.blob !== record.receipt.blob ||
          fresh.head !== record.receipt.head ||
          fresh.merge_sha !== record.merge_sha ||
          fresh.handle !== record.handle ||
          fresh.evidence.problem !== record.problem
        )
          throw Error("The immutable GitHub evidence identity differs.");
        if (fresh.verdict !== record.verdict)
          throw Error(
            "Current review state differs from the historical receipt. Review the PR and ingestion history.",
          );
        if (record.verdict === "under_review") {
          report.pending++;
          continue;
        }
        const cert = await read(
          "/api/certificate?problem=" +
            encodeURIComponent(entry.problem) +
            "&handle=" +
            encodeURIComponent(entry.handle) +
            "&pr=" +
            entry.pr,
        );
        if (
          !verifyCertificate(cert, registry) ||
          cert.certificate.result.pr !== fresh.pr ||
          cert.certificate.result.prUrl !== fresh.pr_url ||
          cert.certificate.problem.id !== record.problem ||
          cert.certificate.result.commit !== record.merge_sha ||
          cert.certificate.result.blob !== fresh.blob
        )
          throw Error(
            "Signed receipt failed verification against the published key and GitHub record.",
          );
      } catch (e) {
        report.issues.push({ pr: entry.pr, error: e.message });
      }
    }
    offset += page.entries.length;
    if (!page.entries.length || offset >= page.count) break;
  } while (true);
  return report;
}
export async function writeReport(name, data) {
  await writeFile(name + ".json", JSON.stringify(data, null, 2) + "\n");
  if (process.env.GITHUB_STEP_SUMMARY)
    await writeFile(
      process.env.GITHUB_STEP_SUMMARY,
      "## " +
        name +
        "\n\n```json\n" +
        JSON.stringify(data, null, 2).slice(0, 24000) +
        "\n```\n",
      { flag: "a" },
    );
}
