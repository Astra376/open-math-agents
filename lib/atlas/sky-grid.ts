import type { Target } from "./types";

export const allSkyMission = "All-sky archive search";
const radians = Math.PI / 180;
const bands = Array.from({ length: 90 }, (_, index) => {
  const dec = -89 + 2 * index;
  const count = Math.ceil(180 * Math.cos(dec * radians));
  const width = 360 / count;
  // cos(distance) decreases with |delta RA|. On the outer meridian it is
  // positive throughout this short latitude band and its second derivative
  // is -cos(distance), so the farthest point lies at one of the two corners.
  const corner = (lat: number) =>
    Math.acos(
      Math.min(
        1,
        Math.max(
          -1,
          Math.sin(dec * radians) * Math.sin(lat * radians) +
            Math.cos(dec * radians) *
              Math.cos(lat * radians) *
              Math.cos((width * radians) / 2),
        ),
      ),
    ) / radians;
  const radius =
    Math.ceil((Math.max(corner(dec - 1), corner(dec + 1)) + 1e-9) * 1e6) / 1e6;
  return { dec, count, width, radius };
});
export const allSkyCount = bands.reduce((n, b) => n + b.count, 0);

function cell(band: number, column: number): Target | null {
  const ring = bands[band];
  if (!ring || !Number.isInteger(column) || column < 0 || column >= ring.count)
    return null;
  const ra = (column + 0.5) * ring.width,
    dec = ring.dec,
    radius = ring.radius;
  const id =
    "allsky-v1-b" +
    String(band).padStart(2, "0") +
    "-c" +
    String(column).padStart(3, "0");
  const query =
    "SELECT TOP 100 obs_id, s_ra, s_dec, access_url FROM ivoa.ObsCore WHERE 1=INTERSECTS(s_region,CIRCLE('ICRS'," +
    ra +
    "," +
    dec +
    "," +
    radius +
    "))";
  return {
    id,
    name: "ICRS sky region · " + ra.toFixed(2) + "°, " + dec.toFixed(2) + "°",
    mission: allSkyMission,
    catalog_id: null,
    kind: "sky_region",
    queue_lane: "world_inventory",
    disposition: "Geometric all-sky archive search area",
    ra,
    dec,
    radius_deg: radius,
    geometry: "icrs-bands-v1",
    release: "allsky-v1",
    region_bounds: {
      ra_min_deg: column * ring.width,
      ra_max_deg: (column + 1) * ring.width,
      dec_min_deg: dec - 1,
      dec_max_deg: dec + 1,
    },
    selection:
      "This cell is part of a grid covering the entire celestial sphere. Query archive footprints inside the enclosing cone, record dated empty results, and localize potential sources in actual observations.",
    source_url:
      "https://archive.eso.org/tap_obs/sync?" +
      new URLSearchParams({
        REQUEST: "doQuery",
        LANG: "ADQL",
        FORMAT: "csv",
        QUERY: query,
      }),
    data_url: "",
    period_days: null,
  };
}
export function gridById(id: string) {
  const match = /^allsky-v1-b(\d{2})-c(\d{3})$/.exec(id);
  return match ? cell(Number(match[1]), Number(match[2])) : null;
}
export function gridAt(rank: number) {
  if (!Number.isSafeInteger(rank) || rank < 0 || rank >= allSkyCount)
    return null;
  // 7919 is coprime to 10360. A full pass visits every cell exactly once
  // while consecutive workers are dispersed across the sky.
  let position = (Math.floor(allSkyCount / 2) + rank * 7919) % allSkyCount;
  for (const [i, ring] of bands.entries()) {
    if (position < ring.count) return cell(i, position);
    position -= ring.count;
  }
  return null;
}
