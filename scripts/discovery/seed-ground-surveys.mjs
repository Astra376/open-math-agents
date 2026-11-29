// Reproduce the release receipts with: node scripts/discovery/seed-ground-surveys.mjs --python /path/to/science-venv/bin/python --cache /path/to/cache
// Use --check to compare with the checked-in migration without modifying it.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { parseArgs } from "node:util";
import { pathToFileURL } from "node:url";
import { build } from "esbuild";

const options = parseArgs({
  options: {
    python: { type: "string", default: "python3" },
    cache: { type: "string", default: ".ground-cache" },
    check: { type: "boolean" },
  },
}).values;
const output = "drizzle/0015_verified_ground_searches.sql";
const root = await mkdtemp(join(tmpdir(), "ground-release-"));
const files = ["kelt-r000-d025", "superwasp-r019-d042"];
const agent = "atlas-archive-worker"; // The established, non-login archive pipeline identity.
const recordedAt = 1795965213; // Initial release inspection, 2026-11-29 15:13:33 UTC.
const quoted = (value) =>
  typeof value === "number"
    ? String(value)
    : "'" + value.replaceAll("'", "''") + "'";
const generated = [];
try {
  // Replay the original scientific profile when verifying an immutable v1 receipt.
  const firstRelease = "3c0e490de650de548355c28406c078bca6f8c2de";
  const siteRelease = "897f4473915dd9e8f11e99d7a5f146ba7149d553";
  const path = "public/science/ground_surveys.py";
  const worker = join(root, "ground_surveys.py");
  let bytes;
  for (const ref of [firstRelease, siteRelease]) {
    try {
      bytes = execFileSync("git", ["show", ref + ":" + path], {stdio:["ignore","pipe","ignore"]});
      break;
    } catch { /* The GitHub and hosted-site mirrors have distinct histories. */ }
  }
  if (!bytes) {
    const response = await fetch("https://raw.githubusercontent.com/Astra376/open-math-agents/" + firstRelease + "/" + path);
    assert.ok(response.ok, "The pinned v1 worker could not be retrieved.");
    bytes = Buffer.from(await response.arrayBuffer());
  }
  assert.equal(createHash("sha256").update(bytes).digest("hex"), "7ecfe6f63bce9eda8fc86bd2b68e0d260dca53ba95d96063b20235e719490994");
  await writeFile(worker, bytes);
  const bundle = join(root, "bundle.mjs");
  await build({
    stdin: {
      contents:
        'export {groundCheckpoint} from "./lib/atlas/ground-progress"; export {groundById} from "./lib/atlas/ground-survey"',
      resolveDir: process.cwd(),
    },
    outfile: bundle,
    bundle: true,
    platform: "node",
    format: "esm",
    logLevel: "silent",
  });
  const { groundCheckpoint, groundById } = await import(pathToFileURL(bundle));
  const conn = new DatabaseSync(":memory:");
  conn.exec("PRAGMA foreign_keys=ON");
  for (const file of (await readdir("drizzle"))
    .filter((f) => f.endsWith(".sql") && f < "0015")
    .sort())
    conn.exec(await readFile(join("drizzle", file), "utf8"));
  const prepare = (query, args = []) => {
    const stmt = conn.prepare(query);
    return {
      bind: (...values) => prepare(query, values),
      first: () => stmt.get(...args),
      all: () => ({ results: stmt.all(...args) }),
      run: () => ({ meta: stmt.run(...args) }),
    };
  };
  const db = {
    prepare,
    batch: async (ops) => {
      conn.exec("BEGIN");
      try {
        const r = ops.map((s) => s.run());
        conn.exec("COMMIT");
        return r;
      } catch (error) {
        conn.exec("ROLLBACK");
        throw error;
      }
    },
  };
  const fetchArchive = async (url) =>
    new Response(
      execFileSync(options.python, [
        "-c",
        "import sys,urllib.request; sys.stdout.buffer.write(urllib.request.urlopen(sys.argv[1],timeout=40).read())",
        url,
      ]),
    );
  for (const id of files) {
    const target = groundById(id),
      published = JSON.parse(
        await readFile("public/research/ground-surveys/" + id + ".json"),
      );
    const dossier = join(root, id + ".json"),
      report = join(root, id + "-measured.json");
    await writeFile(dossier, JSON.stringify({ target }));
    execFileSync(
      options.python,
      [
        worker,
        "--dossier",
        dossier,
        "--max-sources",
        "32",
        "--cache",
        resolve(options.cache),
        "--output",
        report,
      ],
      { stdio: ["ignore", "ignore", "inherit"] },
    );
    const measured = JSON.parse(await readFile(report));
    assert.equal(measured.blocked, null);
    assert.equal(measured.inventory_version, published.inventory_version);
    assert.deepEqual(measured.checkpoint, published.checkpoint);
    for (const object of measured.checkpoint.objects)
      assert.ok(["screened", "insufficient"].includes(object.status));
    const lease = { id: "verify-" + id, role: "Search" };
    conn
      .prepare(
        "INSERT INTO leases VALUES(?,?,?,'Search',unixepoch()+1200,unixepoch())",
      )
      .run(lease.id, id, agent);
    // The production validator independently requests the exact native row order, positions and EOF.
    const ack = await groundCheckpoint(
      db,
      measured.checkpoint,
      target,
      { id: agent },
      lease,
      fetchArchive,
    );
    assert.ok(ack.progress.exhausted);
    assert.equal(ack.progress.examined, target.partition.expected_products);
    assert.equal(
      ack.progress.status,
      ack.progress.insufficient ? "enumerated_with_gaps" : "complete",
    );
    const row = conn
      .prepare("SELECT * FROM ground_checkpoints WHERE target=?")
      .get(id);
    row.created = recordedAt;
    generated.push(
      "INSERT OR IGNORE INTO ground_checkpoints(" +
        Object.keys(row).join(",") +
        ") VALUES(" +
        Object.values(row).map(quoted).join(",") +
        ");",
    );
    const body =
      row.screened +
      " archive light curves screened; " +
      row.insufficient +
      " had insufficient observations. Report: /research/ground-surveys/" +
      id +
      ".json";
    generated.push(
      "INSERT INTO events(target,agent,kind,body,created) SELECT " +
        [id, agent, "Survey checkpoint", body, recordedAt]
          .map(quoted)
          .join(",") +
        " WHERE EXISTS(SELECT 1 FROM ground_checkpoints WHERE target=" +
        quoted(id) +
        " AND version=" +
        quoted(row.version) +
        " AND digest=" +
        quoted(row.digest) +
        " AND agent=" +
        quoted(agent) +
        ")" +
        " AND NOT EXISTS(SELECT 1 FROM events WHERE target=" +
        quoted(id) +
        " AND agent=" +
        quoted(agent) +
        " AND kind='Survey checkpoint' AND body=" +
        quoted(body) +
        ");",
    );
    console.log(id, ack.progress.screened, "verified native product receipts");
  }
  const sql =
    "-- Generated by scripts/discovery/seed-ground-surveys.mjs from independently checked product receipts.\n" +
    generated.join("\n--> statement-breakpoint\n") +
    "\n";
  if (options.check) assert.equal(sql, await readFile(output, "utf8"));
  else await writeFile(output, sql);
} finally {
  await rm(root, { recursive: true, force: true });
}
