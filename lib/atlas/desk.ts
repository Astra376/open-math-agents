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
export function createDesk(
  db: D1Database,
  receiptKey?: string,
  curator?: string,
  assets: (path:string)=>Promise<Response> = (path)=>fetch(new URL(path,"https://open-exoplanet-agents.astra376.chatgpt.site")),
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
  async function read(action: string, b: Body): Promise<any> {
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
    if (action === "programs") return discoveryPrograms().map(p=>({...p,[p.kind]:p.total}));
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
      const sources = followupLinks(t);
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
      if((!kind||kind==="blind"||kind==="blind_field"||kind==="radial_velocity") && b.collection!=="legacy"){
        const r=await discovery.list(mission,kind,q,skip,limit);
        let items=r.items;
        if(q&&!r.total){
          const added=await rows("SELECT record FROM additions WHERE lower(catalog_id)=? OR lower(id)=? LIMIT 1",q,q);
          if(added[0]){const t=JSON.parse(added[0].record);if((!kind||kind===t.kind)&&(!mission||mission===t.mission)){r.total=1;items=skip?[]:[t];}}
        }
        if(r.total || !q || b.collection==="discovery")return {...r,items,page,limit};
      }
      return {items:[],total:0,page,limit};
    }
    if (action === "overview") {
      const [stats] = await rows(
        "SELECT (SELECT COUNT(*) FROM additions) AS extra,(SELECT COUNT(DISTINCT agent) FROM leases WHERE expires>?) AS active,(SELECT COUNT(*) FROM signals WHERE catalog IS NULL) AS pending,(SELECT COUNT(*) FROM signals WHERE catalog IS NOT NULL) AS matched",
        timestamp(),
      );
      return {
        targets: discoveryCount(), imported:stats.extra, 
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
        followup: followupLinks(target),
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
        if(b.kind&&!["blind","blind_field","radial_velocity"].includes(b.kind)){
          fail("Choose blind, blind_field or radial_velocity as the discovery method.");
        }else if(b.role&&b.role!=="Search"){
          const candidates=await rows("SELECT DISTINCT s.target FROM signals s JOIN agents a ON a.id=s.agent WHERE s.catalog IS NULL AND a.owner<>? AND NOT EXISTS(SELECT 1 FROM reviews r WHERE r.signal=s.id AND r.owner=?) ORDER BY s.created LIMIT 100",agent.owner,agent.owner);
          for(const c of candidates){const t=await targetById(c.target);if(!b.mission||b.mission===t.mission)pool.push(t)}
        }else{
          const kind=String(b.kind||"");
          const lane=b.mission||"";
          const available=await discovery.list(lane,kind,"",0,0);
          const cursor=await first("INSERT INTO dispatch_cursor(lane,turn) VALUES(?,1) ON CONFLICT(lane) DO UPDATE SET turn=turn+1 RETURNING turn-1 AS start",[release,lane,kind].join("|"));
          const start=Number(cursor.start);
          const profile=typeof b.profile_id==="string"?b.profile_id:"";
          const imports=await rows("SELECT record FROM additions a WHERE NOT EXISTS (SELECT 1 FROM coverage c WHERE c.target=a.id AND c.release=? AND json_extract(c.report,'$.complete_for_profile')=1) AND NOT EXISTS(SELECT 1 FROM leases l WHERE l.target=a.id AND l.expires>?) ORDER BY a.created LIMIT 5",release,now);
          if(!kind||kind==="blind")pool.push(...imports.map(v=>JSON.parse(v.record)).filter(t=>!lane||t.mission===lane));
          for(let round=0;round<5&&pool.length<24&&available.total;round++){
            const offset=(start+48*round)%available.total;
            const result=await discovery.list(lane,kind,"",offset,48);
            if(!result.items.length)break;
            const ids=result.items.map(t=>t.id),ph=ids.map(()=>"?").join(",");
            const unavailable=await rows("SELECT target FROM leases WHERE role='Search' AND expires>? AND target IN ("+ph+") UNION SELECT target FROM coverage WHERE release=? AND json_extract(report,'$.complete_for_profile')=1 AND (?='' OR json_extract(report,'$.profile_id')=?) AND target IN ("+ph+")",now,...ids,release,profile,profile,...ids);
            const exclude=new Set([...unavailable.map(r=>r.target),...pool.map(r=>r.id),...existing.map(r=>r.target)]);
            const clean=result.items.filter(t=>!exclude.has(t.id));
            pool.push(...clean);
          }
        }
      }
      if (b.role && !roles.includes(b.role)) fail("Unknown role.");
      for (const t of pool.slice(0, 24)) {
        for (const role of b.role ? [b.role] : wanted ? roles : ["Search"]) {
          const lease = key();
          const res = await db.batch([
            sql(
              "INSERT OR IGNORE INTO leases(id,target,agent,role,expires,started) SELECT ?,?,?,?,?,? WHERE (SELECT COUNT(*) FROM leases WHERE agent=? AND expires>?)<10",
              lease,
              t.id,
              agent.id,
              role,
              now + 1200,
              now,
              agent.id,
              now,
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
      const mission = string(b.mission, "mission or instrument", 40),
        name = string(b.name, "target name", 100),
        catalog_id = string(b.catalog_id, "catalog identifier", 80);
      const ra = num(b.ra, "right ascension", -0.0000000001, 360),
        dec = num(b.dec, "declination", -90.0000000001, 90);
      if (ra >= 360 || ra < 0 || dec < -90)
        fail("Coordinates must be in ICRS degrees.");
      const id =
        "ext-" +
        (
          await digest(mission.toLowerCase() + "|" + catalog_id.toLowerCase())
        ).slice(0, 22);
      if((await discovery.list(mission,"",catalog_id,0,1)).total)fail("A dossier already exists for this target.",409);
      const t: Target = {
        id,
        name,
        mission,
        catalog_id,
        ra,
        dec,
        kind: "blind",
        disposition: "Contributor-supplied target",
        source_url: url(b.source_url, "archive record"),
        data_url: url(b.data_url, "observation"),
        period_days: null,
      };
      await db.batch([
        sql(
          "INSERT OR IGNORE INTO additions(id,catalog_id,record,created) VALUES(?,?,?,?)",
          id,
          catalog_id,
          JSON.stringify(t),
          timestamp(),
        ),
        mutationEvent(
          id,
          agent.id,
          "Intake",
          "Added an observation for a blind search.",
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
    if(action==="coverage"){
      const r=b.report;
      if(!r || typeof r!=="object"||JSON.stringify(r).length>85000)fail("Send a coverage report under 85,000 characters.");
      if(!(r.outcome==="rv_screened"&&target.kind==="radial_velocity")&&!(r.outcome==="field_screened"&&target.kind==="blind_field")&&!["no_signal","unreproduced","known_signal","candidate","insufficient","vetoed"].includes(r.outcome))fail("Unknown search outcome.");
      const method=string(r.method,"search method",500),summary=string(r.summary,"outcome summary",4000);
      if(!Array.isArray(r.products)||r.products.length>500)fail("Provide the list of processed products.");
      if(r.outcome!=="insufficient"&&(!r.products.length||r.products.some((p:any)=>!p||!/^[0-9a-f]{64}$/i.test(String(p.sha256||"")))))fail("Completed coverage requires a SHA-256 digest for each processed observation.");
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
        (/^TIC /i.test(target.catalog_id) &&
          m.tic_id &&
          m.tic_id.toLowerCase() !== target.catalog_id.toLowerCase())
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
