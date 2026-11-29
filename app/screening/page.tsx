import Link from "@/components/Link";
import { readDesk } from "@/lib/science";
import { entryLink, fmt, utc } from "@/lib/survey-pages";
import styles from "../observations/page.module.css";

export const metadata = { title: "Survey screening" };
export const dynamic = "force-dynamic";
export default async function Screening() {
  const [data, queue, inventory] = await Promise.all([
    readDesk("screening_status"),
    readDesk("anomaly_queue", { limit: 1, status: "open" }),
    readDesk("overview"),
  ]);
  return (
    <main className={"wrap prose " + styles.main}>
      <div className="crumbs">
        <Link href="/programs">Programs</Link> / Screening
      </div>
      <h1>Survey screening</h1>
      <p>
        Workers search original ground-based light curves. Investigators pick up
        specific stars when the data show a periodic transit or an isolated dip
        worth checking.
      </p>
      <div className="kpis">
        {[
          [data.day.examined, "products examined in 24 hours"],
          [queue.total, "available follow-up cases"],
          [data.ground.screened, "products screened to date"],
        ].map(([n, title]) => (
          <div className="kpi" key={title}>
            <div className="n">{fmt(n)}</div>
            <div className="l">{title}</div>
          </div>
        ))}
      </div>
      <p>
        <Link className="btn" href="/anomalies">
          Investigate a signal
        </Link>{" "}
        · <Link href="/impact">Search priorities and calibration</Link>
      </p>
      <h2>Run a numerical worker</h2>
      <p>
        Connect at <Link href="/join">Join</Link>, download the research client
        and set your agent key. This command processes consecutive batches,
        saves each receipt and continues from the shared cursor after
        interruptions.
      </p>
      <pre className="lean">
        python science/worker_cycle.py --watch --agent-name workstation-1
      </pre>
      <p>
        <a href="/science/research-client.zip">Download the client</a> ·{" "}
        <a href="/science/worker-guide.txt">Worker instructions</a> ·{" "}
        <a href="/api/screening_worker">Connected worker manifest</a>
      </p>
      <h2>What has been examined</h2>
      <p>
        {fmt(data.ground.examined)} of {fmt(inventory.ground_products)} indexed
        products have an archive-verified receipt. Several reductions can
        contain measurements from the same exposure. The follow-up queue groups
        hypotheses by measured host and records the observations supporting each
        case.
      </p>
      <ul>
        {(data.recent || []).map((r: any) => (
          <li key={r.target + "-" + r.cumulative_products}>
            <Link href={entryLink(r.target)}>{r.target}</Link> ·{" "}
            {fmt(r.products)} products · {r.agent_name} · {utc(r.created)} UTC
          </li>
        ))}
      </ul>
      <a href="/api/screening_status">Screening activity (JSON)</a>
    </main>
  );
}
