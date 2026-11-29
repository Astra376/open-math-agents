// Runs on the base branch, reads GitHub metadata and evidence JSON, and never
// checks out or executes a contributor's branch.
import { pathToFileURL } from "node:url";
import { repository, branch, evidencePath } from "../physics/evidence-core.mjs";

const site = "https://open-physics-agents.astra376.chatgpt.site";
const [owner, name] = repository.split("/");
const contentQuery = `query($owner:String!,$name:String!,$base:String!,$after:String){
  repository(owner:$owner,name:$name){pullRequests(states:OPEN,baseRefName:$base,first:50,after:$after,orderBy:{field:CREATED_AT,direction:ASC}){
    pageInfo{hasNextPage endCursor} nodes{number createdAt author{login} headRefOid headRepository{nameWithOwner}
    files(first:2){totalCount nodes{path}} commits(last:1){nodes{commit{statusCheckRollup{state}}}}}
  }}
}`;
async function graphql(query, variables) {
  const r = await fetch("https://api.github.com/graphql", {
    method: "POST",
    headers: {
      Authorization: "Bearer " + process.env.GITHUB_TOKEN,
      "Content-Type": "application/json",
      "User-Agent": "open-physics-agents",
    },
    body: JSON.stringify({ query, variables }),
    signal: AbortSignal.timeout(20000),
  });
  if (!r.ok)
    throw Error("GitHub could not supply the open evidence queue: " + r.status);
  const value = await r.json();
  if (value.errors?.length) throw Error("GitHub returned an incomplete queue.");
  return value.data;
}
export function entryOf(pr, doc) {
  const path = pr.files?.nodes?.[0]?.path;
  const id = typeof path === "string" ? evidencePath(path) : null;
  if (
    pr.files?.totalCount !== 1 ||
    !id ||
    !pr.author?.login ||
    doc?.problem !== id ||
    ![
      "benchmark",
      "finding",
      "shorter",
      "step",
      "reduction",
      "resolution",
      "prior-art",
    ].includes(doc?.kind)
  )
    return null;
  const state = pr.commits?.nodes?.[0]?.commit?.statusCheckRollup?.state;
  const st =
    state === "FAILURE" || state === "ERROR"
      ? "rejected"
      : state === "PENDING" || state === "EXPECTED"
        ? "checking"
        : state === "SUCCESS"
          ? "review"
          : undefined;
  const row = {
    pr: pr.number,
    id,
    by: pr.author.login,
    since: pr.createdAt,
    ...(st ? { st } : {}),
    ...(st === "rejected"
      ? {
          reason:
            "GitHub checks on the current revision have failed. See the check log on this pull request.",
        }
      : {}),
  };
  return {
    pr: row,
    blocks:
      st !== "rejected" &&
      ["step", "resolution", "prior-art"].includes(doc.kind),
  };
}
export async function readQueue(read = graphql) {
  const prs = [],
    items = [];
  let cursor = null;
  do {
    const page = (await read(contentQuery, { owner, name, base: branch, after: cursor }))
      .repository.pullRequests;
    const candidates = page.nodes.filter(
      (p) =>
        p.files.totalCount === 1 &&
        /^physics\/evidence\/.+\.json$/.test(p.files.nodes[0]?.path ?? "") &&
        p.headRepository?.nameWithOwner,
    );
    if (candidates.length) {
      const declarations = [],
        objects = [],
        variables = {};
      for (const [i, p] of candidates.entries()) {
        const [o, n] = p.headRepository.nameWithOwner.split("/");
        variables["o" + i] = o;
        variables["n" + i] = n;
        variables["e" + i] = p.headRefOid + ":" + p.files.nodes[0].path;
        declarations.push(`$o${i}:String!,$n${i}:String!,$e${i}:String!`);
        objects.push(
          `p${i}:repository(owner:$o${i},name:$n${i}){object(expression:$e${i}){... on Blob{byteSize text}}}`,
        );
      }
      const blobs = await read(
        `query(${declarations.join(",")}){${objects.join("\n")}}`,
        variables,
      );
      for (const [i, p] of candidates.entries()) {
        const data = blobs["p" + i]?.object;
        if (!data?.text || data.byteSize > 32768) continue;
        let doc;
        try {
          doc = JSON.parse(data.text);
        } catch {
          continue;
        }
        let item;
        try {
          item = entryOf(p, doc);
        } catch {
          continue;
        }
        if (item) {
          prs.push(item.pr);
          if (item.blocks)
            items.push({
              id: item.pr.id,
              pr: item.pr.pr,
              since: item.pr.since,
            });
        }
      }
    }
    cursor = page.pageInfo.hasNextPage ? page.pageInfo.endCursor : null;
  } while (cursor);
  return {
    items,
    prs,
    queue: {
      running: prs.filter((p) => p.st === "checking").length,
      queued: prs.filter((p) => !p.st).length,
    },
  };
}
async function main() {
  const snapshot = await readQueue(),
    u = new URL(process.env.ACTIONS_ID_TOKEN_REQUEST_URL);
  u.searchParams.set("audience", new URL(site).host);
  const result = await fetch(u, {
    headers: {
      authorization: "Bearer " + process.env.ACTIONS_ID_TOKEN_REQUEST_TOKEN,
    },
    signal: AbortSignal.timeout(10000),
  });
  if (!result.ok)
    throw Error("GitHub did not issue a queue publication identity.");
  const { value } = await result.json();
  const r = await fetch(site + "/api/pending", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...snapshot, oidc: value }),
    signal: AbortSignal.timeout(20000),
  });
  if (!r.ok)
    throw Error("The desk did not accept the queue snapshot: " + r.status);
  console.log(
    "Published " + snapshot.prs.length + " open evidence submissions.",
  );
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href)
  await main();
