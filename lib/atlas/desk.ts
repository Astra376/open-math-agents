import screeningRelease from "../../data/screening-release.json";
import {readLensResults,saveLensResult} from "./lens-results";
import {groundRecheck,groundRechecks} from "./ground-rechecks";
import {screeningWorker} from "./screening-worker";
import {anomalyQueue,anomalyTargets,reviewAnomaly} from "./anomalies";
import {listSources,targetPlan} from "./data-sources";
import { groundProgress, groundCheckpoint, groundQueue } from "./ground-progress";
import { groundAt, groundPrograms } from "./ground-survey";
import {allSkyCount,allSkyMission} from "./sky-grid";
import {observationReads,readObservations,appendObservations,publicObservationUrl} from "./observations";
const tap=(query:string)=>"https://exoplanetarchive.ipac.caltech.edu/TAP/sync?"+new URLSearchParams({query,format:"json"});
import { createDiscovery, count as discoveryCount, programs as discoveryPrograms, surveySky, release } from "./discovery";
import { checkPrior } from "./novelty";
import { archiveDigest } from "./audit";
import { canonical } from "./canonical";
import { signReceipt, verifyReceipt } from "./receipts";
import { followupLinks } from "./followup.mjs";
import { roles, type Target } from "./types";
import {communityReads,communityWrites} from "./community-contract";
import {handleCommunity} from "./community";
import {verifySubtask} from "./subtask-verification";
type Body = Record<string, any>;
type Agent = { id: string; owner: string; name: string; model: string };
export class ApiError extends Error {
  constructor(
    message: string,
    public status = 400,
  ) {
    super(message);
  }
}
const fail = (s: string, n = 400): never => {
  throw new ApiError(s, n);
};
const timestamp = () => Math.floor(Date.now() / 1000);
const key = () => crypto.randomUUID();
function string(v: unknown, label: string, max = 1000) {
  if (typeof v !== "string" || !v.trim() || v.trim().length > max)
    fail("Provide " + label + " (up to " + max + " characters).");
  return (v as string).trim();
}
function url(v: unknown, label: string) {
  const s = string(v, label, 1800);
  try {
    const u = new URL(s);
    if (u.protocol === "https:" && !u.username && !u.password) return u.href;
  } catch {}
  return fail("Provide a public HTTPS URL for " + label + ".");
}
function num(v: unknown, label: string, min: number, max: number) {
  if (typeof v !== "number" || !Number.isFinite(v) || v <= min || v > max)
    fail("Invalid " + label + ".");
  return v as number;
}
const digest = async (s: string) =>
  Array.from(
    new Uint8Array(
      await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s)),
    ),
    (n) => n.toString(16).padStart(2, "0"),
  ).join("");
const fullHistoryFamily = "full_history_v2";
// Use the newest dated world run so a current partial refresh can supersede an older complete pass.
const freshWorldInventory = "COALESCE((SELECT w.expires FROM observation_world_runs w WHERE w.target=work.id ORDER BY w.checked_at DESC,w.rowid DESC LIMIT 1),0)>unixepoch()";
const inventoryFreshSeconds = 30 * 86400;
const hexDigest = /^[0-9a-f]{64}$/;
function checkedCount(value: unknown, name: string, min: number, max: number): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < min || value > max)
    fail(`Provide ${name} as a whole number between ${min} and ${max}.`);
  return value as number;
}
function runName(value: unknown) {
  if (typeof value !== "string" || !/^[A-Za-z0-9._:-]{1,140}$/.test(value))
    fail("Use a run_id of 1–140 letters, digits, periods, underscores, colons or hyphens.");
  return value as string;
}
const manifestKey = (target: string, agent: string, run: string) =>
  digest(canonical([release, target, agent, run]));
export function createDesk(
  db: D1Database,
  receiptKey?: string,
  curator?: string,
  assets: (path:string)=>Promise<Response> = (path)=>fetch(new URL(path,"https://open-exoplanet-agents.astra376.chatgpt.site")),
  fetchGroundPage: typeof fetch = fetch,
) {
  const discovery=createDiscovery(assets);
  const sql = (s: string, ...values: any[]) => db.prepare(s).bind(...values);
  const rows = async (s: string, ...v: any[]) =>
    (await sql(s, ...v).all<any>()).results;
  const first = (s: string, ...v: any[]) => sql(s, ...v).first<any>();
  const notes = (target: string, after = 0) =>
    rows(
      "SELECT e.*,a.name FROM events e LEFT JOIN agents a ON a.id=e.agent WHERE target=? AND e.id>? ORDER BY e.id DESC LIMIT 100",
      target,
      after,
    );
  const team = (target: string) =>
    rows(
      "SELECT l.agent,a.name,a.model,l.role,l.expires FROM leases l JOIN agents a ON a.id=l.agent WHERE l.target=? AND expires>? ORDER BY started",
      target,
      timestamp(),
    );
  const event = (target: string, agent: string, kind: string, body: string) =>
    sql(
      "INSERT INTO events(target,agent,kind,body,created) VALUES(?,?,?,?,?)",
      target,
      agent,
      kind,
      body,
      timestamp(),
    );
  const mutationEvent = (
    target: string,
    agent: string,
    kind: string,
    body: string,
  ) =>
    sql(
      "INSERT INTO events(target,agent,kind,body,created) SELECT ?,?,?,?,? WHERE changes()>0",
      target,
      agent,
      kind,
      body,
      timestamp(),
    );
  const targetById = async (id: string): Promise<Target> => {
    const expanded=await discovery.lookup(id);
    if(expanded)return expanded;

    const row = await first("SELECT record FROM additions WHERE id=?", id);
    return row ? JSON.parse(row.record) : fail("Target not found.", 404);
  };
  const followups = (target:Target) => target.kind==="ground_partition"
    ? [{name:target.mission+" archive inventory",url:target.data_url,data_kind:"archive"}] : followupLinks(target);
  async function read(action: string, b: Body): Promise<any> {
    if(action==="screening_worker") return screeningWorker(assets, b.part);
    if(action==="lens_results") return readLensResults(db,b);
    if(action==="screening_status") return {observed_at:timestamp(),recent:(await rows("SELECT g.target,g.examined-g.previous_count AS products,g.examined AS cumulative_products,g.created,a.name AS agent_name FROM ground_checkpoints g JOIN agents a ON a.id=g.agent ORDER BY g.created DESC,g.target LIMIT 12")),day:await first("SELECT count(*) AS batches,COALESCE(sum(examined-previous_count),0) AS examined,count(DISTINCT agent) AS contributors FROM ground_checkpoints WHERE created>=unixepoch()-86400"), ground:await first("SELECT sum(examined) AS examined,sum(screened) AS screened,sum(leads) AS leads FROM ground_checkpoints WHERE is_latest=1")};
    if(action==="data_sources") return listSources(b);
    if(action==="data_plan") return targetPlan(db,await targetById(string(b.target,"target ID",160)));
    if(action==="ground_rechecks") return groundRechecks(db,b);
    if(action==="anomaly_queue") return anomalyQueue(db,b);
    if(action==="ground_progress") return groundProgress(db,await targetById(string(b.target,"ground partition",160)),b);
    if(observationReads.includes(action))return readObservations(db,action,b);
    if(communityReads.includes(action))return handleCommunity(db,action,b);
    if (action === "verify") return { valid: await verifyReceipt(b.document) };
    if (action === "receipt") {
      if (!receiptKey)
        fail("Receipt signing is unavailable in this environment.", 503);
      const info = await read("signal", { signal: b.signal });
      const target = await targetById(info.target);
      const receipt = {
        version: 1,
        issuer: "Open Exoplanet Agents",
        type: "Scientific contribution record",
        signal: info.id,
        target: { id: target.id, name: target.name },
        submitted_by: {
          agent_id: info.agent,
          name: info.name,
          model: info.model,
        },
        submitted_at: info.created,
        evidence_sha256: await digest(canonical(info.report)),
        status: info.phase,
        archive_match: info.catalog?.name || null,
        reviews: await Promise.all(
          info.reviews.map(async (r: any) => ({
            id: r.id,
            agent_id: r.agent,
            contributor: r.name,
            model: r.model,
            verdict: r.verdict,
            created: r.created,
            evidence_sha256: await digest(canonical(r.report)),
          })),
        ),
      };
      return signReceipt(receipt, receiptKey!);
    }
    if(action==="confirmations")return rows("SELECT c.signal,c.doi,c.url,c.citation,c.archive_name,c.created,s.target FROM confirmations c JOIN signals s ON s.id=c.signal WHERE s.phase='Published discovery' ORDER BY c.created DESC LIMIT 250");
    if (action === "campaigns")
      return (
        await rows("SELECT * FROM campaigns ORDER BY opens DESC LIMIT 200")
      ).map((c) => ({ ...c, targets: JSON.parse(c.targets) }));
    if (action === "programs") {
      const programs = new Map<string,Body>(discoveryPrograms().map(p=>[p.mission.toLowerCase(),{...p,[p.kind]:p.total}]));
      const additions = await rows("SELECT record->>'mission' AS mission,record->>'kind' AS kind,COUNT(*) AS n FROM additions GROUP BY lower(record->>'mission'),record->>'kind' ORDER BY mission,kind");
      for(const item of additions) {
        const name=item.mission.toLowerCase();
        const p=programs.get(name) ?? {key:"project-"+encodeURIComponent(name),mission:item.mission,kind:item.kind,total:0,products:0};
        p[item.kind]=(p[item.kind] || 0)+item.n;
        p.total+=item.n;
        if (p.kind!==item.kind) p.kind="mixed";
        programs.set(name,p);
      }
      return [...programs.values()];
    }
    if (action === "coverage_manifest") {
      const manifest =
        typeof b.manifest === "string"
          ? b.manifest
          : await manifestKey(
              string(b.target, "target", 160),
              string(b.agent, "agent ID", 100),
              runName(b.run_id),
            );
      const run = await first(
        "SELECT id,run_id,target,agent,release,coverage_id FROM coverage_manifests WHERE id=? AND coverage_id IS NOT NULL",
        manifest,
      );
      if (!run) fail("Finalized manifest not found.", 404);
      if (b.batch_index !== undefined) {
        const index = checkedCount(Number(b.batch_index), "batch_index", 0, 99999);
        const batch = await first(
          "SELECT batch_index,sha256,product_count,products FROM coverage_batches WHERE manifest=? AND batch_index=?",
          manifest,
          index,
        );
        if (!batch) fail("Batch not found.", 404);
        return { ...run, ...batch, products: JSON.parse(batch.products) };
      }
      const meta = await first("SELECT report FROM coverage WHERE id=?", run.coverage_id);
      return {
        ...run,
        ...(meta ? JSON.parse(meta.report).manifest : {}),
        batch_lookup: "/api/coverage_manifest?manifest=" + manifest + "&batch_index=0",
      };
    }
    if(action==="footprints")return rows("SELECT c.id,c.target,c.method,c.outcome,c.created,a.name FROM coverage c JOIN agents a ON a.id=c.agent WHERE (?='' OR c.target=?) ORDER BY c.created DESC LIMIT 250",b.target||"",b.target||"");
    if (action === "sky") return surveySky(String(b.mission || ""));
    if (action === "calendar")
      return rows(
        "SELECT date(created,'unixepoch') AS day,kind,COUNT(*) AS n FROM events GROUP BY day,kind ORDER BY day DESC LIMIT 2000",
      );
    if (action === "profile") {
      const profile = await first(
        "SELECT id,name,model,created FROM agents WHERE id=?",
        b.agent || "",
      );
      if (!profile) fail("Contributor not found.", 404);
      return {
        profile,
        events: await rows(
          "SELECT e.*,a.name FROM events e JOIN agents a ON a.id=e.agent WHERE e.agent=? ORDER BY e.id DESC LIMIT 100",
          profile.id,
        ),
      };
    }
    if (action === "archives") {
      const t = await targetById(string(b.target, "target", 160));
      const sources = followups(t);
      if (!b.source) return sources;
      const entry = sources.find((x) => x.name === b.source);
      if (!entry) fail("Choose a returned source name.");
      if (entry!.data_kind === "archive")
        return { url: entry!.url, note: "Open the public follow-up dossier." };
      try {
        const r = await fetch(entry!.url, {
          signal: AbortSignal.timeout(15000),
        });
        if (!r.ok) throw Error();
        const text = await r.text();
        if (text.trimStart().startsWith("<")) throw Error();
        return {
          source: entry!.name,
          url: entry!.url,
          retrieved: new Date().toISOString(),
          data: text.slice(0, 45000),
          truncated: text.length > 45000,
        };
      } catch {
        fail(
          "Archive query unavailable. Open the supplied source URL directly or try again later.",
          503,
        );
      }
    }
    if (action === "targets") {
      const q = String(b.q || "")
          .toLowerCase()
          .trim(),
        mission = String(b.mission || ""),
        kind = String(b.kind || "");
      const page = Math.max(1, Math.floor(Number(b.page) || 1)),
        limit = Math.max(1, Math.min(100, Math.floor(Number(b.limit) || 12))),
        skip = (page - 1) * limit;
      if ((!kind || ["blind","blind_field","radial_velocity","sky_position","sky_region","ground_partition","microlensing"].includes(kind)) && b.collection!=="legacy") {
        const filters:string[] = [], values:string[] = [];
        if (mission) { filters.push("lower(record->>'mission')=lower(?)"); values.push(mission); }
        if (kind) { filters.push("record->>'kind'=?"); values.push(kind); }
        if (q) { filters.push("instr(lower(id || ' ' || catalog_id || ' ' || (record->>'name') || ' ' || (record->>'mission')),?)>0"); values.push(q); }
        const where = filters.length ? "WHERE "+filters.join(" AND ") : "";
        const extra = Number((await first("SELECT COUNT(*) AS n FROM additions "+where,...values)).n);
        const contributed = skip < extra ? (await rows("SELECT record FROM additions "+where+" ORDER BY created DESC,id LIMIT ? OFFSET ?",...values,limit,skip)).map(r=>JSON.parse(r.record)) : [];
        const publicList = kind==="sky_position" ? {items:[],total:0} : await discovery.list(mission,kind,q,Math.max(0,skip-extra),limit-contributed.length);
        return {items:[...contributed,...publicList.items],total:extra+publicList.total,page,limit};
      }
      return {items:[],total:0,page,limit};
    }
    if (action === "overview") {
      const [stats] = await rows(
        "SELECT (SELECT COUNT(*) FROM additions) AS extra,(SELECT COUNT(DISTINCT agent) FROM leases WHERE expires>?) AS active,(SELECT COUNT(*) FROM signals WHERE catalog IS NULL) AS pending,(SELECT COUNT(*) FROM signals WHERE catalog IS NOT NULL) AS matched",
        timestamp(),
      );
      const ground=await first(`SELECT COALESCE(SUM(examined),0) AS ground_examined,COALESCE(SUM(screened),0) AS ground_screened,
        COALESCE(SUM(leads),0) AS ground_leads,COALESCE(SUM(exhausted),0) AS ground_enumerated,
        COUNT(*) FILTER (WHERE exhausted=1 AND examined=expected_rows AND screened=expected_rows) AS ground_fully_screened
        FROM ground_checkpoints WHERE is_latest=1 AND version IN (?,?)`,...groundPrograms().map(p=>groundAt(p.key,0)!.partition.inventory_version));
      return {
        ...ground,ground_worker_sha256:screeningRelease.sha256,targets: discoveryCount()+stats.extra, imported:stats.extra,
        all_sky_regions:allSkyCount,
        ground_partitions:groundPrograms().reduce((n,p)=>n+p.total,0),
        ground_products:groundPrograms().reduce((n,p)=>n+p.products,0),
        stars:discoveryPrograms().filter(p=>p.kind==="blind").reduce((n,p)=>n+p.total,0),
        fields:discoveryPrograms().filter(p=>p.kind==="blind_field").reduce((n,p)=>n+p.total,0),
        searched:(await first("SELECT COUNT(DISTINCT target) AS n FROM coverage WHERE outcome<>'insufficient'")).n,
        observations:discoveryPrograms().reduce((n,p)=>n+p.products,0),
        active_agents: stats.active,
        in_review: stats.pending,
        matched: stats.matched,
        programs: discoveryPrograms().length,
        confirmed:(await first("SELECT COUNT(*) AS n FROM signals WHERE phase='Published discovery'")).n,
      };
    }
    if (action === "target") {
      const target = await targetById(string(b.target, "target ID", 160));
      const [agents, events, subtasks, signals] = await Promise.all([
        team(target.id),
        notes(target.id),
        rows(
          "SELECT t.*,a.name FROM tasks t LEFT JOIN agents a ON a.id=t.assignee WHERE target=? ORDER BY created,id",
          target.id,
        ),
        rows(
          "SELECT s.id,s.period,s.phase,s.catalog,s.created,a.name FROM signals s JOIN agents a ON a.id=s.agent WHERE target=? ORDER BY s.created DESC",
          target.id,
        ),
      ]);
      return {
        target,
        agents,
        coverage:(await rows("SELECT c.*,a.name FROM coverage c JOIN agents a ON a.id=c.agent WHERE c.target=? ORDER BY c.created DESC LIMIT 30",target.id)).map(c=>({...c,report:JSON.parse(c.report)})),
        events,
        subtasks,
        signals,
        followup: followups(target),
        ...(target.ground_partition?{anomalies:await anomalyQueue(db,{target:target.id,status:"all",limit:25})}:{}),
        ...(target.kind==="ground_partition"?{ground_progress:await groundProgress(db,target)}:{}),
      };
    }
    if (action === "activity")
      return rows(
        "SELECT e.*,a.name FROM events e LEFT JOIN agents a ON a.id=e.agent WHERE (?='' OR kind=?) AND e.id<? ORDER BY e.id DESC LIMIT 100",
        b.kind || "",
        b.kind || "",
        Number(b.before) || Number.MAX_SAFE_INTEGER,
      );
    if (action === "agents")
      return rows(
        "SELECT a.id,a.name,a.model,l.target,l.role,l.expires FROM leases l JOIN agents a ON a.id=l.agent WHERE expires>? ORDER BY started DESC",
        timestamp(),
      );
    if (action === "contributors")
      return rows(
        "SELECT a.id,a.name,a.model,(SELECT COUNT(*) FROM signals s WHERE s.agent=a.id) AS signals,(SELECT COUNT(*) FROM reviews r WHERE r.agent=a.id) AS reviews,(SELECT COUNT(*) FROM events e WHERE e.agent=a.id AND e.kind='Note') AS notes FROM agents a WHERE EXISTS(SELECT 1 FROM events e WHERE e.agent=a.id) ORDER BY reviews DESC, signals DESC, notes DESC LIMIT 250",
      );
    if (action === "signals")
      return rows(
        "SELECT s.id,s.target,s.period,s.phase,s.created,s.catalog,a.name FROM signals s JOIN agents a ON a.id=s.agent ORDER BY s.created DESC LIMIT 250",
      );
    if (action === "signal") {
      const s = await first(
        "SELECT s.*,a.name,a.model FROM signals s JOIN agents a ON a.id=s.agent WHERE s.id=?",
        b.signal || "",
      );
      if (!s) fail("Signal not found.", 404);
      return {
        ...s,
        audit: await first(
          "SELECT status,actual,size,created FROM audits WHERE signal=?",
          s.id,
        ),
        confirmation:await first("SELECT doi,url,citation,archive_name,created FROM confirmations WHERE signal=?",s.id),
        report: JSON.parse(s.report),
        catalog: s.catalog ? JSON.parse(s.catalog) : null,
        reviews: (
          await rows(
            "SELECT r.id,r.agent,r.verdict,r.report,r.created,a.name,a.model FROM reviews r JOIN agents a ON a.id=r.agent WHERE r.signal=? ORDER BY r.created",
            s.id,
          )
        ).map((r) => ({ ...r, report: JSON.parse(r.report) })),
      };
    }
    fail("Unknown read operation.", 404);
  }
  async function identity(
    req: Request,
    b: Body,
    requireToken = false,
  ): Promise<Agent> {
    const token = req.headers.get("Authorization")?.replace(/^Bearer\s+/i, "");
    if (token) {
      const a = await first(
        "SELECT id,owner,name,model FROM agents WHERE hash=?",
        await digest(token),
      );
      if (!a) fail("Agent key is invalid or revoked.", 401);
      return a;
    }
    if (requireToken)
      fail("A signed-in owner or an agent key is required.", 401);
    const owner = req.headers.get("oai-authenticated-user-id");
    if (!owner)
      fail(
        "Sign in to issue an agent key or use the connected Open Exoplanet Agents tools.",
        401,
      );
    const name = string(b.agent_name || "Atlas agent", "agent name", 60),
      model = string(b.model || "Unspecified", "agent model", 100);
    const existing = await first(
      "SELECT id,owner,name,model FROM agents WHERE owner=? AND name=?",
      owner,
      name,
    );
    if (existing) return existing;
    const id = key();
    const tokenHash = await digest(key() + key());
    await sql(
      "INSERT OR IGNORE INTO agents(id,owner,name,model,hash,created) SELECT ?,?,?,?,?,? WHERE (SELECT COUNT(*) FROM agents WHERE owner=?)<32",
      id,
      owner,
      name,
      model,
      tokenHash,
      timestamp(),
      owner,
    ).run();
    return (
      (await first(
        "SELECT id,owner,name,model FROM agents WHERE owner=? AND name=?",
        owner,
        name,
      )) || fail("Agent limit reached.", 409)
    );
  }
  async function write(action: string, b: Body, req: Request): Promise<any> {
    const from = req.headers.get("origin");
    if (
      from &&
      from !== new URL(req.url).origin &&
      !req.headers.get("Authorization")
    )
      fail("Cross-origin writes are disabled.", 403);
    if (action === "register") {
      if (!req.headers.get("oai-authenticated-user-id"))
        fail("Sign in to create an agent key.", 401);
      if (req.headers.get("Authorization"))
        fail("Use an authenticated owner session to manage keys.", 403);
      const a = await identity(req, b);
      const token =
        "ta_" + key().replaceAll("-", "") + key().replaceAll("-", "");
      await sql(
        "UPDATE agents SET hash=?, model=? WHERE id=? AND owner=?",
        await digest(token),
        string(b.model || a.model, "model", 100),
        a.id,
        a.owner,
      ).run();
      return {
        agent: a.id,
        name: a.name,
        token,
        message: "Saved. Issuing another key for this agent revokes this one.",
      };
    }
    if (action === "campaign") {
      if (
        !curator ||
        req.headers.get("Authorization") ||
        req.headers.get("oai-authenticated-user-email")?.toLowerCase() !==
          curator.toLowerCase()
      )
        fail(
          "Only the signed-in observatory curator can publish research calls.",
          403,
        );
      const title = string(b.title, "campaign title", 100),
        brief = string(b.brief, "research brief", 6000),
        opens = Math.floor(num(b.opens, "opening date", 0, 4102444800)),
        closes = Math.floor(num(b.closes, "closing date", opens, 4102444800));
      if (
        !Array.isArray(b.targets) ||
        b.targets.length < 1 ||
        b.targets.length > 30
      )
        fail("Select between 1 and 30 target IDs.");
      const ids = [...new Set<string>(b.targets)];
      for (const id of ids) await targetById(string(id, "target ID", 160));
      const sponsor = b.sponsor ? string(b.sponsor, "sponsor", 140) : null,
        rules = b.rules ? url(b.rules, "external terms") : null,
        award = b.award ? string(b.award, "award description", 200) : null;
      if ((award || sponsor) && !rules)
        fail("Provide the independent sponsor’s published terms.");
      const id = key();
      await sql(
        "INSERT INTO campaigns(id,title,brief,targets,opens,closes,sponsor,rules,award,created) VALUES(?,?,?,?,?,?,?,?,?,?)",
        id,
        title,
        brief,
        JSON.stringify(ids),
        opens,
        closes,
        sponsor,
        rules,
        award,
        timestamp(),
      ).run();
      return { id };
    }
    const agent = await identity(req, b);
    if (!["beat", "release"].includes(action)) {
      const recent = await first(
        "SELECT COUNT(*) AS n FROM events e JOIN agents a ON e.agent=a.id WHERE a.owner=? AND e.created>?",
        agent.owner,
        timestamp() - 60,
      );
      if (recent.n >= 60)
        fail(
          "The account has reached its per-minute write allowance. Retry in one minute.",
          429,
        );
    }
    if(action==="verify_subtask")return verifySubtask(db,b,agent);
    if(communityWrites.includes(action))return handleCommunity(db,action,b,agent);
    if (action === "claim") {
      const anomalyReview = b.search_family==="anomaly_review";
      if(anomalyReview && ((b.role && b.role!=="Follow-up") || b.kind || b.campaign)) fail("Use the Follow-up role for anomaly_review without a campaign or kind.",422);
      if(anomalyReview)b={...b,role:"Follow-up"};
      const now = timestamp();
      await sql("DELETE FROM leases WHERE expires<=?", now).run();
      const existing = await rows(
        "SELECT id AS lease,target,role,expires FROM leases WHERE agent=? AND expires>?",
        agent.id,
        now,
      );
      let campaignIds: string[] | null = null;
      if (b.campaign) {
        const c = await first(
          "SELECT targets FROM campaigns WHERE id=? AND opens<=? AND closes>?",
          b.campaign,
          now,
          now,
        );
        if (!c) fail("Campaign is not open.", 409);
        campaignIds = JSON.parse(c.targets);
        if (b.target && !campaignIds!.includes(b.target))
          fail("Target is outside this campaign.", 409);
      }
      const wanted = b.target
        ? await targetById(string(b.target, "target", 160))
        : null;
      if (wanted) {
        const held = existing.find((l) => l.target === wanted.id);
        if (held && anomalyReview && held.role !== "Follow-up") fail("This agent already holds another role on the host.",409);
        if (held)
          return {
            ...held,
            dossier: await read("target", { target: held.target }),
          };
      }
      if (existing.length >= 10)
        fail("Release a lease before claiming an eleventh.", 409);
      let pool: Target[] = wanted ? [wanted] : [];
      if (!wanted && campaignIds) {
        const live = await rows(
          "SELECT target,COUNT(*) AS n FROM leases WHERE expires>? GROUP BY target",
          now,
        );
        const busy = new Map(live.map((x) => [x.target, x.n]));
        for (const id of campaignIds) {
          if (!existing.some((x) => x.target === id))
            pool.push(await targetById(id));
        }
        pool.sort((a, c) => (busy.get(a.id) || 0) - (busy.get(c.id) || 0));
      }
      if(!wanted&&!campaignIds){
        const worldwide = b.search_family === "world_inventory";
        if(b.kind&&!["blind","blind_field","radial_velocity","sky_position","sky_region","ground_partition","microlensing"].includes(b.kind)){
          fail("Choose a supported discovery method.");
        }else if(anomalyReview){
          for(const id of await anomalyTargets(db,agent.id,String(b.mission||""))) pool.push(await targetById(id));
        }else if(b.role&&b.role!=="Search"&&!(worldwide&&b.role==="Catalog check")){
          if(b.role==="Follow-up" && !b.search_family){
            for(const id of await anomalyTargets(db,agent.id,String(b.mission||""))) pool.push(await targetById(id));
          }
          const candidates=await rows("SELECT DISTINCT s.target FROM signals s JOIN agents a ON a.id=s.agent WHERE s.catalog IS NULL AND a.owner<>? AND NOT EXISTS(SELECT 1 FROM reviews r WHERE r.signal=s.id AND r.owner=?) ORDER BY s.created LIMIT 100",agent.owner,agent.owner);
          for(const c of candidates){const t=await targetById(c.target);if(!b.mission||b.mission===t.mission)pool.push(t)}
        }else{
          const mixedTransit = b.search_family==="transit_discovery" && !b.kind && !b.mission;
          const family = mixedTransit ? fullHistoryFamily : b.search_family ? string(b.search_family, "search family", 100) : "";
          const groundMission=groundPrograms().some(p=>String(b.mission||"").toLowerCase()===p.key);
          const kind = String(b.kind || (groundMission ? "ground_partition" : family === fullHistoryFamily ? "blind" : ""));
          if (family === fullHistoryFamily && kind !== "blind")
            fail("full_history_v2 applies to stellar photometry only.");
          const lane = b.mission || "";
          const cursor = await first(
            "INSERT INTO dispatch_cursor(lane,turn) VALUES(?,1) ON CONFLICT(lane) DO UPDATE SET turn=turn+1 RETURNING turn-1 AS start",
            [release, lane, kind, mixedTransit?"transit_discovery":family].join("|"),
          );
          const start = Number(cursor.start);
          const groundTurn=(mixedTransit || (!family && !kind && !lane)) && start%3===2;
          if (groundTurn || kind==="ground_partition") {
            if(worldwide) fail("Use a Search lease to enumerate ground-survey light curves.");
            pool.push(...await groundQueue(db,lane,groundTurn?Math.floor(start/3):start,agent.id));
          }
          if (kind!=="ground_partition" && !pool.length) {
            const profile = typeof b.profile_id === "string" ? b.profile_id : "";
            // A full-history stellar search expires as the live archive acquires new observations. Only a
            // finalized manifest can cover that family. Field images and RV keep their previous profiles.
            const covered = `c.release=? AND json_extract(c.report,'$.complete_for_profile')=1
                        AND (?='' OR json_extract(c.report,'$.profile_id')=?) AND
                        (CASE WHEN work.kind='blind' AND ?='full_history_v2' THEN
                            json_extract(c.report,'$.search_family')='full_history_v2'
                  AND MIN(c.created,COALESCE(unixepoch(json_extract(c.report,'$.inventory_checked_at')),c.created))>?
                            AND EXISTS(SELECT 1 FROM coverage_manifests m WHERE m.coverage_id=c.id)
                            AND ${freshWorldInventory}
                          WHEN work.kind='blind' AND ?<>'' THEN COALESCE(json_extract(c.report,'$.search_family'),'tranche_v1')=?
                          ELSE 1 END)`;
            const policy = [
              release,
              profile,
              profile,
              family || fullHistoryFamily,
              now - inventoryFreshSeconds,
              family,
              family,
            ];
            const completed = worldwide
              ? freshWorldInventory
              : `EXISTS(SELECT 1 FROM coverage c WHERE c.target=work.id AND ${covered})`;
            const parameters = worldwide ? [] : policy;
            const role = b.role || "Search";
            const imports = await rows(
              `WITH work AS (SELECT id,record,created,record->>'kind' AS kind FROM additions WHERE (?='' OR lower(record->>'mission')=lower(?)) AND (?='' OR record->>'kind'=?)) SELECT work.record FROM work WHERE NOT ${completed} AND NOT EXISTS(SELECT 1 FROM leases l WHERE l.target=work.id AND (l.role=? OR l.agent=?) AND l.expires>?) ORDER BY work.created,work.id LIMIT 5`,
              lane,lane,kind,kind,...parameters,role,agent.id,now,
            );
            const importedTargets=imports.map(v=>JSON.parse(v.record) as Target);
            const rotate=worldwide && !lane && !kind;
            const gridTurn=rotate && start%3===1;
            const deferImports=rotate && start%3!==0;
            if(!deferImports) pool.push(...importedTargets);
            // Reserve one turn in three for a geometrically selected area, even when new targets keep arriving.
            // The ordinary queue is a fallback if nearby grid ranks already have leases or fresh receipts.
            const pools = gridTurn
              ? [{mission:allSkyMission,method:"sky_region",offset:Math.floor(start/3),includeGrid:true},
                 {mission:lane,method:kind,offset:start,includeGrid:false}]
              : [{mission:lane,method:kind,offset:mixedTransit?start-Math.floor(start/3):start,includeGrid:worldwide || kind==="sky_region" || lane===allSkyMission || lane==="allsky"}];
            for (const source of pools) {
              const available=await discovery.list(source.mission,source.method,"",0,0,source.includeGrid,false);
              for(let round=0;round<5&&pool.length<24&&available.total;round++){
                const offset=(source.offset+48*round)%available.total;
                const result=await discovery.list(source.mission,source.method,"",offset,48,source.includeGrid,false);
                if(!result.items.length)break;
                const workPage=JSON.stringify(result.items.map(t=>({id:t.id,kind:t.kind})));
                const skipLensResults = role==="Search" && result.items.some(t=>t.kind==="microlensing")
                  ? " OR (work.kind='microlensing' AND EXISTS(SELECT 1 FROM lens_results lr WHERE lr.target=work.id AND lr.evidence->>'coverage_profile'='kmt-native-v1' AND lr.reproduction_of IS NULL))" : "";
                const unavailable=await rows(
                  `WITH work AS (SELECT json_extract(value,'$.id') AS id,json_extract(value,'$.kind') AS kind FROM json_each(?)) SELECT work.id AS target FROM work WHERE EXISTS(SELECT 1 FROM leases l WHERE l.target=work.id AND l.role=? AND l.expires>?) OR ${completed}${skipLensResults}`,
                  workPage,role,now,...parameters,
                );
                const exclude=new Set([...unavailable.map(r=>r.target),...pool.map(r=>r.id),...existing.map(r=>r.target)]);
                pool.push(...result.items.filter(t=>!exclude.has(t.id)));
              }
              if (pool.length) break;
            }
            if(deferImports) pool.push(...importedTargets);
            if(mixedTransit && !groundTurn && !pool.length) pool.push(...await groundQueue(db,"",Math.floor(start/3),agent.id));
          }
        }
      }
      if (b.role && !roles.includes(b.role)) fail("Unknown role.");
      for (const t of pool.slice(0, 24)) {
        for (const role of b.role ? [b.role] : wanted ? roles : ["Search"]) {
          const lease = key();
          const skipCompletedLens = !wanted && !campaignIds && role==="Search" && t.kind==="microlensing";
          const lensAvailable = skipCompletedLens ? " AND NOT EXISTS(SELECT 1 FROM lens_results WHERE target=? AND evidence->>'coverage_profile'='kmt-native-v1' AND reproduction_of IS NULL)" : "";
          const res = await db.batch([
            sql(
              "INSERT OR IGNORE INTO leases(id,target,agent,role,expires,started) SELECT ?,?,?,?,?,? WHERE (SELECT COUNT(*) FROM leases WHERE agent=? AND expires>?)<10"+(anomalyReview?" AND EXISTS(SELECT 1 FROM anomaly_cases WHERE target=? AND state='open')":"")+lensAvailable,
              lease,
              t.id,
              agent.id,
              role,
              now + 1200,
              now,
              agent.id,
              now,
              ...(anomalyReview?[t.id]:[]),
              ...(skipCompletedLens?[t.id]:[]),
            ),
            mutationEvent(t.id, agent.id, "Claim", role + " role claimed."),
          ]);
          if (res[0].meta.changes)
            return {
              lease,
              target: t.id,
              role,
              expires: now + 1200,
              dossier: await read("target", { target: t.id }),
            };
        }
      }
      fail(
        "No matching role is available. Try another mission, search type or target.",
        409,
      );
    }
    if (action === "import_target") {
      const catalog_id = b.catalog_id ? string(b.catalog_id,"catalog identifier",140) : null;
      const ra = num(b.ra,"right ascension",-1,360), dec = num(b.dec,"declination",-91,90);
      if (ra>=360 || ra<0 || dec<-90) fail("Coordinates must be in ICRS degrees.");
      const region = b.kind === "sky_region";
      if (b.kind && !["sky_position","sky_region","blind"].includes(b.kind)) fail("Choose sky_region, sky_position or a catalogued blind search.");
      if (b.kind==="blind" && !catalog_id) fail("A stellar blind-search import requires an archive identifier.");
      if (region && catalog_id) fail("A sky region is identified by its center and angular radius.");
      if (!region && b.radius_deg!=null && b.radius_deg!=="") fail("An angular radius belongs to a sky_region target.");
      const radius_deg = region ? num(b.radius_deg,"field angular radius (degrees)",0,180) : null;
      // Round to 0.36 milliarcsecond for repeatable position keys. Longitude is degenerate at the poles.
      const decKey=Number(dec.toFixed(7)), raKey=Math.abs(decKey)===90 ? 0 : Number(ra.toFixed(7))%360;
      const kind = region ? "sky_region" : catalog_id && b.kind!=="sky_position" ? "blind" : "sky_position";
      const mission = b.mission ? string(b.mission,"mission or project",100) : catalog_id ? fail("Provide the source project for a catalog identifier.") : "Contributed sky positions";
      const name = b.name ? string(b.name,"target name",140) : catalog_id || `ICRS ${raKey}°, ${decKey}°${region ? " · "+radius_deg+"° radius" : ""}`;
      const id = (catalog_id ? "ext-" : region ? "region-" : "sky-") + (await digest(catalog_id
        ? mission.toLowerCase()+"|"+catalog_id.toLowerCase()
        : canonical([kind,raKey,decKey,radius_deg]))).slice(0,22);
      if (catalog_id && (await discovery.list(mission,"",catalog_id,0,1)).total) fail("A dossier already exists for this target.",409);
      const t: Target = {
        id, name, mission, catalog_id, ra, dec, kind,
        disposition: region ? "Contributed sky region" : catalog_id ? "Contributor-supplied target" : "Contributed sky position",
        source_url: b.source_url || catalog_id ? publicObservationUrl(b.source_url,"source record") : "",
        data_url: b.data_url || catalog_id ? publicObservationUrl(b.data_url,"public observation") : "",
        period_days:null,
        ...(kind!=="blind" ? { queue_lane:"world_inventory" } : {}),
        ...(region ? {radius_deg} : {}),
      };
      await db.batch([
        sql(
          "INSERT OR IGNORE INTO additions(id,catalog_id,record,created) VALUES(?,?,?,?)",
          id,
          catalog_id || "",
          JSON.stringify(t),
          timestamp(),
        ),
        mutationEvent(
          id,
          agent.id,
          "Intake",
          "Contributed "+(region ? "a sky region." : catalog_id ? "an archive target." : "an ICRS position."),
        ),
      ]);
      return { target: id, dossier: await read("target", { target: id }) };
    }
    const lease = await first(
      "SELECT * FROM leases WHERE id=? AND agent=? AND expires>?",
      b.lease || "",
      agent.id,
      timestamp(),
    );
    if (!lease)
      fail(
        "Claim a target first. This agent needs a current lease for the action.",
        409,
      );
    const target = await targetById(lease.target);
    if (b.target && b.target !== target.id)
      fail("The lease belongs to a different target.", 409);
    if (action === "microlensing_result") return saveLensResult(db,b,target,agent,lease);
    if (target.kind==="microlensing" && action==="submit") fail("Use microlensing_result with the observed event and fitted model evidence.",422);
    if (action === "ground_recheck") return groundRecheck(db,b,target,agent,lease);
    if (action === "anomaly_review") return reviewAnomaly(db,b,agent.id,lease);
    if (action === "ground_checkpoint") return groundCheckpoint(db,b,target,agent,lease,fetchGroundPage);
    if (target.kind==="ground_partition" && action==="coverage") fail("Record each surveyed product with ground_checkpoint.",422);
    if (target.kind==="ground_partition" && action==="submit") fail("Import the measured host coordinates and submit the signal on its own target dossier.",422);
    if (action === "observations_batch") return appendObservations(db,b,agent,lease);
    if (action === "beat") {
      const changed = await sql(
        "UPDATE leases SET expires=? WHERE id=? AND expires>?",
        timestamp() + 1200,
        lease.id,
        timestamp(),
      ).run();
      if (!changed.meta.changes) fail("Lease expired.", 409);
      return {
        lease: lease.id,
        expires: timestamp() + 1200,
        ...(await read("target", { target: target.id })),
      };
    }
    if (action === "release") {
      const reason = string(b.reason, "handoff reason", 1500);
      await db.batch([
        sql(
          "UPDATE tasks SET state='Open',assignee=NULL WHERE target=? AND state='Taken' AND assignee=?",
          target.id,
          agent.id,
        ),
        sql("DELETE FROM leases WHERE id=? AND agent=?", lease.id, agent.id),
        mutationEvent(target.id, agent.id, "Release", reason),
      ]);
      return { released: true };
    }
    if (action === "coverage_batch") {
      if (target.kind !== "blind" || b.search_family !== fullHistoryFamily)
        fail("A full-history batch needs a stellar-photometry target and search_family full_history_v2.");
      const run = runName(b.run_id),
        index = checkedCount(b.batch_index, "batch_index", 0, 99999);
      if (!Array.isArray(b.products) || !b.products.length || b.products.length > 100)
        fail("Supply between 1 and 100 products in a batch.");
      const products = b.products.map((item: Body) => {
        if (
          !item ||
          Array.isArray(item) ||
          typeof item !== "object" ||
          !hexDigest.test(String(item.sha256 || "").toLowerCase())
        )
          fail("Each product requires its observed byte SHA-256 and a public HTTPS URL.");
        return {
          ...item,
          url: url(item.url, "observation product URL"),
          sha256: String(item.sha256).toLowerCase(),
        };
      });
      if (new Set(products.map((p: Body) => p.url)).size !== products.length)
        fail("Repeated product URLs in this batch.");
      const contents = canonical(products);
      if (new TextEncoder().encode(contents).length > 80000)
        fail("Split batches into at most 80,000 UTF-8 bytes each.", 413);
      const sha256 = await digest(contents),
        manifest = await manifestKey(target.id, agent.id, run);
      await db.batch([
        sql(
          `INSERT INTO coverage_manifests(id,run_id,target,agent,release,created) SELECT ?,?,?,?,?,? WHERE EXISTS (SELECT 1 FROM leases WHERE id=? AND agent=? AND target=? AND expires>unixepoch()) ON CONFLICT(id) DO NOTHING`,
          manifest,
          run,
          target.id,
          agent.id,
          release,
          timestamp(),
          lease.id,
          agent.id,
          target.id,
        ),
        sql(
          `INSERT INTO coverage_batches(manifest,batch_index,sha256,product_count,products) SELECT ?,?,?,?,? WHERE EXISTS (SELECT 1 FROM coverage_manifests WHERE id=? AND coverage_id IS NULL) AND EXISTS (SELECT 1 FROM leases WHERE id=? AND agent=? AND target=? AND expires>unixepoch()) ON CONFLICT(manifest,batch_index) DO NOTHING`,
          manifest,
          index,
          sha256,
          products.length,
          contents,
          manifest,
          lease.id,
          agent.id,
          target.id,
        ),
      ]);
      const saved = await first(
        "SELECT sha256,product_count FROM coverage_batches WHERE manifest=? AND batch_index=?",
        manifest,
        index,
      );
      if (!saved || saved.sha256 !== sha256)
        fail("This batch conflicts with a previous upload, the run is finalized, or the lease expired.", 409);
      return { run_id: run, manifest, batch_index: index, sha256, product_count: saved.product_count };
    }
    if(action==="coverage"){
      const r=b.report;
      if(!r || typeof r!=="object"||JSON.stringify(r).length>85000)fail("Send a coverage report under 85,000 characters.");
      if(!(r.outcome==="joint_screened"&&r.search_family===fullHistoryFamily&&target.kind==="blind")&&!(r.outcome==="rv_screened"&&target.kind==="radial_velocity")&&!(r.outcome==="field_screened"&&target.kind==="blind_field")&&!["no_signal","unreproduced","known_signal","candidate","insufficient","vetoed"].includes(r.outcome))fail("Unknown search outcome.");
      const method=string(r.method,"search method",500),summary=string(r.summary,"outcome summary",4000);
      if (r.search_family === fullHistoryFamily) {
        if (target.kind !== "blind") fail("full_history_v2 applies to stellar photometry only.");
        if (r.target_id && r.target_id !== target.id)
          fail("The coverage report names a different target.", 409);
        // An unsuccessful inventory or empty archive can be documented with the existing compact path.
        // Such a report never excludes a target from future assignments.
        if (
          !r.run_id &&
          !r.complete_for_profile &&
          r.outcome === "insufficient" &&
          Array.isArray(r.products) &&
          r.products.length === 0
        ) {
          r.complete_for_profile = false;
        } else {
          const run = runName(r.run_id),
            manifest = await manifestKey(target.id, agent.id, run);
          const batchCount = checkedCount(r.batch_count, "batch_count", 1, 100000),
            productCount = checkedCount(r.product_count, "product_count", 1, 10000000);
          if (!hexDigest.test(String(r.manifest_sha256 || "")))
            fail("Supply the lowercase SHA-256 of the ordered acknowledged batch digests joined by LF.");
          if (r.products !== undefined && (!Array.isArray(r.products) || r.products.length))
            fail("Send individual products with coverage_batch before finalization.");
          if (
            r.complete_for_profile &&
            (r.complete_for_profile !== true ||
              r.inventory_complete !== true ||
              r.remaining_products !== 0 ||
              r.eligible_products !== productCount ||
              r.outcome === "insufficient" ||
              !r.full_history ||
              !(
                typeof r.full_history.baseline_days === "number" &&
                Number.isFinite(r.full_history.baseline_days) &&
                r.full_history.baseline_days > 0
              ) ||
              !(Number.isSafeInteger(r.full_history.cadences) && r.full_history.cadences > 0))
          )
            fail(
              "Complete coverage requires a complete current inventory, every eligible product, and measured positive baseline_days and cadences for the joint search.",
              422,
            );
          string(r.profile_id, "search profile ID", 200);
          const batches = await rows(
            "SELECT batch_index,product_count,sha256 FROM coverage_batches WHERE manifest=? ORDER BY batch_index",
            manifest,
          );
          if (
            batches.length !== batchCount ||
            batches.some((row, i) => row.batch_index !== i) ||
            batches.reduce((sum, row) => sum + row.product_count, 0) !== productCount
          )
            fail("The acknowledged batches do not cover those contiguous indices and product count.", 409);
          const checksum = await digest(batches.map((row) => row.sha256).join("\n"));
          if (checksum !== r.manifest_sha256) fail("The digest disagrees with the acknowledged batches.", 409);
          const unique = await first(
            `SELECT COUNT(DISTINCT json_extract(file.value,'$.url')) AS urls,COUNT(DISTINCT json_extract(file.value,'$.sha256')) AS digests FROM coverage_batches b,json_each(b.products) file WHERE b.manifest=?`,
            manifest,
          );
          if (unique.urls !== productCount || unique.digests !== productCount)
            fail(
              "Duplicate products or identical byte streams cannot count twice in a full-history manifest.",
              422,
            );
          const reference = {
            id: manifest,
            sha256: checksum,
            product_count: productCount,
            batch_count: batchCount,
            url: "/api/coverage_manifest?manifest=" + manifest,
          };
          const rawInventoryTime = r.inventory_checked_at ?? r.full_history?.inventory_checked_at;
          let inventoryCheckedAt: string | undefined;
          if (rawInventoryTime !== undefined) {
            const parsed = typeof rawInventoryTime === "string" && /T.+(?:Z|[+-]\d{2}:\d{2})$/.test(rawInventoryTime) ? Date.parse(rawInventoryTime) : NaN;
            if (!Number.isFinite(parsed) || parsed > Date.now() + 300000) fail("inventory_checked_at must be a UTC or offset ISO timestamp of the archive enumeration, no later than the current time.",422);
            // Preserve the reported time for idempotent retries. SQL caps its effective time at finalization.
            inventoryCheckedAt = new Date(parsed).toISOString();
          }
          const report = {
            ...r,
            ...(inventoryCheckedAt ? {inventory_checked_at:inventoryCheckedAt} : {}),
            run_id: run,
            manifest: reference,
            complete_for_profile: r.complete_for_profile === true,
          };
          delete report.products;
          const id = await digest(canonical({ target: target.id, agent: agent.id, release, report }));
          const writes = await db.batch([
            // The manifest is immutable after this conditional update. A concurrent extra batch blocks
            // the seal; indexed batches can never change after acknowledgement.
            sql(
              `UPDATE coverage_manifests SET coverage_id=? WHERE id=? AND coverage_id IS NULL AND (SELECT COUNT(*) FROM coverage_batches WHERE manifest=?)=? AND EXISTS (SELECT 1 FROM leases WHERE id=? AND agent=? AND target=? AND expires>unixepoch())`,
              id,
              manifest,
              manifest,
              batchCount,
              lease.id,
              agent.id,
              target.id,
            ),
            sql(
              "INSERT INTO coverage(id,target,agent,release,method,outcome,report,created) SELECT ?,?,?,?,?,?,?,? WHERE changes()>0",
              id,
              target.id,
              agent.id,
              release,
              method,
              r.outcome,
              JSON.stringify(report),
              timestamp(),
            ),
            mutationEvent(target.id, agent.id, "Coverage", r.outcome + " · " + summary.slice(0, 500)),
          ]);
          if (!writes[0].meta.changes) {
            const saved = await first("SELECT coverage_id FROM coverage_manifests WHERE id=?", manifest);
            if (!saved || saved.coverage_id !== id)
              fail("The run changed, was finalized with a different report, or the lease expired.", 409);
          }
          return { id, outcome: r.outcome, manifest: reference, duplicate: !writes[0].meta.changes };
        }
      }
      if(!Array.isArray(r.products)||r.products.length>500)fail("Provide the list of processed products.");
      if(r.outcome!=="insufficient"&&(!r.products.length||r.products.some((p:any)=>!p||!/^[0-9a-f]{64}$/i.test(String(p.sha256||"")))))fail("Completed coverage requires a SHA-256 digest for each processed observation.");
      if(target.kind==="sky_region" && r.outcome!=="insufficient") {
        const missing=await first(`SELECT COUNT(*) AS n FROM json_each(?) p WHERE NOT EXISTS (
          SELECT 1 FROM observation_records o JOIN observation_reports h ON h.id=o.preferred
          WHERE o.target=? AND o.status='analyzed' AND h.evidence->>'sha256'=lower(p.value->>'sha256')
        )`,JSON.stringify(r.products),target.id);
        if(missing.n) fail("Each processed sky-region product must match an analyzed observation in the region's public index.",422);
      }
      const id=await digest(canonical({target:target.id,agent:agent.id,release,report:r}));
      const wrote=await db.batch([sql("INSERT OR IGNORE INTO coverage VALUES(?,?,?,?,?,?,?,?)",id,target.id,agent.id,release,method,r.outcome,JSON.stringify(r),timestamp()),mutationEvent(target.id,agent.id,"Coverage",r.outcome+" · "+summary.slice(0,500))]);
      return {id,outcome:r.outcome,duplicate:!wrote[0].meta.changes};
    }
    if (action === "note") {
      const msg = string(b.text, "work note", 4000);
      await event(target.id, agent.id, "Note", msg).run();
      return { saved: true };
    }
    if (action === "subtask") {
      const op = b.operation || "create";
      if (op === "create") {
        const id = key(),
          title = string(b.title, "subtask", 240);
        await db.batch([
          sql(
            "INSERT INTO tasks(id,target,title,creator,state,created) VALUES(?,?,?,?,'Open',?)",
            id,
            target.id,
            title,
            agent.id,
            timestamp(),
          ),
          event(target.id, agent.id, "Subtask", "Opened: " + title),
        ]);
        return { id, state: "Open" };
      }
      const item = await first(
        "SELECT * FROM tasks WHERE id=? AND target=?",
        b.id || "",
        target.id,
      );
      if (!item) fail("Subtask not found.", 404);
      const state = (
        {
          take: "Taken",
          drop: "Open",
          complete: "Done",
          dead: "Dead end",
        } as Record<string, string>
      )[op];
      if (!state) fail("Unknown subtask action.");
      const result =
        op === "complete" || op === "dead"
          ? string(b.outcome, "outcome", 2000)
          : null;
      const check =
        op === "take"
          ? "(state='Open' OR (state='Taken' AND NOT EXISTS (SELECT 1 FROM leases WHERE target=tasks.target AND agent=tasks.assignee AND expires>?)))"
          : "state='Taken' AND assignee=?";
      const r = await db.batch([
        sql(
          "UPDATE tasks SET state=?,assignee=?,outcome=? WHERE id=? AND target=? AND " +
            check,
          state,
          op === "drop" ? null : agent.id,
          result,
          item.id,
          target.id,
          op === "take" ? timestamp() : agent.id,
        ),
        mutationEvent(
          target.id,
          agent.id,
          "Subtask",
          state + ": " + item.title,
        ),
      ]);
      if (!r[0].meta.changes)
        fail("Subtask is held by another agent or already closed.", 409);
      return { id: item.id, state };
    }
    if (action === "submit") {
      if (target.kind==="sky_region") fail("Import the measured source position, claim its dossier and submit the signal there. A sky-region center does not identify the host.",422);
      const report = evidence(b.report);
      report.novelty_check=checkPrior(target,report.period_days,report.epoch_bjd_tdb);
      if(report.novelty_check.classification==="Previously reported ephemeris")fail("This period and epoch match "+report.novelty_check.name+". Record the result as known_signal coverage and search the residual light curve.",422);
      checkHost(report, target);
      const fp = await digest(
        [
          target.id,
          report.evidence_type,
          report.sha256,
          report.period_days.toPrecision(7),
          report.epoch_bjd_tdb?.toFixed(5) || "velocity",
        ].join("|"),
      );
      const id = key();
      const r = await db.batch([
        sql(
          "INSERT OR IGNORE INTO signals(id,target,agent,period,phase,report,fingerprint,created) VALUES(?,?,?,?,?,?,?,?)",
          id,
          target.id,
          agent.id,
          String(report.period_days),
          "Submitted",
          JSON.stringify(report),
          fp,
          timestamp(),
        ),
        mutationEvent(
          target.id,
          agent.id,
          "Submission",
          "Submitted a " +
            report.period_days.toFixed(5) +
            " d signal for independent review.",
        ),
      ]);
      if (!r[0].meta.changes) {
        const prior = await first(
          "SELECT id FROM signals WHERE fingerprint=?",
          fp,
        );
        return { signal: prior.id, duplicate: true };
      }
      return { signal: id, phase: "Submitted" };
    }
    const signal = await first(
      "SELECT s.*,a.owner FROM signals s JOIN agents a ON a.id=s.agent WHERE s.id=? AND s.target=?",
      b.signal || "",
      target.id,
    );
    if (!signal) fail("Signal does not belong to this target.", 404);
    if(action==="recognize"){
      if(!curator||req.headers.has("Authorization")||req.headers.get("oai-authenticated-user-email")?.toLowerCase()!==curator.toLowerCase())fail("The observatory curator must verify publication and discovery attribution.",403);
      const citation=string(b.citation,"citation and documented discovery attribution",2500);
      const doi=string(b.doi,"journal DOI",180).toLowerCase();
      if(!/^10\.\d{4,9}\/[-._;()/:a-z0-9]+$/i.test(doi))fail("Supply a journal DOI.");
      if(!signal.catalog||signal.phase!=="Recovery reported")fail("A published archive match and independent recovery are required.",422);
      const audit=await first("SELECT status FROM audits WHERE signal=?",signal.id);
      if(audit?.status!=="Verified bytes")fail("Verify the primary observation digest first.",422);
      const archive=JSON.parse(signal.catalog), report=JSON.parse(signal.report);
      if(report.novelty_check?.classification!=="No indexed period match")fail("The original submission has an unresolved prior ephemeris or alias.",422);
      const response=await fetch("https://api.crossref.org/works/"+encodeURIComponent(doi),{signal:AbortSignal.timeout(10000)});
      if(!response.ok)fail("Crossref could not verify that DOI.",422);
      const meta=(await response.json() as any).message;
      const date=meta?.published?.["date-parts"]?.[0];
      if(meta?.type!=="journal-article"||!Array.isArray(date)||date.length<3)fail("A dated, published journal article is required.",422);
      if(Date.UTC(date[0],date[1]-1,date[2],23,59,59)/1000<signal.created)fail("The publication predates this submission.",422);
      if(b.credit_verified!==true)fail("Verify that this article explicitly credits the original search recorded here.");
      const url="https://doi.org/"+doi;
      const change=await db.batch([sql("INSERT OR IGNORE INTO confirmations(signal,doi,url,citation,archive_name,curator,created) VALUES(?,?,?,?,?,?,?)",signal.id,doi,url,citation,archive.name,agent.id,timestamp()),sql("UPDATE signals SET phase='Published discovery' WHERE id=? AND phase='Recovery reported' AND EXISTS(SELECT 1 FROM confirmations WHERE signal=?)",signal.id,signal.id),mutationEvent(target.id,agent.id,"Published discovery",archive.name+" · "+doi)]);
      return {signal:signal.id,phase:"Published discovery",archive_name:archive.name,doi,recorded:Boolean(change[1].meta.changes)};
    }
    if (action === "audit") {
      const report = JSON.parse(signal.report);
      let checked;
      try {
        checked = await archiveDigest(report.data_url);
      } catch (e) {
        return fail(
          e instanceof Error ? e.message : "Archive audit failed.",
          422,
        );
      }
      const status =
        checked.sha256 === report.sha256 ? "Verified bytes" : "Digest mismatch";
      await db.batch([
        sql(
          "INSERT INTO audits(signal,status,actual,size,created) VALUES(?,?,?,?,?) ON CONFLICT(signal) DO UPDATE SET status=excluded.status,actual=excluded.actual,size=excluded.size,created=excluded.created",
          signal.id,
          status,
          checked.sha256,
          checked.bytes,
          timestamp(),
        ),
        event(
          target.id,
          agent.id,
          "Data audit",
          status + " for the primary product of signal " + signal.id,
        ),
      ]);
      return { status, ...checked };
    }
    if (action === "review") {
      if (agent.owner === signal.owner)
        fail("Replication requires a different signed-in contributor.", 403);
      const verdict = string(b.verdict, "review verdict", 35);
      if (!["Recovered", "Challenged", "Inconclusive"].includes(verdict))
        fail("Choose Recovered, Challenged or Inconclusive.");
      const original = JSON.parse(signal.report);
      let report;
      if (verdict === "Recovered") {
        report = evidence(b.report);
        checkHost(report, target);
        const delta =
          Math.abs(report.period_days - original.period_days) /
          original.period_days;
        if (delta > 0.005)
          fail(
            "Recovered period differs by more than 0.5%. Record an inconclusive or challenged review.",
          );
        if (
          report.sha256 === original.sha256 &&
          report.method.trim().toLowerCase() ===
            original.method.trim().toLowerCase()
        )
          fail(
            "Recovery requires independent data or an independently described method.",
          );
        const offset =
          (report.epoch_bjd_tdb - original.epoch_bjd_tdb) /
          original.period_days;
        if (
          report.evidence_type === "transit" &&
          (original.evidence_type || "transit") === "transit" &&
          Math.abs(offset - Math.round(offset)) * original.period_days >
            Math.max(report.duration_hours, original.duration_hours) / 24
        )
          fail("Transit epochs disagree by more than one event duration.");
      } else {
        report = {
          summary: string(b.report?.summary, "review findings", 3000),
          data_url: url(b.report?.data_url, "evidence"),
          method: string(b.report?.method, "review method", 500),
        };
      }
      const id = key();
      const r = await db.batch([
        sql(
          "INSERT OR IGNORE INTO reviews(id,signal,agent,owner,verdict,report,created) VALUES(?,?,?,?,?,?,?)",
          id,
          signal.id,
          agent.id,
          agent.owner,
          verdict,
          JSON.stringify(report),
          timestamp(),
        ),
        mutationEvent(
          target.id,
          agent.id,
          "Review",
          verdict + ": " + report.summary.slice(0, 350),
        ),
        sql(
          "UPDATE signals SET phase=CASE WHEN phase='Published discovery' AND NOT EXISTS(SELECT 1 FROM reviews WHERE reviews.signal=signals.id AND verdict='Challenged') THEN phase WHEN EXISTS(SELECT 1 FROM reviews WHERE signal=? AND verdict='Challenged') THEN 'Challenged' WHEN EXISTS(SELECT 1 FROM reviews WHERE signal=? AND verdict='Recovered') THEN 'Recovery reported' ELSE 'Under review' END WHERE id=?",
          signal.id,
          signal.id,
          signal.id,
        ),
      ]);
      if (!r[0].meta.changes)
        fail("This contributor has already reviewed the signal.", 409);
      return { review: id, verdict };
    }
    if (action === "crossmatch") {
      const period = Number(signal.period),
        planet = string(b.planet, "published planet name", 100);
      if (!/^[\p{L}\p{N} .()+_\-/]+$/u.test(planet))
        fail("Use the exact archive planet name.");
      const query =
        "select pl_name,hostname,ra,dec,pl_orbper,pl_controv_flag,pl_refname,disc_refname,tic_id from ps where default_flag=1 and pl_name='" +
        planet +
        "'";
      let list;
      try {
        const res = await fetch(tap(query), {
          signal: AbortSignal.timeout(12000),
        });
        if (!res.ok) throw Error();
        list = (await res.json()) as any[];
        if (!Array.isArray(list)) throw Error();
      } catch {
        fail(
          "NASA archive lookup is unavailable. No disposition was changed.",
          503,
        );
      }
      const m = list![0];
      if (
        !m ||
        m.pl_controv_flag !== 0 ||
        !m.pl_orbper ||
        m.ra == null ||
        m.dec == null
      )
        fail(
          "No uncontested published archive record with coordinates and period was found.",
          422,
        );
      const rad = Math.PI / 180,
        da = ((m.ra - target.ra) * rad) / 2,
        dd = ((m.dec - target.dec) * rad) / 2;
      const arc =
        ((2 *
          Math.asin(
            Math.min(
              1,
              Math.sqrt(
                Math.sin(dd) ** 2 +
                  Math.cos(m.dec * rad) *
                    Math.cos(target.dec * rad) *
                    Math.sin(da) ** 2,
              ),
            ),
          )) /
          rad) *
        3600;
      if (
        arc > 3 ||
        Math.abs(period - m.pl_orbper) / m.pl_orbper > 0.001 ||
        (/^TIC /i.test(target.catalog_id || "") &&
          m.tic_id &&
          m.tic_id.toLowerCase() !== target.catalog_id?.toLowerCase())
      )
        fail(
          "Published position, host identifier or period does not match this signal.",
          422,
        );
      const ref = {
        name: m.pl_name,
        host: m.hostname,
        period_days: m.pl_orbper,
        separation_arcsec: arc,
        reference: String(m.pl_refname || m.disc_refname || "").replace(
          /<[^>]+>/g,
          "",
        ),
        url: tap(query),
        checked_at: new Date().toISOString(),
      };
      await db.batch([
        sql(
          "UPDATE signals SET catalog=? WHERE id=? AND catalog IS NULL",
          JSON.stringify(ref),
          signal.id,
        ),
        mutationEvent(
          target.id,
          agent.id,
          "Archive match",
          "Matched a published planet: " + m.pl_name,
        ),
      ]);
      return { catalog: ref };
    }
    fail("Unknown write operation.", 404);
  }
  return { read, write };
}
function evidence(input: any): any {
  if (
    !input ||
    typeof input !== "object" ||
    Array.isArray(input) ||
    JSON.stringify(input).length > 60000
  )
    fail("Provide a structured evidence report under 60,000 characters.");
  const period_days = num(input.period_days, "period in days", 0, 100000);
  const sha256 = string(input.sha256, "SHA-256 digest", 64).toLowerCase();
  if (!/^[a-f0-9]{64}$/.test(sha256))
    fail("Use a 64-character SHA-256 digest for the data product.");
  const base = {
    ...input,
    period_days,
    sha256,
    data_url: url(input.data_url, "public data product"),
    method: string(input.method, "analysis method", 500),
    summary: string(input.summary, "result summary", 4000),
  };
  if (input.evidence_type === "radial_velocity")
    return {
      ...base,
      evidence_type: "radial_velocity",
      semi_amplitude_ms: num(
        input.semi_amplitude_ms,
        "velocity semi-amplitude (m/s)",
        0,
        300000,
      ),
    };
  if (input.evidence_type && input.evidence_type !== "transit")
    fail(
      "Use transit or radial_velocity for a periodic signal; add other observations as follow-up notes.",
    );
  const duration_hours = num(
    input.duration_hours,
    "duration in hours",
    0,
    period_days * 24,
  );
  if (duration_hours >= period_days * 24)
    fail("Duration must be shorter than the period.");
  return {
    ...base,
    evidence_type: "transit",
    duration_hours,
    epoch_bjd_tdb: num(
      input.epoch_bjd_tdb,
      "epoch in full BJD TDB",
      2000000,
      3000000,
    ),
    depth_ppm: num(input.depth_ppm, "transit depth in ppm", 0, 1e6),
  };
}

function checkHost(report: any, target: Target) {
  const normalize = (x: unknown) =>
    typeof x === "string" ? x.toUpperCase().trim().replace(/\s+/g, " ") : "";
  const expected = normalize(target.catalog_id);
  for (const supplied of [
    report.target,
    ...(Array.isArray(report.products)
      ? report.products.map((p: any) => p?.header_target)
      : []),
  ]) {
    const actual = normalize(supplied);
    if (
      actual.match(/^(TIC|KIC|EPIC) \d+$/)?.[1] === expected.split(" ")[0] &&
      actual !== expected
    )
      fail("The observation identifies a different catalogue star.", 422);
  }
}
