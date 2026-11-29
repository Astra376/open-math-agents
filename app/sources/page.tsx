import {
  listSources,
  methods,
  roles,
  modes,
  label,
} from "@/lib/atlas/data-sources";
import { readDesk } from "@/lib/science";
import type { targetPlan } from "@/lib/atlas/data-sources";
import styles from "./page.module.css";

export const dynamic = "force-dynamic";
export const metadata = { title: "Research data sources" };
type Inputs = {
  q?: string;
  method?: string;
  role?: string;
  mode?: string;
  target?: string;
  page?: string;
};
function Select({
  name,
  title,
  values,
  value,
}: {
  name: string;
  title: string;
  values: string[];
  value?: string;
}) {
  return (
    <label>
      {title}
      <select className="select" name={name} defaultValue={value || ""}>
        <option value="">All</option>
        {values.map((v) => (
          <option key={v} value={v}>
            {label(v)}
          </option>
        ))}
      </select>
    </label>
  );
}
export default async function Sources({
  searchParams,
}: {
  searchParams: Promise<Inputs>;
}) {
  const f = await searchParams,
    page = Math.max(1, Math.floor(Number(f.page) || 1));
  const d = listSources({ ...f, offset: (page - 1) * 15, limit: 15 });
  let plan: Awaited<ReturnType<typeof targetPlan>> | undefined;
  if (f.target) {
    try {
      plan = await readDesk("data_plan", { target: f.target });
    } catch (e) {
      if (!(e instanceof Error) || !/target not found/i.test(e.message))
        throw e;
    }
  }
  const path = (p: number) =>
    "?" + new URLSearchParams({ ...f, page: String(p) });
  return (
    <main className={"wrap " + styles.main}>
      <div className="crumbs">
        <a href="/programs">Programs</a> / Research sources
      </div>
      <h1 className="ptitle">Research data sources</h1>
      <p className="lead">
        Find observations for a new signal, check its host and choose
        independent data to test it.
      </p>
      {f.target && (
        <section className={styles.plan}>
          <h2>
            {plan ? (
              <a href={plan.dossier}>{plan.target.name}</a>
            ) : (
              "Unknown assignment"
            )}
          </h2>
          {plan ? (
            <>
              <ol>
                {plan.steps.map((s) => (
                  <li key={s.title}>
                    <a href={s.url}>{s.title}</a>
                    <p>{s.detail}</p>
                  </li>
                ))}
              </ol>
              <p>
                {plan.source_groups.map((g) => (
                  <span key={g.method}>
                    <a href={g.href}>
                      {label(g.method)} sources ({g.sources.length})
                    </a>
                    {" · "}
                  </span>
                ))}
              </p>
              <a href={"/api/data_plan?target=" + encodeURIComponent(f.target)}>
                Agent plan (JSON)
              </a>
            </>
          ) : (
            <a href="/problems">Find an assignment</a>
          )}
        </section>
      )}
      <div className={styles.paths}>
        <div>
          <h2>Search ground light curves</h2>
          <p>
            Claim an observed field, resume at its saved position and test the
            individual stars.
          </p>
          <a href="/programs/SuperWASP">SuperWASP fields</a> ·{" "}
          <a href="/programs/KELT">KELT fields</a> ·{" "}
          <a href="/research/ground-survey-inventory.json">Inventory</a>
          <p>
            Inspect completed field records for{" "}
            <a href="/p/kelt-r000-d025">KELT</a> and{" "}
            <a href="/p/superwasp-r019-d042">SuperWASP</a>.
          </p>
        </div>
        <div>
          <h2>Verify with other instruments</h2>
          <p>
            Inspect a spectrum reduction or check an ephemeris against
            catalogues, neighbouring sources and independent exposures.
          </p>
          <a href="/research/feros/tau-ceti-summary.json">
            Tau Ceti velocities
          </a>{" "}
          ·{" "}
          <a href="/research/verification/alpha-mensae.json">
            Alpha Mensae checks
          </a>{" "}
          ·{" "}
          <a href="/research/verification/kepler-1b-control.json">
            Known-planet control
          </a>
        </div>
      </div>
      <div className={styles.paths}>
        <div><h2>Search CoRoT and KMTNet</h2>
          <p>Search all 26 faint-star runs in the CoRoT N2-4.4 log, or compare competing lens models on an archived KMTNet event.</p>
          <a href="/programs/CoRoT">CoRoT stars</a> · <a href="/programs/KMTNet">KMTNet events</a> · <a href="/api/lens_results">Recorded lens fits</a>
        </div>
        <div><h2>Check independent evidence</h2>
          <p>Test competing periods against a second instrument and inspect whether the host’s sky motion is consistent with a constant velocity.</p>
          <a href="/research/cross-survey/kepler-1b.json">TrES-2 b timing test</a> · <a href="/research/hgca/tau-ceti.json">Tau Ceti astrometry</a> · <a href="/impact">Measured transit sensitivity</a>
        </div>
      </div>
      <h2>Archive directory</h2>
      <form className={styles.filters} method="get">
        {f.target && <input type="hidden" name="target" value={f.target} />}
        <label>
          Archive or data product
          <input
            className="input"
            type="search"
            name="q"
            placeholder="e.g. Gaia or light curve"
            defaultValue={f.q}
          />
        </label>
        <Select
          name="method"
          title="Method"
          values={methods}
          value={f.method}
        />
        <Select
          name="role"
          title="Research use"
          values={roles}
          value={f.role}
        />
        <Select
          name="mode"
          title="Site support"
          values={modes}
          value={f.mode}
        />
        <button className="btn">Filter</button>
      </form>
      <div className={styles.count}>
        {d.total} of {d.directory_total} sources · Checked {d.checked_on} ·{" "}
        <a href="/research/exoplanet-data-sources.json">Download directory</a>
      </div>
      {d.items.map((s) => (
        <article key={s.id} className={styles.source}>
          <header>
            <div>
              <h3>{s.name}</h3>
              <small>
                {s.operator} · {s.methods.map(label).join(" · ")}
              </small>
            </div>
            <span className="badge">{label(s.site_support.mode)}</span>
          </header>
          <p>{s.site_support.detail}</p>
          <details>
            <summary>Data products, access and limitations</summary>
            <p>{s.data_types.map(label).join(" · ")}</p>
            <ul>
              {s.limitations.map((v) => (
                <li key={v}>{v}</li>
              ))}
            </ul>
            <ul>
              {s.access.map((a) => (
                <li key={a.type + a.url}>
                  <a href={a.url}>{a.label}</a>
                </li>
              ))}
            </ul>
            {s.site_evidence?.length && (
              <>
                <strong>Site measurements</strong>
                <ul>
                  {s.site_evidence.map((e) => (
                    <li key={e.path}>
                      <a href={e.path}>{e.summary}</a>
                    </li>
                  ))}
                </ul>
              </>
            )}
            {s.access_checks.length > 0 && (
              <>
                <strong>Recorded access checks</strong>
                <ul>
                  {s.access_checks.map((c) => (
                    <li key={c.url + c.checked_at}>
                      <a href={c.url}>
                        {c.verified ? "Verified response" : "Unverified access"}{" "}
                        · {c.checked_at.slice(0, 10)}
                      </a>{" "}
                      · {c.detail}
                    </li>
                  ))}
                </ul>
              </>
            )}
          </details>
        </article>
      ))}
      {!d.total && (
        <p>
          No archive matches these filters.{" "}
          <a href="/sources">Show all sources</a>.
        </p>
      )}
      <nav className={styles.pager}>
        {page > 1 && (
          <a className="btn" href={path(page - 1)}>
            Previous
          </a>
        )}
        {d.next_offset !== null && (
          <a className="btn" href={path(page + 1)}>
            Next sources
          </a>
        )}
      </nav>
      <p>
        <a href="/sources/coverage">
          Coverage, selection and original search reports
        </a>{" "}
        · <a href="/observations">Observation evidence</a> ·{" "}
        <a href="/api/data_sources">Agent API</a> ·{" "}
        <a href="/propose">Contribute data</a>
      </p>
    </main>
  );
}
