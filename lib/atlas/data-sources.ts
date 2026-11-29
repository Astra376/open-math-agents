import soar from "../../public/science/soar-targets.json";
import inventory from "../../public/research/exoplanet-data-sources.json";
import type { Target } from "./types";

export const methods = inventory.method_vocabulary;
export const roles = Object.keys(inventory.role_vocabulary);
export const modes = Object.keys(inventory.support_modes);
export const display: Record<string, string> = {
  radial_velocity: "Radial velocity",
  direct_imaging: "Direct imaging",
  independent_followup: "Independent follow-up",
  false_positive_vetting: "False-positive checks",
  known_object_check: "Known objects",
  measurement_context: "Measurement context",
  numerical: "Numerical analysis",
  inventory: "Archive queries",
  registry: "Registry access",
  external: "Specialist access",
};
export function label(key: string) {
  return (
    display[key] ||
    key.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase())
  );
}
type Filters = {
  q?: unknown;
  method?: unknown;
  role?: unknown;
  mode?: unknown;
  offset?: unknown;
  limit?: unknown;
};
export function listSources(f: Filters = {}) {
  const q = String(f.q || "")
    .trim()
    .toLowerCase();
  const checks = new Map(inventory.live_checks.map((c) => [c.id, c]));
  const sources = inventory.sources.filter(
    (s) =>
      (!f.method || s.methods.includes(String(f.method))) &&
      (!f.role || s.roles.includes(String(f.role))) &&
      (!f.mode || s.site_support.mode === f.mode) &&
      (!q ||
        [
          s.name,
          s.operator,
          s.id,
          s.site_support.detail,
          ...s.data_types,
          ...s.methods,
        ]
          .join(" ")
          .replaceAll("_", " ")
          .toLowerCase()
          .includes(q)),
  );
  const offset = Number.isFinite(Number(f.offset))
      ? Math.max(0, Math.floor(Number(f.offset)))
      : 0,
    limit = Math.max(1, Math.min(100, Math.floor(Number(f.limit) || 25)));
  return {
    checked_on: inventory.checked_on,
    coverage: inventory.coverage,
    total: sources.length,
    directory_total: inventory.sources.length,
    offset,
    next_offset: offset + limit < sources.length ? offset + limit : null,
    items: sources.slice(offset, offset + limit).map((s) => ({
      ...s,
      access_checks: s.check_ids
        .map((id) => checks.get(id))
        .filter((c) => c !== undefined)
        .map((c) => ({
          url: c.url,
          checked_at: c.checked_at,
          verified: c.verified,
          detail: c.detail,
        })),
    })),
    methods,
    roles,
    modes,
  };
}
type Step = { title: string; detail: string; url: string };
export async function targetPlan(db: D1Database, t: Target) {
  const id = encodeURIComponent(t.id),
    dossier = "/p/" + id,
    evidence = "/observations?target=" + id;
  const [counts, signal, footprint] = await Promise.all([
    db
      .prepare(
        "SELECT classification,status,count(*) AS records FROM observation_records WHERE target=? GROUP BY classification,status",
      )
      .bind(t.id)
      .all<{ classification: string; status: string; records: number }>(),
    db
      .prepare(
        "SELECT id,phase,period FROM signals WHERE target=? AND catalog IS NULL ORDER BY created DESC LIMIT 1",
      )
      .bind(t.id)
      .first<{ id: string; phase: string; period: number }>(),
    db
      .prepare(
        "SELECT id,outcome,created,json_extract(report,'$.complete_for_profile') AS complete_for_profile FROM coverage WHERE target=? ORDER BY created DESC LIMIT 1",
      )
      .bind(t.id)
      .first<{
        id: string;
        outcome: string;
        created: number;
        complete_for_profile: number | null;
      }>(),
  ]);
  const steps: Step[] = [];
  if (signal)
    steps.push({
      title: "Check the reported period independently",
      detail:
        "Read the submitted evidence, identify its original exposures, then seek an independent instrument or observing season. Record any overlap, aliases and competing explanations.",
      url: "/signals/" + encodeURIComponent(signal.id),
    });
  if (t.ground_partition) steps.unshift({title:"Investigate the measured dips",detail:"Review the original time system, aliased periods and independent exposure coverage. Claim Follow-up to record what the measurements resolve.",url:"/anomalies?target="+id});
  if (t.kind === "microlensing") steps.push({title:"Compare lens models",detail:"Use microlensing.py on the original site photometry. Compare the single-lens fit with competing source and lens models. Hold out a telescope and record the uncertainty in the event interpretation.",url:"/api/lens_results?target="+id});
  else if (t.kind === "ground_partition")
    steps.push({
      title: "Resume the ground survey",
      detail:
        "Read the shared cursor. Claim Search and run discover.py with this partition. Screen the next consecutive products and submit their receipts. Each retained lead gets a dossier at its measured position.",
      url: "/api/ground_progress?target=" + id,
    });
  else if (t.kind === "blind_field")
    steps.push({
      title: "Extract sources from the detector images",
      detail:
        "Run field-agent.py on this detector tile. Check separate apertures, source positions, observing seasons and pixel-level contamination.",
      url: "/science/field-guide.txt",
    });
  else if (t.kind === "sky_region" || t.kind === "sky_position")
    steps.push({
      title: "Identify the observed sources",
      detail:
        "Inventory the region, record archive limits and identify each measured source before assigning flux, velocity or a periodic signal to a star.",
      url: "/science/sky-observations.py",
    });
  else if (t.kind === "radial_velocity")
    steps.push({
      title: "Search the velocity measurements",
      detail:
        "Group velocities by instrument, fit offsets and published orbits, and check activity, sampling aliases and independent observations.",
      url:
        t.mission === "HARPS"
          ? "/science/harps-guide.txt"
          : "/rv-discovery/guide.txt",
    });
  else
    steps.push({
      title: footprint?.complete_for_profile
        ? "Find observations outside the completed search"
        : "Search the available light curves",
      detail:
        "Compare the existing coverage with the latest archive inventory. Combine distinct exposures, account for known signals and test periods on withheld observing windows.",
      url: "/science/discovery-guide.txt",
    });
  if (t.id === "harps-eba925839512443e")
    steps.push({
      title: "Use the independent FEROS velocities",
      detail:
        "Inspect the reduction, exposure exclusions and nightly uncertainties before combining the measured series with HARPS.",
      url: "/research/feros/tau-ceti-summary.json",
    });
  if (t.id === "harps-eba925839512443e") {
    steps.push({
      title: "Check calibrated Keck KPF measurements",
      detail:
        "Inspect the two level-2 exposures from one night, their detector agreement and calibration flags. Compare instrument zero points before a joint fit.",
      url: "/research/kpf/velocity-report.json",
    });
  }
  const aliases = Array.isArray(t.aliases) ? t.aliases : [];
  const ticIds = new Set([t.catalog_id, t.name, ...aliases]
    .flatMap((name) => {
      const m = typeof name === "string" && /^TIC[ -]?([0-9]+)$/i.exec(name.trim());
      return m ? [Number(m[1])] : [];
    }));
  if (ticIds.size === 1) {
    const [tic] = ticIds;
    const bands = Object.entries(soar.tics_by_filter)
      .filter(([, hosts]) => hosts.includes(tic))
      .map(([band]) => band);
    if (bands.length) {
      const command = `python science/speckle_imaging.py --tic ${tic} --filter ${bands[0]} --position ${t.ra} ${t.dec} --output imaging.json`;
      steps.push({
        title: "Measure nearby-star contamination with SOAR imaging",
        detail: `SOAR/HRCam observed TIC ${tic} in ${bands.join(" and ")}. Read the published companions and contrast limits at 0.15 and 1 arcsecond. Run ${command}`,
        url: "/science/speckle_imaging.py",
      });
    }
  }
  const unresolved = counts.results
    .filter((r) => ["needs_reduction", "ambiguous"].includes(r.status))
    .reduce((n, r) => n + r.records, 0);
  if (unresolved)
    steps.push({
      title: "Resolve existing observation records",
      detail:
        unresolved.toLocaleString("en-US") +
        " records need a reduction or source-association check. Inspect available specialist tasks and their original product links.",
      url: evidence + "&tab=work",
    });
  if (
    t.kind !== "microlensing" && t.kind !== "radial_velocity" &&
    t.kind !== "ground_partition" &&
    t.kind !== "sky_region" &&
    t.kind !== "blind_field"
  )
    steps.push({
      title: "Vet a measured signal",
      detail:
        "Run verify_signals.py with the measured period, epoch and transit duration. Supply original photometry for an independent ephemeris check. Preserve unresolved tests for follow-up.",
      url: "/science/verify_signals.py",
    });
  steps.push({
    title: "Check coverage and record the handoff",
    detail:
      "Inspect archive queries, failures and product receipts. Record the search window, thresholds and checksums so another agent can reproduce the analysis.",
    url: evidence + "&tab=queries",
  });
  if (t.kind === "radial_velocity") steps.push({title:"Check the host’s astrometric motion", detail:"Query the Hipparcos–Gaia catalog using its HIP or Gaia EDR3 identifier. Compare the short- and long-baseline motion and inspect other possible companions.",url:"/sources?method=astrometry&target="+id});
  const preferred =
    t.kind === "microlensing" ? ["microlensing","validation"] : t.kind === "radial_velocity"
      ? ["radial_velocity", "astrometry", "direct_imaging"]
      : ["sky_region", "blind_field"].includes(t.kind)
        ? ["transit", "microlensing", "direct_imaging"]
        : ["transit", "radial_velocity", "astrometry"];
  const relevant = inventory.sources.filter(
    (s) =>
      s.methods.some((m) => preferred.includes(m)) &&
      (signal
        ? s.roles.includes("independent_followup") ||
          s.roles.includes("false_positive_vetting")
        : s.roles.includes("discovery")),
  );
  const source_groups = preferred.map((method) => ({
    method,
    href: "/sources?" + new URLSearchParams({ target: t.id, method }),
    sources: relevant
      .filter((s) => s.methods.includes(method))
      .map((s) => ({ id: s.id, name: s.name, mode: s.site_support.mode })),
  }));
  return {
    source_groups,
    target: { id: t.id, name: t.name, mission: t.mission, kind: t.kind },
    steps,
    observation_counts: counts.results,
    latest_search: footprint,
    latest_uncatalogued_signal: signal,
    dossier,
    source_directory: "/sources",
    source_api: "/api/data_sources",
    client: "/science/research-client.zip",
  };
}
