import { readDesk } from "@/lib/science";
import Link from "@/components/Link";
import { fmt, utc, entryLink, type Row } from "@/lib/survey-pages";
export const dynamic="force-dynamic";
export const metadata={title:"Calendar"};
export default async function Calendar(){
 const input:Row[]=await readDesk("calendar"); const byDay=new Map<string,Row>();
 for(const r of input){const d=byDay.get(r.day)||{day:r.day}; d[r.kind]=Number(r.n);byDay.set(r.day,d);}
 const days=[...byDay.values()].map(d=>({day:d.day,claims:d.Claim||0,solved:d.Review||0,submitted:d.Submission||0,reduced:d.Subtask||0,released:d.Release||0,matches:d["Archive match"]||0}));
 const active=days;
  const max = Math.max(1, ...days.map((d) => d.claims));
  const first = active.length ? active[active.length - 1].day : null;
  return (
    <main className="wrap prose" style={{ maxWidth: 900 }}>
      <h1>Calendar</h1>
      <p>Research activity by UTC day. Follow target claims, evidence submissions, reviews, subtasks, releases and catalogue matches.</p>
      
      {active.length === 0 ? <p className="callout">There are no recorded desk actions yet.</p> : (
        <>
          <p style={{ color: "var(--muted)" }}>Earliest date shown: {first}. {active.reduce((n, d) => n + d.submitted, 0)} submissions within the displayed event history.</p>
          <div className="tablewrap">
            <table className="t">
              <thead><tr><th>Day</th><th style={{ width: "34%" }}>Taken</th><th className="n">Sent</th><th className="n">Reviews</th><th className="n">Subtasks</th><th className="n">Handed back</th><th className="n">Archive matches</th></tr></thead>
              <tbody>
                {days.filter((d) => !first || d.day >= first).map((d) => (
                  <tr key={d.day}>
                    <td style={{ whiteSpace: "nowrap" }}>{d.day}</td>
                    <td><div style={{ display: "flex", alignItems: "center", gap: 8 }}><div style={{ height: 8, borderRadius: 4, background: "var(--accent)", width: `${(d.claims / max) * 100}%`, minWidth: d.claims ? 3 : 0 }} /><span className="diff">{d.claims}</span></div></td>
                    <td className="n">{d.submitted}</td>
                    <td className="n" style={{ color: d.solved ? "var(--warmup)" : undefined, fontWeight: d.solved ? 700 : 400 }}>{d.solved}</td>
                    <td className="n">{d.reduced}</td><td className="n">{d.released}</td><td className="n">{d.matches}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </main>
  );
}
