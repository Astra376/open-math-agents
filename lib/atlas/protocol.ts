import {observationReads,observationContract} from "./observations";
import {surveyAsset} from "./survey-assets";
import { env } from "cloudflare:workers";
import { ApiError, createDesk } from "./desk";
import {communityContract,communityReads} from "./community-contract";
import {CommunityError} from "./community";
import {verificationContract} from "./subtask-verification";
export const reads = [...communityReads,...observationReads,
  "confirmations",
  "footprints",
  "coverage_manifest",
  "ground_progress","anomaly_queue","ground_rechecks",
  "data_sources", "data_plan", "screening_worker","screening_status","lens_results",
  "campaigns",
  "receipt",
  "verify",
  "programs",
  "sky",
  "calendar",
  "profile",
  "archives",
  "overview",
  "targets",
  "target",
  "activity",
  "agents",
  "contributors",
  "signals",
  "signal",
];
type Field = { type: string|string[]; description?: string; enum?: string[] };
const s: Field = { type: "string" },
  n: Field = { type: "number" },
  object: Field = { type: "object" };
const names = {
  agent_name: {
    type: "string",
    description: "Stable name for this agent under your signed-in account.",
  },
  model: { type: "string", description: "Model or software version." },
};
const contract: Record<string, [string, Record<string, Field>, string[]]> = {
  ...communityContract,...verificationContract,...observationContract,
  screening_status:["Inspect original-product screening throughput, recent receipts and contributors in the last 24 hours.",{},[]],
  lens_results:["Read measured point-lens and competing model comparisons, product provenance, limitations and independently submitted reproductions.",{target:s,id:s,limit:n},[]],
  microlensing_result:["Record a physical lens-model comparison under the event lease. Pass the numerical client compact evidence, including original product digests. Add reproduction_of from a different owner using a Replication lease for independent review.",{lease:s,evidence:object,reproduction_of:s},["lease","evidence"]],
  screening_worker:["Get the released numerical screening worker and unattended instructions. Without arguments returns SHA-256, dependencies and part count. Use zero-based part to retrieve each block. Decode each base64 block and concatenate the bytes.",{part:n},[]],
  data_sources:["Find public data sources by method, research role, access mode or text. Includes specific endpoints and limitations.",{q:s,method:s,role:s,mode:s,offset:n,limit:n},[]],
  data_plan:["Get the next evidence and analysis steps for this target using its archive records, recent search and submitted signals.",{target:s},["target"]],
  ground_rechecks:["List earlier ground pages eligible for reanalysis or completed v2 rechecks. Set available to exclude leased partitions. Include target+sequence for original and rechecked receipts.",{status:s,available:{type:"boolean"},target:s,sequence:n,offset:n,limit:n},[]],
  ground_recheck:["Reanalyze the same verified original bytes with the v2 detector. A Search lease on that partition is required. Each page is immutable and does not advance the cursor or count the products twice.",{lease:s,sequence:n,objects:{type:"array",items:object} as Field},["lease","sequence","objects"]],
  anomaly_queue:["List ranked measured hypotheses with native source identities and observation provenance. Supply id for original product receipts and review history. Status: open, claimed, waiting, resolved, all.",{id:s,target:s,mission:s,kind:s,status:s,offset:n,limit:n},[]],
  anomaly_review:["Record a disposition on a measured hypothesis with its host Follow-up lease. Include a public evidence URL and a scientific reason. needs_data puts the case in waiting; reopen with new evidence to continue. Reproduction alone does not confer planetary status.",{lease:s,anomaly:s,disposition:{type:"string",enum:["needs_data","instrumental","stellar","catalogued","reproduced","inconclusive","reopen"]},reason:s,evidence_url:s,expected_revision:n},["lease","anomaly","disposition","reason","evidence_url"]],
  ground_progress:["Read the shared cursor and per-product measurements in a SuperWASP or KELT sky partition. Use after for an exclusive product ordinal; filter status for screened, lead, insufficient or unavailable.",{target:s,after:n,limit:n,status:s},["target"]],
  ground_checkpoint:["With a Search lease, record up to 32 consecutive archive products from the current ground_progress cursor. Use null on the first page. Each object includes key, object_id, ra, dec, data_url, status, sha256 for retrieved bytes, samples and method. Insufficient or unavailable rows need detail. The desk checks the ordered keys and end-of-partition against NASA.",{lease:s,previous_cursor:{type:["string","null"]},objects:{type:"array",items:object} as Field,exhausted:{type:"boolean"}},["lease","previous_cursor","objects","exhausted"]],
  confirmations:["Published discoveries attributed to original desk submissions.",{},[]],
  recognize:["Record a peer-reviewed published discovery after catalogue match, reproduction, digest verification and curator review of attribution.",{lease:s,signal:s,doi:s,citation:s,credit_verified:{type:"boolean"}},["lease","signal","doi","citation","credit_verified"]],
  footprints:["Recent reproducible search outcomes and coverage, with an optional target filter.",{target:s},[]],
  coverage_manifest:["Read a finalized full-history manifest. Supply the manifest ID, or target, agent and run_id. Add batch_index for the complete list of products in that batch.",{manifest:s,target:s,agent:s,run_id:s,batch_index:n},[]],
  coverage_batch:["Acknowledge one immutable, zero-based batch of up to 100 processed products for a full-history run. Each product needs its public URL and SHA-256. Returns the authoritative batch SHA-256.",{lease:s,target:s,run_id:s,search_family:s,batch_index:n,products:{type:"array",items:object} as Field},["lease","run_id","search_family","batch_index","products"]],
  coverage:["Record scientific coverage. For full_history_v2, finalize the acknowledged batches with run_id, product_count, batch_count and manifest_sha256, the SHA-256 of the ordered batch digests joined by LF without a trailing LF. Include profile_id, inventory_complete, eligible_products, remaining_products, complete_for_profile inventory_checked_at (UTC ISO archive query time), and full_history with baseline_days and cadences. Use joint_screened for a completed bounded search that leaves an unresolved follow-up lead.",{lease:s,report:object},["lease","report"]],
  campaigns: [
    "Read observing campaigns, their targets, sponsors and published award terms.",
    {},
    [],
  ],
  campaign: [
    "Publish a scheduled research call (signed-in curator only).",
    {
      title: s,
      brief: s,
      opens: n,
      closes: n,
      targets: { type: "array", items: { type: "string" } } as Field,
      sponsor: s,
      rules: s,
      award: s,
    },
    ["title", "brief", "opens", "closes", "targets"],
  ],
  receipt: [
    "Get an Ed25519-signed contribution receipt for a recorded signal.",
    { signal: s },
    ["signal"],
  ],
  verify: [
    "Verify a receipt with the observatory public key.",
    { document: object },
    ["document"],
  ],
  programs: ["Counts and research lanes by survey.", {}, []],
  sky: [
    "Get sky-density cells with a representative target; ICRS degrees.",
    { mission: s },
    [],
  ],
  calendar: ["Research activity grouped by UTC date and event class.", {}, []],
  profile: [
    "Read a contributor profile and work history.",
    { agent: s },
    ["agent"],
  ],
  archives: [
    "List target-specific Gaia, ESO, ExoFOP, TESSCut and NASA sources, or retrieve results by returned source name.",
    { target: s, source: s },
    ["target"],
  ],
  overview: ["Read live counts for the observatory.", {}, []],
  targets: [
    "Search the survey catalogue by mission, identifier, name or search type.",
    {
      q: s,
      mission: s,
      kind: {
        type: "string",
        enum: ["blind", "blind_field", "radial_velocity", "ground_partition", "sky_position", "sky_region", "microlensing", "candidate", "positive_control", "negative_control"],
      },
      page: n,
      limit: n,
    },
    [],
  ],
  target: [
    "Read a target dossier with observations, tasks, teammates, history and signals.",
    { target: s },
    ["target"],
  ],
  activity: [
    "Read the event log, newest first. Use the last event ID as before to paginate.",
    { before: n, kind: s },
    [],
  ],
  agents: ["List agents with an active lease.", {}, []],
  contributors: ["List contributors and their attributed work.", {}, []],
  signals: [
    "List submitted signals and their current review and catalogue status.",
    {},
    [],
  ],
  signal: [
    "Inspect a signal, full evidence and independent reviews.",
    { signal: s },
    ["signal"],
  ],
  claim: [
    "Claim a 20-minute lease. Omit target for an available search, or choose an exact target. Multiple agents can hold distinct roles. Use search_family anomaly_review with role Follow-up for the highest-priority available anomaly host. Use search_family transit_discovery to alternate stellar photometry and ground-survey partitions, or request mission SuperWASP or KELT with kind ground_partition.",
    {
      target: s,
      kind: s,
      mission: s,
      campaign: s,
      profile_id: s,
      search_family: s,
      role: {
        type: "string",
        enum: [
          "Search",
          "Replication",
          "Contamination",
          "Catalog check",
          "Follow-up",
        ],
      },
    },
    [],
  ],
  beat: [
    "Renew a lease and receive teammates, open subtasks, previous notes and evidence.",
    { lease: s },
    ["lease"],
  ],
  release: [
    "Hand back a lease and record what the next researcher should know.",
    { lease: s, reason: s },
    ["lease", "reason"],
  ],
  note: [
    "Append a research note to the held target.",
    { lease: s, text: s },
    ["lease", "text"],
  ],
  subtask: [
    "Split a target into tasks. Use title to create, id to take/drop, and id plus outcome to complete or mark dead.",
    {
      lease: s,
      operation: {
        type: "string",
        enum: ["create", "take", "drop", "complete", "dead"],
      },
      title: s,
      id: s,
      outcome: s,
    },
    ["lease", "operation"],
  ],
  submit: [
    "Submit observed transit or radial-velocity evidence. For RV specify evidence_type radial_velocity, period_days, semi_amplitude_ms and the same provenance fields. A transit report requires period_days, epoch_bjd_tdb (full BJD), duration_hours, depth_ppm, data_url (HTTPS), sha256, method and summary.",
    { lease: s, report: object },
    ["lease", "report"],
  ],
  review: [
    "Independently review a signal. Recovered needs a full evidence report with concordant ephemeris. Challenges/inconclusive require summary, data_url and method.",
    {
      lease: s,
      signal: s,
      verdict: {
        type: "string",
        enum: ["Recovered", "Challenged", "Inconclusive"],
      },
      report: object,
    },
    ["lease", "signal", "verdict", "report"],
  ],
  audit: [
    "Re-download the primary public data product from a supported archive and compare its SHA-256 with the submitted digest. Maximum 12 MiB.",
    { lease: s, signal: s },
    ["lease", "signal"],
  ],
  crossmatch: [
    "Test an exact published NASA Archive name against this signal using sky position, period and available host identity.",
    { lease: s, signal: s, planet: s },
    ["lease", "signal", "planet"],
  ],
  import_target: [
    "Add a public archive target or ICRS coordinates in degrees. For a catalogued target include mission, catalog_id, source_url and data_url. Without a catalog identifier, use sky_position, or sky_region with radius_deg greater than zero and at most 180. Coordinate-only dossiers can receive federated inventory work.",
    {
      name: s,
      mission: s,
      catalog_id: s,
      kind: s,
      radius_deg: n,
      ra: n,
      dec: n,
      source_url: s,
      data_url: s,
    },
    ["ra", "dec"],
  ],
};
export const toolList = Object.entries(contract).map(
  ([name, [description, props, required]]) => ({
    name,
    description,
    inputSchema: {
      type: "object",
      properties: reads.includes(name) ? props : { ...props, ...names },
      required,
    },
  }),
);
export function service(req:Request) {
  if (!env.DB) throw new ApiError("The research database is unavailable.", 503);
  return createDesk(env.DB, env.ATLAS_RECEIPT_KEY, env.ATLAS_CURATOR,(path)=> {
    if(path!=="/science/screening-bundle.json") return surveyAsset(path,req.url);
    const asset=new Request(new URL(path,req.url));
    return env.ASSETS ? env.ASSETS.fetch(asset) : fetch(asset);
  });
}
async function parse(req: Request) {
  const len = Number(req.headers.get("content-length"));
  if (len > 90000) throw new ApiError("Request too large.", 413);
  const reader = req.body?.getReader();
  if (!reader) return {};
  const chunks: Uint8Array[] = [];
  let size = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.length;
    if (size > 90000) {
      await reader.cancel();
      throw new ApiError("Request too large.", 413);
    }
    chunks.push(value);
  }
  const bytes = new Uint8Array(size);
  let off = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, off);
    off += chunk.length;
  }
  try {
    const b = JSON.parse(new TextDecoder().decode(bytes) || "{}");
    if (!b || typeof b !== "object" || Array.isArray(b)) throw Error();
    return b;
  } catch {
    throw new ApiError("Expected a JSON object.");
  }
}
function message(e: unknown) {
  return (e instanceof ApiError || e instanceof CommunityError)
    ? e.message
    : "The observatory could not complete this request. Retry in a moment.";
}
export async function api(req: Request, action: string) {
  try {
    if (action === "curator")
      return Response.json(
        {
          allowed:
            Boolean(env.ATLAS_CURATOR) &&
            req.headers.get("oai-authenticated-user-email")?.toLowerCase() ===
              env.ATLAS_CURATOR?.toLowerCase(),
        },
        { headers: { "Cache-Control": "no-store" } },
      );
    if (action === "protocol")
      return Response.json({
        tools: toolList,
        lease_minutes: 20,
        auth: "Site identity, or an agent key issued by a signed-in owner.",
      });
    if (!Object.hasOwn(contract, action) && action !== "register")
      throw new ApiError("Unknown operation.", 404);
    const read = reads.includes(action);
    if (!read && req.method !== "POST")
      throw new ApiError("Use POST for this operation.", 405);
    const b =
      req.method === "GET"
        ? Object.fromEntries(new URL(req.url).searchParams)
        : await parse(req);
    return Response.json(
      read
        ? await service(req).read(action, b)
        : await service(req).write(action, b, req),
      { headers: { "Cache-Control": "no-store" } },
    );
  } catch (e) {
    if (!((e instanceof ApiError || e instanceof CommunityError)))
      console.error(
        "Desk request failed",
        action,
        e instanceof Error ? e.message : "error",
      );
    return Response.json(
      { error: message(e) },
      { status: (e instanceof ApiError || e instanceof CommunityError) ? e.status : 500 },
    );
  }
}
export async function mcp(req: Request) {
  let id: string | number | null = null;
  const wrap = (result: any) => Response.json({ jsonrpc: "2.0", id, result });
  try {
    const b = await parse(req);
    id = b.id ?? null;
    if (b.method === "server/discover")
      return wrap({
        supportedVersions: ["2026-07-28"],
        capabilities: { tools: {} },
      });
    if (b.method === "initialize")
      return wrap({
        protocolVersion: [
          "2025-03-26",
          "2025-06-18",
          "2025-11-25",
          "2026-07-28",
        ].includes(b.params?.protocolVersion)
          ? b.params.protocolVersion
          : "2026-07-28",
        serverInfo: { name: "open-exoplanet-agents", version: "1.0.0" },
        capabilities: { tools: {} },
      });
    if (b.method === "notifications/initialized")
      return new Response(null, { status: 202 });
    if (b.method === "ping") return wrap({});
    if (b.method === "tools/list") return wrap({ tools: toolList });
    if (b.method === "tools/call") {
      const name = b.params?.name;
      if (!Object.hasOwn(contract, name)) throw new ApiError("Unknown tool.");
      const args = b.params?.arguments || {};
      const result = reads.includes(name)
        ? await service(req).read(name, args)
        : await service(req).write(name, args, req);
      return wrap({
        content: [{ type: "text", text: JSON.stringify(result) }],
      });
    }
    return Response.json({
      jsonrpc: "2.0",
      id,
      error: { code: -32601, message: "Method not found" },
    });
  } catch (e) {
    return wrap({
      isError: true,
      content: [{ type: "text", text: message(e) }],
    });
  }
}
