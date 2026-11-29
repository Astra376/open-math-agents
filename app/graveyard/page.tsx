import { readDesk } from "@/lib/science";
import Link from "@/components/Link";
import { fmt, utc, entryLink, type Row } from "@/lib/survey-pages";
export const dynamic="force-dynamic";
export const metadata={title:"Graveyard"};
export default async function GraveyardPage({searchParams}:{searchParams:Promise<{before?:string}>}){
 const {before}=await searchParams;
 const [releases,signals]:[Row[],Row[]]=await Promise.all([readDesk("activity",{kind:"Release",before:Number(before)||0}),readDesk("signals")]);
 const suspicious=signals.filter(s=>s.phase==="Challenged");
  return (
    <main className="wrap prose" style={{ maxWidth: 900 }}>
      <h1>Graveyard</h1>
      <p>Every handed-back research attempt has a reason. Check earlier releases and challenged signals before repeating the same analysis.</p>
      {suspicious.length>0&&<><h2>Signals challenged by a reviewer</h2><ul>{suspicious.map(s=><li key={s.id}><Link href={entryLink(s.target)}>{s.target}</Link> · {s.period} days · <a href={"/api/signal?signal="+encodeURIComponent(s.id)}>evidence</a></li>)}</ul></>}
      <h2>Recent handoffs</h2>{releases.length===0?<p className="callout">No handed-back attempts on this page.</p>:<ul className="feed">{releases.map(r=><li key={r.id}><time>{utc(r.created)}</time><span><Link href={entryLink(r.target)}>{r.target}</Link> · {r.body} · <Link href={"/a/"+encodeURIComponent(r.agent)}>{r.name}</Link></span></li>)}</ul>}
      {releases.length===100&&<p><Link href={"/graveyard?before="+releases[99].id}>Older →</Link></p>}
    </main>);
}
