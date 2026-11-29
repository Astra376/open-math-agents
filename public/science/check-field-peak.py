#!/usr/bin/env python3
"""Inspect every available TESS sector of a measured image peak, with frozen and long-period tests."""
import argparse
from datetime import datetime, timezone
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import tempfile
import time
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen
import warnings

from astropy.io import fits
from astropy.wcs import WCS
import numpy as np

spec=spec_from_file_location('field_worker',Path(__file__).with_name('field-search.py'))
worker=module_from_spec(spec); spec.loader.exec_module(worker)
MAST='https://mast.stsci.edu/tesscut/api/v0.1/'


def save(path, data):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w',dir=path.parent,delete=False) as f:
        json.dump(data,f,allow_nan=False,indent=2); f.write('\n'); tmp=f.name
    os.replace(tmp,path)


def fixed_depths(t,flux,model,phase):
    """Measure each covered predicted event, including negative or null depths."""
    period=model['period_days']; duration=model['duration_hours']/24
    epoch=model['epoch_bjd_tdb']+phase*period
    if len(t)<6: return dict(phase=phase,events=0,event_depths_ppm=[],median_depth_ppm=None)
    # Group by observed orbital cycles, never allocating arrays for empty years.
    cycles=np.rint((t-epoch)/period).astype(int)
    depths=[]
    for n in np.unique(cycles):
        mid=epoch+n*period
        bounds=np.searchsorted(t,mid+duration*np.asarray([-1.8,-.8,-.5,.5,.8,1.8]))
        a,b,c,d,e,f=bounds
        if min(b-a,d-c,f-e)<2:continue
        base=(np.median(flux[a:b])+np.median(flux[e:f]))/2
        if not np.isfinite(base) or base<=0:continue
        depths.append(float((1-np.median(flux[c:d])/base)*1e6))
    return {'phase':phase,'events':len(depths),'event_depths_ppm':depths,
            'median_depth_ppm':float(np.median(depths)) if depths else None}


def inventory(ra,dec,cache,snapshot):
    url=MAST+'sector?'+urlencode({'ra':ra,'dec':dec,'radius':'0d'})
    key=hashlib.sha256(url.encode()).hexdigest()[:20]
    cached=cache/(key+'-sectors.json')
    if snapshot:
        item=json.loads(snapshot.read_text())
        if item.get('query_url')!=url:raise ValueError('Inventory snapshot coordinates do not match the measured peak')
        item['inventory_origin']='supplied snapshot'
    else:
        try:
            def read_inventory():
                with urlopen(url,timeout=45) as f:return f.read(2**20)
            payload=retry_archive(read_inventory)
            result=json.loads(payload)
            if not isinstance(result.get('results'),list): raise ValueError('MAST sector response lacks a results list')
            item=dict(query_url=url,retrieved_utc=datetime.now(timezone.utc).isoformat(),raw_sha256=hashlib.sha256(payload).hexdigest(),results=result['results'],inventory_origin='live coordinate query')
            save(cached,item)
        except (OSError,ValueError) as exc:
            if not cached.is_file():raise ValueError(f'Could not enumerate MAST history: {exc}') from exc
            item=json.loads(cached.read_text());item['inventory_origin']='cached after live failure';item['live_error']=str(exc)
    if not isinstance(item.get('results'),list):raise ValueError('Invalid inventory')
    for row in item['results']:
        sector,camera,ccd=(int(row[k]) for k in ['sector','camera','ccd'])
        if not (sector>0 and 1<=camera<=4 and 1<=ccd<=4):raise ValueError('Invalid archive detector in inventory')
    return item


def retry_archive(operation):
    for attempt in range(3):
        try:return operation()
        except (HTTPError,URLError,TimeoutError,IncompleteRead,ConnectionError) as exc:
            retryable=not isinstance(exc,HTTPError) or exc.code in (408,429,500,502,503,504)
            if attempt==2 or not retryable:raise
            delay=2**(attempt+1)
            if isinstance(exc,HTTPError) and str(exc.headers.get('Retry-After','')).isdigit():
                delay=max(delay,min(60,int(exc.headers['Retry-After'])))
            time.sleep(delay)


def acquire(url,destination,maximum):
    return retry_archive(lambda: fetch_once(url,destination,maximum))


def fetch_once(url,destination,maximum):
    if destination.is_file():
        if destination.stat().st_size>maximum:raise ValueError('Cached cutout exceeds byte limit')
        return destination
    destination.parent.mkdir(parents=True,exist_ok=True)
    tmp=None
    try:
        with urlopen(url,timeout=120) as response, tempfile.NamedTemporaryFile(dir=destination.parent,delete=False) as out:
            tmp=Path(out.name)
            while block:=response.read(2**19):
                if out.tell()+len(block)>maximum:raise ValueError('Cutout exceeds configured byte limit')
                out.write(block)
        with tmp.open('rb') as f:magic=f.read(8)
        if magic!=b'SIMPLE  ' and not worker.zipfile.is_zipfile(tmp):raise ValueError('MAST did not return a complete FITS file or ZIP')
        os.replace(tmp,destination)
    finally:
        if tmp:tmp.unlink(missing_ok=True)
    return destination


def measure(name,path,src,model,sector,expected):
    with fits.open(path,memmap=True) as h:
        head=h[0].header;tab=h['PIXELS'];d=tab.data;cube=d['FLUX'];q=d['QUALITY']
        camera,ccd=head['CAMERA'],head['CCD']
        if head.get('TELESCOP')!='TESS' or head.get('SECTOR')!=sector or head.get('TIMESYS')!='TDB' or head.get('TIMEUNIT')!='d' or head.get('SIMDATA'):
            raise ValueError('Unexpected mission, sector, simulated data or timescale')
        if expected and (camera,ccd) not in expected:raise ValueError('Product detector does not match inventory')
        w=WCS(h['APERTURE'].header).celestial
        target=w.all_world2pix([[src['ra_deg'],src['dec_deg']]],0)[0]
        ny,nx=cube.shape[1:]
        result=dict(sector=sector,camera=camera,ccd=ccd,filename=name,fits_sha256=worker.digest(path))
        if not (-.5<=target[0]<nx-.5 and -.5<=target[1]<ny-.5):
            return {**result,'status':'target outside actual pixel footprint'},None
        t=np.asarray(d['TIME'],dtype=float)+head['BJDREFI']+head.get('BJDREFF',0)+tab.header.get('TIMEZERO',0.)
        good=np.flatnonzero(np.isfinite(t)&(q==0))
        if len(good)<30:return {**result,'status':'insufficient good cadences'},None
        keep=good[np.linspace(0,len(good)-1,min(180,len(good)),dtype=int)]
        with warnings.catch_warnings():
            warnings.simplefilter('ignore',RuntimeWarning);im=np.nanmedian(cube[keep],axis=0)
        peaks=worker.sky_peaks(im,5)
        dist=np.array([np.hypot(x-target[0],y-target[1]) for x,y,s in peaks])
        if not len(dist) or min(dist)>1.25:return {**result,'status':'no matched peak within 1.25 pixels'},None
        idx=int(np.argmin(dist))
        curve,ap,back,near=worker.aperture_flux(cube,peaks,idx)
        good=good[np.isfinite(curve[good])]; good=good[np.argsort(t[good])]
        tt,yy,dy,reduction=worker.prepare((t,curve,None,q),1.5)
        result.update(status='measured',spatial_offset_pixels=float(dist[idx]),epochs=len(tt),
            first_bjd_tdb=float(tt[0]),last_bjd_tdb=float(tt[-1]),isolated_dips=worker.isolated_dips(tt,yy,dy),
            phase_checks=[fixed_depths(t[good],curve[good],model,phase) for phase in [0,.25,.5,.75]] if model else [],
            difference_image=worker.difference_image(cube,t,q,*peaks[idx][:2],model) if model else None)
        return result,dict(sector=sector,t=tt,y=yy,dips=result['isolated_dips'])


def long_search(series,minimum):
    """Propose recurrent long-period dips in training seasons, then freeze before the latest season."""
    ordered=sorted(series,key=lambda r:r['t'][0])
    nonoverlap=[];excluded=[]
    for part in ordered:
        if nonoverlap and part['t'][0]<=nonoverlap[-1]['t'][-1]:
            excluded.append(part['sector']);continue
        nonoverlap.append(part)
    out=dict(method='Chronological event-pair hypotheses with a frozen last-sector test',min_period_days=minimum,
        upper_period_rule='training time span, requiring two distinct observed training events',exhaustive=False,
        overlapping_segments_excluded=excluded,curves_used=[r['sector'] for r in nonoverlap])
    if len(nonoverlap)<3:return {**out,'status':'needs at least three nonoverlapping measured sectors'}
    training=nonoverlap[:-1];later=nonoverlap[-1]
    dates=sorted([(e['white_noise_snr'],e['epoch_bjd_tdb'],e['duration_hours'],r['sector']) for r in training for e in r['dips']],reverse=True)
    # A repeat must originate in two different sectors. Uniformly keep up to two
    # strongest anchors per sector; rank hypotheses by unique matched training cycles.
    counts={};anchors=[]
    for snr,epoch,dur,sec in dates:
        if counts.get(sec,0)<2:
            counts[sec]=counts.get(sec,0)+1;anchors.append((epoch,dur,sec))
    # Cap only hypothesis generation. Every measured season still contributes to
    # fixed-clock and training-event checks. Stratification preserves the calendar span.
    possible=len(anchors)
    if possible>20:
        sorted_anchors=sorted(anchors,key=lambda v:v[0])
        strata=np.array_split(np.arange(len(sorted_anchors)),10)
        snrs={ep:snr for snr,ep,_,_ in dates}
        anchors=[entry for group in strata for entry in sorted([sorted_anchors[j] for j in group],key=lambda v:-snrs[v[0]])[:2]]
    scores=np.array([x[0] for x in dates])
    epochs=np.array([x[1] for x in dates]); durations=np.array([x[2] for x in dates])/24
    trial_count=0;best=[];span=float(training[-1]['t'][-1]-training[0]['t'][0])
    for i,(t1,d1,s1) in enumerate(anchors):
        for t2,d2,s2 in anchors[:i]:
            if s1==s2:continue
            dt=abs(t1-t2)
            for cycle in range(1,1+int(dt/minimum)):
                per=dt/cycle;offset=epochs-t1;integers=np.rint(offset/per)
                detected=abs(offset-integers*per)<=np.minimum(0.4,(durations+(d1+d2)/48)/2)
                n=len(np.unique(integers[detected]));trial_count+=1
                # Equal support from two anchors alone cannot discriminate aliases.
                if len(best)>=12 and n<best[-1][0][0]:continue
                rank=(n,float(np.median(scores[detected])),per)
                if len(best)<12 or rank>best[-1][0]:
                    if any(abs(per-item[1]['period_days'])<1e-5 and abs((t1-item[1]['epoch_bjd_tdb']+per/2)%per-per/2)<0.02 for item in best):continue
                    best.append((rank,dict(period_days=float(per),epoch_bjd_tdb=float(t1),duration_hours=(d1+d2)/2,matched_training_cycles=n)))
                    best.sort(key=lambda pair:pair[0],reverse=True);best=best[:12]
    records=[]
    for _,model in best:
        train_checks=[fixed_depths(r['t'],r['y'],model,0) for r in training]
        obs=[z for k in train_checks for z in k['event_depths_ppm']]
        if len(obs)<2:continue
        records.append({**model,'measured_training_events':len(obs),'training_median_depth_ppm':float(np.median(obs)),
            'training_dimmings':sum(z>0 for z in obs)})
    records.sort(key=lambda m:(m['matched_training_cycles'],m['training_dimmings']/m['measured_training_events'],m['training_median_depth_ppm']),reverse=True)
    for m in records[:3]:
        m['heldout_phases']=[fixed_depths(later['t'],later['y'],m,ph) for ph in [0,.25,.5,.75]]
    return {**out,'status':'unvetted hypotheses' if records else 'no measurable training hypothesis',
        'training_sectors':[r['sector'] for r in training],'heldout_sector':later['sector'],'training_span_days':span,
        'series_first_bjd_tdb':float(nonoverlap[0]['t'][0]),'series_last_bjd_tdb':float(later['t'][-1]),
        'available_training_anchors':possible,'anchor_selection':'up to two per sector and 20 time-stratified anchors across the full training history','event_anchors':len(anchors),'period_hypotheses_examined':trial_count,'models':records[:3]}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--report',type=Path,required=True);p.add_argument('--peak',required=True)
    p.add_argument('--sectors',type=int,nargs='+',help='Explicit subset; default is every available other observing sector')
    p.add_argument('--inventory',type=Path,help='Reproducible coordinate-matched MAST sector-inventory JSON')
    p.add_argument('--inputs',type=Path,nargs='*',help='Local cutouts in the listed sector order')
    p.add_argument('--cache',type=Path,default=Path('atlas-field-cache')/'history')
    p.add_argument('--no-cache',action='store_true',help='Discard each downloaded cutout after extracting its measurements; keep the inventory and report')
    p.add_argument('--long-min-period',type=float,default=12)
    p.add_argument('--max-mib',type=int,default=512);p.add_argument('--output',type=Path,default=Path('field-holdout.json'))
    args=p.parse_args()
    if args.inputs is not None and (not args.sectors or len(args.inputs)!=len(args.sectors)):p.error('Align local inputs with an explicit list of sectors')
    if not args.long_min_period>0 or args.max_mib<=0:p.error('Positive period and byte bound required')
    initial=json.loads(args.report.read_text())
    if len(initial['products'])!=1:p.error('One discovery sector/detector per field report is required')
    train=initial['products'][0];src=next((s for s in train['sources'] if s['peak_id']==args.peak),None)
    if not src:p.error('No such peak in this field report')
    if args.sectors and (train['sector'] in args.sectors or len(set(args.sectors))!=len(args.sectors)):p.error('Use distinct additional sectors')
    model={k:src['search'][k] for k in ['epoch_bjd_tdb','period_days','duration_hours','depth_ppm']} if src.get('search') else None
    report=dict(schema='transit-atlas/field-holdout/2',discovery_report_sha256=worker.digest(args.report),
        training_sector=train['sector'],field_id=initial['field_id'],peak_id=args.peak,ra_deg=src['ra_deg'],dec_deg=src['dec_deg'],
        fixed_model=model,single_event_seed=src.get('isolated_dips',[]),method='Fixed discovery ephemeris and separate multi-season event-pair search. All changes remain unvetted.',
        scope='explicit sector subset' if args.sectors else 'all MAST-listed overlapping sectors',holdouts=[],inventory_complete=False,
        all_inventory_products_measured=False,completed=False)
    save(args.output,report); expected={}
    if args.sectors:sectors=args.sectors
    else:
        try:
            inv=inventory(src['ra_deg'],src['dec_deg'],args.cache,args.inventory)
            for row in inv['results']:
                expected.setdefault(int(row['sector']),set()).add((int(row['camera']),int(row['ccd'])))
            detector=(train['camera'],train['ccd'])
            sectors=sorted(s for s,detectors in expected.items() if s!=train['sector'] or detectors-{detector})
            seed_listed=detector in expected.get(train['sector'],set())
            report.update(sector_inventory=inv,seed_detector_in_inventory=seed_listed,
                inventory_complete=seed_listed and inv['inventory_origin']=='live coordinate query')
            if not seed_listed:report['inventory_error']='MAST inventory omitted the measured seed detector'
            elif inv['inventory_origin']!='live coordinate query':report['inventory_warning']='Coverage relative to a saved inventory; current live release was not verified'
        except (KeyError,OSError,ValueError) as exc:
            report['inventory_error']=str(exc);save(args.output,report);print(str(exc));return
    report['expected_sectors']=sectors; curves=[]
    report['training_first_bjd_tdb']=train.get('first_valid_bjd_tdb')
    report['training_last_bjd_tdb']=train.get('last_valid_bjd_tdb')
    seed_file=src.get('curve_file')
    if seed_file and Path(seed_file).name==seed_file:
        seed=args.report.parent/'curves'/seed_file
        if seed.is_file():
            vals=np.genfromtxt(seed,delimiter=',',names=True)
            if vals.dtype.names and {'time','flux','flux_err'}<=set(vals.dtype.names) and len(vals)>=30:
                recorded=src.get('curve_sha256')
                if recorded and worker.digest(seed)==recorded:
                    curves.append(dict(sector=train['sector'],t=vals['time'],y=vals['flux'],dips=src['isolated_dips']))
    for i,sector in enumerate(sectors):
        url=MAST+'astrocut?'+urlencode(dict(ra=src['ra_deg'],dec=src['dec_deg'],x=14,y=14,sector=sector))
        transient=None
        if not args.inputs and args.no_cache:
            args.cache.mkdir(parents=True,exist_ok=True)
            transient=tempfile.TemporaryDirectory(dir=args.cache)
        destination=Path(transient.name) if transient else args.cache
        local=args.inputs[i] if args.inputs else destination/(hashlib.sha256(url.encode()).hexdigest()[:24]+'.zip')
        collected=[];present={(train['camera'],train['ccd'])} if sector==train['sector'] else set()
        try:
            if not args.inputs:acquire(url,local,args.max_mib*2**20)
            if local.stat().st_size>args.max_mib*2**20:raise ValueError('Input exceeds transfer bound')
            if worker.zipfile.is_zipfile(local):
                with worker.zipfile.ZipFile(local) as z:
                    if sum(x.file_size for x in z.infolist())>3*args.max_mib*2**20:raise ValueError('Expanded cutout exceeds byte bound')
            with worker.fits_products(local,url,None) as files:
                for name,path in files:
                    result,curve=measure(name,path,src,model,sector,expected.get(sector))
                    result.update(data_url=url);present.add((result['camera'],result['ccd']))
                    report['holdouts'].append(result)
                    if curve:collected.append(curve)
            for cam,ccd in sorted(expected.get(sector,set())-present):
                report['holdouts'].append(dict(sector=sector,camera=cam,ccd=ccd,status='listed detector absent from returned cutout',data_url=url))
        except (ValueError,OSError,IndexError,KeyError,worker.zipfile.BadZipFile) as exc:
            report['holdouts'].append(dict(sector=sector,data_url=url,status='unavailable or unmeasurable',reason=str(exc)[:500]))
        finally:
            if transient:transient.cleanup()
        if collected and not any(c['sector']==sector for c in curves):curves.append(max(collected,key=lambda x:len(x['t'])))
        report['processed_sectors']=i+1
        save(args.output,report)
    report['training_curve_verified']=any(c['sector']==train['sector'] for c in curves)
    report['long_period_search']=long_search(curves,args.long_min_period)
    report['all_inventory_products_measured']=bool(report['inventory_complete'] and all(r['status']=='measured' for r in report['holdouts']))
    report['completed']=True;save(args.output,report)
    print(f"{len(sectors)} sectors attempted for {args.peak}; {sum(r['status']=='measured' for r in report['holdouts'])} measured products")
if __name__=='__main__':main()
