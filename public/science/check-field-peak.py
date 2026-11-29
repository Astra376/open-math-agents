#!/usr/bin/env python3
"""At a fixed sky position test an existing field ephemeris in disjoint TESS sectors."""
import argparse
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from urllib.parse import urlencode
import warnings

from astropy.io import fits
from astropy.wcs import WCS
import numpy as np

spec=spec_from_file_location('field_worker',Path(__file__).with_name('field-search.py'))
worker=module_from_spec(spec); spec.loader.exec_module(worker)


def fixed_depths(t,flux,model,phase):
    period=model['period_days']; duration=model['duration_hours']/24
    epoch=model['epoch_bjd_tdb']+phase*period
    cycles=np.rint((t-epoch)/period).astype(int)
    depths=[]
    for n in np.unique(cycles):
        delta=t-(epoch+n*period)
        inside=abs(delta)<=duration/2
        left=(delta>=-1.8*duration)&(delta<=-0.8*duration)
        right=(delta>=0.8*duration)&(delta<=1.8*duration)
        if min(inside.sum(),left.sum(),right.sum())<2:continue
        base=(np.median(flux[left])+np.median(flux[right]))/2
        depths.append(float((1-np.median(flux[inside])/base)*1e6))
    return {'phase':phase,'events':len(depths),'event_depths_ppm':depths,
            'median_depth_ppm':float(np.median(depths)) if depths else None}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--report',type=Path,required=True);p.add_argument('--peak',required=True)
    p.add_argument('--sectors',type=int,nargs='+',required=True)
    p.add_argument('--inputs',type=Path,nargs='*',help='Exact saved 14x14 cutouts, one for each sector')
    p.add_argument('--output',type=Path,default=Path('field-holdout.json'));args=p.parse_args()
    if args.inputs is not None and len(args.inputs)!=len(args.sectors):p.error('Inputs must align with sectors')
    initial=json.loads(args.report.read_text())
    if len(initial['products'])!=1:p.error('Select a single discovery product for reproducible sector selection')
    training=initial['products'][0];src=next(s for s in training['sources'] if s['peak_id']==args.peak)
    if training['sector'] in args.sectors or len(set(args.sectors))!=len(args.sectors):p.error('Use distinct sectors held out from the discovery fit')
    report={'schema':'transit-atlas/field-holdout/1','discovery_report_sha256':worker.digest(args.report),
       'training_sector':training['sector'],'field_id':initial['field_id'],'peak_id':args.peak,
       'ra_deg':src['ra_deg'],'dec_deg':src['dec_deg'],'fixed_model':{k:src['search'][k] for k in ['epoch_bjd_tdb','period_days','duration_hours','depth_ppm']},
       'method':'Frozen ephemeris from original sector. Per-event median depth relative to equal-weight adjacent sidebands. No time or period refitting.',
       'holdouts':[]}
    for i,sector in enumerate(args.sectors):
        argsurl=urlencode(dict(ra=src['ra_deg'],dec=src['dec_deg'],x=14,y=14,sector=sector))
        url='https://mast.stsci.edu/tesscut/api/v0.1/astrocut?'+argsurl
        with worker.fits_products(args.inputs[i] if args.inputs else None,url,None) as files:
            if len(files)!=1:raise ValueError('Ambiguous or missing cutout for holdout source')
            name,path=files[0]
            with fits.open(path,memmap=True)as h:
                head=h[0].header;d=h['PIXELS'].data;cube=d['FLUX'];q=d['QUALITY'];w=WCS(h['APERTURE'].header).celestial
                if head.get('SECTOR')!=sector or head.get('TIMESYS')!='TDB' or head.get('SIMDATA'):
                    raise ValueError('Unexpected sector, simulated observations or time convention')
                t=np.asarray(d['TIME'],dtype=float)+head['BJDREFI']+head.get('BJDREFF',0)
                good=np.flatnonzero(np.isfinite(t)&(q==0));keep=good[np.linspace(0,len(good)-1,min(180,len(good)),dtype=int)]
                with warnings.catch_warnings():
                    warnings.simplefilter('ignore',RuntimeWarning);im=np.nanmedian(cube[keep],axis=0)
                peaks=worker.sky_peaks(im,5)
                target=w.all_world2pix([[src['ra_deg'],src['dec_deg']]],0)[0]
                dist=[np.hypot(x-target[0],y-target[1]) for x,y,s in peaks]
                result={'sector':sector,'data_url':url,'filename':name,'fits_sha256':worker.digest(path)}
                if not dist or min(dist)>1.25:result['status']='No matched image peak within 1.25 pixels'
                else:
                    idx=int(np.argmin(dist));curve,ap,back,nearest=worker.aperture_flux(cube,peaks,idx)
                    good=good[np.isfinite(curve[good])]
                    result.update(status='measured',spatial_offset_pixels=float(dist[idx]),epochs=len(good),
                       phase_checks=[fixed_depths(t[good],curve[good],report['fixed_model'],ph) for ph in [0,0.25,0.5,0.75]],
                       difference_image=worker.difference_image(cube,t,q,*peaks[idx][:2],report['fixed_model']))
                report['holdouts'].append(result)
    args.output.write_text(json.dumps(report,indent=2,allow_nan=False)+'\n')
    print([(r['sector'],r['status']) for r in report['holdouts']])
if __name__=='__main__':main()
