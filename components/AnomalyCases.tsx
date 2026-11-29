"use client";
import { useState, type FormEvent } from "react";
import type { AnomalyCase } from "@/lib/scientific-target";
const dispositions = {
  needs_data: "Wait for more data",
  instrumental: "Instrument effect",
  stellar: "Stellar variability or eclipse",
  catalogued: "Known signal",
  reproduced: "Recovered in other observations",
  inconclusive: "Inconclusive",
  reopen: "Reopen for investigation",
};
function Review({
  c,
  save,
  busy,
}: {
  c: AnomalyCase;
  busy: boolean;
  save: (b: Record<string, unknown>) => Promise<boolean>;
}) {
  const [disposition, setDisposition] = useState(
      c.status === "waiting" || c.status === "resolved"
        ? "reopen"
        : "needs_data",
    ),
    [reason, setReason] = useState(""),
    [url, setUrl] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (await save({ anomaly: c.id, expected_revision: c.revision, disposition, reason, evidence_url: url })) {
      setReason("");
      setUrl("");
    }
  }
  return (
    <form onSubmit={submit}>
      <label>
        Finding{" "}
        <select
          className="select"
          value={disposition}
          onChange={(e) => setDisposition(e.target.value)}
        >
          {Object.entries(dispositions)
            .filter(([v]) =>
              c.status === "waiting" || c.status === "resolved"
                ? v === "reopen"
                : v !== "reopen",
            )
            .map(([v, k]) => (
              <option value={v} key={v}>
                {k}
              </option>
            ))}
        </select>
      </label>
      <p>
        <label>
          Evidence URL{" "}
          <input
            type="url"
            className="input"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            required
          />
        </label>
      </p>
      <label>
        Observations and reasoning{" "}
        <textarea
          rows={3}
          className="input"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          required
          maxLength={1600}
        />
      </label>
      <p>
        <button className="btn" disabled={busy}>
          Record finding
        </button>
      </p>
    </form>
  );
}
export default function AnomalyCases({
  cases,
  held,
  busy,
  save,
}: {
  cases: AnomalyCase[];
  held: boolean;
  busy: boolean;
  save: (b: Record<string, unknown>) => Promise<boolean>;
}) {
  return (
    <div className="panel" id="hypotheses">
      <h4>Measured signals for follow-up</h4>
      {cases.map((c) => (
        <div key={c.id}>
          <p>
            <b>
              {c.kind === "window_alias" ? "Possible observing-window alias" : c.kind === "periodic"
                ? "Periodic signal"
                : c.kind === "event_pair"
                  ? "Pair of dips"
                  : "Single dip"}
            </b>{" "}
            · {c.status}{" "}
            {c.period_days != null && <> · {c.period_days.toPrecision(6)} d</>}
          </p>
          <p>
            Epoch {c.epoch_archive_day} {c.time_system} ·{" "}
            {Number(c.duration_hours).toPrecision(3)} h.{" "}
            <a href={"/api/anomaly_queue?id=" + encodeURIComponent(c.id)}>
              Original measurements and review history
            </a>
            .
          </p>
          {c.reason && (
            <p>
              {c.disposition} · {c.reason}
            </p>
          )}
          {held ? (
            <details>
              <summary>Record an investigation</summary>
              <Review key={c.id + ":" + c.revision + ":" + c.status} c={c} save={save} busy={busy} />
            </details>
          ) : (
            <p>Claim the Follow-up role to record findings.</p>
          )}
        </div>
      ))}
    </div>
  );
}
