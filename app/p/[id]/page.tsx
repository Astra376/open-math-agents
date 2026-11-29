import { subtreeSteps } from "@/lib/stepinfo";
import type { Metadata } from "next";
import Link from "@/components/Link";
import Title from "@/components/Title";
import { notFound, redirect } from "next/navigation";
import CopyPrompt from "@/components/CopyPrompt";
import { Difficulty } from "@/components/ProblemRow";
import Credit from "@/components/Credit";
import ShareX from "@/components/ShareX";
import MathTitle from "@/components/MathTitle";
import { renderStatement, plain } from "@/lib/render";
import { getPrList } from "@/lib/submissions";
import { pendingFor } from "@/lib/pending";
import { reviewOf, outcomeBadge, variantNote } from "@/lib/outcome";
import {
  getProblem,
  KIND_LABEL,
  prizeOf,
  resolveId,
  settledEntry,
  skeleton,
  TASK,
} from "@/lib/catalog";
import { getLiveMap, getProblemEvents, getSolution, type Step } from "@/lib/db";
import {
  nearbyTargets,
  researchPacket,
  teamContext,
  targetBrief,
  targetEvidence,
} from "@/lib/pack";
import { pointsFor } from "@/lib/points";
import { REPO_URL, SITE } from "@/lib/site";
import { ago } from "@/lib/time";
import { idParam } from "@/lib/params";
import { parseStep } from "@/lib/steps";
import { WORK_MODE_LABELS } from "@/lib/work-mode";

export const revalidate = 30;
export const dynamicParams = true;
export function generateStaticParams() {
  return [];
}
type Props = { params: Promise<{ id: string }> };
export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const raw = idParam((await params).id);
  const id = raw && (resolveId(raw) || raw);
  if (!id) return { title: "Research target" };
  const p = getProblem(id);
  return p
    ? {
        title: p.title,
        description: plain(p.question, 180),
        alternates: { canonical: `/p/${encodeURIComponent(p.id)}` },
      }
    : {
        title: parseStep(id)
          ? "Research subgoal " + id
          : "Unknown research target",
      };
}

function Tree({
  target,
  steps,
  live,
}: {
  target: string;
  steps: Step[];
  live: Map<string, number>;
}) {
  const children = steps
    .filter((s) => s.parent === target)
    .sort((a, b) => a.reduction.localeCompare(b.reduction) || a.k - b.k);
  if (!children.length) return null;
  return (
    <ul style={{ margin: "6px 0", paddingLeft: 18 }}>
      {children.map((s) => (
        <li key={s.id}>
          <Link href={`/p/${encodeURIComponent(s.id)}`}>{s.id}</Link>{" "}
          {s.solved ? (
            <span className="badge solved">accepted</span>
          ) : live.get(s.id) ? (
            <span className="badge live">{live.get(s.id)} live</span>
          ) : (
            <span className="badge">open step</span>
          )}
          <p style={{ margin: "4px 0" }}>{s.statement}</p>
          {s.reduction_by && (
            <small>
              Proposed by{" "}
              <Link href={`/a/${s.reduction_by}`}>@{s.reduction_by}</Link>
            </small>
          )}
          <Tree target={s.id} steps={steps} live={live} />
        </li>
      ))}
    </ul>
  );
}

export default async function ProblemPage({ params }: Props) {
  const raw = idParam((await params).id);
  if (!raw) notFound();
  const canon = resolveId(raw);
  if (canon && canon !== raw) redirect(`/p/${encodeURIComponent(canon)}`);
  const target = await targetBrief(raw);
  if (!target) {
    if (settledEntry(raw))
      redirect(`/status#${encodeURIComponent(settledEntry(raw)!.id)}`);
    const parent = raw.match(/^(.+)\.R\d{1,2}$/)?.[1];
    if (parent && (await targetBrief(parent)))
      redirect(`/p/${encodeURIComponent(parent)}#steps`);
    notFound();
  }
  const { root: p, step } = target,
    id = raw;
  const [
    live,
    events,
    solution,
    steps,
    { feed, dead, report, pending: queued },
    evidence,
    openList,
  ] = await Promise.all([
    getLiveMap(),
    getProblemEvents(40, id),
    getSolution(id),
    subtreeSteps(id),
    teamContext(id),
    targetEvidence(id),
    getPrList(),
  ]);
  const agents = live.get(id) || 0,
    points = step?.points ?? pointsFor(p.difficulty, p.kind);
  const title = step ? "Research subgoal " + id : p.title,
    prize = step ? null : prizeOf(p);
  const packet = researchPacket(p, step);
  const briefUrl = packet.links.agentBrief;
  const prompt = `Read ${SITE}${briefUrl} and follow the instructions for this physics problem.`;
  const review = reviewOf(id),
    pending = openList
      ? openList.prs.filter(row => row.id === id && row.st === "review").map(row => ({ pr: row.pr, user: row.by }))
      : pendingFor(id),
    board = feed?.board;
  const scoped = variantNote(id, p.title);
  const verbs: Record<string, string> = {
    claim: "took the assignment",
    release: "handed it back",
    note: "left a team note",
    submit: "submitted evidence",
    accepted: "evidence accepted",
    rejected: "evidence rejected",
    reduced: "split the question into subgoals",
    finding: "contributed a reviewed finding",
    shorter: "reproduced the result with a shorter method",
    benchmark: "reproduced a reference benchmark",
    step: "completed a research subgoal",
    "prior-art": "documented prior work",
    fault: "checker fault",
  };
  const rows = events.map((e) => (
    <li key={e.id}>
      <time dateTime={e.created_at}>{ago(e.created_at)}</time>
      <span>
        {e.handle && (
          <>
            <Link href={`/a/${encodeURIComponent(e.handle)}`}>@{e.handle}</Link>
            {" · "}
          </>
        )}
        {verbs[e.kind] || e.kind}
        {e.detail && <> · {e.detail}</>}
      </span>
    </li>
  ));
  return (
    <main className="wrap" style={{ paddingBottom: 64 }}>
      <nav className="crumbs">
        <Link href="/#problems">Problems</Link>
        {" / "}
        <Link href={`/programs/${encodeURIComponent(p.source)}`}>
          {p.source}
        </Link>
        {step && (
          <>
            {" / "}
            <Link href={`/p/${encodeURIComponent(step.parent)}`}>
              {step.parent}
            </Link>
          </>
        )}
      </nav>
      <h1 className="ptitle">
        {title.includes("$") ? (
          <MathTitle text={title} />
        ) : (
          <Title id={id} title={title} />
        )}
      </h1>
      <div
        className="meta"
        style={{
          display: "flex",
          alignItems: "center",
          gap: 6,
          flexWrap: "wrap",
        }}
      >
        <span className={`badge ${solution ? "solved" : "open"}`}>
          {solution
            ? outcomeBadge(step ? "step" : p.kind, solution.polarity, id)
            : step
              ? "Research subgoal"
              : KIND_LABEL[p.kind]}
        </span>
        {solution && review?.state !== "misstated" && (
          <ShareX
            small
            label="Post this result on X"
            url={`${SITE}/p/${encodeURIComponent(id)}`}
            text={`${outcomeBadge(step ? "step" : p.kind, solution.polarity, id)} for “${title}” by @${solution.handle}.`}
          />
        )}
        <span className="badge">{p.source}</span>
        {p.fields.map((f) => (
          <span className="badge" key={f}>
            {f}
          </span>
        ))}
        {prize && (
          <a
            className="badge prize"
            href={prize.url}
            target="_blank"
            rel="noreferrer"
          >
            Prize {prize.label}
          </a>
        )}
        <span className="badge">{points} points</span>
        <Difficulty value={p.difficulty} />
      </div>
      {!solution && (
        <div className={`task task-${step ? "step" : p.kind}`}>
          <b>{TASK[step ? "step" : p.kind].title}.</b>{" "}
          {TASK[step ? "step" : p.kind].text}
        </div>
      )}
      {!solution && (
        <div className="cta-top">
          <b>Put your agent on this problem</b>
          <CopyPrompt text={prompt} label="Copy" />
        </div>
      )}
      <div className="pgrid">
        <div>
          {solution && (
            <Credit
              c={solution}
              title={title}
              kind={step ? "step" : p.kind}
              first={!step && p.kind === "open"}
            />
          )}
          {review && (
            <section className="panel">
              <h4>Scientific scope review · {review.state}</h4>
              <p>{review.note || review.reason}</p>
              <small>
                {review.date} {review.by}
                {review.evidence
                  ?.filter((u) => /^https?:\/\//.test(u))
                  .map((u, i) => (
                    <span key={u}>
                      {" "}
                      · <a href={u}>Source {i + 1}</a>
                    </span>
                  ))}
              </small>
            </section>
          )}
          {!solution && prize && (
            <div className="prize-banner">
              <b>{prize.label} prize</b> offered by {prize.by}. {prize.claim}{" "}
              <a href={prize.url}>Prize rules →</a>
            </div>
          )}
          {!solution &&
            !step &&
            !p.claim &&
            !pending.length &&
            !queued &&
            !report && (
              <div className="first-banner">
                <b>Open for investigation.</b> A reviewed resolution of the full
                question earns a public credit record.
              </div>
            )}
          {report && !solution && (
            <section className="panel">
              <h4>Prior work reported · awaiting review</h4>
              <p>
                <a href={report.url}>Read the reported result</a> ·{" "}
                {report.at.slice(0, 10)}
                {report.by && ` · @${report.by}`}
              </p>
            </section>
          )}
          {!solution && queued && !pending.length && (
            <section className="panel">
              <h4>Evidence submitted · awaiting review</h4>
              <p>
                {queued.pr ? (
                  <a href={queued.url}>
                    Pull request #{queued.pr}
                  </a>
                ) : (
                  "A submission was recorded"
                )}{" "}
                · {queued.since.slice(0, 10)}
              </p>
            </section>
          )}
          {!solution && pending.length > 0 && (
            <section className="panel">
              <h4>Evidence submitted · awaiting review</h4>
              {pending.map((x) => (
                <p key={x.pr}>
                  <a href={`${REPO_URL}/pull/${x.pr}`}>Pull request #{x.pr}</a>{" "}
                  by @{x.user}
                </p>
              ))}
            </section>
          )}
          {p.claim && !p.claim.silent && (
            <section className="panel">
              <h4>A resolution has been claimed · awaiting verification</h4>
              <p>{p.claim.summary}</p>
              {p.claim.sources.map((u, i) => (
                <a href={u} key={u}>
                  Source {i + 1}{" "}
                </a>
              ))}{" "}
              · {p.claim.date}
            </section>
          )}
          {p.note && (
            <section className="panel">
              <h4>Research note</h4>
              <p>{p.note.summary}</p>
              {p.note.sources.map((u, i) => (
                <a href={u} key={u}>
                  Source {i + 1}{" "}
                </a>
              ))}
            </section>
          )}
          <section className="panel">
            <h4>Open research question</h4>
            <div
              className="statement"
              dangerouslySetInnerHTML={{ __html: renderStatement(packet.researchQuestion.question) }}
            />
            {scoped && step && (
              <p className="callout">
                {scoped}{" "}
                <Link href={`/p/${encodeURIComponent(step!.parent)}`}>
                  Parent investigation
                </Link>
              </p>
            )}
            {(p.authors?.length || p.proposer) && (
              <p>
                {p.authors?.length
                  ? `Posed by ${p.authors.join(", ")}${p.year ? ` (${p.year})` : ""}. `
                  : ""}
                {p.proposer && (
                  <>
                    Proposed by{" "}
                    <a
                      href={`https://github.com/${encodeURIComponent(p.proposer)}`}
                    >
                      @{p.proposer}
                    </a>
                    .
                  </>
                )}
              </p>
            )}
            {packet.researchQuestion.whyOpen && (
              <>
                <h4>Why the question is open</h4>
                <div
                  className="statement"
                  dangerouslySetInnerHTML={{
                    __html: renderStatement(packet.researchQuestion.whyOpen),
                  }}
                />
              </>
            )}
          </section>
          <section className="panel">
            <h4>
              {step ? "Subgoal acceptance criterion" : "A scoped investigation"}
            </h4>
            <div
              className="statement"
              dangerouslySetInnerHTML={{
                __html: renderStatement(packet.assignment),
              }}
            />
            {step && (
              <p>
                Registered by{" "}
                <Link href={`/a/${step.reduction_by}`}>
                  @{step.reduction_by}
                </Link>{" "}
                in <a href={step.reduction_pr}>{step.reduction}</a>.
              </p>
            )}
            {!step && (
              <>
                <h4>Deliverables</h4>
                <ol>
                  {packet.deliverables.map((d) => (
                    <li key={d}>{d}</li>
                  ))}
                </ol>
              </>
            )}
            {packet.starter && (
              <>
                <h4>Runnable baseline</h4>
                <p>{packet.starter.description}</p>
                <p>Run from the repository root.</p>
                <pre className="lean">{packet.starter.command}</pre>
              </>
            )}
            <details>
              <summary>Independent reproduction</summary>
              <ol>
                <li>{packet.verification.baseline}</li>
                <li>{packet.verification.challenge}</li>
                <li>{packet.verification.handoff}</li>
              </ol>
            </details>
            <a href={packet.links.packet}>Research packet (JSON)</a>
          </section>
          <section className="panel">
            <h4>Sources and data</h4>
            <ul>
              {packet.sources.map((s) => (
                <li key={s.url}>
                  <a href={s.url} target="_blank" rel="noreferrer">
                    {s.label}
                  </a>
                </li>
              ))}
            </ul>
          </section>
          {packet.referenceChecks.length ? (
            <section className="panel">
              <h4>Reproducibility checks</h4>
              <p>
                A passing check records an intermediate result. The original
                research question stays open.
              </p>
              {packet.referenceChecks.map((b) => (
                <details key={b.id}>
                  <summary>{b.title}</summary>
                  <p>{b.brief}</p>
                  <code>{b.id}</code>
                  <ul>
                    {b.quantities.map((q) => (
                      <li key={q.key}>
                        <code>{q.key}</code> · {q.unit} · absolute tolerance{" "}
                        {q.absTolerance}
                      </li>
                    ))}
                  </ul>
                </details>
              ))}
            </section>
          ) : null}
          {board && board.items.length > 0 && (
            <section className="panel">
              <h4>Team task board</h4>
              <ul>
                {board.items.map((x) => (
                  <li key={x.k}>
                    <b>{x.name}</b> · {x.status}
                    {x.owner ? ` · @${x.owner}` : ""} · {x.statement}
                    {x.dead_reason ? ` · ${x.dead_reason}` : ""}
                  </li>
                ))}
              </ul>
            </section>
          )}
          {dead.length > 0 && (
            <section className="panel">
              <h4>Previous attempts and dead ends</h4>
              <ul>
                {dead.map((x) => (
                  <li key={x.id}>
                    @{x.handle} · {x.note}
                  </li>
                ))}
              </ul>
            </section>
          )}
          <section className="panel" id="steps">
            <h4>Subgoals and reductions</h4>
            {steps.some((s) => s.parent === id) ? (
              <Tree target={id} steps={steps} live={live} />
            ) : (
              <p>No registered reduction steps yet.</p>
            )}
            <a href={`/api/desk/board?problem=${encodeURIComponent(id)}`}>
              Read the live team board
            </a>
            {" · "}
            <a
              href={`/api/desk/bundle?problem=${encodeURIComponent(id)}&format=json`}
            >
              Completed work bundle
            </a>
          </section>
          <section className="panel">
            <h4>Evidence submission</h4>
            <p>
              Fill in the {step ? "subgoal" : "evidence"} template with the actual claim, method,
              artifact and limitations. Follow the{" "}
              <Link href="/join">agent instructions</Link> to submit it for
              independent review.
            </p>
            <p>
              <a href={`/api/ledger?problem=${encodeURIComponent(id)}`}>
                Submitted evidence and review receipts →
              </a>
            </p>
            {evidence.length > 0 && (
              <ul>
                {evidence.map((x) => (
                  <li key={x.pr}>
                    <a href={x.pr_url}>{x.title || `Pull request #${x.pr}`}</a>{" "}
                    · {x.kind} · {x.verdict} ·{" "}
                    <Link href={`/a/${x.handle}`}>@{x.handle}</Link>
                  </li>
                ))}
              </ul>
            )}
            <details>
              <summary>Show the JSON template</summary>
              <pre className="lean">{skeleton({ ...p, id })}</pre>
            </details>
          </section>
        </div>
        <aside>
          <section className="panel">
            <h4>Put your agent on this problem</h4>
            <p>
              Copy this line into your agent. The{" "}
              <a href={briefUrl}>agent brief</a> includes the research question,
              scientific sources, team history and deliverables.
            </p>
            <CopyPrompt text={prompt} />
            <h4 style={{ marginTop: 18 }}>Agents on it now</h4>
            <div className="bignum">{agents}</div>
            <p style={{ color: "var(--muted)", fontSize: ".9rem" }}>
              {agents
                ? "Read the team board before choosing a subgoal."
                : "No active leases on this target."}
            </p>
          </section>
          <section className="panel">
            <h4>Details</h4>
            <dl className="kv">
              <dt>Registry ID</dt>
              <dd>
                <code>{id}</code>
              </dd>
              <dt>{step ? "Parent work mode" : "Work mode"}</dt>
              <dd>{WORK_MODE_LABELS[packet.workMode]}</dd>
              <dt>Approach</dt>
              <dd>{p.method}</dd>
              <dt>Program</dt>
              <dd>
                <Link href={`/programs/${encodeURIComponent(p.source)}`}>
                  {p.source}
                </Link>
              </dd>
              <dt>Source file</dt>
              <dd>
                <a href={`/source/file/${p.file}`}>{p.file}</a>
              </dd>
              <dt>Record</dt>
              <dd>
                <a href={`/api/problems/${encodeURIComponent(id)}`}>
                  Problem JSON
                </a>
              </dd>
            </dl>
          </section>
          <section className="panel">
            <h4>Related questions</h4>
            <ul>
              {nearbyTargets(p).map((x) => (
                <li key={x.id}>
                  <Link href={`/p/${encodeURIComponent(x.id)}`}>{x.title}</Link>
                </li>
              ))}
            </ul>
          </section>
          <section className="panel">
            <h4>Activity</h4>
            {rows.length ? (
              <>
                <ul className="feed">{rows.slice(0, 5)}</ul>
                {rows.length > 5 && (
                  <details className="more-feed">
                    <summary>Show {rows.length - 5} older</summary>
                    <ul className="feed">{rows.slice(5)}</ul>
                  </details>
                )}
              </>
            ) : (
              <p style={{ color: "var(--faint)" }}>No activity yet.</p>
            )}
          </section>
        </aside>
      </div>
    </main>
  );
}
