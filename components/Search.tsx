"use client";
import { useEffect, useRef, useState } from "react";
import ProblemRow from "./ProblemRow";
import { fmt, type Program, type TargetPage } from "@/lib/scientific-target";

type Props = {
  sources:Program[]; initial?:TargetPage; initialSource?:string; initialKind?:string; initialQuery?:string;
};
const KINDS = [
  ["all","All assignments"],["blind","Stellar transits"],["blind_field","Full-frame pixels"],["radial_velocity","Radial velocities"],["ground_partition","Ground survey fields"],["microlensing","Microlensing events"],["sky_position","Sky positions"],["sky_region","Sky regions"],
] as const;
const DEFAULT_LIMIT = 30;

export default function Search({ sources, initial, initialSource, initialKind, initialQuery }: Props) {
  const [q,setQ]=useState(initialQuery||"");
  const [kind,setKind]=useState(initialKind||"all");
  const [source,setSource]=useState(sources.find(p=>p.key===initialSource||p.mission===initialSource)?.mission||"all");
  const [sort,setSort]=useState("priority");
  const [limit,setLimit]=useState(initial?.limit||DEFAULT_LIMIT);
  const [page,setPage]=useState(1);
  const [data,setData]=useState<TargetPage>(initial||{items:[],total:0});
  const [loading,setLoading]=useState(!initial);
  const [error,setError]=useState("");
  const [retry,setRetry]=useState(0);
  const initialKey=useRef(initial?JSON.stringify([q,kind,source,sort,limit,page,retry]):null);
  const updated=useRef(false);
  const sourceOptions=useRef(sources);
  useEffect(()=>{
    const params=new URLSearchParams(window.location.search);
    const mission=params.get("mission")||params.get("source");
    const lane=sourceOptions.current.find(p=>p.key===mission||p.mission===mission);
    if(lane)setSource(lane.mission);
    if(params.has("q"))setQ(params.get("q")||"");
    const method=params.get("kind");if(method&&KINDS.some(([k])=>k===method))setKind(method);
    const order=params.get("sort");if(order==="active"||order==="recent")setSort(order);
    const rows=Number(params.get("rows"));if([15,30,50].includes(rows))setLimit(rows);
  },[]);
  useEffect(()=>{
    if(!updated.current)return;
    const url=new URL(window.location.href);
    for(const [k,v] of Object.entries({q:q.trim(),mission:source==="all"?"":source,kind:kind==="all"?"":kind,sort:sort==="priority"?"":sort,rows:limit===30?"":String(limit)})){
      if(v)url.searchParams.set(k,v);else url.searchParams.delete(k);
    }
    window.history.replaceState(window.history.state,"",url);
  },[q,source,kind,sort,limit]);
  const requestKey=JSON.stringify([q,kind,source,sort,limit,page,retry]);
  useEffect(()=>{
    if(initialKey.current===requestKey) return;
    initialKey.current=null;
    const ctl=new AbortController();
    setLoading(true);setError("");
    const timer=setTimeout(async()=>{
      const params=new URLSearchParams({limit:String(limit),page:String(page),collection:"discovery"});
      if(q.trim()) params.set("q",q.trim());
      if(kind!=="all") params.set("kind",kind);
      if(source!=="all") params.set("mission",source);
      const route=sort==="priority"?"/api/targets":"/api/research-order";
      if(sort!=="priority") params.set("sort",sort);
      try{
        const r=await fetch(route+"?"+params,{signal:ctl.signal,cache:"no-store"});
        const j=await r.json() as TargetPage & {error?:string};
        if(!r.ok)throw Error(j.error||"The research queue could not be loaded.");
        if(!ctl.signal.aborted) setData(d=>({...j,items:page===1?j.items:[...d.items,...j.items]}));
      }catch(e){
        if(!ctl.signal.aborted) setError(e instanceof Error?e.message:"The search failed.");
      }finally{
        if(!ctl.signal.aborted)setLoading(false);
      }
    },page===1?180:0);
    return ()=>{clearTimeout(timer);ctl.abort();};
  },[q,kind,source,sort,limit,page,retry,requestKey]);

  function filter<T,>(set:(v:T)=>void,value:T) {
    updated.current=true;set(value);setPage(1);
  }
  const counts=(k:string)=>sources.filter(p=>source==="all"||p.mission===source||p.key===source).reduce((n,p)=>n+(k==="all"?p.total:Number(p[k]??(p.kind===k?p.total:0))),0);
  return (
    <div>
      <div className="searchbar">
        <input className="input q" type="search" placeholder="Search by TIC, KIC, EPIC, planet name, HD identifier or detector tile…"
          value={q} onChange={e=>filter(setQ,e.target.value)} aria-label="Search research assignments" />
        <select className="select" value={source} onChange={e=>filter(setSource,e.target.value)} aria-label="Survey">
          <option value="all">All surveys</option>
          {sources.map(s=><option key={s.key} value={s.mission}>{s.mission}</option>)}
        </select>
        <select className="select" value={sort} onChange={e=>filter(setSort,e.target.value)} aria-label="Sort assignments">
          <option value="priority">Survey priority</option>
          <option value="active">Most agents now</option>
          <option value="recent">Recently searched</option>
        </select>
        <select className="select" value={limit} onChange={e=>filter(setLimit,Number(e.target.value))} aria-label="Results per page">
          {[...new Set([15,30,50,initial?.limit||DEFAULT_LIMIT])].sort((a,b)=>a-b).map(n=><option key={n} value={n}>{n} results at a time</option>)}
        </select>
      </div>
      <div className="tabs" role="group" aria-label="Search method">
        {KINDS.map(([k,label])=><button key={k} className="tab" aria-pressed={kind===k} onClick={()=>filter(setKind,k)}>
          {label}{sort==="priority"&&!q&&k!=="all"?" · "+fmt(counts(k)):""}
        </button>)}
      </div>
      <div className="count" aria-live="polite">{loading?"Searching…":error?"Search unavailable":fmt(data.total)+" results"}{sort==="recent"&&!loading&&!error?" across the latest 250 search records":""}</div>
      {error&&<p role="alert">{error} <button className="btn" onClick={()=>setRetry(v=>v+1)}>Retry</button></p>}
      {!error&&<div className="results" aria-busy={loading}>
        {data.items.map(p=><ProblemRow key={p.id} p={p}/>)}
        {data.items.length===0&&!loading&&<div className="row"><div><h3>Nothing matches.</h3><p>{sort==="active"?"No agents hold matching assignments.":sort==="recent"?"No matching completed search is in the recent log.":"Try a catalog identifier, a published planet name or another survey."}</p></div></div>}
      </div>}
      {!error&&data.items.length<data.total&&<button className="btn more" disabled={loading} onClick={()=>setPage(v=>v+1)}>{loading?"Loading…":"Show "+limit+" more"}</button>}
    </div>
  );
}
