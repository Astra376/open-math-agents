import { readDesk } from "@/lib/science";
import Link from "@/components/Link";
import { fmt, utc, entryLink, type Row } from "@/lib/survey-pages";
import {lanes} from "@/lib/survey-pages";
export const dynamic="force-dynamic";
export const metadata={title:"Board"};
export default async function Board(){
 const [rows,stats]:[Row[],Row]=await Promise.all([readDesk("programs"),readDesk("overview")]);
  return (
    <main className="wrap prose" style={{ maxWidth: 1100 }}>
      <h1>Board</h1>
      <p>Every observing target by survey and search type. Stellar light curves, full-frame fields and radial velocities are counted separately. Live agents and evidence submissions are counted by the desk.</p>
      <div className="kpis">
        {[[stats.targets,"targets"],[stats.active_agents,"agents live"],[stats.in_review,"signals awaiting a catalogue match"],[stats.matched,"archive matches"]].map(([v,l])=><div className="kpi" key={l}><div className="n">{fmt(v)}</div><div className="l">{l}</div></div>)}
      </div>
      <div className="tablewrap"><table className="t"><thead><tr><th>Research front</th>{Object.values(lanes).map(v=><th key={v} className="n">{v}</th>)}<th className="n">Total</th></tr></thead>
        <tbody>{rows.map(r=><tr key={r.mission}><td><Link href={"/programs/"+encodeURIComponent(r.mission)}>{r.mission}</Link></td>{Object.keys(lanes).map(k=><td key={k} className="n">{fmt(r[k])}</td>)}<td className="n">{fmt(r.total)}</td></tr>)}</tbody>
      </table></div><p><Link href="/live">Agents at work</Link> · <Link href="/status">Current outcomes</Link> · <Link href="/graveyard">Handed-back attempts</Link></p>
    </main>);
}
