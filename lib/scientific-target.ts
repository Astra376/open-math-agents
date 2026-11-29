export type AnomalyCase = {
  id: string;
  kind: string;
  status: string;
  revision: number;
  period_days?: number | null;
  epoch_archive_day: number;
  time_system: string;
  duration_hours: number;
  reason?: string;
  disposition?: string;
};
export type Program = { key: string; mission: string; total: number; kind: string; [key:string]:string|number };
export type Product = { segment: number; cadence: string; url: string; filename: string };
export type Ephemeris = { name: string; period_days?: number | null; epoch_jd?: number | null; epoch_time_standard?: string; disposition?: string; source_title?: string; source: string; source_url?: string; match?: string };
export type ScientificTarget = {
  id: string; name: string; mission: string; catalog_id: string | null; kind: string; disposition: string;
  partition?:{expected_products:number;priority_products:number;ra_min:number;ra_max:number;dec_min:number;dec_max:number};
  radius_deg?: number; ra?: number; dec?: number; sector?: number; geometry?: string; camera?: number; ccd?: number; field_x?: number; field_y?: number;
  observation_count?: number; segment_count?: number; segment_type?: string; products?: Product[]; segments?: number[];
  rv_measurements?: number; n?: number; baseline_days?: number; span_days?: number; instruments?: string[];
  source_url?: string; data_url?: string; snapshot_url?: string; magnitude?: number; magnitude_band?: string;
  priority?: { score?: number; six_hour_cdpp_ppm?: number; noise_source?: string; duty_cycle?: number; stellar_radius_solar?: number };
  catalog_matches?: {signal:string; archive:string; disposition?:string; period_days?:number; separation_arcsec?:number; exact_host_name?:boolean}[];
  vmag?: number; first_bjd?: number; last_bjd?: number;
  priority_rank?: number; selection?: string; queue_lane?: string; known_ephemerides?: Ephemeris[];
  agents?: number; aliases?: string[]; release?: string;
};
export type TargetPage = { total:number; items:ScientificTarget[]; page?:number; limit?:number };
export type Dossier = {
  target:ScientificTarget;
  anomalies?:{items:AnomalyCase[]};
  ground_progress?:{examined:number;screened:number;leads:number;insufficient:number;unavailable:number;expected_rows:number;status:string};
  agents:{ agent:string; name:string; role:string; expires:number }[];
  events:{ id:number; agent:string; name:string; kind:string; body:string; created:number }[];
  subtasks:{ id:string; title:string; state:string; name?:string; assignee?:string; outcome?:string }[];
  signals:{id:string; name:string; phase:string; period:string|number; created:number}[];
  coverage:{ id:string; name:string; outcome:string; created:number; report:Record<string,unknown> }[];
  followup:{ name:string; url:string; data_kind:string }[];
};
export const methods:Record<string,string> = {microlensing:'Microlensing event',ground_partition:'Ground survey field',sky_region:'Sky region',sky_position:'Sky position',blind:'Stellar transits',blind_field:'Full-frame pixels',radial_velocity:'Radial velocities',candidate:'Catalog candidate',positive_control:'Known planet',negative_control:'False positive'};
export const fmt=(n:number)=>n.toLocaleString('en-US');
export function describe(t:ScientificTarget) {
  if(t.kind==='microlensing') return "Time-resolved photometry of a gravitational microlensing event. Compare models of single and binary lenses on the measured source.";
  if(t.kind==='ground_partition' &&t.partition) return fmt(t.partition.expected_products)+" archived light-curve products in this field. "+fmt(t.partition.priority_products)+" have at least 1,000 measurements over at least 90 days in the archive metadata.";
  if(t.kind==='sky_region') return "Search publicly archived observations within "+t.radius_deg+" degrees of the ICRS center. Record the coordinates and association of each measured source.";
  if(t.kind==='sky_position') return "Inventory public observations at the ICRS position. Identify the source before interpreting any signal.";
  if(t.kind==='blind_field') return 'Search the calibrated image sequence for changing sources in this detector tile. Extract light curves at the measured positions.';
  if(t.kind==='radial_velocity'){
    const n=t.rv_measurements??t.n??t.observation_count, span=t.baseline_days??t.span_days;
    return [n===undefined?'Published radial velocities':fmt(n)+' velocity measurements',span==null?'':fmt(Math.round(span))+' days of baseline',t.instruments?.join(', ')].filter(Boolean).join(' · ');
  }
  if(!t.observation_count) return t.disposition;
  const count=t.segment_count ?? 0, unit=t.segment_type || 'interval';
  const signalStatus=(t.known_ephemerides?.length??0)>0?'Check indexed periods and search for an additional signal.':'Search for an unreported periodic signal.';
  return fmt(t.observation_count)+' archived light curve'+(t.observation_count===1?'':'s')+' across '+fmt(count)+' '+unit+(count===1?'':'s')+'. '+signalStatus;
}
export function safeSource(raw?:string) {
  if(!raw) return undefined;
  if(raw.startsWith('/')&&!raw.startsWith('//')&&!raw.includes('\\')) return raw;
  try { const u=new URL(raw);return ['http:','https:'].includes(u.protocol)&&!u.username&&!u.password?u.href:undefined; } catch {return undefined;}
}

export function publicReport(value: unknown): string | undefined {
  if (typeof value!=="string" || !value.startsWith("/research/") || /[\\\x00-\x1f]/.test(value)) return;
  try {
    const url=new URL(value,"https://atlas.invalid");
    if (url.origin==="https://atlas.invalid" && url.pathname.startsWith("/research/") && !/(?:\.\.|[\\?#])/.test(decodeURIComponent(url.pathname)))
      return url.pathname + url.search + url.hash;
  } catch {}
}
