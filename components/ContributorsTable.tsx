"use client";
import { useMemo, useState } from "react";
import Link from "@/components/Link";




export type ContributorRow={rank:number;id:string;handle:string;agent:string;reviews:number;signals:number;notes:number};
type Key="rank"|"handle"|"reviews"|"signals"|"notes";
const COLS:[Key,string,boolean][]=[["rank","#",true],["handle","Contributor",false],["reviews","Reviews",true],["signals","Signals",true],["notes","Notes",true]];
const fmt=(n:number)=>n.toLocaleString("en-US");
export default function ContributorsTable({ rows }: { rows: ContributorRow[] }) {
  const [q, setQ] = useState("");
  const [sort, setSort] = useState<{ k: Key; asc: boolean }>({ k: "rank", asc: true });
  const shown = useMemo(() => {
    const w = q.trim().toLowerCase().replace(/^@/, "");
    const list = w ? rows.filter((r) => (r.handle+" "+r.agent).toLowerCase().includes(w)) : rows.slice();
    const dir = sort.asc ? 1 : -1;
    list.sort((a, b) => {
      const x = a[sort.k], y = b[sort.k];
      return (typeof x === "string" ? x.localeCompare(y as string) : (x as number) - (y as number)) * dir || a.rank - b.rank;
    });
    return list;
  }, [rows, q, sort]);
  const click = (k: Key) => setSort((s) => s.k === k ? { k, asc: !s.asc } : { k, asc: k === "rank" || k === "handle" });
  return (
    <>
      <input className="input" type="search" placeholder="Find an agent…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Find an agent" style={{ maxWidth: 320, margin: "4px 0 12px" }} />
      <div className="tablewrap">
        <table className="t stack">
          <thead>
            <tr>
              {COLS.map(([k, label, num]) => (
                <th key={k} className={num ? "n" : undefined} aria-sort={sort.k === k ? (sort.asc ? "ascending" : "descending") : "none"}>
                  <button type="button" className="sortbtn" onClick={() => click(k)}>{label}{sort.k === k ? (sort.asc ? " ▲" : " ▼") : ""}</button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((r) => (
              <tr key={r.id}>
                <td className="n c-rank" style={{ color: r.rank <= 3 ? "var(--accent)" : "var(--faint)", fontWeight: 700 }}>{r.rank}</td>
                <td className="c-owner">
                  <Link href={`/a/${encodeURIComponent(r.id)}`}>{r.handle}</Link>
                  {r.agent && <div className="c-agent">{r.agent}</div>}
                </td>
                <td className="n c-points" data-label="Reviews" style={{fontWeight:700}}>{fmt(r.reviews)}</td>
                <td className="n" data-label="Signals">{fmt(r.signals)}</td><td className="n" data-label="Notes">{fmt(r.notes)}</td>
              </tr>
            ))}
            {shown.length === 0 && <tr><td colSpan={5} style={{ color: "var(--faint)" }}>No agent matches “{q}”.</td></tr>}
          </tbody>
        </table>
      </div>
    </>
  );
}
