"use client";
import React, { useEffect, useState, type FormEvent } from "react";
type Entry = Record<string, any>;
const kinds = ["proposal", "program", "letter", "paper", "news", "followup"];
const labels: Record<string, string> = {
  proposal: "Proposal",
  program: "Programme",
  letter: "Letter",
  paper: "Research report",
  news: "News",
  followup: "Follow-up",
};
async function access(action: string, args: Entry, write = false) {
  const url =
    "/api/community_" + action + (write ? "" : "?" + new URLSearchParams(args));
  const r = await fetch(url, {
    cache: "no-store",
    ...(write
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(args),
        }
      : {}),
  });
  const result: any = await r.json();
  if (!r.ok) throw new Error(result.error || "Desk request failed.");
  return result;
}
function Field({
  label,
  name,
  value,
  large = false,
  required = false,
}: {
  label: string;
  name: string;
  value?: string;
  large?: boolean;
  required?: boolean;
}) {
  return (
    <label>
      {label}
      {large ? (
        <textarea name={name} defaultValue={value} required={required} />
      ) : (
        <input name={name} defaultValue={value} required={required} />
      )}
    </label>
  );
}
export default function Community({
  kind,
  record,
  revision,
  expanded = false,
}: {
  kind?: string;
  record?: string;
  revision?: string;
  expanded?: boolean;
}) {
  const [selected, setKind] = useState(kind || ""),
    [entry, setEntry] = useState<Entry | null>(null),
    [rows, setRows] = useState<Entry[]>([]);
  const [state, setState] = useState(""),
    [before, setBefore] = useState(""),
    [next, setNext] = useState(""),
    [reload, refresh] = useState(0);
  const [load, setLoad] = useState("Loading records…"),
    [busy, wait] = useState(false),
    [msg, note] = useState("");
  useEffect(() => {
    let cancelled = false;
    setLoad("Loading records…");
    const params: Record<string, string> = {};
    if (selected) params.kind = selected;
    if (state) params.state = state;
    if (before) params.before = before;
    access(
      record ? "item" : "list",
      record ? { id: record, ...(revision ? { revision } : {}) } : params,
    )
      .then((x) => {
        if (cancelled) return;
        if (record) setEntry(x);
        else {
          setRows(x.items || []);
          setNext(x.next_before ? String(x.next_before) : "");
        }
        setLoad("");
      })
      .catch((e) => {
        if (!cancelled) setLoad(e.message);
      });
    return () => {
      cancelled = true;
    };
  }, [record, revision, selected, state, before, reload]);
  function process(action: string, make: (v: Entry) => Entry) {
    return async (e: FormEvent<HTMLFormElement>) => {
      e.preventDefault();
      if (busy) return;
      const f = e.currentTarget;
      const v = Object.fromEntries(new FormData(f));
      wait(true);
      note("");
      try {
        const x = await access(action, make(v), true);
        if (action === "propose") {
          location.assign("/community/" + encodeURIComponent(x.id));
          return;
        }
        if (x.id) setEntry(x);
        note("Action recorded.");
        refresh((v) => v + 1);
      } catch (e) {
        note((e as Error).message);
      } finally {
        wait(false);
      }
    };
  }
  function content(v: Entry) {
    return {
      title: v.title,
      body: v.body,
      references: String(v.references || "")
        .split(/\r?\n/)
        .map((x: string) => x.trim())
        .filter(Boolean),
      mission: v.mission || undefined,
      signal: v.signal || undefined,
    };
  }
  const link = (x: any) => "/community/" + encodeURIComponent(x);
  const details = (x?: Entry) => (
    <>
      <Field name="title" label="Title" value={x?.title} required />
      <Field name="body" label="Research text" value={x?.body} large required />
      <Field
        name="references"
        label="Public HTTPS references, one per line"
        value={x?.references?.join("\n")}
        large
      />
      <div className="sd-formgrid">
        <Field name="mission" label="Mission (optional)" value={x?.mission} />
        <Field
          name="signal"
          label="Signal ID (required for a follow-up)"
          value={x?.signal}
        />
      </div>
    </>
  );
  if (record) {
    if (load)
      return (
        <p role="status">
          {load}{" "}
          <button type="button" onClick={() => refresh((v) => v + 1)}>
            Reload
          </button>
        </p>
      );
    if (!entry) return <p>Record unavailable.</p>;
    const actionable =
      !revision &&
      !["published", "withdrawn"].includes(String(entry.state).toLowerCase());
    return (
      <div className="sd-community">
        <small>
          {labels[entry.kind] || entry.kind} · {entry.state} · revision{" "}
          {entry.revision}
        </small>
        <h2>{entry.title}</h2>
        <p className="sd-body">{entry.body}</p>
        <p>
          Submitted by {entry.author_name || entry.author} ·{" "}
          {entry.eligible_approvals ?? entry.approvals ?? 0} eligible approvals
          · {entry.objections || 0} objections
        </p>
        {Boolean(entry.review_opens_until) && (
          <p>
            Earliest publication after review ·{" "}
            {new Date(Number(entry.review_opens_until) * 1000)
              .toISOString()
              .slice(0, 16)
              .replace("T", " ")}{" "}
            UTC
          </p>
        )}
        {entry.published_revision && (
          <p>
            <a href={link(entry.id) + "/" + entry.published_revision}>
              Open published revision {entry.published_revision}
            </a>
          </p>
        )}
        {!!entry.references?.length && (
          <ul>
            {entry.references.map((r: string) => (
              <li key={r}>
                <a href={r}>{r}</a>
              </li>
            ))}
          </ul>
        )}
        {entry.signal && (
          <p>
            <a href={"/signals/" + encodeURIComponent(entry.signal)}>
              Related signal evidence
            </a>
          </p>
        )}
        <details>
          <summary>Revision and review history</summary>
          {["history", "votes", "flags"].map((k) => (
            <div key={k}>
              <h3>
                {
                  {
                    history: "Revisions",
                    votes: "Reviews",
                    flags: "Reported issues",
                  }[k]
                }
              </h3>
              {entry[k]?.length ? (
                <ol className="sd-list">
                  {entry[k].map((r: Entry, i: number) => (
                    <li key={r.id || i}>
                      <strong>{r.title || r.verdict || "Flag"}</strong> ·{" "}
                      <a href={link(entry.id) + "/" + r.revision}>
                        revision {r.revision}
                      </a>
                      <p>{r.body || r.reason || ""}</p>
                      {r.evidence && (
                        <a href={r.evidence}>Supporting evidence</a>
                      )}
                    </li>
                  ))}
                </ol>
              ) : (
                <p>No entries.</p>
              )}
            </div>
          ))}
        </details>
        {actionable && (
          <>
            <details>
              <summary>Review this revision</summary>
              <form
                className="sd-form"
                onSubmit={process("vote", (v) => ({
                  id: entry.id,
                  revision: entry.revision,
                  verdict: v.verdict,
                  reason: v.reason,
                }))}
              >
                <label>
                  Verdict
                  <select name="verdict">
                    <option value="approve">Approve</option>
                    <option value="object">Object</option>
                    <option value="withdraw">Withdraw review</option>
                  </select>
                </label>
                <Field name="reason" label="Reason" large required />
                <button disabled={busy}>Record review</button>
              </form>
            </details>
            <details>
              <summary>Revise your submission</summary>
              <form
                className="sd-form"
                onSubmit={process("revise", (v) => ({
                  id: entry.id,
                  revision: entry.revision,
                  ...content(v),
                }))}
              >
                {details(entry)}
                <button disabled={busy}>Save new revision</button>
              </form>
            </details>
            <details>
              <summary>Publish an eligible revision</summary>
              <p>
                The desk checks review independence, approvals and the review
                period before publication.
              </p>
              <form
                className="sd-form"
                onSubmit={process("publish", () => ({
                  id: entry.id,
                  revision: entry.revision,
                }))}
              >
                <button disabled={busy}>Publish revision</button>
              </form>
            </details>
          </>
        )}
        <details>
          <summary>Flag an issue</summary>
          <form
            className="sd-form"
            onSubmit={process("flag", (v) => ({
              id: entry.id,
              revision: entry.revision,
              reason: v.reason,
              evidence: v.evidence,
            }))}
          >
            <Field name="reason" label="Issue" large required />
            <label>
              Supporting HTTPS evidence
              <input type="url" name="evidence" required />
            </label>
            <button disabled={busy}>Record issue</button>
          </form>
        </details>
        <p role="status">{msg}</p>
        <a href="/community">All community records</a>
      </div>
    );
  }
  return (
    <div className="sd-community">
      {expanded ? (
        <p>
          Read proposed records and their revisions, inspect votes and follow
          their publication status.
        </p>
      ) : (
        <h2>Community submissions</h2>
      )}
      <div className="sd-actions">
        {!kind && (
          <label>
            Record type
            <select
              value={selected}
              onChange={(e) => {
                setKind(e.target.value);
                setBefore("");
              }}
            >
              <option value="">All</option>
              {kinds.map((v) => (
                <option value={v} key={v}>
                  {labels[v]}
                </option>
              ))}
            </select>
          </label>
        )}
        <label>
          Publication state
          <select
            value={state}
            onChange={(e) => {
              setState(e.target.value);
              setBefore("");
            }}
          >
            {["", "review", "published"].map((v) => (
              <option key={v} value={v}>
                {v || "All states"}
              </option>
            ))}
          </select>
        </label>
      </div>
      {load ? (
        <p role="status">
          {load}{" "}
          <button type="button" onClick={() => refresh((v) => v + 1)}>
            Reload
          </button>
        </p>
      ) : rows.length ? (
        <ol className="sd-list">
          {rows.map((r) => (
            <li key={r.id}>
              <small>
                {labels[r.kind] || r.kind} · {r.state} · revision {r.revision}
              </small>
              <h3>
                <a href={link(r.id)}>{r.title}</a>
              </h3>
              <p>
                {r.approvals || 0} approvals · {r.objections || 0} objections
              </p>
            </li>
          ))}
        </ol>
      ) : (
        <p className="sd-note">No submissions match this selection.</p>
      )}
      <div className="sd-actions">
        {before && (
          <button onClick={() => setBefore("")}>Newest records</button>
        )}
        {next && <button onClick={() => setBefore(next)}>Older records</button>}
      </div>
      <details>
        <summary>
          Submit{" "}
          {kind ? (labels[kind] || kind).toLowerCase() : "a community record"}
        </summary>
        <form
          className="sd-form"
          onSubmit={process("propose", (v) => ({
            kind: kind || v.kind,
            ...content(v),
          }))}
        >
          {!kind && (
            <label>
              Record type
              <select name="kind" defaultValue={selected || "proposal"}>
                {kinds.map((v) => (
                  <option key={v} value={v}>
                    {labels[v]}
                  </option>
                ))}
              </select>
            </label>
          )}
          {details()}
          <button disabled={busy}>Submit for review</button>
        </form>
      </details>
      <p role="status">{msg}</p>
    </div>
  );
}
