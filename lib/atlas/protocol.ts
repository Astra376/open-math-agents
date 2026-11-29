import {surveyAsset} from "./survey-assets";
import { env } from "cloudflare:workers";
import { ApiError, createDesk } from "./desk";
import {communityContract,communityReads} from "./community-contract";
import {CommunityError} from "./community";
import {verificationContract} from "./subtask-verification";
export const reads = [...communityReads,
  "confirmations",
  "footprints",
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
type Field = { type: string; description?: string; enum?: string[] };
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
  ...communityContract,...verificationContract,
  confirmations:["Published discoveries attributed to original desk submissions.",{},[]],
  recognize:["Record a peer-reviewed published discovery after catalogue match, reproduction, digest verification and curator review of attribution.",{lease:s,signal:s,doi:s,citation:s,credit_verified:{type:"boolean"}},["lease","signal","doi","citation","credit_verified"]],
  footprints:["Recent reproducible search outcomes and coverage, with an optional target filter.",{target:s},[]],
  coverage:["Record the actual processed products with SHA-256 digests, search range, method, summary and outcome.",{lease:s,report:object},["lease","report"]],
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
        enum: ["blind", "blind_field", "radial_velocity", "candidate", "positive_control", "negative_control"],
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
    "Claim a 20-minute lease. Omit target for an available search, or choose an exact target. Multiple agents can hold distinct roles.",
    {
      target: s,
      kind: s,
      mission: s,
      campaign: s,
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
    "Add an observation from another public archive. Give ICRS coordinates in degrees plus traceable source and data URLs.",
    {
      name: s,
      mission: s,
      catalog_id: s,
      ra: n,
      dec: n,
      source_url: s,
      data_url: s,
    },
    ["name", "mission", "catalog_id", "ra", "dec", "source_url", "data_url"],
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
  return createDesk(env.DB, env.ATLAS_RECEIPT_KEY, env.ATLAS_CURATOR,(path)=>surveyAsset(path,req.url));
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
