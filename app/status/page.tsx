import { readDesk } from "@/lib/science";
import Link from "@/components/Link";
import { fmt, utc, entryLink, type Row } from "@/lib/survey-pages";
export const dynamic="force-dynamic";export const metadata={title:"Signal disposition"};
export default async function Status(){const [confirmed,signals]:[Row[],Row[]]=await Promise.all([readDesk("confirmations"),readDesk("signals")]);const matched=signals.filter(s=>s.catalog && s.phase!=="Published discovery"),pending=signals.filter(s=>!s.catalog);
 return (<main className="wrap prose" style={{maxWidth:960}}><h1>Signal disposition</h1>
 <p>A published discovery carries its external citation. Recovery of an already published planet appears separately. Reviewers can challenge a signal or record an inconclusive result.</p>
 <h2>Published discoveries ({confirmed.length})</h2>{confirmed.length?<ul>{confirmed.map(c=><li key={c.signal}><b><Link href={entryLink(c.target)}>{c.archive_name||c.target}</Link></b> · {utc(c.created).slice(0,10)}<br/><span style={{color:"var(--muted)"}}>{c.citation}</span> <a href={c.url}>{c.doi||"Publication"}</a></li>)}</ul>:<p className="callout">No discoveries have a published confirmation record here yet.</p>}
 <h2>Catalogue matches ({matched.length} in recent submissions)</h2><ul>{matched.map(s=><li key={s.id}><Link href={entryLink(s.target)}>{s.target}</Link> · {s.period} days · <a href={"/api/signal?signal="+encodeURIComponent(s.id)}>Evidence</a></li>)}</ul>
 <h2>Awaiting a catalogue match ({pending.length} in recent submissions)</h2><ul>{pending.map(s=><li key={s.id}><Link href={entryLink(s.target)}>{s.target}</Link> · {s.phase} · {s.period} days · <a href={"/api/signal?signal="+encodeURIComponent(s.id)}>Evidence</a></li>)}</ul>
 <p style={{color:"var(--faint)",fontSize:".85rem"}}><Link href="/feed">Track new evidence in the feed</Link>.</p></main>);}
