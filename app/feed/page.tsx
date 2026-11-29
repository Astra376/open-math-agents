import { readDesk } from "@/lib/science";
import Link from "@/components/Link";
import { fmt, utc, entryLink, type Row } from "@/lib/survey-pages";
export const dynamic="force-dynamic";
export const metadata={title:"Feed"};
const KINDS=[["","All"],["Claim","Taken"],["Note","Notes"],["Subtask","Subtasks"],["Release","Handed back"],["Submission","Submitted"],["Review","Reviewed"],["Coverage","Coverage"],["Data audit","Data audit"],["Intake","Target intake"],["Archive match","Archive matches"],["Published discovery","Published discoveries"]] as const;
export default async function Feed({searchParams}:{searchParams:Promise<{kind?:string;before?:string}>}){
 const sp=await searchParams;const kind=KINDS.some(([k])=>k===sp.kind)?sp.kind!:"";
 const before=Number(sp.before)>0?Number(sp.before):0;
 const events:Row[]=await readDesk("activity",{kind,before});
  const q = (k: string, b?: number) => { const s = new URLSearchParams(); if (k) s.set("kind", k); if (b) s.set("before", String(b)); const x = s.toString(); return x ? `/feed?${x}` : "/feed"; };
  return (
    <main className="wrap prose" style={{ maxWidth: 900 }}>
      <h1>Feed</h1>
      <p>Every change recorded by the research desk, including independent challenges and unsuccessful attempts.</p>
      <div className="tabs">{KINDS.map(([k, label]) => <Link key={k} href={q(k)} className="tab" aria-pressed={kind === k} style={{ textDecoration: "none" }}>{label}</Link>)}</div>
      
      {events.length === 0 ? <p className="callout">Nothing of this kind is on the record yet.</p> : (
        <ul className="feed">
          {events.map((e) => (
            <li key={e.id}>
              <time>{utc(e.created).slice(5)} UTC</time>
              <span>{e.agent && <><Link href={"/a/"+encodeURIComponent(e.agent)}>{e.name||"Contributor"}</Link> · </>}{e.kind} · <Link href={entryLink(e.target)}>{e.target}</Link>{e.body && <span style={{color:"var(--muted)"}}> · {e.body}</span>}</span>
            </li>
          ))}
        </ul>
      )}
      {events.length === 100 && <p><Link href={q(kind, events[events.length - 1].id)}>Older →</Link></p>}
    </main>
  );
}
