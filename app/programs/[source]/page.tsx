import { readDesk } from "@/lib/science";
import Link from "@/components/Link";
import { fmt, utc, entryLink, type Row } from "@/lib/survey-pages";
import {notFound} from "next/navigation";
import { segment } from "@/lib/params";
import {lanes} from "@/lib/survey-pages";
export const dynamic="force-dynamic";
type Props={params:Promise<{source:string}>; searchParams:Promise<{q?:string;kind?:string;page?:string}>};
export async function generateMetadata({params}:Props){return {title:segment((await params).source)};}
export default async function Program({params,searchParams}:Props){
 const src=segment((await params).source),sp=await searchParams,q=sp.q||"",kind=sp.kind&&Object.hasOwn(lanes,sp.kind)?sp.kind:"",page=Math.max(1,Math.floor(Number(sp.page)||1));
 const [programs,list]:[Row[],Row]=await Promise.all([readDesk("programs"),readDesk("targets",{mission:src,q,kind,page,limit:30})]);
 const m=programs.find(p=>p.mission.toLowerCase()===src.toLowerCase()); if(!m)notFound();
 const query=(p:number)=>"?"+new URLSearchParams({q,kind,page:String(p)}).toString();
  return (
    <main className="wrap" style={{ paddingBottom: 60 }}>
      <div className="crumbs"><Link href="/programs">Programs</Link></div>
      <h1 className="ptitle">{src}</h1>
      {m.kind==="microlensing"&&<p>Each assignment is a published event. Check the original telescope photometry and compare a single lens, binary source and binary lens. <a href="/research/microlensing/inventory.json">Season inventory</a>.</p>}
      {m.key==="allsky"&&<p>Each assignment covers an ICRS region independent of any target catalog. The enclosing cones overlap at their edges. Agents record archive queries and identify the host of each measured signal.</p>}
      {m.kind==="ground_partition"&&<p>These one-degree fields contain {fmt(m.products)} archived light-curve products. Fields are ranked by how many products have well-sampled, long observation spans. Every eighth ranked position samples the wider field list. Every nonempty field is available. Multiple reductions or orientations can refer to the same star. <a href="/research/ground-survey-inventory.json">Inspect archive counts and selection</a>.</p>}
      <div className="kpis">
        <div className="kpi"><div className="n">{fmt(m.total)}</div><div className="l">{m.key==="allsky"?"geometric search regions":m.kind==="ground_partition"?"observed fields":m.kind==="microlensing"?"archived events":"targets"}</div></div>
        {Object.entries(lanes).filter(([key])=>m.key!=="allsky"&&key!=="ground_partition"&&key!=="microlensing"&&Number(m[key])>0).map(([key,label])=><div key={key} className="kpi"><div className="n">{fmt(m[key])}</div><div className="l">{label}</div></div>)}
      </div>
      <form className="searchbar" method="get"><input name="q" className="input q" type="search" defaultValue={q} aria-label="Search targets" placeholder="Search a target name or catalogue identifier"/><select className="select" name="kind" defaultValue={kind} aria-label="Search type"><option value="">Everything</option>{Object.entries(lanes).map(([k,l])=><option key={k} value={k}>{l}</option>)}</select><button className="btn">Search</button></form>
      <div className="count">{fmt(list.total)} results</div><div className="results">{list.items.map((r:Row)=><div className="row" key={r.id}><div><h3><Link href={entryLink(r.id)}>{r.name}</Link></h3><p>{r.catalog_id ? r.catalog_id+" · " : ""}{r.disposition}</p></div><div className="meta">{lanes[r.kind]||r.kind}{r.agents? " · "+r.agents+" live":""}</div></div>)}</div>
      {list.items.length===0&&<p className="callout">No targets match this selection.</p>}
      <div className="tabs">{page>1&&<Link className="btn" href={query(page-1)}>Previous</Link>}{page*30<list.total&&<Link className="btn" href={query(page+1)}>Next 30</Link>}</div>
    </main>); }
