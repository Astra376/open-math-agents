"""Index science-area grids from archived real TESS FFIs. Uses only file headers."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import argparse, hashlib, io, json, re, time, warnings
from pathlib import Path
from urllib.request import Request, urlopen
from astropy.io import fits
from astropy.wcs import WCS

ARCHIVE = 'https://archive.stsci.edu/missions/tess'
MANIFESTS = ARCHIVE + '/download_scripts/sector/'
PRODUCT = re.compile(r'(tess(\d{4})(\d{3})\d{6}-s(\d{4})-([1-4])-([1-4])-\d+-s_ffic\.fits)')

def fetch_prefix(url, size):
    for retry in range(3):
        try:
            request = Request(url, headers={'Range':f'bytes=0-{size-1}', 'User-Agent':'TransitAtlasFieldArchive/1.0'})
            with urlopen(request,timeout=35) as f:
                return f.read(size)
        except OSError:
            if retry == 2: raise
            time.sleep(1 + retry)

def manifest_entries(sector):
    url = MANIFESTS + f'tesscurl_sector_{sector}_ffic.sh'
    # Returns reference exposures for all 16 detector footprints, not science pixels.
    groups = {}
    for size in [64*1024, 512*1024, 4*1024*1024, 48*1024*1024]:
        rows = PRODUCT.findall(fetch_prefix(url,size).decode())
        for name,year,day,ss,cam,ccd in rows:
            if int(ss)!=sector: continue
            key = (int(cam),int(ccd))
            targets = groups.setdefault(key, [])
            if len(targets)<4 and name not in {x.rsplit('/',1)[-1] for x in targets}:
                targets.append(f'{ARCHIVE}/ffi/s{ss}/{year}/{day}/{cam}-{ccd}/{name}')
        if len(groups)==16: break
    if len(groups)!=16: raise RuntimeError(f'Failed to index all 16 detectors in sector {sector}')
    return groups

def load_detector(job):
    sector,camera,ccd,urls=job
    for url in urls:
        try:
            prefix=fetch_prefix(url,46080)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                with fits.open(io.BytesIO(prefix),memmap=False) as hdus:
                    h=hdus[1].header
                    if h['CAMERA']!=camera or h['CCD']!=ccd or h['SIMDATA'] or (h.get('DQUALITY',0) & ~2048)!=0:
                        raise ValueError('detector or quality mismatch')
                    w=WCS(h)
                    if list(w.wcs.ctype)!=['RA---TAN-SIP','DEC--TAN-SIP']:
                        raise ValueError('unrecognized WCS')
                    if not (h['SCCSA']==45 and h['SCCED']==2092 and h['SCIROWS']==1 and h['SCIROWE']==2048):
                        raise ValueError('unrecognized detector area')
                    header=h.tostring().encode('ascii')
                    poly=[[int(k.split('_')[1]),int(k.split('_')[2]),float(h[k]),float(h[k.replace('A_','B_',1)])] for k in h if re.fullmatch(r'A_\d_\d',k)]
                    point=w.all_pix2world([[1068.5,1024.5]],1)[0]
                    return dict(sector=sector,camera=camera,ccd=ccd,reference_ffi=url,reference_quality=int(h.get('DQUALITY',0)),header_sha256=hashlib.sha256(header).hexdigest(),crpix=w.wcs.crpix.tolist(),crval=w.wcs.crval.tolist(),matrix=w.pixel_scale_matrix.tolist(),sip=poly,check_center=point.tolist())
        except Exception as e:
            last=str(e)
    raise RuntimeError(f'S{sector} c{camera} d{ccd} unable to load reference: {last}')

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--sectors', default='1,2,14,27,55,85'); p.add_argument('--workers',default=6,type=int)
    p.add_argument('--out',default='field-index.json'); args=p.parse_args()
    if args.sectors=='all':
        with urlopen(MANIFESTS,timeout=35) as f: listing=f.read().decode()
        sectors=sorted({int(x) for x in re.findall(r'href="tesscurl_sector_(\d+)_ffic.sh"',listing)})
    else:
        sectors=sorted({int(n) for n in args.sectors.split(',')})
    path=Path(args.out)
    old=json.loads(path.read_text())['detectors'] if path.exists() else []
    bykey={(x['sector'],x['camera'],x['ccd']):x for x in old}
    pending=[s for s in sectors if sum(k[0]==s for k in bykey)!=16]
    def checkpoint():
        result=dict(schema=1,core_pixels=32,cutout_pixels=44,grid=64,columns=[45,2092],rows=[1,2048],
                    sectors_requested=sectors,detectors=[bykey[k] for k in sorted(bykey)])
        stage=path.with_suffix('.tmp');stage.write_text(json.dumps(result,separators=(',',':'))+'\n');stage.replace(path)
    failures=[]
    # Modest concurrent header-range requests. Keep optional/special sectors isolated from others.
    with ThreadPoolExecutor(min(args.workers,3)) as manifests, ThreadPoolExecutor(args.workers) as pool:
        requests={manifests.submit(manifest_entries,s):s for s in pending}
        work={}
        for req in as_completed(requests):
            sector=requests[req]
            try: groups=req.result()
            except Exception as exc:
                failures.append(dict(sector=sector,error=str(exc)));continue
            for (camera,ccd),urls in groups.items():
                if (sector,camera,ccd) in bykey:continue
                job=(sector,camera,ccd,urls)
                work[pool.submit(load_detector,job)]=(sector,camera,ccd)
        for req in as_completed(work):
            key=work[req]
            try: bykey[key]=req.result()
            except Exception as exc:
                failures.append(dict(sector=key[0],camera=key[1],ccd=key[2],error=str(exc)));continue
            if sum(k[0]==key[0] for k in bykey)==16:
                checkpoint()
                print(f"S{key[0]} indexed. {len(bykey)} archived detectors, {len(bykey)*4096:,} sector/detector cells",flush=True)
    checkpoint()
    path.with_suffix('.gaps.json').write_text(json.dumps(failures,indent=2)+'\n')
    print('Loaded',len(bykey),'detectors,',len(failures),'unavailable records',flush=True)

if __name__=='__main__':main()
