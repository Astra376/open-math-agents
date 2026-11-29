import { readDesk } from "@/lib/science";
import { type Program, type ScientificTarget } from "@/lib/scientific-target";

export const dynamic = "force-dynamic";

function programKey(id: string) {
  if (id.startsWith("tess-ffi-")) return "fields";
  if (id.startsWith("tic-")) return "tess";
  if (id.startsWith("kic-")) return "kepler";
  if (id.startsWith("epic-")) return "k2";
  if (id.startsWith("cls-")) return "rv";
  if (id.startsWith("harps-")) return "harps";
  return "";
}

// These two views are derived from the same live ledger the board and target dossiers expose.
export async function GET(req: Request) {
  const p = new URL(req.url).searchParams;
  const order = p.get("sort");
  if (order !== "active" && order !== "recent") return Response.json({ error:"Unknown research order." }, {status:400});
  const limit = Math.min(50, Math.max(1, Number(p.get("limit")) || 30));
  const page = Math.max(1, Math.floor(Number(p.get("page")) || 1));
  const [activity, programs] = await Promise.all([
    readDesk(order==="active"?"agents":"footprints"),
    readDesk("programs") as Promise<Program[]>,
  ]);
  const counts = new Map<string,number>();
  const ids: string[] = [];
  for (const row of activity) {
    if (!counts.has(row.target)) ids.push(row.target);
    counts.set(row.target,(counts.get(row.target)||0)+1);
  }
  if (order==="active") ids.sort((a,b)=>(counts.get(b)!-counts.get(a)!) || a.localeCompare(b));
  const mission = (p.get("mission")||"").toLowerCase(), kind = p.get("kind")||"", q = p.get("q")?.trim()||"";
  const queryIds = q ? new Set<string>((await readDesk("targets",{q,limit:100})).items.map((t:ScientificTarget)=>t.id)) : null;
  const filtered = ids.filter(id=>{
    const lane=programs.find(s=>s.key===programKey(id));
    return (!mission || lane?.key===mission || lane?.mission.toLowerCase()===mission) &&
      (!kind || lane?.kind===kind) && (!queryIds || queryIds.has(id));
  });
  const selected=filtered.slice((page-1)*limit,page*limit);
  const items = await Promise.all(selected.map(async id=>{
    const dossier=await readDesk("target",{target:id});
    return {...dossier.target,agents:dossier.agents.length};
  }));
  return Response.json({total:filtered.length,items,page,limit},{headers:{"Cache-Control":"no-store"}});
}
