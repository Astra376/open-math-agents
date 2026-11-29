import assert from "node:assert/strict";
import { readFile, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { build } from "esbuild";

const dir = await mkdtemp(join(tmpdir(), "corot-index-"));
try {
  const file = join(dir, "search.mjs");
  await build({
    entryPoints: ["lib/atlas/discovery.ts"],
    outfile: file,
    format: "esm",
    platform: "node",
    bundle: true,
    logLevel: "silent",
  });
  const { createDiscovery, programs } = await import(pathToFileURL(file));
  const seen = [];
  const desk = createDiscovery(async (path) => {
    seen.push(path);
    assert.match(path, /^\/research\/corot\/hosts\/\d\d\.json\.gz$/);
    return new Response(await readFile(join("public", path)));
  });
  const release = JSON.parse(
    await readFile("public/research/corot/inventory.json", "utf8"),
  );
  const survey = programs().find((p) => p.key === "corot");
  assert.equal(survey.total, release.hosts);
  assert.equal(survey.products, release.products);
  const boundary = await desk.list(
    "CoRoT",
    "blind",
    "",
    release.shard_size - 1,
    2,
  );
  assert.equal(boundary.total, release.hosts);
  assert.deepEqual(
    boundary.items.map((t) => t.id),
    [release.shards[0].max_id, release.shards[1].min_id].map(
      (x) => "corot-" + x,
    ),
  );
  assert.equal(seen.length, 2);
  const control = await desk.lookup("CoRoT 102890318");
  assert(control.known_ephemerides.some((e) => e.name === "CoRoT-1 b"));
  assert.equal(
    control.products[0].filename,
    "EN2_STAR_CHR_0102890318_20070206T133547_20070402T070302.fits",
  );
  assert.equal(
    (await desk.list("CoRoT", "blind", "corot-102890318", 0, 1)).items[0].id,
    control.id,
  );
  const binary = await desk.lookup("corot-102794135");
  assert(
    binary.known_ephemerides.some(
      (e) =>
        e.disposition === "Contact binaries parameters" &&
        e.period_days === 0.263893,
    ),
  );
  const single = await desk.lookup("corot-100887662");
  assert(
    single.known_ephemerides.some(
      (e) => e.period_bound_days === 142 && e.period_days === null,
    ),
  );
  const end = await desk.list("CoRoT", "blind", "", release.hosts - 1, 3);
  assert.equal(end.items[0].id, "corot-" + release.shards.at(-1).max_id);
  assert.equal(end.items.length, 1);
  assert.equal(await desk.lookup("corot-999999999"), null);
  const lens = await desk.lookup("kmt-2019-blg-0371");
  assert.equal(lens.kind, "microlensing");
  const lensRow = (await desk.list("KMTNet", "microlensing", lens.id, 0, 1))
    .items[0];
  assert.equal(lensRow.id, lens.id);
  const different = await desk.lookup("corot-400007765");
  assert(new Set(different.products.map((p) => p.ra + "/" + p.dec)).size > 1);
  console.log(
    "CoRoT and KMTNet mission pagination, lookup, catalogue identity and product URLs verified.",
  );
} finally {
  await rm(dir, { recursive: true, force: true });
}
