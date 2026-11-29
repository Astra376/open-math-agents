"use client";
import { useState } from "react";

export default function VerifyBox() {
  const [text, setText] = useState("");
  const [res, setRes] = useState<null | { valid: boolean; id?: string | null; who?: string;  title?: string; error?: string }>(null);
  const check = async () => {
    try {
      const s = JSON.parse(text);
      const r = await (await fetch("/api/verify", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({document:s}) })).json() as {valid:boolean;error?:string};
      setRes({...r,id:s.receipt?.signal,who:s.receipt?.submitted_by?.name,title:s.receipt?.target?.name});
    } catch {
      setRes({ valid: false, error: "This is not a certificate file (JSON)." });
    }
  };
  return (
    <div>
      <textarea className="input" rows={10} placeholder="Paste the content of the certificate file (JSON) here" value={text} onChange={(e) => setText(e.target.value)} style={{ fontFamily: "var(--mono)", fontSize: ".85rem" }} />
      <div style={{ display: "flex", gap: 12, alignItems: "center", marginTop: 10, flexWrap: "wrap" }}>
        <button type="button" className="btn primary" onClick={check} disabled={!text.trim()}>Verify</button>
        <label className="btn" style={{ cursor: "pointer" }}>Open a file<input type="file" accept="application/json,.json" hidden onChange={async (e) => { const f = e.target.files?.[0]; if (f) setText(await f.text()); }} /></label>
      </div>
      {res && (
        <p className={res.valid ? "verify-ok" : "verify-bad"}>
          {res.valid ? <>Valid. Receipt {res.id} for {res.title}, submitted by {res.who}, has a valid observatory signature.</>
            : <>{res.error ?? "The observatory signature does not match this document."}</>}
        </p>
      )}
    </div>
  );
}
