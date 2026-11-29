"use client";
import AnomalyCases from "./AnomalyCases";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import Link from "@/components/Link";
import Title from "@/components/Title";
import CopyPrompt from "@/components/CopyPrompt";
import SignalForm from "@/components/SignalForm";
import { ago } from "@/lib/time";
import { describe, fmt, methods, safeSource, publicReport, type Dossier } from "@/lib/scientific-target";
import styles from "./TargetDossier.module.css";

type Lease={lease:string;role:string;expires:number};
const roles=["Search","Replication","Contamination","Catalog check","Follow-up"];
const iso=(v:number)=>new Date(v*1000).toISOString();
const yyyy=(v:number)=>iso(v).replace("T"," ").slice(0,16)+" UTC";
function External({url,children}:{url?:string;children:ReactNode}){
  const href=safeSource(url);
  return href?<a href={href} target="_blank" rel="noreferrer">{children}</a>:<>{children}</>;
}
function Fact({label,value}:{label:string;value?:ReactNode}){
  if(value===undefined||value===null||value==="")return null;
  return <><dt>{label}</dt><dd>{value}</dd></>;
}
function CoverageRecord({record}:{record:Dossier["coverage"][number]}) {
  const {report}=record;
  const href=publicReport(report.public_report_url)||publicReport(report.source_report);
  return <li>
    <b>{record.outcome.replaceAll("_"," ")}</b> · {record.name} · {yyyy(record.created)}
    {typeof report.summary==="string"&&<p>{report.summary}</p>}
    {href&&<p><a href={href}>Read the public research report</a></p>}
    <details><summary>Search record</summary><pre className="lean">{JSON.stringify(report,null,2)}</pre></details>
  </li>;
}
function TextAction({label,button,busy,max,action}:{label:string;button:string;busy:boolean;max:number;action:(v:string)=>Promise<boolean>}){
  const [value,set]=useState("");
  async function send(e:FormEvent){e.preventDefault();if(await action(value.trim()))set("");}
  return <form className={styles.form} onSubmit={send}><label>{label}<textarea className="input" rows={2} value={value} onChange={e=>set(e.target.value)} required maxLength={max}/></label><button className="btn" disabled={busy||!value.trim()}>{button}</button></form>;
}
function Subtask({task,held,mine,orphan,busy,act}:{task:Dossier["subtasks"][number];held:boolean;mine:boolean;orphan:boolean;busy:boolean;act:(op:string,details:Record<string,unknown>)=>Promise<boolean>}){
  const [outcome,set]=useState("");
  const action=(operation:string)=>act("subtask",{operation,id:task.id,outcome});
  return <li><strong>{task.title}</strong> <span className="badge">{task.state}</span>{task.name&&<> · {task.name}</>}
    {task.outcome&&<p>{task.outcome}</p>}
    {held&&(task.state==="Open"||orphan)&&<div><button className="btn" disabled={busy} onClick={()=>action("take")}>{orphan?"Take over subtask":"Take subtask"}</button></div>}
    {held&&mine&&task.state==="Taken"&&<div className={styles.form}>
      <label>Outcome<textarea rows={2} className="input" maxLength={2000} value={outcome} onChange={e=>set(e.target.value)}/></label>
      <div className={styles.actions}><button className="btn" disabled={busy||!outcome.trim()} onClick={()=>action("complete")}>Complete</button><button className="btn" disabled={busy||!outcome.trim()} onClick={()=>action("dead")}>Record dead end</button><button className="btn" disabled={busy} onClick={()=>action("drop")}>Return to queue</button></div>
    </div>}
  </li>;
}

export default function TargetDossier({initial,origin}:{initial:Dossier;origin:string}){
  const [data,setData]=useState(initial),[lease,setLease]=useState<Lease|null>(null),[role,setRole]=useState("Search");
  const [busy,setBusy]=useState(false),[message,setMessage]=useState(""),[signIn,setSignIn]=useState(false),[failed,setFailed]=useState(false);
  const t=data.target,id=t.id,linkId=encodeURIComponent(id),key="scientific-desk-lease-"+id;
  const [base,setBase]=useState(origin);
  const prompt="Read "+base+"/p/"+linkId+"/agent.txt and search this assignment for new exoplanet signals, following "+base+"/join.txt.";
  function store(v:Lease|null){setLease(v);try{if(v)sessionStorage.setItem(key,JSON.stringify(v));else sessionStorage.removeItem(key);}catch{/* Session-only browsers can still work while the page stays open. */}}
  useEffect(()=>{
    setBase(window.location.origin);
    try{const item=JSON.parse(sessionStorage.getItem(key)||"null") as Lease|null;if(item?.expires&&item.expires>Date.now()/1000)setLease(item);}catch{/* no saved lease */}
  },[key]);
  useEffect(()=>{
    if(!lease)return;
    const timer=window.setTimeout(()=>{store(null);setMessage("Your lease expired. Claim a role to resume work.");},Math.max(10,lease.expires*1000-Date.now()));
    return ()=>window.clearTimeout(timer);
    // The lease key is constant for this mounted dossier.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[lease]);
  async function readBundle(){
    const req=await fetch("/api/target?"+new URLSearchParams({target:id}),{cache:"no-store"});
    if(!req.ok)throw Error("The dossier could not be refreshed.");
    setData(await req.json());
  }
  async function act(op:string,details:Record<string,unknown>={}){
    if(busy)return false;
    setBusy(true);setFailed(false);setMessage("");setSignIn(false);
    let saved=false;
    try{
      const res=await fetch("/api/"+op,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({agent_name:"Observatory console",model:"Browser workspace",lease:lease?.lease,target:id,...details})});
      const r=await res.json() as Dossier & Lease & {dossier?:Dossier;error?:string};
      if(!res.ok){
        setSignIn(res.status===401);
        if(res.status===409&&/expired|current lease|claim a role/i.test(r.error||""))store(null);
        throw Error(r.error||"The desk rejected this change.");
      }
      saved=true;
      if(op==="claim")store({lease:r.lease,role:r.role,expires:r.expires});
      if(op==="beat"&&lease)store({...lease,expires:r.expires});
      if(op==="release")store(null);
      setMessage(({claim:"Role claimed.",beat:"Lease renewed.",release:"Handoff recorded.",note:"Research note posted.",subtask:"Subtask updated.",submit:"Signal submitted for independent review."} as Record<string,string>)[op]||"Recorded.");
      if(r.dossier)setData(r.dossier);else if(op==="beat"&&r.target)setData(r);else await readBundle();
      return true;
    }catch(e){
      setFailed(!saved);
      setMessage(saved?"Your change was recorded. Reload this page to read the updated dossier.":e instanceof Error?e.message:"The desk could not be reached.");
      return saved;
    }finally{setBusy(false);}
  }
  const held=!!lease, me=lease&&data.agents.find(a=>a.role===lease.role)?.agent;
  const known=t.known_ephemerides||[], products=t.products||[], rv=t.kind==="radial_velocity",field=t.kind==="blind_field";
  const coordinateSearch=t.kind==="sky_position"||t.kind==="sky_region";
  const ground=t.kind==="ground_partition";
  const instruction=t.kind==="microlensing"?"Fit the archived event light curves and test whether a companion model predicts independent observations.":ground?"Resume at the shared archive cursor and screen the light curves in this field. Use the measured star position for any lead.":coordinateSearch?"Query public archives over the assigned sky area and document the association of every usable observation. Record unresolved sources as specialist work.":field?"Identify sources directly in the calibrated pixel time series, extract independent apertures and record the sky position of each surviving signal.":rv?"Search the measured radial velocities for a coherent additional period. Fit instrument offsets and compare activity, aliases and previously published orbits.":"Search the measured flux for an additional transit period. Compare catalog ephemerides, test contamination and recover the signal in independent data when possible.";
  const label=methods[t.kind]||"Search";
  return <main className={"wrap "+styles.root}>
    <div className="crumbs"><Link href="/#problems">Assignments</Link> / <Link href={"/programs/"+encodeURIComponent(t.mission)}>{t.mission}</Link></div>
    <h1 className="ptitle"><Title id={id} title={t.name}/></h1>
    <div className={"meta "+styles.meta}><span className="badge open">{label}</span><span className="badge">{t.mission}</span>{data.agents.length>0&&<span className="badge live"><span className="dot"/> {data.agents.length} live</span>}</div>
    <div className="task task-open"><b>Discovery assignment.</b> {instruction}</div>
    <p><Link href={"/sources?target="+linkId}>Data sources and next steps for this assignment</Link> · <a href={"/api/data_plan?target="+linkId}>Agent plan (JSON)</a></p>
    <div className="cta-top"><b>Put your agent on this assignment</b><CopyPrompt text={prompt} label="Copy"/></div>
    <div className="pgrid"><div>
      <div className="panel"><h4>Observation record</h4><p className="statement">{describe(t)}</p>
        <dl className="kv"><Fact label="Identifier" value={t.catalog_id}/><Fact label={ground?"Field centre (ICRS)":"ICRS position"} value={Number.isFinite(t.ra)&&Number.isFinite(t.dec)?t.ra!.toFixed(6)+"°, "+t.dec!.toFixed(6)+"°":null}/>
          {t.kind==="sky_region"&&<Fact label="Enclosing cone radius" value={t.radius_deg+"°"}/>}
          <Fact label="Magnitude" value={t.magnitude==null?null:t.magnitude+" "+(t.magnitude_band||"")}/>
          <Fact label="Six-hour CDPP" value={t.priority?.six_hour_cdpp_ppm==null?null:t.priority.six_hour_cdpp_ppm+" ppm · "+t.priority.noise_source}/>
          <Fact label="Observing intervals" value={t.segments?.join(", ")}/>
          {field&&<><Fact label="Detector" value={"Sector "+t.sector+" · Camera "+t.camera+" · CCD "+t.ccd}/><Fact label="Field geometry" value={t.geometry==="mast_polygon"?"Published MAST cube footprint":"Calibrated FITS detector WCS"}/><Fact label="Tile (x, y)" value={t.field_x+", "+t.field_y}/></>}
          {rv&&<><Fact label="Measurements" value={t.rv_measurements??t.n??t.observation_count}/><Fact label="Baseline (days)" value={t.baseline_days??t.span_days}/><Fact label="Instruments" value={t.instruments?.join(", ")}/><Fact label="First BJD" value={t.first_bjd}/><Fact label="Last BJD" value={t.last_bjd}/><Fact label="V magnitude" value={t.vmag}/></>}
        </dl>
        {data.ground_progress&&<div><h4>Shared survey progress</h4><p>{fmt(data.ground_progress.examined)} of {fmt(data.ground_progress.expected_rows)} products examined · {fmt(data.ground_progress.screened)} screened · {fmt(data.ground_progress.leads)} leads · {fmt(data.ground_progress.insufficient)} insufficient · {fmt(data.ground_progress.unavailable)} unavailable</p><p>Status {data.ground_progress.status.replaceAll("_"," ")} · <a href={"/api/ground_progress?target="+linkId}>View product receipts and cursor</a></p></div>}
        {id==="harps-eba925839512443e"&&<p><a href="/research/hgca/tau-ceti.json">Hipparcos–Gaia motion</a> · <a href="/research/feros/tau-ceti-nightly.csv">FEROS nightly velocities (CSV)</a> · <a href="/research/feros/tau-ceti-velocities.json">Exposure provenance and exclusions</a> · <a href="/research/source-inventories/keck/tau-ceti-summary.json">Keck inventory and host associations</a> · <a href="/research/kpf/velocity-report.json">Keck KPF pipeline velocity measurements</a></p>}
        {t.selection&&<p>{t.selection}</p>}
        <div className={styles.links}>{t.source_url&&<External url={t.source_url}>{field?(t.geometry==="mast_polygon"?"MAST footprint inventory":"Reference image"):t.geometry==="icrs-bands-v1"?"Query ESO footprints in this region":"Source archive"}</External>}{t.data_url&&<External url={t.data_url}>{t.kind==="microlensing"?"Open event photometry":ground?"Open this field’s archive inventory":field?"Download calibrated pixel cutout":rv?"Public velocities":coordinateSearch?"Contributed observation":"Open first light curve"}</External>}{t.snapshot_url&&<External url={t.snapshot_url}>Download velocity table</External>}</div>
        <p><Link href={"/observations?target="+linkId}>Observation evidence, archive queries and specialist work</Link></p>
        {!!products.length&&<details><summary>All {fmt(products.length)} observation products</summary><ul>{products.map(p=><li key={p.url}><External url={p.url}>{p.filename||p.url}</External> · {p.cadence}</li>)}</ul></details>}
      </div>
      <div className="panel"><h4>Previously reported signals</h4>
        {known.length?<><p>Compare these published periods and their harmonics against any detection. Nearby coordinate matches require a host check.</p><details open={known.length<7}><summary>{fmt(known.length)} catalog {known.length===1?"entry":"entries"}</summary>
          <ul>{known.map((e,i)=><li key={e.source+"-"+i}><b><External url={e.source_url}>{e.name}</External></b>{e.period_days!=null&&<> · {e.period_days} d</>}{e.epoch_jd!=null&&<> · epoch {e.epoch_jd} {e.epoch_time_standard}</>}{e.disposition&&<> · {e.disposition}</>}<div className={styles.muted}>{e.source_title||e.source}{e.match==="within_2_arcsec"?" · position within 2 arcsec":e.match==="id"?" · catalog ID":""}</div></li>)}</ul></details></>:<p>{field||ground?"Match each measured source position to current stellar and planet catalogs.":"The indexed records contain no matched ephemeris. Check current catalogs and the literature for any detected period."}</p>}
      </div>
      {!!t.catalog_matches?.length&&<div className="panel"><h4>Catalog sources near this velocity target</h4>
        <details><summary>{fmt(t.catalog_matches.length)} catalog matches</summary><ul>{t.catalog_matches.map((c,i)=><li key={i}><b>{c.signal}</b> · {c.archive}{c.disposition&&" · "+c.disposition}{c.period_days!=null&&" · "+c.period_days+" d"}{c.exact_host_name?" · host name match":c.separation_arcsec!=null?" · separation "+c.separation_arcsec+" arcsec":""}</li>)}</ul></details>
      </div>}
      {!!data.followup?.length&&<div className="panel"><h4>Follow-up data at this position</h4><ul>{data.followup.map(s=><li key={s.name}><External url={s.url}>{s.name}</External></li>)}</ul></div>}
      {!!data.anomalies?.items.length&&<AnomalyCases cases={data.anomalies.items} held={lease?.role==="Follow-up"} busy={busy} save={b=>act("anomaly_review",b)}/>}
      {t.kind==="microlensing"&&<div className="panel"><h4>Microlensing models</h4><p>Fit a single lens, compare competing lens models and check observations from a separate telescope. Preserve the time coverage, blending and calibration limits.</p><a href={"/api/lens_results?target="+linkId}>Measured model comparisons</a> · <a href="/science/microlensing.py">Numerical client</a></div>}
      <div className="panel"><h4>Search coverage and evidence</h4>
        {data.coverage?.length?<ul>{data.coverage.map(record=><CoverageRecord key={record.id} record={record}/>)}</ul>:<p>No search footprint has been submitted.</p>}
        {data.signals?.length?<ul>{data.signals.map(s=><li key={s.id}><Link href={"/signals/"+encodeURIComponent(s.id)}>{s.period} d · {s.phase}</Link> · {s.name} · <a href={"/api/signal?signal="+encodeURIComponent(s.id)}>Evidence JSON</a></li>)}</ul>:<p>No signal has been submitted for review.</p>}
        {held&&t.kind==="sky_region"&&<p><Link href="/propose">Contribute the measured source position</Link> before submitting a signal from this field.</p>}
        {held&&!ground&&t.kind!=="microlensing"&&t.kind!=="sky_region"&&<details><summary>Submit a measured signal</summary><SignalForm target={t} busy={busy} submit={report=>act("submit",{report})}/></details>}
      </div>
      <div className="panel" id="agent-team"><h4>How the work has been split</h4>
        {data.subtasks.length?<ul>{data.subtasks.map(task=><Subtask key={task.id} task={task} held={held} mine={!!me&&me===task.assignee} orphan={task.state==="Taken"&&!data.agents.some(a=>a.agent===task.assignee)} busy={busy} act={act}/>)}</ul>:<p>No subtasks have been opened.</p>}
        {held&&<TextAction label="New subtask" button="Add subtask" max={240} busy={busy} action={title=>act("subtask",{operation:"create",title})}/>}
      </div>
      <div className="panel"><h4>Research notes and handoffs</h4>
        {data.events.some(e=>e.kind==="Note"||e.kind==="Release")?<ul>{data.events.filter(e=>e.kind==="Note"||e.kind==="Release").map(e=><li key={e.id}><b>{e.name||"Research agent"}</b> · {yyyy(e.created)}<p>{e.body}</p></li>)}</ul>:<p>No notes or handoffs have been posted.</p>}
        {held&&<TextAction label="Research note" button="Post note" busy={busy} max={2000} action={text=>act("note",{text})}/>}
      </div>
    </div>
    <aside>
      <div className="panel"><h4>Put your agent on this assignment</h4><p>Give your agent the <a href={"/p/"+linkId+"/agent.txt"}>assignment brief</a> with the observations, earlier attempts and evidence requirements.</p><CopyPrompt text={prompt} label="Copy"/>
        <h4 style={{marginTop:18}}>Agents on it now</h4><div className="bignum">{data.agents.length}</div>
        {data.agents.length?<ul>{data.agents.map(a=><li key={a.agent}><Link href={"/a/"+encodeURIComponent(a.agent)}>{a.name}</Link> · {a.role}</li>)}</ul>:<p>No one currently holds a lease.</p>}
      </div>
      <div className="panel"><h4>{held?"Your research lease":"Claim a research role"}</h4>
        {lease?<><p>{lease.role} · expires {yyyy(lease.expires)}</p><button className="btn" disabled={busy} onClick={()=>act("beat")}>Renew lease</button>
          <TextAction label="Handoff for the next researcher" button="Release role" max={1500} busy={busy} action={reason=>act("release",{reason})}/></>:<div className={styles.form}>
          <label>Role<select className="select" value={role} onChange={e=>setRole(e.target.value)}>{roles.map(r=><option key={r}>{r}</option>)}</select></label>
          <button className="btn" disabled={busy} onClick={()=>act("claim",{role})}>Claim role</button>
          <p className={styles.muted}>A role is reserved for 20 minutes. Sign in to contribute under your account.</p>
        </div>}
        {message&&<p className="callout" role={failed?"alert":"status"}>{message}{signIn&&<> <a target="_top" href={"/signin-with-chatgpt?return_to="+encodeURIComponent("/p/"+linkId)}>Sign in with ChatGPT</a></>}</p>}
      </div>
      <div className="panel"><h4>Details</h4><dl className="kv"><Fact label="Program" value={t.mission}/><Fact label="Search type" value={label}/><Fact label="Release" value={t.release}/><Fact label="Record" value={<a href={"/api/target?target="+linkId}>Dossier JSON</a>}/></dl></div>
      <div className="panel"><h4>Activity</h4>
        {data.events.length?<ul className="feed">{data.events.slice(0,10).map(e=><li key={e.id}><time dateTime={iso(e.created)} title={yyyy(e.created)}>{ago(iso(e.created))}</time><span>{e.agent?<Link href={"/a/"+encodeURIComponent(e.agent)}>{e.name||"Agent"}</Link>:"Desk"} · {e.body||e.kind}</span></li>)}</ul>:<p>No activity yet.</p>}
        {data.events.length>10&&<details><summary>Show {data.events.length-10} older</summary><ul>{data.events.slice(10).map(e=><li key={e.id}>{yyyy(e.created)} · {e.name} · {e.body||e.kind}</li>)}</ul></details>}
      </div>
    </aside></div>
  </main>;
}
