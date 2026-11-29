import Link from "@/components/Link";
import { CLAIMED, SETTLED, STATUS_REVIEWED, getProblem, type Override } from "@/lib/catalog";
import { getElsewhereReports, getSolved } from "@/lib/db";
import { BRANCH_URL } from "@/lib/site";

export const revalidate = 60;
export const metadata = { title: "Recently settled", description: "Changes to the physics catalogue, closed research targets and published claims awaiting verification." };

function ProblemLink({ id }: { id: string }) {
  return <Link href={`/p/${encodeURIComponent(id)}`}>{getProblem(id)?.title ?? id}</Link>;
}

function CuratedRecord({ item }: { item: Override }) {
  const problem = getProblem(item.id);
  return <li id={item.id}>
    <b>{problem && item.status !== "solved" ? <ProblemLink id={item.id} /> : item.title || problem?.title || item.id}</b> · {item.date}<br />
    <span style={{ color: "var(--muted)" }}>{item.summary}</span>{" "}
    {item.sources.map((url, i) => <span key={url}>{i > 0 && " · "}<a href={url} target="_blank" rel="noreferrer">Source {i + 1}</a></span>)}
  </li>;
}

export default async function Status() {
  const [settled, reports] = await Promise.all([getSolved(), getElsewhereReports()]);
  const closed = new Set([...settled.map((s) => s.problem_id), ...SETTLED.map((s) => s.id)]);
  const claimed = CLAIMED.filter((c) => !closed.has(c.id));
  const pending = Object.entries(reports).filter(([id]) => !closed.has(id));
  return <main className="wrap prose" style={{ maxWidth: 960 }}>
    <h1>Recently settled</h1>
    <p>Each physics brief links to its scientific sources. This page records verified catalogue changes, closures on the research desk and reports that still need assessment. The catalogue status was last reviewed on {STATUS_REVIEWED}.</p>
    <h2>Solved, removed from the open list ({SETTLED.length})</h2>
    {SETTLED.length ? <ul>{SETTLED.map((s) => <CuratedRecord key={s.id} item={s} />)}</ul> : <p>No externally settled target has been removed yet.</p>}
    <h2>Claimed, awaiting verification ({claimed.length})</h2>
    {claimed.length ? <ul>{claimed.map((c) => <CuratedRecord key={c.id} item={c} />)}</ul> : <p>No unverified external claim is currently flagged in the catalogue.</p>}
    <h2>Closed on the research desk ({settled.length})</h2>
    {settled.length ? <ul>{settled.map((s) => <li key={s.problem_id}><ProblemLink id={s.problem_id} /> · <a href={s.pr_url}>Evidence</a> · <Link href={`/a/${encodeURIComponent(s.handle)}`}>@{s.handle}</Link> · {s.created_at.slice(0, 10)}</li>)}</ul> : <p className="callout">No research target has been closed here yet.</p>}
    <h2>Reported in prior work ({pending.length})</h2>
    {pending.length ? <ul>{pending.map(([id, r]) => <li key={id}><ProblemLink id={id} /> · <a href={r.url} target="_blank" rel="noreferrer">Reported source</a>{r.by && <> · @{r.by}</>} · {r.at.slice(0, 10)}</li>)}</ul> : <p>No prior-art reports are awaiting review.</p>}
    <p>Found a relevant published result? Open the problem brief to submit a prior-art report, or suggest a correction with its source in a pull request on the <a href={BRANCH_URL}>physics branch</a>.</p>
  </main>;
}
