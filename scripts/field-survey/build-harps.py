#!/usr/bin/env python3
"""Create an exact-identifier HARPS target index and its published-period context."""
import csv, gzip, hashlib, json, re
from pathlib import Path
from argparse import ArgumentParser
from urllib.parse import urlencode
from urllib.request import urlopen
import numpy as np
from scipy.spatial import cKDTree

BASE='https://archive.eso.org/tap_cat/sync'
TABLE='safcat.HARPS_RVCAT_V1'
FILTER='drs_dvrms>0 AND drs_ccf_rvc IS NOT NULL AND drs_bjd>2400000'
GROUPS=('SELECT main_id_simbad,ra_simbad,dec_simbad,count(*) as n, min(drs_bjd) as first_bjd,max(drs_bjd) as last_bjd FROM '+TABLE+
        ' WHERE '+FILTER+' AND ra_simbad IS NOT NULL AND dec_simbad IS NOT NULL AND main_id_simbad IS NOT NULL GROUP BY main_id_simbad,ra_simbad,dec_simbad')
MAGS='SELECT main_id_simbad,MAX(Vmag_simbad) AS vmag FROM '+TABLE+' WHERE main_id_simbad IS NOT NULL GROUP BY main_id_simbad'

def query_url(q):
    return BASE+'?'+urlencode({'REQUEST':'doQuery','LANG':'ADQL','FORMAT':'csv','MAXREC':10000,'QUERY':q})


def unit_vec(ra,dec):
    lon,lat=np.radians(ra),np.radians(dec)
    return np.array([np.cos(lon)*np.cos(lat),np.sin(lon)*np.cos(lat),np.sin(lat)])


def period_tables(catalog):
    items=[];named={}
    for table in ['ps','toi','koi','k2']:
        with gzip.open(catalog/(table+'.csv.gz'),'rt') as f:
            for row in csv.DictReader(f):
                raw_period=row.get('pl_orbper') or row.get('koi_period')
                if not raw_period or not row.get('ra') or not row.get('dec'):continue
                signal=row.get('pl_name') or row.get('kepoi_name') or ('TOI-'+row['toi'])
                disp=row.get('tfopwg_disp') or row.get('koi_disposition') or row.get('disposition') or 'CONFIRMED'
                if table=='ps':
                    norm=re.sub(r'[^a-z0-9]','',row['hostname'].lower())
                    named.setdefault(norm,[]).append(len(items))
                items.append([signal,float(raw_period),table,disp,unit_vec(float(row['ra']),float(row['dec']))])
    return items,cKDTree([r[-1] for r in items]),named


def main():
    p=ArgumentParser(description=__doc__);p.add_argument('--catalogs',type=Path,required=True)
    p.add_argument('--refresh',action='store_true');args=p.parse_args()
    if args.refresh:
        for name,q in [('harps-objects.csv',GROUPS),('harps-magnitudes.csv',MAGS)]:
            with urlopen(query_url(q),timeout=180)as f:raw=f.read()
            if not raw.startswith(b'main_id_simbad,'):raise ValueError('ESO returned no measurement CSV')
            stage=Path(name+'.tmp');stage.write_bytes(raw);stage.replace(name)
    raw=Path('harps-objects.csv').read_bytes()
    Path('harps-objects.csv.gz').write_bytes(gzip.compress(raw,mtime=0))
    with open('harps-magnitudes.csv')as f: m={r['main_id_simbad']:r['vmag'] for r in csv.DictReader(f)}
    items,tree,named=period_tables(args.catalogs)
    result=[]
    with open('harps-objects.csv')as f:
        for r in csv.DictReader(f):
            n=int(float(r['n']));first=float(r['first_bjd']);last=float(r['last_bjd'])
            if n<15 or last-first<15:continue
            name=r['main_id_simbad'];mag=m.get(name);ra=float(r['ra_simbad']);dec=float(r['dec_simbad'])
            point=unit_vec(ra,dec);neighbors=tree.query_ball_point(point,2*np.sin(np.radians(10/3600)/2))
            anchored=named.get(re.sub(r'[^a-z0-9]','',name.lower()),[])
            matches=[]
            for i in sorted(set(neighbors+anchored)):
                sig,per,src,disp,vec=items[i];sep=float(np.degrees(2*np.arcsin(min(1,np.linalg.norm(point-vec)/2)))*3600)
                matches.append([sig,per,src,disp,round(sep,3),i in anchored])
            suffix=hashlib.sha256(name.encode()).hexdigest()[:16]
            result.append([suffix,name,ra,dec,n,first,last,float(mag) if mag else None,matches])
    result.sort(key=lambda r:r[1].casefold())
    if len(set(r[0] for r in result))!=len(result):raise ValueError('Duplicate public identifier')
    out=dict(schema=1,doi='10.18727/archive/33',inventory_query=query_url(GROUPS),magnitude_query=query_url(MAGS),
          source_sha256=hashlib.sha256(raw).hexdigest(),snapshot='2026-11-29',rows=result)
    Path('harps-index.json').write_text(json.dumps(out,separators=(',',':'))+'\n')
    print(len(result),'host assignments,',sum(bool(r[-1]) for r in result),'with NASA archive catalog ephemeris context')
if __name__=='__main__':main()
