import inventory from "../../public/research/corot/inventory.json";
import type { Target } from "./types";
import catalog from "../../public/research/corot/catalog-associations.json";
import transitCatalog from "../../public/research/corot/transit-catalog.json";
const clocks: Record<string, unknown[]> = catalog.hosts;
const titles: Record<string, string> = transitCatalog.tables;
const transitRows = transitCatalog.rows;
function publishedEvents(host: number) {
  let lo = 0,
    hi = transitRows.length;
  while (lo < hi) {
    const m = (lo + hi) >>> 1;
    if (Number(transitRows[m][0]) < host) lo = m + 1;
    else hi = m;
  }
  const events = [];
  for (let i = lo; i < transitRows.length && transitRows[i][0] === host; i++) {
    const [, table, run, nature, epoch, period, duration, depth, limit] =
      transitRows[i];
    const measured = table === 2 || table === 5 || table === 6;
    events.push({
      name: `CoRoT ${host} · ${run} · table A${table}`,
      match: "id",
      disposition: titles[String(table)],
      nature_code: nature,
      period_days: measured ? period : null,
      period_bound_days: !measured && limit ? period : null,
      period_qualifier: limit || null,
      epoch_jd: epoch,
      epoch_time_standard: "BJD (scale unspecified)",
      duration_hours: duration,
      depth_percent: depth,
      source: "Deleuil et al. 2018 CoRoT transit catalogue",
      source_url: `https://vizier.cfa.harvard.edu/viz-bin/VizieR-5?-source=J%2FA%2BA%2F619%2FA97%2Ftablea${table}&CoRoT=${host}`,
    });
  }
  return events;
}

export const corotProgram = {
  key: "corot",
  mission: "CoRoT",
  total: inventory.hosts,
  products: inventory.products,
  kind: "blind",
};
const corrections: Record<
  string,
  Record<string, number[]>
> = inventory.product_coordinate_changes;
type Assets = (path: string) => Promise<Response>;
type Shard = (typeof inventory.shards)[number];
const cached = new Map<string, Promise<number[][]>>();
async function rows(shard: Shard, assets: Assets) {
  let page = cached.get(shard.path);
  if (!page) {
    page = (async () => {
      const res = await assets("/research/corot/" + shard.path);
      if (!res.ok) throw Error("CoRoT catalogue shard unavailable");
      const bytes = new Uint8Array(await res.arrayBuffer());
      const data =
        bytes[0] === 31 && bytes[1] === 139
          ? await new Response(
              new Blob([bytes])
                .stream()
                .pipeThrough(new DecompressionStream("gzip")),
            ).json()
          : JSON.parse(new TextDecoder().decode(bytes));
      if (
        !Array.isArray(data) ||
        data.length !== shard.length ||
        data[0][0] !== shard.min_id ||
        data[data.length - 1][0] !== shard.max_id
      )
        throw Error("CoRoT catalogue shard does not match its manifest");
      return data as number[][];
    })();
    if (cached.size >= 4) cached.delete(cached.keys().next().value!);
    cached.set(shard.path, page);
    page.catch(() => {
      if (cached.get(shard.path) === page) cached.delete(shard.path);
    });
  }
  return page;
}
function dossier(row: number[]): Target {
  const [id, ra5, dec5, ...patterns] = row;
  const name = "CoRoT " + id;
  const localEvents = publishedEvents(id);
  const planetarySystems = clocks[id] || [];
  const products = patterns.map((index) => {
    const [run, mode, start, end] = inventory.templates[index];
    const filename =
      "EN2_STAR_" +
      mode +
      "_" +
      String(id).padStart(10, "0") +
      "_" +
      start +
      "_" +
      end +
      ".fits";
    const coordinates = corrections[id]?.[index] || [ra5, dec5];
    return {
      url:
        inventory.product_base_url +
        "N2-4.4/" +
        start.slice(0, 4) +
        "/" +
        start.slice(4, 6) +
        "/" +
        start.slice(6, 8) +
        "/" +
        filename,
      filename,
      mission: "CoRoT",
      format: "corot",
      pipeline: "N2-4.4",
      band: "white",
      native_run: run,
      corot_id: id,
      expected_target: name,
      segment: index,
      ra: coordinates[0] / 1e5,
      dec: coordinates[1] / 1e5,
    };
  });
  return {
    id: "corot-" + id,
    name,
    mission: "CoRoT",
    catalog_id: name,
    kind: "blind",
    period_days: null,
    ra: ra5 / 1e5,
    dec: dec5 / 1e5,
    disposition: corrections[id]
      ? "Position differs between native runs; verify each aperture"
      : "Search archived stellar flux for an unreported signal",
    release: inventory.release,
    source_url:
      "https://vizier.cfa.harvard.edu/viz-bin/VizieR-5?-source=B/corot/Faint_star&CoRoT=" +
      id,
    known_ephemerides: [...planetarySystems, ...localEvents],
    catalog_status: {
      as_of: catalog.checked_at.slice(0, 10),
      matched: planetarySystems.length + localEvents.length > 0,
      exact_id_events: localEvents.length,
      positional_events: planetarySystems.length,
      radius_arcsec: 2,
      sources: [
        "NASA Exoplanet Archive PS",
        "Deleuil et al. 2018 (six CoRoT tables)",
      ],
      interpretation:
        "Review reported events and binary classifications before reporting an additional signal.",
    },
    catalog_scope: [catalog.scope, transitCatalog.scope].join(" "),
    data_url: products[0].url,
    data_kind: "observations",
    products,
    segment_count: new Set(products.map((p) => p.native_run)).size,
    segment_type: "observing run",
    observation_count: products.length,
  };
}
export async function corotAt(
  rank: number,
  assets: Assets,
): Promise<Target | null> {
  if (!Number.isInteger(rank) || rank < 0 || rank >= inventory.hosts)
    return null;
  const shard = inventory.shards[Math.floor(rank / inventory.shard_size)];
  return dossier((await rows(shard, assets))[rank - shard.start]);
}
export async function corotById(
  raw: string,
  assets: Assets,
): Promise<Target | null> {
  const match = /^corot[ -](\d{9})$/i.exec(raw);
  if (!match) return null;
  const id = Number(match[1]),
    shard = inventory.shards.find((s) => id >= s.min_id && id <= s.max_id);
  if (!shard) return null;
  const page = await rows(shard, assets);
  let lo = 0,
    hi = page.length;
  while (lo < hi) {
    const m = (lo + hi) >>> 1;
    if (page[m][0] < id) lo = m + 1;
    else hi = m;
  }
  return lo < page.length && page[lo][0] === id ? dossier(page[lo]) : null;
}
