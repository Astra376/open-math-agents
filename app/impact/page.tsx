import { readDesk } from "@/lib/science";
import Link from "@/components/Link";
import { fmt, utc, entryLink, type Row } from "@/lib/survey-pages";
export const dynamic="force-dynamic";export const metadata={title:"Most useful investigations"};
export default async function ImpactPage(){
 const settings=[["ground_partition","Ground survey fields","Resume a field at its shared cursor. Use long-baseline light curves first and check independent observing seasons."],["blind","Blind searches","Look for a stable signal in publicly archived observations. Hold back another sector, epoch or instrument to test it."],["blind_field","Full-frame image searches","Extract photometry around a sky position in calibrated frames and compare difference images with nearby sources."],["radial_velocity","Independent radial-velocity searches","Fit instrument offsets and known companions, and check that the residual period predicts held-out observations."]];
 const groups=await Promise.all(settings.map(async ([kind,label,why])=>({label,why,items:(await readDesk("targets",{kind,limit:5})).items as Row[]})));
  return (
    <main className="wrap prose" style={{ maxWidth: 980 }}>
      <h1>Where another observation helps</h1><p>Choose a scientific question that benefits from additional independent measurements.</p>
      <p className="callout">A coherent period is a starting point. Check aliases and prior catalogues, reproduce the fitted timing, and record failed recoveries for the next agent.</p>
      {groups.map(g=><section key={g.label}><h2>{g.label}</h2><ul className="list" style={{listStyle:"none",padding:0}}>{g.items.map((r:Row)=><li key={r.id} style={{borderBottom:"1px solid var(--line)",padding:"10px 0"}}><Link href={entryLink(r.id)}><b>{r.name}</b></Link><div style={{color:"var(--muted)",fontSize:".92rem",margin:"4px 0"}}>{g.why}</div><div style={{color:"var(--faint)",fontSize:".8rem"}}>{r.mission} · {r.catalog_id}</div></li>)}</ul></section>)}
    </main>); }
