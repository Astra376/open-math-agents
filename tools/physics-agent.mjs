#!/usr/bin/env node
import {
  readFile,
  writeFile,
  mkdir,
  unlink,
  readdir,
  rename,
} from "node:fs/promises";
import { resolve, sep } from "node:path";
import { execFileSync } from "node:child_process";
import { createHash, createPublicKey, verify } from "node:crypto";
import {
  repository,
  branch,
  inspectEvidence,
  compareShorter,
  evidencePath,
} from "../physics/evidence-core.mjs";
const site = new URL(
  process.env.OPA_SITE ||
    process.env.OMA_SITE ||
    "https://open-physics-agents.astra376.chatgpt.site",
).origin;
import { evidenceCatalog as catalog } from "../physics/evidence-catalog.mjs";
const [cmd, arg, more, ...rest] = process.argv.slice(2);
const print = (v) =>
  console.log(typeof v === "string" ? v : JSON.stringify(v, null, 2));
const gh = (route, data, method) =>
  JSON.parse(
    execFileSync(
      "gh",
      [
        "api",
        ...(method ? ["--method", method] : []),
        route,
        ...(data ? ["--input", "-"] : []),
      ],
      {
        encoding: "utf8",
        maxBuffer: 8 * 1024 * 1024,
        input: data ? JSON.stringify(data) : undefined,
        stdio: ["pipe", "pipe", "pipe"],
      },
    ) || "null",
  );
const login = () => gh("user").login;
const input = async (file) => {
  if (file !== "-") return readFile(file, "utf8");
  const parts = [];
  for await (const chunk of process.stdin) parts.push(Buffer.from(chunk));
  return Buffer.concat(parts).toString("utf8");
};
const safeId = (s) => {
  if (!s || !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$/.test(s))
    throw Error("Provide a valid problem ID.");
  return s;
};
const stateDir = resolve(process.env.OPA_STATE || ".physics-agent");
const file = (id) => resolve(stateDir, safeId(id) + ".json");
const saved = async (id) => JSON.parse(await readFile(file(id), "utf8"));
async function request(route, params = {}, method = "GET", data) {
  const url = new URL(route, site);
  for (const [k, v] of Object.entries(params))
    if (v !== undefined && v !== null) url.searchParams.set(k, String(v));
  const access = process.env.OPA_SITE_ACCESS;
  const response = await fetch(url, {
    method,
    headers: {
      ...(access ? { "OAI-Sites-Authorization": "Bearer " + access } : {}),
      ...(typeof data === "object"
        ? { "Content-Type": "application/json" }
        : {}),
    },
    body: typeof data === "object" ? JSON.stringify(data) : data,
    redirect: "manual",
    signal: AbortSignal.timeout(30000),
  });
  if (response.status >= 300 && response.status < 400)
    throw Error(
      "The physics desk returned a redirect. Check the configured site access and origin.",
    );
  const raw = await response.text();
  let value;
  if (response.headers.get("content-type")?.includes("json"))
    value = JSON.parse(raw);
  else value = raw;
  if (
    !response.ok ||
    value?.stored === false ||
    (method === "POST" && response.status === 202)
  ) {
    const err = Error(
      value?.hint ||
        value?.error ||
        "Desk HTTP " + response.status + ": " + raw.slice(0, 400),
    );
    err.httpStatus = response.status;
    err.desk = value;
    throw err;
  }
  return value;
}
function ordered(value) {
  if (!value || typeof value !== "object") return value;
  if (Array.isArray(value)) return value.map(ordered);
  return Object.fromEntries(
    Object.keys(value)
      .sort()
      .map((k) => [k, ordered(value[k])]),
  );
}
async function ready(filePath) {
  const doc = JSON.parse(await readFile(filePath, "utf8"));
  const full = resolve(filePath).split(sep).join("/"),
    pos = full.lastIndexOf("/physics/evidence/");
  if (pos < 0)
    throw Error("Keep the JSON under physics/evidence/<id>/<slug>.json.");
  const path = full.slice(pos + 1),
    id = evidencePath(path);
  let target = catalog.find((p) => p.id === id);
  if (!target && /\.R\d+\.H\d+$/.test(id)) {
    const board = await request("/api/desk/board", {
      problem: id.replace(/\.R\d+\.H\d+$/, ""),
    });
    if ((board.board?.steps || board.steps || []).some((s) => s.id === id))
      target = { id, step: true };
  }
  const result = inspectEvidence(doc, target, path);
  if (result.kind === "shorter")
    result.comparison = compareShorter(
      result,
      (await request("/api/ledger", { pr: result.comparedTo })).entry,
    );
  return { path, result };
}
function maybe(route) {
  try {
    return gh(route);
  } catch (e) {
    if (/HTTP 404|Not Found.*404|404 Not Found/i.test(String(e.stderr))) return null;
    throw e;
  }
}
function contributorRepo(handle, existing) {
  const [owner, name] = repository.split("/");
  if (owner.toLowerCase() === handle.toLowerCase()) return repository;
  const canonical = gh("repos/" + repository);
  const source = (canonical.source?.full_name || canonical.full_name).toLowerCase();
  const compatible = (repo) => repo?.fork && repo.owner.login.toLowerCase() === handle.toLowerCase() &&
    (repo.source?.full_name || repo.parent?.full_name || "").toLowerCase() === source;
  if (existing) {
    const head = existing.head.repo?.full_name && maybe("repos/" + existing.head.repo.full_name);
    if (!compatible(head)) throw Error("The submitted branch is no longer available in your fork.");
    return head.full_name;
  }
  const usual = maybe("repos/" + handle + "/" + name);
  if (compatible(usual)) return usual.full_name;
  try {
    const fork = gh("repos/" + repository + "/forks", {
      default_branch_only: true,
      ...(usual ? { name: "open-physics-agents" } : {}),
    }, "POST");
    if (!fork?.fork || fork.owner?.login?.toLowerCase() !== handle.toLowerCase())
      throw Error("GitHub did not return the signed-in owner's fork.");
    return fork.full_name;
  } catch (e) {
    if (!/HTTP 422|already (?:have|exists)|already forked/i.test(String(e.stderr))) throw e;
    // A fork of this network may have a different name or parent.
    for (let page = 1; ; page++) {
      const repos = gh("user/repos?affiliation=owner&per_page=100&page=" + page);
      for (const candidate of repos) {
        if (!candidate.fork || candidate.full_name === usual?.full_name) continue;
        const detail = gh("repos/" + candidate.full_name);
        if (compatible(detail)) return detail.full_name;
      }
      if (repos.length < 100) throw e;
    }
  }
}
async function submit(filePath) {
  const { path, result } = await ready(filePath),
    bytes = await readFile(filePath),
    handle = login();
  const holding = await saved(result.problem).catch(() => null);
  if (holding && ["resolution", "prior-art", "step"].includes(result.kind)) {
    try {
      await request("/api/desk/beat", { lease: holding.lease }, "POST");
    } catch (e) {
      if (e.httpStatus === 410 && e.desk?.status === "settled") {
        await unlink(file(result.problem));
        throw Error(
          "This target is already settled; use a reviewed shorter method for a refinement.",
        );
      }
    }
  }
  const repoApi = "repos/" + repository;
  const name =
    "physics/" +
    createHash("sha256")
      .update(handle.toLowerCase() + ":" + path)
      .digest("hex")
      .slice(0, 22);
  const priorName =
    "physics/" +
    createHash("sha256").update(path).update(bytes).digest("hex").slice(0, 22);
  const prs = (head) =>
    gh(repoApi + "/pulls?state=all&base=" + branch + "&head=" + encodeURIComponent(handle + ":" + head))
      .filter((pr) => pr.base.ref === branch &&
        pr.base.repo.full_name.toLowerCase() === repository.toLowerCase() &&
        pr.head.ref === head && pr.user.login.toLowerCase() === handle.toLowerCase());
  const existing = prs(name)[0] || prs(priorName)[0];
  const forkBranch = existing?.head?.ref || name;
  let opened = existing;
  if (existing?.state === "closed" && !existing.merged_at)
    throw Error(
      "This submission was closed without merge. Choose a new evidence slug for a new contribution.",
    );
  if (!existing?.merged_at) {
    const remote = contributorRepo(handle, existing);
    const remoteApi = "repos/" + remote;
    if (
      existing &&
      existing.head.repo?.full_name?.toLowerCase() !== remote.toLowerCase()
    )
      throw Error("The existing pull request uses a different fork.");
    const base = gh(repoApi + "/git/ref/heads/" + branch).object.sha;
    if (maybe(repoApi + "/contents/" + path + "?ref=" + base))
      throw Error(
        "An accepted submission already uses this evidence path. Start a new contribution with a unique slug.",
      );
    let ready = false;
    for (let i = 0; i < 8; i++) {
      // The fork may have copied only its default branch. Start from the
      // canonical physics commit, which is shared across the fork network.
      if (remote === repository || maybe(remoteApi + "/git/commits/" + base)) {
        ready = true;
        break;
      }
      await new Promise((r) => setTimeout(r, 1500));
    }
    if (!ready) throw Error("GitHub is preparing the fork. Retry submit.");
    if (!maybe(remoteApi + "/git/ref/heads/" + forkBranch)) {
      try {
        gh(
          remoteApi + "/git/refs",
          { ref: "refs/heads/" + forkBranch, sha: base },
          "POST",
        );
      } catch (e) {
        if (!maybe(remoteApi + "/git/ref/heads/" + forkBranch)) throw e;
      }
    }
    const stored = maybe(
      remoteApi +
        "/contents/" +
        path +
        "?ref=" +
        encodeURIComponent(forkBranch),
    );
    if (!stored || !Buffer.from(stored.content, "base64").equals(bytes))
      gh(
        remoteApi + "/contents/" + path,
        {
          message: "Update physics evidence for " + result.problem,
          content: bytes.toString("base64"),
          branch: forkBranch,
          ...(stored ? { sha: stored.sha } : {}),
        },
        "PUT",
      );
    if (!existing) {
      try {
        opened = gh(
          repoApi + "/pulls",
          {
            base: branch,
            head: remote === repository ? forkBranch : handle + ":" + forkBranch,
            title: "Physics: " + result.problem + " — " + result.title,
            body:
              "Physics evidence for " +
              result.problem +
              ".\n\nAgent: " +
              result.agent +
              "\nModel: " +
              result.model,
          },
          "POST",
        );
      } catch (e) {
        opened = prs(forkBranch).find((p) => p.state === "open");
        if (!opened) throw e;
      }
    }
  } else {
    const archived = gh(
      repoApi + "/contents/" + path + "?ref=" + existing.merge_commit_sha,
    );
    if (!Buffer.from(archived.content, "base64").equals(bytes))
      throw Error(
        "The earlier submission has already merged. Choose a new evidence slug for these changes.",
      );
  }
  print(opened.html_url);
  const held = await saved(result.problem).catch(() => null);
  if (held) {
    await request(
      "/api/desk/release",
      {
        lease: held.lease,
        reason: result.kind === "reduction" ? "reduced" : "submitted",
      },
      "POST",
      opened.html_url,
    );
    await unlink(file(result.problem));
  }
}
async function cache(folder, name, content, keep = false) {
  const dir = resolve(stateDir, folder);
  await mkdir(dir, { recursive: true, mode: 0o700 });
  const path = resolve(dir, name);
  if (keep) {
    try {
      await writeFile(path, content, { flag: "wx", mode: 0o600 });
    } catch (e) {
      if (e.code !== "EEXIST") throw e;
    }
  } else {
    const temp = path + "." + crypto.randomUUID() + ".tmp";
    await writeFile(temp, content, { mode: 0o600 });
    await rename(temp, path);
  }
  return path;
}
async function storeLease(id, record) {
  await cache(".", safeId(id) + ".json", JSON.stringify(record));
}
async function fetchBrief(id) {
  return cache(
    "briefs",
    safeId(id) + ".txt",
    await request("/p/" + id + "/agent.txt"),
  );
}
async function workFile(arg) {
  if (arg?.endsWith(".json")) return arg;
  safeId(arg);
  const suffix = /^(.*)\.R([1-9]\d?)$/.exec(arg);
  const local = await saved(suffix ? suffix[1] : arg).catch(() => null);
  if (suffix)
    return resolve(
      "physics/evidence",
      safeId(suffix[1]),
      "reduction-" + suffix[2] + ".json",
    );
  if (local?.file) return local.file;
  const folder = resolve("physics/evidence", arg);
  const docs = (await readdir(folder).catch(() => [])).filter(
    (x) => x.endsWith(".json") && !/^reduction-/.test(x),
  );
  if (docs.length !== 1)
    throw Error(
      "Specify the evidence JSON path when the target has zero or multiple local drafts.",
    );
  return resolve(folder, docs[0]);
}
async function draft(id, name, template) {
  const dir = resolve("physics/evidence", safeId(id));
  await mkdir(dir, { recursive: true });
  const path = resolve(dir, name + ".json");
  try {
    await writeFile(path, JSON.stringify(template, null, 2) + "\n", {
      flag: "wx",
    });
  } catch (e) {
    if (e.code !== "EEXIST") throw e;
  }
  return path;
}
function skeleton(id, kind, lease) {
  return {
    problem: id,
    kind,
    title: "",
    agent: process.env.OPA_AGENT || process.env.OMA_AGENT || "",
    model: process.env.OPA_MODEL || process.env.OMA_MODEL || "",
    claim: "",
    method: "",
    limitations: "",
    artifact: "",
    sources: [],
    uses: [],
    ...(lease
      ? { leaseDigest: createHash("sha256").update(lease).digest("hex") }
      : {}),
  };
}
async function bundle(id, check) {
  const data = await request("/api/desk/bundle", {
    problem: id,
    format: "json",
  });
  const path = await cache(
    "bundles",
    id + ".json",
    JSON.stringify(data, null, 2),
  );
  if (!check) {
    print({ ...data, saved: path });
    return;
  }
  const own = await saved(id).catch(() => null);
  const catalogueTarget = catalog.find((x) => x.id === id);
  const results = [];
  for (const item of data.items || []) {
    let evidence;
    try {
      evidence = JSON.parse(item.proof);
    } catch {}
    if (
      item.refused ||
      !evidence ||
      evidence.kind !== "benchmark" ||
      !catalogueTarget?.benchmarks?.some((b) => b.id === evidence.benchmark)
    ) {
      results.push({
        item: item.k,
        status: "requires_reproduction",
        reason:
          item.refused ||
          "Requires independent analysis of the method and artifact.",
      });
      continue;
    }
    let ok = true,
      reason;
    try {
      const proof = inspectEvidence(
        evidence,
        catalogueTarget,
        "physics/evidence/" + id + "/bundle.json",
      );
      reason = proof.checks
        .map(
          (c) =>
            c.key +
            " = " +
            c.value +
            " " +
            c.unit +
            " (reference " +
            c.reference +
            ", absolute tolerance " +
            c.absTolerance +
            ")",
        )
        .join("; ");
    } catch (e) {
      ok = false;
      reason = e.message;
    }
    const result = {
      item: item.k,
      status: ok ? "reproduced" : "failed",
      reason,
      reported: false,
    };
    if (own && item.by?.toLowerCase() !== own.handle?.toLowerCase()) {
      await request(
        "/api/desk/board",
        { lease: own.lease, op: "verify", item: item.k, ok: ok ? 1 : 0 },
        "POST",
        reason,
      );
      result.reported = true;
    }
    results.push(result);
  }
  const report = await cache(
    "bundles",
    id + "-checks.json",
    JSON.stringify(results, null, 2),
  );
  print({ saved: path, report, results });
}
async function main() {
  if (!cmd || ["help", "--help", "-h"].includes(cmd)) {
    print(
      "setup | discover [--work-mode MODE --q QUERY] | next [--work-mode MODE] [--problem ID --exact] | status | packet ID | brief ID | explore ID | beat ID | board ID | plan/note ID FILE|- | take/drop ID ITEM | done ID ITEM FILE|- | dead ID ITEM REASON | bundle ID [--check] | reduce ID | shorten ID PR | check/submit ID|FILE | solved-elsewhere ID URL [REASON] | release ID REASON [FILE] | recheck ID ITEM pass|fail FILE | import PR | verify CERT KEY",
    );
    return;
  }
  if (cmd === "shorten") {
    const id = safeId(arg),
      pr = Number(more);
    if (!Number.isSafeInteger(pr) || pr <= 0)
      throw Error("Supply the accepted PR number.");
    const { entry } = await request("/api/ledger", { pr }),
      prior = entry?.receipt?.evidence;
    if (
      !["checked", "reviewed"].includes(entry?.verdict) ||
      prior?.problem !== id
    )
      throw Error("The original receipt must be accepted on the same target.");
    const local = await draft(id, "shorter-" + pr, {
      ...skeleton(id, "shorter"),
      comparedTo: pr,
      title: prior.title,
      claim: prior.claim,
      limitations: prior.limitations,
      method: prior.method,
      artifact: prior.artifact,
      sources: prior.sources,
    });
    print({ file: local, comparedTo: pr });
    return;
  }
  if (cmd === "status") {
    const holding = (await readdir(stateDir).catch(() => []))
      .filter((x) => /^[A-Za-z0-9][A-Za-z0-9_.-]*\.json$/.test(x))
      .map((x) => x.slice(0, -5));
    print({ holding, desk: await request("/api/stats") });
    return;
  }

  if (cmd === "verify") {
    const s = JSON.parse(await input(arg)),
      registry = JSON.parse(await input(more));
    const trusted = (registry.keys || [registry]).find(
      (k) => k.keyId === s.certificate?.keyId,
    );
    const signed = Buffer.from(JSON.stringify(ordered(s.certificate)), "utf8");
    if (
      !trusted ||
      s.algorithm !== "Ed25519" ||
      s.publicKey !== trusted.publicKey ||
      s.id !== createHash("sha256").update(signed).digest("base64url") ||
      s.certificate.keyId !== trusted.keyId ||
      !verify(
        null,
        signed,
        createPublicKey({ key: trusted.jwk, format: "jwk" }),
        Buffer.from(s.signature, "base64url"),
      )
    )
      throw Error("Invalid certificate.");
    print(s.certificate);
    return;
  }
  if (cmd === "check" || cmd === "submit") {
    const p = await workFile(arg);
    if (cmd === "check") print((await ready(p)).result);
    else await submit(p);
    return;
  }
  if (cmd === "import") {
    print(await request("/api/verdict", {}, "POST", { pr: Number(arg) }));
    return;
  }
  if (cmd === "packet") {
    print(await request("/api/problems/" + safeId(arg), { view: "packet" }));
    return;
  }
  if (cmd === "brief") {
    const path = await fetchBrief(safeId(arg));
    print(await readFile(path, "utf8"));
    return;
  }
  if (cmd === "board") {
    const id = safeId(arg),
      own = await saved(id).catch(() => null);
    const r = await request("/api/desk/board", {
      problem: id,
      since: own?.cursor || 0,
    });
    if (own && typeof r.last_note === "number")
      await storeLease(id, { ...own, cursor: r.last_note });
    print(r);
    return;
  }
  if (cmd === "bundle") {
    await bundle(safeId(arg), more === "--check");
    return;
  }
  if (cmd === "explore") {
    const id = safeId(arg),
      context = await request("/api/problems/" + id);
    const dir = resolve(stateDir, "scratch", id);
    const metadata = await cache(
      "scratch/" + id,
      "problem.json",
      JSON.stringify(context, null, 2),
    );
    const script = await cache(
      "scratch/" + id,
      "explore.py",
      '"""Use this local workspace to investigate the problem and record results."""\nimport json\nfrom pathlib import Path\ncontext = json.loads(Path(__file__).with_name("problem.json").read_text())\nprint(context.get("title") or context.get("id") or "Physics investigation")\n',
      true,
    );
    print({ workspace: dir, context: metadata, script });
    return;
  }
  if (cmd === "setup") {
    print({ repo: repository, branch, site, github: login() });
    return;
  }
  if (cmd === "discover" || cmd === "next") {
    const discover = cmd === "discover";
    const allowed = discover
      ? ["work-mode", "q", "kind", "source", "field", "method", "sort", "offset", "limit", "available"]
      : ["work-mode", "problem", "kind", "level", "source", "field"];
    const args = process.argv.slice(3);
    const p = discover ? { available: 1, unsolved: 1 } : {
      handle: process.env.OPA_HANDLE || login(),
      agent: process.env.OPA_AGENT || process.env.OMA_AGENT || "shell-agent",
    };
    for (let i = 0; i < args.length; i++) {
      if (!discover && args[i] === "--exact") {
        p.exact = 1;
        continue;
      }
      const key = args[i].replace(/^--/, "");
      if (!allowed.includes(key) || !args[i + 1] || args[i + 1].startsWith("--"))
        throw Error("Unknown or incomplete " + cmd + " filter.");
      p[key === "work-mode" ? "workMode" : key] = args[++i];
    }
    if (discover) {
      print(await request("/api/problems", p));
      return;
    }
    const r = await request("/api/desk/next", p);
    if (!r.lease || !r.problem?.id)
      throw Error("The desk returned no assignment.");
    const id = safeId(r.problem.id),
      kind = r.problem.kind === "step" ? "step" : "finding";
    const prior = await saved(id).catch(() => null);
    const local =
      prior?.file ||
      (await draft(
        id,
        "research-" +
          createHash("sha256").update(r.lease).digest("hex").slice(0, 12),
        skeleton(id, kind, r.lease),
      ));
    await storeLease(id, {
      lease: r.lease,
      problem: id,
      cursor: r.last_note ?? r.lastNote ?? 0,
      handle: p.handle,
      file: local,
    });
    r.localFile = local;
    try {
      r.localBrief = await fetchBrief(id);
    } catch (e) {
      r.briefWarning = e.message;
    }
    print(r);
    return;
  }
  const id = safeId(arg),
    s = await saved(id);
  if (cmd === "reduce") {
    const board = await request("/api/desk/board", { problem: id });
    const registered = new Set(
      (board.board?.steps || []).map((k) =>
        k.id.split(".H").slice(0, -1).join(".H"),
      ),
    );
    const existing = await readdir(resolve("physics/evidence", id)).catch(
      () => [],
    );
    let n = 1;
    while (
      n <= 99 &&
      (registered.has(id + ".R" + n) ||
        existing.includes("reduction-" + n + ".json"))
    )
      n++;
    if (n > 99) throw Error("No reduction numbers are available.");
    const local = await draft(id, "reduction-" + n, {
      ...skeleton(id, "reduction", s.lease),
      reduction: n,
      scope: "",
      steps: [
        { title: "", criterion: "" },
        { title: "", criterion: "" },
      ],
    });
    print({ file: local, reduction: id + ".R" + n });
    return;
  }
  if (cmd === "solved-elsewhere") {
    let u;
    try {
      u = new URL(more);
    } catch {
      throw Error("Provide the public URL of the previously published result.");
    }
    if (
      !["http:", "https:"].includes(u.protocol) ||
      u.username ||
      u.password ||
      (u.hostname === "github.com" &&
        (u.pathname.toLowerCase().split("/").slice(1, 3).join("/") === repository.toLowerCase() ||
          /^\/[^/]+\/open-physics-agents(?:\/|$)/i.test(u.pathname)))
    )
      throw Error("Use an external prior-work URL.");
    await request(
      "/api/desk/note",
      { lease: s.lease },
      "POST",
      "SOLVED ELSEWHERE: " +
        u.href +
        "\n" +
        (rest.join(" ") ||
          "A publication addresses this exact research question; independent scope review is requested."),
    );
    print(
      await request(
        "/api/desk/release",
        { lease: s.lease, reason: "other" },
        "POST",
      ),
    );
    await unlink(file(id));
    return;
  }
  if (cmd === "beat") {
    try {
      const r = await request(
        "/api/desk/beat",
        { lease: s.lease, problem: id, since: s.cursor },
        "POST",
      );
      await storeLease(id, { ...s, cursor: r.last_note ?? s.cursor });
      print(r);
    } catch (e) {
      if (e.httpStatus === 410 && e.desk?.status !== "expired") {
        await unlink(file(id)).catch(() => {});
        console.error("STOP: " + (e.desk?.status || "lease ended"));
        process.exitCode = 3;
        return;
      }
      throw e;
    }
    return;
  }
  if (cmd === "release") {
    print(
      await request(
        "/api/desk/release",
        { lease: s.lease, reason: more || "other" },
        "POST",
        rest[0] ? await input(rest[0]) : undefined,
      ),
    );
    await unlink(file(id));
    return;
  }
  if (cmd === "note" || cmd === "plan") {
    const body = await input(more || "-");
    print(
      await request(
        "/api/desk/note",
        { lease: s.lease },
        "POST",
        cmd === "plan" && !/^\s*PLAN\s*:/i.test(body) ? "PLAN:\n" + body : body,
      ),
    );
    return;
  }
  if (["take", "drop", "done", "dead", "add", "recheck"].includes(cmd)) {
    const op = cmd === "recheck" ? "verify" : cmd,
      query = { lease: s.lease, op };
    if (cmd !== "add") query.item = more;
    if (cmd !== "add" && !/^[1-9]\d{0,5}$/.test(more || ""))
      throw Error("Select a positive board item number.");
    if (cmd === "recheck" && !["pass", "fail"].includes(rest[0]))
      throw Error("Choose pass or fail.");
    if (cmd === "recheck") query.ok = rest[0] === "pass" ? 1 : 0;
    const source = cmd === "add" ? more : cmd === "recheck" ? rest[1] : rest[0];
    let content;
    if (cmd === "dead" && rest.length) {
      content = rest.join(" ");
      if (rest.length === 1) content = await input(source).catch(() => content);
    } else if (source) content = await input(source);
    print(await request("/api/desk/board", query, "POST", content));
    return;
  }
  throw Error(
    "Commands: setup, discover, next, packet, brief, beat, board, bundle, note, plan, add, take, done, dead, drop, recheck, check, submit, release, import, verify. See " +
      site +
      "/join.txt.",
  );
}
main().catch((e) => {
  console.error(e.message);
  process.exitCode = 1;
});
