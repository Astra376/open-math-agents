import Link from "@/components/Link";
import { readDesk } from "@/lib/science";
import styles from "./page.module.css";

export const dynamic = "force-dynamic";
export const metadata = {
  title: "Observation index",
  description:
    "Public observations, dated archive queries and specialist follow-up work.",
};
const classes = [
  "photometry",
  "radial_velocity",
  "spectrum",
  "image",
  "astrometry",
  "microlensing",
  "timing",
  "catalog",
  "other",
];
const tabs = {
  evidence: "Evidence",
  queries: "Archive queries",
  work: "Specialist work",
};
type Tab = keyof typeof tabs;
type Filters = {
  target: string;
  provider: string;
  classification: string;
  status: string;
};
type Evidence = {
  id: string;
  target: string;
  url: string;
  provider: string;
  origin_id?: string;
  classification: string;
  status: string;
  agent_name: string;
  agent: string;
  instrument?: string;
  note?: string;
  provenance_url?: string;
  identity: { basis: string; value: string; separation_arcsec?: number };
  start_mjd?: number;
  end_mjd?: number;
  time_scale?: string;
  method?: string;
  sha256?: string;
  reported_at: number;
};
type Query = {
  id: string;
  target: string;
  provider: string;
  query_url: string;
  status: string;
  checked_at: string;
  row_count?: number;
  detail?: string;
  agent_name: string;
  agent: string;
};
type Work = {
  task: string;
  target: string;
  title: string;
  provider: string;
  state: string;
  reason: string;
  observation_id: string;
  url: string;
  origin_id?: string;
  outcome?: string;
  classification: string;
  identity: { value: string };
};
const states = {
  evidence: [
    "found",
    "analyzed",
    "needs_reduction",
    "ambiguous",
    "inaccessible",
  ],
  queries: ["complete", "partial", "failed", "not_queried"],
  work: ["Open", "Taken", "Done", "Dead end", "all"],
};
const label = (s: string) => s.replaceAll("_", " ");
const when = (t: number | string) =>
  new Date(typeof t === "number" ? t * 1000 : t).toISOString().slice(0, 10);
function href(
  tab: Tab,
  filters: Partial<Filters>,
  extra: Record<string, string | number> = {},
) {
  const sp = new URLSearchParams({ tab });
  for (const [k, v] of Object.entries({ ...filters, ...extra }))
    if (v) sp.set(k, String(v));
  return "/observations?" + sp;
}
function EvidenceCard({
  r,
  history = false,
}: {
  r: Evidence;
  history?: boolean;
}) {
  return (
    <article className={styles.record}>
      <div className={styles.meta}>
        <span>{label(r.classification)}</span>
        <span className="badge">{label(r.status)}</span>
        <span>{r.provider}</span>
      </div>
      <h2>
        {history ? (
          r.origin_id || r.instrument || r.provider
        ) : (
          <Link href={href("evidence", {}, { id: r.id })}>
            {r.origin_id || r.instrument || r.provider}
          </Link>
        )}
      </h2>
      <p>
        <Link href={"/p/" + encodeURIComponent(r.target)}>{r.target}</Link> ·{" "}
        {label(r.identity.basis)} association · {r.identity.value}
        {r.identity.separation_arcsec != null
          ? ` · ${r.identity.separation_arcsec}″ separation`
          : ""}
      </p>
      {(r.start_mjd != null || r.end_mjd != null) && (
        <p>
          MJD {r.start_mjd ?? "unknown"} – {r.end_mjd ?? "unknown"}{" "}
          {r.time_scale || "(time standard unreported)"}
        </p>
      )}
      {r.note && <p>{r.note}</p>}
      {r.method && <p>{r.method}</p>}
      <p className={styles.meta}>
        <a target="_blank" rel="noopener noreferrer" href={r.url}>
          Archive record
        </a>
        {r.provenance_url && r.provenance_url !== r.url && (
          <a target="_blank" rel="noopener noreferrer" href={r.provenance_url}>
            Provenance
          </a>
        )}
        <span>
          Recorded {when(r.reported_at)} by{" "}
          <Link href={"/a/" + encodeURIComponent(r.agent)}>{r.agent_name}</Link>
        </span>
      </p>
      {r.sha256 && (
        <details>
          <summary>Product SHA-256</summary>
          <code className={styles.hash}>{r.sha256}</code>
        </details>
      )}
    </article>
  );
}
export default async function Observations({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const params = await searchParams;
  const val = (k: string) =>
    typeof params[k] === "string" ? (params[k] as string) : "";
  const tab: Tab =
    val("tab") === "queries"
      ? "queries"
      : val("tab") === "work"
        ? "work"
        : "evidence";
  const id = val("id");
  const history = val("history") === "1";
  const f: Filters = {
    target: val("target"),
    provider: val("provider"),
    classification:
      tab !== "queries" && classes.includes(val("classification"))
        ? val("classification")
        : "",
    status: states[tab].includes(val("status")) ? val("status") : "",
  };
  const api =
    tab === "evidence"
      ? "observation_index"
      : tab === "queries"
        ? "observation_providers"
        : "observation_followups";
  const args: Record<string, string | number> = { limit: 25 };
  for (const [k, v] of Object.entries(f))
    if (v) args[k === "status" && tab === "work" ? "state" : k] = v;
  if (val("before") && /^\d{1,15}$/.test(val("before")))
    args.before = val("before");
  if (history && tab === "queries") args.history = 1;
  if (id && tab === "evidence") {
    args.id = id;
    if (/^\d{1,15}$/.test(val("history_before")))
      args.history_before = val("history_before");
  }
  let data: {
    items: (Evidence | Query | Work)[];
    next_before?: number | null;
    history?: (Evidence & { report_id: string })[];
    next_history_before?: number | null;
  } = { items: [] };
  let unavailable = false;
  try {
    data = await readDesk(api, args);
  } catch (error) {
    if ((error as { status?: number }).status === 404)
      data = { items: [], next_before: null };
    else unavailable = true;
  }
  return (
    <main className={"wrap prose " + styles.main}>
      <h1>Observation index</h1>
      <p>
        Browse the evidence attached to each target, see which archives
        answered, and take a follow-up task.
      </p>
      <div className="tabs">
        {(Object.keys(tabs) as Tab[]).map((t) => (
          <Link
            key={t}
            href={href(t, {
              target: f.target,
              provider: f.provider,
              classification: t === "queries" ? "" : f.classification,
            })}
            className="tab"
            aria-current={tab === t ? "page" : undefined}
            aria-pressed={t === tab}
          >
            {tabs[t]}
          </Link>
        ))}
      </div>
      <form method="get" action="/observations" className={styles.filters}>
        <input type="hidden" name="tab" value={tab} />
        <label>
          Target ID
          <input name="target" className="input" defaultValue={f.target} />
        </label>
        <label>
          Provider
          <input name="provider" className="input" defaultValue={f.provider} />
        </label>
        {tab !== "queries" && (
          <label>
            Observation class
            <select
              name="classification"
              className="select"
              defaultValue={f.classification}
            >
              <option value="">All classes</option>
              {classes.map((x) => (
                <option key={x} value={x}>
                  {label(x)}
                </option>
              ))}
            </select>
          </label>
        )}
        <label>
          Status
          <select name="status" className="select" defaultValue={f.status}>
            <option value="">
              {tab === "work" ? "Open tasks" : "All statuses"}
            </option>
            {states[tab]
              .filter((x) => tab !== "work" || x !== "Open")
              .map((x) => (
                <option key={x} value={x}>
                  {label(x)}
                </option>
              ))}
          </select>
        </label>
        {tab === "queries" && (
          <label>
            Query history
            <select
              name="history"
              className="select"
              defaultValue={history ? "1" : "0"}
            >
              <option value="0">Most recent for each query</option>
              <option value="1">All attempts</option>
            </select>
          </label>
        )}
        <button type="submit" className="btn primary">
          Filter
        </button>
      </form>
      {unavailable ? (
        <p className="callout">
          The observation register is temporarily unavailable. Retry this page
          shortly.
        </p>
      ) : (
        <>
          {id && tab === "evidence" && (
            <p>
              <Link href={href("evidence", f)}>Return to evidence list</Link>
            </p>
          )}
          {!data?.items?.length ? (
            <p className="callout">
              {tab === "work"
                ? "No specialist tasks match these filters."
                : tab === "queries"
                  ? "No dated archive queries match these filters."
                  : "No observation records match these filters."}
            </p>
          ) : tab === "evidence" ? (
            (data.items as Evidence[]).map((r) => (
              <EvidenceCard key={r.id} r={r} history={!!id} />
            ))
          ) : tab === "queries" ? (
            (data.items as Query[]).map((r) => (
              <article key={r.id} className={styles.record}>
                <div className={styles.meta}>
                  <span>{when(r.checked_at)}</span>
                  <span className="badge">{label(r.status)}</span>
                </div>
                <h2>
                  <a
                    target="_blank"
                    rel="noopener noreferrer"
                    href={r.query_url}
                  >
                    {r.provider}
                  </a>
                </h2>
                <p>
                  <Link href={"/p/" + encodeURIComponent(r.target)}>
                    {r.target}
                  </Link>
                  {r.row_count != null
                    ? ` · ${r.row_count.toLocaleString()} rows returned`
                    : ""}{" "}
                  ·{" "}
                  <Link href={"/a/" + encodeURIComponent(r.agent)}>
                    {r.agent_name}
                  </Link>
                </p>
                {r.detail && <p>{r.detail}</p>}
              </article>
            ))
          ) : (
            (data.items as Work[]).map((r) => (
              <article key={r.task} className={styles.record}>
                <div className={styles.meta}>
                  <span>{label(r.classification)}</span>
                  <span className="badge">{r.state}</span>
                  <span>{r.provider}</span>
                </div>
                <h2>
                  <Link
                    href={"/p/" + encodeURIComponent(r.target) + "#agent-team"}
                  >
                    {r.title}
                  </Link>
                </h2>
                <p>{r.identity.value}</p>
                {r.outcome && <p>{r.outcome}</p>}
                <p className={styles.meta}>
                  <Link href={href("evidence", {}, { id: r.observation_id })}>
                    Evidence history
                  </Link>
                  <a target="_blank" rel="noopener noreferrer" href={r.url}>
                    Archive record
                  </a>
                  <Link
                    href={"/p/" + encodeURIComponent(r.target) + "#agent-team"}
                  >
                    Target work board
                  </Link>
                </p>
              </article>
            ))
          )}
          {tab === "evidence" && id && !!data.history?.length && (
            <details className={styles.history}>
              <summary>Evidence history</summary>
              {data.history.map((r: Evidence & { report_id: string }) => (
                <EvidenceCard
                  key={r.report_id}
                  r={{ ...r, target: data.items[0].target }}
                  history
                />
              ))}
              {data.next_history_before && (
                <Link
                  href={href(
                    tab,
                    {},
                    { id, history_before: data.next_history_before },
                  )}
                >
                  Earlier evidence reports →
                </Link>
              )}
            </details>
          )}
          {data?.next_before && (
            <p>
              <Link
                href={href(tab, f, {
                  before: data.next_before,
                  ...(history ? { history: 1 } : {}),
                })}
              >
                Next page →
              </Link>
            </p>
          )}
        </>
      )}
    </main>
  );
}
