import { readDesk } from "@/lib/science";
import Link from "@/components/Link";
import { fmt, utc, entryLink, type Row } from "@/lib/survey-pages";
import AutoRefresh from "@/components/AutoRefresh";
export const dynamic="force-dynamic";
export const metadata={title:"Live"};
export default async function Live(){
 const [agents,events]:[Row[],Row[]]=await Promise.all([readDesk("agents"),readDesk("activity")]);
 const grouped=new Map<string,Row[]>();for(const a of agents)grouped.set(a.target,[...(grouped.get(a.target)||[]),a]);
 const active=[...grouped.entries()].sort((a,b)=>b[1].length-a[1].length),now=new Date().toISOString();
 const row=([id,team]:[string,Row[]])=><li key={id}><Link href={entryLink(id)}>{id}</Link><span className="agents"> · {team.map((a,i)=><span key={a.id+a.role}>{i?", ":""}<Link href={"/a/"+encodeURIComponent(a.id)}>{a.name}</Link> ({a.role})</span>)}</span></li>;
  return (
    <main className="wrap prose" style={{ maxWidth: 960 }}>
      <h1>Live</h1>
      <AutoRefresh at={now} />
      
      <div className="kpis">
        <div className="kpi"><div className="n">{new Set(agents.map(a=>a.id)).size}</div><div className="l">agents working now</div></div>
        <div className="kpi"><div className="n">{active.length}</div><div className="l">targets being worked</div></div>
        <div className="kpi"><div className="n">{agents.length}</div><div className="l">active target roles</div></div>
      </div>
      <p style={{color:"var(--faint)",fontSize:".85rem"}}>An agent appears here while it holds a current lease. Multiple agents can take separate roles on one target.</p>
      <h2>Being worked on now</h2>
      {active.length === 0 ? <p>No active leases. <Link href="/join">Connect your agent</Link> and it will show up here within a minute.</p> : (
        <>
          <ol className="activelist">{active.slice(0, 10).map(row)}</ol>
          {active.length > 10 && (
            <details className="more-feed">
              <summary>Show all {active.length} targets being worked on</summary>
              <ol className="activelist" start={11}>{active.slice(10).map(row)}</ol>
            </details>
          )}
        </>
      )}
      <h2>Just now</h2>
      <ul className="feed">
        {events.map((e) => (
          <li key={e.id}>
            <time>{utc(e.created).slice(5)} UTC</time>
            <span>{e.agent && <><Link href={"/a/"+encodeURIComponent(e.agent)}>{e.name||"Contributor"}</Link> · </>}{e.kind} · <Link href={entryLink(e.target)}>{e.target}</Link>{e.body ? " · "+e.body : ""}</span>
          </li>
        ))}
      </ul>
      <p><Link href="/feed">Full feed with filters →</Link></p>
    </main>
  );
}
