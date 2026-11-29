import inventory from "../../data/ground-survey-index.json";
import type {Target} from "./types";

type Survey = keyof typeof inventory;
export type GroundPartition = {
  survey: Survey;
  table: string;
  predicate: string;
  partition_key: string;
  expected_products: number;
  priority_products: number;
  inventory_version: string;
  calibration_url: string;
  id_column: string;
  order_columns: string[];
  tap_url: string;
  ra_min: number;
  ra_max: number;
  dec_min: number;
  dec_max: number;
};
export type GroundTarget = Target & {kind: "ground_partition"; partition: GroundPartition};

const tap = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync";
const sources = {
  superwasp: {
    docs: "https://exoplanetarchive.ipac.caltech.edu/docs/API_superwasptimeseries_columns.html",
    order: ["sourceid"],
    columns: "sourceid,tile,ra,dec,hjdstart,hjdstop,hjd_ref,npts,wasp_mag",
  },
  kelt: {
    docs: "https://exoplanetarchive.ipac.caltech.edu/docs/KELT.html",
    order: ["kelt_sourceid", "kelt_orientation", "proc_type", "kelt_proc_version"],
    columns: "kelt_sourceid,kelt_field,kelt_orientation,proc_type,kelt_proc_version,ra,dec,bjdstart,bjdstop,npts,kelt_mag",
  },
};
const unpacked = new Map<Survey, {cells: DataView; rank: DataView}>();
function data(survey: Survey) {
  let views = unpacked.get(survey);
  if (!views) {
    const unpack = (s: string) => new DataView(Uint8Array.from(atob(s), c => c.charCodeAt(0)).buffer);
    views = {cells: unpack(inventory[survey].cells), rank: unpack(inventory[survey].rank)};
    unpacked.set(survey, views);
  }
  return views;
}

function fieldId(survey: Survey, cell: number) {
  return `${survey}-r${String(Math.floor(cell / 180)).padStart(3, "0")}-d${String(cell % 180).padStart(3, "0")}`;
}

function validRank(key: string, rank: number): key is Survey {
  return (key === "superwasp" || key === "kelt") && Number.isInteger(rank) && rank >= 0 && rank < inventory[key].total;
}

export function groundIdAt(key: string, rank: number): string | null {
  if (!validRank(key, rank)) return null;
  const {cells, rank: order} = data(key);
  return fieldId(key, cells.getUint16(order.getUint16(2 * rank, true) * 6, true));
}

// Keep most ranked choices in the archive-quality order. Spread the remaining
// choices across that order to sample fields outside the current preference.
const explorationStride = 8;
const offsets = new Map<number, number>();
function relativelyPrimeStep(size: number) {
  const cached = offsets.get(size);
  if (cached !== undefined) return cached;
  const gcd = (a:number, b:number):number => b ? gcd(b, a % b) : a;
  let step = Math.max(1, Math.floor(size * (Math.sqrt(5) - 1) / 2));
  while (gcd(step, size) !== 1) step++;
  offsets.set(size, step);
  return step;
}

export function groundQueueIdAt(key: string, index: number) {
  if (!validRank(key, index)) return null;
  const groups = Math.floor(inventory[key].total / explorationStride);
  if ((index + 1) % explorationStride || !groups) return groundIdAt(key, index);
  const block = Math.floor(index / explorationStride);
  const scattered = (Math.floor(groups / 2) + block * relativelyPrimeStep(groups)) % groups;
  return groundIdAt(key, (scattered + 1) * explorationStride - 1);
}

function targetAt(survey: Survey, index: number): GroundTarget {
  const meta = inventory[survey], view = data(survey).cells;
  const cell = view.getUint16(6 * index, true);
  const count = view.getUint16(6 * index + 2, true);
  const priority = view.getUint16(6 * index + 4, true);
  const ra = Math.floor(cell / 180), dec = cell % 180 - 90;
  const id = fieldId(survey, cell);
  const predicate = `ra >= ${ra} AND ra < ${ra + 1} AND dec >= ${dec} AND dec ${dec === 89 ? "<=" : "<"} ${dec + 1}`;
  const spec = sources[survey];
  const query = `SELECT ${spec.columns} FROM ${meta.table} WHERE ${predicate} ORDER BY ${spec.order.join(",")}`;
  const params = new URLSearchParams({QUERY: query, FORMAT: "csv", MAXREC: String(count + 1)});
  return {
    id, name: `${meta.mission} field at RA ${ra}°, Dec ${dec}°`, mission: meta.mission,
    catalog_id: null, kind: "ground_partition", disposition: "Search archived light curves for unreported transits",
    ra: ra + 0.5, dec: dec + 0.5, period_days: null, source_url: spec.docs, data_url: tap + "?" + params,
    data_kind: "archive_partition", observation_count: count, release: meta.inventory_version,
    partition: {
      survey, table: meta.table, partition_key: id, predicate,
      expected_products: count, priority_products: priority, inventory_version: meta.inventory_version,
      calibration_url: "/research/calibration/summary.json",
      id_column: spec.order[0], order_columns: [...spec.order], tap_url: tap,
      ra_min: ra, ra_max: ra + 1, dec_min: dec, dec_max: dec + 1,
    },
  };
}

export function groundPrograms() {
  return (Object.keys(inventory) as Survey[]).map(key => ({
    key, mission: inventory[key].mission, total: inventory[key].total, products: inventory[key].products,
    kind: "ground_partition" as const,
  }));
}

export function groundAt(key: string, rank: number): GroundTarget | null {
  if (!validRank(key, rank)) return null;
  return targetAt(key, data(key).rank.getUint16(2 * rank, true));
}

export function groundById(id: string): GroundTarget | null {
  const match = /^(superwasp|kelt)-r(\d{3})-d(\d{3})$/.exec(id);
  if (!match) return null;
  const survey = match[1] as Survey, ra = Number(match[2]), decIndex = Number(match[3]);
  if (ra >= 360 || decIndex >= 180) return null;
  const cell = ra * 180 + decIndex, cells = data(survey).cells, count = inventory[survey].total;
  let lo = 0, hi = count;
  while (lo < hi) {
    const mid = lo + Math.floor((hi - lo) / 2);
    if (cells.getUint16(6 * mid, true) < cell) lo = mid + 1;
    else hi = mid;
  }
  return lo < count && cells.getUint16(6 * lo, true) === cell ? targetAt(survey, lo) : null;
}
