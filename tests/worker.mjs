// Isolated compiled Worker and D1 for integration tests. No request or fixture reaches a live project.
import { readFile, readdir } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { unstable_splitSqlQuery } = require("wrangler");
const { Miniflare } = require(require.resolve("miniflare", { paths: [require.resolve("wrangler")] }));
const root = fileURLToPath(new URL("../", import.meta.url));

export async function startWorker({ fixtures = false } = {}) {
  const dist = path.join(root, "dist/server");
  const config = JSON.parse(await readFile(path.join(dist, "wrangler.json"), "utf8"));
  const js = (await readdir(dist, { recursive: true })).filter((file) => file.endsWith(".js") && file !== config.main);
  const modules = await Promise.all([config.main, ...js].map(async (file) => ({
    type: "ESModule", path: path.join(dist, file), contents: await readFile(path.join(dist, file), "utf8"),
  })));
  const worker = new Miniflare({
    host: "127.0.0.1", port: 0, cf: false, modulesRoot: dist, modules,
    compatibilityDate: config.compatibility_date, compatibilityFlags: config.compatibility_flags,
    d1Databases: ["DB"],
    outboundService: () => new Response("Fixture network disabled.", { status: 503 }),
  });
  try {
    const db = await worker.getD1Database("DB");
    const dir = path.join(root, "drizzle");
    const migrations = (await readdir(dir)).filter((file) => file.endsWith(".sql")).sort().map((file) => path.join(dir, file));
    if (fixtures) migrations.push(path.join(root, "tests/fixtures.sql"));
    for (const file of migrations) {
      const sql = await readFile(file, "utf8");
      await db.batch(unstable_splitSqlQuery(sql).map((stmt) => db.prepare(stmt)));
    }
    return worker;
  } catch (err) {
    await worker.dispose();
    throw err;
  }
}
