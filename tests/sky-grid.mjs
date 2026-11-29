import assert from "node:assert/strict";
import { allSkyCount, gridAt, gridById } from "../lib/atlas/sky-grid.ts";

// Check each boundary against the generated cone using an independent haversine distance.
const rad = Math.PI / 180;
function distance(ra1, dec1, ra2, dec2) {
  const a =
    Math.sin(((dec2 - dec1) * rad) / 2) ** 2 +
    Math.cos(dec1 * rad) *
      Math.cos(dec2 * rad) *
      Math.sin(((ra2 - ra1) * rad) / 2) ** 2;
  return (2 * Math.asin(Math.min(1, Math.sqrt(a)))) / rad;
}
const ids = new Set();
const bands = new Map();
for (let rank = 0; rank < allSkyCount; rank++) {
  const region = gridAt(rank);
  assert.equal(region.kind, "sky_region");
  assert.equal(region.catalog_id, null);
  assert.equal(region.data_url, "");
  assert.equal(gridById(region.id).ra, region.ra);
  assert.ok(!ids.has(region.id));
  ids.add(region.id);
  const b = region.region_bounds;
  if (!bands.has(b.dec_min_deg)) bands.set(b.dec_min_deg, []);
  bands.get(b.dec_min_deg).push(region);
  assert.ok(region.radius_deg > 0 && region.radius_deg < 2);
  for (const ra of [b.ra_min_deg, region.ra, b.ra_max_deg]) {
    for (const dec of [b.dec_min_deg, region.dec, b.dec_max_deg]) {
      assert.ok(
        distance(ra, dec, region.ra, region.dec) <= region.radius_deg,
        region.id + " misses part of its cell",
      );
    }
  }
}
assert.equal(ids.size, 10360);
assert.equal(bands.size, 90);
for (let south = -90; south < 90; south += 2) {
  const ring = bands.get(south).sort((a, b) => a.ra - b.ra);
  let edge = 0;
  for (const region of ring) {
    assert.ok(Math.abs(region.region_bounds.ra_min_deg - edge) < 1e-10);
    assert.equal(region.region_bounds.dec_max_deg, south + 2);
    edge = region.region_bounds.ra_max_deg;
  }
  assert.ok(Math.abs(edge - 360) < 1e-10);
}
// Explicitly probe both poles, both sides of the equator and both longitude joins.
for (const dec of [-90, -89.999999, -0.000001, 0, 0.000001, 89.999999, 90]) {
  const ring = bands.get(Math.min(88, 2 * Math.floor((dec + 90) / 2) - 90));
  for (const ra of [
    0, 0.0000001, 179.9999999, 180, 180.0000001, 359.9999999, 360,
  ]) {
    assert.ok(ring.some((t) => distance(ra, dec, t.ra, t.dec) <= t.radius_deg));
  }
}
assert.equal(gridAt(-1), null);
assert.equal(gridAt(allSkyCount), null);
assert.equal(gridById("allsky-v1-b90-c000"), null);
assert.equal(gridById("allsky-v1-b00-c300"), null);
console.log(
  "All 10,360 geometric cones enclose their full ICRS cells, including the poles and longitude seams.",
);
