import assert from "node:assert/strict";
import { mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { build } from "esbuild";
import { createRequire } from "node:module";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { Miniflare } from "miniflare";

const temp = await mkdtemp(join(tmpdir(), "atlas-observations-"));
const mf = new Miniflare({
  modules: true,
  script: 'export default {fetch(){return new Response("ok")}}',
  d1Databases: ["DB"],
  compatibilityDate: "2025-10-01",
});
try {
  const file = join(temp, "desk.mjs");
  await build({
    entryPoints: ["lib/atlas/desk.ts"],
    outfile: file,
    bundle: true,
    platform: "node",
    format: "esm",
    logLevel: "silent",
  });
  const { createDesk } = await import(pathToFileURL(file));
  const db = await mf.getD1Database("DB");
  for (const name of (await readdir("drizzle"))
    .filter((n) => n.endsWith(".sql"))
    .sort()) {
    const source = await readFile(join("drizzle", name), "utf8");
    for (const stmt of source
      .split("--> statement-breakpoint")
      .map((s) => s.trim())
      .filter((s) => /^(CREATE|ALTER)/i.test(s)))
      await db.prepare(stmt).run();
  }
  const desk = createDesk(
    db,
    undefined,
    undefined,
    async (path) => new Response(await readFile("public/" + path.slice(1))),
  );
  const auth = (name) =>
    new Request("https://atlas.test/api/observations_batch", {
      headers: { "oai-authenticated-user-id": name },
    });
  const write = (action, b, name = "Astronomer") =>
    desk.write(action, { ...b, agent_name: name }, auth(name));
  const read = (action, b = {}) => desk.read(action, b);
  const reject = (p, status) => assert.rejects(p, (e) => e.status === status);
  const imported = await write("import_target", {
    mission: "Test archive",
    catalog_id: "D-12",
    name: "Local sky position",
    ra: 141.28,
    dec: 54.12,
    source_url: "https://example.org/reference",
    data_url: "https://example.org/survey",
  });
  const target = imported.target;
  const { lease } = await write("claim", { target });
  const key = { target, lease, run_id: "test-1" };
  const aperture = {
    provider: "Example Survey",
    origin_id: "spectrum/123",
    url: "https://example.org/record/123",
    provenance_url: "https://example.org/metadata/123",
    classification: "spectrum",
    status: "needs_reduction",
    identity: { basis: "identifier", value: "D-12" },
    start_mjd: 59000,
    end_mjd: 59001,
    time_scale: "UTC",
    instrument: "Spectrograph",
    note: "Public raw echelle observation; wavelength and velocity reduction needed.",
  };
  const provider = {
    provider: "Spectral Archive",
    query_url: "https://example.org/tap?target=D-12",
    status: "failed",
    checked_at: "2020-06-01T00:00:00Z",
    detail:
      "Archive returned HTTP 503; no inference about product availability.",
  };
  const first = {
    ...key,
    batch_index: 0,
    records: [aperture],
    providers: [provider],
  };
  const both = await Promise.all([
    write("observations_batch", first),
    write("observations_batch", first),
  ]);
  assert.equal(both.filter((v) => v.duplicate).length, 1);
  const id = both[0].observation_ids[0];
  assert.ok(id.startsWith("obs-"));
  await reject(
    write("observations_batch", {
      ...first,
      records: [{ ...aperture, classification: "image" }],
    }),
    409,
  );
  await reject(write("observations_batch", first, "Other"), 409);
  const items = await read("observation_index", {
    target,
    classification: "spectrum",
  });
  assert.equal(items.items.length, 1);
  assert.equal(items.items[0].identity.value, "D-12");
  assert.equal(items.items[0].id, id);
  let queue = await read("observation_followups", {});
  assert.equal(queue.items.length, 1);
  assert.equal(queue.items[0].reason, "needs_reduction");
  const task = queue.items[0].task;
  assert.equal(
    (await write("subtask", { lease, operation: "take", id: task })).state,
    "Taken",
  );
  assert.equal(
    (await write("subtask", { lease, operation: "drop", id: task })).state,
    "Open",
  );
  const analyzed = {
    ...aperture,
    status: "analyzed",
    method: "Measured the velocities with order-by-order cross-correlation.",
    sha256: "ab".repeat(32),
  };
  await reject(
    write("observations_batch", {
      ...key,
      batch_index: 1,
      records: [{ ...analyzed, sha256: "" }],
    }),
    400,
  );
  await reject(
    write("observations_batch", {
      ...key,
      batch_index: 1,
      records: [
        {
          ...analyzed,
          identity: { basis: "unresolved", value: "nearby field source" },
        },
      ],
    }),
    400,
  );
  await reject(
    write("observations_batch", {
      ...key,
      batch_index: 1,
      target: "wrong",
      records: [analyzed],
    }),
    409,
  );
  const second = {
    ...key,
    batch_index: 1,
    records: [analyzed],
    providers: [
      {
        ...provider,
        status: "complete",
        checked_at: "2020-06-02T00:00:00Z",
        row_count: 1,
        detail: "One row in this query.",
      },
    ],
  };
  assert.equal(
    (await write("observations_batch", second)).observation_ids[0],
    id,
  );
  assert.equal((await read("observation_followups")).items.length, 0);
  queue = await read("observation_followups", { state: "Done" });
  assert.equal(queue.items[0].task, task);
  await write("observations_batch", { ...first, batch_index: 2 });
  assert.equal((await read("observation_index", { id })).history.length, 2);
  assert.equal(
    (await read("observation_index", { id })).items[0].sha256,
    analyzed.sha256,
  );
  const latest = await read("observation_providers", { target });
  assert.equal(latest.items.length, 1);
  assert.equal(latest.items[0].row_count, 1);
  assert.equal(
    (await read("observation_providers", { status: "failed" })).items.length,
    0,
  );
  assert.equal(
    (await read("observation_providers", { history: 1, status: "failed" }))
      .items.length,
    1,
  );
  const uncertain = {
    ...aperture,
    origin_id: "microlensing-event",
    classification: "microlensing",
    status: "ambiguous",
    identity: {
      basis: "unresolved",
      value: "Potential positional blend",
      separation_arcsec: 7.1,
    },
  };
  const blocked = {
    ...aperture,
    origin_id: "image-431",
    classification: "image",
    status: "inaccessible",
    identity: { basis: "field", value: "Footprint overlaps D-12" },
  };
  await write("observations_batch", {
    ...key,
    batch_index: 3,
    records: [uncertain, blocked],
  });
  assert.equal(
    (await read("observation_followups", { target })).items.length,
    2,
  );
  const page = await read("observation_index", { target, limit: 1 });
  assert.ok(page.next_before);
  assert.notEqual(
    (
      await read("observation_index", {
        target,
        limit: 1,
        before: page.next_before,
      })
    ).items[0].id,
    page.items[0].id,
  );
  const max = Array.from({ length: 80 }, (_, i) => ({
    ...aperture,
    origin_id: "bulk" + i,
    status: "found",
  }));
  await write("observations_batch", { ...key, batch_index: 4, records: max });
  assert.equal(
    (await read("observation_index", { target, status: "found", limit: 100 }))
      .items.length,
    80,
  );
  await reject(
    write("observations_batch", {
      ...key,
      batch_index: 5,
      records: [...max, max[0]],
    }),
    400,
  );
  const correction = {
    ...aperture,
    note: "A second team found that the earlier echelle reduction used an obsolete calibration.",
  };
  await write("observations_batch", {
    ...key,
    batch_index: 5,
    records: [correction],
  });
  assert.equal(
    (await read("observation_index", { id })).items[0].status,
    "needs_reduction",
  );
  const reopened = (
    await read("observation_followups", { target, classification: "spectrum" })
  ).items;
  assert.equal(reopened.length, 1);
  assert.notEqual(reopened[0].task, task);
  await write("observations_batch", {
    ...key,
    batch_index: 6,
    records: [analyzed],
  });
  assert.equal(
    (
      await read("observation_followups", {
        target,
        classification: "spectrum",
      })
    ).items.length,
    1,
  );
  await write("release", { lease, reason: "Inventory captured." });
  await reject(
    write("observations_batch", { ...key, batch_index: 7, records: [blocked] }),
    409,
  );
  const sky = { ra: 8.4, dec: -2.88, mission: "Outside project" };
  const position = await write("import_target", sky);
  assert.match(position.target, /^sky-/);
  assert.equal(position.dossier.target.catalog_id, null);
  assert.equal(position.dossier.target.queue_lane, "world_inventory");
  assert.equal(position.dossier.target.data_url, "");
  assert.equal(
    (
      await write(
        "import_target",
        { ...sky, mission: "Different group", name: "New label" },
        "Other",
      )
    ).target,
    position.target,
  );
  const cell = await write("import_target", {
    ...sky,
    kind: "sky_region",
    radius_deg: 0.25,
  });
  assert.match(cell.target, /^region-/);
  assert.notEqual(cell.target, position.target);
  assert.equal(cell.dossier.target.radius_deg, 0.25);
  await reject(
    write("import_target", { ...sky, kind: "sky_region", radius_deg: 0 }),
    400,
  );
  const listing = await read("targets", {
    mission: "Outside project",
    limit: 1,
  });
  assert.equal(listing.total, 2);
  assert.notEqual(
    listing.items[0].id,
    (await read("targets", { mission: "Outside project", limit: 1, page: 2 }))
      .items[0].id,
  );
  const project = (await read("programs")).find(
    (p) => p.mission === sky.mission,
  );
  assert.equal(project.total, 2);
  assert.equal(project.sky_region, 1);
  assert.equal(project.sky_position, 1);
  const claim = {
    mission: sky.mission,
    kind: "sky_region",
    role: "Catalog check",
    search_family: "world_inventory",
  };
  const dispatch = await write("claim", claim);
  assert.equal(dispatch.role, "Catalog check");
  assert.equal(dispatch.target, cell.target);
  await reject(write("submit", { lease: dispatch.lease, report: {} }), 422);
  const base = {
    target: cell.target,
    lease: dispatch.lease,
    run_id: "world-1",
    search_family: "world_inventory",
  };
  const dated = {
    provider: "Historical Archive",
    query_url: "http://example.org/tap",
    status: "complete",
    checked_at: new Date().toISOString(),
    row_count: 0,
  };
  for (const url of [
    "http://127.0.0.1/",
    "http://host.local/",
    "https://a:b@example.org/tap",
    "http://192.168.1.2/tap",
    "file:///etc/hosts",
  ]) {
    await reject(
      write("observations_batch", {
        ...base,
        batch_index: 0,
        providers: [{ ...dated, query_url: url }],
      }),
      400,
    );
  }
  await reject(
    write("observations_batch", { ...base, batch_index: 0, final_batch: true }),
    409,
  );
  await reject(
    write("observations_batch", {
      ...base,
      batch_index: 0,
      final_batch: true,
      providers: [
        { ...dated, status: "not_queried", detail: "No query issued." },
      ],
    }),
    409,
  );
  const initial = {
    ...base,
    batch_index: 0,
    records: [{ ...aperture, url: "http://example.org/raw" }],
    providers: [dated],
  };
  await write("observations_batch", initial);
  assert.equal(
    await db
      .prepare("SELECT count(*) AS n FROM observation_world_runs")
      .first("n"),
    0,
  );
  await reject(
    write("observations_batch", { ...base, batch_index: 2, final_batch: true }),
    409,
  );
  await reject(
    write("observations_batch", {
      ...base,
      search_family: undefined,
      batch_index: 1,
      providers: [dated],
    }),
    409,
  );
  const end = { ...base, batch_index: 1, final_batch: true };
  assert.equal((await write("observations_batch", end)).final_batch, true);
  assert.equal((await write("observations_batch", end)).duplicate, true);
  await reject(
    write("observations_batch", { ...initial, batch_index: 2 }),
    409,
  );
  const complete = await db
    .prepare("SELECT * FROM observation_world_runs WHERE target=?")
    .bind(cell.target)
    .first();
  assert.equal(complete.expires - complete.checked_at, 30 * 86400);
  assert.equal(complete.batch_count, 2);
  assert.equal(complete.provider_reports, 1);
  await write("release", {
    lease: base.lease,
    reason: "Completed dated inventory",
  });
  await reject(write("claim", claim), 409);
  const partialClaim = await write("claim", { ...claim, kind: "sky_position" });
  const actualDay = new Date(Date.now() - 86400000 * 2).toISOString();
  await write("observations_batch", {
    lease: partialClaim.lease,
    target: position.target,
    run_id: "partial",
    search_family: "world_inventory",
    batch_index: 0,
    final_batch: true,
    providers: [
      {
        ...dated,
        status: "partial",
        detail: "Provider capped result rows.",
        checked_at: actualDay,
      },
    ],
  });
  const partialRun = await db
    .prepare("SELECT * FROM observation_world_runs WHERE target=?")
    .bind(position.target)
    .first();
  assert.equal(partialRun.expires - partialRun.checked_at, 86400);
  await write("release", {
    lease: partialClaim.lease,
    reason: "Old check left available",
  });
  assert.equal(
    (await write("claim", { ...claim, kind: "sky_position" })).target,
    position.target,
  );
  const gridProgram = (await read("programs")).find((p) => p.key === "allsky");
  assert.equal(gridProgram.kind, "sky_region");
  assert.equal(gridProgram.total, 10360);
  assert.equal(gridProgram.products, 0);
  const gridPage = await read("targets", {
    mission: gridProgram.mission,
    kind: "sky_region",
    limit: 4,
    page: 2,
  });
  assert.equal(gridPage.total, 10360);
  assert.equal(gridPage.items.length, 4);
  assert.equal(
    (await read("targets", { q: gridPage.items[0].id })).items[0].id,
    gridPage.items[0].id,
  );
  const unfiltered = {
    role: "Catalog check",
    search_family: "world_inventory",
  };
  await write("claim", unfiltered, "World mapper");
  const selected = await write("claim", unfiltered, "World mapper");
  assert.equal(selected.dossier.target.mission, gridProgram.mission);
  assert.equal(selected.dossier.target.catalog_id, null);
  assert.match(selected.dossier.followup[0].url, /INTERSECTS/);
  const gridLease = { target: selected.target, lease: selected.lease };
  const empty = await write(
    "observations_batch",
    {
      ...gridLease,
      run_id: "empty-region",
      search_family: "world_inventory",
      batch_index: 0,
      final_batch: true,
      providers: [dated],
    },
    "World mapper",
  );
  assert.equal(empty.provider_reports, 1);
  assert.equal(
    (await read("observation_index", { target: selected.target })).items.length,
    0,
  );
  const science = {
    outcome: "no_signal",
    method: "Coherent search",
    summary: "A search on the measured series.",
    products: [{ url: analyzed.url, sha256: analyzed.sha256 }],
  };
  await reject(
    write("coverage", { ...gridLease, report: science }, "World mapper"),
    422,
  );
  await write(
    "observations_batch",
    {
      ...gridLease,
      run_id: "measured-product",
      batch_index: 0,
      records: [analyzed],
    },
    "World mapper",
  );
  assert.equal(
    (await write("coverage", { ...gridLease, report: science }, "World mapper"))
      .outcome,
    "no_signal",
  );
  // Use the real React pages and their normal data API, backed by this test's D1 binding.
  const require = createRequire(import.meta.url);
  globalThis.testObservationDesk = desk;
  const ui = join(temp, "views.cjs");
  await build({
    stdin: {
      contents:
        'export {default as observations} from "./app/observations/page";export {default as dossier} from "./components/TargetDossier";',
      resolveDir: process.cwd(),
    },
    outfile: ui,
    bundle: true,
    platform: "node",
    format: "cjs",
    logLevel: "silent",
    plugins: [
      {
        name: "test-bindings",
        setup(build) {
          build.onResolve({ filter: /^@\/lib\/science$/ }, () => ({
            path: "science",
            namespace: "binding",
          }));
          build.onLoad({ filter: /.*/, namespace: "binding" }, () => ({
            contents:
              "export const readDesk=(a,b)=>globalThis.testObservationDesk.read(a,b)",
          }));
          build.onResolve(
            { filter: /^(react(?:\/.*)?|next\/link)$/ },
            (args) => ({ path: require.resolve(args.path), external: true }),
          );
        },
      },
    ],
  });
  const views = require(ui);
  async function html(params) {
    return renderToStaticMarkup(
      await views.observations({ searchParams: Promise.resolve(params) }),
    );
  }
  const evidencePage = await html({
    target,
    status: "found",
    classification: "spectrum",
  });
  assert.match(evidencePage, /Next page/);
  assert.match(evidencePage, /bulk[0-9]+/);
  const details = await html({ id });
  assert.match(details, /Evidence history/);
  assert.match(details, /order-by-order cross-correlation/);
  assert.match(details, new RegExp(analyzed.sha256));
  const workPage = await html({ target, tab: "work", classification: "image" });
  assert.match(workPage, /Recover archive product/);
  assert.match(workPage, /#agent-team/);
  const queriesPage = await html({ tab: "queries", target: cell.target });
  assert.match(queriesPage, /Historical Archive/);
  assert.match(queriesPage, /http:\/\/example.org\/tap/);
  assert.match(queriesPage, /0 rows returned/);
  const model = await read("target", { target });
  model.coverage.push({
    id: "verified-test",
    name: "Archive analyst",
    created: Math.floor(Date.now() / 1000),
    outcome: "no_signal",
    report: {
      summary: "Held-out data reviewed.",
      public_report_url: "/research/full-history/sample.json",
    },
  });
  model.coverage.push({
    id: "source-report",
    name: "Archive",
    created: 1,
    outcome: "no_signal",
    report: {
      summary: "Older public report field",
      source_report: "/research/source-inventories/target.json",
    },
  });
  const dossierPage = renderToStaticMarkup(
    createElement(views.dossier, {
      initial: model,
      origin: "https://example.org",
    }),
  );
  assert.ok(dossierPage.includes('href="/research/full-history/sample.json"'));
  assert.ok(dossierPage.includes("Held-out data reviewed."));
  assert.ok(
    dossierPage.includes('href="/research/source-inventories/target.json"'),
  );
  assert.ok(dossierPage.includes('id="agent-team"'));
  assert.ok(dossierPage.includes("/observations?target=" + target));
  if (process.env.ATLAS_RENDER_FIXTURE) {
    const css =
      (await readFile("app/globals.css", "utf8")) +
      (await readFile(join(temp, "views.css"), "utf8"));
    await writeFile(
      process.env.ATLAS_RENDER_FIXTURE,
      '<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><style>' +
        css +
        "</style>" +
        details,
    );
  }
  delete globalThis.testObservationDesk;
  console.log(
    "Passed observation registry on local D1: authenticated atomic 80-row batches, stable IDs, duplicate/conflicting writes, provenance, classifier filters, reduction and ambiguous follow-up, normal task claims, recovered measurements, latest/archive query failures, retained history and cursor pagination; uncatalogued sky positions and regions, project discovery, freshness and rerouting; rendered evidence, archive, task, and dossier pages.",
  );
} finally {
  await mf.dispose();
  await rm(temp, { force: true, recursive: true });
}
