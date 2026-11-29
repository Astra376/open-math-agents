// Public measurement services for a measured image-peak coordinate.
export function fieldFollowup(ra,dec) {
  if (!Number.isFinite(ra) || !Number.isFinite(dec) || ra < 0 || ra >= 360 || Math.abs(dec) > 90) return [];
  const r=ra.toFixed(7), d=dec.toFixed(7);
  const cone=(x,y,rad)=>`1=CONTAINS(POINT('ICRS',${x},${y}),CIRCLE('ICRS',${r},${d},${rad}))`;
  const make=(base,params)=>base+'?'+new URLSearchParams(params);
  const esoq='SELECT adp_dpid,raw_dpid,main_id_simbad,ra_simbad,dec_simbad,drs_bjd,drs_ccf_rvc,drs_dvrms,drs_bis_span,drs_ccf_fwhm,ins_mode,drs_mask,drs_version_number FROM safcat.HARPS_RVCAT_V1 WHERE '+cone('ra_simbad','dec_simbad',0.015)+' AND drs_ccf_rvc IS NOT NULL AND drs_dvrms>0 ORDER BY drs_bjd';
  const gaiaq='SELECT source_id,ra,dec,phot_g_mean_mag,ruwe,has_epoch_photometry FROM gaiadr3.gaia_source WHERE '+cone('ra','dec',0.012);
  return [
    {name:'TESS observing sectors',url:make('https://mast.stsci.edu/tesscut/api/v0.1/sector',{ra:r,dec:d})},
    {name:'HARPS velocity measurements',url:make('https://archive.eso.org/tap_cat/sync',{REQUEST:'doQuery',LANG:'ADQL',FORMAT:'csv',QUERY:esoq})},
    {name:'ZTF light curves',url:make('https://irsa.ipac.caltech.edu/cgi-bin/ZTF/nph_light_curves',{POS:`CIRCLE ${r} ${d} 0.006`,FORMAT:'csv',BAD_CATFLAGS_MASK:'32768'})},
    {name:'Gaia DR3 neighbors and epoch-photometry flags',url:make('https://gaia.ari.uni-heidelberg.de/tap/sync',{REQUEST:'doQuery',LANG:'ADQL',FORMAT:'csv',QUERY:gaiaq})}
  ];
}
