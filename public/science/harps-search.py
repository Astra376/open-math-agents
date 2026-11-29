#!/usr/bin/env python3
"""Fetch public HARPS velocities for one exact SIMBAD entity, reduce dates, and run a held-out search."""
import argparse
import csv
import hashlib
import io
import json
import math
from collections import Counter
from pathlib import Path
import sys
from urllib.parse import urlencode
from urllib.request import urlopen

import numpy as np
import astropy.units as u
from astropy.coordinates import EarthLocation, SkyCoord
from astropy.time import Time
from astropy.utils import iers

HERE=Path(__file__).resolve().parent
# A downloaded bundle may put the companion module beside this client.
if (HERE.parent/'rv-discovery'/'search_rv.py').is_file():
    sys.path.insert(0,str(HERE.parent/'rv-discovery'))
from search_rv import analyse

COLUMNS='adp_dpid,raw_dpid,main_id_simbad,ra_simbad,dec_simbad,mjd_obs,exptime,ins_det1_tmmean,drs_bjd,drs_ccf_rvc,drs_dvrms,drs_bis_span,drs_ccf_fwhm,drs_snr,drs_mask,ins_mode,drs_version_number'
FIBRE_BREAK_MJD=57174 # 2015-06-01 UTC, ESO's announced zero-point boundary.
OBS=EarthLocation.from_geodetic(-70.731694*u.deg,-29.260972*u.deg,2400*u.m)
iers.conf.auto_download=False


def measurement_url(name):
    escaped=name.replace("'","''")
    sql=(f"SELECT {COLUMNS} FROM safcat.HARPS_RVCAT_V1 WHERE main_id_simbad='{escaped}' "
         "AND drs_dvrms>0 AND drs_ccf_rvc IS NOT NULL AND drs_bjd>2400000 ORDER BY drs_bjd,adp_dpid")
    return 'https://archive.eso.org/tap_cat/sync?'+urlencode(dict(REQUEST='doQuery',LANG='ADQL',FORMAT='csv',MAXREC=100000,QUERY=sql))


def unpack(source,target):
    reader=csv.DictReader(io.StringIO(source.decode('utf-8-sig')))
    if not set(COLUMNS.split(','))<=set(reader.fieldnames or []):raise ValueError('Unexpected ESO CSV schema')
    records={};drops=Counter()
    for r in reader:
        if r['main_id_simbad']!=target[1]:raise ValueError('Returned observations are for a different SIMBAD entity')
        try:
            mjd,exptime,mean,rv,err,ra,dec=(float(r[k]) for k in ['mjd_obs','exptime','ins_det1_tmmean','drs_ccf_rvc','drs_dvrms','ra_simbad','dec_simbad'])
        except (ValueError,TypeError):
            drops['missing measured timestamp, coordinate, velocity or uncertainty']+=1;continue
        if not (all(map(math.isfinite,[mjd,exptime,mean,rv,err,ra,dec])) and exptime>0 and 0<=mean<=1 and err>0):
            drops['invalid photometric midpoint or uncertainty']+=1;continue
        if abs(ra-target[2])>1e-5 or abs(dec-target[3])>1e-5:
            raise ValueError('Coordinates differ from the assigned catalog position')
        raw=r['raw_dpid'];adp=r['adp_dpid']
        if not raw or not adp: drops['missing raw exposure or reduction identifier']+=1;continue
        # Deterministically retain only one reduction per physical exposure.
        if raw in records:
            drops['duplicate raw spectrum']+=1
            if records[raw]['adp_dpid']<=adp:continue
        key='/'.join([r['ins_mode'] or 'unknown-mode',r['drs_mask'] or 'unknown-mask',
                      r['drs_version_number'] or 'unknown-drs','pre-fiber' if mjd<FIBRE_BREAK_MJD else 'post-fiber'])
        records[raw]=dict(raw_dpid=raw,adp_dpid=adp,utc_mjd=mjd+exptime*mean/86400,
                          rv_ms=rv*1000,rv_err_ms=err,instrument='HARPS/'+key,
                          eso_drs_bjd=float(r['drs_bjd']),bisector_kms=r['drs_bis_span'],ccf_fwhm_kms=r['drs_ccf_fwhm'])
    rows=sorted(records.values(),key=lambda r:(r['utc_mjd'],r['raw_dpid']))
    if not rows:raise ValueError('No calibrated physical exposures survived')
    times=Time([r['utc_mjd'] for r in rows],format='mjd',scale='utc',location=OBS)
    sky=SkyCoord(target[2]*u.deg,target[3]*u.deg,frame='icrs')
    bjd=(times.tdb+times.light_travel_time(sky,kind='barycentric',ephemeris='builtin')).jd
    for r,t in zip(rows,bjd):r['time_bjd_tdb']=float(t)
    return rows,dict(drops)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--target','--id',dest='target',required=True,help='Exact HARPS assignment ID or SIMBAD name')
    p.add_argument('--index',type=Path,default=HERE/'harps-index.json')
    p.add_argument('--input',type=Path,help='Saved exact ESO archive CSV')
    p.add_argument('--save-input',type=Path)
    p.add_argument('--export',type=Path,help='Write converted measurements with original exposure IDs and activity diagnostics')
    p.add_argument('--min-period',type=float,default=2.);p.add_argument('--max-period',type=float,help='Upper trial period, defaults to half the training baseline')
    p.add_argument('--output',type=Path,default=Path('harps-evidence.json'))
    args=p.parse_args()
    if not args.index.is_file() and args.index==HERE/'harps-index.json':
        args.index=HERE.parent/'research'/'harps-index.json'
    idx=json.loads(args.index.read_text())
    target=next((r for r in idx['rows'] if args.target.casefold() in {('harps-'+r[0]).casefold(),r[1].casefold()}),None)
    if not target:p.error('Unknown exact target name or ID')
    url=measurement_url(target[1])
    if args.input:raw=args.input.read_bytes()
    else:
        with urlopen(url,timeout=150) as f:raw=f.read()
    if args.save_input:args.save_input.write_bytes(raw)
    rows,dropped=unpack(raw,target)
    if args.export:
        fields=['time_bjd_tdb','rv_ms','rv_err_ms','instrument','raw_dpid','adp_dpid','utc_mjd','eso_drs_bjd','bisector_kms','ccf_fwhm_kms']
        with args.export.open('w',newline='')as f:
            w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
    arr=lambda k:np.asarray([r[k]for r in rows])
    t=arr('time_bjd_tdb'); y=arr('rv_ms'); err=arr('rv_err_ms'); instruments=arr('instrument')
    known=[dict(name=sig,period_days=period,basis='harmonic',harmonics=2) for sig,period,archive,disp,sep,same in target[8] if archive=='ps' and (same or sep<=4)]
    report=dict(schema='open-exoplanet-agents/harps-rv/1',target_id='harps-'+target[0],target_name=target[1],
        data_url=url,archive_doi=idx['doi'],source_sha256=hashlib.sha256(raw).hexdigest(),
        rows_used=len(rows),excluded_rows=dropped,reported_measurements_at_index=target[4],
        first_bjd_tdb=float(t.min()),last_bjd_tdb=float(t.max()),instrument_groups=dict(Counter(instruments.tolist())),
        known_companion_models=known,catalog_matches=target[8],
        time_method='Exposure-weighted UTC MJD + elapsed exposure fraction, transformed to TDB and corrected once for barycentric light travel at ESO 3.6m. Fixed SIMBAD ICRS coordinates, builtin Astropy ephemeris; DRS BJD retained separately.',
        requested_period_window_days=[args.min_period,args.max_period],default_upper_bound='half of discovery-training baseline',status='unvetted RV screen')
    try:
        report['search']=analyse(t,y,err,instruments,known,pmin=args.min_period,pmax=args.max_period)
        report['period_window_days']=report['search']['training']['period_window_days']
    except ValueError as exc:
        report['status']='insufficient for configured held-out search';report['reason']=str(exc)
    args.output.write_text(json.dumps(report,indent=2,allow_nan=False)+'\n')
    print(f"{report['target_name']}: {len(rows)} calibrated spectra; {report['status']}")
if __name__=='__main__':main()
