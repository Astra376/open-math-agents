#!/usr/bin/env python3
"""Count every unique detector-cell center in exact four-degree ICRS bins."""
import json
from pathlib import Path
import numpy as np

index=json.loads(Path('field-index.json').read_text())
grid=index['grid'];core=index['core_pixels']; shift=(core-1)/2
x,y=np.meshgrid(index['columns'][0]+shift+core*np.arange(grid),index['rows'][0]+shift+core*np.arange(grid))
examples={}
bins=np.zeros(90*45,dtype=np.int64)
for d in index['detectors']:
    if d.get('geometry')=='mast_polygon':
        u=(x-44.5)/2048;v=(y-0.5)/2048
        w=np.stack([(1-u)*(1-v),u*(1-v),u*v,(1-u)*v])
        ln,lt=np.radians(d['corners']).T
        a,b,c=np.einsum('ik,ixy->kxy',np.stack([np.cos(lt)*np.cos(ln),np.cos(lt)*np.sin(ln),np.sin(lt)],axis=-1),w)
        ra=np.degrees(np.arctan2(b,a))%360; dec=np.degrees(np.arctan2(c,np.hypot(a,b)))
    else:
        u=x-d['crpix'][0];v=y-d['crpix'][1];a=u.copy();b=v.copy()
        xp=[u**i for i in range(1+max(max(i,j) for i,j,_,_ in d["sip"]))];yp=[v**i for i in range(1+max(max(i,j) for i,j,_,_ in d["sip"]))]
        for i,j,pa,pb in d['sip']:
            term=xp[i]*yp[j];a+=pa*term;b+=pb*term
        mat=d['matrix'];xi=np.radians(mat[0][0]*a+mat[0][1]*b);eta=np.radians(mat[1][0]*a+mat[1][1]*b)
        dec0=np.radians(d['crval'][1]);den=np.cos(dec0)-eta*np.sin(dec0)
        ra=(d['crval'][0]+np.degrees(np.arctan2(xi,den)))%360
        dec=np.degrees(np.arctan2(np.sin(dec0)+eta*np.cos(dec0),np.hypot(den,xi)))
    ir=np.minimum(89,(ra/4).astype(int)); idec=np.minimum(44,((dec+90)/4).astype(int))
    locations=(ir+90*idec).ravel()
    unique,first=np.unique(locations,return_index=True)
    for key,i in zip(unique,first):
        if key not in examples:examples[key]=f"tess-ffi-s{d['sector']:04}-{d['camera']}-{d['ccd']}-{i%grid}-{i//grid}"
    bins+=np.bincount((ir+90*idec).ravel(),minlength=len(bins))
assert bins.sum()==len(index['detectors'])*grid**2
rows=[[int((i%90)*4+2), int((i//90)*4-88),int(n),examples[i]] for i,n in enumerate(bins) if n]
out={'schema':1,'frame':'ICRS','bin_degrees':4,'field_count':int(bins.sum()),'columns':['ra_center_deg','dec_center_deg','field_count','representative_id'],
     'method':'Every 32 × 32 detector-cell center projected by its archived TAN-SIP WCS or official MAST cube polygon, then counted in 4-degree RA/Dec bins. Repeated sectors are separate observations.','bins':rows}
Path('field-sky.json').write_text(json.dumps(out,separators=(',',':'))+'\n');print(len(rows),'bins and',bins.sum(),'cells')
