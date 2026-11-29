// Pure decoder shared by the agent API, browser and offline inspection tools.
const prefixes = { tess: 'TIC', kepler: 'KIC', k2: 'EPIC' };
const segments = { tess: 'sector', kepler: 'quarter', k2: 'campaign' };
const sourceNames = {
  ps: 'NASA Exoplanet Archive Planetary Systems',
  toi: 'TESS Objects of Interest',
  koi: 'Cumulative Kepler Objects of Interest',
  k2: 'K2 Planets and Candidates',
  tce: 'Kepler DR25 Threshold-Crossing Events',
  tess_tce: 'TESS SPOC Threshold-Crossing Events',
};
const sourceHome = {
  ps:'https://exoplanetarchive.ipac.caltech.edu/overview/',
  toi:'https://exoplanetarchive.ipac.caltech.edu/docs/API_TOI_columns.html',
  koi:'https://exoplanetarchive.ipac.caltech.edu/docs/API_kepcandidate_columns.html',
  k2:'https://exoplanetarchive.ipac.caltech.edu/docs/API_k2pandc_columns.html',
  tce:'https://exoplanetarchive.ipac.caltech.edu/docs/API_tce_columns.html',
  tess_tce:'https://archive.stsci.edu/missions/tess/catalogs/tce/',
};

function productForHost(id, template) {
  const [segment, cadence, pattern] = template;
  const p9 = String(id).padStart(9,'0');
  const entries = { p16:String(id).padStart(16,'0'), p9, p4:p9.slice(0,4), k2a:p9.slice(0,4)+'00000', k2b:p9.slice(4,6)+'000' };
  const uri = pattern.replace(/\{(p16|p9|p4|k2a|k2b)\}/g,(_,key)=>entries[key]);
  const url = uri.startsWith('https://') ? uri : 'https://mast.stsci.edu/api/v0.1/Download/file/?uri='+uri;
  return {segment,cadence,uri,url,filename:uri.slice(uri.lastIndexOf('/')+1)};
}

export function decodeHost(missionKey,row,manifest) {
  const mission = String(missionKey).toLowerCase();
  const [uid,ra,dec,magnitude,productIds,events,measurements,score] = row;
  const data = manifest.missions[mission];
  const products = productIds.map(i=>productForHost(uid,data.templates[i]));
  const observed = [...new Set(products.map(p=>p.segment))].sort((a,b)=>a-b);
  const known = events.map(([source,name,disposition,period,epoch,duration,standard,match])=>({
    source, source_title:sourceNames[source], source_url:source==='ps'?sourceHome.ps+encodeURIComponent(name):sourceHome[source],
    name, disposition, period_days:period, epoch_jd:epoch, epoch_time_standard:source==='toi'?'BJD':standard,
    epoch_bjd_tdb:source!=='toi' && /^BJD[-_]TDB$/i.test(standard)?epoch:null, duration_hours:duration, match,
  }));
  const sixHourCDPP = measurements[0] ?? null;
  const aliases = [...new Set(known.filter(k=>k.match==='id' && !['tce','tess_tce'].includes(k.source)).flatMap(k=>k.name.split(' / ')))];
  return {
    id:prefixes[mission].toLowerCase()+'-'+uid, name:prefixes[mission]+' '+uid, mission, ra, dec, magnitude,
    magnitude_band:mission==='tess'?'TESS T':'Kepler Kp', aliases,
    observation_count:products.length, segment_count:observed.length, segments:observed, segment_type:segments[mission],
    products, known_ephemerides:known,
    priority:{
      score, six_hour_cdpp_ppm:sixHourCDPP, noise_source:sixHourCDPP==null?null:mission==='tess'?'Median single-sector SPOC RRMS CDPP':mission==='kepler'?'DR25 stellar RRMS CDPP':'Median K2 KLC CDPP',
      duty_cycle:measurements[1]??null, stellar_radius_solar:measurements[2]??null,
      photometric_basis:sixHourCDPP!=null?'measured_cdpp':magnitude!=null?'magnitude_proxy':'coverage_only',
    },
    catalog_status:{
      as_of:manifest.as_of, matched:known.length>0, exact_id_events:known.filter(s=>s.match==='id').length,
      positional_events:known.filter(s=>s.match==='within_2_arcsec').length,
      radius_arcsec:manifest.catalog_match_radius_arcsec,
      sources:['ps','toi','koi','k2','tce',...(mission==='tess'?['tess_tce']:[])],
      interpretation:known.length?'Review catalog events, check aliases and search for additional distinct signals.':'No matched event in the indexed snapshots. Recheck current archives and literature for any periodic signal.',
    },
  };
}

export function parseHostId(input) {
  const m=/^(tic|kic|epic)[ -]?(\d+)$/i.exec(String(input).trim());
  if (!m) return null;
  const uid=Number(m[2]); if (!Number.isSafeInteger(uid)||uid<1) return null;
  const mission={tic:'tess',kic:'kepler',epic:'k2'}[m[1].toLowerCase()];
  return {mission,uid,bucket:(uid%256).toString(16).padStart(2,'0')};
}
