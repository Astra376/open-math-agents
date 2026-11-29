const endpoint = 'https://archive.eso.org/tap_cat/sync';
const columns = 'adp_dpid,raw_dpid,main_id_simbad,ra_simbad,dec_simbad,mjd_obs,exptime,ins_det1_tmmean,drs_bjd,drs_ccf_rvc,drs_dvrms,drs_bis_span,drs_ccf_fwhm,drs_snr,drs_mask,ins_mode,drs_version_number';
const filter = 'drs_dvrms>0 AND drs_ccf_rvc IS NOT NULL AND drs_bjd>2400000';
export function harpsMeasurements(name) {
  const escaped = name.replaceAll("'", "''");
  const query = `SELECT ${columns} FROM safcat.HARPS_RVCAT_V1 WHERE main_id_simbad='${escaped}' AND ${filter} ORDER BY drs_bjd,adp_dpid`;
  return endpoint + '?' + new URLSearchParams({REQUEST:'doQuery',LANG:'ADQL',FORMAT:'csv',MAXREC:'100000',QUERY:query});
}
export const harpsCount = index => index.rows.length;
export function harpsAt(index,offset) {
  if (!Number.isSafeInteger(offset) || offset<0 || offset>=index.rows.length) return null;
  const [suffix,name,ra,dec,n,first,last,vmag,matches] = index.rows[offset];
  const catalog_matches=matches.map(([signal,period_days,archive,disposition,separation_arcsec,exact_host_name])=>({signal,period_days,archive,disposition,separation_arcsec,exact_host_name}));
  return {id:'harps-'+suffix,name,mission:'HARPS',kind:'radial_velocity',data_kind:'harps_rv_csv',catalog_id:name,ra,dec,
    disposition:matches.length?'CATALOG_CONTEXT':'ARCHIVAL_RV',published_disposition:matches.length?'Published signals nearby or at this host':'No match in four NASA snapshot catalogs',
    observation_count:n,baseline_days:last-first,first_bjd:first,last_bjd:last,vmag,catalog_matches,
    known_periods:catalog_matches.filter(x=>x.archive==='ps'&&(x.exact_host_name||x.separation_arcsec<=4)),
    source_url:'https://doi.org/10.18727/archive/33',data_url:harpsMeasurements(name),
    period_days:null,epoch_bjd:null,duration_hours:null,depth_ppm:null,signal_id:null,confirmed_name:null};
}
export function harpsById(index,id) {
  if (!/^harps-[0-9a-f]{16}$/.test(id)) return null;
  return harpsAt(index,index.rows.findIndex(r=>'harps-'+r[0]===id));
}
