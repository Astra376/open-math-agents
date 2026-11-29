import {corotAt,corotById,corotProgram} from "./corot";
import {microlensingPrograms,microlensingAt,microlensingById} from "./microlensing";
import manifestData from "../../data/discovery-summary.json";
import warmData from "../../data/discovery-samples.json";
import packedFields from "../../data/field-index.json";
import additionalSky from "../../data/field-rv-sky.json";
import { decodeHost } from "./discovery-codec.mjs";
import { fieldCount, fieldAt, fieldById, unpackFieldIndex } from "./field-index.mjs";
import type {Target} from "./types";
import { groundAt, groundById, groundPrograms } from "./ground-survey";
import {allSkyCount,allSkyMission,gridAt,gridById} from "./sky-grid";

import cls from "../../data/rv-targets.json";
import harpsIndex from "../../data/harps-index.json";
import {harpsCount,harpsAt,harpsById} from "./harps-index.mjs";
import sky from "../../data/discovery-sky.json";
const fields=unpackFieldIndex(packedFields);
const manifest:any=manifestData;
const warm:Record<string,any[][]>=warmData;
const names:Record<string,string>={tess:"TESS", kepler:"Kepler", k2:"K2", fields:"TESS full-frame",rv:"California Legacy Survey",harps:"HARPS"};
export const release=String(manifest.as_of || "2026-11-29")+"-v"+manifest.version;
const size=manifest.page_size || 256;
const packs=new Map<string,any>();
const hostId=/^(tic|kic|epic)[\s-]*(\d+)$/i;
export const programs=()=>Object.entries(names).map(([key,mission])=>({
 key,mission,total:key==="rv"?cls.length:key==="harps"?harpsCount(harpsIndex):key==="fields"?fieldCount(fields):Number(manifest.missions[key]?.hosts || 0),
 products:key==="rv"?cls.length:key==="harps"?harpsCount(harpsIndex):key==="fields"?0:Number(manifest.missions[key]?.products || 0),
 kind:key==="fields"?"blind_field":key==="rv"||key==="harps"?"radial_velocity":"blind",
})).filter(p=>p.total).concat({key:"allsky",mission:allSkyMission,kind:"sky_region",total:allSkyCount,products:0},...groundPrograms(),corotProgram,...microlensingPrograms());
export const count=()=>programs().reduce((n,p)=>n+p.total,0);

type Assets=(path:string)=>Promise<Response>;
function normalize(key:string,row:any):Target {
 const t=decodeHost(key,row,manifest) as any;
 return {...t,id:t.id.toLowerCase(),mission:names[key],catalog_id:t.catalog_id||t.name,kind:"blind",disposition:t.catalog_status?.matched ? "Search beyond indexed signals" : "Blind search for an unreported period",period_days:null,
  source_url:t.source_url || "https://archive.stsci.edu/missions-and-data",
  data_url:t.products?.[0]?.url||t.data_url, data_kind:"observations",release};
}
function radial(t:any):Target|null{if(!t)return null;return {...t,kind:"radial_velocity",period_days:null,release,known_ephemerides:t.known_ephemerides||(t.nuisance_planets||t.known_periods||[]).map((e:any)=>({name:e.name||e.signal,period_days:e.period_days,source:"Published orbital solution"})),snapshot_url:t.csv_path?"/rv-discovery/"+t.csv_path:undefined}}
const localIndexes=new Set(["fields","rv","harps","allsky","corot","kmtnet",...groundPrograms().map(p=>p.key)]);
function direct(key:string,rank:number):Target|null{if(key==="superwasp"||key==="kelt")return groundAt(key,rank);if(key==="kmtnet")return microlensingAt(key,rank);if(key==="allsky")return gridAt(rank);if(key==="rv")return radial(cls[rank]);if(key==="harps")return radial(harpsAt(harpsIndex,rank));if(key==="fields")return field(fieldAt(fields,rank));return null}
function field(t:any):Target|null {return t?{...t,kind:"blind_field",mission:names.fields,period_days:null,release}:null;}
export function createDiscovery(assets:Assets){
 async function file(path:string){
  if(packs.has(path))return packs.get(path);
  const r=await assets("/discovery/"+path);
  if(!r.ok)throw Error("Survey index unavailable: "+r.status);
  const buffer=await r.arrayBuffer();
  const bytes=new Uint8Array(buffer);
  const value=bytes[0]===31 && bytes[1]===139 ?
   await new Response(new Blob([buffer]).stream().pipeThrough(new DecompressionStream("gzip") as any)).json() : JSON.parse(new TextDecoder().decode(bytes));
  if(packs.size>=18)packs.delete(packs.keys().next().value!);
  packs.set(path,value);return value;
 }
 async function page(key:string,n:number):Promise<any[]>{
  return n===0 && warm[key]?.length?warm[key]:file(key+"/pages/"+String(n).padStart(4,"0")+".json.gz");
 }
 async function at(key:string,n:number):Promise<Target|null>{
  if(key==="corot")return corotAt(n,assets);
  if(localIndexes.has(key))return direct(key,n);
  const row=(await page(key,Math.floor(n/size)))[n%size];
  return row?normalize(key,row):null;
 }
 async function lookup(id:string):Promise<Target|null>{
  if(/^corot[ -]/i.test(id))return corotById(id,assets);
  if(/^kmt-/i.test(id))return microlensingById(id);
  if(/^(superwasp|kelt)-r/.test(id))return groundById(id);
  if(id.startsWith("allsky-"))return gridById(id);
  if(id.startsWith("harps-"))return radial(harpsById(harpsIndex,id));
  const normal=(s:string)=>s.replace(/[^a-z0-9]/gi,"").toLowerCase();
  if(!hostId.test(id)&&!id.startsWith("tess-ffi")&&!id.startsWith("cls-")){
    const key=normal(id),i=harpsIndex.rows.findIndex((r:any[])=>normal(r[1])===key);
    if(i>=0)return radial(harpsAt(harpsIndex,i));
  }
  if(id.startsWith("cls-")||/^HD /i.test(id)){const t=cls.find(t=>t.id===id||t.catalog_id.toLowerCase()===id.toLowerCase());if(t)return radial(t)}
  if(id.startsWith("tess-ffi-"))return field(fieldById(fields,id));
  const match=id.match(hostId); if(!match)return null;
  const key=({tic:"tess",epic:"k2",kic:"kepler"} as Record<string,string>)[match[1].toLowerCase()];
  if(!manifest.missions[key])return null;
  const canonical=match[1].toLowerCase()+"-"+String(Number(match[2]));
  for(const row of warm[key]||[]){if(String(row[0])===String(Number(match[2]))){const t=normalize(key,row);if(t.id===canonical)return t}}
  const rank=(await file(key+"/lookup/"+(Number(match[2])%256).toString(16).padStart(2,"0")+".json.gz"))[String(Number(match[2]))];
  if(rank==null)return null;
  const t=await at(key,rank);
  return t?.id===canonical?t:null;
 }
 async function list(mission:string,kind:string,q:string,skip:number,limit:number,includeGrid=true,includeGround=true){
  const available=programs().filter(p=>(includeGround||p.kind!=="ground_partition")&&(includeGrid||p.key!=="allsky")&&(!mission||mission.toLowerCase()===p.mission.toLowerCase()||mission===p.key)&&(!kind||p.kind===kind));
  const query=q.trim().toLowerCase();
  if(!available.length)return {items:[],total:0};
  if(query && !available.some(p=>p.mission.toLowerCase()===query)){
   let candidates:string[]=/^\d+$/.test(query)?["tic-","kic-","epic-","corot-"].map(x=>x+query):[query];
   if(available.some(p=>p.kind!=="ground_partition")&&!hostId.test(query)&&!query.startsWith("tess-ffi-")&&!/^corot[ -]/.test(query)&&!query.startsWith("kmt-")&&!query.startsWith("allsky-")&&!/^(superwasp|kelt)-r/.test(query)&&!/^\d+$/.test(query)){const aliases=await file("aliases.json.gz");candidates=[query,...(aliases[query]||[])];}
   const targets=await Promise.all(candidates.map(lookup));
   const matches=targets.filter((t):t is Target=>!!t&&available.some(p=>p.mission===t.mission));return {items:matches.slice(skip,skip+limit),total:matches.length};
  }
  const lanes=available.filter(p=>!query||p.mission.toLowerCase()===query);
  const total=lanes.reduce((n,p)=>n+p.total,0);
  // Interleave per-survey ranks. Binary search the rank to keep deep pagination bounded.
  const preceding=(rank:number)=>lanes.reduce((n,p)=>n+Math.min(p.total,rank),0);
  let lo=0,hi=Math.max(0,...lanes.map(p=>p.total));
  while(lo<hi){const mid=Math.ceil((lo+hi)/2);if(preceding(mid)<=skip)lo=mid;else hi=mid-1}
  let offset=preceding(lo);const positions:{key:string,rank:number}[]=[];
  for(let rank=lo;offset<total&&positions.length<limit;rank++){
   for(const p of lanes)if(rank<p.total){if(offset++>=skip && positions.length<limit)positions.push({key:p.key,rank})}
  }
  // Read each page once, including when a query crosses a page boundary.
  const byKey=new Map<string,any[]>();
  for(const {key,rank} of positions){const i=Math.floor(rank/size),k=key+i;if(!localIndexes.has(key)&&!byKey.has(k))byKey.set(k,await page(key,i))}
  const items=(await Promise.all(positions.map(({key,rank})=>key==="corot"?corotAt(rank,assets):localIndexes.has(key)?direct(key,rank):normalize(key,byKey.get(key+Math.floor(rank/size))![rank%size])))).filter((t):t is Target=>!!t);
  return {total,items};
 }
 return {lookup,list};
}
export const surveyManifest=manifest;
export function surveySky(mission:string){const cells=new Map<string,any>();for(const [key,rows] of Object.entries({...sky,...additionalSky})){if(mission&&mission!==names[key])continue;for(const t of rows){const id=t.ra+"/"+t.dec;const prev=cells.get(id);if(prev)prev.n+=t.n;else cells.set(id,{...t})}}return [...cells.values()];}
