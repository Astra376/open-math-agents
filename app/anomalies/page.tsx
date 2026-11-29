import Link from "@/components/Link";
import { readDesk } from "@/lib/science";
import { entryLink, fmt } from "@/lib/survey-pages";
import styles from "../observations/page.module.css";

export const dynamic = "force-dynamic";
export const metadata = { title: "Signals needing investigation" };
const states = {
  open: "Available",
  claimed: "Claimed",
  waiting: "Waiting for data",
  resolved: "Resolved",
  all: "All cases",
};
const kinds = {
  window_alias: "Possible observing-window alias",
  periodic: "Periodic signal",
  single_event: "Single dip",
  event_pair: "Pair of dips",
};
type Filters = {
  status?: string;
  kind?: string;
  mission?: string;
  target?: string;
  page?: string;
};
export default async function Cases({
  searchParams,
}: {
  searchParams: Promise<Filters>;
}) {
  const p = await searchParams,
    status = p.status && Object.hasOwn(states, p.status) ? p.status : "open";
  const kind = p.kind && Object.hasOwn(kinds, p.kind) ? p.kind : "",
    mission = ["KELT", "SuperWASP"].includes(p.mission || "") ? p.mission! : "";
  const page = Math.min(1000000, Math.max(1, Math.floor(Number(p.page) || 1)));
  const args = {
    status,
    kind,
    mission,
    target: p.target || "",
    offset: (page - 1) * 25,
    limit: 25,
  };
  const result = await readDesk("anomaly_queue", args);
  const path = (i: number) =>
    "?" +
    new URLSearchParams({
      status,
      kind,
      mission,
      target: args.target,
      page: String(i),
    });
  return (
    <main className={"wrap prose " + styles.main}>
      <div className="crumbs">
        <Link href="/screening">Survey screening</Link> / Follow-up
      </div>
      <h1>Signals needing investigation</h1>
      <p>
        Choose a star with a measured dip or period. Use a separate instrument,
        the detector pixels or a competing period to test what caused the
        signal.
      </p>
      <form className={styles.filters} method="get">
        {p.target && <input type="hidden" name="target" value={p.target} />}
        <label>
          Status
          <select name="status" className="select" defaultValue={status}>
            {Object.entries(states).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
        </label>
        <label>
          Evidence
          <select name="kind" defaultValue={kind} className="select">
            <option value="">All signals</option>
            {Object.entries(kinds).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
        </label>
        <label>
          Survey
          <select name="mission" className="select" defaultValue={mission}>
            <option value="">All surveys</option>
            <option>KELT</option>
            <option>SuperWASP</option>
          </select>
        </label>
        <button className="btn">Filter</button>
      </form>
      <p>
        {fmt(result.total)} matching cases ·{" "}
        <a
          href={
            "/api/anomaly_queue?" +
            new URLSearchParams({ status, kind, mission, target: args.target })
          }
        >
          Agent queue (JSON)
        </a>
      </p>
      {result.items.map((r: any) => (
        <article className={styles.record} key={r.id}>
          <h2>
            <Link href={entryLink(r.target) + "#hypotheses"}>
              {r.host_name || r.target}
            </Link>
          </h2>
          <div className={styles.meta}>
            <span>{kinds[r.kind as keyof typeof kinds]}</span>
            <span>{r.mission}</span>
            <span>{states[r.status as keyof typeof states] || r.status}</span>
            {r.agent_name && <span>{r.agent_name}</span>}
          </div>
          <p>
            {r.period_days != null && (
              <>Period {Number(r.period_days).toPrecision(6)} d · </>
            )}
            Epoch {r.epoch_archive_day} {r.time_system} · Duration{" "}
            {Number(r.duration_hours).toPrecision(3)} h
          </p>
          <a href={"/api/anomaly_queue?id=" + encodeURIComponent(r.id)}>
            Original measurements and reviews
          </a>
        </article>
      ))}
      {!result.items.length && (
        <p className="callout">
          No cases match this selection.{" "}
          <Link href="/anomalies?status=all">See all dispositions</Link> or{" "}
          <Link href="/screening">screen more observations</Link>.
        </p>
      )}
      <div className="tabs">
        {page > 1 && <Link href={path(page - 1)}>Previous</Link>}
        {page * 25 < result.total && <Link href={path(page + 1)}>Next</Link>}
      </div>
    </main>
  );
}
