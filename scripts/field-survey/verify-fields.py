#!/usr/bin/env python3
"""Cross-check detector identifiers against MAST and tiled coordinates against original FITS WCS."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import warnings
from urllib.request import urlopen, Request

from astropy.io import fits
from astropy.coordinates import angular_separation
from astropy.wcs import WCS
import numpy as np

FOOTPRINTS='https://stpubdata.s3.amazonaws.com/tess/public/footprints/tess_ffi_footprint_cache.json'


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--index',type=Path,default=Path('field-index.json'))
    p.add_argument('--footprints',type=Path,help='Previously saved official public MAST footprint inventory')
    p.add_argument('--output',type=Path,default=Path('field-coverage.json'))
    args=p.parse_args()
    raw=args.footprints.read_bytes() if args.footprints else urlopen(FOOTPRINTS,timeout=30).read()
    inv=json.loads(raw)
    expected=set(inv['obs_id']);raw_index=args.index.read_bytes();index=json.loads(raw_index);detectors=index['detectors']
    ids=[f"tess-s{d['sector']:04}-{d['camera']}-{d['ccd']}" for d in detectors]
    if len(set(ids))!=len(ids):raise ValueError('Repeated detector coordinates in index')
    tests=[[60.5,16.5],[60.5,2032.5],[2076.5,16.5],[2076.5,2032.5],[1068.5,1024.5]]
    # Check the copied JS transform against independent Astropy transforms from original archive headers.
    file=Path(__file__).resolve().with_name('field-index.mjs')
    script="""import fs from 'node:fs';const inputs=JSON.parse(fs.readFileSync(0,'utf8'));
    const {fieldPosition}=await import(process.argv[1]);
    console.log(JSON.stringify(inputs.flatMap(({detector,tests})=>tests.map(([x,y])=>fieldPosition(detector,x,y)))));"""
    calibrated=[d for d in detectors if 'sip' in d]
    sample=[calibrated[i] for i in np.linspace(0,len(calibrated)-1,min(10,len(calibrated)),dtype=int)]
    js_input=json.dumps([{'detector':d,'tests':tests} for d in sample])
    js=np.array(json.loads(subprocess.run(['node','--input-type=module','-e',script,file.as_uri()],input=js_input,
                       text=True,check=True,capture_output=True).stdout)).reshape(len(sample),len(tests),2)
    results=[]
    for i,d in enumerate(sample):
        with urlopen(Request(d['reference_ffi'],headers={'Range':'bytes=0-46079'}),timeout=45) as response:
            block=response.read(46080)
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            with fits.open(io.BytesIO(block),memmap=False)as f:
                original=f[1].header
                if hashlib.sha256(original.tostring().encode('ascii')).hexdigest()!=d['header_sha256']:
                    raise ValueError('Archived reference header changed: '+d['reference_ffi'])
                pred=WCS(original).all_pix2world(tests,1)
        delta=np.rad2deg(angular_separation(*np.deg2rad(pred).T,*np.deg2rad(js[i]).T))*3600
        if max(delta)>0.01:raise ValueError(f'Projection differs by {max(delta)} arcseconds at sampled position')
        results.append({'reference_ffi':d['reference_ffi'],'maximum_angular_error_arcsec':float(max(delta))})
    gaps=sorted(expected-set(ids)); extras=sorted(set(ids)-expected)
    summary={'schema':1,'cube_footprint_inventory':FOOTPRINTS,'footprints_sha256':hashlib.sha256(raw).hexdigest(),
        'index_sha256':hashlib.sha256(raw_index).hexdigest(),'official_detector_count':len(expected),
        'indexed_detector_count':len(set(ids)),'sectors':sorted(set(d['sector'] for d in detectors)),
        'science_cells_per_detector':index['grid']**2,'field_count':len(set(ids))*index['grid']**2,
        'missing_from_index':gaps,'not_in_cube_footprints':extras,'independent_projection_check':results,
        'sampled_reference_positions_each':tests,'registry_semantics':'Counts distinct sector/detector cells. Sky regions across sectors can overlap. Most cells have not been analyzed.'}
    args.output.write_text(json.dumps(summary,indent=2)+'\n');print(len(ids),'detectors checked against registry;',len(gaps),'missing,',len(extras),'extras; original-header WCS tests passed')
if __name__=='__main__':main()
