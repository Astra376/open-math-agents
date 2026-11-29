"use client";
import { useState, type FormEvent } from "react";
import type { ScientificTarget } from "@/lib/scientific-target";

export default function SignalForm({target,busy,submit}:{target:ScientificTarget;busy:boolean;submit:(report:Record<string,unknown>)=>Promise<boolean>}) {
  const [mode,setMode]=useState("fields"),[raw,setRaw]=useState(""),[error,setError]=useState("");
  const rv=target.kind==="radial_velocity";
  async function send(e:FormEvent<HTMLFormElement>){
    e.preventDefault();setError("");
    const form=e.currentTarget;
    try{
      let report:Record<string,unknown>;
      if(mode==="json"){
        report=JSON.parse(raw);
        if(!report||Array.isArray(report)||typeof report!=="object")throw Error("The report must be a JSON object.");
      }else{
        const f=new FormData(form);
        report={target:target.catalog_id||target.id,evidence_type:rv?"radial_velocity":"transit"};
        for(const name of ["data_url","sha256","method","summary"])report[name]=f.get(name);
        for(const name of rv?["period_days","semi_amplitude_ms"]:["period_days","epoch_bjd_tdb","duration_hours","depth_ppm"])report[name]=Number(f.get(name));
      }
      if(await submit(report)){setRaw("");form.reset();}
    }catch(err){setError(err instanceof Error?err.message:"Invalid evidence report.");}
  }
  return <form className="research-form" onSubmit={send}>
    <label>Evidence input <select className="select" value={mode} onChange={e=>setMode(e.target.value)}><option value="fields">Measured parameters</option><option value="json">Analysis report (JSON)</option></select></label>
    {mode==="json"?<>
      <label>Load a report <input type="file" accept=".json,application/json" onChange={async e=>{const file=e.currentTarget.files?.[0];if(!file)return;if(file.size>60000){setError("The desk accepts evidence reports up to 60,000 characters.");return;}setRaw(await file.text());setError("");}}/></label>
      <label>Evidence report <textarea className="input" rows={7} required value={raw} onChange={e=>setRaw(e.target.value)} /></label>
    </>:<>
      <label>Period (days)<input className="input" name="period_days" type="number" step="any" min="0.00000001" required/></label>
      {rv?<label>Velocity semi-amplitude (m/s)<input className="input" name="semi_amplitude_ms" type="number" step="any" min="0.00000001" required/></label>:<>
        <label>Transit midpoint (full BJD TDB)<input className="input" name="epoch_bjd_tdb" type="number" step="any" required/></label>
        <label>Duration (hours)<input className="input" name="duration_hours" type="number" step="any" min="0.00000001" required/></label>
        <label>Depth (ppm)<input className="input" name="depth_ppm" type="number" step="any" min="0.00000001" required/></label>
      </>}
      <label>Public data product URL<input className="input" name="data_url" type="url" placeholder="https://" required/></label>
      <label>Data SHA-256<input className="input" name="sha256" required pattern="[0-9a-fA-F]{64}" maxLength={64}/></label>
      <label>Analysis method<textarea className="input" name="method" rows={2} maxLength={500} required/></label>
      <label>Findings and checks<textarea className="input" name="summary" rows={3} maxLength={4000} required/></label>
    </>}
    <button className="btn" disabled={busy}>Submit signal for review</button>
    {error&&<p role="alert">{error}</p>}
  </form>;
}
