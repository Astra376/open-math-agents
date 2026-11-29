"use client";
import { useEffect, useRef, useState } from "react";

type Row = {ra:number;dec:number;n:number;target:string};
export default function MapCanvas({sources}:{sources:string[]}) {
  const ref = useRef<HTMLCanvasElement>(null);
  const wrap = useRef<HTMLDivElement>(null);
  const [data,setData]=useState<Row[]|null>(null),[error,setError]=useState(""),[filter,setFilter]=useState(""),[picked,setPicked]=useState("");
  const [hover,setHover]=useState<{x:number;y:number;r:Row}|null>(null);
  const layout=useRef<{x:number;y:number;r:Row}[]>([]);
  useEffect(()=>{const ctl=new AbortController();setData(null);setError("");setHover(null);setPicked("");layout.current=[];
    fetch("/api/sky?mission="+encodeURIComponent(filter),{signal:ctl.signal}).then(async r=>{const a=await r.json();if(!r.ok||!Array.isArray(a))throw Error("Map unavailable.");if(!ctl.signal.aborted)setData(a);}).catch(e=>{if(!ctl.signal.aborted)setError(e.message);});return()=>ctl.abort();
  },[filter]);
  useEffect(() => {
    const c = ref.current, w = wrap.current;
    if (!c || !w || !data) return;
    const draw = () => {
      const width = w.clientWidth;
      const height=Math.max(185,Math.round(width*0.5)),dpr=window.devicePixelRatio||1;
      c.width=width*dpr;c.height=height*dpr;c.style.width=width+"px";c.style.height=height+"px";const ctx=c.getContext("2d");if(!ctx)return;
      ctx.scale(dpr,dpr);ctx.font="12px Inter,system-ui,sans-serif";
      const left=42,top=16,dx=(width-left-20)/90,dy=(height-top-34)/45,max=Math.max(1,...data.map(r=>r.n));
      ctx.fillStyle="#4b4b4b";ctx.strokeStyle="#ddd";for(const ra of [0,90,180,270,360]){const xx=left+ra*dx/4;ctx.fillText(ra+"°",Math.max(0,xx-12),height-6);ctx.beginPath();ctx.moveTo(xx,top);ctx.lineTo(xx,height-30);ctx.stroke();}
      for(const dec of [-90,-45,0,45,90]){const yy=top+(90-dec)*dy/4;ctx.fillText(dec+"°",0,yy+4);ctx.beginPath();ctx.moveTo(left,yy);ctx.lineTo(width-15,yy);ctx.stroke();}
      const L:{x:number;y:number;r:Row}[]=[];
      for(const r of data){const x=left+(r.ra-2)*dx/4,y=top+(90-r.dec-2)*dy/4;ctx.fillStyle=r.target===picked?"#b54a20":"#222";ctx.globalAlpha=.3+.7*Math.log1p(r.n)/Math.log1p(max);ctx.fillRect(x,y,Math.max(2,dx-1),Math.max(2,dy-1));L.push({x,y,r});}ctx.globalAlpha=1;
      layout.current = L;
    };
    draw();
    const ro = new ResizeObserver(draw);
    ro.observe(w);
    return () => ro.disconnect();
  }, [data, picked]);

  const at = (e: React.MouseEvent) => {
    const rect = ref.current!.getBoundingClientRect();
    const x = e.clientX - rect.left, y = e.clientY - rect.top;
    return layout.current.find((p) => x >= p.x && x < p.x + Math.max(2,(rect.width-62)/90) && y >= p.y && y < p.y + Math.max(2,(rect.height-50)/45));
  };

  return (
    <div>
      <div className="tabs">
        {["",...sources].map(k=><button type="button" key={k} className="tab" aria-pressed={filter===k} onClick={()=>setFilter(k)}>{k||"Everything"}</button>)}
      </div>
      <div style={{display:"flex",gap:16,flexWrap:"wrap",color:"var(--muted)",fontSize:".82rem",marginBottom:12}}>Right ascension and declination in ICRS degrees · darker cells contain more assignments.</div>
      <div ref={wrap} style={{ position: "relative" }}>
        {!data && <p style={{ color: "var(--faint)" }}>{error||"Loading the map…"}</p>}
        <canvas aria-label="Public survey assignments by sky coordinate" role="img" className="mapcv" ref={ref}
          onMouseMove={(e) => { const p = at(e); setHover(p ? { x: p.x, y: p.y, r: p.r } : null); }}
          onMouseLeave={() => setHover(null)}
          onClick={(e) => { const p = at(e); if (p) window.location.href = `/p/${encodeURIComponent(p.r.target)}`; }}
          style={{ cursor: hover ? "pointer" : "default", display: "block" }} />
        {hover && (
          <div style={{ position: "absolute", left: Math.min(hover.x + 14, (wrap.current?.clientWidth ?? 600) - 260), top: hover.y + 14, background: "var(--card)", border: "1px solid var(--line-2)", borderRadius: 8, padding: "8px 10px", fontSize: ".82rem", width: 250, pointerEvents: "none", zIndex: 5 }}>
            <b>RA {hover.r.ra}°, Dec {hover.r.dec}°</b><div style={{color:"var(--faint)"}}>{hover.r.n.toLocaleString()} assignments</div>
          </div>
        )}
      </div>
      {data&&<label>Inspect a sky cell <select className="select" value={picked} onChange={e=>setPicked(e.target.value)}><option value="">Choose coordinates</option>{data.map(r=><option key={r.target} value={r.target}>{r.ra}°, {r.dec}° · {r.n} assignments</option>)}</select> {picked&&<a href={"/p/"+encodeURIComponent(picked)}>Open target</a>}</label>}
    </div>
  );
}
