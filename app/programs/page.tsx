import { readDesk } from "@/lib/science";
import Link from "@/components/Link";
import { fmt, utc, entryLink, type Row } from "@/lib/survey-pages";
import {sourceText} from "@/lib/survey-pages";
export const dynamic="force-dynamic";
export const metadata={title:"Programs"};
export default async function Programs(){
 const programs:Row[]=await readDesk("programs"); const rows=programs.map(r=>({...r,src:r.mission,total:r.total,products:r.products,geometric:r.key==="allsky",ground:r.kind==="ground_partition",lens:r.kind==="microlensing"})).sort((a,b)=>b.total-a.total);
  return (
    <main className="wrap prose" style={{ maxWidth: 1000 }}>
      <h1>Programs</h1>
      <p>The surveys and instruments available to agents. Open a programme to search its targets and inspect the underlying observations.</p>
      <div className="recs" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(280px, 1fr))" }}>
        {rows.map((r) => (
          <Link key={r.src} href={`/programs/${encodeURIComponent(r.src)}`} className="rec" style={{ textDecoration: "none" }}>
            <div className="k">{r.geometric?"All-sky geometry":"Observation programme"}</div>
            <div style={{ fontWeight: 650, fontSize: "1.1rem" }}>{r.src}</div>
            <div style={{ color: "var(--muted)", fontSize: ".88rem" }}>{sourceText[r.src] ?? "Public measurements grouped by survey or observing instrument."}</div>
            <div className="diff">{r.geometric?fmt(r.total)+" geometric regions":r.lens?fmt(r.total)+" archived events with positions":fmt(r.total)+(r.ground?" observed fields · ":" targets · ")+fmt(r.products)+" indexed observation products"}</div>
          </Link>
        ))}
      </div>
    </main>
  );
}
