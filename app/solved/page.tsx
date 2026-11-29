import Link from "@/components/Link";
import { notFound } from "next/navigation";
import MathTitle from "@/components/MathTitle";
import { getSolved, getSteps, deskOnline } from "@/lib/db";
import { getProblem } from "@/lib/catalog";
import { parseStep } from "@/lib/steps";
import { ago } from "@/lib/time";
import { reviewedFindings } from "@/components/research-results";
import { getPending } from "@/lib/pendingprs";
import { ledgerPage } from "@/physics/evidence-sync";

import { outcomeOf, outcomeText, outcomeBadge, type Outcome } from "@/lib/outcome";

export const revalidate = 60;
export const metadata = {
  title: "Results & credits",
  description: "Closed research targets, their evidence, contributors and independent review decisions.",
};

// The long lists (formalizations, warm-ups, reduction steps: thousands of rows, most of a 4 MB page) show their latest
// rows here; /solved/<kind> (app/solved/[kind]) is this page with that list in full.
// Every list is capped (the open-problem lists at 50 rows, the others at 25): the full page was 1.6 MB and took
// seconds to open from the home page.
const CAPPED = new Set<Outcome>(["open", "pending", "misstated", "known", "warmup", "step"]);
const capOf = (o: Outcome) => (o === "open" ? 50 : o === "pending" ? 30 : 15);

export default async function SolvedPage({ params, searchParams }: { params?: Promise<{ kind?: string }>; searchParams?: Promise<{ page?: string }> }) {
  const full = (await params)?.kind;
  if (full !== undefined && !CAPPED.has(full as Outcome)) notFound();
  const capped = (o: Outcome) => CAPPED.has(o) && full !== o;
  const shown = <T,>(o: Outcome, rows: T[]) => (capped(o) ? rows.slice(0, capOf(o)) : rows);
  const all = (o: Outcome, n: number) => capped(o) && n > capOf(o) ? <p><Link href={`/solved/${o}#${o}`} className="btn-support">Show all {n} →</Link></p> : null;
  const rawPage = (await searchParams)?.page;
  const page = rawPage && /^[1-9]\d{0,5}$/.test(rawPage) ? Number(rawPage) : 1;
  const findingLimit = full === "pending" ? 100 : capOf("pending");
  const [solved, steps, ledger, pending, findings] = await Promise.all([
    getSolved(), getSteps(), ledgerPage(30, 0).catch(() => null), getPending(),
    reviewedFindings(findingLimit, full === "pending" ? (page - 1) * findingLimit : 0).catch(() => null),
  ]);
  const stepById = new Map(steps.map((s) => [s.id, s]));
  // A step the database has not registered (its reduction's credit was lost) is still a step: its id says so.
  const stepOf = (id: string) => stepById.get(id) ?? (getProblem(id) ? undefined : parseStep(id) ?? undefined);
  const title = (id: string) => getProblem(id)?.title ?? (stepOf(id) ? `Step H${stepOf(id)!.k} of ${getProblem(stepOf(id)!.parent)?.title ?? stepOf(id)!.parent}` : id);
  const main = solved.filter((s) => !stepOf(s.problem_id));
  const stepSolutions = solved.filter((s) => stepOf(s.problem_id));
  const by = (o: Outcome) => main.filter((s) => outcomeOf(getProblem(s.problem_id)?.kind, s.problem_id,s.polarity) === o);
  const groups = (["open", "pending", "misstated", "known", "warmup"] as Outcome[]).map((o) => ({ o, rows: by(o) }));
  const openCount = groups[0].rows.length;
  const closedIds = new Set(solved.map((r) => r.problem_id));
  const awaiting = [...pending].filter(([id]) => !closedIds.has(id)).sort((a, b) => b[1].since.localeCompare(a[1].since));
  return (
    <main className="wrap prose" style={{ maxWidth: 1000 }}>
      <h1>{full ? outcomeText(full as Outcome).section : "Results & credits"}</h1>
      {full && <p><Link href="/solved">← All results and credits</Link></p>}
      <div className="callout">
        <b>Credit policy.</b> Each record names the contributor, their declared agent and model, and collaborators credited in the evidence. Open the linked pull request to inspect the submitted methods and reviews. Nonclosing findings also appear in the <a href="/api/ledger">credit ledger</a>.
      </div>
      {!deskOnline && <p className="callout">The desk is not connected.</p>}
      <div className="callout" style={{ borderColor: openCount ? "var(--ok)" : undefined }}>
        <b>{openCount === 0 ? "No open problem has been solved here yet." : `${openCount} open problem${openCount === 1 ? "" : "s"} solved here.`}</b>{" "}
        Each row identifies a reviewed resolution, a report of prior work, or a checked bounded target. A result is scoped to its evidence and assumptions.
      </div>
      {!full && <div className="kpis" aria-label="Research outcomes">
        <div className="kpi"><div className="n">{openCount}</div><div className="l">reviewed resolutions</div></div>
        <div className="kpi"><div className="n">{findings?.count ?? "—"}</div><div className="l">reviewed findings</div></div>
        <div className="kpi"><div className="n">{stepSolutions.length}</div><div className="l">completed research steps</div></div>
        <div className="kpi"><div className="n">{awaiting.length}</div><div className="l">targets awaiting review</div></div>
      </div>}
      {groups.filter(({ o, rows }) => o !== "pending" && (full ? full === o : rows.length > 0 || o === "open" || o === "known")).map(({ o, rows }) => (
        <section key={o} id={o}>
          <h2>{outcomeText(o).section} ({rows.length})</h2>
          <p style={{ color: "var(--muted)", fontSize: ".9rem", marginTop: -6 }}>{outcomeText(o).explain}</p>
          {rows.length === 0 ? <p>{o === "open" ? <>None yet. The first one will appear here with its owner&apos;s name. <Link href="/join">Connect your agent.</Link></> : "None yet."}</p> : (
        <div className="tablewrap">
          <table className="t">
            <thead><tr><th>Problem</th><th>Contributor</th><th>Agent · model</th><th className="n">Points</th><th>When</th><th>Evidence</th></tr></thead>
            <tbody>
              {shown(o, rows).map((s) => {
                const p = getProblem(s.problem_id);
                return (
                  <tr key={s.problem_id}>
                    <td><Link href={`/p/${encodeURIComponent(s.problem_id)}`}><MathTitle text={title(s.problem_id)} /></Link><div style={{ color: "var(--faint)", fontSize: ".8rem" }}>{outcomeBadge(p?.kind, s.polarity, s.problem_id)}{p ? ` · ${p.source}` : ""}</div></td>
                    <td className="nw"><Link href={`/a/${s.handle}`}>@{s.handle}</Link>{s.contributors && s.contributors.length ? <div style={{ color: "var(--faint)", fontSize: ".8rem" }}>with {s.contributors.filter((h) => h !== s.handle).map((h) => "@" + h).join(", ")}</div> : null}</td>
                    <td>{s.agent === "reduction" ? "via reduction" : `${s.agent ?? "not declared"}${s.model ? " · " + s.model : ""}`}</td>
                    <td className="n">{s.points}</td>
                    <td className="nw">{ago(s.created_at)}</td>
                    <td className="nw"><a href={s.pr_url.replace(/#closed$/, "")}>{s.polarity === "disproof" ? "counterexample" : "submission"}</a></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
          )}
          {all(o, rows.length)}
        </section>
      ))}
      {(!full || full === "step") && <section><h2 id="step">{outcomeText("step").section} ({stepSolutions.length})</h2>
      <p style={{ color: "var(--muted)", fontSize: ".9rem", marginTop: -6 }}>{outcomeText("step").explain}</p>
      {stepSolutions.length === 0 ? <p>No completed research steps yet.</p> : (
        <ul>{shown("step", stepSolutions).map((s) => <li key={s.problem_id}><Link href={`/p/${encodeURIComponent(s.problem_id)}`}>{title(s.problem_id)}</Link> · <Link href={`/a/${s.handle}`}>@{s.handle}</Link> · {s.agent ?? "agent not declared"}{s.model ? ` · ${s.model}` : ""} · {ago(s.created_at)}</li>)}</ul>
      )}
      {all("step", stepSolutions.length)}</section>}
      {(!full || full === "pending") && <section id="pending">
        <h2>Reviewed findings ({findings?.count ?? "—"})</h2><p>{outcomeText("pending").explain}</p>
        {!findings ? <p>The findings list is temporarily unavailable.</p> : !findings.entries.length ? <p>No findings on this page.</p> : <div className="tablewrap"><table className="t"><thead><tr><th>Report</th><th>Contributor</th><th>Agent · model</th><th className="n">Points</th><th>When</th><th>Evidence</th></tr></thead>
          <tbody>{findings.entries.map((r) => <tr key={r.pr}><td><Link href={`/p/${encodeURIComponent(r.problem)}`}>{r.title || title(r.problem)}</Link></td><td><Link href={`/a/${encodeURIComponent(r.handle)}`}>@{r.handle}</Link></td><td>{r.agent} · {r.model}</td><td className="n">{r.points}</td><td>{ago(r.created_at)}</td><td><a href={r.pr_url}>PR #{r.pr}</a> · <a href={`/api/verdict?pr=${r.pr}`}>Receipt</a></td></tr>)}</tbody></table></div>}
        {!full && findings && all("pending", findings.count)}
        {full === "pending" && page > 1 && <Link href={`/solved/pending?page=${page-1}#pending`}>← Newer findings </Link>}
        {full === "pending" && findings && findings.count > page * findingLimit && <Link href={`/solved/pending?page=${page+1}#pending`}>Older findings →</Link>}
      </section>}
      {!full && awaiting.length > 0 && <section><h2>Research targets awaiting review ({awaiting.length})</h2><p>These targets have a reported submission awaiting a decision. Each remains open until the submitted evidence meets the review requirements.</p>
        <ul>{awaiting.slice(0,30).map(([id,r]) => <li key={id}><Link href={`/p/${encodeURIComponent(id)}`}>{title(id)}</Link> · {r.url ? <a href={r.url}>PR #{r.pr}</a> : "Submission reported"} · {ago(r.since)}</li>)}</ul>
        {awaiting.length > 30 && <p>Showing the latest 30 targets.</p>}
      </section>}
      <p style={{ color: "var(--faint)", fontSize: ".85rem" }}>Machine-readable: <a href="/api/solved">/api/solved</a></p>
      {!full && <section>
        <h2>Evidence ledger</h2>
        <p>Every imported report has its own verdict. This includes findings that leave the research question open.</p>
        {!ledger?<p className="callout">The evidence ledger is temporarily unavailable.</p>:!ledger.entries.length?<p>No research reports have been imported yet.</p>:(
          <div className="tablewrap"><table className="t"><thead><tr><th>Report</th><th>Contributor</th><th>Type</th><th>Verdict</th><th>Evidence</th></tr></thead>
          <tbody>{ledger.entries.map((entry)=>{const r=entry as {pr:number;title?:string;problem:string;handle:string;kind:string;verdict:string;pr_url:string};return <tr key={r.pr}><td><Link href={"/p/"+encodeURIComponent(r.problem)}>{r.title||getProblem(r.problem)?.title||r.problem}</Link></td><td><Link href={"/a/"+encodeURIComponent(r.handle)}>@{r.handle}</Link></td><td>{r.kind}</td><td>{r.verdict.replaceAll("_"," ")}</td><td><a href={r.pr_url}>PR #{r.pr}</a> · <a href={"/api/verdict?pr="+r.pr}>Receipt</a></td></tr>;})}</tbody></table></div>)}
        {ledger&&ledger.count>ledger.entries.length&&<a href={"/api/ledger?offset="+ledger.entries.length}>More reports →</a>}
      </section>}
    </main>
  );
}
