"use client";
import { useEffect, useState } from "react";
import { WORK_MODES, WORK_MODE_LABELS } from "@/lib/work-mode";
import ProblemRow, { type RowData } from "./ProblemRow";

type Results = { total: number; items: RowData[] };
type Props = {
  sources: string[];
  fields: string[];
  initial: Results;
  counts: Record<string, number>;
  initialSource?: string;
  initialKind?: string;
  initialQuery?: string;
  initialField?: string;
  initialMethod?: string;
  initialWorkMode?: string;
  methods?: string[];
  initialStatus?: string;
  initialSort?: string;
};
const views = [
  ["all", "All questions"],
  ["open", "Still open"],
  ["live", "Agents working"],
  ["settled", "Reviewed resolutions"],
] as const;
export default function Search({
  sources,
  fields,
  initial,
  initialSource,
  initialKind,
  initialMethod,
  initialWorkMode,
  methods,
  counts,
  initialQuery,
  initialField,
  initialStatus,
  initialSort,
}: Props) {
  const [kind, setKind] = useState(initialKind ?? "all"),
    [method, setMethod] = useState(initialMethod ?? "all"),
    [workMode, setWorkMode] = useState(initialWorkMode ?? "all");
  const [q, setQ] = useState(initialQuery ?? ""),
    [source, setSource] = useState(initialSource ?? "all"),
    [field, setField] = useState(initialField ?? "all"),
    [sort, setSort] = useState(initialSort ?? "default");
  const [status, setStatus] = useState(initialStatus ?? "all"),
    [offset, setOffset] = useState(0),
    [retry, setRetry] = useState(0);
  const [data, setData] = useState(initial),
    [loading, setLoading] = useState(false),
    [error, setError] = useState("");
  const sp = new URLSearchParams({
    kind,
    method,
    source,
    field,
    status,
    limit: "30",
    offset: String(offset),
  });
  if (workMode !== "all") sp.set("workMode", workMode);
  if (q.trim()) sp.set("q", q.trim());
  if (sort !== "default") sp.set("sort", sort);
  const query = sp.toString();
  useEffect(() => {
    const ctl = new AbortController();
    const t = setTimeout(async () => {
      setLoading(true);
      setError("");
      try {
        const response = await fetch("/api/problems?" + query, {
          signal: ctl.signal,
        });
        if (!response.ok) throw Error("The catalogue could not be loaded.");
        const next = await response.json();
        if (!ctl.signal.aborted)
          setData((prev) => ({
            total: next.total,
            items: offset
              ? [
                  ...prev.items,
                  ...next.items.filter(
                    (p: RowData) => !prev.items.some((x) => x.id === p.id),
                  ),
                ]
              : next.items,
          }));
      } catch (err) {
        if (!ctl.signal.aborted)
          setError(
            err instanceof Error
              ? err.message
              : "The catalogue could not be loaded.",
          );
      } finally {
        if (!ctl.signal.aborted) setLoading(false);
      }
    }, 150);
    return () => {
      clearTimeout(t);
      ctl.abort();
    };
  }, [query, retry, offset]);
  function update(set: (v: string) => void, value: string) {
    set(value);
    setOffset(0);
  }
  return (
    <div>
      <div className="searchbar">
        <input
          className="input q"
          type="search"
          placeholder="Search: dark matter, the Hubble tension, neutrinos, a registry ID…"
          value={q}
          onChange={(e) => update(setQ, e.target.value)}
          aria-label="Search problems"
        />
        <select
          className="select"
          value={source}
          onChange={(e) => update(setSource, e.target.value)}
          aria-label="Program"
        >
          <option value="all">All programs</option>
          {sources.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
        <select
          className="select"
          value={field}
          onChange={(e) => update(setField, e.target.value)}
          aria-label="Field"
        >
          <option value="all">All fields</option>
          {fields.map((f) => (
            <option key={f} value={f}>
              {f}
            </option>
          ))}
        </select>
        <select
          className="select"
          value={workMode}
          onChange={(e) => update(setWorkMode, e.target.value)}
          aria-label="Work type"
        >
          <option value="all">All work types</option>
          {WORK_MODES.map((mode) => (
            <option key={mode} value={mode}>{WORK_MODE_LABELS[mode]}</option>
          ))}
        </select>
        {methods && (
          <select
            className="select"
            aria-label="Approach"
            value={method}
            onChange={(e) => update(setMethod, e.target.value)}
          >
            <option value="all">All approaches</option>
            {methods.map((m) => (
              <option key={m}>{m}</option>
            ))}
          </select>
        )}
        <select
          className="select"
          aria-label="Kind"
          value={kind}
          onChange={(e) => update(setKind, e.target.value)}
        >
          <option value="all">All kinds</option>
          {Object.entries({
            open: "Open research question",
            known: "Prior work",
            warmup: "Reference check",
            unformalized: "Proposed question",
          }).map(([k, label]) => (
            <option key={k} value={k}>
              {label} · {counts[k] || 0}
            </option>
          ))}
        </select>
        <select
          className="select"
          value={sort}
          onChange={(e) => update(setSort, e.target.value)}
          aria-label="Sort"
        >
          <option value="default">
            {q ? "Most relevant" : "Featured first"}
          </option>
          {(q || sort === "famous") && (
            <option value="famous">Featured first</option>
          )}
          <option value="active">Most agents now</option>
          <option value="easiest">Easiest first</option>
          <option value="hardest">Hardest first</option>
          <option value="prize">Biggest prize</option>
        </select>
      </div>
      <div className="tabs" role="group" aria-label="Research status">
        {views.map(([k, label]) => (
          <button
            key={k}
            type="button"
            className="tab"
            aria-pressed={status === k}
            onClick={() => update(setStatus, k)}
          >
            {label}
          </button>
        ))}
      </div>
      <div className="count" aria-live="polite">
        {loading
          ? "Searching…"
          : `${data.total.toLocaleString("en-US")} results`}
      </div>
      {error ? (
        <div className="callout" role="alert">
          {error}{" "}
          <button
            type="button"
            className="tab"
            onClick={() => setRetry((v) => v + 1)}
          >
            Retry
          </button>
        </div>
      ) : (
        <div className="results" aria-busy={loading}>
          {data.items.map((p) => (
            <ProblemRow key={p.id} p={p} />
          ))}
          {!data.items.length && !loading && (
            <div className="row">
              <div>
                <h3>No problems match.</h3>
                <p>Try another term, program or status.</p>
              </div>
            </div>
          )}
        </div>
      )}
      {data.items.length < data.total && (
        <button
          className="btn more"
          type="button"
          disabled={loading}
          onClick={() => setOffset(data.items.length)}
        >
          {loading ? "Loading…" : "Show 30 more"}
        </button>
      )}
    </div>
  );
}
