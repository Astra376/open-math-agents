#!/usr/bin/env python3
"""Find multiple stars in a real TESScut image and screen their local light curves."""
import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import urlencode, urlparse
from urllib.request import urlopen
import warnings
import zipfile

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from scipy.ndimage import maximum_filter, median_filter

# The field and target workers share the same gap-aware normalization and BLS implementation.
from search import prepare, search


def digest(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


class FootprintGrid:
    """Project a unit-square grid onto an official four-corner spherical MAST footprint."""
    def __init__(self,corners):
        lon,lat=np.radians(np.asarray(corners)).T
        self.points=np.stack((np.cos(lat)*np.cos(lon),np.cos(lat)*np.sin(lon),np.sin(lat)),axis=-1)

    def all_pix2world(self,xy,origin):
        if origin!=1: raise ValueError('Expected one-based detector coordinates')
        result=[]
        for x,y in xy:
            a,b=(x-44.5)/2048,(y-0.5)/2048
            v=np.asarray([(1-a)*(1-b),a*(1-b),a*b,(1-a)*b])@self.points
            result.append([np.degrees(np.arctan2(v[1],v[0]))%360,np.degrees(np.arctan2(v[2],np.hypot(v[0],v[1])))])
        return np.asarray(result)

    def all_world2pix(self,world,origin):
        if origin!=1: raise ValueError('Expected one-based detector coordinates')
        result=[]
        for lon,lat in np.radians(world):
            east=[-np.sin(lon),np.cos(lon),0]
            north=[-np.sin(lat)*np.cos(lon),-np.sin(lat)*np.sin(lon),np.cos(lat)]
            v=self.points@np.stack([east,north]).T
            a,b=0.5,0.5
            for _ in range(12):
                delta=v[0]*(1-a)*(1-b)+v[1]*a*(1-b)+v[2]*a*b+v[3]*(1-a)*b
                du=(v[1]-v[0])*(1-b)+(v[2]-v[3])*b
                dv=(v[3]-v[0])*(1-a)+(v[2]-v[1])*a
                change=np.linalg.solve(np.stack([du,dv]).T,delta)
                a,b=np.asarray([a,b])-change
                if np.max(np.abs(change))<1e-11: break
            result.append([44.5+2048*a,0.5+2048*b])
        return np.asarray(result)


def field_definition(index_file, field_id):
    m = re.fullmatch(r'tess-ffi-s(\d{4})-([1-4])-([1-4])-(\d{1,2})-(\d{1,2})', field_id)
    if m is None:
        raise ValueError('Unknown field identifier format')
    sector, camera, ccd, tx, ty = map(int, m.groups())
    index = json.loads(index_file.read_text()); grid = index['grid']; core = index['core_pixels']
    if tx >= grid or ty >= grid:
        raise ValueError('Field outside detector grid')
    d = next((entry for entry in index['detectors'] if
              (entry['sector'],entry['camera'],entry['ccd']) == (sector,camera,ccd)), None)
    if d is None:
        raise ValueError('Detector absent from this index release')
    # astropy reconstructs the exact forward SIP terms extracted from the reference FFI.
    if d.get('geometry')=='mast_polygon':
        w=FootprintGrid(d['corners'])
        width=index['mast_polygon_cutout_pixels']
    else:
        width=index['cutout_pixels']
        h = fits.Header()
        for axis in [1,2]:
            h[f'CTYPE{axis}'] = ['RA---TAN-SIP','DEC--TAN-SIP'][axis-1]
            h[f'CRVAL{axis}'] = d['crval'][axis-1]; h[f'CRPIX{axis}'] = d['crpix'][axis-1]
            for col in [1,2]:
                h[f'CD{axis}_{col}'] = d['matrix'][axis-1][col-1]
        degree=max(i+j for i,j,a,b in d['sip'])
        h['A_ORDER']=degree; h['B_ORDER']=degree
        for i,j,a,b in d['sip']:
            h[f'A_{i}_{j}']=a; h[f'B_{i}_{j}']=b
        w=WCS(h)
    # Pixel ownership bounds use half-integer edges in one-based FITS detector coordinates.
    xlo=index['columns'][0] + tx*core - 0.5; ylo=index['rows'][0] + ty*core - 0.5
    ra,dec=w.all_pix2world([[xlo+core/2, ylo+core/2]],1)[0]
    params={'ra':f'{ra:.7f}','dec':f'{dec:.7f}','sector':sector,'x':width,
            'y':width,'units':'px'}
    url='https://mast.stsci.edu/tesscut/api/v0.1/astrocut?' + urlencode(params)
    return d,w,(xlo,ylo,core),url


@contextmanager
def fits_products(local, url, save_input):
    with tempfile.TemporaryDirectory() as temp:
        temp=Path(temp)
        if local is None:
            p=urlparse(url)
            if p.scheme != 'https' or p.hostname != 'mast.stsci.edu' or p.path != '/tesscut/api/v0.1/astrocut':
                raise ValueError('Use a MAST TESScut HTTPS archive URL or pass --fits')
            local=temp/'cutout.zip'
            with urlopen(url,timeout=240) as response, local.open('wb') as out:
                shutil.copyfileobj(response,out)
        if save_input:
            shutil.copyfile(local,save_input)
        if zipfile.is_zipfile(local):
            with zipfile.ZipFile(local) as z:
                products=[]
                for i,item in enumerate(z.infolist()):
                    if item.filename.endswith('.fits'):
                        path=temp/f'product-{i}.fits'
                        with z.open(item) as inp,path.open('wb') as out:
                            shutil.copyfileobj(inp,out)
                        products.append((Path(item.filename).name,path))
                if not products:
                    raise ValueError('No FITS products in download')
                yield products
        else:
            with local.open('rb') as f:
                if f.read(8)!=b'SIMPLE  ':
                    raise ValueError('No TESScut data at this position/sector, or upstream returned an error')
            yield [(local.name,local)]


def sky_peaks(image, threshold):
    finite=np.isfinite(image)
    if np.sum(finite)<25:
        raise ValueError('Insufficient finite image pixels')
    filled=np.where(finite,image,np.nanmedian(image))
    high=filled-median_filter(filled,size=7)
    background=np.median(high[finite]); scatter=1.4826*np.median(np.abs(high[finite]-background))
    if scatter<=0:
        return []
    mask=finite & (filled==maximum_filter(filled,size=3)) & (high>background+threshold*scatter)
    peaks=sorted(np.argwhere(mask),key=lambda yx:(-high[tuple(yx)],yx[0],yx[1]))
    accepted=[]
    for y,x in peaks:
        # Nonmaximum suppression also handles plateaus and very close blended maxima.
        if any((x-other[0])**2+(y-other[1])**2<2.25**2 for other in accepted): continue
        ys=slice(max(0,y-1),min(y+2,filled.shape[0]))
        xs=slice(max(0,x-1),min(x+2,filled.shape[1]))
        weights=np.maximum(high[ys,xs]-background,0)
        yy,xx=np.mgrid[ys,xs]
        accepted.append((float(np.sum(xx*weights)/weights.sum()),float(np.sum(yy*weights)/weights.sum()),
                         float((high[y,x]-background)/scatter)))
    return accepted


def in_core(lon,lat,definition):
    if definition is None: return True
    _,w,(xlo,ylo,core),_=definition
    px,py=w.all_world2pix([[lon,lat]],1)[0]
    return xlo<=px<xlo+core and ylo<=py<ylo+core


def aperture_flux(cube,peaks,i):
    x,y,_=peaks[i]; ny,nx=cube.shape[-2:]
    yy,xx=np.ogrid[:ny,:nx]; radius2=(xx-x)**2+(yy-y)**2
    ap=radius2<=1.6**2; sky=(radius2>=2.7**2)&(radius2<=4.5**2)
    if min(x+0.5,y+0.5,nx-0.5-x,ny-0.5-y)<4.5:
        raise ValueError('Cutout edge truncates background annulus')
    for j,(ox,oy,_) in enumerate(peaks):
        if j!=i: sky &= (xx-ox)**2+(yy-oy)**2 > 2.0**2
    if sky.sum()<8: raise ValueError('Insufficient isolated local background pixels')
    sky_data=cube[:,sky]
    with warnings.catch_warnings():
        warnings.simplefilter('ignore',RuntimeWarning)
        bg=np.nanmedian(sky_data,axis=1)
    bg[np.sum(np.isfinite(sky_data),axis=1)<8]=np.nan
    flux=np.sum(cube[:,ap],axis=1,dtype=float)-ap.sum()*bg
    nearest=min((np.hypot(x-ox,y-oy) for j,(ox,oy,_) in enumerate(peaks) if i!=j),default=np.inf)
    return flux,int(ap.sum()),int(sky.sum()),float(nearest) if np.isfinite(nearest) else None


def difference_image(cube, t, quality, x, y, model):
    # Stack event-local out-minus-in images. Compare nearby cadences to reduce slow drifts.
    px,py=round(x),round(y); l=max(0,px-3); r=min(cube.shape[2],px+4)
    b=max(0,py-3); top=min(cube.shape[1],py+4)
    period=model['period_days'];duration=model['duration_hours']/24;mid=model['epoch_bjd_tdb']
    event_numbers=np.rint((t-mid)/period)
    available=(quality==0)&np.isfinite(t)
    images=[]
    with warnings.catch_warnings():
        warnings.simplefilter('ignore',RuntimeWarning)
        for n in np.unique(event_numbers[available]):
            offset=t-(mid+n*period)
            transit=available&(np.abs(offset)<=duration/2)
            left=available&(offset>=-1.8*duration)&(offset<=-0.8*duration)
            right=available&(offset<=1.8*duration)&(offset>=0.8*duration)
            if min(transit.sum(),left.sum(),right.sum())<2: continue
            base=(np.nanmedian(cube[left,b:top,l:r],axis=0)+np.nanmedian(cube[right,b:top,l:r],axis=0))/2
            images.append(base-np.nanmedian(cube[transit,b:top,l:r],axis=0))
        if not images: return {'events_stacked':0}
        im=np.nanmedian(np.stack(images),axis=0)
        border=np.concatenate([im[0],im[-1],im[1:-1,0],im[1:-1,-1]])
        scale=1.4826*np.nanmedian(np.abs(border-np.nanmedian(border)))
        residual=im-np.nanmedian(border)
    if not np.any(np.isfinite(residual)):
        return {'events_stacked':len(images),'usable':False}
    peak_y,peak_x=np.unravel_index(np.nanargmax(residual),im.shape)
    # Positive residual centroid in the 3x3 neighborhood of the strongest difference pixel.
    sy,sx=np.ogrid[:im.shape[0],:im.shape[1]]
    weights=np.where((abs(sy-peak_y)<=1)&(abs(sx-peak_x)<=1)&np.isfinite(residual),np.maximum(residual,0),0)
    if np.sum(weights)<=0: return {'events_stacked':len(images),'usable':False}
    dx=float(l+np.sum(sx*weights)/np.sum(weights)-x);dy=float(b+np.sum(sy*weights)/np.sum(weights)-y)
    return {'events_stacked':len(images),'usable':True,'difference_centroid_offset_pixels':float(np.hypot(dx,dy)),
            'delta_x_pixels':dx,'delta_y_pixels':dy,
            'peak_over_border_mad':float(residual[peak_y,peak_x]/scale) if scale>0 else None,
            'interpretation':'Exploratory pixel diagnostic; a low-contrast difference image cannot localize a source.'}


def isolated_dips(t, y, dy, durations=(3, 6, 10, 16), minimum_snr=7, limit=6):
    """Find isolated dimmings relative to local sidebands. No orbital repetition is required."""
    if len(t)<9:
        return []
    w=1/np.square(dy)
    sw=np.r_[0.,np.cumsum(w)]; sy=np.r_[0.,np.cumsum(w*y)]
    trials=[]
    for hours in durations:
        duration=hours/24
        def window(start,end):
            lo=np.searchsorted(t,t+start*duration); hi=np.searchsorted(t,t+end*duration)
            weight=sw[hi]-sw[lo]
            mean=np.divide(sy[hi]-sy[lo],weight,out=np.full(len(t),np.nan),where=weight>0)
            return hi-lo, mean, np.divide(1.,weight,out=np.full(len(t),np.inf),where=weight>0)
        ni,mi,vi=window(-.5,.5); nl,ml,vl=window(-1.8,-.8); nr,mr,vr=window(.8,1.8)
        depth=(ml+mr)/2-mi
        score=depth/np.sqrt(vi+(vl+vr)/4)
        good=(ni>=3)&(nl>=3)&(nr>=3)&(score>=minimum_snr)&(mi<ml)&(mi<mr)
        # Only a local maximum matters. Suppress other cadences in the same physical event.
        for k in np.flatnonzero(good)[np.argsort(score[good])[::-1]]:
            center=float(t[k])
            if any(abs(center-row[0])<max(duration,row[1]/24) for row in trials if row[1]==hours):continue
            transit=abs(t-center)<=duration/2
            if np.median(y[transit]) >= (ml[k]+mr[k])/2:continue
            trials.append((center,hours,float(depth[k]*1e6),float(score[k]),int(ni[k])))
            if sum(row[1]==hours for row in trials)>=limit: break
    selected=[]
    for center,hours,ppm,snr,n in sorted(trials,key=lambda x:-x[3]):
        if any(abs(center-row['epoch_bjd_tdb'])<max(hours,row['duration_hours'])/24 for row in selected):continue
        selected.append(dict(epoch_bjd_tdb=center,duration_hours=hours,depth_ppm=ppm,white_noise_snr=snr,in_event_cadences=n))
        if len(selected)==limit:break
    return selected


def analyze(name,path,args,definition):
    with fits.open(path,memmap=True) as h:
        primary=h[0].header; table=h['PIXELS']; data=table.data; meta=table.header
        if primary.get('TELESCOP')!='TESS' or primary.get('SIMDATA'):
            raise ValueError('Expected observed TESS photometry')
        if primary.get('TIMESYS')!='TDB' or primary.get('TIMEUNIT')!='d' or 'BJDREFI' not in primary:
            raise ValueError('Expected TESS barycentric TDB dates in days')
        if definition and any(primary[k] != definition[0][k.lower()] for k in ['SECTOR','CAMERA','CCD']):
            return None
        if definition:
            _,reference_wcs,(xlo,ylo,core),_=definition
            center=reference_wcs.all_world2pix([[primary['RA_OBJ'],primary['DEC_OBJ']]],1)[0]
            if np.hypot(center[0]-xlo-core/2,center[1]-ylo-core/2)>0.1:
                raise ValueError('FITS coordinate does not match the requested field center')
        t=np.asarray(data['TIME'],dtype=float)+primary['BJDREFI']+primary.get('BJDREFF',0.)+meta.get('TIMEZERO',0.)
        quality=np.asarray(data['QUALITY']);good=np.flatnonzero((quality==0)&np.isfinite(t))
        if len(good)<30: raise ValueError('Fewer than 30 zero-quality-flag cadences')
        cube=data['FLUX']; n_sample=min(180,len(good))
        with warnings.catch_warnings():
            warnings.simplefilter('ignore',RuntimeWarning)
            image=np.nanmedian(cube[good[np.linspace(0,len(good)-1,n_sample,dtype=int)]],axis=0)
        sky=WCS(h['APERTURE'].header).celestial; peaks=sky_peaks(image,args.detection_sigma)
        science_hash=hashlib.sha256()
        for col,dtype in [('TIME','<f8'),('QUALITY','<i4'),('FLUX','<f4')]:
            values=data[col]
            for start in range(0,len(values),128):
                chunk=np.array(values[start:start+128],dtype=dtype)
                if np.issubdtype(chunk.dtype,np.floating):chunk[np.isnan(chunk)] = np.nan
                science_hash.update(chunk.tobytes())
        rows=[]; skipped=[]; omitted=0
        for i,(x,y,contrast) in enumerate(peaks):
            ra,dec=map(float,sky.all_pix2world([[x,y]],0)[0])
            if not in_core(ra,dec,definition): continue
            src={'peak_id':f'p{i+1:03}','x_zero_based':round(x,4),'y_zero_based':round(y,4),
                 'ra_deg':round(ra,7),'dec_deg':round(dec,7),'image_contrast_mad':round(contrast,2)}
            if args.limit is not None and len(rows)>=args.limit:
                omitted+=1; continue
            try:
                flux,ap,sky_count,near=aperture_flux(cube,peaks,i)
                tt,yy,dy,reduction=prepare((t,flux,None,quality),args.trend_days)
                # The single-sector periodic seed needs at least two cycles. Independent
                # single-event seeds allow long-period dimmings to enter follow-up.
                from argparse import Namespace
                max_period=args.max_period if args.max_period is not None else float(np.ptp(tt))/2
                events=isolated_dips(tt,yy,dy)
                try:
                    result=search(tt,yy,dy,Namespace(**{**vars(args),'max_period':max_period}))
                except ValueError as exc:
                    if not events:raise
                    result=None
                    src['periodic_search_unavailable']=str(exc)
                if result:result['difference_image']=difference_image(cube,t,quality,x,y,result)
                if args.curves:
                    args.curves.mkdir(parents=True,exist_ok=True)
                    fname=f"s{primary['SECTOR']}-{primary['CAMERA']}-{primary['CCD']}-{ra:.6f}_{dec:+.6f}.csv"
                    np.savetxt(args.curves/fname,np.column_stack([tt,yy,dy]),delimiter=',',header='time,flux,flux_err',comments='',fmt='%.10f')
                    src['curve_file']=fname
                    src['curve_sha256']=digest(args.curves/fname)
                rows.append({**src,'isolated_dips':events,'aperture_pixels':ap,'background_pixels':sky_count,'nearest_detected_peak_pixels':near,
                    'reduction':reduction,'search':result,'assessment':'unvetted BLS peak' if result else 'isolated dimming only'})
            except ValueError as exc:
                skipped.append({**src,'reason':str(exc)})
        rows.sort(key=lambda item:-((item['search'] or {}).get('model_snr') or 0))
        return {'filename':name,'fits_sha256':digest(path),'scientific_arrays_sha256':science_hash.hexdigest(),
            'array_hash_spec':'TIME f64le, QUALITY i32le, FLUX f32le, C order, canonical quiet NaNs',
            'sector':primary['SECTOR'],'camera':primary['CAMERA'],'ccd':primary['CCD'],'data_release':primary.get('DATA_REL'),
            'center_ra_deg':primary.get('RA_OBJ'),'center_dec_deg':primary.get('DEC_OBJ'),'width':image.shape[1],
            'height':image.shape[0],'first_valid_bjd_tdb':float(t[good].min()),'last_valid_bjd_tdb':float(t[good].max()),'cadences_total':len(t),'cadences_quality_zero':len(good),
            'detected_image_peaks':len(peaks),'sources_screened':len(rows),'sources_skipped':skipped,
            'sources_omitted_by_limit':omitted,'sources':rows}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--fits',type=Path,help='Previously saved FITS cube or TESScut ZIP')
    p.add_argument('--url',help='Direct TESScut API URL, also used as provenance with --fits')
    p.add_argument('--field-id');p.add_argument('--index',type=Path,default=Path(__file__).with_name('field-index.json'))
    p.add_argument('--save-input',type=Path);p.add_argument('--output',type=Path,default=Path('field-evidence.json'))
    p.add_argument('--curves',type=Path,help='Export flattened light curves for each screened spatial peak')
    p.add_argument('--detection-sigma',type=float,default=5);p.add_argument('--limit',type=int)
    p.add_argument('--min-period',type=float,default=0.7);p.add_argument('--max-period',type=float,help='Maximum seed period; default half the measured sector baseline')
    p.add_argument('--trend-days',type=float,default=1.5);p.add_argument('--durations-hours',type=float,nargs='+',default=[1.5,3,5])
    p.add_argument('--grid-samples',type=float,default=3);p.add_argument('--max-trials',type=int,default=100000)
    args=p.parse_args()
    if args.detection_sigma<=0 or (args.limit is not None and args.limit<1):p.error('Positive threshold and limit required')
    if not (args.min_period>0 and (args.max_period is None or args.min_period<args.max_period) and args.trend_days>0 and args.grid_samples>=1):p.error('Invalid search configuration')
    if any(not np.isfinite(h) or h<=0 or h>=args.min_period*24 for h in args.durations_hours):p.error('BLS durations must be positive and shorter than the minimum period')
    definition=field_definition(args.index,args.field_id) if args.field_id else None
    if definition and args.url and args.url!=definition[3]:p.error('Field ID already specifies the canonical source URL')
    url=args.url or (definition[3] if definition else None)
    if not args.fits and not url:p.error('Supply a field ID, TESScut URL, or FITS file')
    report={'schema':'transit-atlas/field-search/1','field_id':args.field_id,'data_url':url,'reference_ffi':definition[0]['reference_ffi'] if definition else None,
            'method':'Local maxima, circular aperture, time-dependent annulus, gap-aware detrending, BLS. Strongest peak per extracted source.',
            'parameters':{'detection_sigma':args.detection_sigma,'trend_days':args.trend_days,'source_limit':args.limit,
            'min_period':args.min_period,'max_period':args.max_period,'upper_bound_rule':'explicit' if args.max_period is not None else 'half the actual usable span per source','isolated_event_durations_hours':[3,6,10,16],'duration_hours':args.durations_hours,'grid_samples':args.grid_samples},
            'status':'unvetted field screen','products':[]}
    with fits_products(args.fits,url,args.save_input) as products:
        for name,path in products:
            output=analyze(name,path,args,definition)
            if output is not None: report['products'].append(output)
    if not report['products']:raise ValueError('Cube did not contain the claimed detector')
    args.output.write_text(json.dumps(report,indent=2,allow_nan=False)+'\n')
    for data in report['products']:
        print(f"{data['filename']}: {data['detected_image_peaks']} image peaks, {data['sources_screened']} spatial light curves screened")
if __name__=='__main__':main()
