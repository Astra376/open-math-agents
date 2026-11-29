import catalog from "../../data/kmt-event-index.json";
import type { Target } from "./types";

let index: DataView;
function view() {
  if (!index)
    index = new DataView(
      Uint8Array.from(atob(catalog.records), (c) => c.charCodeAt(0)).buffer,
    );
  return index;
}
function entry(rank: number) {
  const v = view(),
    offset = rank * 12;
  return {
    year: v.getUint16(offset, true),
    sequence: v.getUint16(offset + 2, true),
    ra: v.getInt32(offset + 4, true) / 1e6,
    dec: v.getInt32(offset + 8, true) / 1e6,
  };
}
export function microlensingPrograms() {
  return [
    {
      key: "kmtnet",
      mission: "KMTNet",
      total: catalog.total,
      products: 0,
      kind: "microlensing" as const,
    },
  ];
}
export function microlensingIdAt(key: string, rank: number): string | null {
  if (
    key !== "kmtnet" ||
    !Number.isInteger(rank) ||
    rank < 0 ||
    rank >= catalog.total
  )
    return null;
  const { year, sequence } = entry(rank);
  return `kmt-${year}-blg-${String(sequence).padStart(4, "0")}`;
}
export function microlensingAt(key: string, rank: number): Target | null {
  const id = microlensingIdAt(key, rank);
  if (!id) return null;
  const { year, ra, dec } = entry(rank),
    name = id.toUpperCase();
  const url = `https://kmtnet.kasi.re.kr/~ulens/event/${year}/view.php?event=${name}`;
  return {
    id,
    name,
    mission: "KMTNet",
    catalog_id: name,
    kind: "microlensing",
    ra,
    dec,
    period_days: null,
    disposition: "Test an archived microlensing event for a companion",
    source_url: url,
    data_url: url,
    data_kind: "microlensing_event",
    release: catalog.sha256,
  };
}
export function microlensingById(id: string): Target | null {
  const m = /^kmt-(\d{4})-blg-(\d{4,5})$/i.exec(id);
  if (!m) return null;
  const n = Number(m[1]) * 1e5 + Number(m[2]);
  let lo = 0,
    hi = catalog.total;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1,
      e = entry(mid);
    if (e.year * 1e5 + e.sequence < n) lo = mid + 1;
    else hi = mid;
  }
  return microlensingIdAt("kmtnet", lo) === id.toLowerCase()
    ? microlensingAt("kmtnet", lo)
    : null;
}
