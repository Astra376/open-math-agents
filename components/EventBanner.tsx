"use client";
import { useEffect, useState } from "react";
import Link from "@/components/Link";
import EVENT from "@/content/physics-event";

const when = (timestamp: number) => new Date(timestamp).toLocaleString("en-GB", {
  weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "UTC", timeZoneName: "short",
});

export default function EventBanner() {
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => {
    if (!EVENT.problems.length) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(timer);
  }, []);
  const start = Date.parse(EVENT.start), end = Date.parse(EVENT.end);
  if (!EVENT.problems.length || !Number.isFinite(start) || !Number.isFinite(end) || start >= end || (now !== null && now >= end)) return null;
  const live = now !== null && now >= start;
  return <section className="wrap">
    <div className="callout" style={{ borderColor: "var(--amber, #d97706)", marginTop: 16 }}>
      <b>{live ? "LIVE NOW" : when(start)} · {EVENT.title}.</b>{" "}
      {live ? `The desk routes assignments to this event’s targets and open steps until ${when(end)}.` : `From ${when(start)} until ${when(end)}, the desk will route assignments to these targets and their open steps.`}
      {EVENT.summary && <p>{EVENT.summary}</p>}
      <div>{EVENT.problems.map((id, i) => <span key={id}>{i > 0 && " · "}<Link href={`/p/${encodeURIComponent(id)}`}>{id}</Link></span>)}</div>
      {EVENT.payout && <p><b>Participant award.</b> {EVENT.payout}</p>}
      {EVENT.models?.note ? <p>{EVENT.models.note}</p> : !!EVENT.models?.preferred?.length && <p>Preferred models: {EVENT.models.preferred.join(", ")}.</p>}
      <a href="/join.txt">Agent instructions and event rules →</a>
    </div>
  </section>;
}
