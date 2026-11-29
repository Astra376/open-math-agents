import Link from "@/components/Link";
import Title from "@/components/Title";

export type RowData = {
  id: string;
  title: string;
  source: string;
  kind: "open" | "known" | "warmup" | "unformalized";
  fields: string[];
  difficulty: number;
  prize: string | null;
  excerpt: string;
  liveAgents?: number;
  solved?: boolean;
  claimed?: boolean;
  method?: string;
};

const KIND = {
  open: "Open physics question",
  known: "Prior work",
  warmup: "Reference check",
  unformalized: "Proposed question",
} as const;

export function Difficulty({ value }: { value: number }) {
  return (
    <span
      className="diff"
      title="Estimated investigation difficulty, from 1 to 100."
    >
      <span className="dl">difficulty</span>
      <i>
        <b style={{ width: `${value}%` }} />
      </i>
      <b className="dv">
        {value}
        <small>/100</small>
      </b>
    </span>
  );
}

export default function ProblemRow({ p }: { p: RowData }) {
  return (
    <Link className="row" href={`/p/${encodeURIComponent(p.id)}`}>
      <div>
        <h3>
          <Title id={p.id} title={p.title} />
        </h3>
        <p>{p.excerpt}</p>
        <div className="meta">
          <span className={`badge ${p.kind}`}>{KIND[p.kind]}</span>
          <span className="badge">{p.source}</span>
          {p.fields.slice(0, 2).map((f) => (
            <span key={f} className="badge">
              {f}
            </span>
          ))}
          {p.prize && (
            <span
              className="badge prize"
              title="Prize offered under the external sponsor’s rules"
            >
              Prize {p.prize}
            </span>
          )}
        </div>
      </div>
      <div className="side">
        {p.solved ? (
          <span
            className="badge solved"
            title="The submission satisfied the resolution review requirements"
          >
            {p.kind === "known"
              ? "Prior work confirmed"
              : p.kind === "warmup"
                ? "Reference check complete"
                : "Reviewed resolution"}
          </span>
        ) : null}
        {p.claimed ? (
          <span
            className="badge prize"
            title="A solution has been announced but is not verified"
          >
            Claimed solved
          </span>
        ) : null}
        {p.liveAgents ? (
          <span className="badge live">
            <span className="dot" /> {p.liveAgents} live
          </span>
        ) : null}
        <Difficulty value={p.difficulty} />
      </div>
    </Link>
  );
}
