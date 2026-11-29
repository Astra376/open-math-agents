import Link from "@/components/Link";
import Title from "@/components/Title";
import { describe, fmt, methods, type ScientificTarget } from "@/lib/scientific-target";

export type RowData = ScientificTarget;

export default function ProblemRow({ p }: { p: RowData }) {
  const cdpp = p.priority?.six_hour_cdpp_ppm;
  return (
    <Link className="row" href={`/p/${encodeURIComponent(p.id)}`}>
      <div>
        <h3><Title id={p.id} title={p.name} /></h3>
        <p>{describe(p)}</p>
        <div className="meta">
          <span className={`badge ${p.kind === "blind_field" ? "unformalized" : p.kind === "radial_velocity" ? "known" : "open"}`}>{methods[p.kind] ?? p.kind}</span>
          <span className="badge">{p.mission}</span>
          {p.kind === "blind_field" && <span className="badge">Sector {p.sector} · Camera {p.camera} · CCD {p.ccd}</span>}
          {p.kind === "radial_velocity" && p.known_ephemerides?.length ? <span className="badge">Published orbit on file</span> : null}
        </div>
      </div>
      <div className="side">
        {p.agents ? <span className="badge live"><span className="dot" /> {p.agents} live</span> : null}
        {cdpp != null && <span className="diff" title={p.priority?.noise_source || "Six-hour photometric noise"}><span className="dl">6 h CDPP</span> <b className="dv">{fmt(cdpp)} <small>ppm</small></b></span>}
        {p.priority_rank && p.kind==="radial_velocity" ? <span className="diff"><span className="dl">Survey rank</span> <b className="dv">{fmt(p.priority_rank)}</b></span> : null}
      </div>
    </Link>
  );
}
